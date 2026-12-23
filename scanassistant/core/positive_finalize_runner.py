"""`ExportRunner` for the positive-finalize pass:
recomputes `JPEG_POSITIVE/<NAME><suffix>.jpg` with `imaging.print_engine`
(density-domain, calibrated for fidelity) after the quick capture-time
export already produced a first version.

Deliberately a *separate* `ExportRunner`, not a branch inside
`MasterExportRunner`: this one holds no cached state on `self` between
calls (`imaging.print_engine.render_print` is a pure function of its
arguments), so — unlike `MasterExportRunner`, which caches the developed
master across a single image's three tasks and is documented as unsafe
under concurrent calls — instances of this runner may be called from
multiple worker threads at once. `core.queue.PooledExportExecutor` is
built for exactly this.

The render itself is `core.positive_render`, shared with
`core.export_runner`: an image classifies into deferred/applied/manual the
same way whichever of the two passes rendered it. Only this pass journals
the tonal values it used.
"""

from __future__ import annotations

from pathlib import Path

from scanassistant.core.metadata_step import MetadataOutcome, write_derivative_metadata
from scanassistant.core.positive_render import render_positive_jpeg
from scanassistant.core.queue import (
    ContentFrameOutcome,
    ExportContext,
    ExportFailure,
    ExportResult,
    ExportTask,
)
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.journal import Journal
from scanassistant.metadata.writer import MetadataWriter
from scanassistant.project.campaign import Campaign
from scanassistant.project.layout import CampaignPaths


class PositiveFinalizeRunner:
    """Production implementation, stateless across calls (see module docstring)."""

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

    def run(self, task: ExportTask) -> ExportResult | ExportFailure | None:
        context = task.context
        if context is None:
            # See `core.export_runner.MasterExportRunner.run`'s own comment:
            # a task still missing its context here means reconstruction
            # from the journal genuinely found nothing to rebuild — an
            # explicit failure, not a silent no-op treated as success.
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
            path, outcome = self._render(task.name, context)
        except Exception as exc:  # unreadable/corrupt RAW, same catalog entry
            # as the quick pass (E-05) — a finalize failure never touches the
            # tier-1 file already on disk, so the image keeps a valid
            # positive either way.
            message = str(exc)
            self._journal.log(
                "SYSTEM",
                "error",
                image=task.name,
                level="error",
                details={"code": "E-05", "message": message, "stage": "positive_finalize"},
                result="error",
            )
            return ExportFailure(code="E-05", message=message)

        metadata = self._write_metadata(task.name, context, path)
        return ExportResult(content_frame=outcome, metadata_missing=metadata == "missing")

    def _render(self, name: str, context: ExportContext) -> tuple[Path, ContentFrameOutcome]:
        rendered = render_positive_jpeg(
            name,
            context,
            decoder=self._decoder,
            campaign=self._campaign,
            paths=self._paths,
        )
        print_result = rendered.print_result
        self._journal.log(
            "EXPORT",
            "jpeg_positive_finalize",
            image=name,
            details={
                "dmin": print_result.dmin,
                "dmax": print_result.dmax,
                "contrast": print_result.contrast,
                "exposure_shift": print_result.exposure_shift,
                "flagged": print_result.flagged,
                "content_mask_source": print_result.content_mask_source,
                "local_contrast_applied": print_result.local_contrast_applied,
            },
            result="ok",
        )
        return rendered.path, rendered.content_frame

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
