"""Square frame of the `master` mode centered on the detected coin.

The side follows the coin: its largest dimension plus a margin on each side, in
% of that dimension, so a small coin is not lost in a large frame. All the faces
of one inventory number share one side. Pure computation on a `CoinDetection`
in the pixels of the reference image; no dependency on PySide6.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from scanassistant.core.square_frame import ImageSize, centered_square
from scanassistant.imaging.coin_detect import CoinDetection

ACTION_CENTERED = "centered"
ACTION_REUSED = "reused"

# A face whose coin asks for a side more than this share above the number's current
# side raises that side (and the earlier faces follow).
GROWTH_TOLERANCE = 0.02


@dataclass(frozen=True)
class CenteringProposal:
    x: int
    y: int
    side: int
    action: str  # ACTION_CENTERED | ACTION_REUSED
    confidence: float = 1.0  # of the detection when centered
    reason: str = ""  # why the starting square is kept
    # True when this face's coin needs a larger side than the number's current one.
    raises_group_side: bool = False
    # Journal fields beyond the frame: the coin found, flags.
    details: dict[str, object] = field(default_factory=dict)

    @property
    def centered(self) -> bool:
        return self.action == ACTION_CENTERED


def measured_side(
    detection: CoinDetection, margin_pct: float, image_size: ImageSize
) -> tuple[int, bool]:
    """Side wanted for this coin, capped at the short side of the image.

    Returns `(side, limited)`; `limited` when the cap applied (margin reduced).
    """
    wanted = detection.diameter * (1 + 2 * margin_pct / 100)
    cap = min(image_size)
    side = max(1, round(wanted))
    return min(side, cap), side > cap


def coin_margin_px(detection: CoinDetection, x: int, y: int, side: int) -> float:
    """Smallest gap between the coin's bounding box and an edge of the frame
    (negative when the coin sticks out)."""
    radius = detection.diameter / 2
    return min(
        detection.cx - radius - x,
        x + side - (detection.cx + radius),
        detection.cy - radius - y,
        y + side - (detection.cy + radius),
    )


def propose_square(
    detection: CoinDetection | None,
    fallback: tuple[int, int, int],
    image_size: ImageSize,
    *,
    margin_pct: float,
    group_side: int | None = None,
    failure: str = "",
) -> CenteringProposal:
    """Square centered on the coin, bounded to the image.

    Side: the coin's own (`measured_side`) for the first face of a number, else the
    number's `group_side` unless this coin asks for more than `GROWTH_TOLERANCE` above.
    Without a confident detection (or with `failure` giving the reason), `fallback`
    is kept, with the number's side when it has one.
    """
    if detection is None or not detection.confident:
        reason = failure or (detection.reason if detection is not None else "no detection")
        fx, fy, fside = fallback
        if group_side is not None:
            fx, fy, fside = resized_square((fx, fy, fside), group_side, image_size)
        return CenteringProposal(fx, fy, fside, ACTION_REUSED, reason=reason)

    measured, limited = measured_side(detection, margin_pct, image_size)
    raises = group_side is not None and measured > group_side * (1 + GROWTH_TOLERANCE)
    side = measured if group_side is None or raises else group_side
    x, y, side = centered_square(detection.cx, detection.cy, side, image_size)
    details: dict[str, object] = {
        "coin_cx": round(detection.cx),
        "coin_cy": round(detection.cy),
        "coin_diameter_px": round(detection.diameter),
        "coin_confidence": detection.confidence,
        "side_measured_px": measured,
    }
    if limited:
        details["side_limited_to_image"] = True
    if group_side is not None and not raises:
        details["side_from_number"] = group_side
    if (x, y) != (round(detection.cx - side / 2), round(detection.cy - side / 2)):
        details["bounded_to_image"] = True
    if detection.diameter > side:
        details["coin_larger_than_frame"] = True
    return CenteringProposal(
        x,
        y,
        side,
        ACTION_CENTERED,
        confidence=detection.confidence,
        raises_group_side=raises,
        details=details,
    )


def resized_square(
    square: tuple[int, int, int], new_side: int, image_size: ImageSize
) -> tuple[int, int, int]:
    """Same centre, side `new_side`, bounded to the image."""
    x, y, side = square
    return centered_square(x + side / 2, y + side / 2, new_side, image_size)
