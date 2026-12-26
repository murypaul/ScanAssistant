"""Rendu du JPEG positif d'une image, commun à l'export de capture (`core.export_runner`) et à la
passe de finalisation (`core.positive_finalize_runner`).

Sans état : appelable depuis plusieurs fils à la fois.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from scanassistant.core.queue import ContentFrameOutcome, ExportContext
from scanassistant.imaging import print_engine
from scanassistant.imaging.geometry import FrameGeometry, apply_geometry
from scanassistant.imaging.jpeg_io import write_jpeg_positive
from scanassistant.imaging.raw import RawDecoder
from scanassistant.project import positive_linear_cache
from scanassistant.project.campaign import Campaign
from scanassistant.project.layout import CampaignPaths


@dataclass(frozen=True)
class PositiveRender:
    path: Path
    print_result: print_engine.PrintResult
    content_frame: ContentFrameOutcome


def render_positive_jpeg(
    name: str,
    context: ExportContext,
    *,
    decoder: RawDecoder,
    campaign: Campaign,
    paths: CampaignPaths,
) -> PositiveRender:
    """Développe le RAW en linéaire, rend le positif, alimente le cache linéaire de l'écran de
    réglage et écrit `JPEG_POSITIVE/<NAME><suffix>.jpg`."""
    positive_cfg = campaign.exports.jpeg_positive
    framing = campaign.framing
    frame = FrameGeometry(
        x=context.x,
        y=context.y,
        width=context.width,
        height=context.height,
        angle_deg=context.angle_deg,
    )
    overrides = print_engine.ManualPrintOverrides(
        dmin=context.manual_print_dmin,
        exposure_shift=context.manual_print_exposure_shift,
        contrast=context.manual_print_contrast,
        paper_black=context.manual_print_paper_black,
        paper_soft_clip=context.manual_print_paper_soft_clip,
        content_frame=context.manual_print_content_frame,
        content_frame_angle_deg=context.manual_print_content_frame_angle_deg,
    )
    final_width, final_height = framing.final_dimensions_px
    final_dimensions_px = (final_width, final_height)
    user_wb = campaign.imaging.white_balance
    # Relevée avant le décodage : un RAW remplacé pendant le rendu ne doit pas prêter son
    # empreinte aux pixels de l'ancien.
    fingerprint = positive_linear_cache.DecodeFingerprint.for_decode(
        raw_path=context.raw_path,
        frame=frame,
        rotation_deg=context.rotation_deg,
        size_mode=framing.size_mode,
        final_dimensions_px=final_dimensions_px,
        white_balance=user_wb,
    )
    # Décodé ici, et non par `print_engine.render_print` qui masque le tableau intermédiaire :
    # le décodage RAW linéaire (l'essentiel du temps de rendu) alimente aussi le cache de
    # l'écran de réglage, qui n'a alors pas à le refaire.
    development = decoder.develop(context.raw_path, user_wb=user_wb, linear=True)
    geometry = apply_geometry(
        development.pixels,
        frame,
        rotation_deg=context.rotation_deg,
        size_mode=framing.size_mode,
        final_dimensions_px=final_dimensions_px,
    )
    # Les codes 16 bits restent tels quels : le rendu les lit par tables, sans copie flottante.
    linear = print_engine.linear_input(geometry.pixels)
    frame_in_output = geometry.frame_in_output
    del development, geometry  # le développement pleine image n'a plus d'usage
    result = print_engine.render_print_from_linear(
        linear,
        frame_in_output,
        overrides=overrides,
        horizontal_flip=positive_cfg.horizontal_flip,
    )
    support_height, support_width = result.support_shape
    cx, cy, cw, ch = result.content_frame
    fraction = (
        (cx / support_width, cy / support_height, cw / support_width, ch / support_height)
        if support_width > 0 and support_height > 0
        else None
    )
    # Seule une détection automatique va dans le cache : un cadre confirmé par l'opérateur
    # (source "manual") y serait relu plus tard comme une détection.
    automatic = overrides.content_frame is None
    positive_linear_cache.save(
        paths,
        name,
        linear,
        frame_in_output,
        fingerprint,
        content_frame=fraction if automatic else None,
        content_mask_source=result.content_mask_source if automatic else None,
    )
    path = paths.jpeg_positive_dir / f"{name}{positive_cfg.suffix}.jpg"
    write_jpeg_positive(
        result.pixels,
        path,
        quality=positive_cfg.quality,
        long_edge_px=positive_cfg.long_edge_px,
    )
    support_area = support_width * support_height
    content_frame = ContentFrameOutcome(
        x=cx,
        y=cy,
        width=cw,
        height=ch,
        fill=1.0,
        area_ratio=(cw * ch) / support_area if support_area > 0 else 0.0,
        source="manual" if result.content_mask_source == "manual" else "auto",
        tonal_flagged=result.flagged,
        fraction=fraction,
        angle_deg=result.content_frame_angle_deg,
    )
    return PositiveRender(path=path, print_result=result, content_frame=content_frame)
