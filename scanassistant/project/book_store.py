"""`book.json` à la racine de la campagne : lecture, écriture et reconstruction.

Les noms de RAW/ ont le dernier mot : pages, pièces et vues en viennent ; le fichier
n'ajoute que les annotations (alertes, « plus tard », pièces reliées, doubles pages).
Une version plus récente du fichier est refusée (`SchemaTooNewError`) sans y toucher.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from scanassistant.core.book import (
    BookRecord,
    Books,
    PageRecord,
    PendingRecord,
    PieceRecord,
    SlotRecord,
    ViewRecord,
)
from scanassistant.core.book_names import guess_base, parse_name
from scanassistant.core.book_types import Side
from scanassistant.core.naming.errors import NamingError
from scanassistant.core.naming.series import name_base
from scanassistant.core.naming.transforms import CharTransform
from scanassistant.core.naming.validation import fold_name
from scanassistant.utils.atomic import atomic_write_bytes, atomic_write_text
from scanassistant.utils.persistence import (
    Reader,
    SchemaError,
    SchemaMigrations,
    SchemaTooNewError,
    to_plain,
)

SCHEMA_VERSION = 1
MIGRATIONS = SchemaMigrations(SCHEMA_VERSION)
FILE_NAME = "book.json"

_logger = logging.getLogger("scanassistant")

T = TypeVar("T")
Key = tuple[int, int, int]  # page, pièce, numéro de vue


@dataclass(frozen=True)
class LostNote:
    """Annotation que la relecture n'a pas pu garder."""

    kind: str  # "alert" | "double" | "later" | "open" | "entry"
    idno: str = ""
    page: int = 0
    piece: int = 0
    number: int = 0
    text: str = ""


@dataclass(frozen=True)
class BookReport:
    """Ce que le chargement a perdu ou réparé, pour que l'écran le dise."""

    source: str  # "new" | "file" | "backup" | "rebuilt"
    added: tuple[str, ...] = ()  # dans RAW/, absents du fichier
    missing: tuple[str, ...] = ()  # dans le fichier, absents de RAW/
    ignored: tuple[str, ...] = ()  # dans RAW/, non reconnus comme vues
    lost: tuple[LostNote, ...] = ()

    @property
    def clean(self) -> bool:
        """Rien à dire à l'opérateur."""
        return self.source in ("new", "file") and not (self.added or self.missing or self.lost)


@dataclass
class _File:
    records: list[BookRecord]
    current: str
    unknown: dict[str, Any]
    skipped: int = 0


class BookStore:
    def __init__(self, root: Path | str) -> None:
        self.path = Path(root) / FILE_NAME
        self.backup_path = self.path.with_name(FILE_NAME + ".bak")

    def save(self, books: Books) -> None:
        """Écriture atomique, puis copie de secours ; `OSError` si l'écriture échoue."""
        data: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "current": books.current_idno,
            "books": [to_plain(_sorted(record)) for record in books.records()],
        }
        for key, value in books.unknown_fields.items():
            data.setdefault(key, value)
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
        atomic_write_text(self.path, text)
        try:
            atomic_write_text(self.backup_path, text)
        except OSError:
            _logger.warning("%s: backup copy not written", self.backup_path, exc_info=True)

    def load(
        self,
        raw_names: Iterable[str],
        *,
        digits: int = 3,
        transforms: Sequence[CharTransform] = (),
        taken: Iterable[str] = (),
        idno_of: Mapping[str, str] | None = None,
        last_names: Sequence[str] = (),
        on_change: Callable[[], None] | None = None,
    ) -> tuple[Books, BookReport]:
        """Cotes de la campagne, accordées avec les noms de RAW/ (sans extension).

        `taken` : autres noms existants ; `idno_of` : nom -> cote, d'après l'inventaire.
        `last_names` : noms demandés, du plus ancien au plus récent, pour retrouver le
        côté en cours quand le fichier est à reconstruire.
        """
        raw = list(dict.fromkeys(raw_names))
        source, content = self._read_any()
        if content is None:
            content = _File([], "", {})
            if source == "absent":
                source = "rebuilt" if raw else "new"
        report = _reconcile(content, raw, digits, tuple(transforms), dict(idno_of or {}))
        if content.skipped:
            report["lost"].append(LostNote("entry", number=content.skipped))
        if source == "rebuilt":
            _restore_sides(content.records, last_names, digits, tuple(transforms))
        books = Books(
            transforms=transforms,
            digits=digits,
            taken=[*raw, *taken],
            records=content.records,
            current=content.current,
            on_change=on_change,
            unknown_fields=content.unknown,
        )
        return books, BookReport(source, **{k: tuple(v) for k, v in report.items()})

    def readable(self) -> bool:
        """Vrai si le fichier ou sa copie peut être repris (une version plus récente
        compte : elle sera refusée, pas reconstruite)."""
        for path in (self.path, self.backup_path):
            try:
                _read(path)
            except SchemaTooNewError:
                return True
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                continue
            return True
        return False

    def _read_any(self) -> tuple[str, _File | None]:
        """(origine, contenu) : le fichier, à défaut sa copie ; contenu None sinon."""
        damaged = False
        for source, path in (("file", self.path), ("backup", self.backup_path)):
            try:
                return source, _read(path)
            except FileNotFoundError:
                continue
            except SchemaTooNewError:
                raise
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                _logger.warning("%s: unreadable", path, exc_info=True)
                damaged = True
                if source == "file":
                    self._keep_damaged()
        return ("rebuilt" if damaged else "absent"), None

    def _keep_damaged(self) -> None:
        try:
            atomic_write_bytes(self.path.with_name(FILE_NAME + ".invalid"), self.path.read_bytes())
        except OSError:
            _logger.warning("%s: damaged file not copied aside", self.path, exc_info=True)


# --- lecture -----------------------------------------------------------------


def _read(path: Path) -> _File:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SchemaError("book.json: top level must be a JSON object")
    data = MIGRATIONS.upgrade(data)
    books = data["books"]
    if not isinstance(books, list):
        raise SchemaError("book.json: 'books' must be a list")
    known = {"schema_version", "current", "books"}
    content = _File([], str(data.get("current", "")), {k: data[k] for k in data.keys() - known})
    reader = Reader(path)
    for entry in books:
        record = _entry(content, lambda entry=entry: _record(content, reader, entry))
        if record is not None:
            content.records.append(record)
    return content


def _entry(content: _File, build: Callable[[], T]) -> T | None:
    """Une entrée illisible est écartée seule ; RAW/ la retrouvera."""
    try:
        return build()
    except (ValueError, TypeError, AttributeError, KeyError):
        _logger.warning("book.json: entry skipped", exc_info=True)
        content.skipped += 1
        return None


def _list(content: _File, data: Any, build: Callable[[Any], T]) -> list[T]:
    if not isinstance(data, list):
        content.skipped += data is not None
        return []
    built = (_entry(content, lambda item=item: build(item)) for item in data)
    return [b for b in built if b is not None]


def _checked(obj: T, **types: type) -> T:
    for name, expected in types.items():
        if type(getattr(obj, name)) is not expected:
            raise TypeError(f"{name}: {expected.__name__} expected")
    return obj


def _view(reader: Reader, data: Any) -> ViewRecord:
    view = reader.build(ViewRecord, data, "views[]")
    if view.alert is not None:
        _checked(view, alert=str)
    return _checked(view, number=int, name=str, double=bool)


def _record(content: _File, reader: Reader, data: Any) -> BookRecord:
    record = reader.build(BookRecord, data, "books[]")
    _checked(record, idno=str, return_left=int, return_right=int)
    if not record.idno:
        raise ValueError("cote without idno")
    record.side = record.side if record.side in ("left", "right") else Side.RIGHT.value
    for name in ("last", "open_piece"):
        pair = getattr(record, name)
        if not (isinstance(pair, list) and all(type(n) is int for n in pair)):
            setattr(record, name, [])

    def slot(cls: type[SlotRecord], item: Any) -> SlotRecord:
        built = reader.build(cls, item, "slots[]")
        return _checked(built, page=int, piece=int, number=int, name=str, double=bool)

    def piece(item: Any) -> PieceRecord:
        built = reader.build(PieceRecord, item, "pieces[]")
        built.views = _list(content, built.views, lambda v: _view(reader, v))
        return _checked(built, last=int, last_left=int, last_right=int, bound=bool, side=str)

    def page(item: Any) -> PageRecord:
        built = reader.build(PageRecord, item, "pages[]")
        _checked(built, page=int, last=int, later=bool, saved_return=int)
        if built.page < 1:
            raise ValueError("page number")
        built.views = _list(content, built.views, lambda v: _view(reader, v))
        # Une pièce illisible reste à sa place, vide : les suivantes gardent leur numéro.
        pieces = built.pieces if isinstance(built.pieces, list) else []
        built.pieces = [_entry(content, lambda p=p: piece(p)) or PieceRecord() for p in pieces]
        return built

    record.pages = _list(content, record.pages, page)
    record.redo = _list(content, record.redo, lambda s: slot(SlotRecord, s))
    record.pending = _list(content, record.pending, lambda s: slot(PendingRecord, s))
    return record


def _sorted(record: BookRecord) -> BookRecord:
    record.pages.sort(key=lambda p: p.page)
    return record


# --- accord avec RAW/ ----------------------------------------------------------


def _restore_sides(
    records: list[BookRecord],
    last_names: Sequence[str],
    digits: int,
    transforms: tuple[CharTransform, ...],
) -> None:
    """Côté de chaque cote : celui de sa dernière page demandée."""
    for record in records:
        base = _base_of(record.idno, transforms)
        if base is None:
            continue
        for name in reversed(last_names):
            parsed = parse_name(name, base, digits)
            if parsed is not None and not parsed.piece:
                record.side = (Side.RIGHT if parsed.page % 2 else Side.LEFT).value
                break


def _base_of(idno: str, transforms: tuple[CharTransform, ...]) -> str | None:
    try:
        return name_base(idno, transforms)
    except NamingError:
        _logger.warning("book: no name can be built for %r", idno, exc_info=True)
        return None


def _reconcile(
    content: _File,
    raw: list[str],
    digits: int,
    transforms: tuple[CharTransform, ...],
    idno_of: dict[str, str],
) -> dict[str, list[Any]]:
    report: dict[str, list[Any]] = {"added": [], "missing": [], "ignored": [], "lost": []}
    records = {r.idno: r for r in content.records}
    bases: dict[str, str] = {}
    for idno in [*records, *idno_of.values()]:
        if idno and (base := _base_of(idno, transforms)) is not None:
            bases[idno] = base
        elif idno in records:
            del records[idno]
            content.skipped += 1
    owners: dict[str, str] = {}
    for record in records.values():
        for name in _record_names(record):
            owners[fold_name(name)] = record.idno
    hints = {fold_name(n): i for n, i in idno_of.items()}
    by_length = sorted(bases, key=lambda i: len(bases[i]), reverse=True)
    wanted: dict[str, dict[Key, str]] = {idno: {} for idno in records}
    for name in raw:
        folded = fold_name(name)
        candidates = [owners.get(folded), hints.get(folded), *by_length]
        for idno in candidates:
            if idno in bases and (parsed := parse_name(name, bases[idno], digits)) is not None:
                break
        else:
            idno = guess_base(name, digits)
            if idno is None:
                report["ignored"].append(name)
                continue
            bases[idno] = idno
            by_length = sorted(bases, key=lambda i: len(bases[i]), reverse=True)
            parsed = parse_name(name, idno, digits)
            assert parsed is not None
        key = (parsed.page, parsed.piece, parsed.view or 1)
        slots = wanted.setdefault(idno, {})
        if key in slots:
            # "X-045" et "X-045-001" ensemble : le nom numéroté tient la vue 1.
            kept, other = (name, slots[key]) if parsed.view else (slots[key], name)
            slots[key] = kept
            report["ignored"].append(other)
        else:
            slots[key] = name
    for idno, slots in wanted.items():
        fresh = idno not in records
        record = records.setdefault(idno, BookRecord(idno=idno))
        _apply(record, bases[idno], digits, slots, fresh, report)
    content.records = list(records.values())
    if content.current not in records:
        content.current = content.records[-1].idno if content.records else ""
    return report


def _is_free_slot(slot: SlotRecord, base: str, digits: int, seen: set[Key]) -> bool:
    """Place à refaire encore libre, dont le nom désigne bien cette place."""
    key = (slot.page, slot.piece, slot.number)
    parsed = parse_name(slot.name, base, digits)
    return (
        key not in seen
        and parsed is not None
        and (parsed.page, parsed.piece, parsed.view or 1) == key
    )


def _record_names(record: BookRecord) -> Iterable[str]:
    for page in record.pages:
        for item in (page, *page.pieces):
            for view in item.views:
                yield view.name


def _apply(
    record: BookRecord,
    base: str,
    digits: int,
    slots: dict[Key, str],
    fresh: bool,
    report: dict[str, list[Any]],
) -> None:
    """Accorde une cote avec les vues trouvées dans RAW/ (`slots`)."""
    idno = record.idno
    lost: list[LostNote] = report["lost"]
    pages: dict[int, PageRecord] = {}
    for page in record.pages:
        pages.setdefault(page.page, page)
    pending = {(p.page, p.piece, p.number): p for p in record.pending}
    seen: set[Key] = set()
    for page in pages.values():
        for index, item in enumerate((page, *page.pieces)):
            kept = []
            for view in item.views:
                key = (page.page, index, view.number)
                if key in seen:
                    continue
                if key in slots:
                    view.name = slots[key]
                elif key not in pending:
                    report["missing"].append(view.name)
                    if view.alert is not None:
                        lost.append(LostNote("alert", idno, *key, view.alert))
                    if view.double:
                        lost.append(LostNote("double", idno, *key))
                    continue
                seen.add(key)
                kept.append(view)
            item.views = kept
    for key in sorted(slots.keys() - seen):
        number, piece, view_number = key
        page = pages.setdefault(number, PageRecord(page=number))
        while len(page.pieces) < piece:
            page.pieces.append(PieceRecord())
        item = page.pieces[piece - 1] if piece else page
        item.views.append(ViewRecord(number=view_number, name=slots[key]))
        if not fresh:
            report["added"].append(slots[key])
        if isinstance(item, PieceRecord) and item.bound:
            if view_number % 2:
                item.last_right = max(item.last_right, view_number)
            else:
                item.last_left = max(item.last_left, view_number)
    record.pages = [pages[n] for n in sorted(pages)]
    for page in record.pages:
        if page.later and page.views:
            page.later = False
            lost.append(LostNote("later", idno, page.page))
        if page.page == 1:
            for view in page.views:
                if view.double:
                    view.double = False
                    lost.append(LostNote("double", idno, 1, 0, view.number))
        for item in (page, *page.pieces):
            item.views.sort(key=lambda v: v.number)  # l'écran les lit dans cet ordre
            item.last = item.latest()
    record.pending = [p for k, p in pending.items() if k not in slots and k in seen]
    record.redo = [s for s in record.redo if _is_free_slot(s, base, digits, seen)]

    def exists(pair: list[int]) -> bool:
        if len(pair) != 2 or pair[0] not in pages:
            return False
        return 0 <= pair[1] <= len(pages[pair[0]].pieces)

    if record.open_piece and not (exists(record.open_piece) and record.open_piece[1]):
        if len(record.open_piece) == 2:
            lost.append(LostNote("open", idno, *record.open_piece))
        record.open_piece = []
    taken = sorted(seen)
    if not exists(record.last):
        record.last = list(taken[-1][:2]) if taken else []
    if fresh and taken:
        # Sans le fichier, la suite reprend après la page la plus haute de chaque côté.
        record.return_left = max((p for p, i, _ in taken if not i and p % 2 == 0), default=0)
        record.return_right = max((p for p, i, _ in taken if not i and p % 2), default=0)
        record.side = (Side.RIGHT if record.last[0] % 2 else Side.LEFT).value
