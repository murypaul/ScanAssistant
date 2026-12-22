"""Obverse + reverse view: two exported TIFF side by side in one JPEG.

No space between the faces, no added background, no scaling, rotation or mirror:
the two faces keep the pixels of their own export, except, when asked, the
background next to the seam (`imaging.face_seam`). No dependency on PySide6.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import tifffile
from PIL import Image

from scanassistant.imaging.coin_detect import CoinDetection
from scanassistant.imaging.face_seam import SeamOutcome, blend_seam
from scanassistant.imaging.jpeg_io import icc_bytes, write_jpeg_atomic
from scanassistant.journal.techlog import get_logger


def face_size(path: Path) -> tuple[int, int]:
    """(width, height) of a face TIFF, read from its header only."""
    with tifffile.TiffFile(path) as tif:
        shape = tif.pages[0].shape
    return (int(shape[1]), int(shape[0]))


def _read_face(path: Path) -> np.ndarray:
    """The face as 8-bit pixels, reduced the same way as the JPEG master."""
    pixels = tifffile.imread(path)
    if pixels.ndim == 3 and pixels.shape[2] != 3:
        raise ValueError(f"{path.name} is not a gray or RGB image")
    if pixels.ndim not in (2, 3):
        raise ValueError(f"{path.name} is not a gray or RGB image")
    if pixels.dtype == np.uint16:
        return (pixels // 257).astype(np.uint8)
    if pixels.dtype != np.uint8:
        raise ValueError(f"{path.name} has an unsupported pixel type ({pixels.dtype})")
    return pixels


def assemble_faces(
    obverse: Path,
    reverse: Path,
    destination: Path,
    *,
    quality: int,
    subsampling: str | None,
    blend: bool = False,
    coins: tuple[CoinDetection | None, CoinDetection | None] = (None, None),
    on_seam: Callable[[SeamOutcome], None] | None = None,
) -> tuple[int, int]:
    """Writes `destination` (obverse left, reverse right) and returns its (width, height).

    The two faces must have the same size (the caller checks `face_size` first).
    The write goes through a temporary file and a replacement. With `blend`, the
    background at the seam is evened out, around the `coins` (each in its face's
    pixels; looked for when not given); whatever goes wrong there leaves a sharp
    seam, never a missing view. `on_seam` receives what was done.
    """
    left = _read_face(obverse)
    right = _read_face(reverse)
    if left.shape != right.shape:
        raise ValueError("the two faces differ in size or colour layout")
    if blend:
        left = left if left.flags.writeable else left.copy()
        right = right if right.flags.writeable else right.copy()
        try:
            outcome = blend_seam(left, right, *coins)
        except Exception as exc:
            get_logger().exception("blending the seam of %s failed", destination.name)
            outcome = SeamOutcome(False, f"{type(exc).__name__}: {exc}")
            left, right = _read_face(obverse), _read_face(reverse)  # half corrected
        if on_seam is not None:
            on_seam(outcome)
    joined = np.hstack((left, right))
    del left, right
    gray = joined.ndim == 2
    image = Image.fromarray(joined, mode="L" if gray else "RGB")
    try:
        write_jpeg_atomic(
            image,
            destination,
            quality=quality,
            icc_profile=icc_bytes("gray" if gray else "srgb"),
            subsampling=subsampling,
        )
    except BaseException:
        destination.with_name(destination.name + ".tmp").unlink(missing_ok=True)
        raise
    return (image.width, image.height)
