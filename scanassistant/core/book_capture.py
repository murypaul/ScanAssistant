"""Prise réelle du mode Livre : le nom fixé au déclenchement suit le fichier reçu.

`CaptureSession.book` porte une instance de `BookCapture` pour une campagne `book`.
Les photos demandées attendent leur fichier dans `state.book_shots`, la plus ancienne
d'abord ; à la détection, le fichier prend la demande (`file_marks`). La seconde vue
d'une page fait renommer la première, une fois le nouveau fichier à l'abri dans RAW/.

Aucune méthode ne lève : une panne est journalisée et rendue en événement au `pump()`
suivant.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scanassistant.core import book_reject, book_rename
from scanassistant.core.book import Book, Books
from scanassistant.core.book_cotes import CoteCheck, check_cote, used_cotes
from scanassistant.core.book_names import build_name, parse_name
from scanassistant.core.book_types import BookActions, Item, Shot, ViewRef
from scanassistant.core.events import (
    BookCheckNames,
    BookExtraFiles,
    BookFilesLeft,
    BookLoaded,
    BookNameTaken,
    BookRenameFailed,
    BookShotDropped,
    BookShotSaved,
    ImageRenamed,
    SessionEvent,
)
from scanassistant.core.naming.errors import NamingError
from scanassistant.core.naming.series import name_base, normalize_idno
from scanassistant.core.recovery import read_journal_entries
from scanassistant.i18n import msg
from scanassistant.journal.techlog import get_logger
from scanassistant.project.book_store import BookReport, BookStore
from scanassistant.project.campaign import IDNO_COLUMN, KIND_COLUMN
from scanassistant.project.inventory import SOURCE_FILE_COLUMN
from scanassistant.project.state import IgnoredFile
from scanassistant.watcher.monitor import Detected, MonitorEvent, is_candidate_file

if TYPE_CHECKING:
    from scanassistant.core.session import CaptureSession

# Sans fichier ni nouvelle demande pendant ce délai, les demandes en attente sont abandonnées.
NO_FILE_TIMEOUT_S = 60.0
# Un fichier détecté et absent depuis ce délai ne reviendra pas : sa demande est abandonnée.
VANISHED_AFTER_S = 5.0


def _pack(shot: Shot) -> dict[str, Any]:
    return {
        "idno": shot.idno,
        "page": shot.view.item.page,
        "piece": shot.view.item.piece,
        "number": shot.view.number,
        "name": shot.name,
        "double": shot.double,
        "rename_first": list(shot.rename_first) if shot.rename_first else None,
        "over_limit": shot.over_limit,
    }


def _without_rejected(report: BookReport, intent: dict[str, str] | None) -> BookReport:
    """Un rejet en cours n'est ni un fichier manquant ni une note perdue."""
    if intent is None:
        return report
    name = intent["name"]
    key = tuple(intent.get(k, "") for k in ("idno", "page", "piece", "number"))
    lost = (n for n in report.lost if (n.idno, str(n.page), str(n.piece), str(n.number)) != key)
    return replace(
        report,
        missing=tuple(m for m in report.missing if m != name),
        lost=tuple(lost),
    )


def _key(shot: Shot) -> tuple[str, ViewRef]:
    """Identité d'une demande : son nom peut changer pendant l'attente, pas sa place."""
    return shot.idno, shot.view


def _unpack(data: Any) -> Shot | None:
    """Demande relue de `state.json` ; None si elle est inutilisable."""
    try:
        rename = data.get("rename_first")
        shot = Shot(
            idno=str(data["idno"]),
            view=ViewRef(Item(int(data["page"]), int(data["piece"])), int(data["number"])),
            name=str(data["name"]),
            double=bool(data.get("double")),
            rename_first=(str(rename[0]), str(rename[1])) if rename else None,
            over_limit=bool(data.get("over_limit")),
        )
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return None
    return shot if shot.idno and shot.name else None


class BookCapture:
    """Façade de l'écran et de la session pour une campagne `book`."""

    def __init__(self, session: CaptureSession) -> None:
        self.session = session
        self.store = BookStore(session.paths.root)
        self.report: BookReport | None = None  # ce que le chargement a réparé ou perdu
        self._books: Books | None = None
        self._outbox: list[SessionEvent] = []
        self._activity: float | None = None  # dernière demande, réception ou réponse du boîtier
        self._recovered = False
        self.rename_open = False  # last answer of `book_rename.pending`
        self._reported: set[str] = set()
        self.unsaved = False  # `book.json` could not be written: kept, tried again
        self._present: dict[tuple[str, ViewRef], set[str]] = {}  # fichiers là à la demande
        self._renames: list[tuple[str, str]] = []  # renommés avant le chargement des cotes
        self._firing: set[tuple[str, ViewRef]] = set()  # boîtier pas encore répondu
        self._held_since: float | None = None
        self._missing: dict[str, float] = {}  # fichiers détectés puis introuvables

    # --- façade de l'écran ------------------------------------------------------

    @property
    def actions(self) -> BookActions | None:
        """Gestes et image de la cote en cours ; None sans cote ou si `book.json` est refusé."""
        idno = self.session.state.current_idno
        if not idno or self.renaming:  # noms à moitié changés : rien à lire
            return None
        try:
            return self._load().open(idno)
        except Exception as exc:
            self._report("book_open", exc, key=idno)
            return None

    def request_shot(self) -> Shot | None:
        """À appeler avant d'actionner le boîtier : fixe le nom et met la demande en file.

        None (pas de cote, `book.json` refusé) : ne pas déclencher.
        """
        self._recover_once()
        idno = self.session.state.current_idno
        if not idno or self.renaming:
            return None
        try:
            shot = self._book(idno).request_shot()
        except Exception as exc:
            self._report("book_request", exc)
            return None
        self._present[_key(shot)] = {p.name for p in self._watched_files()}
        self._firing.add(_key(shot))
        self.session.state.book_shots.append(_pack(shot))
        self._activity = None
        self._journal("book_shot_requested", shot, {"idno": shot.idno})
        self._persist()
        return shot

    @property
    def renaming(self) -> bool:
        """Vrai tant qu'un renommage de lot n'est pas fini : aucune photo n'est rangée."""
        return book_rename.pending(self)

    def resume_renaming(self) -> None:
        """Avant toute reprise : finit ou annule un renommage de lot resté en route."""
        try:
            self._outbox.extend(book_rename.resume(self))
        except Exception as exc:
            self._report("book_renumber", exc, key="resume")

    def forget_loaded(self) -> None:
        """Les noms ont changé sous les cotes : elles seront relues."""
        self._books, self.report = None, None
        self.unsaved = False  # the file has just been written by the renaming
        self._renames = []
        self._present.clear()
        self._missing.clear()

    def preview_shift(self, page: int, step: int) -> book_rename.Summary:
        """Ce qui changerait ; `book_rename.Refused` si c'est impossible."""
        self._recover_once()
        return book_rename.plan_shift(self, page, step)[0]

    def preview_cote(self, cote: str) -> book_rename.Summary:
        self._recover_once()
        return book_rename.plan_cote(self, cote)[0]

    def renumber(self, shown: book_rename.Summary) -> list[SessionEvent]:
        """Fait ce que `shown` annonçait ; `Refused` si ce n'est plus exact."""
        self._recover_once()
        if shown.kind == book_rename.COTE:
            summary, plan = book_rename.plan_cote(self, shown.new_idno)
        else:
            step = 2 if shown.kind == book_rename.INSERT else -2
            summary, plan = book_rename.plan_shift(self, shown.page, step)
        if summary != shown:
            raise book_rename.Refused("changed")
        events = book_rename.apply(self, plan)
        return events + self.events()

    def cancel_shot(self, shot: Shot) -> None:
        """La demande n'a pas été envoyée au boîtier : sa place redevient libre."""
        self._firing.discard(_key(shot))
        if not self._forget_pending(shot):
            return  # déjà reçue
        self._call(lambda books: books.cancel_shot(shot))
        self._journal("book_shot_cancelled", shot)
        self._persist()

    def trigger_done(
        self, shot: Shot, files: list[Path] | None, *, present: frozenset[str] | None = None
    ) -> None:
        """Réponse du boîtier à un déclenchement : les fichiers téléchargés.

        `[]` : échec ou rien reçu, la demande est abandonnée. `None` : le boîtier ne
        télécharge pas, le fichier viendra d'ailleurs.

        `present` : noms du dossier surveillé quand le boîtier a répondu. Un fichier écrit
        après, donc par la photo suivante d'une rafale, ne compte pas pour celle-ci.
        """
        if not isinstance(shot, Shot):
            return
        self._activity = None
        self._firing.discard(_key(shot))
        if files and len(files) > 1:
            try:
                self._set_aside(shot, [p.name for p in files])
            except Exception as exc:
                self._report("book_extra", exc, key=shot.name)
        self._release_held()
        if files is None or files:
            return
        if not any(_key(s) == _key(shot) for s in self._unbound()):
            return  # son fichier est déjà là
        if self._has_arrived(shot, present):
            return  # un fichier arrivé depuis la demande l'attend
        self._drop(shot, "camera")
        self._persist()

    def drop_pending(self, reason: str = "operator") -> None:
        """Abandonne les demandes dont aucun fichier n'est arrivé."""
        self._firing.clear()
        shots = self._unbound()
        for shot in shots:
            self._drop(shot, reason)
        if shots:
            self._persist()

    def pending(self) -> list[Shot]:
        """Photos demandées et pas encore rangées dans RAW/."""
        bound = (_unpack(m.get("shot")) for m in self.session.state.file_marks.values())
        return [s for s in bound if s is not None] + self._unbound()

    def check_idno(self, idno: str) -> None:
        """`NamingError` si la cote ne donne pas des noms valables jusqu'au plus long,
        ou si ses noms se mêleraient à ceux d'un autre registre."""
        if self.renaming:
            raise NamingError(msg("msg.book.renaming"), code="cote")
        check = self._check_cote(idno)
        if check.cote != idno:  # même registre tapé autrement, à ne jamais séparer
            raise NamingError(msg("msg.book.cote_same_name", other=check.cote), code="cote")

    def canonical_cote(self, typed: str) -> CoteCheck | None:
        """Cote à adopter pour le texte tapé, avec ce qu'il faut en dire.

        None : rien à changer ici ; un refus sera dit à la saisie.
        """
        idno = normalize_idno(typed)
        if not idno:
            return None
        try:
            return self._check_cote(idno)
        except NamingError:
            return None
        except Exception as exc:
            self._report("book_cote", exc, key=idno)
            return None

    def _check_cote(self, idno: str) -> CoteCheck:
        session = self.session
        campaign = session.campaign
        try:
            records = self._load().records()
        except Exception as exc:  # `book.json` refusé : l'inventaire suffit à comparer
            self._report("book_cotes", exc, key="load")
            records = []
        return check_cote(
            idno,
            used_cotes(session.inventory.rows, records),
            campaign.naming.build_transforms(),
            digits=campaign.book.digits,
            max_name_length=session._max_name_length,
        )

    def next_name(self) -> str | None:
        book = self.actions
        return None if book is None else book.snapshot().next_name

    def events(self) -> list[SessionEvent]:
        """Événements en attente (aussi rendus par `pump()`)."""
        events, self._outbox = self._outbox, []
        return events

    # --- appels de la session ----------------------------------------------------

    def tick(self, now: float) -> list[SessionEvent]:
        self._recover_once()
        if self.renaming:
            self.resume_renaming()
            if self.renaming:
                return self.events()
        try:
            self._outbox.extend(book_reject.finish_interrupted(self))
            self._finish_interrupted()
            self._finish_rename()
            self._drop_vanished(now)
            self._expire_held(now)
            self._reported.discard("book_tick:tick")
            self._outbox.extend(self.session._disk_failure_over("book_tick"))
            if not self.session.state.book_shots:
                self._activity = None
            elif self._activity is None:
                self._activity = now
            elif now - self._activity >= NO_FILE_TIMEOUT_S:
                self.drop_pending("timeout")
        except Exception as exc:
            self._report("book_tick", exc, key="tick")
        return self.events()

    def recover(self) -> list[SessionEvent]:
        """À la reprise de la prise : termine ce qui a été interrompu (une seule fois)."""
        self._recover_once()
        return self.events()

    def ordered(self, events: list[MonitorEvent]) -> list[MonitorEvent]:
        """Fichiers d'un même passage dans l'ordre des prises, sans ceux déjà ignorés."""
        ignored = {(f.name, f.size, f.mtime) for f in self.session.state.ignored_files}
        kept: list[tuple[bool, float, str, int, MonitorEvent]] = []
        for index, event in enumerate(events):
            try:
                stat = self.session.fs.stat(event.path)
            except OSError:
                stat = None
            if stat is not None and (event.path.name, stat.size, stat.mtime) in ignored:
                continue
            later = not isinstance(event, Detected)
            mtime = stat.mtime if stat is not None else 0.0
            kept.append((later, mtime, event.path.name, index, event))
        return [entry[-1] for entry in sorted(kept, key=lambda k: k[:4])]

    def bind(self, path: Path, mark: dict[str, Any]) -> None:
        """Fichier détecté : il prend la plus ancienne demande, sinon une nouvelle."""
        self._recover_once()
        if self.renaming:
            return  # le fichier prendra une demande une fois les noms en place
        try:
            if not self.session.fs.exists(path):
                return  # chemin périmé : il ne doit prendre la demande de personne
            shot = self._next_unbound()
            if shot is None:
                if not mark.get("idno"):
                    return  # attend une cote
                if self._firing:
                    # Toutes les demandes sont servies et le boîtier n'a pas répondu :
                    # fichier en trop possible, la réponse le dira.
                    mark["held"] = True
                    return
                shot = self._book(str(mark["idno"])).request_shot()
                self._journal("book_shot_at_detection", shot, {"file": path.name})
            mark.update(idno=shot.idno, chart=False, shot=_pack(shot))
            mark.pop("held", None)
            self._activity = None
        except Exception as exc:
            self._report("book_bind", exc, key=path.name)

    def ingest(
        self,
        source: Path,
        mark: dict[str, Any],
        *,
        deadline: float | None,
        before_finalize_current: Any,
    ) -> tuple[list[SessionEvent], bool]:
        """Range le fichier en tête de file sous le nom de sa demande."""
        from scanassistant.core.session import IdnoAssignment

        session = self.session
        state = session.state
        if self.renaming:
            return self.events(), True  # le fichier reste dans le dossier surveillé
        self._finish_rename()
        shot = _unpack(mark.get("shot"))
        if not session.fs.exists(source):  # file de pause rejouée, ou fichier retiré
            if shot is None:
                state.file_marks.pop(source.name, None)
            session._pending_ingest.popleft()
            return self.events(), False
        if shot is None:
            self.bind(source, mark)
            shot = _unpack(mark.get("shot"))
            if shot is None:
                return self.events(), True  # le fichier reste dans le dossier surveillé
        name = self._free_name(shot)
        if name is None:
            self._report("book_name", ValueError(f"no free name for {shot.name}"), key=shot.name)
            return self.events(), True
        if name != shot.name:
            shot = self._take_other_name(shot, name)
            mark["shot"] = _pack(shot)
        new_file = f"{shot.name}{source.suffix}"
        if shot.rename_first is not None:
            old, new = shot.rename_first
            if state.book_rename is None or state.book_rename.get("after") == new_file:
                state.book_rename = {"idno": shot.idno, "old": old, "new": new, "after": new_file}
            else:  # le précédent n'a pas pu se faire : celui-ci est laissé
                self._rename_refused(old, new, "another renaming is unfinished")
        events = session._ingest_one(
            source,
            shot.name,
            csv_row=None,
            deadline=deadline,
            before_finalize_current=before_finalize_current,
            assignment=IdnoAssignment(shot.idno, False),
        )
        if session.fs.exists(session.paths.raw_dir / new_file):
            self._finish_rename()
            self._saved(shot)
        else:  # copie non vérifiée : le fichier reste dans le dossier surveillé
            if (state.book_rename or {}).get("after") == new_file:
                state.book_rename = None
            self._call(lambda books: books.cancel_shot(shot))
            self._outbox.append(BookShotDropped(shot.idno, shot.name, "not_ingested"))
            self._persist()
        # En dernier : en cas d'exception plus haut, la session retire elle-même le fichier.
        session._pending_ingest.popleft()
        return events + self.events(), False

    def reject(self, ref: ViewRef) -> list[SessionEvent]:
        """Rejette la vue `ref` de la cote en cours, même ancienne.

        `book_reject.NotRejected` : rien n'a bougé.
        """
        self._recover_once()
        if self.renaming:
            raise book_reject.NotRejected("renaming unfinished")
        events = book_reject.reject(self, self.session.state.current_idno, ref)
        return events + self.events()

    def removed(self, name: str) -> None:
        """Photo refusée : sa place est à reprendre sous le même nom."""
        intent = self.session.state.book_rename
        if intent is not None and intent["old"] == name:
            self.session.state.book_rename = None
        # La vue refusée ne sera plus renommée par la photo qui devait le faire.
        state = self.session.state
        entries = [*state.book_shots, *(m.get("shot") for m in state.file_marks.values())]
        for entry in entries:
            rename = entry.get("rename_first") if isinstance(entry, dict) else None
            if rename and rename[0] == name:
                entry["rename_first"] = None
        self._call(lambda books: books.view_removed(name))

    def renamed(self, old: str, new: str) -> None:
        """Image en cours renommée à la main."""
        self._call(lambda books: books.view_renamed(old, new))

    def idno_changed(self, previous: str) -> None:
        """Changer de cote ferme la pièce ouverte et oublie sélection et geste."""
        try:
            book = self._load().get(previous) if previous else None
            if book is not None:
                snapshot = book.snapshot()
                if snapshot.open_piece is not None:
                    book.toggle_keep_open()
                elif snapshot.selected is not None or snapshot.gesture is not None:
                    book.resume()
        except Exception as exc:
            self._report("book_idno", exc)
        _ = self.actions

    def left_on_card(self, names: list[str], error: str = "", *, keep: bool = False) -> None:
        """Photos annoncées par le boîtier et jamais téléchargées. `keep` (arrêt de la
        prise) : à redire à la prochaine reprise."""
        journal = self.session.journal
        if error:
            details: dict[str, object] = {"error": error}
            journal.log("SYSTEM", "camera_queue_unread", level="warn", details=details)
        if not names:
            return
        get_logger().warning("book: left on the camera card: %s", ", ".join(names))
        journal.log("FILE", "left_on_card", level="warn", details={"files": list(names)})
        self._outbox.append(BookFilesLeft(tuple(names)))
        if keep:
            self.session.state.book_left_on_card.extend(names)
            self._persist()

    def take_left_on_card(self) -> list[str]:
        """Noms gardés par un arrêt, à dire une fois."""
        names = self.session.state.book_left_on_card
        if names:
            self.session.state.book_left_on_card = []
            self._persist()
        return names

    # --- fichiers en trop ou disparus ------------------------------------------

    def _set_aside(self, shot: Shot, names: list[str]) -> None:
        """Plusieurs fichiers pour un déclenchement : un seul prend la page, les autres
        restent dans le dossier surveillé."""
        session = self.session
        state = session.state
        keeper = names[0]
        for name in names:
            bound = _unpack(state.file_marks.get(name, {}).get("shot"))
            if bound is not None and _key(bound) == _key(shot):
                keeper = name
                break
        left: list[str] = []
        restored: list[dict[str, Any]] = []
        for name in names:
            path = session.monitor.folder / name
            if name == keeper or not session.fs.exists(path):
                continue
            stat = session.fs.stat(path)
            mark = state.file_marks.pop(name, {})
            if isinstance(mark.get("shot"), dict):
                restored.append(mark["shot"])  # demande d'une autre photo : rendue à sa file
            state.ignored_files.append(IgnoredFile(name, stat.size, stat.mtime, "extra"))
            if path in session._pending_ingest:
                session._pending_ingest.remove(path)
            left.append(name)
        state.book_shots[:0] = restored
        self._journal(
            "book_extra_files", shot, {"files": names, "kept": keeper, "left": left}, level="warn"
        )
        if left:
            self._outbox.append(BookExtraFiles(shot.name, keeper, tuple(left)))
        else:
            self._outbox.append(BookCheckNames(shot.name, len(names)))
        self._persist()

    def _release_held(self) -> None:
        """Plus de réponse attendue : un fichier retenu est une photo de plus."""
        if self._firing:
            return
        folder = self.session.monitor.folder
        for file, mark in list(self.session.state.file_marks.items()):
            if mark.get("held"):
                self.bind(folder / file, mark)

    def _expire_held(self, now: float) -> None:
        if not any(m.get("held") for m in self.session.state.file_marks.values()):
            self._held_since = None
            return
        if self._held_since is None:
            self._held_since = now
        elif now - self._held_since >= NO_FILE_TIMEOUT_S:
            self._firing.clear()
        self._release_held()

    def _drop_vanished(self, now: float) -> None:
        """Fichier détecté, ni dans le dossier surveillé ni dans RAW/ : page à reprendre."""
        session = self.session
        state = session.state
        bound = [
            (file, shot)
            for file, mark in state.file_marks.items()
            if (shot := _unpack(mark.get("shot"))) is not None
        ]
        if not bound:
            self._missing.clear()
            return
        try:  # un dossier illisible ne prouve rien
            present = {p.name for p in session.fs.list_dir(session.monitor.folder)}
            stored = {p.name for p in session.fs.list_dir(session.paths.raw_dir)}
        except OSError:
            self._missing.clear()
            return
        for file, shot in bound:
            if file in present or f"{shot.name}{Path(file).suffix}" in stored:
                self._missing.pop(file, None)
                continue
            if now - self._missing.setdefault(file, now) < VANISHED_AFTER_S:
                continue
            del self._missing[file]
            del state.file_marks[file]
            path = session.monitor.folder / file
            if path in session._pending_ingest:
                session._pending_ingest.remove(path)
            self._call(lambda books, shot=shot: books.cancel_shot(shot))
            self._dropped(shot, "vanished")
            self._persist()

    # --- cotes et book.json ---------------------------------------------------------

    def _load(self) -> Books:
        """Les cotes de la campagne, lues une fois, accordées avec RAW/."""
        if self._books is not None:
            return self._books
        session = self.session
        column = session.inventory.name_column
        books, report = self.store.load(
            self._raw_names(),
            last_names=self._last_names(),
            digits=session.campaign.book.digits,
            transforms=session.campaign.naming.build_transforms(),
            taken=session._taken_names(),
            idno_of={r[column]: r.get(IDNO_COLUMN, "") for r in session.inventory.rows},
            on_change=self._save_books,
        )
        report = _without_rejected(report, session.state.book_reject)
        self._books, self.report = books, report
        for old, new in self._renames:
            books.view_renamed(old, new)
        self._renames = []
        if not report.clean:
            details = {
                "source": report.source,
                "added": list(report.added),
                "missing": list(report.missing),
                "lost": len(report.lost),
            }
            session.journal.log("NAMING", "book_loaded", level="warn", details=details)
            self._outbox.append(BookLoaded(report))
        return books

    def _book(self, idno: str) -> Book:
        books = self._load()
        book = books.get(idno)
        if book is None:
            book = books.open(idno)
            current = self.session.state.current_idno
            if current and current != idno:
                books.open(current)
        return book

    def _save_books(self) -> None:
        if self._books is None:
            return
        try:
            self.store.save(self._books)
        except OSError:
            if not self.unsaved:
                get_logger().exception("book.json not written, kept in memory")
                self.session._last_autosurveillance_check = None  # find out why at once
            self.unsaved = True
        except Exception as exc:
            self._report("book_save", exc, key="")
        else:
            self.unsaved = False
            self._reported.discard("book_save:")

    def write_waiting(self) -> None:
        """Writes `book.json` again while its last write failed."""
        if self.unsaved:
            self._save_books()

    def _call(self, action: Any) -> None:
        """Prévient les cotes ; leur panne ne gêne ni le fichier ni l'inventaire."""
        try:
            action(self._load())
        except Exception as exc:
            self._report("book_update", exc)

    # --- demandes en attente ---------------------------------------------------

    def _unbound(self) -> list[Shot]:
        return [s for s in map(_unpack, self.session.state.book_shots) if s is not None]

    def _next_unbound(self) -> Shot | None:
        queue = self.session.state.book_shots
        while queue:
            shot = _unpack(queue.pop(0))
            if shot is not None:
                self._present.pop(_key(shot), None)
                return shot
        return None

    def _forget_pending(self, shot: Shot) -> bool:
        queue = self.session.state.book_shots
        for index, data in enumerate(queue):
            waiting = _unpack(data)
            if waiting is not None and _key(waiting) == _key(shot):
                del queue[index]
                self._present.pop(_key(shot), None)
                return True
        return False

    def _drop(self, shot: Shot, reason: str) -> None:
        if not self._forget_pending(shot):
            return
        self._call(lambda books: books.cancel_shot(shot))
        self._dropped(shot, reason)

    def _dropped(self, shot: Shot, reason: str) -> None:
        self._journal("book_shot_dropped", shot, {"reason": reason}, level="warn")
        self._outbox.append(BookShotDropped(shot.idno, shot.name, reason))

    def _watched_files(self) -> list[Path]:
        session = self.session
        extensions = {e.lower() for e in session.campaign.capture.extensions}
        extra = tuple(session.campaign.capture.extra_ignored_suffixes)
        try:
            return [
                p
                for p in session.fs.list_dir(session.monitor.folder)
                if is_candidate_file(p, extensions, extra_ignored_suffixes=extra)
            ]
        except OSError:
            return []

    def _has_arrived(self, shot: Shot, present: frozenset[str] | None) -> bool:
        """Vrai si un fichier pas encore détecté revient à cette demande.

        Les fichiers nouveaux iront aux demandes dans leur ordre : la n-ième n'en a un
        que s'il y en a au moins n.
        """
        state = self.session.state
        unbound = self._unbound()
        known = self._present.get(_key(unbound[0]), set()) | set(state.file_marks)
        known |= {f.name for f in state.ignored_files}
        new = [
            p.name
            for p in self._watched_files()
            if p.name not in known and (present is None or p.name in present)
        ]
        return len(new) > [_key(s) for s in unbound].index(_key(shot))

    # --- nom et fin d'ingestion ---------------------------------------------------

    def _is_free(self, name: str) -> bool:
        return (
            self.session._find_conflicting_path(name) is None
            and self.session.inventory.row(name) is None
        )

    def _free_name(self, shot: Shot) -> str | None:
        """Le nom demandé, sinon la vue libre suivante : rien n'est jamais écrasé."""
        if self._is_free(shot.name):
            return shot.name
        campaign = self.session.campaign
        digits = campaign.book.digits
        cote = name_base(shot.idno, campaign.naming.build_transforms())
        item = shot.view.item
        parsed = parse_name(shot.name, cote, digits)
        start = parsed.view if parsed is not None and parsed.view is not None else 1
        reserved = {s.name for s in self.pending()}
        for number in range(start + 1, start + 1000):
            name = build_name(cote, item.page, item.piece, number, digits)
            if name not in reserved and self._is_free(name):
                return name
        return None

    def _take_other_name(self, shot: Shot, name: str) -> Shot:
        self._call(
            lambda books: (books.view_renamed(shot.name, name), books.add_taken([shot.name]))
        )
        self._journal("book_name_taken", shot, {"used": name}, level="warn")
        self._outbox.append(BookNameTaken(shot.name, name))
        return replace(shot, name=name)

    def _saved(self, shot: Shot) -> None:
        def tell(books: Books) -> None:
            books.shot_saved(shot)
            if books.book_of(shot.name) is None:  # cote relue sans cette demande
                self._books = None
                self._load()

        self._call(tell)
        self._outbox.append(BookShotSaved(shot.idno, shot.name))

    def _finish_interrupted(self) -> None:
        """Fichiers déjà dans RAW/ dont l'enregistrement n'a pas abouti."""
        session = self.session
        for file, mark in list(session.state.file_marks.items()):
            shot = _unpack(mark.get("shot"))
            if shot is None:
                continue
            source = session.monitor.folder / file
            target = session.paths.raw_dir / f"{shot.name}{source.suffix}"
            if not session.fs.exists(target):
                continue
            left = session.fs.exists(source)
            if left and (
                session.fs.stat(source).size != session.fs.stat(target).size
                or session.fs.sha256(source) != session.fs.sha256(target)
            ):
                continue  # une autre photo attend ce nom : elle en prendra un autre
            self._record(shot, file, target, source if left else None)

    def _record(self, shot: Shot, file: str, target: Path, leftover: Path | None) -> None:
        session = self.session
        state = session.state
        stat = session.fs.stat(target)
        if session.inventory.row(shot.name) is None:
            session.inventory.add_row(
                shot.name,
                file,
                {IDNO_COLUMN: shot.idno, KIND_COLUMN: ""},
                max_name_length=session._max_name_length,
            )
            details: dict[str, object] = {"from": file, "size": stat.size, "recovered": True}
            session.journal.log("FILE", "ingested", image=shot.name, details=details)
            session.journal.log(
                "NAMING",
                "assigned",
                image=shot.name,
                details={"source_file": file, "idno": shot.idno, "via": "idno", "recovered": True},
            )
        current = state.current_image
        row = session.inventory.row(shot.name)
        if row is not None and (current is None or current.assigned_name != shot.name):
            session.inventory.set_status(shot.name, "done")  # plus jamais revue : validée
        self._outbox.extend(session._save_inventory())
        if shot.rename_first is not None and state.book_rename is None:
            old, new = shot.rename_first
            state.book_rename = {"idno": shot.idno, "old": old, "new": new}
        if leftover is not None:
            left = session.fs.stat(leftover)
            state.ignored_files.append(IgnoredFile(file, left.size, left.mtime, "leftover"))
            if leftover in session._pending_ingest:
                session._pending_ingest.remove(leftover)
        state.file_marks.pop(file, None)
        session._persist_state()
        if self._books is not None:
            self._saved(shot)
        else:
            self._outbox.append(BookShotSaved(shot.idno, shot.name))

    def _recover_once(self) -> None:
        if self._recovered:
            return
        self._recovered = True
        try:
            self._recover()
        except Exception as exc:
            self._report("book_recover", exc)

    def _recover(self) -> None:
        """Termine renommage et ingestion, puis libère les demandes sans fichier.

        Les fichiers d'abord, les cotes ensuite : elles se règlent sur les noms de RAW/.
        """
        session = self.session
        state = session.state
        self.resume_renaming()
        if self.renaming:
            self._recovered = False  # le reste attend que les noms soient en place
            return
        self._outbox.extend(book_reject.finish_interrupted(self))
        self._finish_interrupted()
        self._finish_rename()
        waiting: list[str] = []
        for file, mark in list(state.file_marks.items()):
            shot = _unpack(mark.get("shot"))
            if shot is None:
                continue
            if session.fs.exists(session.monitor.folder / file):
                waiting.append(shot.name)
                continue
            del state.file_marks[file]
        unbound = self._unbound()
        state.book_shots = []
        books = self._load()
        released = books.release_pending([*self._raw_names(), *waiting])
        for shot in {s.name: s for s in [*unbound, *released]}.values():
            self._dropped(shot, "restarted")
        self._save_books()
        self._persist()

    # --- renommage de la première vue --------------------------------------------

    def _finish_rename(self) -> None:
        """Fait ou termine le renommage noté dans `state.book_rename`."""
        session = self.session
        intent = session.state.book_rename
        if intent is None:
            return
        after = intent.get("after")
        if after and not session.fs.exists(session.paths.raw_dir / after):
            marks = session.state.file_marks.values()
            if not any((m.get("shot") or {}).get("name") == Path(after).stem for m in marks):
                session.state.book_rename = None  # la seconde vue n'est jamais arrivée
                self._persist()
            return  # la nouvelle photo n'est pas encore à l'abri
        old, new = intent["old"], intent["new"]
        try:
            self._rename(intent)
            self._reported.discard(f"book_rename:{old}")
            self._outbox.extend(session._disk_failure_over("book_rename"))
        except Exception as exc:
            if session.state.book_rename is None:
                return self._report("book_rename", exc, key=old)
            if not intent.get("started"):
                self._rename_refused(old, new, f"{type(exc).__name__}: {exc}")
                session.state.book_rename = None
                self._persist()
                return
            self._report("book_rename", exc, key=old)  # à moitié fait : retenté

    def _rename(self, intent: dict[str, str]) -> None:
        session = self.session
        state = session.state
        fs = session.fs
        old, new = intent["old"], intent["new"]
        started = bool(intent.get("started"))
        if not started and self._rename_pending(old, new, intent.get("after")):
            state.book_rename = None
            self._persist()
            return
        extensions = {e.lower() for e in session.campaign.capture.extensions}
        raw_dir = session.paths.raw_dir
        entries = [p for p in fs.list_dir(raw_dir) if p.suffix.lower() in extensions]
        olds = [p for p in entries if p.stem == old]
        news = [p for p in entries if p.stem == new]
        taken = bool(news and (olds or not started))
        if olds and not started:
            taken = taken or not self._is_free(new)
        if taken or (not olds and not news):
            if olds or news:
                self._rename_refused(old, new, "the new name is already used")
            state.book_rename = None  # la première vue reste comme elle est
            self._persist()
            return
        if olds:
            if not started:
                intent["started"] = "1"
                self._persist()
                session.journal.log(
                    "NAMING", "rename_started", image=old, details={"old": old, "new": new}
                )
            try:
                fs.rename(olds[0], raw_dir / f"{new}{olds[0].suffix}")
            except OSError as exc:  # rien n'a bougé : la première vue garde son nom
                self._rename_refused(old, new, f"{type(exc).__name__}: {exc}")
                state.book_rename = None
                self._persist()
                return
        # Fichiers liés (.xmp et autres) : suivent le RAW, sans jamais rien écraser.
        for path in fs.list_dir(raw_dir):
            if path.name.startswith(f"{old}.") and path.suffix.lower() not in extensions:
                target = raw_dir / f"{new}{path.name[len(old) :]}"
                if fs.exists(target):
                    get_logger().warning("%s kept: %s already exists", path, target)
                    continue
                fs.rename(path, target)
        sidecar = raw_dir / f"{new}.xmp"
        if fs.exists(sidecar):
            session._rename_in_sidecar(sidecar, old, new)
        inventory = session.inventory
        row = inventory.row(old)
        if row is not None and inventory.row(new) is None:
            inventory.rename_row(old, new, max_name_length=session._max_name_length)
        source_file = (inventory.row(new) or {}).get(SOURCE_FILE_COLUMN, "")
        session._session_history = [
            replace(e, name=new) if e.name == old else e for e in session._session_history
        ]
        for error in state.error_images:
            if error.name == old:
                error.name = new
        if state.current_image is not None and state.current_image.assigned_name == old:
            state.current_image.assigned_name = new
        self._outbox.extend(session._save_inventory())
        session.journal.log(
            "NAMING",
            "renamed",
            image=new,
            details={"old": old, "new": new, "idno": intent["idno"], "source_file": source_file},
        )
        self._tell_renamed(old, new)
        state.book_rename = None
        self._persist()
        self._outbox.append(ImageRenamed(old=old, new=new))

    def _rename_pending(self, old: str, new: str, after: str | None) -> bool:
        """La première vue n'est pas encore rangée : seule sa demande change de nom."""
        state = self.session.state
        holders = [m for m in state.file_marks.values() if (m.get("shot") or {}).get("name") == old]
        holders = [m["shot"] for m in holders]
        holders += [data for data in state.book_shots if data.get("name") == old]
        if not holders or not self._is_free(new):
            return False
        for data in holders:
            data["name"] = new
        self._tell_renamed(old, new)
        self.session.journal.log(
            "NAMING",
            "rename_pending_view",
            image=new,
            details={"old": old, "new": new, "after": after or ""},
        )
        return True

    def _tell_renamed(self, old: str, new: str) -> None:
        if self._books is None:
            self._renames.append((old, new))
        else:
            self._call(lambda books: books.view_renamed(old, new))

    def _rename_refused(self, old: str, new: str, reason: str) -> None:
        self.session.journal.log(
            "NAMING",
            "rename_failed",
            image=old,
            level="warn",
            details={"old": old, "new": new, "reason": reason},
            result="error",
        )
        self._outbox.append(BookRenameFailed(old, new))

    # --- divers ----------------------------------------------------------------

    def _last_names(self) -> list[str]:
        """Names asked of the camera, oldest first: they tell the side in progress."""
        if self.store.readable():
            return []
        try:
            entries = read_journal_entries(self.session.paths, self.session.fs)
        except OSError:
            return []
        return [
            str(e.get("image"))
            for e in entries
            if e.get("action") in ("book_shot_requested", "ingested") and e.get("image")
        ]

    def _raw_names(self) -> list[str]:
        session = self.session
        extensions = {e.lower() for e in session.campaign.capture.extensions}
        return sorted(
            p.stem
            for p in session.fs.list_dir(session.paths.raw_dir)
            if p.suffix.lower() in extensions and not p.name.startswith(".")
        )

    def _journal(
        self,
        action: str,
        shot: Shot,
        details: dict[str, object] | None = None,
        *,
        level: str = "info",
    ) -> None:
        try:
            self.session.journal.log(
                "NAMING", action, image=shot.name, level=level, details=details or {}
            )
        except OSError:
            get_logger().warning("book: %s not journaled", action, exc_info=True)

    def _persist(self) -> None:
        try:
            self.session._persist_state()
        except Exception as exc:  # la file reste en mémoire : la prise continue
            self._report("book_state", exc, key="state")

    def _report(self, action: str, exc: Exception, *, key: str | None = None) -> None:
        marker = f"{action}:{key}"
        if key is not None and marker in self._reported:
            return
        self._reported.add(marker)
        self._outbox.extend(self.session._internal_failure(action, exc))
