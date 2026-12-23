"""Production `ExportRunner`.

Assembles `imaging.master`, `core.positive_render`, and `metadata.writer`
behind the `core.queue.ExportRunner` interface, so `core.queue`/
`core.session` never need to know about these modules. An expensive RAW
development + geometry pass (~1-2 s) is cached across the three tasks
(`tiff`/`jpeg_master`/`jpeg_positive`) of the same image — the cache key
includes everything that affects the shared array, so it self-invalidates
as soon as a parameter changes.
"""

from __future__ import annotations

from pathlib import Path

from scanassistant.core.assembly import AssemblyTask, run_assembly
from scanassistant.core.metadata_step import MetadataOutcome, write_derivative_metadata
from scanassistant.core.positive_render import render_positive_jpeg
from scanassistant.core.queue import (
    ContentFrameOutcome,
    ExportContext,
    ExportFailure,
    ExportResult,
    ExportTask,
)
from scanassistant.imaging import master as master_pipeline
from scanassistant.imaging.geometry import FrameGeometry
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.journal import Journal
from scanassistant.metadata.writer import MetadataWriter
from scanassistant.project.campaign import MODE_MASTER, Campaign
from scanassistant.project.layout import CampaignPaths

_CacheKey = tuple[
    str,
    tuple[str, int, int],
    int,
    tuple[int, int, int, int, float],
    str,
    str,
    tuple[int, int],
    tuple[float, ...] | None,
    tuple[float, float] | None,
]
# Exact sRGB curve (power, toe slope). LibRaw's default is BT.709, which leaves a
# file tagged sRGB 8 to 16 codes (of 255) darker than it should be.
SRGB_GAMMA = (2.4, 12.92)
_WRITE_ATTEMPTS = 2  # E-06: two attempts, then the image is flagged ERROR


def _final_dimensions(values: list[int]) -> tuple[int, int]:
    width, height = values
    return (width, height)


def _raw_identity(context: ExportContext) -> tuple[str, int, int]:
    """Which photo is behind the name: a rejected or replaced image leaves its name to
    another RAW."""
    try:
        stat = context.raw_path.stat()
    except OSError:  # developing it is what reports the unreadable RAW
        return (context.source_file, -1, -1)
    return (context.source_file, stat.st_size, stat.st_mtime_ns)


class MasterExportRunner:
    """Production implementation of `ExportRunner`."""

    def __init__(
        self,
        *,
        decoder: RawDecoder,
        campaign: Campaign,
        paths: CampaignPaths,
        metadata_writer: MetadataWriter,
        journal: Journal,
    ) -> None:
        self._decoder = decoder
        self._campaign = campaign
        self._paths = paths
        self._metadata_writer = metadata_writer
        self._journal = journal
        self._cache_key: _CacheKey | None = None
        self._cached_master: master_pipeline.DevelopedMaster | None = None

    def run(self, task: ExportTask) -> ExportResult | ExportFailure | None:
        if isinstance(task, AssemblyTask):
            return run_assembly(
                task,
                campaign=self._campaign,
                paths=self._paths,
                metadata_writer=self._metadata_writer,
                journal=self._journal,
            )
        context = task.context
        if context is None:
            # `CaptureSession` rebuilds every queued task's context from the
            # journal before it ever reaches a worker (`ExportContext` is
            # never persisted to `state.json` as-is) — a task still missing
            # one here means that reconstruction genuinely couldn't find
            # anything to rebuild from (RAW gone, or no frame ever
            # journaled for this name). An explicit failure, not a silent
            # no-op: the image was previously being treated as if this
            # export had succeeded, with nothing on disk to show for it and
            # no way for the operator to notice.
            message = "no regenerable frame for this export (RAW missing or never framed)"
            self._journal.log(
                "METADATA",
                "missing",
                image=task.name,
                level="warn",
                details={"reason": "no_export_context", "kind": task.kind},
                result="error",
            )
            return ExportFailure(code="E-06", message=message)

        try:
            master = self._developed_master(task.name, context)
        except Exception as exc:  # unreadable/corrupt RAW (E-05): image is
            # skipped, the rest of the queue keeps running rather than crash.
            message = str(exc)
            self._journal.log(
                "SYSTEM",
                "error",
                image=task.name,
                level="error",
                details={"code": "E-05", "message": message},
                result="error",
            )
            return ExportFailure(code="E-05", message=message)

        try:
            path, content_frame = self._write_kind_with_retry(task.name, task.kind, master, context)
        except Exception as exc:  # export write failure (E-06): same
            # handling as E-05, non-blocking for other tasks.
            message = str(exc)
            self._journal.log(
                "SYSTEM",
                "error",
                image=task.name,
                level="error",
                details={"code": "E-06", "message": message, "kind": task.kind},
                result="error",
            )
            return ExportFailure(code="E-06", message=message)

        metadata = self._write_metadata(task.name, context, path)
        return ExportResult(
            scale_factor=master.scale_factor,
            bounds_adjusted=master.bounds_adjusted,
            content_frame=content_frame,
            metadata_missing=metadata == "missing",
        )

    def _write_kind_with_retry(
        self, name: str, kind: str, master: master_pipeline.DevelopedMaster, context: ExportContext
    ) -> tuple[Path, ContentFrameOutcome | None]:
        """E-06: two attempts before treating the write as failed."""
        last_exc: Exception | None = None
        for _attempt in range(_WRITE_ATTEMPTS):
            try:
                return self._write_kind(name, kind, master, context)
            except Exception as exc:  # noqa: BLE001 — retried, then re-raised as-is
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    def _write_kind(
        self, name: str, kind: str, master: master_pipeline.DevelopedMaster, context: ExportContext
    ) -> tuple[Path, ContentFrameOutcome | None]:
        if kind == "tiff":
            path = self._paths.tiff_dir / f"{name}.tif"
            master_pipeline.write_tiff(
                master,
                path,
                bits=self._campaign.exports.tiff.bits,
                compression=self._campaign.exports.tiff.compression,
            )
            return path, None

        if kind == "jpeg_master":
            path = self._paths.jpeg_master_dir / f"{name}.jpg"
            master_pipeline.write_jpeg_master(
                master,
                path,
                quality=self._campaign.exports.jpeg_master.quality,
                long_edge_px=self._campaign.exports.jpeg_master.long_edge_px,
                subsampling=(
                    self._campaign.master.jpeg_subsampling
                    if self._campaign.mode == MODE_MASTER
                    else None
                ),
            )
            return path, None

        if kind == "jpeg_positive":
            rendered = render_positive_jpeg(
                name,
                context,
                decoder=self._decoder,
                campaign=self._campaign,
                paths=self._paths,
            )
            return rendered.path, rendered.content_frame

        raise ValueError(f"unknown export kind: {kind!r}")

    def _developed_master(
        self, name: str, context: ExportContext
    ) -> master_pipeline.DevelopedMaster:
        framing = self._campaign.framing
        exports = self._campaign.exports
        white_balance = self._campaign.imaging.white_balance
        # The exact sRGB curve only for `master`: the other modes keep their rendering.
        gamma = SRGB_GAMMA if self._campaign.mode == MODE_MASTER else None
        # Read before developing: a RAW replaced meanwhile must not pass for this one.
        key: _CacheKey = (
            name,
            _raw_identity(context),
            context.rotation_deg,
            (context.x, context.y, context.width, context.height, context.angle_deg),
            exports.tiff.colorspace,
            framing.size_mode,
            _final_dimensions(framing.final_dimensions_px),
            tuple(white_balance) if white_balance is not None else None,
            gamma,
        )
        if self._cache_key == key and self._cached_master is not None:
            return self._cached_master

        frame = FrameGeometry(
            x=context.x,
            y=context.y,
            width=context.width,
            height=context.height,
            angle_deg=context.angle_deg,
        )
        master = master_pipeline.develop_master(
            self._decoder,
            context.raw_path,
            frame,
            rotation_deg=context.rotation_deg,
            size_mode=framing.size_mode,
            final_dimensions_px=_final_dimensions(framing.final_dimensions_px),
            colorspace=exports.tiff.colorspace,
            user_wb=white_balance,
            gamma=gamma,
        )
        self._cache_key = key
        self._cached_master = master
        return master

    def _write_metadata(
        self, name: str, context: ExportContext, derivative_path: Path
    ) -> MetadataOutcome:
        return write_derivative_metadata(
            self._metadata_writer,
            self._journal,
            iptc=self._campaign.iptc,
            name=name,
            context=context,
            derivative_path=derivative_path,
        )
