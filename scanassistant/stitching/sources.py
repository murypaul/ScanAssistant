"""Inventaire d'un dossier de vues : fichiers, empreintes, réglages, vignettes, écarts.

Lecture seule : rien n'est jamais écrit à côté des vues (les vignettes vont dans
le dossier de travail). Les réglages EXIF sont une indication ; ils n'ont
aucune part dans l'appariement ni dans la grille.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from scanassistant.core.fs import FileSystem, RealFileSystem
from scanassistant.imaging.decoders import SuffixDecoder, default_decoder
from scanassistant.imaging.preview import extract_preview
from scanassistant.imaging.raster import RASTER_SUFFIXES
from scanassistant.journal.techlog import get_logger
from scanassistant.metadata.exif_reader import CaptureSettings, read_capture_settings
from scanassistant.stitching.model import SettingGroup, SettingsGap, ViewSource
from scanassistant.utils.persistence import from_plain, to_plain
from scanassistant.utils.workcache import WorkCache, content_key, file_fingerprint

RAW_SUFFIXES = frozenset(
    {".nef", ".nrw", ".cr2", ".cr3", ".crw", ".arw", ".srf", ".sr2", ".dng", ".raf", ".orf"}
    | {".rw2", ".pef", ".srw", ".3fr", ".iiq", ".erf", ".mef", ".mrw", ".raw", ".x3f"}
)
VIEW_SUFFIXES = RAW_SUFFIXES | RASTER_SUFFIXES

THUMB_LONG_EDGE_PX = 320
SCHEMA = 1


def list_view_files(
    folder: Path, *, fs: FileSystem | None = None, recursive: bool = True
) -> list[Path]:
    """Fichiers de vues du dossier, triés par chemin ; les noms cachés sont ignorés."""
    fs = fs or RealFileSystem()
    found: list[Path] = []
    stack = [Path(folder)]
    while stack:
        current = stack.pop()
        for entry in fs.list_dir(current):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                if recursive:
                    stack.append(entry)
            elif entry.suffix.lower() in VIEW_SUFFIXES:
                found.append(entry)
    return sorted(found)


def assign_ids(folder: Path, files: list[Path]) -> dict[Path, str]:
    """Identifiant : nom sans extension, ou chemin relatif si deux noms se heurtent."""
    stems: dict[str, int] = defaultdict(int)
    for file in files:
        stems[file.stem] += 1
    ids: dict[Path, str] = {}
    for file in files:
        rel = file.relative_to(folder)
        ids[file] = file.stem if stems[file.stem] == 1 else rel.as_posix()
    return ids


@dataclass(frozen=True)
class InspectTask:
    folder: str
    path: str
    view_id: str
    work: str


def inspect_view(task: InspectTask) -> tuple[ViewSource, bool]:
    """Inventorie un fichier (processus de travail) : `(vue, déjà en cache)`.

    Le résultat est rangé sous (chemin, taille, date) : une relance sans
    changement ne relit ni l'EXIF ni le fichier entier.
    """
    folder, path = Path(task.folder), Path(task.path)
    stat = path.stat()
    rel = path.relative_to(folder).as_posix()
    cache = WorkCache(Path(task.work))
    key = content_key(SCHEMA, rel, stat.st_size, stat.st_mtime_ns, task.view_id)
    cached = cache.read_json("inspect", key)
    if cached is not None:
        return from_plain(ViewSource, cached), True
    decoder = default_decoder()
    probe = decoder.probe(path)
    if probe is None:
        raise ValueError(f"{rel}: unreadable header")
    kind = "raster" if path.suffix.lower() in RASTER_SUFFIXES else "raw"
    fingerprint = file_fingerprint(path)
    view = ViewSource(
        view_id=task.view_id,
        path=rel,
        kind=kind,
        width=probe.width,
        height=probe.height,
        size_bytes=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        fingerprint=fingerprint,
        settings=read_capture_settings(path),
        camera_wb=probe.camera_wb,
    )
    thumb = display_thumbnail(path, decoder)
    if thumb is not None:
        cache.write_npy("thumbs", fingerprint[:20], thumb)
    cache.write_json("inspect", key, to_plain(view))
    return view, False


def quick_inspect(folder: Path, path: Path, view_id: str) -> tuple[ViewSource, np.ndarray | None]:
    """Vignette et réglages d'un fichier sans rien écrire : pour parcourir un dossier avant le
    calcul. L'empreinte reste vide (elle sert aux clés du dossier de travail, pas ici)."""
    decoder = default_decoder()
    probe = decoder.probe(path)
    if probe is None:
        raise ValueError(f"{path.name}: unreadable header")
    stat = path.stat()
    view = ViewSource(
        view_id=view_id,
        path=path.relative_to(folder).as_posix(),
        kind="raster" if path.suffix.lower() in RASTER_SUFFIXES else "raw",
        width=probe.width,
        height=probe.height,
        size_bytes=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        fingerprint="",
        settings=read_capture_settings(path),
        camera_wb=probe.camera_wb,
    )
    return view, display_thumbnail(path, decoder)


def display_thumbnail(path: Path, decoder: SuffixDecoder) -> np.ndarray | None:
    """Vignette RVB 8 bits (côté long 320 px) depuis l'aperçu intégré ; `None` si illisible."""
    try:
        preview = extract_preview(path, decoder)
    except Exception as exc:  # noqa: BLE001 - la vignette est décorative, l'inventaire continue
        get_logger().warning("stitching: no thumbnail for %s: %s", path.name, exc)
        return None
    pixels = preview.pixels
    scale = THUMB_LONG_EDGE_PX / max(pixels.shape[:2])
    if scale >= 1:
        return np.ascontiguousarray(pixels)
    size = (max(round(pixels.shape[1] * scale), 1), max(round(pixels.shape[0] * scale), 1))
    return np.ascontiguousarray(cv2.resize(pixels, size, interpolation=cv2.INTER_AREA))


def load_thumbnail(cache: WorkCache, view: ViewSource) -> np.ndarray | None:
    return cache.read_npy("thumbs", view.fingerprint[:20])


def fixed_white_balance(views: list[ViewSource]) -> tuple[float, ...] | None:
    """Balance des blancs commune de la série : médiane, canal par canal, de celles des boîtiers.

    Une seule balance pour toutes les vues : leurs différences de teinte ne
    viennent plus du développement, seulement de la prise de vue.
    """
    wbs = [v.camera_wb for v in views if v.camera_wb]
    if not wbs:
        return None
    n = min(len(w) for w in wbs)
    return tuple(float(statistics.median(w[i] for w in wbs)) for i in range(n))


def capture_order_key(view: ViewSource) -> tuple[str, str]:
    """Ordre de prise supposé : horodatage EXIF, puis nom. Indication, jamais vérité."""
    return (view.settings.captured_at or "", view.view_id)


# --- Écarts de réglages -----------------------------------------------------------


def _bucket(value: float | None, step: float) -> str | None:
    if value is None:
        return None
    return f"{round(value / step) * step:g}"


def _setting_values(view: ViewSource) -> dict[str, str | None]:
    s: CaptureSettings = view.settings
    wb = view.camera_wb
    return {
        "exposure": _bucket(s.exposure_s, max((s.exposure_s or 0) * 0.02, 1e-9)),
        "aperture": _bucket(s.f_number, 0.1),
        "iso": None if s.iso is None else str(s.iso),
        "focal_length": _bucket(s.focal_mm, 1.0),
        "lens": s.lens,
        "camera": s.camera,
        "white_balance_mode": None if s.white_balance_mode is None else str(s.white_balance_mode),
        "camera_white_balance": None
        if not wb
        else f"R{_bucket(wb[0], 0.1)}/B{_bucket(wb[2], 0.1)}"
        if len(wb) > 2
        else None,
    }


def settings_gaps(views: list[ViewSource]) -> tuple[SettingsGap, ...]:
    """Réglages qui diffèrent d'une vue à l'autre (exposition, ouverture, ISO, focale,
    objectif, boîtier, balance des blancs). Un réglage inconnu ne compte pas."""
    by_name: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for view in sorted(views, key=lambda v: v.view_id):
        for name, value in _setting_values(view).items():
            if value is not None:
                by_name[name][value].append(view.view_id)
    gaps = []
    for name, groups in by_name.items():
        if len(groups) < 2:
            continue
        ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        gaps.append(
            SettingsGap(name, tuple(SettingGroup(value, tuple(ids)) for value, ids in ordered))
        )
    return tuple(sorted(gaps, key=lambda g: g.name))
