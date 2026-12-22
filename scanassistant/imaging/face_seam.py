"""Blends the background where the two faces of an obverse + reverse view meet.

The two photos rarely give the background the same shade: the step is measured
row by row and channel by channel on the columns next to the seam, and half of
it is taken up on each side, fading out before the coin. The coin's pixels are
never changed. No dependency on PySide6.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from scanassistant.imaging.coin_detect import CoinDetection, coin_silhouette, detect_coin

_MAX_BAND = 0.3  # widest correction on each side, share of the face's width
_REACH = 0.92  # share of the background between seam and coin the fade may cover
_MIN_GAP = 0.015  # closer than this to the seam (share of the width): sharp seam
_EDGE_COLUMNS = 1 / 60  # width of the strip the step is measured on
_SMOOTH_ROWS = 1 / 50  # vertical smoothing of the step, share of the height
_RADIUS_SLACK = 1.03  # the coin's circle, widened against detection error
# Above these (8-bit levels) the backgrounds differ too much to be evened out.
_MAX_MEAN_STEP = 20.0
_MAX_STEP = 40.0
_CHUNK_ROWS = 256

COIN_NOT_FOUND = "coin_not_found"
COIN_NEAR_SEAM = "coin_near_seam"
BACKGROUND_DIFFERS = "background_differs"


@dataclass(frozen=True)
class SeamOutcome:
    blended: bool
    reason: str = ""  # why the seam was left sharp
    step_before: float = 0.0  # mean difference of the backgrounds at the seam
    step_after: float = 0.0


def blend_seam(
    left: np.ndarray,
    right: np.ndarray,
    left_coin: CoinDetection | None = None,
    right_coin: CoinDetection | None = None,
) -> SeamOutcome:
    """Evens out, in place, the background on both sides of the seam between `left`
    and `right` (same shape, uint8). The coins are in each face's own pixels; a
    face without one is searched, and the seam stays sharp if none is sure."""
    height, width = left.shape[:2]
    gaps = []
    for face, coin, at_right in ((left, left_coin, True), (right, right_coin, False)):
        gap = _gap_to_coin(face, coin, seam_at_right=at_right)
        if gap is None:
            return SeamOutcome(False, COIN_NOT_FOUND)
        gaps.append(gap)
    closest = min(float(gap.min()) for gap in gaps)
    if closest < _MIN_GAP * width:
        return SeamOutcome(False, COIN_NEAR_SEAM)

    columns = max(4, min(round(width * _EDGE_COLUMNS), int(closest / 2)))
    step = _step(left, right, columns)
    before = float(np.abs(step).mean())
    if before > _MAX_MEAN_STEP or float(np.abs(step).max()) > _MAX_STEP:
        return SeamOutcome(False, BACKGROUND_DIFFERS, before, before)
    rng = np.random.default_rng(0)
    # The strips are views ordered from the seam outwards.
    _fade(left[:, ::-1], step / 2, _band(gaps[0], width), rng)
    _fade(right, -step / 2, _band(gaps[1], width), rng)
    return SeamOutcome(True, "", before, float(np.abs(_step(left, right, columns)).mean()))


def _step(left: np.ndarray, right: np.ndarray, columns: int) -> np.ndarray:
    """Right minus left background at the seam, `(height, channels)`, smoothed."""
    height = left.shape[0]

    def edge(strip: np.ndarray) -> np.ndarray:
        values = np.median(strip.reshape(height, columns, -1), axis=1).astype(np.float32)
        smooth = cv2.GaussianBlur(
            values,
            (1, 0),
            sigmaX=0.1,
            sigmaY=height * _SMOOTH_ROWS,
            borderType=cv2.BORDER_REPLICATE,
        )
        return smooth.reshape(height, -1)

    return edge(right[:, :columns]) - edge(left[:, -columns:])


def _gap_to_coin(
    face: np.ndarray, coin: CoinDetection | None, *, seam_at_right: bool
) -> np.ndarray | None:
    """Background width, row by row, between the seam and the coin; `None` when the
    coin is not known. The silhouette seen in the face, when there is one, narrows
    what the journaled circle gives (coins are not all round)."""
    height, width = face.shape[:2]
    rgb = face if face.ndim == 3 else cv2.cvtColor(face, cv2.COLOR_GRAY2RGB)
    silhouette = coin_silhouette(rgb)
    if coin is None:
        found = detect_coin(rgb)
        if not found.confident:
            return None
        coin = found
    radius = coin.diameter / 2 * _RADIUS_SLACK
    rows = np.arange(height) + 0.5
    chord = np.sqrt(np.maximum(radius**2 - (rows - coin.cy) ** 2, 0.0))
    reach = width - (coin.cx + chord) if seam_at_right else coin.cx - chord
    gap = np.where(chord > 0, reach, float(width))
    if silhouette is not None:
        mask = silhouette[:, ::-1] if seam_at_right else silhouette
        seen = np.where(mask.any(axis=1), mask.argmax(axis=1), mask.shape[1])
        scale = width / mask.shape[1]
        source = np.minimum((rows * mask.shape[0] / height).astype(int), mask.shape[0] - 1)
        # One column of the small mask of safety.
        gap = np.minimum(gap, np.maximum(seen[source] - 1, 0) * scale)
    return np.clip(gap, 0.0, float(width))


def _band(gap: np.ndarray, width: int) -> np.ndarray:
    """Width of the fade on each row: short of the coin, and narrowing gradually
    above and below it (never wider than the row allows)."""
    band = np.minimum(gap * _REACH, width * _MAX_BAND).astype(np.float32)
    radius = max(1, len(band) // 40)
    size = 2 * radius + 1
    narrowed = cv2.erode(band.reshape(-1, 1), np.ones((size, 1), np.uint8))
    smooth = cv2.blur(narrowed, (1, size), borderType=cv2.BORDER_REPLICATE)
    return np.minimum(smooth.ravel(), band)


def _fade(face: np.ndarray, shift: np.ndarray, band: np.ndarray, rng: np.random.Generator) -> None:
    """Adds `shift` (per row and channel) to the columns next to the seam (column 0),
    fading to nothing at `band`. Writes into `face`, only where the weight is not nil."""
    reach = min(int(np.ceil(band.max())), face.shape[1])
    if reach <= 0:
        return
    distance = np.arange(reach, dtype=np.float32) + 0.5
    for top in range(0, face.shape[0], _CHUNK_ROWS):
        rows = slice(top, top + _CHUNK_ROWS)
        widths = np.maximum(band[rows], 1e-6)[:, None]
        t = np.clip(1.0 - distance[None, :] / widths, 0.0, 1.0)
        weight = (t * t * (3.0 - 2.0 * t))[:, :, None]
        strip = face[rows, :reach]
        values = strip.reshape(strip.shape[0], reach, -1)
        # Dither: no banding in the smooth background.
        noise = rng.random(values.shape, dtype=np.float32)
        corrected = np.floor(values + weight * shift[rows][:, None, :].astype(np.float32) + noise)
        np.clip(corrected, 0, 255, out=corrected)
        result = np.where(weight > 0, corrected, values).astype(np.uint8)
        strip[...] = result.reshape(strip.shape)
