"""Square frame of the `master` mode: proposal, bounds, and its stored form.

The frame is a square in the full-resolution coordinates of the developed
image (reference space). It is kept in `state.json` as fractions, so a
change of resolution or of file does not move it. No dependency on PySide6.
"""

from __future__ import annotations

from scanassistant.project.state import LastFrameState

ImageSize = tuple[int, int]  # width, height in pixels


def clamp_square(x: float, y: float, side: float, image: ImageSize) -> tuple[int, int, int]:
    """`(x, y, side)` in pixels: side at most the short side, square inside the image."""
    width, height = image
    side_px = max(1, min(round(side), width, height))
    x_px = max(0, min(round(x), width - side_px))
    y_px = max(0, min(round(y), height - side_px))
    return x_px, y_px, side_px


def initial_square(image: ImageSize, side_pct: float) -> tuple[int, int, int]:
    """Centered square, `side_pct` % of the short side."""
    width, height = image
    side = min(width, height) * side_pct / 100
    return clamp_square((width - side) / 2, (height - side) / 2, side, image)


def centered_square(cx: float, cy: float, side: float, image: ImageSize) -> tuple[int, int, int]:
    """`(x, y, side)` in pixels: square of `side` centered on `(cx, cy)`, kept inside the image.

    Bounded, the frame stays as close to the centre as the image allows: a side equal
    to the height leaves no vertical play.
    """
    return clamp_square(cx - side / 2, cy - side / 2, side, image)


def to_fractions(x: int, y: int, side: int, image: ImageSize) -> LastFrameState:
    """Stored form: x and y over the width and the height, the side over the short side."""
    width, height = image
    return LastFrameState(x=x / width, y=y / height, side=side / min(width, height))


def from_fractions(last: LastFrameState, image: ImageSize) -> tuple[int, int, int]:
    width, height = image
    return clamp_square(last.x * width, last.y * height, last.side * min(width, height), image)
