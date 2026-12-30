"""Mode Livre : rejet d'une photo rangée, récente ou ancienne.

Le RAW et ses fichiers liés vont dans `REJECTED/`, sans rien écraser, la ligne
d'inventaire disparaît et la place redevient à prendre sous le même nom.

L'intention est notée dans `state.book_reject` avant le premier déplacement : après
une coupure, la reprise termine le rejet. La taille et la date du RAW y sont notées :
une photo refaite depuis sous le même nom n'est jamais prise pour l'ancienne.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from scanassistant.core.book import SlotRecord
from scanassistant.core.book_types import ViewRef
from scanassistant.core.events import ImageRejected, ImageStateChanged, SessionEvent
from scanassistant.journal.techlog import get_logger
from scanassistant.project.inventory import SOURCE_FILE_COLUMN

if TYPE_CHECKING:
    from scanassistant.core.book_capture import BookCapture


class NotRejected(Exception):
    """Rien n'a bougé : la photo reste dans RAW/."""


def reject(capture: BookCapture, idno: str, ref: ViewRef) -> list[SessionEvent]:
    """Rejette la vue `ref` de la cote `idno`.

    `NotRejected` si rien n'a pu être fait. Une panne après le déplacement du RAW
    est journalisée et signalée par un événement ; la reprise suivante termine.
    """
    session = capture.session
    finish_interrupted(capture)  # un rejet resté en route passe d'abord
    if session.state.book_reject is not None:  # sa note serait perdue
        raise NotRejected("an earlier rejection is not finished")
    book = capture.actions
    view = None if book is None or book.idno != idno else book.view_at(ref)
    if view is None:
        raise NotRejected("no such photo")
    name = view.name
    intent = {
        "idno": idno,
        "name": name,
        "page": str(ref.item.page),
        "piece": str(ref.item.piece),
        "number": str(ref.number),
        "double": "1" if view.double else "0",
    }
    with session._exports_lock:
        try:
            raw = _raw_of(capture, name)
            if raw is None:  # disque absent ou fichier retiré : rien n'est touché
                raise FileNotFoundError(f"{name} not found in RAW")
            row = session.inventory.row(name)
            source = (row or {}).get(SOURCE_FILE_COLUMN, "")
            stem = f"{Path(source).stem}__{name}" if source else name
            stat = session.fs.stat(raw)
            target = _free(capture, stem, raw.suffix)
            intent |= {
                "raw": raw.name,
                "to": target.name,
                "size": str(stat.size),
                "mtime": repr(stat.mtime),
            }
            session.state.book_reject = intent
            session._persist_state()
            _journal(capture, "reject_started", name, {"to": target.name})
            session.paths.rejected_dir.mkdir(exist_ok=True)
            session.fs.rename(raw, target)
        except OSError as exc:
            _clear(capture)
            _journal(capture, "reject_failed", name, {"error": str(exc)}, level="error")
            raise NotRejected(str(exc)) from exc
        return _finish(capture, intent)


def finish_interrupted(capture: BookCapture) -> list[SessionEvent]:
    """Termine le rejet qu'une coupure ou une panne a laissé en route ; rien sinon."""
    session = capture.session
    intent = session.state.book_reject
    if intent is None:
        return []
    with session._exports_lock:
        try:
            if not _raw_moved(capture, intent):
                _journal(capture, "reject_abandoned", intent["name"], {}, level="warn")
                _clear(capture)
                return []
            return _finish(capture, intent)
        except Exception as exc:  # retenté à la prochaine reprise
            capture._report("book_reject", exc, key=intent["name"])
            return []


def _raw_moved(capture: BookCapture, intent: dict[str, str]) -> bool:
    """Déplace le RAW s'il est encore là. Faux : il n'y a plus rien à terminer."""
    session = capture.session
    fs = session.fs
    if "raw" not in intent or "to" not in intent:
        return False
    source = session.paths.raw_dir / intent["raw"]
    target = session.paths.rejected_dir / intent["to"]

    def is_it(path: Path) -> bool:
        if not fs.exists(path):
            return False
        stat = fs.stat(path)
        return str(stat.size) == intent.get("size") and repr(stat.mtime) == intent.get("mtime")

    if is_it(target):
        # Une autre photo a pu prendre le nom depuis : elle garde sa ligne et sa page.
        return not fs.exists(source)
    if not is_it(source):
        return False
    if fs.exists(target):
        target = _free(capture, target.stem, target.suffix)
        intent["to"] = target.name
    fs.rename(source, target)
    return True


def _finish(capture: BookCapture, intent: dict[str, str]) -> list[SessionEvent]:
    """Tout ce qui suit le déplacement du RAW ; peut être refait sans dommage."""
    session = capture.session
    name = intent["name"]
    events: list[SessionEvent] = []
    stuck = _move_linked(capture, intent)

    def offer(books: object) -> None:
        book = books.get(intent["idno"])  # type: ignore[attr-defined]
        if book is None:
            return
        book.offer_again(
            SlotRecord(
                page=int(intent["page"]),
                piece=int(intent["piece"]),
                number=int(intent["number"]),
                name=name,
                double=intent.get("double") == "1",
            )
        )

    capture.removed(name)  # vue encore là
    capture._call(offer)  # vue partie avec son fichier à la relecture de la cote
    saved = True
    try:
        if session.inventory.row(name) is not None:
            session._remove_inventory_row(name, cause="reject")
            events.extend(session._save_inventory())
    except OSError as exc:  # liste ouverte ailleurs : écrite à la prochaine occasion
        saved = False
        capture._report("book_reject_inventory", exc, key=name)
    current = session.state.current_image
    if current is not None and current.assigned_name == name:
        session.state.current_image = None
        events.append(ImageStateChanged(name=name, previous="IN_REVIEW", new="REJECTED"))
    session._session_history = [e for e in session._session_history if e.name != name]
    session._forget_error(name)
    _journal(
        capture,
        "rejected",
        name,
        {"to": str(session.paths.rejected_dir / intent["to"]), "left": stuck},
    )
    events.insert(0, ImageRejected(name=name))
    if saved:
        _clear(capture)
    if stuck:
        error = OSError(f"not moved to REJECTED: {', '.join(stuck)}")
        capture._report("book_reject_linked", error, key=name)
    return events


def _move_linked(capture: BookCapture, intent: dict[str, str]) -> list[str]:
    """XMP et autres fichiers du même nom ; rend ceux qui sont restés dans RAW/."""
    session = capture.session
    name = intent["name"]
    stem = Path(intent["to"]).stem
    stuck = []
    try:
        entries = session.fs.list_dir(session.paths.raw_dir)
    except OSError:
        get_logger().warning("book: RAW unreadable while rejecting %s", name, exc_info=True)
        return []
    for path in entries:
        if not path.name.startswith(f"{name}."):
            continue
        try:
            session.fs.rename(path, _free(capture, stem, path.name[len(name) :]))
        except OSError:
            get_logger().warning("book: %s not moved to REJECTED", path, exc_info=True)
            stuck.append(path.name)
    return stuck


def _raw_of(capture: BookCapture, name: str) -> Path | None:
    session = capture.session
    extensions = {e.lower() for e in session.campaign.capture.extensions}
    for path in session.fs.list_dir(session.paths.raw_dir):
        if path.stem == name and path.suffix.lower() in extensions:
            return path
    return None


def _free(capture: BookCapture, stem: str, suffix: str) -> Path:
    """Premier nom libre de `REJECTED/` : rien n'y est jamais écrasé."""
    folder = capture.session.paths.rejected_dir
    path = folder / f"{stem}{suffix}"
    number = 2
    while capture.session.fs.exists(path):
        path = folder / f"{stem}__{number}{suffix}"
        number += 1
    return path


def _clear(capture: BookCapture) -> None:
    capture.session.state.book_reject = None
    capture._persist()


def _journal(
    capture: BookCapture,
    action: str,
    name: str,
    details: dict[str, object],
    *,
    level: str = "info",
) -> None:
    try:
        capture.session.journal.log("REJECT", action, image=name, level=level, details=details)
    except OSError:
        get_logger().warning("book: %s of %s not journaled", action, name, exc_info=True)
