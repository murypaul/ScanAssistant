"""Ce qui manque à un livre : résumé par cote, d'après `book.json` et les noms de RAW/.

Lecture seule : rien n'est écrit dans la campagne, même si `book.json` est abîmé.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from scanassistant.core.book import BookRecord
from scanassistant.core.book_names import parse_name
from scanassistant.core.naming import CharTransform, NamingError, fold_name, name_base
from scanassistant.journal.techlog import get_logger
from scanassistant.project.book_store import BookStore
from scanassistant.utils.persistence import SchemaTooNewError


@dataclass
class CoteSummary:
    cote: str
    photos: int = 0
    last_left: int = 0  # dernière page photographiée de chaque côté, 0 : aucune
    last_right: int = 0
    # Côtés arrêtés avant l'autre : (0 gauche ou 1 droite, dernière page, 0 : aucune photo).
    stopped: list[tuple[int, int]] = field(default_factory=list)
    empty: list[int] = field(default_factory=list)  # entre la première et la dernière d'un côté
    later_pages: list[int] = field(default_factory=list)
    later_pieces: list[tuple[int, int]] = field(default_factory=list)  # (page, pièce)
    redo: list[str] = field(default_factory=list)  # photos refusées, pas encore refaites
    waiting: list[str] = field(default_factory=list)  # demandées, fichier jamais reçu
    alerts: list[tuple[str, str]] = field(default_factory=list)  # (nom, motif)

    @property
    def complete(self) -> bool:
        return not (
            self.empty
            or self.stopped
            or self.later_pages
            or self.later_pieces
            or self.redo
            or self.waiting
            or self.alerts
        )


@dataclass
class BookSummary:
    cotes: list[CoteSummary] = field(default_factory=list)
    source: str = "file"  # "new" | "file" | "backup" | "rebuilt" | "newer" | "unreadable"
    missing: list[str] = field(default_factory=list)  # notés dans book.json, plus dans RAW/
    ignored: list[str] = field(default_factory=list)  # dans RAW/, hors de tout registre
    lost: int = 0  # annotations illisibles


class _ReadOnlyStore(BookStore):
    def _keep_damaged(self) -> None:
        return None  # la copie de côté appartient à la prise de vue


def read_book_summary(
    root: Path,
    raw_dir: Path,
    rows: Iterable[Mapping[str, str]],
    name_column: str,
    *,
    extensions: Sequence[str],
    digits: int,
    transforms: Sequence[CharTransform],
) -> BookSummary:
    """Résumé des cotes ; ne lève pas : `source` dit ce qui n'a pas pu être lu."""
    try:
        wanted = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions}
        raw = (
            sorted(
                p.stem
                for p in raw_dir.iterdir()
                if p.suffix.lower() in wanted and not p.name.startswith(".")
            )
            if raw_dir.is_dir()
            else []
        )
        idno_of = {row[name_column]: row.get("idno", "") for row in rows if row.get(name_column)}
        books, report = _ReadOnlyStore(root).load(
            raw, digits=digits, transforms=transforms, idno_of=idno_of
        )
        present = {fold_name(n) for n in raw}
        cotes = [
            _cote(record, present, digits, transforms)
            for record in sorted(books.records(), key=lambda r: natural_key(r.idno))
        ]
    except SchemaTooNewError:
        return BookSummary(source="newer")
    except Exception:
        get_logger().warning("book summary of %s unreadable", root, exc_info=True)
        return BookSummary(source="unreadable")
    return BookSummary(
        cotes=[c for c in cotes if c.photos or c.later_pages or c.later_pieces or c.waiting],
        source=report.source,
        missing=list(report.missing),
        ignored=list(report.ignored),
        lost=len(report.lost),
    )


def natural_key(text: str) -> list[tuple[int, int, str]]:
    """Ordre de lecture : « 3 P 2 » avant « 3 P 12 »."""
    parts: list[tuple[int, int, str]] = []
    digits = ""
    for char in text.casefold() + "\0":
        if char in "0123456789":
            digits += char
            continue
        if digits:
            parts.append((0, int(digits), ""))
            digits = ""
        parts.append((1, 0, char))
    return parts


def page_order(name: str, cote: str, digits: int, transforms: Sequence[CharTransform]) -> tuple:
    """Clé de tri d'une image : registre, page, pièce, vue ; les noms inconnus à la fin."""
    try:
        parsed = parse_name(name, name_base(cote, transforms), digits) if cote else None
    except NamingError:
        parsed = None
    place = (0, parsed.page, parsed.piece, parsed.view or 0) if parsed else (1, 0, 0, 0)
    return (natural_key(cote), *place, natural_key(name))


def _cote(
    record: BookRecord, present: set[str], digits: int, transforms: Sequence[CharTransform]
) -> CoteSummary:
    summary = CoteSummary(record.idno)
    pages = {p.page: p for p in record.pages}
    taken: set[int] = set()
    for page in record.pages:
        for index, item in enumerate((page, *page.pieces)):
            for view in item.views:
                if fold_name(view.name) not in present:
                    continue
                summary.photos += 1
                if view.alert is not None:
                    summary.alerts.append((view.name, view.alert))
                if not index:
                    taken.add(page.page)
                    facing = page.page + 1 if page.page % 2 == 0 else page.page - 1
                    neighbour = pages.get(facing)
                    # Une double page photographie aussi sa voisine restée sans vue.
                    if view.double and facing > 0 and not (neighbour and neighbour.views):
                        taken.add(facing)
            if index and not item.views and not item.removed:  # type: ignore[attr-defined]
                summary.later_pieces.append((page.page, index))
        if page.later and not page.views:
            summary.later_pages.append(page.page)
    first, top = min(taken, default=0), max(taken, default=0)
    for side in (0, 1):  # gauche (paires), droite (impaires)
        numbers = sorted(n for n in taken if n % 2 == side)
        begin = first if first % 2 == side else first + 1  # première page attendue de ce côté
        last = numbers[-1] if numbers else 0
        if numbers:
            setattr(summary, "last_right" if side else "last_left", last)
            summary.empty += [
                n for n in range(begin, last, 2) if n not in taken and n not in summary.later_pages
            ]
        # Les deux côtés finissent à une page l'un de l'autre : au-delà, il en manque.
        behind = range(last + 2 if last else begin, top, 2)
        if any(n not in summary.later_pages for n in behind):
            summary.stopped.append((side, last))
    summary.empty.sort()
    summary.redo = [slot.name for slot in record.redo if fold_name(slot.name) not in present]
    summary.waiting = [p.name for p in record.pending if fold_name(p.name) not in present]
    return summary
