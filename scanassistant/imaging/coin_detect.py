"""Detection of a coin (or any round object) lying on a plain dark background.

Built for the `master` mode: the square frame is centered on the object
instead of being carried over from the previous image. Works on the camera's
embedded preview, downscaled: no RAW development, a few tens of milliseconds.

The object need not be round (scalloped, polygonal, holed, irregular): its
centre is the centroid of its filled convex silhouette, never a forced circle.
Method: the background colour is the median Lab colour of the four edge
bands, its dispersion a robust estimate (MAD). A pixel belongs to the object
when its colour is far from the background **and** it is not darker than the
background (the cast shadow and a black pad under the coin stay out).
The mask is closed (which also fills holes), opened (thin reflections and
dust leave), reduced to its largest component and to its convex hull (a dark
notch on the rim is filled). The confidence judges how cleanly the object
separates from the background, never its roundness: it is the minimum of
independent checks (see `CoinDetection.components`), each 1 while the
measure is within what a clean detection shows and 0 beyond.

No dependency on PySide6.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from scanassistant.i18n import msg
from scanassistant.imaging.preview import Preview

WORKING_LONG_EDGE_PX = 1500
_BAND_FRACTION = 0.015  # edge bands: share of the long edge
_BLUR_SIGMA_PX = 2.0
_COLOUR_THRESHOLD = 6.0  # robust standard deviations from the background colour
_DARKER_LIMIT = -4.0  # robust standard deviations of lightness below the background
_CLOSE_FRACTION = 0.017  # closing kernel, share of the long edge
_ERODE_PX = 5  # compensates the edge shift of the blur (`_BLUR_SIGMA_PX`)
_OPEN_FRACTION = 0.02  # opening kernel, share of the long edge
_MIN_SPREAD = 1.0

# Plausible object: diameter as a share of the short side of the image.
_MIN_DIAMETER_FRACTION = 0.08
_MAX_DIAMETER_FRACTION = 0.97

DEFAULT_BUDGET_S = 2.0  # far above the 0.1 s measured: a guard, not a tuning

CONFIDENT = 0.6  # at or above: the centre is trusted


@dataclass(frozen=True)
class CoinDetection:
    """A detected circle, in pixels of the image given to `detect_coin`."""

    cx: float
    cy: float
    diameter: float
    confidence: float
    reason: str = ""  # why the confidence is low ("" when confident)
    components: dict[str, float] = field(default_factory=dict)

    @property
    def confident(self) -> bool:
        return self.confidence >= CONFIDENT

    def scaled(self, factor: float) -> CoinDetection:
        """Same detection in a space `factor` times larger (preview -> reference)."""
        return CoinDetection(
            cx=self.cx * factor,
            cy=self.cy * factor,
            diameter=self.diameter * factor,
            confidence=self.confidence,
            reason=self.reason,
            components=self.components,
        )


def detect_coin_in_preview(preview: Preview) -> tuple[CoinDetection, tuple[int, int]]:
    """Detection in the pixels of the developed reference image, with that image's size."""
    detection = detect_coin(preview.pixels).scaled(preview.scale_factor)
    return detection, preview.reference_size


def _failure(reason: str, components: dict[str, float] | None = None) -> CoinDetection:
    return CoinDetection(0.0, 0.0, 0.0, 0.0, reason, components or {})


def detect_coin(
    pixels: np.ndarray,
    *,
    long_edge_px: int = WORKING_LONG_EDGE_PX,
    budget_s: float = DEFAULT_BUDGET_S,
) -> CoinDetection:
    """Detects the object in an RGB uint8 image `(H, W, 3)`.

    Past `budget_s` (checked between the steps) the detection gives up with
    `reason == "over budget"` rather than hold up what waits for it.

    The result is in the pixels of `pixels`: `diameter` is the larger side of
    the silhouette's bounding box. A confidence below `CONFIDENT` comes with
    a `reason`; `confidence == 0` means nothing usable was found.
    """
    if pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.dtype != np.uint8:
        raise ValueError("expected an (H, W, 3) uint8 image")
    height, width = pixels.shape[:2]
    if min(height, width) < 64:
        return _failure(msg("msg.coin.image_too_small"))

    deadline = time.perf_counter() + budget_s
    ratio = min(1.0, long_edge_px / max(height, width))
    small = (
        cv2.resize(pixels, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
        if ratio < 1.0
        else pixels
    )
    found = _object_mask(small)
    if found is None:
        return _failure(msg("msg.coin.no_object"))
    mask, contrast = found
    if time.perf_counter() > deadline:
        return _failure(msg("msg.coin.over_budget"))

    picked = _largest_component(mask)
    if picked is None:
        return _failure(msg("msg.coin.no_object"))
    component, touches_border, share_of_mask = picked
    contours, _ = cv2.findContours(component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return _failure(msg("msg.coin.no_object"))
    contour = max(contours, key=cv2.contourArea)
    if len(contour) < 8:
        return _failure(msg("msg.coin.no_object"))
    hull = cv2.convexHull(contour)
    hull_area = float(cv2.contourArea(hull))
    if hull_area <= 0:
        return _failure(msg("msg.coin.no_object"))
    # Filled silhouette: interior holes count as object.
    area = float(cv2.contourArea(contour))
    moments = cv2.moments(hull)
    cx = moments["m10"] / moments["m00"]
    cy = moments["m01"] / moments["m00"]
    x, y, w, h = cv2.boundingRect(hull)
    diameter = float(max(w, h))

    small_h, small_w = small.shape[:2]
    components = {
        # One clean blob: nothing else of comparable size in the mask.
        "single": _ramp(share_of_mask, 0.7, 0.95),
        # Object against background: median colour distance inside the object.
        "contrast": _ramp(contrast, _COLOUR_THRESHOLD, 1.25 * _COLOUR_THRESHOLD),
        # Silhouette against its hull: a rim that fades into the background.
        "solidity": _ramp(area / hull_area, 0.6, 0.8),
        "size": _size_score(diameter / min(small_h, small_w)),
        # A mask running into the image border is cut or merged with something.
        "border": 0.0 if touches_border else 1.0,
    }
    weakest = min(components, key=lambda key: components[key])
    confidence = components[weakest]
    return CoinDetection(
        cx=cx / ratio,
        cy=cy / ratio,
        diameter=diameter / ratio,
        confidence=round(confidence, 3),
        reason="" if confidence >= CONFIDENT else msg(f"msg.coin.low_{weakest}"),
        components={key: round(value, 3) for key, value in components.items()},
    )


def coin_silhouette(
    pixels: np.ndarray, *, long_edge_px: int = WORKING_LONG_EDGE_PX
) -> np.ndarray | None:
    """Filled convex outline of the object in an RGB uint8 image, as a boolean mask
    whose long edge is at most `long_edge_px`; `None` when nothing stands out."""
    ratio = min(1.0, long_edge_px / max(pixels.shape[:2]))
    small = (
        cv2.resize(pixels, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
        if ratio < 1.0
        else pixels
    )
    found = _object_mask(small)
    picked = _largest_component(found[0]) if found is not None else None
    if picked is None:
        return None
    contours, _ = cv2.findContours(picked[0], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    filled = np.zeros(small.shape[:2], np.uint8)
    cv2.fillConvexPoly(filled, cv2.convexHull(max(contours, key=cv2.contourArea)), 1)
    return filled.astype(bool)


def _ramp(value: float, low: float, high: float) -> float:
    """0 at or below `low`, 1 at or above `high`, linear between."""
    if high <= low:
        return 1.0 if value >= high else 0.0
    return float(min(1.0, max(0.0, (value - low) / (high - low))))


def _size_score(diameter_fraction: float) -> float:
    if diameter_fraction < _MIN_DIAMETER_FRACTION or diameter_fraction > _MAX_DIAMETER_FRACTION:
        return 0.0
    return 1.0


def _object_mask(small: np.ndarray) -> tuple[np.ndarray, float] | None:
    """Binary mask (uint8, 0/255) of the pixels that stand out from the background,
    and the median colour distance (robust deviations) inside it."""
    height, width = small.shape[:2]
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
    band = max(4, round(max(height, width) * _BAND_FRACTION))
    edges = np.concatenate(
        [
            lab[:band].reshape(-1, 3),
            lab[-band:].reshape(-1, 3),
            lab[:, :band].reshape(-1, 3),
            lab[:, -band:].reshape(-1, 3),
        ]
    )
    background = np.median(edges, axis=0)
    spread = np.median(np.abs(edges - background), axis=0) * 1.4826 + _MIN_SPREAD
    distance = np.sqrt((((lab - background) / spread) ** 2).sum(axis=2))
    lightness = (lab[..., 0] - background[0]) / spread[0]
    distance = cv2.GaussianBlur(distance, (0, 0), _BLUR_SIGMA_PX)
    lightness = cv2.GaussianBlur(lightness, (0, 0), _BLUR_SIGMA_PX)
    selected = (distance > _COLOUR_THRESHOLD) & (lightness > _DARKER_LIMIT)
    if not selected.any():
        return None
    long_edge = max(height, width)
    close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(long_edge * _CLOSE_FRACTION),) * 2)
    opening = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(long_edge * _OPEN_FRACTION),) * 2)
    mask = selected.astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, close)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, opening)
    # The blur that steadies the threshold also pushes the edge out by about its sigma.
    mask = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_ERODE_PX,) * 2))
    if not mask.any():
        return None
    return mask, float(np.median(distance[mask > 0]))


def _odd(size: float) -> int:
    return max(3, round(size)) | 1


def _largest_component(mask: np.ndarray) -> tuple[np.ndarray, bool, float] | None:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count < 2:
        return None
    areas = stats[1:, cv2.CC_STAT_AREA]
    index = 1 + int(np.argmax(areas))
    x, y, w, h = (int(v) for v in stats[index][:4])
    height, width = mask.shape
    touches = x <= 0 or y <= 0 or x + w >= width or y + h >= height
    return (labels == index).astype(np.uint8) * 255, touches, float(areas.max() / areas.sum())
