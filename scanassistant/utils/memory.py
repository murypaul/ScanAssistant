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


@dataclass(frozen=True)
class ProcessMemory:
    """Mémoire d'un processus : la part privée, la résidente totale, la part de fichiers mappés.

    La mémoire privée (pages anonymes et mémoire partagée) est ce qui peut saturer un poste : les
    pages de fichiers mappés (vues développées, fichiers de travail) sont reprises par le système
    au besoin et ne comptent pas dans la pointe vérifiée.
    """

    private_bytes: int
    rss_bytes: int
    file_bytes: int


def _read_proc_status(pid: int) -> str:
    return Path(f"/proc/{pid}/status").read_text()


def parse_proc_status(text: str) -> ProcessMemory | None:
    """`ProcessMemory` d'un `/proc/<pid>/status` : `RssAnon + RssShmem` (privée), `VmRSS`,
    `RssFile`. Noyau sans `RssAnon` (avant 4.5) : tout le résident est compté comme privé."""
    kb: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("VmRSS", "RssAnon", "RssFile", "RssShmem"):
            try:
                kb[key] = int(rest.split()[0]) * 1024
            except (ValueError, IndexError):
                return None
    if "VmRSS" not in kb:
        return None
    if "RssAnon" not in kb:
        return ProcessMemory(kb["VmRSS"], kb["VmRSS"], 0)
    private = kb["RssAnon"] + kb.get("RssShmem", 0)
    return ProcessMemory(private, kb["VmRSS"], kb.get("RssFile", 0))


def process_memory(pid: int | None = None) -> ProcessMemory | None:
    """Mémoire d'un processus (le courant par défaut) ; `None` si elle ne peut pas être lue.

    Linux : `/proc/<pid>/status`. Windows : `PrivateUsage` (privée) et `WorkingSetSize`
    (résidente) ; la part de fichiers est alors la différence, par défaut."""
    try:
        if sys.platform.startswith("linux"):
            return parse_proc_status(_read_proc_status(pid or os.getpid()))
        if os.name == "nt":
            return _windows_process_memory(pid)
    except (OSError, ValueError):
        return None
    return None


def _windows_process_memory(pid: int | None) -> ProcessMemory | None:
    import ctypes
    from ctypes import wintypes

    class _CountersEx(ctypes.Structure):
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
            ("PrivateUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    own = pid is None or pid == os.getpid()
    handle = kernel32.GetCurrentProcess() if own else kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        counters = _CountersEx()
        counters.cb = ctypes.sizeof(_CountersEx)
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        private, resident = int(counters.PrivateUsage), int(counters.WorkingSetSize)
        return ProcessMemory(private, resident, max(resident - private, 0))
    finally:
        if not own:
            kernel32.CloseHandle(handle)


class PeakSampler:
    """Mesure les pointes de mémoire du processus et de ses enfants, par échantillonnage dans un
    fil, à utiliser comme `with`.

    `peak_bytes` est la pointe de mémoire **privée** (la quantité qui sature un poste) ;
    `peak_rss_bytes` celle de la mémoire résidente totale et `peak_file_bytes` celle des fichiers
    mappés, données au rapport seulement. Chaque pointe est celle de sa propre somme : elles ne
    se produisent pas forcément au même instant. `None` si la mémoire n'est pas lisible.
    """

    def __init__(self, interval_s: float = 0.5) -> None:
        import threading

        self._interval = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="peak-memory")
        self.peak_bytes: int | None = None
        self.peak_rss_bytes: int | None = None
        self.peak_file_bytes: int | None = None

    def _sample(self) -> None:
        import multiprocessing

        own = process_memory()
        if own is None:
            return
        private, rss, files = own.private_bytes, own.rss_bytes, own.file_bytes
        for child in multiprocessing.active_children():
            m = process_memory(child.pid)
            if m is not None:
                private += m.private_bytes
                rss += m.rss_bytes
                files += m.file_bytes
        self.peak_bytes = max(self.peak_bytes or 0, private)
        self.peak_rss_bytes = max(self.peak_rss_bytes or 0, rss)
        self.peak_file_bytes = max(self.peak_file_bytes or 0, files)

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
    """Réglage d'un rendu par bandes : hauteur de bloc, fils, cache de vues, mémoire prévue.

    `estimated_bytes` est la mémoire **privée** prévue (ce que la pointe vérifiée compare) ;
    `mapped_bytes` celle des fichiers mappés (cache de vues, niveau 1 de la pyramide, carte des
    jointures), reprenable par le système et déclarée à part.
    """

    band_px: int
    workers: int
    cache_views: int
    estimated_bytes: int
    usable_bytes: int
    source: str  # "memory" (calculé) ou "forced"
    mapped_bytes: int = 0


BAND_CANDIDATES = (4096, 2048, 1024, 512, 256)
DEFAULT_WORKERS_CAP = 32


def plan_tiled_render(
    out_width_px: int,
    *,
    budget: MemoryBudget | None = None,
    margin_px: int = 192,
    out_bytes_per_px: int = 10,
    block_bytes_per_px: int = 170,
    base_bytes: int = GIB,
    view_cache_bytes: int = 150 * 1024**2,
    mapped_extra_bytes: int = 0,
    cpu_limit: int | None = None,
    band_px: int | None = None,
    workers: int | None = None,
    cache_views: int | None = None,
    n_views: int | None = None,
    multiple: int = 64,
) -> TiledRenderPlan:
    """Choisit bloc, fils et cache de vues selon la mémoire utilisable.

    Modèle de la mémoire **privée**, calé sur le rendu réel de 35 000 x 25 000 px (blocs de
    1024, 16 fils : 6,3 Gio mesurés, 6,4 prévus) : `base_bytes` (interpréteur, bibliothèques,
    échantillons de photométrie, tampons du rédacteur) + une bande `B x largeur x
    out_bytes_per_px` + par fil, un bloc de `(B + 2 marge)²` pixels à `block_bytes_per_px`.
    Les fichiers mappés (`view_cache_bytes` par vue du cache, plus `mapped_extra_bytes` pour le
    niveau 1 de la pyramide et la carte des jointures) ne sont pas dans cette part : le système
    les reprend, ils ralentissent au pire ; ils sont déclarés dans `mapped_bytes` et bornent le
    cache de vues à ce qui reste de la mémoire utilisable. Les valeurs imposées (`band_px`,
    `workers`, `cache_views`) ne sont jamais corrigées. Sinon : on maximise le débit estimé
    `min(fils, blocs par bande) / (1 + 2 marge / B)²`, borné par les coeurs ; un poste plus gros
    prend des blocs et des fils plus nombreux, sans plafond fixe.
    """
    budget = budget or current_budget()
    usable = budget.usable_bytes
    cores = os.cpu_count() or 1
    cap = min(cpu_limit or cores, cores, DEFAULT_WORKERS_CAP)

    def need(b: int, w: int) -> int:
        block = (b + 2 * margin_px) ** 2 * block_bytes_per_px
        return base_bytes + b * out_width_px * out_bytes_per_px + w * block

    forced = band_px is not None and workers is not None and cache_views is not None
    best: tuple[float, int, int] | None = None
    for b in [band_px] if band_px else BAND_CANDIDATES:
        b = max(multiple, b // multiple * multiple)
        blocks = max(-(-out_width_px // b), 1)
        w_max = workers if workers else cap
        w = w_max
        while w > 1 and need(b, w) > usable:
            w -= 1
        fits = need(b, w) <= usable
        score = min(w, blocks) / (1 + 2 * margin_px / b) ** 2 if fits else -1.0
        if best is None or score > best[0]:
            best = (score, b, w)
    assert best is not None
    if best[0] < 0 and band_px is None:
        # Rien ne tient : la plus petite bande et un seul fil donnent la pointe la plus basse.
        best = (best[0], max(multiple, min(BAND_CANDIDATES) // multiple * multiple), 1)
    _, b, w = best
    private = need(b, w)
    views = cache_views
    if views is None:
        spare = max(usable - private - mapped_extra_bytes, 0)
        views = int(max(min(spare // max(view_cache_bytes, 1), 64), 4))
        if n_views is not None:
            views = min(views, max(n_views, 1))
    mapped = views * view_cache_bytes + mapped_extra_bytes
    return TiledRenderPlan(b, w, views, private, usable, "forced" if forced else "memory", mapped)
