"""Writes derivative metadata, exiftool backend.

`MetadataWriter` isolates `pyexiftool`/exiftool behind a minimal
interface (a test double can stand in). A failure is **non-blocking**:
the caller logs `METADATA/missing` and continues — the pixel export
stays valid. RAW files are never modified: this module only writes to
derivatives (`derivative_path`), never to `raw_path`.
"""

from __future__ import annotations

import errno
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from scanassistant import __version__
from scanassistant.imaging.raster import is_raster_path
from scanassistant.journal.techlog import get_logger
from scanassistant.project.campaign import IptcConfig

CREATOR_TOOL = f"ScanAssistant {__version__}"

# The exiftool subprocess/pipe exchange (`pyexiftool`) has no call-level
# timeout of its own — confirmed in real use to be able to hang
# indefinitely (desynced stdin/stdout handshake, a stuck subprocess) rather
# than raise. Whichever export worker calls `write()` (the single-worker
# master queue or a `positive_finalize` pool worker) would then never come
# back for any *later* task either, since nothing else drains that queue —
# every image after the stuck one silently stops arriving in the app, with
# no error shown, indistinguishable from the whole capture pipeline having
# frozen. Bounding it here turns that into exactly the "failure is
# non-blocking" contract this module already documents, instead of an
# unbounded wait no caller can protect itself against.
_TIMEOUT_S = 30.0

# A process that ran out of file descriptors (`EMFILE`) usually recovers
# within moments: the retry runs on the same worker thread as the write, so
# it never delays the capture itself.
_EMFILE_ATTEMPTS = 2
_EMFILE_RETRY_DELAY_S = 1.0
_STREAM_EXCERPT_CHARS = 500


class MetadataSkipped(Exception):
    """The write was not attempted: its inputs are gone (image rejected or
    derivative deleted in the meantime). Not a failure: `reason` is a short
    identifier meant for the journal."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def failure_details(exc: BaseException) -> dict[str, object]:
    """Journal `details` describing a failed metadata write.

    Adds exiftool's own `stderr`/`stdout` (the exit status alone says
    nothing about why it was non-zero) and the OS error number when the
    cause is an `OSError`.
    """
    details: dict[str, object] = {"reason": str(exc)}
    for stream in ("stderr", "stdout"):
        text = _stream_excerpt(getattr(exc, stream, None))
        if text:
            details[stream] = text
    returncode = getattr(exc, "returncode", None)
    if isinstance(returncode, int):
        details["exit_status"] = returncode
    if isinstance(exc, OSError) and exc.errno is not None:
        details["errno"] = exc.errno
    return details


def _stream_excerpt(value: object) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return ""
    return value.strip()[:_STREAM_EXCERPT_CHARS]


def _is_out_of_descriptors(exc: BaseException) -> bool:
    """`EMFILE` (per-process limit), possibly wrapped by a library."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, OSError) and current.errno == errno.EMFILE:
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


CHART_TYPE = "colour-chart"
ASSEMBLY_TYPE = "obverse-reverse"
_STRUCT_SPECIAL = "|,{}[]"


def escape_value(value: str) -> str:
    """Escapes the characters that structure a composite exiftool value."""
    return "".join(f"|{c}" if c in _STRUCT_SPECIAL else c for c in value)


@dataclass(frozen=True)
class ProductionInfo:
    """Production traceability: processing detail lives in the journal."""

    name: str
    source_file: str
    # Campaign naming by idno only: the idno as typed or scanned, and whether
    # the image is the colour chart photo.
    idno: str = ""
    chart: bool = False
    # Obverse + reverse view: names of the two faces (`XMP-dc:Relation`) and
    # the `XMP-dc:Type` that tells it from a face or a chart.
    relation: tuple[str, ...] = ()
    object_type: str = ""


class MetadataWriter(Protocol):
    """Writes a derivative's metadata."""

    def write(
        self,
        raw_path: Path,
        derivative_path: Path,
        *,
        iptc: IptcConfig,
        production: ProductionInfo,
    ) -> None: ...


def is_available(executable: str = "") -> bool:
    """Checks whether exiftool is available on the PATH."""
    return bool(shutil.which(executable or "exiftool"))


class ExifToolMetadataWriter:
    """Production implementation (`pyexiftool`)."""

    def __init__(self, *, executable: str = "") -> None:
        self._executable = executable or None

    def write(
        self,
        raw_path: Path,
        derivative_path: Path,
        *,
        iptc: IptcConfig,
        production: ProductionInfo,
    ) -> None:
        """Runs the actual exiftool exchange on its own daemon thread, bounded
        by `_TIMEOUT_S` — see this module's own top-of-file rationale. On
        timeout, that thread (and whatever stuck subprocess it's still
        waiting on) is simply abandoned rather than joined: nothing here
        ever blocks the caller for longer than `_TIMEOUT_S`, matching the
        "failure is non-blocking" contract regardless of what the stuck
        exiftool call is actually doing.

        Raises `MetadataSkipped` without starting exiftool when the RAW or
        the derivative no longer exists: exiftool would only exit with
        status 1 for a missing `-TagsFromFile` source."""
        if not raw_path.exists():
            raise MetadataSkipped("image_rejected")
        if not derivative_path.exists():
            raise MetadataSkipped("derivative_missing")
        outcome: dict[str, BaseException] = {}

        def _run() -> None:
            try:
                self._write_with_retry(raw_path, derivative_path, iptc=iptc, production=production)
            except BaseException as exc:  # noqa: BLE001 - re-raised on the caller's own thread below
                outcome["error"] = exc

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        thread.join(_TIMEOUT_S)
        if thread.is_alive():
            get_logger().warning(
                "exiftool metadata write for %s timed out after %.0fs — abandoning",
                derivative_path,
                _TIMEOUT_S,
            )
            raise TimeoutError(f"exiftool metadata write timed out after {_TIMEOUT_S:.0f}s")
        if "error" in outcome:
            raise outcome["error"]

    def _write_with_retry(
        self,
        raw_path: Path,
        derivative_path: Path,
        *,
        iptc: IptcConfig,
        production: ProductionInfo,
    ) -> None:
        """Retries once after a short pause when the process is out of file
        descriptors; any other error propagates unchanged."""
        for attempt in range(1, _EMFILE_ATTEMPTS + 1):
            try:
                self._write_now(raw_path, derivative_path, iptc=iptc, production=production)
                return
            except Exception as exc:
                if attempt == _EMFILE_ATTEMPTS or not _is_out_of_descriptors(exc):
                    raise
                get_logger().warning(
                    "exiftool metadata write for %s hit the open-files limit, retrying",
                    derivative_path,
                )
                time.sleep(_EMFILE_RETRY_DELAY_S)

    def _write_now(
        self,
        raw_path: Path,
        derivative_path: Path,
        *,
        iptc: IptcConfig,
        production: ProductionInfo,
    ) -> None:
        import exiftool
        from exiftool.exceptions import ExifToolExecuteError

        with exiftool.ExifToolHelper(executable=self._executable) as et:
            copy_exif = (
                "-overwrite_original",
                "-TagsFromFile",
                str(raw_path),
                "-EXIF:all",
                str(derivative_path),
            )
            if is_raster_path(raw_path):
                # A scanner, PNG or JPEG source often carries no EXIF at all:
                # exiftool then has nothing to copy, which is not a failure of
                # the derivative's own XMP/IPTC written just below.
                try:
                    et.execute(*copy_exif)
                except ExifToolExecuteError as exc:
                    get_logger().info(
                        "no EXIF copied from %s to %s: %s", raw_path, derivative_path, exc
                    )
            else:
                et.execute(*copy_exif)
            et.set_tags(
                [str(derivative_path)],
                tags=_tags(iptc, production),
                params=["-overwrite_original"],
            )


def _tags(iptc: IptcConfig, production: ProductionInfo) -> dict[str, object]:
    """EXIF fixes + descriptive IPTC/XMP + production XMP."""
    tags: dict[str, object] = {
        "EXIF:Orientation": 1,
        "EXIF:ThumbnailImage": "",
        "XMP-xmp:CreatorTool": CREATOR_TOOL,
        "XMP-dc:Identifier": production.name,
        "XMP-dc:Source": production.source_file,
        "IPTC:ObjectName": production.name,
        "XMP-dc:Title": production.name,
    }
    if production.idno:
        tags["XMP-iptcExt:ArtworkOrObject"] = (
            "{AOSourceInvNo=" + escape_value(production.idno) + "}"
        )
    if production.chart:
        tags["XMP-dc:Type"] = CHART_TYPE
    elif production.object_type:
        tags["XMP-dc:Type"] = production.object_type
    if production.relation:
        tags["XMP-dc:Relation"] = list(production.relation)
    if iptc.creator:
        tags["IPTC:By-line"] = iptc.creator
        tags["XMP-dc:Creator"] = iptc.creator
    if iptc.copyright:
        tags["IPTC:CopyrightNotice"] = iptc.copyright
        tags["XMP-dc:Rights"] = iptc.copyright
    if iptc.institution:
        tags["IPTC:Credit"] = iptc.institution
        tags["XMP-photoshop:Credit"] = iptc.institution
    if iptc.collection:
        tags["IPTC:Source"] = iptc.collection
        tags["XMP-photoshop:Source"] = iptc.collection
    if iptc.keywords:
        tags["IPTC:Keywords"] = list(iptc.keywords)
        tags["XMP-dc:Subject"] = list(iptc.keywords)
    return tags
