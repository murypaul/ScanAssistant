"""Mode Livre : éléments partagés de l'écran (couleurs, vignettes, cartes dessinées) et vues
d'un sujet (grille, bande et bandeau de la pièce ouverte, vue affichée, motif d'alerte)."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QHelpEvent,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.book_types import (
    BookSnapshot,
    Item,
    ItemInfo,
    Side,
    ViewInfo,
    ViewRef,
)
from scanassistant.gui import kept_thread, theme
from scanassistant.i18n import t
from scanassistant.imaging.preview import extract_preview
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.techlog import get_logger

# --- couleurs -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Palette:
    """Couleurs du mode Livre, propres à ses composants."""

    background: str
    panel: str
    border: str
    text: str
    secondary: str
    button: str
    button_hover: str
    button_border: str
    button_off_text: str
    card_hover: str
    empty_border: str
    image_box: str
    stage: str
    selected_fill: str
    active_fill: str
    # Repères : gardés tels quels quelle que soit la luminosité, ils doivent rester lisibles.
    accent: str = "#5aa9ff"
    next: str = "#ffb454"
    last: str = "#7bd88f"
    on_next: str = "#1b1d20"
    on_active: str = "#ffffff"
    on_active_dim: str = "#d3e4f7"
    on_active_border: str = "#7fa9d6"


_BASE_COLORS = {
    "background": "#1b1d20",
    "panel": "#24272b",
    "border": "#3a3f45",
    "text": "#e6e7e9",
    "secondary": "#a3a9b0",
    "button": "#30343a",
    "button_hover": "#3a3f46",
    "button_border": "#767e87",
    "button_off_text": "#989a9d",
    "card_hover": "#2e3237",
    "empty_border": "#8a929b",
    "image_box": "#2b2d30",
    "stage": "#101113",
    "selected_fill": "#223a55",
    "active_fill": "#1f4f82",
}


def make_palette(brightness: str = "normal") -> Palette:
    """`brightness` suit le réglage d'affichage : surfaces et textes seulement s'assombrissent."""
    if brightness not in ("normal", "dimmed", "minimal"):
        brightness = "normal"
    return Palette(**{key: theme._scaled(value, brightness) for key, value in _BASE_COLORS.items()})


def pixel_font(widget: QWidget, size: int, *, bold: bool = False) -> QFont:
    font = QFont(widget.font())
    font.setPixelSize(size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


# --- libellés -------------------------------------------------------------------------------

_KEY_NAMES = {
    "space": "book.key.space",
    "backspace": "book.key.backspace",
    "left": "book.key.left",
    "right": "book.key.right",
    "return": "book.key.enter",
    "enter": "book.key.enter",
    "esc": "book.key.escape",
    "escape": "book.key.escape",
}


def key_name(key_string: str) -> str:
    """La touche réglée, telle qu'on la lit à l'écran ; vide si aucune."""
    key = _KEY_NAMES.get(key_string.lower())
    return t(key) if key else key_string


def item_label(item: Item) -> str:
    """« Page 27, droite » ou « Pièce jointe 1 de la page 45 »."""
    if item.is_piece:
        return t("book.piece_of", piece=item.piece, page=item.page)
    return t("book.page_left" if item.page % 2 == 0 else "book.page_right", page=item.page)


def piece_code(item: Item) -> str:
    return f"{item.page:03d}_{item.piece}"


def short_name(name: str, idno: str) -> str:
    """Le nom sans la cote, déjà affichée en tête de colonne."""
    prefix = f"{idno}-"
    return name[len(prefix) :] if name.startswith(prefix) else name


def views_count(count: int) -> str:
    return t("book.views_one") if count == 1 else t("book.views", count=count)


def find_item(snapshot: BookSnapshot, item: Item) -> ItemInfo | None:
    """La page ou la pièce dans ce que l'instantané porte ; None si le filtre l'a écartée."""
    if snapshot.open_piece is not None and snapshot.open_piece.item == item:
        return snapshot.open_piece
    for opening in snapshot.openings:
        for column in (opening.left, opening.right):
            if column is None or column.page.item.page != item.page:
                continue
            for info in (column.page, *column.pieces):
                if info.item == item:
                    return info
    return None


def find_view(snapshot: BookSnapshot, ref: ViewRef) -> ViewInfo | None:
    info = find_item(snapshot, ref.item)
    if info is None:
        return None
    return next((view for view in info.views if view.ref == ref), None)


def shown_view(snapshot: BookSnapshot) -> ViewInfo | None:
    """La vue choisie à afficher en grand, si elle a une photo reçue."""
    if snapshot.selected_view is None:
        return None
    item = snapshot.selected
    if item is None and snapshot.open_piece is not None:
        item = snapshot.open_piece.item
    if item is None:
        return None
    view = find_view(snapshot, ViewRef(item, snapshot.selected_view))
    return None if view is None or view.pending else view


# --- vignettes ------------------------------------------------------------------------------

THUMBNAIL_LONG_EDGE_PX = 360
_CACHE_BYTES = 64 * 1024 * 1024
_QUEUE_LIMIT = 200
_RETRY_DELAYS_MS = (500, 2000, 8000)

ImageReader = Callable[[Path], QImage]


def read_reduced(path: Path, decoder: RawDecoder, long_edge: int) -> QImage:
    """L'aperçu embarqué du fichier, décodé directement en réduit."""
    preview = extract_preview(path, decoder, display_long_edge=long_edge)
    pixels = np.ascontiguousarray(preview.pixels)
    height, width = pixels.shape[:2]
    image = QImage(pixels.data, width, height, 3 * width, QImage.Format.Format_RGB888)
    if max(width, height) > long_edge:
        image = image.scaled(
            long_edge,
            long_edge,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    # Copie détachée du tampon NumPy, dans le format le plus rapide à dessiner.
    return image.convertToFormat(QImage.Format.Format_RGB32)


class _Jobs:
    """File partagée avec le fil de lecture : la dernière demande est servie en premier,
    c'est celle qu'on est en train de regarder."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pending: OrderedDict[str, tuple[int, Path]] = OrderedDict()
        self.running = False
        self.stopped = False

    def take(self) -> tuple[str, int, Path] | None:
        with self.lock:
            if self.stopped or not self.pending:
                self.running = False
                return None
            name, (generation, path) = self.pending.popitem(last=True)
            return name, generation, path


class _Loader(kept_thread.KeptThread):
    loaded = Signal(str, int, object, str)  # nom, génération, QImage ou None, erreur

    def __init__(self, jobs: _Jobs, read: ImageReader) -> None:
        super().__init__(None)
        self._jobs = jobs
        self._read = read

    def cancel(self) -> None:
        with self._jobs.lock:
            self._jobs.stopped = True

    def run(self) -> None:
        while (job := self._jobs.take()) is not None:
            name, generation, path = job
            try:
                image = self._read(path)
                if image.isNull():
                    raise ValueError("empty image")
            except Exception as error:  # fichier absent, incomplet ou illisible
                self.loaded.emit(name, generation, None, str(error))
                continue
            self.loaded.emit(name, generation, image, "")


class BookImages(QObject):
    """Fournisseur de vignettes : nom de vue vers `QImage`, lue hors du fil de l'interface et
    gardée dans une mémoire bornée. `image()` rend None tant que la lecture n'est pas faite,
    puis `ready(nom)` demande de redessiner."""

    ready = Signal(str)

    def __init__(
        self,
        path_of: Callable[[str], Path | None],
        decoder: RawDecoder | None = None,
        *,
        read: ImageReader | None = None,
        long_edge: int = THUMBNAIL_LONG_EDGE_PX,
        max_bytes: int = _CACHE_BYTES,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        if read is None:
            if decoder is None:
                raise ValueError("BookImages needs a decoder or a reader")

            def read(path: Path, decoder: RawDecoder = decoder) -> QImage:
                return read_reduced(path, decoder, long_edge)

        self._path_of = path_of
        self._read = read
        self._max_bytes = max_bytes
        self._cache: OrderedDict[str, QImage] = OrderedDict()
        self._bytes = 0
        self._jobs = _Jobs()
        self._generation: dict[str, int] = {}
        self._loading: set[str] = set()
        self._failures: dict[str, int] = {}
        self.ratio: float | None = None
        """Hauteur sur largeur de la première vignette lue : forme des cases à l'écran."""

    def image(self, name: str) -> QImage | None:
        cached = self._cache.get(name)
        if cached is not None:
            self._cache.move_to_end(name)
            return cached
        if name in self._loading:
            with self._jobs.lock:
                if name in self._jobs.pending:
                    self._jobs.pending.move_to_end(name)
        elif name not in self._failures:
            self._request(name)
        return None

    def is_unreadable(self, name: str) -> bool:
        return self._failures.get(name, 0) > len(_RETRY_DELAYS_MS)

    def forget(self, name: str) -> None:
        """La photo de ce nom change (refaite, rejetée) : sa vignette est relue."""
        self._generation[name] = self._generation.get(name, 0) + 1
        image = self._cache.pop(name, None)
        if image is not None:
            self._bytes -= image.sizeInBytes()
        self._failures.pop(name, None)
        self._loading.discard(name)
        with self._jobs.lock:
            self._jobs.pending.pop(name, None)

    def rename(self, old: str, new: str) -> None:
        image = self._cache.get(old)
        self.forget(old)
        self.forget(new)
        if image is not None:
            self._store(new, image)

    def clear(self) -> None:
        """Une autre campagne ou une nouvelle prise : plus rien de ce qui a été lu ne vaut."""
        for name in {*self._cache, *self._loading, *self._failures}:
            self.forget(name)
        self.ratio = None

    def stop(self) -> None:
        """Abandonne les lectures en attente ; le fil en cours finit sa vignette et s'arrête.
        L'écran rouvert les redemande."""
        with self._jobs.lock:
            self._jobs.pending.clear()
        self._loading.clear()

    def _request(self, name: str) -> None:
        try:
            path = self._path_of(name)
        except Exception as error:
            get_logger().warning("book thumbnail %s: no path (%s)", name, error)
            path = None
        if path is None:
            return
        with self._jobs.lock:
            if self._jobs.stopped:
                return
            self._jobs.pending[name] = (self._generation.get(name, 0), path)
            while len(self._jobs.pending) > _QUEUE_LIMIT:
                dropped, _job = self._jobs.pending.popitem(last=False)
                self._loading.discard(dropped)
            start = not self._jobs.running
            self._jobs.running = True
        self._loading.add(name)
        if start:
            loader = _Loader(self._jobs, self._read)
            loader.loaded.connect(self._on_loaded)
            loader.start()

    def _on_loaded(self, name: str, generation: int, image: QImage | None, error: str) -> None:
        if generation != self._generation.get(name, 0):
            return  # la photo a changé entre-temps
        self._loading.discard(name)
        if image is None:
            attempt = self._failures.get(name, 0)
            self._failures[name] = attempt + 1
            if attempt < len(_RETRY_DELAYS_MS):
                QTimer.singleShot(
                    _RETRY_DELAYS_MS[attempt], self, lambda: self._retry(name, generation)
                )
            else:
                get_logger().warning("book thumbnail %s unreadable: %s", name, error)
                self.ready.emit(name)
            return
        self._failures.pop(name, None)
        if self.ratio is None and image.width() > 0:
            self.ratio = image.height() / image.width()
        self._store(name, image)
        self.ready.emit(name)

    def _retry(self, name: str, generation: int) -> None:
        if generation == self._generation.get(name, 0) and name not in self._cache:
            self._request(name)

    def _store(self, name: str, image: QImage) -> None:
        previous = self._cache.pop(name, None)
        if previous is not None:
            self._bytes -= previous.sizeInBytes()
        self._cache[name] = image
        self._bytes += image.sizeInBytes()
        while self._bytes > self._max_bytes and len(self._cache) > 1:
            _name, evicted = self._cache.popitem(last=False)
            self._bytes -= evicted.sizeInBytes()

    @property
    def cached_bytes(self) -> int:
        return self._bytes


# --- boutons --------------------------------------------------------------------------------


class KeyButton(QPushButton):
    """Bouton en toutes lettres avec sa touche. Inactif : contour pointillé ; armé : fond
    plein et contour épais, pour que l'état ne tienne pas à la seule couleur.

    Sans focus clavier : les touches restent à l'écran de capture."""

    def __init__(
        self,
        palette: Palette,
        text: str = "",
        key: str = "",
        *,
        size: int = 14,
        primary: bool = False,
        stacked: bool = False,
        pad: int = 10,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._colors = palette
        self._key = key
        self._size = size
        self._primary = primary
        self._stacked = stacked
        self._pad = pad
        self._armed = False
        self._reserved: tuple[str, ...] = ()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Le bouton se dessine seul : les tailles minimales du thème ne s'y ajoutent pas.
        self.setStyleSheet(
            "QPushButton { min-width: 0px; min-height: 0px; padding: 0px; border: none; }"
        )
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)

    @property
    def key_text(self) -> str:
        return self._key

    @property
    def armed(self) -> bool:
        return self._armed

    def reserve(self, *texts: str) -> None:
        """Les autres libellés que ce bouton peut prendre : sa largeur ne change pas."""
        self._reserved = texts
        self.updateGeometry()

    def set_key(self, key: str) -> None:
        self._key = key
        self.updateGeometry()
        self.update()

    def set_look(self, size: int, *, stacked: bool) -> None:
        self._size, self._stacked = size, stacked
        self.updateGeometry()
        self.update()

    def set_state(self, *, text: str | None = None, enabled: bool = True, armed: bool = False):
        if text is not None and text != self.text():
            self.setText(text)
            self.updateGeometry()
        self._armed = armed
        self.setEnabled(enabled)
        self.update()

    def sizeHint(self) -> QSize:
        label = QFontMetrics(pixel_font(self, self._size, bold=self._primary))
        chip = QFontMetrics(pixel_font(self, 12))
        width = max(label.horizontalAdvance(text) for text in (self.text(), *self._reserved))
        chip_width = chip.horizontalAdvance(self._key) + 12 if self._key else 0
        if self._stacked:
            return QSize(max(width, chip_width) + 24, label.height() + chip.height() + 18)
        return QSize(width + (chip_width + 10 if chip_width else 0) + 2 * self._pad + 2, 34)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        colors = self._colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self._armed or self._primary
        enabled = self.isEnabled()
        if not enabled:
            fill, edge, text = None, colors.button_border, colors.button_off_text
        elif active:
            fill, edge, text = colors.active_fill, colors.accent, colors.on_active
        else:
            fill = colors.button_hover if self.underMouse() else colors.button
            edge, text = colors.button_border, colors.text
        width = 3 if self._armed and enabled else 1
        pen = QPen(QColor(edge), width)
        if not enabled:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
        half = width / 2
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(half, half, -half, -half), 6, 6)

        label_font = pixel_font(self, self._size, bold=self._primary)
        chip_font = pixel_font(self, 12)
        chip = QFontMetrics(chip_font)
        chip_width = chip.horizontalAdvance(self._key) + 12 if self._key else 0
        chip_height = chip.height() + 2
        area = self.rect().adjusted(self._pad, 0, -self._pad, 0)
        painter.setFont(label_font)
        painter.setPen(QColor(text))
        chip_rect = QRect()
        if self._stacked:
            label_height = QFontMetrics(label_font).height()
            top = (self.height() - label_height - (chip_height + 4 if chip_width else 0)) // 2
            painter.drawText(
                QRect(area.x(), top, area.width(), label_height),
                Qt.AlignmentFlag.AlignCenter,
                self.text(),
            )
            chip_rect = QRect(
                (self.width() - chip_width) // 2, top + label_height + 4, chip_width, chip_height
            )
        else:
            room = area.width() - (chip_width + 6 if chip_width else 0)
            align = Qt.AlignmentFlag.AlignVCenter | (
                Qt.AlignmentFlag.AlignLeft if chip_width else Qt.AlignmentFlag.AlignHCenter
            )
            label = QFontMetrics(label_font).elidedText(
                self.text(), Qt.TextElideMode.ElideRight, room
            )
            painter.drawText(QRect(area.x(), 0, room, self.height()), align, label)
            chip_rect = QRect(
                area.right() - chip_width + 1,
                (self.height() - chip_height) // 2,
                chip_width,
                chip_height,
            )
        if not chip_width:
            return
        if not enabled:
            chip_edge, chip_text = colors.border, colors.button_off_text
        elif active:
            chip_edge, chip_text = colors.on_active_border, colors.on_active_dim
        else:
            chip_edge, chip_text = colors.border, colors.secondary
        painter.setPen(QColor(chip_edge))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(chip_rect).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        painter.setFont(chip_font)
        painter.setPen(QColor(chip_text))
        painter.drawText(chip_rect, Qt.AlignmentFlag.AlignCenter, self._key)


# --- cartes dessinées -----------------------------------------------------------------------


SCROLL_BAR_PX = 12


def _scroll_bar_style(colors: Palette, background: str) -> str:
    style = ""
    for axis, size, least, ends in (
        ("vertical", "width", "min-height", "height"),
        ("horizontal", "height", "min-width", "width"),
    ):
        bar = f"QScrollBar::{{}}:{axis}"
        style += (
            f"QScrollBar:{axis} {{ background: {background}; {size}: {SCROLL_BAR_PX}px;"
            " margin: 0; border: none; }"
            f"{bar.format('handle')} {{ background: {colors.button_border};"
            f" border-radius: 4px; {least}: 30px; margin: 2px; }}"
            f"{bar.format('add-line')}, {bar.format('sub-line')} {{ {ends}: 0; }}"
            f"{bar.format('add-page')}, {bar.format('sub-page')} {{ background: {background}; }}"
        )
    return style


@dataclass
class Card:
    """Une case à dessiner, en coordonnées du contenu défilant."""

    key: Hashable  # rendu au clic
    rect: QRect
    kind: str = "page"  # "page", "piece", "double" ou "view"
    caption: str = ""
    detail: str = ""  # seconde ligne d'une pièce
    image: str | None = None  # nom de la vue dont la vignette est montrée
    placeholder: str = ""  # mot écrit dans une case sans photo
    later: bool = False
    next: bool = False
    last: bool = False
    selected: bool = False
    alert: str | None = None  # motifs réunis ; "" : alerte sans motif
    pending: bool = False


_CARD_EDGE = 5  # bord et marge d'une carte
CAPTION_PX = 13


def caption_height(metrics: QFontMetrics, text: str, width: int) -> int:
    """Une ligne, deux si le texte ne tient pas dans la largeur."""
    lines = 1 if metrics.horizontalAdvance(text) <= width else 2
    return lines * metrics.height()


def caption_metrics(widget: QWidget) -> QFontMetrics:
    return QFontMetrics(pixel_font(widget, CAPTION_PX))


def tile_height(metrics: QFontMetrics, width: int, ratio: float, caption: str) -> int:
    """Hauteur d'une carte à image au-dessus de son nom, pour une largeur et une forme."""
    inner = width - 2 * _CARD_EDGE
    return round(inner * ratio) + caption_height(metrics, caption, inner) + 2 * _CARD_EDGE


def _fit_image(image: QImage, box: QRect) -> QRect:
    size = image.size().scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio)
    return QRect(
        box.x() + (box.width() - size.width()) // 2,
        box.y() + (box.height() - size.height()) // 2,
        size.width(),
        size.height(),
    )


class CardCanvas(QAbstractScrollArea):
    """Liste de cartes dont seules les visibles sont dessinées : des centaines de pages sans
    un widget par page."""

    clicked = Signal(object)  # la clé de la carte
    resized = Signal()

    def __init__(
        self,
        palette: Palette,
        images: BookImages,
        *,
        background: str | None = None,
        horizontal: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._colors = palette
        self._images = images
        self._background = background or palette.panel
        self._horizontal = horizontal
        self._cards: list[Card] = []
        self._content = QSize()
        self._hover: Hashable = None
        self.empty_text = ""  # écrit quand il n'y a aucune carte
        self.painted: list[Hashable] = []  # clés dessinées au dernier passage
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setMouseTracking(True)
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if horizontal
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            if horizontal
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.setStyleSheet(_scroll_bar_style(palette, self._background))
        images.ready.connect(self._on_image_ready)

    @property
    def cards(self) -> list[Card]:
        return self._cards

    def set_cards(self, cards: list[Card], content: QSize) -> None:
        self._cards = cards
        self._content = content
        self._update_ranges()
        self.viewport().update()

    def card(self, key: Hashable) -> Card | None:
        return next((card for card in self._cards if card.key == key), None)

    def offset(self) -> QPoint:
        return QPoint(self.horizontalScrollBar().value(), self.verticalScrollBar().value())

    def visible_area(self) -> QRect:
        return QRect(self.offset(), self.viewport().size())

    def view_rect(self, card: Card) -> QRect:
        """La carte en coordonnées de la zone visible."""
        return card.rect.translated(-self.offset())

    def reveal(self, rect: QRect) -> None:
        """Le plus petit défilement qui rend ce rectangle visible."""
        for bar, start, end, page in (
            (self.horizontalScrollBar(), rect.left(), rect.right() + 1, self.viewport().width()),
            (self.verticalScrollBar(), rect.top(), rect.bottom() + 1, self.viewport().height()),
        ):
            if start < bar.value():
                bar.setValue(start)
            elif end > bar.value() + page:
                bar.setValue(min(start, end - page))

    def anchor(self) -> tuple[Hashable, int] | None:
        """La première carte visible et son décalage, pour ne pas bouger sous les yeux."""
        top = self.verticalScrollBar().value()
        for card in self._cards:
            if card.rect.bottom() >= top:
                return card.key, card.rect.top() - top
        return None

    def restore(self, anchor: tuple[Hashable, int] | None) -> None:
        if anchor is None:
            return
        card = self.card(anchor[0])
        if card is not None:
            self.verticalScrollBar().setValue(card.rect.top() - anchor[1])

    def _update_ranges(self) -> None:
        view = self.viewport().size()
        for bar, total, page in (
            (self.horizontalScrollBar(), self._content.width(), view.width()),
            (self.verticalScrollBar(), self._content.height(), view.height()),
        ):
            bar.setPageStep(page)
            bar.setSingleStep(40)
            bar.setRange(0, max(0, total - page))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_ranges()
        self.resized.emit()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self.viewport().update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._horizontal:
            delta = event.angleDelta()
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - (delta.x() or delta.y()))
            event.accept()
            return
        super().wheelEvent(event)

    def _card_at(self, pos: QPoint) -> Card | None:
        point = pos + self.offset()
        return next((card for card in self._cards if card.rect.contains(point)), None)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        card = self._card_at(event.position().toPoint())
        if card is not None:
            self.clicked.emit(card.key)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        card = self._card_at(event.position().toPoint())
        key = card.key if card is not None else None
        if key != self._hover:
            self._hover = key
            shape = (
                Qt.CursorShape.ArrowCursor if card is None else Qt.CursorShape.PointingHandCursor
            )
            self.viewport().setCursor(shape)
            self.viewport().update()

    def leaveEvent(self, event: QEvent) -> None:
        self._hover = None
        self.viewport().update()
        super().leaveEvent(event)

    def viewportEvent(self, event: QEvent) -> bool:
        if isinstance(event, QHelpEvent) and event.type() == QEvent.Type.ToolTip:
            card = self._card_at(event.pos())
            if card is not None and card.alert:
                QToolTip.showText(event.globalPos(), card.alert, self)
            else:
                QToolTip.hideText()
            return True
        return super().viewportEvent(event)

    def _on_image_ready(self, _name: str) -> None:
        self.viewport().update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self.viewport())
        painter.fillRect(event.rect(), QColor(self._background))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not self._cards and self.empty_text:
            painter.setPen(QColor(self._colors.secondary))
            painter.setFont(pixel_font(self, 14))
            painter.drawText(
                self.viewport().rect().adjusted(14, 8, -14, -8),
                Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                self.empty_text,
            )
        area = self.visible_area()
        painter.translate(-area.x(), -area.y())
        painted = []
        for card in self._cards:
            if not card.rect.intersects(area):
                continue
            painted.append(card.key)
            if card.kind == "piece":
                self._paint_piece(painter, card)
            else:
                self._paint_tile(painter, card)
        self.painted = painted

    # --- dessin d'une carte -----------------------------------------------------------------

    def _paint_frame(self, painter: QPainter, card: Card) -> None:
        colors = self._colors
        fill = None
        if card.selected:
            fill = colors.selected_fill
        elif card.key == self._hover:
            fill = colors.card_hover
        edge = colors.accent if card.selected else colors.last if card.last else None
        if fill is None and edge is None:
            return
        painter.setPen(QPen(QColor(edge), 2) if edge else Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(card.rect).adjusted(1, 1, -1, -1), 5, 5)

    def _paint_image(self, painter: QPainter, card: Card, box: QRect, *, small: bool) -> None:
        colors = self._colors
        image = self._images.image(card.image) if card.image and not card.pending else None
        word = card.placeholder
        if card.image and image is None:
            if card.pending:
                word = t("book.receiving")
            elif self._images.is_unreadable(card.image):
                word = t("book.unreadable")
        if card.image:
            painter.fillRect(box, QColor(colors.image_box))
            if image is not None:
                painter.drawImage(_fit_image(image, box), image)
        if card.next:
            painter.setPen(QPen(QColor(colors.next), 2))
        elif not card.image:
            edge = colors.accent if card.later else colors.empty_border
            painter.setPen(QPen(QColor(edge), 2, Qt.PenStyle.DashLine))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(box).adjusted(1, 1, -1, -1), 2, 2)
        if word and image is None and not small:
            color = colors.next if card.next else colors.accent if card.later else colors.secondary
            painter.setPen(QColor(color))
            painter.setFont(pixel_font(self, CAPTION_PX))
            painter.drawText(
                box.adjusted(3, 3, -3, -3),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                word,
            )

    def _paint_badge(self, painter: QPainter, right: int, top: int) -> None:
        font = pixel_font(self, 12, bold=True)
        metrics = QFontMetrics(font)
        text = t("book.alert_badge")
        rect = QRect(0, top, metrics.horizontalAdvance(text) + 12, metrics.height() + 2)
        rect.moveRight(right)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._colors.next))
        painter.drawRoundedRect(QRectF(rect), 4, 4)
        painter.setFont(font)
        painter.setPen(QColor(self._colors.on_next))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_tile(self, painter: QPainter, card: Card) -> None:
        self._paint_frame(painter, card)
        inner = card.rect.adjusted(_CARD_EDGE, _CARD_EDGE, -_CARD_EDGE, -_CARD_EDGE)
        caption = caption_height(caption_metrics(self), card.caption, inner.width())
        box = QRect(inner.x(), inner.y(), inner.width(), inner.height() - caption)
        self._paint_image(painter, card, box, small=False)
        painter.setPen(QColor(self._colors.text))
        painter.setFont(pixel_font(self, CAPTION_PX))
        painter.drawText(
            QRect(inner.x(), box.bottom() + 1, inner.width(), caption),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            card.caption,
        )
        if card.alert is not None:
            self._paint_badge(painter, card.rect.right() - 4, card.rect.top() + 4)

    def _paint_piece(self, painter: QPainter, card: Card) -> None:
        colors = self._colors
        self._paint_frame(painter, card)
        left, middle = card.rect.x() + 4, card.rect.center().y()
        # Trombone.
        clip = QPainterPath(QPointF(left + 8, middle - 4))
        clip.lineTo(left + 8, middle + 5)
        clip.cubicTo(left + 8, middle + 10, left + 1, middle + 10, left + 1, middle + 5)
        clip.lineTo(left + 1, middle - 5)
        clip.cubicTo(left + 1, middle - 9, left + 6, middle - 9, left + 6, middle - 5)
        clip.lineTo(left + 6, middle + 4)
        painter.setPen(QPen(QColor(colors.secondary), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(clip)
        box = QRect(left + 14, card.rect.y() + 5, 30, card.rect.height() - 10)
        self._paint_image(painter, card, box, small=True)
        text_left = box.right() + 7
        width = card.rect.right() - text_left
        font, small = pixel_font(self, CAPTION_PX), pixel_font(self, 12)
        line, small_line = QFontMetrics(font).height(), QFontMetrics(small).height()
        # « 7 vues, dernière » passe sur deux lignes plutôt que d'être coupé.
        lines = 2 if QFontMetrics(small).horizontalAdvance(card.detail) > width else 1
        top = middle - (line + lines * small_line) // 2
        painter.setFont(font)
        painter.setPen(QColor(colors.text))
        painter.drawText(
            QRect(text_left, top, width, line), Qt.AlignmentFlag.AlignLeft, card.caption
        )
        painter.setFont(small)
        color = colors.secondary
        if not card.image and (card.next or card.later):
            color = colors.next if card.next else colors.accent
        painter.setPen(QColor(color))
        painter.drawText(
            QRect(text_left, top + line, width, lines * small_line),
            Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
            card.detail,
        )
        if card.alert is not None:
            self._paint_badge(painter, card.rect.right() - 3, card.rect.top() + 3)


# --- vues d'un sujet ------------------------------------------------------------------------


@dataclass(frozen=True)
class ViewSlot:
    number: int
    view: ViewInfo | None
    next: bool = False


def view_slots(
    snapshot: BookSnapshot, info: ItemInfo, *, is_open: bool
) -> tuple[bool, list[tuple[ViewSlot | None, ...]]]:
    """Les cases d'un sujet : (par paires, rangées). Une pièce reliée se lit par pages gauches
    et droites, les pages pas encore prises comprises."""
    taken = {view.ref.number: view for view in info.views}
    paired = info.bound or (is_open and snapshot.open_side is not None)

    def slot(number: int) -> ViewSlot:
        aims = is_open and snapshot.next_item == info.item and snapshot.next_view == number
        return ViewSlot(number, taken.get(number), aims and number not in taken)

    if not paired:
        return False, [(slot(number),) for number in sorted(taken)]
    highest = max([*taken, snapshot.next_view if is_open else 1, 1])
    rows = []
    for even in range(0, highest + 1, 2):
        rows.append((slot(even) if even else None, slot(even + 1)))
    return True, rows


def view_card(snapshot: BookSnapshot, item: Item, slot: ViewSlot, rect: QRect) -> Card:
    view = slot.view
    ref = ViewRef(item, slot.number)
    return Card(
        key=("view", ref),
        rect=rect,
        kind="view",
        caption=f"{slot.number:03d}",
        image=view.name if view else None,
        placeholder="" if view else t("book.to_take" if slot.next else "book.empty"),
        next=slot.next,
        last=view is not None and snapshot.last == ref,
        selected=snapshot.selected_view == slot.number,
        alert=view.alert if view else None,
        pending=view.pending if view else False,
    )


class SubjectGrid(QWidget):
    """Toutes les vues du sujet choisi, à la place de l'image."""

    view_chosen = Signal(object)  # ViewRef
    closed = Signal()

    def __init__(
        self,
        palette: Palette,
        images: BookImages,
        keys_resume: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._images = images
        self._snapshot: BookSnapshot | None = None
        self._info: ItemInfo | None = None
        self._ratio: float | None = None
        images.ready.connect(self._on_image_ready)
        self.title = QLabel()
        self.title.setStyleSheet(
            f"background: transparent; color: {palette.text}; font-size: 17px; font-weight: 600;"
        )
        self.close_button = KeyButton(palette, t("book.close"), key_name(keys_resume))
        self.close_button.clicked.connect(self.closed)
        self.canvas = CardCanvas(palette, images, background=palette.stage)
        self.canvas.clicked.connect(lambda key: self.view_chosen.emit(key[1]))
        self.canvas.resized.connect(self._layout_cards)

        row = QHBoxLayout()
        row.setContentsMargins(14, 9, 14, 4)
        row.addWidget(self.title, 1)
        row.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(row)
        layout.addWidget(self.canvas, 1)
        self.setObjectName("bookGrid")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"QWidget#bookGrid {{ background: {palette.stage}; }}")

    @staticmethod
    def wanted(snapshot: BookSnapshot) -> ItemInfo | None:
        """Le sujet à montrer en grille : choisi, plusieurs vues, aucune en grand."""
        if (
            snapshot.open_piece is not None
            or snapshot.selected is None
            or snapshot.selected_view is not None
        ):
            return None
        info = find_item(snapshot, snapshot.selected)
        return info if info is not None and len(info.views) > 1 else None

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        self._snapshot = snapshot
        self._info = self.wanted(snapshot)
        if self._info is not None:
            label = item_label(self._info.item)
            self.title.setText(
                t("book.subject_views", subject=label, views=views_count(len(self._info.views)))
            )
        self._layout_cards()

    def _layout_cards(self) -> None:
        if self._snapshot is None or self._info is None:
            self.canvas.set_cards([], QSize())
            return
        paired, rows = view_slots(self._snapshot, self._info, is_open=False)
        # La place de la barre est toujours réservée : son apparition ne recompose rien.
        width = self.canvas.width() - SCROLL_BAR_PX
        gap, margin = 10, 14
        least = 220 if paired else 130
        columns = max(1, (width - 2 * margin + gap) // (least + gap))
        cell = (width - 2 * margin - gap * (columns - 1)) // columns
        card_width = (cell - 3) // 2 if paired else cell
        self._ratio = self._images.ratio
        ratio = self._ratio or 4 / 3
        height = tile_height(caption_metrics(self), card_width, min(max(ratio, 0.66), 1.4), "000")
        cards = []
        for index, group in enumerate(rows):
            x = margin + (index % columns) * (cell + gap)
            y = 4 + (index // columns) * (height + gap)
            for side, slot in enumerate(group):
                if slot is None:
                    continue
                rect = QRect(x + side * (card_width + 3), y, card_width, height)
                cards.append(view_card(self._snapshot, self._info.item, slot, rect))
        total = 4 + ((len(rows) + columns - 1) // columns) * (height + gap)
        self.canvas.set_cards(cards, QSize(width, total))

    def _on_image_ready(self, _name: str) -> None:
        # La forme des cases suit celle des vues, connue à la première vignette lue.
        if self._info is not None and self._images.ratio != self._ratio:
            self._layout_cards()


_BAND_CARD_WIDTH = 80


class PieceBand(QWidget):
    """Les vues de la pièce gardée ouverte, en bande sous le live view."""

    view_chosen = Signal(object)  # ViewRef

    def __init__(self, palette: Palette, images: BookImages, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._images = images
        self._snapshot: BookSnapshot | None = None
        self._ratio: float | None = None
        images.ready.connect(self._on_image_ready)
        self.canvas = CardCanvas(palette, images, horizontal=True)
        self.canvas.clicked.connect(lambda key: self.view_chosen.emit(key[1]))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 0)
        layout.addWidget(self.canvas)
        self.setObjectName("bookBand")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"QWidget#bookBand {{ background: {palette.border}; }}")
        self.hide()

    @staticmethod
    def wanted(snapshot: BookSnapshot) -> bool:
        piece = snapshot.open_piece
        return piece is not None and bool(
            piece.views or piece.bound or snapshot.open_side is not None
        )

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        self._snapshot = snapshot
        self.setVisible(self.wanted(snapshot))
        if not self.wanted(snapshot):
            self.canvas.set_cards([], QSize())
            return
        piece = snapshot.open_piece
        assert piece is not None
        paired, rows = view_slots(snapshot, piece, is_open=True)
        self._ratio = self._images.ratio
        ratio = self._ratio or 4 / 3
        metrics = caption_metrics(self)
        height = tile_height(metrics, _BAND_CARD_WIDTH, min(max(ratio, 0.66), 1.34), "000")
        self.setFixedHeight(height + 22)
        cards = []
        x = 10
        for group in rows:
            for side, slot in enumerate(group):
                if slot is not None:
                    left = x + side * (_BAND_CARD_WIDTH + 2)
                    rect = QRect(left, 4, _BAND_CARD_WIDTH, height)
                    cards.append(view_card(snapshot, piece.item, slot, rect))
            x += len(group) * (_BAND_CARD_WIDTH + 2) + (16 if paired else 4)
        self.canvas.set_cards(cards, QSize(x + 6, height + 4))
        self._follow()

    def _on_image_ready(self, _name: str) -> None:
        snapshot = self._snapshot
        if snapshot is not None and self._images.ratio != self._ratio and self.wanted(snapshot):
            self.set_snapshot(snapshot)

    def _follow(self) -> None:
        cards = self.canvas.cards
        target = next((card for card in cards if card.selected), None) or next(
            (card for card in cards if card.next), None
        )
        if target is not None:
            self.canvas.reveal(target.rect.adjusted(-10, 0, 10, 0))
        else:
            bar = self.canvas.horizontalScrollBar()
            bar.setValue(bar.maximum())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._snapshot is not None and self.wanted(self._snapshot):
            QTimer.singleShot(0, self, self._follow)


class OpenPieceBar(QFrame):
    """Bandeau permanent de la pièce gardée ouverte."""

    side_chosen = Signal(object)  # Side, ou None pour les vues simples
    live_requested = Signal()
    close_requested = Signal()

    def __init__(
        self,
        palette: Palette,
        keys_keep_open: str = "",
        keys_side: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._side_key = keys_side
        self._snapshot: BookSnapshot | None = None
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setStyleSheet(
            f"background: transparent; color: {palette.on_next}; font-size: 16px; font-weight: 600;"
        )
        self.side_buttons: dict[Side | None, KeyButton] = {}
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(5)
        row.addWidget(self.label, 1)
        for side, text in (
            (None, "book.open_simple"),
            (Side.LEFT, "book.left_pages"),
            (Side.RIGHT, "book.right_pages"),
        ):
            button = KeyButton(palette, t(text))
            button.clicked.connect(lambda _checked=False, s=side: self.side_chosen.emit(s))
            self.side_buttons[side] = button
            row.addWidget(button)
        row.addSpacing(6)
        self.live_button = KeyButton(palette, t("book.live_view"))
        self.live_button.clicked.connect(self.live_requested)
        self.close_button = KeyButton(palette, t("book.back_to_pages"), key_name(keys_keep_open))
        self.close_button.clicked.connect(self.close_requested)
        row.addWidget(self.live_button)
        row.addWidget(self.close_button)
        self.setObjectName("bookOpenBar")
        self.setStyleSheet(f"QFrame#bookOpenBar {{ background: {palette.next}; border: 0; }}")
        self.hide()

    def set_side_key(self, key: str) -> None:
        self._side_key = key
        if self._snapshot is not None:
            self.set_snapshot(self._snapshot)

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        self._snapshot = snapshot
        piece = snapshot.open_piece
        self.setVisible(piece is not None)
        if piece is None:
            return
        shown = shown_view(snapshot)
        code = piece_code(piece.item)
        if shown is None:
            self.label.setText(t("book.open_piece", piece=code))
        else:
            self.label.setText(t("book.open_piece_view", piece=code, view=shown.ref.number))
        self.live_button.setVisible(shown is not None)
        for side, button in self.side_buttons.items():
            # Une pièce reliée déjà photographiée ne redevient pas une suite de vues simples.
            enabled = side is not None or not (piece.bound and piece.views)
            button.set_state(enabled=enabled, armed=side == snapshot.open_side)
            # La touche passe à l'autre côté d'une pièce reliée : écrite sur celui-là.
            other = snapshot.open_side is not None and side not in (None, snapshot.open_side)
            button.set_key(self._side_key if other else "")


class ViewBar(QFrame):
    """Au-dessus de l'image quand une vue choisie y est affichée."""

    step_requested = Signal(int)  # -1 ou +1
    close_requested = Signal()

    def __init__(
        self,
        palette: Palette,
        keys_previous: str = "",
        keys_next: str = "",
        keys_resume: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.title = QLabel()
        self.title.setStyleSheet(
            f"background: transparent; color: {palette.text}; font-size: 16px; font-weight: 600;"
        )
        self.reason = QLabel()
        self.reason.setStyleSheet(f"background: transparent; color: {palette.next};")
        self.reason.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.previous_button = KeyButton(palette, t("book.previous_view"), key_name(keys_previous))
        self.next_button = KeyButton(palette, t("book.next_view"), key_name(keys_next))
        self.close_button = KeyButton(palette, t("book.close"), key_name(keys_resume))
        self.previous_button.clicked.connect(lambda: self.step_requested.emit(-1))
        self.next_button.clicked.connect(lambda: self.step_requested.emit(1))
        self.close_button.clicked.connect(self.close_requested)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(8)
        row.addWidget(self.title)
        row.addWidget(self.reason, 1)
        row.addWidget(self.previous_button)
        row.addWidget(self.next_button)
        row.addWidget(self.close_button)
        self.setObjectName("bookViewBar")
        self.setStyleSheet(f"QFrame#bookViewBar {{ background: {palette.panel}; border: 0; }}")
        self.hide()

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        view = shown_view(snapshot)
        visible = view is not None and snapshot.open_piece is None
        self.setVisible(visible)
        if not visible:
            return
        assert view is not None
        info = find_item(snapshot, view.ref.item)
        several = info is not None and len(info.views) > 1
        self.title.setText(view.name)
        if view.alert is None:
            self.reason.setText("")
        else:
            self.reason.setText(
                t("book.alert_reason", reason=view.alert) if view.alert else t("book.alert_badge")
            )
        self.previous_button.setVisible(several)
        self.next_button.setVisible(several)
        self.close_button.set_state(text=t("book.all_views" if several else "book.close"))


class ShootingEdit(QLineEdit):
    """Champ de saisie pendant la prise : vide, la touche de déclenchement photographie."""

    dismissed = Signal()
    shoot_pressed = Signal()
    always_shoots = False

    def __init__(self, shoot_key: str = "Space", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.shoot_key = shoot_key

    def _is_shoot(self, event: QKeyEvent) -> bool:
        sequence = QKeySequence(self.shoot_key)
        if sequence.isEmpty() or event.key() != sequence[0].key().value:
            return False
        # Une touche de déclenchement qui écrit une lettre reste une lettre ici.
        return event.key() == Qt.Key.Key_Space or not event.text().strip()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._is_shoot(event) and self.wants_shoot():
            event.accept()
            if not event.isAutoRepeat():
                self.shoot_pressed.emit()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.dismissed.emit()
            event.accept()
            return
        super().keyPressEvent(event)
        # Entrée valide le motif, sans remonter à l'écran qui en ferait autre chose.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()

    def wants_shoot(self) -> bool:
        return self.always_shoots or not self.text().strip()


class AlertNote(QFrame):
    """Motif d'alerte, facultatif et sans fenêtre : le reste de l'écran reste utilisable."""

    submitted = Signal(object, str)  # ViewRef, motif
    closed = Signal()
    shoot_requested = Signal()  # champ vide : la touche de déclenchement garde l'alerte

    def __init__(
        self, palette: Palette, parent: QWidget | None = None, *, shoot_key: str = "Space"
    ) -> None:
        super().__init__(parent)
        self.view: ViewRef | None = None
        self.label = QLabel()
        self.label.setStyleSheet(f"background: transparent; color: {palette.text};")
        self.edit = ShootingEdit(shoot_key)
        self.edit.setPlaceholderText(t("book.alert_placeholder"))
        self.edit.setStyleSheet(
            f"background: {palette.background}; color: {palette.text};"
            f" border: 1px solid {palette.button_border}; border-radius: 5px; padding: 5px;"
        )
        self.edit.returnPressed.connect(self.commit)
        self.edit.dismissed.connect(self.dismiss)
        self.edit.shoot_pressed.connect(self._shoot)
        # Visible dès qu'un motif est tapé : la touche de déclenchement écrit alors.
        self.hint = QLabel(t("book.alert_resume_hint", key=t("book.key.enter")))
        self.hint.setStyleSheet(
            f"background: transparent; color: {palette.next}; font-weight: 600;"
        )
        self.hint.hide()
        self.edit.textChanged.connect(lambda text: self.hint.setVisible(bool(text.strip())))
        self.ok_button = KeyButton(palette, t("book.alert_ok"), t("book.key.enter"))
        self.ok_button.clicked.connect(self.commit)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(8)
        row.addWidget(self.label)
        row.addWidget(self.edit, 1)
        row.addWidget(self.hint)
        row.addWidget(self.ok_button)
        self.setObjectName("bookAlertNote")
        self.setStyleSheet(
            f"QFrame#bookAlertNote {{ background: {palette.panel};"
            f" border: 1px solid {palette.next}; border-radius: 6px; }}"
        )
        self.hide()

    def open(self, view: ViewRef, name: str) -> None:
        self.commit()  # un motif déjà tapé n'est pas perdu
        self.view = view
        self.label.setText(t("book.alert_on", name=name))
        self.edit.clear()
        self.show()
        self.edit.setFocus()

    def set_shoot_key(self, key: str) -> None:
        self.edit.shoot_key = key

    def _shoot(self) -> None:
        self.commit()
        self.shoot_requested.emit()

    def field_focused(self) -> bool:
        """Vrai pendant la saisie : les touches sont alors du texte, pas des raccourcis."""
        return self.edit.hasFocus()

    def commit(self) -> None:
        view, text = self.view, self.edit.text().strip()
        if view is None:
            return
        self.dismiss()
        if text:
            self.submitted.emit(view, text)

    def dismiss(self) -> None:
        if self.view is None:
            return
        self.view = None
        self.edit.clear()
        self.edit.clearFocus()
        self.hide()
        self.closed.emit()

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        """Referme la saisie si l'alerte a été retirée entre-temps."""
        if self.view is None:
            return
        found = find_view(snapshot, self.view)
        if found is not None and found.alert is None:
            self.dismiss()
