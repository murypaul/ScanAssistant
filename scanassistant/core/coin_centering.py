"""Square frame of the `master` mode centered on the detected coin.

The side follows the coin: its largest dimension plus a margin on each side, in
% of that dimension, so a small coin is not lost in a large frame. All the faces
of one inventory number share one side. A coin near the edge of its photo cannot
be centered with a wide margin: the number's side is then tightened, down to a
floor margin, and below that its faces are put at the same height in their
frames. Pure computation on a `CoinDetection` in the pixels of the reference
image; no dependency on PySide6.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from scanassistant.core.square_frame import ImageSize, centered_square, clamp_square
from scanassistant.i18n import msg
from scanassistant.imaging.coin_detect import CoinDetection

ACTION_CENTERED = "centered"
ACTION_REUSED = "reused"

# A face whose coin asks for a side more than this share above the number's current
# side raises that side (and the earlier faces follow).
GROWTH_TOLERANCE = 0.02
# Narrowest margin on each side of the coin, in % of its diameter, a frame is
# tightened to so that the coin can be centered.
FLOOR_MARGIN_PCT = 5.0
# At the shot, a side is not tightened by less than this share: the earlier faces
# of the number would be redone for a few pixels.
SHRINK_TOLERANCE = 0.005
# A side chosen by hand is raised for a coin it would cut by more than this share
# (detection noise), to the coin's diameter plus a hair.
_GRAZE_SHARE = 0.005
_WHOLE_COIN_SLACK = 1.01

Coin = tuple[CoinDetection, ImageSize]  # a confident detection and its image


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


def centred_fit(detection: CoinDetection, image_size: ImageSize) -> int:
    """Largest square that stays inside the image with the coin at its centre."""
    width, height = image_size
    reach = min(detection.cx, width - detection.cx, detection.cy, height - detection.cy)
    return max(1, int(2 * reach))


def tightened_side(side: int, coins: list[Coin], margin_pct: float) -> int:
    """`side`, or the largest smaller one with which every coin can be centered.

    Never below the floor margin around the largest coin (the margin asked for when
    it is narrower), and never larger than `side`.
    """
    fit = min(centred_fit(detection, size) for detection, size in coins)
    if side <= fit:
        return side
    largest = max(detection.diameter for detection, _ in coins)
    floor = round(largest * (1 + 2 * min(margin_pct, FLOOR_MARGIN_PCT) / 100))
    return max(fit, min(floor, side))


def side_holding(side: int, coins: list[Coin]) -> int:
    """`side`, or the smallest larger one that holds every coin entirely."""
    needed = side
    for detection, size in coins:
        short = min(size)
        if side < min(detection.diameter, short) * (1 - _GRAZE_SHARE):
            needed = max(needed, min(math.ceil(detection.diameter * _WHOLE_COIN_SLACK), short))
    return needed


def holding_square(
    square: tuple[int, int, int],
    side: int,
    coin: CoinDetection | None,
    image_size: ImageSize,
) -> tuple[int, int, int]:
    """`square` brought to `side` around its centre, moved no further than it takes
    to hold the whole coin."""
    x, y, side = resized_square(square, side, image_size)
    if coin is not None and coin.confident and side >= coin.diameter:
        radius = coin.diameter / 2
        x = min(max(x, math.ceil(coin.cx + radius - side)), math.floor(coin.cx - radius))
        y = min(max(y, math.ceil(coin.cy + radius - side)), math.floor(coin.cy - radius))
    return clamp_square(x, y, side, image_size)


def vertical_offsets(
    coins: list[Coin], side: int, margin_pct: float = FLOOR_MARGIN_PCT
) -> list[float]:
    """Height of each coin's centre inside its frame, the same for all faces as far
    as their photos allow: `side / 2` (centered) whenever every face can be.

    The floor margin above and below each coin comes first: a face is only moved off
    centre, to match the others, within what keeps it (or all its photo has).
    """
    floor_pct = min(margin_pct, FLOOR_MARGIN_PCT)
    ranges = []
    for detection, (_, height) in coins:
        # The frame stays in the photo and, when it can, holds the whole coin.
        lowest = max(detection.cy - (height - side), 0.0)
        highest = min(detection.cy, float(side))
        radius = detection.diameter / 2
        # Half a pixel of slack: the side is a whole number.
        floor = max(detection.diameter * floor_pct / 100 - 0.5, 0.0)
        above = min(floor, max(detection.cy - radius, 0.0))
        below = min(floor, max(height - detection.cy - radius, 0.0))
        for top, bottom in ((above, below), (0.0, 0.0)):  # else: at least whole
            low, high = max(lowest, radius + top), min(highest, side - radius - bottom)
            if low <= high:
                lowest, highest = low, high
                break
        ranges.append((lowest, highest))
    lowest_all = max(low for low, _ in ranges)
    highest_all = min(high for _, high in ranges)
    if lowest_all <= highest_all:
        target = min(max(side / 2, lowest_all), highest_all)
    else:
        target = (lowest_all + highest_all) / 2  # the smallest gap between the faces
    return [min(max(target, low), high) for low, high in ranges]


def coin_square(
    detection: CoinDetection, side: int, image_size: ImageSize, offset_y: float | None = None
) -> tuple[int, int, int]:
    """Square of `side` around the coin, inside the image; `offset_y` places the
    coin's centre that far below the top of the frame (centered without it)."""
    if offset_y is None:
        return centered_square(detection.cx, detection.cy, side, image_size)
    return clamp_square(detection.cx - side / 2, detection.cy - offset_y, side, image_size)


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
    fixed_side: bool = False,
    offset_y: float | None = None,
    failure: str = "",
) -> CenteringProposal:
    """Square centered on the coin, bounded to the image.

    Side: the coin's own (`measured_side`), tightened if the coin cannot be centered
    with it, for the first face of a number; else the number's `group_side` unless this
    coin asks for more than `GROWTH_TOLERANCE` above (never with `fixed_side`: the
    caller has settled the number's side). `offset_y` (see `coin_square`) keeps the
    faces of a number at the same height.
    Without a confident detection (or with `failure` giving the reason), `fallback`
    is kept, with the number's side when it has one.
    """
    if detection is None or not detection.confident:
        reason = failure or (
            detection.reason if detection is not None else msg("msg.coin.no_detection")
        )
        fx, fy, fside = fallback
        if group_side is not None:
            fx, fy, fside = resized_square((fx, fy, fside), group_side, image_size)
        return CenteringProposal(fx, fy, fside, ACTION_REUSED, reason=reason)

    measured, limited = measured_side(detection, margin_pct, image_size)
    raises = (
        group_side is not None and not fixed_side and measured > group_side * (1 + GROWTH_TOLERANCE)
    )
    if group_side is None or raises:
        side = (
            measured
            if fixed_side
            else tightened_side(measured, [(detection, image_size)], margin_pct)
        )
    else:
        side = group_side
    x, y, side = coin_square(detection, side, image_size, offset_y)
    details: dict[str, object] = {
        "coin_cx": round(detection.cx),
        "coin_cy": round(detection.cy),
        "coin_diameter_px": round(detection.diameter),
        "image_size": list(image_size),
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
