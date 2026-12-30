"""Verified ingestion: name assignment + move.

Single copy of the RAW: the file leaves the watched folder for `RAW/`
under its inventory name, either by atomic rename (same volume) or by
verified copy + swap (different volumes). The source is never removed
before verification succeeds.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from scanassistant.core.errors import IntegrityCheckFailedError
from scanassistant.core.fs import FileSystem
from scanassistant.project.layout import CampaignPaths

INGEST_TEMP_PREFIX = ".ingest_"
KEPT_TEMP_SUFFIX = ".partial"

_DERIVATIVE_DIRS = ("tiff_dir", "jpeg_master_dir", "jpeg_positive_dir")


@dataclass(frozen=True)
class IngestResult:
    name: str
    extension: str
    via: str  # "rename" | "copy_verified"
    sha256: str | None = None
    source_removed: bool = True


@dataclass(frozen=True)
class ImageFile:
    """A file belonging to an image name: its path, and the text between the
    name and the extension (`""`, or the positive JPEG suffix)."""

    path: Path
    directory: Path
    tail: str

    def renamed(self, new_name: str) -> str:
        """File name this file would carry under `new_name`."""
        return f"{new_name}{self.tail}{self.path.suffix}"


def image_files(
    name: str,
    paths: CampaignPaths,
    fs: FileSystem,
    *,
    positive_suffix: str,
    include_raw: bool,
) -> list[ImageFile]:
    """Every file of the image `name`, the single definition of "its files".

    TIFF and master JPEG are `<name>.<ext>`; the positive JPEG is
    `<name><positive_suffix>.jpg`, whose stem never equals `name` alone
    (a plain `<name>.<ext>` there is matched too). `include_raw` adds
    `RAW/` (RAW and sidecar); cleanup of regenerable derivatives passes
    `False` so it can never reach a RAW.
    """
    attrs = (("raw_dir",) if include_raw else ()) + _DERIVATIVE_DIRS
    found: list[ImageFile] = []
    for attr in attrs:
        directory: Path = getattr(paths, attr)
        for entry in fs.list_dir(directory):
            if entry.stem == name:
                found.append(ImageFile(entry, directory, ""))
            elif (
                attr == "jpeg_positive_dir"
                and positive_suffix
                and entry.stem == (f"{name}{positive_suffix}")
            ):
                found.append(ImageFile(entry, directory, positive_suffix))
    return found


def find_conflicting_path(
    name: str, paths: CampaignPaths, fs: FileSystem, *, positive_suffix: str
) -> Path | None:
    """Global uniqueness: `name` (any extension, positive suffix included)
    across RAW/TIFF/JPEG_*/."""
    files = image_files(name, paths, fs, positive_suffix=positive_suffix, include_raw=True)
    return files[0].path if files else None


def ingest_file(
    source_path: Path,
    *,
    name: str,
    paths: CampaignPaths,
    fs: FileSystem,
    verify_checksum: bool,
    same_volume: bool | None = None,
    on_kept: Callable[[Path], None] | None = None,
) -> IngestResult:
    """Moves `source_path` to `RAW/<name><ext>` (single copy).

    Doesn't log anything: the caller (`core.session`) has the current
    image's context. `on_kept` is told of an earlier unfinished copy that had
    to be kept, its original being gone. Raises `IntegrityCheckFailedError` (E-04) if a
    mismatch persists after a single retry; in that case the source in
    the watched folder stays intact.
    """
    extension = source_path.suffix
    destination = paths.raw_dir / f"{name}{extension}"

    if same_volume is None:
        same_volume = _same_filesystem(source_path.parent, paths.raw_dir)

    if same_volume:
        fs.rename(source_path, destination)
        return IngestResult(name=name, extension=extension, via="rename")

    temp_path = paths.raw_dir / f"{INGEST_TEMP_PREFIX}{name}{extension}"
    if fs.exists(temp_path):
        kept = clear_temp_copy(temp_path, [source_path], fs)
        if kept is not None and on_kept is not None:
            on_kept(kept)
    try:
        return _ingest_cross_volume(
            source_path,
            destination,
            paths=paths,
            fs=fs,
            verify_checksum=verify_checksum,
            name=name,
            extension=extension,
        )
    except Exception:
        # The unfinished copy is ours and would refuse the next try; it only goes
        # while its original can still be read.
        with suppress(OSError):
            if fs.exists(source_path) and fs.exists(temp_path):
                fs.remove(temp_path)
        raise


def clear_temp_copy(temp: Path, originals: Iterable[Path], fs: FileSystem) -> Path | None:
    """Removes the unfinished copy `temp` when one of `originals` still holds all of it.

    Otherwise it may be all that is left of a photo: it is renamed out of the way and
    its new path returned.
    """
    content = fs.read_bytes(temp)
    for original in originals:
        try:
            if fs.stat(original).size < len(content):
                continue
            if fs.read_bytes(original)[: len(content)] == content:
                fs.remove(temp)
                return None
        except FileNotFoundError:
            continue
    base = temp.name[len(INGEST_TEMP_PREFIX) :]
    kept = temp.with_name(base + KEPT_TEMP_SUFFIX)
    number = 1
    while fs.exists(kept):
        number += 1
        kept = temp.with_name(f"{base}.{number}{KEPT_TEMP_SUFFIX}")
    fs.rename(temp, kept)
    return kept


def _ingest_cross_volume(
    source_path: Path,
    destination: Path,
    *,
    paths: CampaignPaths,
    fs: FileSystem,
    verify_checksum: bool,
    name: str,
    extension: str,
    _retry: bool = False,
) -> IngestResult:
    temp_path = paths.raw_dir / f"{INGEST_TEMP_PREFIX}{name}{extension}"
    fs.copy_verified(source_path, temp_path)

    source_stat = fs.stat(source_path)
    temp_stat = fs.stat(temp_path)
    ok = source_stat.size == temp_stat.size

    sha256: str | None = None
    if ok and verify_checksum:
        sha256 = fs.sha256(source_path)
        ok = sha256 == fs.sha256(temp_path)

    if not ok:
        fs.remove(temp_path)
        if _retry:
            raise IntegrityCheckFailedError(name)
        return _ingest_cross_volume(
            source_path,
            destination,
            paths=paths,
            fs=fs,
            verify_checksum=verify_checksum,
            name=name,
            extension=extension,
            _retry=True,
        )

    fs.replace(temp_path, destination)

    source_removed = True
    try:
        fs.remove_verified_source(source_path)
    except OSError:
        source_removed = False

    return IngestResult(
        name=name,
        extension=extension,
        via="copy_verified",
        sha256=sha256,
        source_removed=source_removed,
    )


def _same_filesystem(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_dev == b.stat().st_dev
    except OSError:
        return False
