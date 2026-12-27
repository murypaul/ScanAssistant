"""Copie vérifiée d'une campagne vers un disque.

Chaque fichier est écrit sous un nom provisoire, synchronisé, relu et comparé par
SHA-256 aux octets lus dans la source, puis renommé. La source n'est jamais
modifiée ; un fichier en échec est noté et le lot continue.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from scanassistant.i18n import t
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.utils.atomic import atomic_write_text

# Group key -> campaign entries (folders or files, relative to the campaign root).
GROUPS: dict[str, tuple[str, ...]] = {
    "jpeg": ("JPEG_MASTER", "JPEG_POSITIVE"),
    "tiff": ("TIFF",),
    "assembly": ("ASSEMBLY",),
    "logs": (
        "LOGS",
        "campaign.json",
        "state.json",
        "inventory.csv",
        "positive_overrides.json",
        "book.json",
    ),
    "raw": ("RAW", "UNNAMED"),
    "rejected": ("REJECTED",),
    "backup": ("BACKUP",),
}
RESULT_GROUPS: tuple[str, ...] = ("jpeg", "tiff", "assembly")  # what the window ticks at first
# The command line is a backup. RAW is the one thing that cannot be rebuilt: copied unless unticked.
DEFAULT_GROUPS: tuple[str, ...] = ("jpeg", "tiff", "assembly", "logs", "raw")

# Distinctive: a leftover with this ending is certainly one of ours and may be removed.
PART_SUFFIX = ".sacopy.part"
_CHUNK = 4 * 1024 * 1024
_ATTEMPTS = 2
_PROGRESS_INTERVAL_S = 0.1

# File systems known to accept any name the source can hold; anything else
# (exFAT, FAT, NTFS, network shares, unknown) gets the Windows naming rules.
_PERMISSIVE_FILESYSTEMS = frozenset(
    {"ext2", "ext3", "ext4", "btrfs", "xfs", "zfs", "f2fs", "tmpfs", "overlay", "nfs", "nfs4"}
)
_FORBIDDEN_CHARS = set('<>:"/\\|?*') | {chr(c) for c in range(32)}
_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_MAX_NAME_UNITS = 255


class CopyRefused(Exception):
    """La copie ne peut pas commencer ; `reason` est un code (`copy.refused.*`)."""

    def __init__(self, reason: str, **details: object) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


class _Cancelled(Exception):
    pass


@dataclass(frozen=True)
class PlannedFile:
    rel: str  # POSIX path relative to the campaign root
    size: int


@dataclass(frozen=True)
class Issue:
    rel: str
    reason: str


@dataclass
class CopyPlan:
    source: Path
    dest_parent: Path
    dest: Path  # <dest_parent>/<campaign folder name>
    groups: tuple[str, ...]
    files: list[PlannedFile]
    not_allowed: list[Issue]  # names the destination cannot hold
    unreadable: list[Issue]  # folders or files that could not be listed
    needed_bytes: int
    free_bytes: int
    folders: list[str] = field(default_factory=list)  # recreated even when empty

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def has_enough_space(self) -> bool:
        return self.needed_bytes <= self.free_bytes


@dataclass(frozen=True)
class CopyProgress:
    files_done: int
    files_total: int
    bytes_done: int
    bytes_total: int
    current: str
    bytes_per_s: float | None
    eta_s: float | None


@dataclass
class CopyReport:
    source: Path
    dest: Path
    groups: tuple[str, ...]
    started: datetime
    ended: datetime | None = None
    files_total: int = 0
    bytes_total: int = 0
    copied: list[str] = field(default_factory=list)
    identical: list[str] = field(default_factory=list)
    failed: list[Issue] = field(default_factory=list)
    source_empty: list[str] = field(default_factory=list)
    retried: list[Issue] = field(default_factory=list)  # first attempt refused
    replaced: list[Issue] = field(default_factory=list)  # existing copy was wrong
    not_processed: int = 0
    cancelled: bool = False
    destination_lost: bool = False
    report_path: Path | None = None
    report_error: str = ""
    sizes: dict[str, int] = field(default_factory=dict, repr=False)  # as copied

    @property
    def status(self) -> str:
        """`cancelled`, `incomplete`, `source_empty` or `complete`."""
        if self.cancelled:
            return "cancelled"
        if self.failed or self.not_processed:
            return "incomplete"
        if self.source_empty:
            return "source_empty"
        return "complete"

    @property
    def exit_code(self) -> int:
        return {"complete": 0, "source_empty": 3}.get(self.status, 1)

    @property
    def verified(self) -> int:
        return len(self.copied) + len(self.identical)

    @property
    def duration_s(self) -> float:
        return ((self.ended or self.started) - self.started).total_seconds()

    def text(self) -> str:
        """Le rapport tel qu'il est écrit à côté de la copie."""
        lines = [
            t("copy.report.title"),
            t("copy.report.result", result=t(f"copy.status.{self.status}")),
            t("copy.report.source", path=self.source),
            t("copy.report.dest", path=self.dest),
            t("copy.report.folders", folders=", ".join(self.groups)),
            t(
                "copy.report.time",
                started=self.started.isoformat(sep=" ", timespec="seconds"),
                duration=format_duration(self.duration_s),
            ),
            "",
            t("copy.report.selected", count=self.files_total, size=format_size(self.bytes_total)),
            t("copy.report.copied", count=len(self.copied)),
            t("copy.report.identical", count=len(self.identical)),
            t("copy.report.failed", count=len(self.failed)),
            t("copy.report.source_empty_count", count=len(self.source_empty)),
            t("copy.report.not_processed", count=self.not_processed),
            "",
            t("copy.report.per_folder"),
        ]
        lines += [f"  {folder}: {n}" for folder, n in self.verified_per_folder().items()]
        if self.destination_lost:
            lines += ["", t("copy.report.destination_lost")]
        for title, items in (
            ("copy.report.failed_title", [f"{i.rel}  ({_reason(i.reason)})" for i in self.failed]),
            ("copy.report.source_empty_title", self.source_empty),
            (
                "copy.report.replaced_title",
                [f"{i.rel}  ({_reason(i.reason)})" for i in self.replaced],
            ),
            (
                "copy.report.retried_title",
                [f"{i.rel}  ({_reason(i.reason)})" for i in self.retried],
            ),
        ):
            if items:
                lines += ["", t(title, count=len(items))]
                lines += [f"  {item}" for item in items]
        return printable("\n".join(lines) + "\n")

    def verified_per_folder(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for group in self.groups:
            for entry in GROUPS[group]:
                if "." not in entry:
                    counts[entry] = 0
        for rel in (*self.copied, *self.identical):
            folder = rel.split("/", 1)[0] if "/" in rel else t("copy.report.root_files")
            counts[folder] = counts.get(folder, 0) + 1
        return counts


def _reason(code: str) -> str:
    """Texte d'un code de raison ; le détail système suit le code après « : »."""
    name, _, detail = code.partition(": ")
    label = t(f"copy.reason.{name}")
    return f"{label}: {detail}" if detail else label


def printable(text: str) -> str:
    """`text` avec les octets de noms non décodables rendus lisibles (`\\xff`)."""
    try:
        raw = text.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:
        raw = text.encode("utf-8", "backslashreplace")
    return raw.decode("utf-8", "backslashreplace")


def _printable_value(value: object) -> object:
    if isinstance(value, str):
        return printable(value)
    if isinstance(value, list):
        return [_printable_value(item) for item in value]
    return value


def format_size(size: float) -> str:
    for unit, factor in (("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{int(size)} B"


def format_duration(seconds: float) -> str:
    total = max(0, round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {secs:02d} s"
    return f"{secs} s"


# --- preflight ---------------------------------------------------------------


def destination_filesystem(path: Path, mounts: Path = Path("/proc/mounts")) -> str | None:
    """Type du système de fichiers qui porte `path` (Linux), None si inconnu."""
    try:
        resolved = path.resolve()
        lines = mounts.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    best: tuple[int, str] | None = None
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount = Path(parts[1].encode("latin-1", "replace").decode("unicode_escape", "replace"))
        if (mount == resolved or mount in resolved.parents) and (
            best is None or len(mount.parts) >= best[0]
        ):
            best = (len(mount.parts), parts[2])
    return best[1] if best else None


def name_problem(name: str) -> str | None:
    """Raison pour laquelle un disque exFAT, FAT ou NTFS refuserait `name`."""
    # A surrogate stands for a byte that is not valid text: such a disk cannot store it.
    if any(c in _FORBIDDEN_CHARS or "\ud800" <= c <= "\udfff" for c in name):
        return "forbidden_character"
    if name.endswith((" ", ".")):
        return "trailing_dot_or_space"
    if name.split(".", 1)[0].rstrip().upper() in _RESERVED_NAMES:
        return "reserved_name"
    if len(name.encode("utf-16-le", "surrogatepass")) // 2 + len(PART_SUFFIX) > _MAX_NAME_UNITS:
        return "name_too_long"
    return None


def _is_working_file(name: str) -> bool:
    return name.startswith(".ingest_") or name.endswith((".tmp", ".part"))


def _walk(
    root: Path, entry: str, unreadable: list[Issue], folders: list[str] | None = None
) -> Iterator[PlannedFile]:
    top = root / entry
    try:
        if top.is_symlink() and not top.exists():
            unreadable.append(Issue(entry, "broken_link"))
            return
        if top.is_file():
            yield PlannedFile(entry, top.stat().st_size)
            return
        if not top.is_dir():
            return
    except OSError as exc:
        unreadable.append(Issue(entry, f"read_error: {exc.strerror or exc}"))
        return

    def _on_error(exc: OSError) -> None:
        rel = Path(exc.filename or top).relative_to(root).as_posix()
        unreadable.append(Issue(rel, f"read_error: {exc.strerror or exc}"))

    for folder, subfolders, names in os.walk(top, onerror=_on_error):
        subfolders.sort()
        if folders is not None:
            folders.append(Path(folder).relative_to(root).as_posix())
        # Listed, never followed: a link may loop or lead out of the campaign.
        for name in subfolders:
            path = Path(folder) / name
            if path.is_symlink():
                unreadable.append(Issue(path.relative_to(root).as_posix(), "linked_folder"))
        for name in sorted(names):
            if _is_working_file(name):
                continue
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            try:
                st = path.stat()
            except OSError as exc:
                unreadable.append(Issue(rel, f"read_error: {exc.strerror or exc}"))
                continue
            if not stat.S_ISREG(st.st_mode):  # reading a pipe would block for ever
                unreadable.append(Issue(rel, "not_a_file"))
                continue
            yield PlannedFile(rel, st.st_size)


def scan_group(root: Path, group: str) -> tuple[int, int]:
    """(nombre de fichiers, octets) d'un groupe de dossiers."""
    unreadable: list[Issue] = []
    sizes = [f.size for entry in GROUPS[group] for f in _walk(root, entry, unreadable)]
    return len(sizes), sum(sizes)


def _existing_parent(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _cluster_size(path: Path) -> int:
    try:
        return max(os.statvfs(path).f_frsize, 1)
    except (AttributeError, OSError):
        return 4096


def _source_folders(source: Path) -> list[Path]:
    """The campaign folder and the real location of each of its folders."""
    found = [source]
    for entries in GROUPS.values():
        for entry in entries:
            if (source / entry).is_dir():
                found.append((source / entry).resolve())
    return found


def _overlaps(target: Path, folders: list[Path], *, ancestors: bool = True) -> bool:
    return any(
        target == folder or folder in target.parents or (ancestors and target in folder.parents)
        for folder in folders
    )


def plan_copy(
    source: Path,
    dest_parent: Path,
    groups: Iterable[str],
    *,
    filesystem: str | None = None,
) -> CopyPlan:
    """Inventaire avant copie : fichiers, noms refusés, place nécessaire et libre.

    N'écrit rien. La destination doit déjà exister : la créer reviendrait à écrire
    sur le disque système quand le disque externe n'est pas monté.
    """
    source = Path(source)
    dest_parent = Path(dest_parent)
    selected = tuple(g for g in GROUPS if g in set(groups))
    if not (source / "campaign.json").is_file():
        raise CopyRefused("source_missing", path=str(source))
    if not selected:
        raise CopyRefused("nothing_selected")
    if not str(dest_parent).strip() or not dest_parent.is_absolute():
        raise CopyRefused("dest_missing", path=str(dest_parent))
    if not dest_parent.is_dir():
        raise CopyRefused("dest_missing", path=str(dest_parent))

    source_real = source.resolve()
    dest = dest_parent / source_real.name
    source_folders = _source_folders(source_real)
    if _overlaps(dest.resolve(), source_folders):
        raise CopyRefused("dest_inside_source", path=str(dest_parent))

    strict = (filesystem or destination_filesystem(dest_parent)) not in _PERMISSIVE_FILESYSTEMS
    if strict and name_problem(source_real.name):
        raise CopyRefused("campaign_name", name=source_real.name)

    files: list[PlannedFile] = []
    not_allowed: list[Issue] = []
    unreadable: list[Issue] = []
    seen_folded: dict[str, str] = {}
    folders: list[str] = []
    for group in selected:
        for entry in GROUPS[group]:
            for planned in _walk(source_real, entry, unreadable, folders):
                problem = None
                if strict:
                    problem = next(filter(None, map(name_problem, planned.rel.split("/"))), None)
                    if problem is None:
                        other = seen_folded.setdefault(planned.rel.casefold(), planned.rel)
                        if other != planned.rel:
                            problem = "same_name_other_case"
                if problem:
                    not_allowed.append(Issue(planned.rel, problem))
                else:
                    files.append(planned)

    # A link already on the destination could lead the copy back into the campaign.
    for folder in {*folders, *(f.rel.rpartition("/")[0] for f in files)}:
        if _overlaps((dest / folder).resolve(), source_folders, ancestors=False):
            raise CopyRefused("dest_inside_source", path=str(dest_parent))

    cluster = _cluster_size(dest_parent)
    needed = 0
    for planned in files:
        try:
            present = (dest / planned.rel).stat().st_size == planned.size
        except OSError:
            present = False
        if not present:
            needed += -(-planned.size // cluster) * cluster
    try:
        free = shutil.disk_usage(_existing_parent(dest)).free
    except OSError as exc:
        raise CopyRefused("dest_not_writable", path=str(dest_parent), error=str(exc)) from exc
    return CopyPlan(
        source=source_real,
        dest_parent=dest_parent,
        dest=dest,
        groups=selected,
        files=files,
        not_allowed=not_allowed,
        unreadable=unreadable,
        needed_bytes=needed,
        free_bytes=free,
        folders=[f for f in folders if not (strict and any(map(name_problem, f.split("/"))))],
    )


# --- copy --------------------------------------------------------------------


class RateEstimator:
    """Débit moyen sur les dernières secondes, pour un temps restant stable."""

    def __init__(self, window_s: float = 30.0, warmup_s: float = 3.0) -> None:
        self._window_s = window_s
        self._warmup_s = warmup_s
        self._samples: deque[tuple[float, int]] = deque()

    def add(self, now: float, done: int) -> None:
        self._samples.append((now, done))
        while len(self._samples) > 2 and now - self._samples[1][0] >= self._window_s:
            self._samples.popleft()

    def rate(self) -> float | None:
        if len(self._samples) < 2:
            return None
        (t0, d0), (t1, d1) = self._samples[0], self._samples[-1]
        if t1 - t0 < self._warmup_s or d1 <= d0:
            return None
        return (d1 - d0) / (t1 - t0)


class _Meter:
    """Avancement : chaque fichier pèse deux fois sa taille (écriture, relecture)."""

    def __init__(
        self,
        plan: CopyPlan,
        progress: Callable[[CopyProgress], None] | None,
        cancelled: Callable[[], bool] | None,
        clock: Callable[[], float],
    ) -> None:
        self._files_total = len(plan.files)
        self._units_total = 2 * plan.total_bytes
        self._progress = progress
        self._cancelled = cancelled
        self._clock = clock
        self._estimator = RateEstimator()
        self._last_emit = 0.0
        self.files_done = 0
        self.current = ""
        self.units = 0
        self._ceiling = 0

    def start_file(self, planned: PlannedFile) -> None:
        self.current = planned.rel
        self._ceiling = self.units + 2 * planned.size
        self.emit(force=True)

    def advance(self, n: int) -> None:
        """Compte `n` octets traités ; interrompt si l'opérateur a annulé."""
        self.units = min(self.units + n, self._ceiling)
        self.check_cancel()
        self.emit()

    def end_file(self) -> None:
        self.units = self._ceiling
        self.files_done += 1
        self.emit(force=True)

    def check_cancel(self) -> None:
        if self._cancelled is not None and self._cancelled():
            raise _Cancelled

    def emit(self, *, force: bool = False) -> None:
        now = self._clock()
        if not force and now - self._last_emit < _PROGRESS_INTERVAL_S:
            return
        self._last_emit = now
        self._estimator.add(now, self.units)
        if self._progress is None:
            return
        rate = self._estimator.rate()
        self._progress(
            CopyProgress(
                files_done=self.files_done,
                files_total=self._files_total,
                bytes_done=self.units // 2,
                bytes_total=self._units_total // 2,
                current=printable(self.current),
                bytes_per_s=None if rate is None else rate / 2,
                eta_s=None if rate is None else (self._units_total - self.units) / rate,
            )
        )


def _drop_cache(fd: int) -> None:
    """Évince le fichier du cache, pour que la relecture vienne du disque (POSIX)."""
    if hasattr(os, "posix_fadvise"):
        with contextlib.suppress(OSError):
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)


def _hash_file(path: Path, meter: _Meter, *, from_disk: bool = False) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        if from_disk:
            _drop_cache(f.fileno())
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
            meter.advance(len(chunk))
    return digest.hexdigest(), size


def _stream_copy(source: Path, part: Path, meter: _Meter) -> tuple[str, int]:
    """Écrit `part` depuis `source`, lue une seule fois pour l'empreinte et la copie."""
    digest = hashlib.sha256()
    size = 0
    with open(source, "rb") as src, open(part, "wb") as out:
        while True:
            try:
                chunk = src.read(_CHUNK)
            except OSError as exc:
                raise _SourceError(exc) from exc
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            out.write(chunk)
            meter.advance(len(chunk))
        out.flush()
        os.fsync(out.fileno())
        _drop_cache(out.fileno())
    return digest.hexdigest(), size


class _SourceError(OSError):
    def __init__(self, cause: OSError) -> None:
        super().__init__(cause.errno, cause.strerror or str(cause))


def _mismatch(expected: tuple[str, int], found: tuple[str, int]) -> str | None:
    if found == expected:
        return None
    if found[1] == 0:
        return "copy_empty"
    if found[1] != expected[1]:
        return "size_differs"
    return "content_differs"


def _os_reason(exc: OSError, source: Path) -> str:
    reading = isinstance(exc, _SourceError) or exc.filename == str(source)
    return f"{'read_error' if reading else 'write_error'}: {exc.strerror or exc}"


def _keep_times(source: Path, target: Path) -> None:
    with contextlib.suppress(OSError):
        st = source.stat()
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))


def _copy_one(source: Path, target: Path, meter: _Meter, report: CopyReport, rel: str) -> None:
    """Copie et vérifie un fichier, à deux essais ; consigne le résultat dans `report`."""
    size = source.stat().st_size
    try:
        existing = target.stat().st_size
    except FileNotFoundError:
        existing = None

    if existing == size and not target.is_symlink():
        try:
            expected = _hash_file(source, meter)
            found = _hash_file(target, meter, from_disk=True)
        except OSError:
            expected, found = ("", -1), ("", -2)  # unreadable: copy it again
        if found == expected:
            _keep_times(source, target)
            report.identical.append(rel)
            report.sizes[rel] = expected[1]
            if expected[1] == 0:
                report.source_empty.append(rel)
            return

    part = target.with_name(target.name + PART_SUFFIX)
    target.parent.mkdir(parents=True, exist_ok=True)
    reason = ""
    try:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                expected = _stream_copy(source, part, meter)
                reason = _mismatch(expected, _hash_file(part, meter, from_disk=True)) or ""
                if not reason:
                    _keep_times(source, part)
                    os.replace(part, target)
            except OSError as exc:
                reason = _os_reason(exc, source)
            if not reason:
                report.copied.append(rel)
                report.sizes[rel] = expected[1]
                if expected[1] == 0:
                    report.source_empty.append(rel)
                if existing is not None:
                    why = "size_differs" if existing != size else "content_differs"
                    report.replaced.append(Issue(rel, "copy_empty" if not existing else why))
                return
            if attempt < _ATTEMPTS:
                report.retried.append(Issue(rel, reason))
    finally:
        # Also reached on cancellation or Ctrl+C: no partial file is left behind.
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
    report.failed.append(Issue(rel, reason))


def _device(path: Path) -> int | None:
    try:
        return path.stat().st_dev
    except OSError:
        return None


def _remove_leftovers(dest: Path) -> None:
    """Supprime les fichiers partiels d'une copie interrompue sans ménage."""
    for folder, _subfolders, names in os.walk(dest):  # links are not followed
        for name in names:
            if name.endswith(PART_SUFFIX):
                with contextlib.suppress(OSError):
                    os.unlink(os.path.join(folder, name))


def run_copy(
    plan: CopyPlan,
    *,
    journal: Journal | None = None,
    progress: Callable[[CopyProgress], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    now: Callable[[], datetime] = datetime.now,
    clock: Callable[[], float] = time.monotonic,
) -> CopyReport:
    """Exécute `plan` et écrit le rapport dans la copie de la campagne."""
    if not plan.has_enough_space:
        raise CopyRefused("no_space", needed=plan.needed_bytes, free=plan.free_bytes)
    try:
        plan.dest.mkdir(exist_ok=True)
    except OSError as exc:
        raise CopyRefused("dest_not_writable", path=str(plan.dest), error=str(exc)) from exc
    device = _device(plan.dest)

    report = CopyReport(
        source=plan.source,
        dest=plan.dest,
        groups=plan.groups,
        started=now(),
        files_total=len(plan.files) + len(plan.not_allowed) + len(plan.unreadable),
        bytes_total=plan.total_bytes,
    )

    def _log(action: str, level: str = "info", **details: object) -> None:
        if journal is None:
            return
        try:
            journal.log(
                "COPY",
                action,
                level=level,  # type: ignore[arg-type]
                details={k: _printable_value(v) for k, v in details.items()},
                result="error" if level == "error" else "ok",
            )
        except Exception:  # a journal line never stops the copy
            get_logger().exception("copy: journal write failed")

    _log(
        "started",
        dest=str(plan.dest),
        groups=list(plan.groups),
        files=report.files_total,
        bytes=report.bytes_total,
    )
    for issue in (*plan.not_allowed, *plan.unreadable):
        report.failed.append(issue)
        _log("file_failed", "error", file=issue.rel, reason=issue.reason)

    for folder in plan.folders:
        try:
            (plan.dest / folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            reason = f"write_error: {exc.strerror or exc}"
            report.failed.append(Issue(folder, reason))
            _log("file_failed", "error", file=folder, reason=reason)

    _remove_leftovers(plan.dest)
    meter = _Meter(plan, progress, cancelled, clock)
    for index, planned in enumerate(plan.files):
        try:
            meter.check_cancel()
            # An unmounted disk can leave an empty folder on the system disk behind:
            # writing there would look like a successful copy.
            if _device(plan.dest) != device:
                report.destination_lost = True
                for rest in plan.files[index:]:
                    report.failed.append(Issue(rest.rel, "destination_lost"))
                _log("file_failed", "error", file=planned.rel, reason="destination_lost")
                break
            meter.start_file(planned)
            failures, retries = len(report.failed), len(report.retried)
            try:
                _copy_one(
                    plan.source / planned.rel, plan.dest / planned.rel, meter, report, planned.rel
                )
            except _Cancelled:
                raise
            except OSError as exc:
                reason = _os_reason(exc, plan.source / planned.rel)
                report.failed.append(Issue(planned.rel, reason))
            except Exception as exc:
                get_logger().exception("copy: %s", printable(planned.rel))
                report.failed.append(Issue(planned.rel, f"error: {type(exc).__name__}: {exc}"))
            for issue in report.retried[retries:]:
                _log("file_retried", "warn", file=issue.rel, reason=issue.reason)
            for issue in report.failed[failures:]:
                _log("file_failed", "error", file=issue.rel, reason=issue.reason)
            meter.end_file()
        except _Cancelled:
            report.cancelled = True
            report.not_processed = len(plan.files) - index
            break

    _final_check(plan, report, _log)
    report.ended = now()
    _write_report(plan, report, device)
    _log(
        "finished",
        "info" if report.status == "complete" else "warn",
        status=report.status,
        copied=len(report.copied),
        identical=len(report.identical),
        failed=len(report.failed),
        source_empty=report.source_empty,
        not_processed=report.not_processed,
        duration_s=round(report.duration_s, 1),
    )
    return report


def _final_check(plan: CopyPlan, report: CopyReport, log: Callable[..., None]) -> None:
    """Après vidage des écritures, chaque copie vérifiée est là avec sa taille."""
    if hasattr(os, "sync"):
        os.sync()
    for done in (report.copied, report.identical):
        for rel in list(done):
            try:
                found = (plan.dest / rel).stat().st_size
            except OSError:
                found = -1
            if found == report.sizes[rel]:
                continue
            done.remove(rel)
            report.failed.append(Issue(rel, "missing_at_end"))
            log("file_failed", "error", file=rel, reason="missing_at_end")


def _write_report(plan: CopyPlan, report: CopyReport, device: int | None) -> None:
    if _device(plan.dest) != device:
        report.report_error = t("copy.reason.destination_lost")
        return
    path = plan.dest / f"COPY_REPORT_{report.started:%Y%m%d-%H%M%S}.txt"
    try:
        atomic_write_text(path, report.text())
    except Exception as exc:  # the copy is done: only its report is missing
        get_logger().exception("copy: report not written")
        report.report_error = printable(getattr(exc, "strerror", None) or str(exc))
        return
    report.report_path = path
