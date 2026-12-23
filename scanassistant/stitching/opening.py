"""Ouverture d'un assemblage déjà rendu : image maître, résultat du rendu et de l'ajustement.

Accepte l'image maître (TIFF tuilé) ou un dossier de travail contenant `render.json`. Le rendu et
l'ajustement sont facultatifs : sans eux, l'image s'ouvre et se recadre, sans verdict ni coutures.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from scanassistant.i18n import msg, t
from scanassistant.stitching.align_model import AlignmentResult, Seam
from scanassistant.stitching.quality import tilted_corner
from scanassistant.stitching.render_model import RenderResult

RENDER_FILE = "render.json"
ALIGN_FILE = "alignment.json"
TIFF_SUFFIXES = (".tif", ".tiff")


@dataclass(frozen=True)
class StitchedImage:
    master: Path
    work: Path | None = None
    render: RenderResult | None = None
    alignment: AlignmentResult | None = None
    focus_note: str | None = None
    """Une phrase sur la mise au point, seulement si un motif de netteté se répète d'une vue à
    l'autre (`quality.tilted_corner`)."""

    @property
    def full_rect(self) -> tuple[float, float, float, float] | None:
        """Plus grand rectangle entièrement couvert, en pixels de l'image maître."""
        if self.render is not None and self.render.full_rect is not None:
            return self.render.full_rect
        if self.alignment is not None and self.alignment.extent is not None:
            return self.alignment.extent.full_rect
        return None

    @property
    def report_path(self) -> Path | None:
        """Fiche de traitement (`<nom>_report.md`) à côté de l'image maître, si elle existe."""
        from scanassistant.stitching.sheet import sheet_paths

        path = sheet_paths(self.master)[0]
        return path if path.is_file() else None

    @property
    def joints_path(self) -> Path | None:
        if self.render is None or not self.render.joints_path:
            return None
        path = Path(self.render.joints_path)
        if not path.exists() and self.work is not None:
            path = self.work / path.name
        if not path.exists():
            path = self.master.with_name(path.name)
        return path if path.exists() else None

    @property
    def px_per_mm(self) -> float | None:
        if self.alignment is not None and self.alignment.scale.px_per_mm:
            return self.alignment.scale.px_per_mm
        return None

    @property
    def views_stitched(self) -> int | None:
        return len(self.render.views_rendered) if self.render is not None else None

    @property
    def views_set_aside(self) -> int:
        return len(self.alignment.unplaced) if self.alignment is not None else 0

    @property
    def seams(self) -> tuple[Seam, ...]:
        return self.alignment.seams if self.alignment is not None else ()


def open_stitched(path: Path) -> StitchedImage:
    """Ouvre `path` : image maître ou dossier de travail. `ValueError` (message court) si rien
    d'exploitable."""
    from scanassistant.utils.persistence import from_plain

    path = Path(path)
    if path.is_dir():
        work = path
        render = _read(work / RENDER_FILE, RenderResult, from_plain)
        if render is None:
            raise ValueError(msg("msg.stitch.no_render", file=RENDER_FILE, name=path.name))
        master = _locate(Path(render.out_path), work)
        if master is None:
            raise ValueError(msg("msg.stitch.no_master", name=Path(render.out_path).name))
    elif path.suffix.lower() in TIFF_SUFFIXES and path.is_file():
        master = path
        work = path.parent
        render = _read(work / RENDER_FILE, RenderResult, from_plain)
        if render is not None and Path(render.out_path).name != master.name:
            render = None
    else:
        raise ValueError(msg("msg.stitch.not_openable", name=path.name))
    alignment = _read(work / ALIGN_FILE, AlignmentResult, from_plain)
    return StitchedImage(
        master=master,
        work=work if (render is not None or alignment is not None) else None,
        render=render,
        alignment=alignment,
        focus_note=_focus_note(render),
    )


def _focus_note(render: RenderResult | None) -> str | None:
    corner = tilted_corner(render.sharpness) if render is not None else None
    return None if corner is None else t(f"image.focus_softer_{corner.replace(' ', '_')}")


def _locate(recorded: Path, work: Path) -> Path | None:
    for candidate in (recorded, work / recorded.name, work.parent / recorded.name):
        if candidate.is_file():
            return candidate
    return None


def _read(path: Path, cls, from_plain):  # noqa: ANN001
    if not path.is_file():
        return None
    try:
        return from_plain(cls, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, KeyError):
        return None
