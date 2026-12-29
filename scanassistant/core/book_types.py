"""Mode Livre : données échangées entre la suite des pages (`core.book`), la session
de prise et l'écran. Aucune logique ici, aucun accès disque, aucune dépendance à Qt."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Side(StrEnum):
    LEFT = "left"  # numéros pairs
    RIGHT = "right"  # numéros impairs


class Gesture(StrEnum):
    """Geste valable pour la photo suivante seulement."""

    PIECE = "piece"  # nouvelle pièce jointe à la page en cours
    SAME = "same"  # vue de plus du dernier sujet, ou du sujet choisi
    DOUBLE = "double"  # double page, vue de la page en cours


class Filter(StrEnum):
    ALL = "all"
    LATER = "later"
    ALERTS = "alerts"


@dataclass(frozen=True, order=True)
class Item:
    """Une page (`piece` = 0) ou une pièce jointe, numérotée à partir de 1, de cette page."""

    page: int
    piece: int = 0

    @property
    def is_piece(self) -> bool:
        return self.piece > 0


@dataclass(frozen=True, order=True)
class ViewRef:
    """Une vue précise. Dans une pièce reliée, `number` est le numéro de page de la pièce."""

    item: Item
    number: int


@dataclass(frozen=True)
class Shot:
    """Photo demandée : son nom est fixé au déclenchement, quoi que fasse l'écran ensuite."""

    idno: str
    view: ViewRef
    name: str  # sans extension
    double: bool = False
    # Première vue d'une page ou d'une pièce, à renommer parce qu'une seconde arrive :
    # (ancien nom, nouveau nom), par exemple ("X-045", "X-045-001").
    rename_first: tuple[str, str] | None = None
    # Un numéro demande plus de chiffres que prévu : le nom est entier, à signaler.
    over_limit: bool = False


@dataclass(frozen=True)
class ViewInfo:
    ref: ViewRef
    name: str
    alert: str | None = None  # None : pas d'alerte ; "" : alerte sans motif
    double: bool = False
    pending: bool = False  # demandée, fichier pas encore reçu


@dataclass(frozen=True)
class ItemInfo:
    item: Item
    views: tuple[ViewInfo, ...] = ()
    later: bool = False
    bound: bool = False  # pièce reliée, prise par pages gauches et droites
    is_next: bool = False  # la prochaine photo va ici
    is_last: bool = False  # la dernière photo est ici
    selected: bool = False
    in_double: bool = False  # page vide déjà visible dans la double page d'en face


@dataclass(frozen=True)
class PageColumn:
    page: ItemInfo
    pieces: tuple[ItemInfo, ...] = ()


@dataclass(frozen=True)
class Opening:
    """Deux pages en vis-à-vis. `left` est None en face de la page 1."""

    left: PageColumn | None
    right: PageColumn


@dataclass(frozen=True)
class RejectTarget:
    """La photo que « Rejeter » vise maintenant, ou pourquoi aucune.

    `reason` vide : `ref` sera rejetée. Sinon "choose" (sujet à plusieurs vues, aucune
    choisie), "empty" (sujet choisi sans photo), "again" (une photo rejetée attend
    déjà sa reprise), "pending" (encore en réception) ou "none".
    """

    ref: ViewRef | None = None
    name: str = ""
    reason: str = "none"
    item: Item | None = None
    count: int = 0  # vues du sujet, pour "choose"


@dataclass(frozen=True)
class Jump:
    """La suite n'est pas la page + 2 : « Page 16 prise. Suite : page 20 »."""

    page: int
    next_page: int
    later: bool = False  # la page a été mise « plus tard », pas photographiée


@dataclass(frozen=True)
class BookSnapshot:
    """Tout ce que l'écran affiche, figé à un instant."""

    idno: str
    side: Side
    openings: tuple[Opening, ...]  # déjà filtrées
    next_name: str
    next_item: Item
    next_view: int  # numéro de la vue que prendra la prochaine photo
    next_is_view: bool  # vrai si le nom porte un numéro de vue
    photo_count: int
    later_count: int
    alert_count: int
    filter: Filter = Filter.ALL
    gesture: Gesture | None = None
    selected: Item | None = None
    selected_view: int | None = None
    last: ViewRef | None = None
    jump: Jump | None = None
    # Pièce gardée ouverte, avec ses vues ; None hors de cet état.
    open_piece: ItemInfo | None = None
    open_side: Side | None = None  # côté en cours dans une pièce reliée ; None : vues simples
    # Actions possibles maintenant (boutons actifs).
    can_piece: bool = True
    can_same: bool = False
    can_double: bool = False
    can_keep_open: bool = False
    can_later: bool = True
    can_alert: bool = False
    can_resume: bool = False
    later_page: int | None = None  # « Page N plus tard » ; None : « Pièce plus tard »
    later_cancels: bool = False  # « Annuler plus tard »
    alert_on: bool = False  # la vue visée porte une alerte : « Retirer l'alerte »
    over_limit: bool = False  # la prochaine photo dépasse le nombre de chiffres prévu
    remove_piece: Item | None = None  # « Retirer la pièce » : vide, choisie ou juste ajoutée
    reject: RejectTarget = RejectTarget()
    redo_name: str = ""  # photo rejetée qui est la prochaine à refaire
    can_set_first: bool = False  # cote sans photo : la page de départ se choisit
    base: str = ""  # début des noms de fichiers, s'il diffère de la cote tapée

    @property
    def prefix(self) -> str:
        return self.base or self.idno


class BookActions(Protocol):
    """Ce que l'écran demande. Rien ne lève pour un geste impossible à cet instant :
    il est ignoré. Après chaque appel, l'écran relit `snapshot()`."""

    def snapshot(self) -> BookSnapshot: ...

    def set_side(self, side: Side) -> None: ...

    def set_filter(self, value: Filter) -> None: ...

    def toggle_gesture(self, gesture: Gesture) -> None: ...

    def toggle_keep_open(self) -> None: ...

    def set_open_side(self, side: Side | None) -> None:
        """Pièce ouverte : pages gauches, pages droites, ou vues simples (None)."""

    def toggle_later(self) -> None: ...

    def toggle_alert(self) -> ViewRef | None:
        """Pose ou retire l'alerte de la vue visée ; rend la vue si elle vient d'être posée."""

    def set_alert_text(self, view: ViewRef, text: str) -> None: ...

    def select(self, item: Item | None, view: int | None = None) -> None: ...

    def step_view(self, step: int) -> None:
        """Vue voisine (-1 ou +1) du sujet choisi ou de la pièce ouverte."""

    def resume(self) -> None:
        """Retour arrière : ferme ce qui est affiché, puis oublie sélection et geste ;
        sinon passe la photo à refaire."""

    def set_first_page(self, number: int) -> None:
        """Cote sans photo : la suite commence à cette page, l'autre côté à la suivante."""


class BookShots(Protocol):
    """Ce que la session de prise demande. Plusieurs photos peuvent être en attente."""

    def request_shot(self) -> Shot:
        """Fixe la photo au déclenchement ; la suite avance tout de suite."""

    def cancel_shot(self, shot: Shot) -> None:
        """Le déclenchement a échoué : la place redevient libre, aucune autre ne bouge."""

    def shot_saved(self, shot: Shot) -> None: ...

    def view_renamed(self, old: str, new: str) -> None: ...

    def view_removed(self, name: str) -> None:
        """Photo refusée : la place redevient à prendre et l'alerte est retirée."""
