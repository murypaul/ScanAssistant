"""Mode Livre : renommer un lot de photos sans les refaire.

Trois corrections : un feuillet oublié avant une page (les pages de ce côté avancent),
un vide à refermer (elles reculent), une cote mal saisie (tout le registre).

Le plan complet (fichiers, lignes d'inventaire, `book.json`, image en cours) est écrit
dans `book_renaming.json` avant le premier renommage. Phase `move` : les fichiers sont
renommés ; un échec les remet à leur place (`undo`). Phase `record` : les noms sont en
place, il reste à l'écrire partout. Chaque phase peut être refaite après une coupure :
l'avancement se lit dans les noms présents, chaque fichier étant reconnu à sa taille et
à sa date.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scanassistant.core.book import Book, BookRecord, PageRecord
from scanassistant.core.book_cotes import check_cote, used_cotes
from scanassistant.core.book_names import build_name, exceeds_digits, parse_name
from scanassistant.core.book_types import Side
from scanassistant.core.events import BookRenumbered, SessionEvent
from scanassistant.core.naming.errors import NamingError
from scanassistant.core.naming.series import name_base, normalize_idno
from scanassistant.core.naming.validation import fold_name
from scanassistant.core.recovery import read_journal_entries
from scanassistant.journal.techlog import get_logger
from scanassistant.metadata.xmp_sidecar import rename_in_raw_sidecar
from scanassistant.project.book_store import SCHEMA_VERSION
from scanassistant.project.campaign import IDNO_COLUMN
from scanassistant.project.inventory import SOURCE_FILE_COLUMN, STATUS_COLUMN
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.persistence import to_plain

if TYPE_CHECKING:
    from scanassistant.core.book_capture import BookCapture

PLAN_NAME = "book_renaming.json"
_TEMP_SUFFIX = ".renaming"  # changement de casse seul : passage par un nom d'attente
INSERT, CLOSE, COTE = "insert", "close", "cote"


class Refused(Exception):
    """Rien n'a été touché. `reason` désigne la phrase à dire, `details` la complète."""

    def __init__(self, reason: str, **details: object) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


class _Unknown(Exception):
    """Les fichiers ne ressemblent à aucune étape du plan."""


@dataclass(frozen=True)
class Summary:
    """Ce qui va changer, à dire avant de valider."""

    kind: str  # INSERT | CLOSE | COTE
    idno: str
    new_idno: str
    page: int
    photos: int
    first: str
    last: str
    new_first: str
    new_last: str


@dataclass(frozen=True)
class Offer:
    """Corrections de numéros possibles sur une page choisie."""

    insert: bool = False
    close: bool = False


def plan_path(capture: BookCapture) -> Path:
    return capture.session.paths.root / PLAN_NAME


def pending(capture: BookCapture) -> bool:
    """Vrai tant qu'un renommage n'est pas fini : rien ne doit être photographié.

    Dossier de campagne absent : la dernière réponse vaut toujours.
    """
    fs = capture.session.fs
    try:
        if fs.exists(plan_path(capture)):
            capture.rename_open = True
        elif fs.exists(capture.session.paths.root):
            capture.rename_open = False
    except OSError:
        get_logger().warning("book: renaming plan out of reach", exc_info=True)
    return capture.rename_open


# --- ce qui peut être proposé ---------------------------------------------------


def _same_side(page: int, other: int) -> bool:
    return page % 2 == other % 2


def _is_empty(record: PageRecord) -> bool:
    return not (record.views or record.later or any(not p.removed for p in record.pieces))


def offers(book: Book, page: int) -> Offer:
    """« Page oubliée avant » sur une page photographiée, « Refermer le vide » sur une
    page vide suivie de photos du même côté."""
    if page < 1 or book.record.open_piece:
        return Offer()
    record = next((p for p in book.record.pages if p.page == page), None)
    if record is not None and not _is_empty(record):
        return Offer(insert=bool(record.views or any(x.views for x in record.pieces)))
    later = any(
        p.page > page and _same_side(p.page, page) and not _is_empty(p) for p in book.record.pages
    )
    return Offer(close=later)


# --- plan ------------------------------------------------------------------------


def plan_shift(capture: BookCapture, page: int, step: int) -> tuple[Summary, dict[str, Any]]:
    """`step` : +2, un feuillet manque avant `page` ; -2, le vide à `page` se referme."""
    book = _ready(capture)
    record = book.record
    kind = INSERT if step > 0 else CLOSE
    first_moved = page if step > 0 else page + 2
    offer = offers(book, page)
    if step not in (2, -2) or not (offer.insert if step > 0 else offer.close):
        raise Refused("nothing" if record.open_piece == [] else "open_piece")
    digits = book.digits

    def moves(number: int) -> bool:
        return number >= first_moved and _same_side(number, page)

    names: dict[str, str] = {}
    pages: list[int] = []
    for stem, parsed in _files_of(capture, book):
        if step < 0 and parsed.page == page:
            raise Refused("not_empty", page=page)
        if moves(parsed.page):
            names[stem] = build_name(
                book.base, parsed.page + step, parsed.piece, parsed.view, digits
            )
            pages.append(parsed.page)
    if not names:
        raise Refused("nothing")
    top = max(p.page for p in record.pages if not _is_empty(p))
    if exceeds_digits(max(max(pages), top) + step, digits):
        raise Refused("limit", top=10**digits - 1)

    after = copy.deepcopy(record)
    if step < 0:
        after.pages = [p for p in after.pages if p.page != page]
        after.redo = [s for s in after.redo if s.page != page]
    else:
        after.pages = [p for p in after.pages if not (moves(p.page + step) and _is_empty(p))]
    kept = {p.page for p in after.pages if not moves(p.page)}
    if any(p.page + step in kept for p in after.pages if moves(p.page)):
        raise Refused("taken", name=f"{page:0{digits}d}")
    for moved in after.pages:
        if moves(moved.page):
            moved.page += step
            if moved.saved_return >= first_moved:
                moved.saved_return += step
            for item in (moved, *moved.pieces):
                for view in item.views:
                    view.name = names.get(view.name, view.name)
    for slot in after.redo:
        if moves(slot.page):
            parsed = parse_name(slot.name, book.base, digits)
            slot.page += step
            if parsed is not None:
                slot.name = build_name(book.base, slot.page, slot.piece, parsed.view, digits)
        if slot.return_before >= first_moved and _same_side(slot.return_before, page):
            slot.return_before += step
    for pair in (after.last, after.open_piece):
        if len(pair) == 2 and moves(pair[0]):
            pair[0] += step
    if step < 0 and after.last[:1] == [page]:
        after.last = []
    side = Side.RIGHT if page % 2 else Side.LEFT
    attr = "return_right" if side is Side.RIGHT else "return_left"
    returns = getattr(after, attr)
    if step > 0:
        setattr(after, attr, max(page - 2, 0))  # la page libérée est la prochaine
        after.side = side.value
    elif returns > page:
        setattr(after, attr, returns - 2)
    elif returns == page:
        setattr(after, attr, max(page - 2, 0))

    low, high = min(pages), max(pages)
    summary = Summary(
        kind,
        book.idno,
        book.idno,
        page,
        len(names),
        f"{low:0{digits}d}",
        f"{high:0{digits}d}",
        f"{low + step:0{digits}d}",
        f"{high + step:0{digits}d}",
    )
    return summary, _plan(capture, summary, book, after, names)


def plan_cote(capture: BookCapture, typed: str) -> tuple[Summary, dict[str, Any]]:
    """Donne au registre en cours la cote `typed`."""
    book = _ready(capture)
    session = capture.session
    campaign = session.campaign
    old, new = book.idno, normalize_idno(typed)
    if not new or new == old:
        raise Refused("same_cote")
    books = capture._load()
    others = [r for r in books.records() if r.idno != old]
    rows = [r for r in session.inventory.rows if r.get(IDNO_COLUMN, "") != old]
    used = used_cotes(rows, others)
    transforms = campaign.naming.build_transforms()
    try:
        check = check_cote(
            new,
            used,
            transforms,
            digits=book.digits,
            max_name_length=session._max_name_length,
        )
        base = name_base(new, transforms)
    except NamingError as exc:
        raise Refused("cote", text=exc) from exc
    if check.cote != new or new in used:
        raise Refused("cote_taken", cote=check.cote)

    names = {
        stem: build_name(base, p.page, p.piece, p.view, book.digits)
        for stem, p in _files_of(capture, book)
    }
    after = copy.deepcopy(book.record)
    after.idno = new
    for page in after.pages:
        for item in (page, *page.pieces):
            for view in item.views:
                view.name = names.get(view.name, view.name)
    for slot in after.redo:
        parsed = parse_name(slot.name, book.base, book.digits)
        if parsed is not None:
            slot.name = build_name(base, slot.page, slot.piece, parsed.view, book.digits)
    ordered = sorted(names, key=_order)
    summary = Summary(
        COTE,
        old,
        new,
        0,
        len(names),
        ordered[0] if ordered else "",
        ordered[-1] if ordered else "",
        names[ordered[0]] if ordered else "",
        names[ordered[-1]] if ordered else "",
    )
    return summary, _plan(capture, summary, book, after, names)


def _order(name: str) -> tuple[int, str]:
    return len(name), name


def _ready(capture: BookCapture) -> Book:
    """Le registre en cours, si rien n'est en route ; `Refused` sinon."""
    session = capture.session
    if pending(capture):
        raise Refused("unfinished")
    state = session.state
    if state.book_rename is not None or state.book_reject is not None:
        raise Refused("unfinished")
    if session.paused or session._suspended_code is not None:
        raise Refused("suspended")
    if session._csv_write_suspended or session._inventory_unsaved or state.unwritten_rows:
        raise Refused("inventory")
    busy = capture.pending() or capture._firing or session._pending_ingest or state.pause_queue
    if busy or any(m.get("shot") for m in state.file_marks.values()):
        raise Refused("receiving")
    book = capture.actions
    if not isinstance(book, Book):
        raise Refused("no_book")
    return book


def _extensions(capture: BookCapture) -> set[str]:
    return {e.lower() for e in capture.session.campaign.capture.extensions}


def _files_of(capture: BookCapture, book: Book) -> Iterable[tuple[str, Any]]:
    """(nom, lecture) des RAW de ce registre. Une vue sans son fichier : refus."""
    session = capture.session
    books = capture._load()
    extensions = _extensions(capture)
    try:
        stems = sorted(
            {
                p.stem
                for p in session.fs.list_dir(session.paths.raw_dir)
                if p.suffix.lower() in extensions and not p.name.startswith(".")
            }
        )
    except OSError as exc:
        raise Refused("unreadable", name=session.paths.raw_dir.name) from exc
    own = {fold_name(n) for n in book.view_names()}
    missing = own - {fold_name(s) for s in stems}
    if missing:
        raise Refused("missing", name=next(n for n in book.view_names() if fold_name(n) in missing))
    foreign: set[str] = set()
    longer: list[str] = []
    for idno in books.idnos():
        other = books.get(idno)
        if other is not None and idno != book.idno:
            foreign.update(fold_name(n) for n in other.view_names())
            if len(other.base) > len(book.base):
                longer.append(other.base)
    found = []
    for stem in stems:
        parsed = parse_name(stem, book.base, book.digits)
        if fold_name(stem) in own:
            if parsed is None:
                raise Refused("unreadable", name=stem)
        elif (
            parsed is None
            or fold_name(stem) in foreign
            or any(parse_name(stem, base, book.digits) for base in longer)
        ):
            continue
        found.append((stem, parsed))
    return found


def _plan(
    capture: BookCapture,
    summary: Summary,
    book: Book,
    after: BookRecord,
    names: dict[str, str],
) -> dict[str, Any]:
    """Tout ce qu'il faudra écrire, figé avant de toucher à quoi que ce soit."""
    session = capture.session
    books = capture._load()
    fs = session.fs
    root = session.paths.root
    raw_dir = session.paths.raw_dir
    sources = {fold_name(n) for n in names}
    taken = {fold_name(n) for n in session._taken_names()}
    for idno in books.idnos():
        other = books.get(idno)
        if other is not None and idno != book.idno:
            taken.update(fold_name(n) for n in other.view_names())
    for target in names.values():
        if fold_name(target) in taken - sources:
            raise Refused("taken", name=target)

    # Ordre : un nom n'est donné qu'après que son porteur l'a quitté.
    case_only = any(fold_name(o) == fold_name(n) for o, n in names.items())
    up = summary.kind == INSERT
    ordered = sorted(names, key=_order, reverse=up)
    extensions = _extensions(capture)
    files: list[tuple[Path, Path]] = []
    try:
        linked = fs.list_dir(raw_dir)
        for old in ordered:
            new = names[old]
            own = sorted(
                (p for p in linked if p.stem == old and p.suffix.lower() in extensions),
                key=lambda p: p.name,
            )
            own += sorted(
                p
                for p in linked
                if p.name.startswith(f"{old}.")
                and not (p.stem == old and p.suffix.lower() in extensions)
            )
            files += [(p, p.with_name(new + p.name[len(old) :])) for p in own]
            files += [
                (f.path, f.directory / f.renamed(new))
                for f in session._image_files(old, include_raw=False)
            ]
        moving = {source for source, _target in files}
        moves = []
        for source, target in files:
            if not case_only and target not in moving and fs.exists(target):
                raise Refused("taken", name=target.name)
            stat = fs.stat(source)
            moves.append(
                [_relative(source, root), _relative(target, root), stat.size, repr(stat.mtime)]
            )
    except OSError as exc:
        raise Refused("unreadable", name=str(exc)) from exc
    if case_only:
        waits = [[src, dst + _TEMP_SUFFIX, size, mtime] for src, dst, size, mtime in moves]
        moves = waits + [[dst + _TEMP_SUFFIX, dst, size, mtime] for _src, dst, size, mtime in moves]

    state = session.state
    column = session.inventory.name_column
    old_idno, new_idno = summary.idno, summary.new_idno
    rows_before, rows_after = [], []
    for row in session.inventory.rows:
        renamed = names.get(row[column])
        recoted = old_idno != new_idno and row.get(IDNO_COLUMN, "") == old_idno
        if renamed is None and not recoted:
            continue
        rows_before.append(dict(row))
        changed = dict(row)
        changed[column] = renamed or row[column]
        if recoted:
            changed[IDNO_COLUMN] = new_idno
        rows_after.append(changed)

    records = [after if r.idno == old_idno else r for r in books.records()]
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "current": new_idno if books.current_idno == old_idno else books.current_idno,
        "books": [to_plain(r) for r in records],
    }
    for key, value in books.unknown_fields.items():
        data.setdefault(key, value)
    current = state.current_image
    return {
        "version": 1,
        "phase": "move",
        "summary": vars(summary),
        "names": [[o, names[o]] for o in ordered],
        "moves": moves,
        "rows_before": rows_before,
        "rows_after": rows_after,
        "book": json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n",
        "current_image": names.get(current.assigned_name) if current is not None else None,
        "errors": [names.get(e.name, e.name) for e in state.error_images],
    }


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


# --- exécution -------------------------------------------------------------------


def apply(capture: BookCapture, plan: dict[str, Any]) -> list[SessionEvent]:
    """Exécute un plan frais (`plan_shift`, `plan_cote`).

    `Refused` si le plan ne peut pas être écrit : rien n'a bougé. Ensuite le résultat
    est dit par un événement `BookRenumbered` : fait, annulé, ou en attente.
    """
    try:
        _write_plan(capture, plan)
    except OSError as exc:
        _discard(capture)
        raise Refused("plan_unwritten", error=str(exc)) from exc
    _log(capture, "book_renumber_planned", _about(plan))
    return _run(capture, plan)


def resume(capture: BookCapture) -> list[SessionEvent]:
    """Finit (ou annule) le renommage qu'une coupure ou une panne a laissé en route."""
    if not pending(capture):
        return []
    path = plan_path(capture)
    try:
        data = capture.session.fs.read_bytes(path)
    except OSError as exc:
        capture._report("book_renumber_read", exc, key="plan")
        return []
    events = capture.session._disk_failure_over("book_renumber_read")
    try:
        plan = json.loads(data.decode("utf-8"))
        if plan["version"] != 1 or plan["phase"] not in ("move", "undo", "record"):
            raise ValueError("unknown renaming plan")
        Summary(**plan["summary"])
    except (ValueError, KeyError, TypeError) as exc:
        return events + _set_aside_plan(capture, path, exc)
    return events + _run(capture, plan)


def _set_aside_plan(capture: BookCapture, path: Path, error: Exception) -> list[SessionEvent]:
    """Plan illisible : mis de côté seulement si aucun nom n'est resté à moitié changé.

    Sinon il reste, et la prise avec lui, jusqu'à ce que les noms concordent ou que
    l'opérateur le supprime.
    """
    try:
        whole = _names_whole(capture)
        if whole:
            capture.session.fs.rename(path, path.with_name(f"{PLAN_NAME}.invalid"))
    except OSError as exc:
        capture._report("book_renumber_read", exc, key="plan")
        return []
    first = "book_renumber_plan:plan" not in capture._reported
    capture._reported.add("book_renumber_plan:plan")
    if not first and not whole:
        return []
    idno = _planned_idno(capture)
    get_logger().warning("book: unreadable renaming plan (%s), names whole: %s", error, whole)
    _log(
        capture,
        "book_renumber_plan_unreadable",
        {"idno": idno, "names_whole": whole, "error": str(error)},
        level="warn" if whole else "error",
    )
    if whole:
        capture._reported.discard("book_renumber_plan:plan")
    status = "plan_dropped" if whole else "blocked"
    return [BookRenumbered(status, "insert", 0, idno, "", 0)]


def _names_whole(capture: BookCapture) -> bool:
    """Vrai si chaque RAW a sa ligne et chaque ligne validée son RAW : un renommage
    resté à moitié laisse toujours un nom d'un côté sans l'autre."""
    session = capture.session
    if not session.fs.exists(session.paths.raw_dir):
        raise OSError("folder out of reach: RAW")
    inventory = session.inventory
    column = inventory.name_column
    rows = {r[column] for r in inventory.rows}
    done = {r[column] for r in inventory.rows if r[STATUS_COLUMN] == "done"}
    raw = set(capture._raw_names())
    return raw <= rows and done <= raw


def _planned_idno(capture: BookCapture) -> str:
    """Cote du dernier renommage annoncé au journal, à défaut la cote en cours."""
    try:
        entries = read_journal_entries(capture.session.paths, capture.session.fs)
    except OSError:
        entries = []
    for entry in reversed(entries):
        if entry.get("action") == "book_renumber_planned":
            return str(entry.get("details", {}).get("idno", ""))
    return capture.session.state.current_idno


def _run(capture: BookCapture, plan: dict[str, Any]) -> list[SessionEvent]:
    summary = Summary(**plan["summary"])
    session = capture.session
    capture.rename_open = True  # known even if the folder goes away right now
    with session._exports_lock:
        try:
            if plan["phase"] == "move":
                try:
                    _move(capture, plan, forward=True)
                    plan["phase"] = "record"
                    _write_plan(capture, plan)
                except (OSError, _Unknown) as exc:
                    plan["phase"] = "undo"
                    plan["error"] = str(exc)
                    get_logger().warning("book: renaming undone", exc_info=True)
                    _write_plan(capture, plan)
            if plan["phase"] == "undo":
                _move(capture, plan, forward=False)
                _forget_plan(capture)
                _log(capture, "book_renumber_undone", _about(plan), level="warn")
                capture._reported.discard("book_renumber:stuck")
                cleared = session._disk_failure_over("book_renumber")
                return [*cleared, _event("undone", summary, plan.get("error", ""))]
            events = _record(capture, plan)
            events += session._disk_failure_over("book_renumber")
        except Exception as exc:
            # Le plan reste : reprise au prochain passage, la prise attend.
            first = "book_renumber:stuck" not in capture._reported
            capture._report("book_renumber", exc, key="stuck")
            return [_event("stuck", summary, str(exc))] if first else []
    capture._reported.discard("book_renumber:stuck")
    return [*events, _event("done", summary, plan.get("lost", ""))]


def _event(status: str, summary: Summary, error: str) -> BookRenumbered:
    return BookRenumbered(
        status, summary.kind, summary.page, summary.new_idno, error, summary.photos
    )


def _move(capture: BookCapture, plan: dict[str, Any], *, forward: bool) -> None:
    """Renomme depuis là où l'on en est, jusqu'au bout ou jusqu'au début."""
    session = capture.session
    root = session.paths.root
    moves = plan["moves"]
    done, absent = _progress(capture, moves)
    todo = moves[done:] if forward else moves[:done][::-1]
    for source, target, size, mtime in todo:
        if not forward:
            source, target = target, source
        path = root / source
        if not session.fs.exists(path):
            absent.add(source)  # disparu : les autres sont renommés, il est signalé
            continue
        stat = session.fs.stat(path)
        if stat.size != size or repr(stat.mtime) != mtime:
            raise _Unknown(f"{path.name} changed")
        session.fs.rename(path, root / target)
    if absent:
        plan["lost"] = ", ".join(sorted(Path(a).name for a in absent))
        _log(capture, "book_renumber_missing", {"files": sorted(absent)}, level="error")


def _progress(capture: BookCapture, moves: Sequence[list[Any]]) -> tuple[int, set[str]]:
    """(nombre de renommages faits, fichiers disparus), lus dans les noms présents.

    Après k renommages, l'ensemble des noms occupés n'est le même pour aucun autre k.
    """
    root = capture.session.paths.root
    involved = {m[0] for m in moves} | {m[1] for m in moves}
    present: set[str] = set()
    for folder in {(root / p).parent for p in involved}:
        if not capture.session.fs.exists(folder):  # disque absent : attendre, ne rien conclure
            raise OSError(f"folder out of reach: {folder.name}")
        present.update(_relative(p, root) for p in capture.session.fs.list_dir(folder))
    present &= involved
    if moves and not present:
        raise OSError("none of the files can be found")
    occupied: set[str] = set()
    produced: set[str] = set()
    for source, target, _size, _mtime in moves:
        if source not in produced:
            occupied.add(source)
        produced.add(target)
    best: tuple[int, int, set[str]] | None = None
    for done in range(len(moves) + 1):
        if done:
            occupied.discard(moves[done - 1][0])
            occupied.add(moves[done - 1][1])
        if present <= occupied:
            lost = len(occupied) - len(present)
            if best is None or lost < best[0]:
                best = (lost, done, occupied - present)
    if best is None:
        raise _Unknown("unexpected files among the names being changed")
    return best[1], best[2]


def _record(capture: BookCapture, plan: dict[str, Any]) -> list[SessionEvent]:
    """Les noms sont en place : XMP, inventaire, `book.json`, état. Refaisable."""
    session = capture.session
    summary = Summary(**plan["summary"])
    state = session.state
    raw_dir = session.paths.raw_dir
    for old, new in plan["names"]:
        sidecar = raw_dir / f"{new}.xmp"
        if session.fs.exists(sidecar):
            _rewrite_sidecar(capture, sidecar, old, new, summary)

    events = _write_rows(capture, plan)
    # L'état suit les lignes aussitôt : une sortie de la prise valide l'image en cours.
    if state.current_idno == summary.idno:
        state.current_idno = summary.new_idno
    for mark in state.file_marks.values():  # fichier arrivé pendant le renommage
        if mark.get("idno") == summary.idno:
            mark["idno"] = summary.new_idno
    current = state.current_image
    if current is not None and plan["current_image"]:
        current.assigned_name = plan["current_image"]
    for error, name in zip(state.error_images, plan["errors"], strict=False):
        error.name = name
    session._persist_state()
    atomic_write_text(capture.store.path, plan["book"])
    try:
        atomic_write_text(capture.store.backup_path, plan["book"])
    except OSError:
        get_logger().warning("book: backup copy not written", exc_info=True)
    capture.forget_loaded()
    if session._state_unsaved:
        raise OSError("state.json could not be saved")
    names = dict(plan["names"])
    session._session_history = [
        replace(e, name=names[e.name]) if e.name in names else e for e in session._session_history
    ]
    column = session.inventory.name_column
    sources = {r[column]: r.get(SOURCE_FILE_COLUMN, "") for r in plan["rows_after"]}
    for old, new in plan["names"]:
        _log(
            capture,
            "renamed",
            {
                "old": old,
                "new": new,
                "idno": summary.new_idno,
                "source_file": sources.get(new, ""),
            },
            image=new,
        )
    _log(capture, "book_renumbered", _about(plan))
    _forget_plan(capture)
    return events


def _write_rows(capture: BookCapture, plan: dict[str, Any]) -> list[SessionEvent]:
    """Remplace les lignes touchées par leur nouvelle forme, à la même place."""
    session = capture.session
    inventory = session.inventory
    column = inventory.name_column
    affected = {r[column] for r in (*plan["rows_before"], *plan["rows_after"])}
    if not affected:
        return []
    at = next((i for i, r in enumerate(inventory.rows) if r[column] in affected), None)
    kept = [r for r in inventory.rows if r[column] not in affected]
    at = len(kept) if at is None else at
    kept[at:at] = [dict(r) for r in plan["rows_after"]]
    inventory.rows[:] = kept
    inventory.cursor = min(inventory.cursor, max(len(kept) - 1, 0))
    state = session.state
    state.csv_cursor = inventory.cursor
    events = session._save_inventory()
    if session._inventory_unsaved or session._csv_write_suspended:
        state.unwritten_rows = inventory.unwritten_rows()
    return events


def _rewrite_sidecar(
    capture: BookCapture, sidecar: Path, old: str, new: str, summary: Summary
) -> None:
    fs = capture.session.fs
    try:
        content = fs.read_text(sidecar)
        renamed = rename_in_raw_sidecar(content, old, new)
        if summary.idno != summary.new_idno:
            renamed = _replace_element(renamed, summary.idno, summary.new_idno)
        if renamed != content:
            fs.write_text(sidecar, renamed)
    except (OSError, UnicodeError) as exc:
        _log(
            capture,
            "missing",
            {"reason": str(exc), "file": str(sidecar)},
            image=new,
            level="warn",
        )
        capture._report("book_renumber_xmp", exc, key=new)


def _replace_element(content: str, old: str, new: str) -> str:
    element = "<Iptc4xmpExt:AOSourceInvNo>{}</Iptc4xmpExt:AOSourceInvNo>"
    escaped = [
        v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for v in (old, new)
    ]
    return content.replace(element.format(escaped[0]), element.format(escaped[1]))


def _write_plan(capture: BookCapture, plan: dict[str, Any]) -> None:
    capture.session.fs.write_text(plan_path(capture), json.dumps(plan, ensure_ascii=False))


def _forget_plan(capture: BookCapture) -> None:
    capture.session.fs.remove(plan_path(capture))
    capture.rename_open = False


def _discard(capture: BookCapture) -> None:
    try:
        if pending(capture):
            _forget_plan(capture)
    except OSError:
        get_logger().warning("book: renaming plan not removed", exc_info=True)


def _about(plan: dict[str, Any]) -> dict[str, object]:
    summary = plan["summary"]
    return {
        "kind": summary["kind"],
        "idno": summary["idno"],
        "new_idno": summary["new_idno"],
        "page": summary["page"],
        "photos": summary["photos"],
        "files": len(plan["moves"]),
    }


def _log(
    capture: BookCapture,
    action: str,
    details: dict[str, object],
    *,
    image: str | None = None,
    level: str = "info",
) -> None:
    try:
        capture.session.journal.log("NAMING", action, image=image, level=level, details=details)
    except OSError:
        get_logger().warning("book: %s not journaled", action, exc_info=True)
