"""Metadata step shared by the export runners.

A metadata failure never invalidates the pixel export: it is journaled and
reported back to the caller, which decides how to surface it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from scanassistant.core.queue import ExportContext
from scanassistant.journal.journal import Journal
from scanassistant.metadata.writer import (
    MetadataSkipped,
    MetadataWriter,
    ProductionInfo,
    failure_details,
)
from scanassistant.project.campaign import IptcConfig

MetadataOutcome = Literal["written", "missing", "skipped"]


def write_derivative_metadata(
    writer: MetadataWriter,
    journal: Journal,
    *,
    iptc: IptcConfig,
    name: str,
    context: ExportContext,
    derivative_path: Path,
    relation: tuple[str, ...] = (),
    object_type: str = "",
) -> MetadataOutcome:
    """Writes `derivative_path`'s metadata and journals the outcome.

    `METADATA/written` on success, `METADATA/skipped` when the inputs are
    gone (image rejected meanwhile: not an error), `METADATA/missing` with
    the writer's own diagnostics (exiftool `stderr`, errno) otherwise.
    """
    production = ProductionInfo(
        name=name,
        source_file=context.source_file,
        idno=context.idno,
        chart=context.chart,
        relation=relation,
        object_type=object_type,
    )
    try:
        writer.write(context.raw_path, derivative_path, iptc=iptc, production=production)
    except MetadataSkipped as skipped:
        journal.log(
            "METADATA",
            "skipped",
            image=name,
            details={"reason": skipped.reason, "file": str(derivative_path)},
        )
        return "skipped"
    except Exception as exc:  # non-blocking by design: cause is unpredictable
        # (missing binary, subprocess failure, rejected tag, no descriptors left...).
        details = failure_details(exc)
        details["file"] = str(derivative_path)
        journal.log(
            "METADATA", "missing", image=name, level="warn", details=details, result="error"
        )
        return "missing"
    journal.log("METADATA", "written", image=name, details={"file": str(derivative_path)})
    return "written"
