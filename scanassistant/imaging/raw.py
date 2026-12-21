"""RAW decoding: interface + `rawpy` implementation.

`RawDecoder` isolates every dependency on `rawpy`/LibRaw behind a minimal
interface (thumbnail extraction, full-frame fallback) so a test double can
stand in without a real RAW file. Normalization (JPEG/bitmap decoding,
orientation, scale factor) lives in `imaging.preview`, not here: this
module only talks to LibRaw.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np

from scanassistant.imaging.highlights import HighlightStats, measure_highlights

ThumbFormat = Literal["jpeg", "bitmap", "none"]


@dataclass(frozen=True)
class RawDevelopment:
    """Full 16-bit development, in reference space.

    `pixels`: RGB16 array (H, W, 3), orientation already applied (default
    behavior of `rawpy.postprocess`, `user_flip=None`) — same reference
    space as `imaging.preview.Preview`.
    """

    pixels: np.ndarray


@dataclass(frozen=True)
class SourceProbe:
    """Dimensions de l'image développée et balance des blancs choisie par le boîtier
    (`[R, G1, B, G2]`, `None` pour une source raster), sans développer les pixels."""

    width: int
    height: int
    camera_wb: tuple[float, ...] | None = None


@dataclass(frozen=True)
class RawThumbnail:
    """Raw thumbnail (or full-frame fallback) as returned by the decoder.

    `data`: JPEG bytes (format == "jpeg"), or contiguous RGB8 bytes,
    width×height×3 (format == "bitmap"), empty if "none". `flip` is
    LibRaw's rotation code (`sizes.flip`: 0 = none, 3 = 180°, 5 = 90° CCW,
    6 = 90° CW) to apply to reach reference space.
    """

    format: ThumbFormat
    data: bytes = b""
    width: int = 0
    height: int = 0
    flip: int = 0
    reference_width: int = 0
    reference_height: int = 0


class RawDecoder(Protocol):
    """Test doubles can implement this instead."""

    def read_thumbnail(self, path: Path) -> RawThumbnail:
        """Embedded thumbnail (`rawpy.extract_thumb()`)."""
        ...

    def read_full_preview(self, path: Path, *, user_wb: list[float] | None = None) -> RawThumbnail:
        """Fallback: thumbnail missing or under 1024 px on the long edge, or
        the session has a `user_wb` to reflect (the embedded thumbnail is
        the camera's own JPEG rendering, already fixed to whatever white
        balance the camera itself used — it can't be recolored after the
        fact)."""
        ...

    def develop(
        self,
        path: Path,
        *,
        user_wb: list[float] | None = None,
        linear: bool = False,
        gamma: tuple[float, float] | None = None,
        fixed_scale: bool = False,
    ) -> RawDevelopment:
        """Full development (`rawpy.postprocess`).

        `gamma`: `(power, toe slope)` of the output curve; `None` keeps
        LibRaw's default (BT.709, which renders an sRGB-tagged file
        8 to 16 codes darker than the sRGB curve, `(2.4, 12.92)`). Ignored
        with `linear`.

        `user_wb`: `[R, G1, B, G2]` multipliers overriding the camera's own
        white balance (`use_camera_wb=True`) when given.

        `linear`: skips the camera-to-sRGB color matrix and the display
        gamma curve (`output_color=raw`, `gamma=(1,1)`) instead of the
        normal sRGB/gamma-encoded output. A channel ratio measured on the
        normal output isn't a valid `user_wb` multiplier — the color matrix
        mixes channels and the gamma curve is non-linear, so a ratio taken
        after either one doesn't correspond to the linear-domain scaling
        `user_wb` actually applies. Only `imaging.white_balance` needs this;
        real exports (`imaging.master`) always want the normal output.

        `fixed_scale`: no automatic adjustment of the white level from the
        image content (`adjust_maximum_thr=0`), so that every view of a series
        keeps the same scale: the development used for stitching, where
        views are compared with each other.
        """
        ...


def _reference_size(raw: Any) -> tuple[int, int]:
    """`raw.sizes.width/height` are pre-flip, sensor-space dimensions —
    swapped here for a 90°/270° rotation (`flip` 5 or 6) so the result
    describes the post-rotation reference space instead: the same space
    `pixels` (post `_apply_orientation`) and `RawDevelopment.pixels`
    (rawpy's own flip already applied by `postprocess`) are both in.
    """
    width, height = raw.sizes.width, raw.sizes.height
    if raw.sizes.flip in (5, 6):
        return height, width
    return width, height


class RawpyDecoder:
    """Production implementation (rawpy/LibRaw)."""

    def read_thumbnail(self, path: Path) -> RawThumbnail:
        import rawpy

        with rawpy.imread(str(path)) as raw:
            reference_width, reference_height = _reference_size(raw)
            flip = raw.sizes.flip
            try:
                thumb = raw.extract_thumb()
            except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
                return RawThumbnail(
                    format="none",
                    flip=flip,
                    reference_width=reference_width,
                    reference_height=reference_height,
                )

            if thumb.format is rawpy.ThumbFormat.JPEG:
                assert isinstance(thumb.data, bytes)
                return RawThumbnail(
                    format="jpeg",
                    data=thumb.data,
                    flip=flip,
                    reference_width=reference_width,
                    reference_height=reference_height,
                )

            assert isinstance(thumb.data, np.ndarray)
            height, width = thumb.data.shape[:2]
            return RawThumbnail(
                format="bitmap",
                data=thumb.data.tobytes(),
                width=width,
                height=height,
                flip=flip,
                reference_width=reference_width,
                reference_height=reference_height,
            )

    def read_full_preview(self, path: Path, *, user_wb: list[float] | None = None) -> RawThumbnail:
        import rawpy

        with rawpy.imread(str(path)) as raw:
            # Read before `postprocess`: `half_size=True` mutates `raw.sizes`
            # in place to the halved output dimensions, so reading it after
            # the call silently collapses `reference_width`/`reference_height`
            # to the half-size preview's own dimensions instead of the
            # sensor's full reference size.
            reference_width, reference_height = _reference_size(raw)
            flip = raw.sizes.flip
            rgb = raw.postprocess(
                half_size=True,
                output_bps=8,
                use_camera_wb=user_wb is None,
                user_wb=user_wb,
                no_auto_bright=True,
                user_flip=0,  # rotation applied by the caller via `flip`;
                # without this, `user_flip=None` (default) would rotate the image twice.
            )
            height, width = rgb.shape[:2]
            return RawThumbnail(
                format="bitmap",
                data=rgb.tobytes(),
                width=width,
                height=height,
                flip=flip,
                reference_width=reference_width,
                reference_height=reference_height,
            )

    def probe(self, path: Path) -> SourceProbe:
        import rawpy

        with rawpy.imread(str(path)) as raw:
            width, height = _reference_size(raw)
            wb = tuple(float(v) for v in raw.camera_whitebalance)
            return SourceProbe(width, height, wb)

    def measure_highlights(self, path: Path) -> HighlightStats:
        """Part des photosites saturés par canal, mesurée sur la mosaïque brute."""
        import rawpy

        with rawpy.imread(str(path)) as raw:
            return measure_highlights(raw)

    def develop(
        self,
        path: Path,
        *,
        user_wb: list[float] | None = None,
        linear: bool = False,
        gamma: tuple[float, float] | None = None,
        fixed_scale: bool = False,
    ) -> RawDevelopment:
        import rawpy

        with rawpy.imread(str(path)) as raw:
            rgb = raw.postprocess(
                use_camera_wb=user_wb is None,
                user_wb=user_wb,
                no_auto_bright=True,
                **({"adjust_maximum_thr": 0.0} if fixed_scale else {}),
                output_bps=16,
                output_color=rawpy.ColorSpace.raw if linear else rawpy.ColorSpace.sRGB,
                **({"gamma": (1, 1)} if linear else {"gamma": gamma} if gamma else {}),
            )
            return RawDevelopment(pixels=rgb)
