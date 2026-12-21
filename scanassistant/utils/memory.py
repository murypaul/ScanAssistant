"""Mémoire du poste : mesure, budget et nombre de travailleurs.

Bibliothèque standard seulement : `/proc/meminfo` sous Linux, `ctypes`
(`GlobalMemoryStatusEx`) sous Windows, `os.sysconf` ailleurs. Aucune mesure
n'échoue : une valeur illisible donne `None` et l'appelant retombe sur un
budget prudent.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

GIB = 1024**3

# Budget retenu quand la mémoire disponible ne peut pas être lue.
FALLBACK_AVAILABLE_BYTES = 8 * GIB


@dataclass(frozen=True)
class MemoryBudget:
    """Mémoire que l'outil peut s'accorder, et ce qui en reste pour les travailleurs."""

    available_bytes: int
    reserve_bytes: int
    target_bytes: int | None = None

    @property
    def usable_bytes(self) -> int:
        """Mémoire utilisable : disponible moins la réserve, plafonnée par la cible."""
        usable = max(self.available_bytes - self.reserve_bytes, 0)
        return min(usable, self.target_bytes) if self.target_bytes is not None else usable


def available_memory_bytes() -> int | None:
    """Mémoire disponible sans swap (`MemAvailable` sous Linux)."""
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
            return None
        if os.name == "nt":
            return _windows_status("avail")
        pages = os.sysconf("SC_AVPHYS_PAGES")
        return int(pages) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        return None


def total_memory_bytes() -> int | None:
    """Mémoire physique totale."""
    try:
        if sys.platform.startswith("linux"):
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
            return None
        if os.name == "nt":
            return _windows_status("total")
        return int(os.sysconf("SC_PHYS_PAGES")) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        return None


def _windows_status(field: str) -> int | None:
    import ctypes

    class _Status(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = _Status()
    status.dwLength = ctypes.sizeof(_Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
        return None
    return int(status.ullAvailPhys if field == "avail" else status.ullTotalPhys)


def current_budget(
    *, reserve_bytes: int = 3 * GIB, target_bytes: int | None = None
) -> MemoryBudget:
    """Budget mesuré maintenant ; `FALLBACK_AVAILABLE_BYTES` si la mesure échoue."""
    available = available_memory_bytes()
    return MemoryBudget(
        available_bytes=available if available is not None else FALLBACK_AVAILABLE_BYTES,
        reserve_bytes=reserve_bytes,
        target_bytes=target_bytes,
    )


def workers_for(
    per_worker_bytes: int,
    *,
    budget: MemoryBudget | None = None,
    cpu_limit: int | None = None,
) -> int:
    """Nombre de travailleurs parallèles : borné par la mémoire (`per_worker_bytes`
    chacun), par `cpu_limit` et par le nombre de coeurs ; au moins 1."""
    budget = budget or current_budget()
    by_memory = max(budget.usable_bytes // max(per_worker_bytes, 1), 1)
    cores = os.cpu_count() or 1
    return int(max(min(by_memory, cpu_limit or cores, cores), 1))


def peak_rss_bytes() -> int | None:
    """Pointe de mémoire résidente du processus courant depuis son démarrage."""
    try:
        if os.name == "nt":
            return _windows_peak()
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak if sys.platform == "darwin" else peak * 1024)
    except (OSError, ImportError, ValueError, AttributeError):
        return None


def current_rss_bytes(pid: int | None = None) -> int | None:
    """Mémoire résidente actuelle d'un processus (Linux : `/proc/<pid>/statm`)."""
    try:
        if sys.platform.startswith("linux"):
            fields = Path(f"/proc/{pid or os.getpid()}/statm").read_text().split()
            return int(fields[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None
    return None


def _windows_peak() -> int | None:
    import ctypes
    from ctypes import wintypes

    class _Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = _Counters()
    counters.cb = ctypes.sizeof(_Counters)
    handle = ctypes.windll.kernel32.GetCurrentProcess()  # type: ignore[attr-defined]
    if not ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
        handle, ctypes.byref(counters), counters.cb
    ):
        return None
    return int(counters.PeakWorkingSetSize)


class PeakSampler:
    """Mesure la pointe de mémoire résidente du processus et de ses enfants (Linux ; sinon
    `peak_bytes` reste `None`), par échantillonnage dans un fil, à utiliser comme `with`."""

    def __init__(self, interval_s: float = 0.5) -> None:
        import threading

        self._interval = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="peak-memory")
        self.peak_bytes: int | None = None

    def _sample(self) -> None:
        import multiprocessing

        total = current_rss_bytes()
        if total is None:
            return
        for child in multiprocessing.active_children():
            total += current_rss_bytes(child.pid) or 0
        self.peak_bytes = max(self.peak_bytes or 0, total)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self._sample()

    def __enter__(self) -> PeakSampler:
        self._sample()
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._sample()
        self._stop.set()
        self._thread.join(timeout=2)


@dataclass(frozen=True)
class TiledRenderPlan:
    """Réglage d'un rendu par bandes : hauteur de bloc, fils, cache de vues, mémoire prévue."""

    band_px: int
    workers: int
    cache_views: int
    estimated_bytes: int
    usable_bytes: int
    source: str  # "memory" (calculé) ou "forced"


BAND_CANDIDATES = (4096, 2048, 1024, 512, 256)
DEFAULT_WORKERS_CAP = 32


def plan_tiled_render(
    out_width_px: int,
    *,
    budget: MemoryBudget | None = None,
    margin_px: int = 192,
    out_bytes_per_px: int = 10,
    block_bytes_per_px: int = 150,
    view_cache_bytes: int = 150 * 1024**2,
    cpu_limit: int | None = None,
    band_px: int | None = None,
    workers: int | None = None,
    cache_views: int | None = None,
    n_views: int | None = None,
    multiple: int = 64,
) -> TiledRenderPlan:
    """Choisit bloc, fils et cache de vues selon la mémoire utilisable.

    Modèle (calé sur les profils mesurés : 5 Gio -> blocs de 1024 à 2048 et 2 fils, 11 Gio ->
    blocs de 2048 et 8 fils) : une bande occupe `B x largeur x out_bytes_per_px` ; chaque fil
    traite un bloc de `(B + 2 marge)²` pixels à `block_bytes_per_px` ; le cache garde des vues
    mappées de `view_cache_bytes`. Les valeurs imposées (`band_px`, `workers`, `cache_views`)
    ne sont jamais corrigées. Sinon : on maximise le débit estimé `min(fils, blocs par bande) /
    (1 + 2 marge / B)²`, borné par les coeurs ; un poste plus gros prend des blocs et des fils
    plus nombreux, sans plafond fixe.
    """
    budget = budget or current_budget()
    usable = budget.usable_bytes
    cores = os.cpu_count() or 1
    cap = min(cpu_limit or cores, cores, DEFAULT_WORKERS_CAP)

    def need(b: int, w: int, views: int) -> int:
        block = (b + 2 * margin_px) ** 2 * block_bytes_per_px
        return b * out_width_px * out_bytes_per_px + w * block + views * view_cache_bytes

    forced = band_px is not None and workers is not None and cache_views is not None
    best: tuple[float, int, int, int] | None = None
    for b in [band_px] if band_px else BAND_CANDIDATES:
        b = max(multiple, b // multiple * multiple)
        views = cache_views if cache_views is not None else 8
        blocks = max(-(-out_width_px // b), 1)
        w_max = workers if workers else cap
        w = w_max
        while w > 1 and need(b, w, views) > usable:
            w -= 1
        fits = need(b, w, views) <= usable
        score = min(w, blocks) / (1 + 2 * margin_px / b) ** 2 if fits else -1.0
        if best is None or score > best[0]:
            best = (score, b, w, views)
    assert best is not None
    if best[0] < 0 and band_px is None:
        # Rien ne tient : la plus petite bande et un seul fil donnent la pointe la plus basse.
        best = (best[0], max(multiple, min(BAND_CANDIDATES) // multiple * multiple), 1, best[3])
    _, b, w, views = best
    if cache_views is None:
        spare = max(usable - need(b, w, 0), 0)
        views = int(max(min(spare // max(view_cache_bytes, 1), 64), 4))
        if n_views is not None:
            views = min(views, max(n_views, 1))
    return TiledRenderPlan(b, w, views, need(b, w, views), usable, "forced" if forced else "memory")
