"""Mode Livre : suite des pages, gestes et noms, par cote.

`Book` tient une cote, `Books` toutes les cotes d'une campagne. Aucun accès disque :
`project.book_store` lit et écrit les enregistrements (`*Record`) définis ici.

Une place est prise dès la demande de photo (`request_shot`) : la suite avance sans
attendre le fichier, et les noms restent justes en rafale.
"""

from __future__ import annotations

import logging
from bisect import insort
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from scanassistant.core.book_names import build_name, exceeds_digits, parse_name
from scanassistant.core.book_types import (
    BookSnapshot,
    Filter,
    Gesture,
    Item,
    ItemInfo,
    Jump,
    Opening,
    PageColumn,
    RejectTarget,
    Shot,
    Side,
    ViewInfo,
    ViewRef,
)
from scanassistant.core.naming.series import name_base
from scanassistant.core.naming.transforms import CharTransform
from scanassistant.core.naming.validation import fold_name
from scanassistant.utils.persistence import Persisted

_logger = logging.getLogger("scanassistant")


@dataclass
class ViewRecord(Persisted):
    number: int = 0
    name: str = ""
    alert: str | None = None
    double: bool = False


@dataclass
class ItemRecord(Persisted):
    """Ce qui est commun à une page et à une pièce jointe."""

    views: list[ViewRecord] = field(default_factory=list)
    last: int = 0  # numéro de la dernière vue prise

    def view(self, number: int) -> ViewRecord | None:
        return next((v for v in self.views if v.number == number), None)

    def numbers(self) -> list[int]:
        return sorted(v.number for v in self.views)

    def latest(self) -> int:
        """Numéro visé par défaut : la dernière vue prise, sinon la plus haute."""
        if self.view(self.last) is not None:
            return self.last
        return max((v.number for v in self.views), default=0)


@dataclass
class PieceRecord(ItemRecord):
    bound: bool = False  # pièce reliée : les vues sont des numéros de page
    side: str = ""  # côté en cours d'une pièce reliée
    last_left: int = 0
    last_right: int = 0
    # Pièce vide retirée avant une pièce photographiée : sa place reste, les numéros
    # suivants ne bougent pas.
    removed: bool = False


@dataclass
class PageRecord(ItemRecord):
    page: int = 0
    later: bool = False
    saved_return: int = 0  # reprise de la suite si « plus tard » est annulé
    pieces: list[PieceRecord] = field(default_factory=list)


@dataclass
class SlotRecord(Persisted):
    """Place précise, avec le nom qu'elle porte (photo refusée à refaire)."""

    page: int = 0
    piece: int = 0
    number: int = 0
    name: str = ""
    double: bool = False
    return_before: int = -1  # reprise de la suite si la photo à refaire est passée


@dataclass
class PendingRecord(SlotRecord):
    """Photo demandée, fichier pas encore reçu, et de quoi défaire la demande."""

    renames_first: bool = False
    redo: bool = False
    moved_return: bool = False
    previous_return: int = 0
    previous_last: list[int] = field(default_factory=list)  # [page, pièce]
    previous_number: int = 0
    previous_bound_last: int = 0
    was_later: bool = False
    previous_saved_return: int = 0
    created_piece: bool = False


@dataclass
class BookRecord(Persisted):
    """État persistant d'une cote."""

    idno: str = ""
    side: str = Side.RIGHT.value
    return_left: int = 0  # page après laquelle la suite reprend, par côté
    return_right: int = 0
    last: list[int] = field(default_factory=list)  # [page, pièce] de la dernière photo
    open_piece: list[int] = field(default_factory=list)  # [page, pièce] gardée ouverte
    redo: list[SlotRecord] = field(default_factory=list)
    pending: list[PendingRecord] = field(default_factory=list)
    pages: list[PageRecord] = field(default_factory=list)


class NameIndex:
    """Noms qui ne peuvent plus être donnés : fichiers existants et places prises."""

    def __init__(self, taken: Iterable[str] = ()) -> None:
        self._external = {fold_name(n) for n in taken}
        self._held: set[str] = set()

    def used(self, name: str) -> bool:
        key = fold_name(name)
        return key in self._held or key in self._external

    def held(self, name: str) -> bool:
        return fold_name(name) in self._held

    def reserve(self, names: Iterable[str]) -> None:
        self._external.update(fold_name(n) for n in names)

    def hold(self, name: str) -> None:
        self._held.add(fold_name(name))

    def release(self, name: str) -> None:
        self._held.discard(fold_name(name))

    def free(self, name: str) -> None:
        """Le fichier de ce nom n'est plus là (refusé ou renommé)."""
        key = fold_name(name)
        self._held.discard(key)
        self._external.discard(key)


def _side_of(number: int) -> Side:
    return Side.RIGHT if number % 2 else Side.LEFT


def _pair(item: Item | None) -> list[int]:
    return [] if item is None else [item.page, item.piece]


def _item(pair: Sequence[int]) -> Item | None:
    return Item(pair[0], pair[1]) if len(pair) == 2 else None


class Book:
    """Une cote : réalise `BookActions` (écran) et `BookShots` (session de prise)."""

    def __init__(
        self,
        idno: str,
        *,
        transforms: Sequence[CharTransform] = (),
        digits: int = 3,
        taken: Iterable[str] = (),
        record: BookRecord | None = None,
        names: NameIndex | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        """`taken` : noms des fichiers et lignes d'inventaire existants, hors refusés.

        `on_change` est appelé après chaque changement à sauvegarder.
        """
        self.idno = idno
        self.base = name_base(idno, transforms)
        self.digits = digits
        self.on_change = on_change
        self.record = record or BookRecord(idno=idno)
        self._names = names or NameIndex()
        self._names.reserve(taken)
        self._pages = {p.page: p for p in self.record.pages}
        for page in self.record.pages:
            for piece in page.pieces:
                if piece.views:
                    piece.removed = False
        for _, view in self._all_views():
            self._names.hold(view.name)
        for pending in self.record.pending:
            if pending.renames_first:
                self._names.hold(self._first_name(pending))
        self._gesture: Gesture | None = None
        self._selected: Item | None = None
        self._view: int | None = None
        self._filter = Filter.ALL
        self._jump: Jump | None = None
        self._revision = 0
        self._added: Item | None = None  # pièce « plus tard » ajoutée, sans photo depuis
        # Geste, sélection et message d'avant chaque demande en attente (non sauvegardés).
        self._undo: dict[str, tuple[int, Gesture | None, Item | None, int | None, Jump | None]] = {}

    # --- accès aux enregistrements -------------------------------------------

    def _all_views(self) -> Iterable[tuple[Item, ViewRecord]]:
        for page in self._pages.values():
            for view in page.views:
                yield Item(page.page), view
            for index, piece in enumerate(page.pieces, 1):
                for view in piece.views:
                    yield Item(page.page, index), view

    def _find(self, item: Item | None) -> ItemRecord | None:
        if item is None:
            return None
        page = self._pages.get(item.page)
        if page is None or not item.piece:
            return page
        return page.pieces[item.piece - 1] if item.piece <= len(page.pieces) else None

    def _page(self, number: int) -> PageRecord:
        page = self._pages.get(number)
        if page is None:
            page = self._pages[number] = PageRecord(page=number)
            self.record.pages.append(page)
        return page

    def _ensure(self, item: Item) -> ItemRecord:
        page = self._page(item.page)
        if not item.piece:
            return page
        while len(page.pieces) < item.piece:
            page.pieces.append(PieceRecord())
        return page.pieces[item.piece - 1]

    def _has_views(self, item: Item | None) -> bool:
        record = self._find(item)
        return record is not None and bool(record.views)

    @property
    def _open(self) -> Item | None:
        return _item(self.record.open_piece)

    @property
    def _last(self) -> Item | None:
        return _item(self.record.last)

    def _get_return(self, side: Side) -> int:
        return self.record.return_left if side is Side.LEFT else self.record.return_right

    def _set_return(self, side: Side, page: int) -> None:
        if side is Side.LEFT:
            self.record.return_left = page
        else:
            self.record.return_right = page

    def _changed(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:  # une sauvegarde ratée ne doit pas arrêter la prise
            _logger.exception("book %s: change not saved", self.idno)

    def _touched(self) -> None:
        """Geste de l'opérateur : la photo à refaire perd sa priorité, le message s'efface."""
        self.record.redo.clear()
        self._looked()

    def _looked(self) -> None:
        """L'opérateur regarde seulement : la photo à refaire reste la prochaine."""
        self._revision += 1
        self._jump = self._added = None
        self._changed()

    def _first_name(self, place: SlotRecord) -> str:
        """Nom numéroté de la vue 1 du sujet de `place`."""
        return build_name(self.base, place.page, place.piece, 1, self.digits)

    def _drop_rename(self, pending: PendingRecord) -> None:
        """La demande est close : le nom réservé au renommage resté sans suite est rendu."""
        if pending.renames_first:
            target = self._first_name(pending)
            if self._find_name(target) is None:
                self._names.release(target)

    # --- suite et cible --------------------------------------------------------

    def _suite(self, side: Side | None = None) -> int:
        """Prochaine page vide du côté, après la dernière prise de ce côté."""
        side = side or Side(self.record.side)
        after = self._get_return(side)
        number = after + 2 if after else (2 if side is Side.LEFT else 1)
        while (page := self._pages.get(number)) is not None and (page.views or page.later):
            number += 2
        return number

    def _base_page(self) -> int | None:
        for item in (self._selected, self._open, self._last):
            if item is not None:
                return item.page
        return None

    def _target(self) -> Item:
        if self.record.redo:
            slot = self.record.redo[0]
            return Item(slot.page, slot.piece)
        if self._open is not None:
            return self._open
        base = self._base_page()
        if self._gesture is Gesture.PIECE and base is not None:
            page = self._pages.get(base)
            return Item(base, len(page.pieces) + 1 if page else 1)
        if self._gesture is Gesture.SAME and (self._selected or self._last) is not None:
            return self._selected or self._last  # type: ignore[return-value]
        if self._gesture is Gesture.DOUBLE and base is not None:
            return Item(base)
        if self._selected is not None and not self._has_views(self._selected):
            return self._selected
        return Item(self._suite())

    def _next_number(self, record: ItemRecord | None) -> int:
        taken = set(record.numbers()) if record else set()
        if isinstance(record, PieceRecord) and record.bound:
            if self._view and self._view not in taken:
                return self._view
            left = record.side == Side.LEFT
            after = record.last_left if left else record.last_right
            number = after + 2 if after else (2 if left else 1)
            step = 2
        else:
            number, step = 1, 1
        while number in taken:
            number += step
        return number

    def _next_slot(self) -> tuple[Item, int, str, bool]:
        """(sujet, numéro de vue, nom, nom numéroté) de la prochaine photo."""
        item = self._target()
        if self.record.redo:
            slot = self.record.redo[0]
            if not self._names.used(slot.name):
                plain = build_name(self.base, item.page, item.piece, digits=self.digits)
                return item, slot.number, slot.name, fold_name(slot.name) != fold_name(plain)
        record = self._find(item)
        bound = isinstance(record, PieceRecord) and record.bound
        number = self._next_number(record)
        numbered = bound or item == self._open or bool(record and record.views) or number > 1
        while True:
            view = number if numbered else None
            name = build_name(self.base, item.page, item.piece, view, self.digits)
            free = record is None or record.view(number) is None
            if free and not self._names.used(name):
                return item, number, name, numbered
            if numbered:
                number += 2 if bound else 1
            numbered = True

    def _is_over_limit(self, item: Item, number: int, numbered: bool) -> bool:
        return exceeds_digits(item.page, self.digits) or (
            numbered and exceeds_digits(number, self.digits)
        )

    # --- prise (BookShots) -----------------------------------------------------

    def request_shot(self) -> Shot:
        """Fixe place et nom au déclenchement ; consomme le geste armé."""
        record = self.record
        item, number, name, numbered = self._next_slot()
        redo = record.redo[0] if record.redo else None
        double = redo.double if redo else self._gesture is Gesture.DOUBLE
        page = self._pages.get(item.page)
        created = item.piece > (len(page.pieces) if page else 0)
        target = self._ensure(item)
        page = self._pages[item.page]
        rename = self._rename_of_first(item, target, number)
        pending = PendingRecord(
            page=item.page,
            piece=item.piece,
            number=number,
            name=name,
            double=double,
            renames_first=rename is not None,
            redo=redo is not None,
            previous_last=list(record.last),
            previous_number=target.last,
            was_later=page.later and not item.piece,
            previous_saved_return=page.saved_return,
            created_piece=created,
            return_before=redo.return_before if redo else -1,
        )
        if item.piece:
            target.removed = False  # type: ignore[attr-defined]
        first_of_page = redo is None and not item.piece and not target.views
        insort(
            target.views,
            ViewRecord(number=number, name=name, double=double),
            key=lambda v: v.number,
        )
        target.last = number
        self._names.hold(name)
        side = _side_of(number)
        bound = isinstance(target, PieceRecord) and target.bound
        if bound:
            assert isinstance(target, PieceRecord)
            if side is Side.LEFT:
                pending.previous_bound_last, target.last_left = target.last_left, number
            else:
                pending.previous_bound_last, target.last_right = target.last_right, number
        if not item.piece:
            page.later = False
        if first_of_page:
            page_side = _side_of(item.page)
            pending.moved_return = True
            pending.previous_return = self._get_return(page_side)
            self._set_return(page_side, item.page)
        record.pending.append(pending)
        if rename is not None:
            self._names.hold(rename[1])
        record.last = _pair(item)
        if redo is not None:
            record.redo.pop(0)
        before = (self._gesture, self._selected, self._view, self._jump)
        self._revision += 1
        self._undo[name] = (self._revision, *before)
        self._gesture = self._selected = self._view = None
        self._jump = self._added = None
        if redo is None and (bound or first_of_page):
            taken = number if bound else item.page
            following = self._next_number(target) if bound else self._suite()
            if following != taken + 2:
                self._jump = Jump(page=taken, next_page=following)
        shot = Shot(
            idno=self.idno,
            view=ViewRef(item, number),
            name=name,
            double=double,
            rename_first=rename,
            over_limit=self._is_over_limit(item, number, numbered),
        )
        self._changed()
        return shot

    def _rename_of_first(
        self, item: Item, record: ItemRecord, number: int
    ) -> tuple[str, str] | None:
        """(ancien, nouveau) si la vue 1, encore sans numéro, doit en recevoir un."""
        first = record.view(1)
        if first is None or number == 1:
            return None
        plain = build_name(self.base, item.page, item.piece, digits=self.digits)
        if fold_name(first.name) != fold_name(plain):
            return None
        if any(
            p.renames_first and (p.page, p.piece) == (item.page, item.piece)
            for p in self.record.pending
        ):
            return None
        new = build_name(self.base, item.page, item.piece, 1, self.digits)
        return None if self._names.used(new) else (first.name, new)

    def _pending_index(self, ref: ViewRef, name: str) -> int | None:
        """Demande de ce nom, sinon de cette place (la première vue a pu être renommée)."""
        key = (ref.item.page, ref.item.piece, ref.number)
        pending = self.record.pending
        folded = fold_name(name)
        named = next((i for i, p in enumerate(pending) if fold_name(p.name) == folded), None)
        if named is not None:
            return named
        return next((i for i, p in enumerate(pending) if (p.page, p.piece, p.number) == key), None)

    def cancel_shot(self, shot: Shot) -> None:
        """Déclenchement échoué : la place redevient libre ; ignoré si déjà reçue."""
        index = self._pending_index(shot.view, shot.name)
        if index is not None:
            self._cancel(index, releasing=False)
            self._changed()

    def _cancel(self, index: int, *, releasing: bool) -> Shot:
        record = self.record
        pending = record.pending.pop(index)
        item = Item(pending.page, pending.piece)
        target = self._find(item)
        page = self._pages[pending.page]
        name = pending.name
        self._drop_rename(pending)
        undo = self._undo.pop(name, None)
        # Rien ne s'est passé depuis la demande : l'écran revient aussi en arrière.
        latest = undo is not None and undo[0] == self._revision
        if target is not None:
            view = target.view(pending.number)
            if view is not None:
                target.views.remove(view)
                name = view.name
            self._names.release(name)
            if target.last == pending.number:
                target.last = pending.previous_number
            target.last = target.latest()
            if isinstance(target, PieceRecord) and target.bound:
                if target.last_left == pending.number:
                    target.last_left = pending.previous_bound_last
                if target.last_right == pending.number:
                    target.last_right = pending.previous_bound_last
        side = _side_of(pending.page)
        if pending.moved_return:
            if self._get_return(side) == pending.page:
                self._set_return(side, pending.previous_return)
            # Une demande postérieure ne doit pas revenir sur la page libérée.
            for later in record.pending[index:]:
                if later.moved_return and later.previous_return == pending.page:
                    later.previous_return = pending.previous_return
        if record.last == _pair(item) and not (target and target.views):
            record.last = list(pending.previous_last)
        if pending.was_later and not page.views:
            page.later, page.saved_return = True, pending.previous_saved_return
        if (
            pending.created_piece
            and pending.piece == len(page.pieces)
            and not page.pieces[-1].views
            and record.open_piece != _pair(item)
        ):
            page.pieces.pop()
        if pending.redo and (latest or releasing):
            record.redo.insert(
                0,
                SlotRecord(
                    page=pending.page,
                    piece=pending.piece,
                    number=pending.number,
                    name=pending.name,
                    double=pending.double,
                    return_before=pending.return_before,
                ),
            )
        if latest:
            assert undo is not None
            _, self._gesture, self._selected, self._view, self._jump = undo
            self._revision -= 1
        else:
            self._jump = None
        return Shot(self.idno, ViewRef(item, pending.number), pending.name, pending.double)

    def pending_shots(self) -> list[Shot]:
        return [
            Shot(self.idno, ViewRef(Item(p.page, p.piece), p.number), p.name, p.double)
            for p in self.record.pending
        ]

    def release_pending(self, existing: Iterable[str]) -> list[Shot]:
        """À la réouverture : libère les demandes dont le fichier n'existe pas.

        `existing` : noms des fichiers de RAW/. Rend les demandes libérées.
        """
        found = {fold_name(n) for n in existing}
        released = []
        for index in range(len(self.record.pending) - 1, -1, -1):
            pending = self.record.pending[index]
            target = self._find(Item(pending.page, pending.piece))
            view = target.view(pending.number) if target else None
            names = {fold_name(pending.name)} | ({fold_name(view.name)} if view else set())
            if names & found:
                self._drop_rename(self.record.pending.pop(index))
            else:
                released.append(self._cancel(index, releasing=True))
        self._changed()
        return released[::-1]

    def shot_saved(self, shot: Shot) -> None:
        index = self._pending_index(shot.view, shot.name)
        if index is not None:
            self._drop_rename(self.record.pending.pop(index))
            self._undo.pop(shot.name, None)
            self._changed()

    def _find_name(self, name: str) -> tuple[Item, ViewRecord] | None:
        key = fold_name(name)
        return next(((i, v) for i, v in self._all_views() if fold_name(v.name) == key), None)

    def owns(self, name: str) -> bool:
        return self._names.held(name) and self._find_name(name) is not None

    def view_names(self) -> list[str]:
        return [view.name for _, view in self._all_views()]

    def view_renamed(self, old: str, new: str) -> None:
        """La vue `old` s'appelle désormais `new` (à appeler avant `shot_saved`).

        Première vue numérotée, ou autre nom pris parce que le sien était occupé :
        le numéro de la vue suit alors le nom.
        """
        found = self._find_name(old)
        if found is None or self._find_name(new) is not None:
            return
        item, view = found
        record = self._find(item)
        assert record is not None
        number = view.number
        parsed = parse_name(new, self.base, self.digits)
        same_item = parsed is not None and (parsed.page, parsed.piece) == (item.page, item.piece)
        if parsed is not None and same_item and record.view(parsed.view or 1) is None:
            number = parsed.view or 1
        for entry in (*self.record.pending, *self.record.redo):
            if fold_name(entry.name) == fold_name(view.name):
                entry.name, entry.number = new, number
        if record.last == view.number:
            record.last = number
        self._names.free(view.name)
        view.name, view.number = new, number
        record.views.sort(key=lambda v: v.number)
        self._names.hold(new)
        self._changed()

    def view_removed(self, name: str) -> None:
        """Photo refusée : sa place est la prochaine à prendre, sous le même nom."""
        found = self._find_name(name)
        if found is None:
            return
        item, view = found
        record = self._find(item)
        assert record is not None
        record.views.remove(view)
        record.last = record.latest()
        self._names.free(view.name)
        self._undo.pop(view.name, None)
        index = self._pending_index(ViewRef(item, view.number), view.name)
        if index is not None:
            self._drop_rename(self.record.pending.pop(index))
        self._offer(item, view.number, self._redo_name(item, record, view), view.double)

    def offer_again(self, slot: SlotRecord) -> None:
        """Comme `view_removed`, pour un rejet terminé après une coupure : la vue a pu
        disparaître de la cote en même temps que son fichier."""
        if self._find_name(slot.name) is not None:
            return self.view_removed(slot.name)
        item = Item(slot.page, slot.piece)
        key = (slot.page, slot.piece, slot.number)
        if self._ensure(item).view(slot.number) is not None:
            return
        self._names.free(slot.name)  # la ligne d'inventaire le tient encore
        if any((s.page, s.piece, s.number) == key for s in self.record.redo):
            return
        self._offer(item, slot.number, slot.name, slot.double)

    def _offer(self, item: Item, number: int, name: str, double: bool) -> None:
        record = self._find(item)
        assert record is not None
        side = _side_of(item.page)
        before = -1
        if not item.piece and not record.views and self._get_return(side) == item.page:
            # La suite doit proposer de nouveau la page, même si l'opérateur fait autre chose.
            before = item.page
            self._set_return(side, max(item.page - 2, 0))
        self.record.redo.append(
            SlotRecord(
                page=item.page,
                piece=item.piece,
                number=number,
                name=name,
                double=double,
                return_before=before,
            )
        )
        self.record.redo.sort(key=lambda s: (s.page, s.piece, s.number))
        self._revision += 1
        self._gesture = self._selected = self._view = None
        self._jump = self._added = None
        self._changed()

    def _skip_redo(self) -> None:
        """La photo rejetée ne sera pas refaite : sa place reste vide, la suite reprend."""
        slot = self.record.redo.pop(0)
        side = _side_of(slot.page)
        if slot.return_before >= 0 and self._get_return(side) == max(slot.page - 2, 0):
            self._set_return(side, slot.return_before)
        self._revision += 1
        self._jump = None
        self._changed()

    def reject_target(self) -> RejectTarget:
        """La vue choisie, ou l'unique vue du sujet choisi, sinon la dernière photo."""
        item = self._open if self._view is not None and self._open else self._selected
        if item is None:
            if self.record.redo:
                return RejectTarget(name=self.record.redo[0].name, reason="again")
            item = self._last
            record = self._find(item)
            number = record.latest() if record is not None else 0
        else:
            record = self._find(item)
            views = record.views if record is not None else []
            if self._view is not None:
                number = self._view
            elif len(views) > 1:
                return RejectTarget(reason="choose", item=item, count=len(views))
            elif views:
                number = views[0].number
            else:
                return RejectTarget(reason="empty", item=item)
        view = record.view(number) if record is not None else None
        if item is None or view is None:
            return RejectTarget()
        waiting = any(
            (p.page, p.piece, p.number) == (item.page, item.piece, number)
            for p in self.record.pending
        )
        return RejectTarget(ViewRef(item, number), view.name, "pending" if waiting else "", item, 1)

    def view_at(self, ref: ViewRef) -> ViewRecord | None:
        record = self._find(ref.item)
        return None if record is None else record.view(ref.number)

    def _can_set_first(self) -> bool:
        """Vrai tant que la cote n'a ni photo, ni pièce, ni photo à refaire."""
        return not (
            self.record.redo
            or self.record.pending
            or any(p.views or any(not x.removed for x in p.pieces) for p in self.record.pages)
        )

    def set_first_page(self, number: int) -> None:
        if not self._can_set_first() or number < 1 or exceeds_digits(number, self.digits):
            return
        side = _side_of(number)
        other = Side.LEFT if side is Side.RIGHT else Side.RIGHT
        self.record.side = side.value
        self._set_return(side, max(number - 2, 0))
        self._set_return(other, number - 1 if number > 1 else 0)
        self._gesture = self._selected = self._view = None
        self._touched()

    def _redo_name(self, item: Item, record: ItemRecord, view: ViewRecord) -> str:
        """Une première vue refusée, alors qu'une autre existe ou est attendue, se
        reprend sous le nom numéroté : la photo qui devait la renommer ne le fera plus."""
        plain = build_name(self.base, item.page, item.piece, digits=self.digits)
        if view.number != 1 or fold_name(view.name) != fold_name(plain) or not record.views:
            return view.name
        target = build_name(self.base, item.page, item.piece, 1, self.digits)
        for pending in self.record.pending:
            if pending.renames_first and (pending.page, pending.piece) == (item.page, item.piece):
                pending.renames_first = False
                self._names.release(target)
        return view.name if self._names.used(target) else target

    # --- gestes (BookActions) ----------------------------------------------------

    def set_side(self, side: Side) -> None:
        self.record.side = Side(side).value
        self._gesture = self._selected = self._view = None
        self._touched()

    def set_filter(self, value: Filter) -> None:
        self._filter = Filter(value)

    def _can_double(self) -> bool:
        base = self._base_page()
        return self._open is None and base is not None and base > 1

    def toggle_gesture(self, gesture: Gesture) -> None:
        possible = {
            Gesture.PIECE: self._open is None and self._base_page() is not None,
            Gesture.SAME: self._open is None and self._last is not None,
            Gesture.DOUBLE: self._can_double(),
        }
        if not possible[gesture]:
            return
        self._gesture = None if self._gesture is gesture else gesture
        self._view = None
        self._touched()

    def _can_keep_open(self) -> bool:
        if self._open is not None or self._gesture is Gesture.PIECE:
            return True
        subject = self._selected or self._last
        return subject is not None and subject.is_piece

    def toggle_keep_open(self) -> None:
        if self._open is not None:
            self.record.open_piece = []
        else:
            subject = self._selected or self._last
            if self._gesture is Gesture.PIECE:
                self.record.redo.clear()
                subject = self._target()
            if subject is None or not subject.is_piece:
                return
            self._ensure(subject)
            self.record.open_piece = _pair(subject)
        self._gesture = self._selected = self._view = None
        self._touched()

    def set_open_side(self, side: Side | None) -> None:
        piece = self._find(self._open)
        if not isinstance(piece, PieceRecord):
            return
        if side is None:
            if not piece.views:
                piece.bound, piece.side = False, ""
        else:
            if not piece.bound:
                numbers = piece.numbers()
                piece.bound = True
                piece.last_left = max((n for n in numbers if n % 2 == 0), default=0)
                piece.last_right = max((n for n in numbers if n % 2), default=0)
            piece.side = Side(side).value
        self._view = None
        self._touched()

    def _empty_selected_page(self) -> int | None:
        """Page vide choisie, que « plus tard » marque ou démarque."""
        item = self._selected
        if self._open is not None or self._gesture is not None or item is None:
            return None
        return None if item.is_piece or self._has_views(item) else item.page

    def _can_later(self) -> bool:
        return self._open is None and self._base_page() is not None

    def _removable_piece(self) -> Item | None:
        """Pièce sans photo que « plus tard » retire : choisie, ou juste ajoutée."""
        if self._open is not None or self._gesture is not None:
            return None
        item = self._selected if self._selected is not None else self._added
        if item is None or not item.is_piece:
            return None
        record = self._find(item)
        if not isinstance(record, PieceRecord) or record.views or record.removed:
            return None
        return item

    def _remove_piece(self, item: Item) -> None:
        page = self._pages[item.page]
        page.pieces[item.piece - 1].removed = True
        while page.pieces and page.pieces[-1].removed:
            page.pieces.pop()
        if self.record.last == _pair(item):
            self.record.last = [item.page, 0]
        self._selected = self._view = None
        self._touched()

    def toggle_later(self) -> None:
        if not self._can_later():
            return
        if (piece := self._removable_piece()) is not None:
            return self._remove_piece(piece)
        number = self._empty_selected_page()
        self._view = None
        if number is None:
            base = self._base_page()
            assert base is not None
            pieces = self._page(base).pieces
            pieces.append(PieceRecord())
            self._gesture = self._selected = None
            self._touched()
            self._added = Item(base, len(pieces))
            return
        page = self._page(number)
        side = _side_of(number)
        suite = self._suite(side)
        page.later = not page.later
        if not page.later:
            if self._get_return(side) == number:
                self._set_return(side, page.saved_return)
            self._touched()
            return
        page.saved_return = self._get_return(side)
        if number == suite:  # une page en avance ne déplace pas la suite
            self._set_return(side, number)
        self._selected = None
        self._touched()
        self._jump = Jump(page=number, next_page=self._suite(), later=True)

    def _subject(self) -> tuple[Item, ViewRecord] | None:
        """Vue visée par l'alerte."""
        item = self._open or self._selected or self._last
        record = self._find(item)
        if item is None or record is None or not record.views:
            return None
        view = record.view(self._view or record.latest())
        return None if view is None else (item, view)

    def toggle_alert(self) -> ViewRef | None:
        subject = self._subject()
        if subject is None:
            return None
        item, view = subject
        view.alert = None if view.alert is not None else ""
        self._changed()
        return None if view.alert is None else ViewRef(item, view.number)

    def set_alert_text(self, view: ViewRef, text: str) -> None:
        record = self._find(view.item)
        target = record.view(view.number) if record else None
        if target is not None and target.alert is not None:
            target.alert = text.strip()
            self._changed()

    def select(self, item: Item | None, view: int | None = None) -> None:
        """Choisit un sujet (de nouveau : le libère), ou l'une de ses vues."""
        if item is not None and (item.page < 1 or item.piece < 0):
            return
        chosen = self._find(item)
        new_target = item is not None and (chosen is None or not chosen.views)
        if self._open is not None:
            if item != self._open or view is None:
                return
            self._view = view
        elif item is None:
            self._selected = self._view = None
        elif view is None:
            toggled = item == self._selected and self._view is None
            self._selected = None if toggled else item
            self._gesture = self._view = None
        else:
            record = self._find(item)
            if record is None:
                return
            if item != self._selected:
                self._gesture = None
            self._selected, self._view = item, view
            if record.view(view) is None:
                if isinstance(record, PieceRecord) and record.bound:
                    # Choisir une page vide d'une pièce reliée l'ouvre.
                    self.record.open_piece = _pair(item)
                    self._selected = self._gesture = None
                    new_target = True
                else:
                    self._view = None
        # Choisir une place vide la désigne pour la prochaine photo ; regarder une
        # photo ne fait pas oublier celle qui est à refaire.
        if new_target:
            self._touched()
        else:
            self._looked()

    def step_view(self, step: int) -> None:
        record = self._find(self._open or self._selected)
        if record is None or not record.views:
            return
        numbers = record.numbers()
        if step > 0:
            others = [n for n in numbers if n > (self._view or 0)]
        else:
            others = [n for n in numbers if n < (self._view or max(numbers) + 1)][::-1]
        if others:  # parcourir les vues ne change rien à sauvegarder
            self._view = others[0]
            self._revision += 1

    def resume(self) -> None:
        if self._view is None and self._selected is None and self._gesture is None:
            if self.record.redo:
                self._skip_redo()
            elif self._added is not None:  # « Pièce plus tard » de nouveau en ajoutera une
                self._looked()
            return
        if self._view is not None:
            record = self._find(self._selected)
            keep = self._open is None and record is not None and len(record.views) > 1
            self._view = None
            if not keep and self._open is None:
                self._selected = None
        else:
            self._selected = self._gesture = None
        self._looked()

    # --- image figée ---------------------------------------------------------------

    def snapshot(self) -> BookSnapshot:
        record = self.record
        next_item, next_view, next_name, numbered = self._next_slot()
        last, opened, selected = self._last, self._open, self._selected
        pending = {(p.page, p.piece, p.number) for p in record.pending}

        def info(item: Item, source: ItemRecord | None, in_double: bool = False) -> ItemInfo:
            views: tuple[ViewInfo, ...] = ()
            later = bound = False
            if source is not None:
                if source.views:
                    views = tuple(
                        ViewInfo(
                            ViewRef(item, v.number),
                            v.name,
                            v.alert,
                            v.double,
                            bool(pending) and (item.page, item.piece, v.number) in pending,
                        )
                        for v in source.views  # tenues dans l'ordre des numéros
                    )
                if item.piece:
                    later, bound = not views, source.bound  # type: ignore[attr-defined]
                else:
                    later = source.later  # type: ignore[attr-defined]
            return ItemInfo(
                item,
                views,
                later,
                bound,
                item == next_item,
                # « dernière » jamais sur une case sans photo (donc à prendre).
                item == last and bool(views),
                item == selected,
                in_double,
            )

        def has_double(number: int) -> bool:
            page = self._pages.get(number)
            return page is not None and any(v.double for v in page.views)

        def column(number: int) -> PageColumn:
            page = self._pages.get(number)
            facing = number + 1 if number % 2 == 0 else number - 1
            in_double = (page is None or not page.views) and has_double(facing)
            pieces = page.pieces if page else []
            infos = [
                info(Item(number, i), piece)
                for i, piece in enumerate(pieces, 1)
                if not piece.removed
            ]
            if next_item.page == number:
                infos += [
                    info(Item(number, i), None) for i in range(len(pieces) + 1, next_item.piece + 1)
                ]
            return PageColumn(info(Item(number), page, in_double), tuple(infos))

        def matches(number: int) -> bool:
            page = self._pages.get(number)
            if page is None:
                return False
            if self._filter is Filter.LATER:
                return page.later or any(not (p.views or p.removed) for p in page.pieces)
            return any(v.alert is not None for source in (page, *page.pieces) for v in source.views)

        photos = later_count = alert_count = 0
        highest = next_item.page
        for page in record.pages:
            photos += len(page.views)
            later_count += page.later
            alert_count += any(v.alert is not None for v in page.views)
            for piece in page.pieces:
                photos += len(piece.views)
                later_count += not (piece.views or piece.removed)
                alert_count += any(v.alert is not None for v in piece.views)
            if page.views or page.later or any(not p.removed for p in page.pieces):
                highest = max(highest, page.page)
        everything = self._filter is Filter.ALL
        openings = tuple(
            Opening(column(g) if g else None, column(g + 1))
            for g in range(0, highest + (3 if everything else 1), 2)
            if everything or matches(g) or matches(g + 1)
        )
        open_record = self._find(opened)
        subject = self._subject()
        later_page = self._empty_selected_page()
        last_record = self._find(last)
        quiet = selected is None and self._gesture is None and self._view is None
        open_side = None
        if isinstance(open_record, PieceRecord) and open_record.bound and open_record.side:
            open_side = Side(open_record.side)
        return BookSnapshot(
            idno=self.idno,
            base=self.base,
            side=Side(record.side),
            openings=openings,
            next_name=next_name,
            next_item=next_item,
            next_view=next_view,
            next_is_view=numbered,
            photo_count=photos,
            later_count=later_count,
            alert_count=alert_count,
            filter=self._filter,
            gesture=self._gesture,
            selected=selected,
            selected_view=self._view,
            last=(
                ViewRef(last, last_record.latest())
                if last is not None and last_record is not None and last_record.views
                else None
            ),
            jump=self._jump if quiet else None,
            open_piece=None if opened is None else info(opened, open_record),
            open_side=open_side,
            can_piece=opened is None and self._base_page() is not None,
            can_same=opened is None and last is not None,
            can_double=self._can_double(),
            can_keep_open=self._can_keep_open(),
            can_later=self._can_later(),
            can_alert=subject is not None,
            can_resume=not quiet or bool(record.redo) or self._added is not None,
            later_page=later_page,
            later_cancels=later_page is not None
            and later_page in self._pages
            and self._pages[later_page].later,
            alert_on=subject is not None and subject[1].alert is not None,
            over_limit=self._is_over_limit(next_item, next_view, numbered),
            remove_piece=self._removable_piece(),
            reject=self.reject_target(),
            redo_name=record.redo[0].name if record.redo else "",
            can_set_first=self._can_set_first(),
        )


class Books:
    """Les cotes d'une campagne et la cote en cours."""

    def __init__(
        self,
        *,
        transforms: Sequence[CharTransform] = (),
        digits: int = 3,
        taken: Iterable[str] = (),
        records: Iterable[BookRecord] = (),
        current: str = "",
        on_change: Callable[[], None] | None = None,
        unknown_fields: dict[str, object] | None = None,
    ) -> None:
        self.transforms = tuple(transforms)
        self.digits = digits
        self.on_change = on_change
        self.unknown_fields = dict(unknown_fields or {})
        self._names = NameIndex(taken)
        self._books: dict[str, Book] = {}
        for record in records:
            self._add(record.idno, record)
        self.current_idno = current if current in self._books else ""

    def _add(self, idno: str, record: BookRecord | None = None) -> Book:
        book = self._books[idno] = Book(
            idno,
            transforms=self.transforms,
            digits=self.digits,
            record=record,
            names=self._names,
            on_change=self._changed,
        )
        return book

    def _changed(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:
            _logger.exception("books: change not saved")

    @property
    def current(self) -> Book | None:
        return self._books.get(self.current_idno)

    def open(self, idno: str) -> Book:
        """Passe à la cote `idno`, créée au besoin (`NamingError` si elle ne donne aucun nom)."""
        book = self._books.get(idno) or self._add(idno)
        if self.current_idno != idno:
            self.current_idno = idno
            self._changed()
        return book

    def get(self, idno: str) -> Book | None:
        return self._books.get(idno)

    def idnos(self) -> list[str]:
        return list(self._books)

    def records(self) -> list[BookRecord]:
        return [book.record for book in self._books.values()]

    def book_of(self, name: str) -> Book | None:
        """Cote qui porte la vue `name`."""
        return next((b for b in self._books.values() if b.owns(name)), None)

    def add_taken(self, names: Iterable[str]) -> None:
        self._names.reserve(names)

    def cancel_shot(self, shot: Shot) -> None:
        if (book := self._books.get(shot.idno)) is not None:
            book.cancel_shot(shot)

    def shot_saved(self, shot: Shot) -> None:
        if (book := self._books.get(shot.idno)) is not None:
            book.shot_saved(shot)

    def view_renamed(self, old: str, new: str) -> None:
        if (book := self.book_of(old)) is not None:
            book.view_renamed(old, new)

    def view_removed(self, name: str) -> None:
        if (book := self.book_of(name)) is not None:
            book.view_removed(name)

    def pending_shots(self) -> list[Shot]:
        return [shot for book in self._books.values() for shot in book.pending_shots()]

    def release_pending(self, existing: Iterable[str]) -> list[Shot]:
        found = list(existing)
        return [s for book in self._books.values() for s in book.release_pending(found)]
