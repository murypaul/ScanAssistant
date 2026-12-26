"""Lecture d'une vue : développement linéaire, points SIFT plafonnés, vignette de présélection.

Les résultats vont dans le dossier de travail (descripteurs en octets : ceux de
SIFT sont des entiers de 0 à 255, donc rien n'est perdu et la taille est
divisée par quatre). Un travailleur ne garde en mémoire qu'une vue à la fois.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from scanassistant.imaging.decoders import default_decoder
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching.model import ViewStats
from scanassistant.stitching.params import READ_FIELDS, AnalysisParams
from scanassistant.utils.cv_threads import opencv_threads
from scanassistant.utils.memory import peak_rss_bytes
from scanassistant.utils.workcache import WorkCache, content_key

_LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def view_key(fingerprint: str, params: AnalysisParams, wb: tuple[float, ...] | None) -> str:
    """Clé de lecture d'une vue : source, paramètres de lecture, balance des blancs."""
    return content_key(fingerprint, params.digest(*READ_FIELDS), wb)


@dataclass(frozen=True)
class ReadTask:
    path: str
    view_id: str
    key: str
    work: str
    wb: tuple[float, ...] | None
    params: AnalysisParams


@dataclass(frozen=True)
class ReadResult:
    stats: ViewStats
    peak_rss_bytes: int | None


def encode_gray(linear_rgb: np.ndarray, gain: float) -> np.ndarray:
    """Luminance encodée (sRVB) 0..1 d'une image RVB linéaire 16 bits, après `gain`."""
    luma = (linear_rgb.astype(np.float32) @ _LUMA) * (gain / 65535.0)
    np.clip(luma, 0.0, 1.0, out=luma)
    return np.where(
        luma <= 0.0031308, 12.92 * luma, 1.055 * np.power(luma, 1 / 2.4) - 0.055
    ).astype(np.float32)


def stretch_gray8(encoded: np.ndarray, params: AnalysisParams) -> np.ndarray:
    """Image 8 bits de détection : contraste étiré entre deux percentiles des pixels non saturés."""
    sample = encoded[::4, ::4]
    unsaturated = sample[sample < params.saturation_cut]
    if unsaturated.size > 1000:
        lo, hi = np.percentile(unsaturated, params.stretch_percentiles)
    else:
        lo, hi = 0.0, 1.0
    out = np.clip((encoded - lo) / (hi - lo + 1e-6), 0.0, 1.0) * 255.0
    return np.rint(out).astype(np.uint8)


def detect_sift(gray8: np.ndarray, max_features: int) -> tuple[np.ndarray, np.ndarray]:
    """`(points (N, 2) float32 en pixels de gray8, descripteurs (N, 128) uint8)`."""
    keypoints, desc = cv2.SIFT_create(nfeatures=max_features).detectAndCompute(gray8, None)
    if desc is None or not keypoints:
        return np.zeros((0, 2), np.float32), np.zeros((0, 128), np.uint8)
    pts = np.float32([k.pt for k in keypoints])
    return pts, np.clip(np.rint(desc), 0, 255).astype(np.uint8)


@opencv_threads(2)
def read_view(task: ReadTask) -> ReadResult:
    """Développe la vue et range ses résultats (travailleur)."""
    params = task.params
    cache = WorkCache(Path(task.work))
    path = Path(task.path)
    decoder = default_decoder()
    wb = list(task.wb) if task.wb else None
    pixels = decoder.develop_linear(path, user_wb=wb).pixels
    sensor_clipped = None
    if path.suffix.lower() not in {".tif", ".tiff", ".png", ".jpg", ".jpeg"}:
        try:
            stats = decoder.measure_highlights(path)
            sensor_clipped = max(stats.red, stats.green, stats.blue) if stats else None
        except Exception as exc:  # noqa: BLE001 - mesure facultative, None signifie « non mesurée »
            get_logger().warning("stitching: highlights not measured for %s: %s", path.name, exc)
            sensor_clipped = None
    height, width = pixels.shape[:2]
    encoded = encode_gray(pixels, params.detect_gain)
    median_luma = float(np.median(pixels[::8, ::8].astype(np.float32) @ _LUMA)) / 65535.0
    del pixels
    saturated = float(np.mean(encoded[::2, ::2] >= params.saturation_cut))
    gray8 = stretch_gray8(encoded, params)
    del encoded

    half = cv2.resize(
        gray8, None, fx=params.detect_scale, fy=params.detect_scale, interpolation=cv2.INTER_AREA
    )
    pts, desc = detect_sift(half, params.max_features)
    pts = (pts + 0.5) / params.detect_scale - 0.5
    thumb = cv2.resize(
        gray8, None, fx=params.thumb_scale, fy=params.thumb_scale, interpolation=cv2.INTER_AREA
    )
    tpts, tdesc = detect_sift(thumb, params.thumb_features)

    if params.refine:
        cache.write_npy("gray", task.key, gray8)
    cache.write_npz("thumbfeat", task.key, {"scale": params.thumb_scale}, pts=tpts, desc=tdesc)
    stats = ViewStats(
        view_id=task.view_id,
        n_points=len(pts),
        n_thumb_points=len(tpts),
        saturated_share=saturated,
        median_luma=median_luma,
        sensor_clipped_share=sensor_clipped,
    )
    cache.write_npz(
        "features",
        task.key,
        {"width": width, "height": height, "stats": stats.__dict__},
        pts=pts.astype(np.float32),
        desc=desc,
    )
    return ReadResult(stats, peak_rss_bytes())


def cached_read(cache: WorkCache, key: str, view_id: str) -> ViewStats | None:
    """Résultats de lecture déjà rangés (descripteurs, vignette de présélection), ou `None`."""
    if not (cache.has("features", key) and cache.has("thumbfeat", key)):
        return None
    loaded = cache.read_npz("features", key)
    if loaded is None:
        return None
    meta = loaded[0]["stats"]
    return ViewStats(
        view_id=view_id,
        n_points=int(meta["n_points"]),
        n_thumb_points=int(meta["n_thumb_points"]),
        saturated_share=float(meta["saturated_share"]),
        median_luma=float(meta["median_luma"]),
        sensor_clipped_share=meta.get("sensor_clipped_share"),
    )


def load_features(cache: WorkCache, key: str) -> tuple[np.ndarray, np.ndarray, int, int]:
    """`(points, descripteurs, largeur, hauteur)` d'une vue lue."""
    loaded = cache.read_npz("features", key)
    if loaded is None:
        raise FileNotFoundError(f"features {key}")
    meta, arrays = loaded
    return arrays["pts"], arrays["desc"], int(meta["width"]), int(meta["height"])


def load_thumb_features(cache: WorkCache, key: str) -> tuple[np.ndarray, np.ndarray, float]:
    loaded = cache.read_npz("thumbfeat", key)
    if loaded is None:
        raise FileNotFoundError(f"thumbfeat {key}")
    meta, arrays = loaded
    return arrays["pts"], arrays["desc"], float(meta["scale"])
