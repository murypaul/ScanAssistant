"""Check frames: every square frame of a `master` campaign, seen and corrected.

A grid shows each image whole with its frame, the doubtful ones first; an image
opened large takes a move or a resize of the square. Images are read and files
redone in background threads, one correction after the other, so the operator
goes on to the next image meanwhile. The rules are in `core.frame_check`.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.frame_check import (
    ENLARGED,
    FAILED,
    INTERRUPTED,
    SIZES,
    Correction,
    CorrectionResult,
    FrameRecord,
    Square,
    apply_corrections,
    automatic_square,
    confirm_frame,
    file_stamp,
    frame_doubts,
    load_records,
    plan_corrections,
)
from scanassistant.core.queue import ExportRunner
from scanassistant.core.session import CaptureSession
from scanassistant.core.square_frame import clamp_square
from scanassistant.gui.recenter_worker import KeptWorker
from scanassistant.gui.screens.capture import (
    _canonical_frame_from_display,
    _frame_after_rotation,
    _rotate_delta_to_canonical,
)
from scanassistant.gui.shortcuts import CAPTURE, matches, merge_with_defaults
from scanassistant.gui.widgets.preview_area import PreviewArea, draw_frame_overlay
from scanassistant.gui.widgets.thumbnail_grid import make_thumbnail_grid
from scanassistant.i18n import display_key, t
from scanassistant.imaging.coin_detect import CoinDetection, detect_coin_in_preview
from scanassistant.imaging.framing import RELIABLE, ConfidenceComponents, FrameResult
from scanassistant.imaging.preview import extract_preview
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.techlog import get_logger
from scanassistant.utils.cv_threads import default_threads

_THUMB_PIXELS = 420  # long edge of the thumbnail kept in memory
_EDIT_PIXELS = 2400  # long edge of the image opened large
_EDIT_CACHE = 3
_LOAD_THREADS = 4  # images read at once for the grid
_RETRY_MS = 500  # between two tries to start on files something else is writing
_ICON_SIZE = 280
_GRID_CELL = QSize(_ICON_SIZE + 24, 250)
_NAME_ROLE = Qt.ItemDataRole.UserRole
_REVIEW = "review"  # frame colour of a doubtful image
_NO_COMPONENTS = ConfidenceComponents(c_fill=1, c_rect=1, c_size=1, c_border=1, c_solidity=1)


@dataclass(frozen=True)
class _Image:
    pixels: np.ndarray  # shrunk, not rotated
    detection: CoinDetection
    size: tuple[int, int]  # developed image, reference pixels


class _LoadWorker(KeptWorker):
    """Reads previews and looks for the coin, a few images at a time, delivered in order."""

    loaded = Signal(str, object)  # name, _Image
    unreadable = Signal(str, str)

    def __init__(
        self,
        jobs: list[tuple[str, Path]],
        decoder: RawDecoder,
        long_edge: int,
        *,
        threads: int = 1,
        found: _Image | None = None,
    ) -> None:
        super().__init__()
        self._jobs = jobs
        self._decoder = decoder
        self._long_edge = long_edge
        self._threads = threads
        # Coin already looked for on this very image (a single job): the image
        # is then only read to be shown, which is much faster.
        self._found = found

    def run(self) -> None:
        jobs = deque(self._jobs)
        running: deque[tuple[str, Future[_Image]]] = deque()
        # Leaving the block waits for the images being read: no thread is left behind.
        with ThreadPoolExecutor(self._threads, thread_name_prefix="check-frames") as pool:
            while not self._cancelled.is_set():
                while jobs and len(running) < self._threads:
                    name, path = jobs.popleft()
                    running.append((name, pool.submit(self._read, path)))
                if not running:
                    return
                name, future = running.popleft()
                try:
                    image = future.result()
                except Exception as exc:  # unreadable RAW: the others still load
                    get_logger().exception("frame check: reading %s failed", name)
                    self.unreadable.emit(name, str(exc))
                    continue
                self.loaded.emit(name, image)

    def _read(self, path: Path) -> _Image:
        found = self._found
        if found is None:  # the coin is measured on the whole image
            preview = extract_preview(path, self._decoder)
            detection, size = detect_coin_in_preview(preview)
        else:
            preview = extract_preview(path, self._decoder, display_long_edge=self._long_edge)
            detection, size = found.detection, found.size
        return _Image(_shrink(preview.pixels, self._long_edge), detection, size)


class _ApplyWorker(KeptWorker):
    done = Signal(object)  # list[CorrectionResult]

    def __init__(
        self, session: CaptureSession, runner: ExportRunner, corrections: list[Correction]
    ) -> None:
        super().__init__()
        self._session = session
        self._runner = runner
        self._corrections = corrections

    def run(self) -> None:
        # Not cut short on a quit: the faces of a number are redone together.
        try:
            results = apply_corrections(self._session, self._runner, self._corrections)
        except Exception as exc:
            get_logger().exception("frame check: correction failed")
            results = [CorrectionResult(c.name, c.square, str(exc)) for c in self._corrections]
        self.done.emit(results)


class CheckFramesScreen(QWidget):
    closed = Signal()

    def __init__(self, shortcuts: dict[str, dict[str, str]] | None = None) -> None:
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._shortcuts = merge_with_defaults(shortcuts or {})
        self._session: CaptureSession | None = None
        self._runner: ExportRunner | None = None
        self._decoder: RawDecoder | None = None
        self._records: dict[str, FrameRecord] = {}
        self._squares: dict[str, Square] = {}  # as wanted, pending corrections included
        self._items: dict[str, QListWidgetItem] = {}
        self._first: set[str] = set()  # doubtful, listed at the head of the grid
        self._failed: set[str] = set()
        self._pending: dict[str, int] = {}
        self._jobs: deque[list[Correction]] = deque()
        # Set by the main window: why no file may be written now, `""` when one may.
        self.write_refusal: Callable[[], str] = lambda: ""
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(_RETRY_MS)
        self._retry.timeout.connect(self._start_next)
        self._waiting = ""  # the refusal on screen
        self._applier: _ApplyWorker | None = None
        self._loader: _LoadWorker | None = None
        # Large images being read: the one open, then its neighbours.
        self._preview_loaders: dict[str, _LoadWorker] = {}
        self._thumbs: dict[tuple[Path, int, int], _Image] = {}  # kept between two openings
        self._cache_keys: dict[str, tuple[Path, int, int] | None] = {}
        self._images: dict[str, _Image] = {}
        self._previews: OrderedDict[str, _Image] = OrderedDict()
        self._editing: str | None = None
        self._edit_square: Square | None = None
        self._shown: str | None = None  # image the large view holds
        self._sequence: list[str] = []
        self._loaded_count = 0
        self._to_load = 0
        self._message = ""

        self._pages = QStackedWidget()
        self._pages.addWidget(self._build_grid_page())
        self._pages.addWidget(self._build_edit_page())
        self.status_label = QLabel()
        self.status_label.setProperty("role", "secondary")
        self.status_label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self._pages, 1)
        layout.addWidget(self.status_label)

    def _build_grid_page(self) -> QWidget:
        page = QWidget()
        title = QLabel(t("check_frames.title"))
        self.to_check_button = QRadioButton()
        self.all_button = QRadioButton()
        filters = QButtonGroup(self)
        row = QHBoxLayout()
        row.addWidget(title)
        row.addSpacing(24)
        for button in (self.to_check_button, self.all_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            filters.addButton(button)
            row.addWidget(button)
        row.addStretch(1)
        self.to_check_button.setChecked(True)
        self.to_check_button.toggled.connect(lambda _checked: self._apply_filter())

        self.grid = make_thumbnail_grid(_ICON_SIZE, _GRID_CELL)
        self.grid.itemActivated.connect(self._on_item_activated)
        self.empty_label = QLabel()
        self.empty_label.setProperty("role", "secondary")
        layout = QVBoxLayout(page)
        layout.addLayout(row)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.grid, 1)
        return page

    def _build_edit_page(self) -> QWidget:
        page = QWidget()
        self.name_label = QLabel()
        self.note_label = QLabel()
        self.note_label.setProperty("role", "warning")
        keys = QLabel(t("check_frames.keys"))
        keys.setProperty("role", "secondary")
        header = QHBoxLayout()
        header.addWidget(self.name_label)
        header.addSpacing(16)
        header.addWidget(self.note_label)
        header.addStretch(1)
        header.addWidget(keys)

        self.preview_area = PreviewArea()
        self.preview_area.set_square_frame(True)
        self.preview_area.frame_dragged.connect(self._on_frame_dragged)
        self.preview_area.frame_drag_finished.connect(self._update_edit_view)

        self.previous_button = QPushButton(t("check_frames.previous_button"))
        self.next_button = QPushButton(t("check_frames.next_button"))
        self.center_button = QPushButton()
        self.undo_button = QPushButton(t("check_frames.undo_button"))
        self.confirm_button = QPushButton(t("check_frames.confirm_button"))
        self.grid_button = QPushButton(t("check_frames.grid_button"))
        self.previous_button.clicked.connect(lambda: self._step(-1))
        self.next_button.clicked.connect(lambda: self._step(1))
        self.center_button.clicked.connect(self.center_on_coin)
        self.undo_button.clicked.connect(self.undo_changes)
        self.confirm_button.clicked.connect(self.confirm_current)
        self.grid_button.clicked.connect(self.show_grid)
        buttons = QHBoxLayout()
        buttons.addWidget(self.previous_button)
        buttons.addWidget(self.next_button)
        buttons.addSpacing(24)
        buttons.addWidget(self.center_button)
        buttons.addWidget(self.undo_button)
        buttons.addWidget(self.confirm_button)
        buttons.addStretch(1)
        buttons.addWidget(self.grid_button)
        for button in (
            self.previous_button,
            self.next_button,
            self.center_button,
            self.undo_button,
            self.confirm_button,
            self.grid_button,
        ):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the keys stay with the screen
        self._label_center_button()

        layout = QVBoxLayout(page)
        layout.addLayout(header)
        layout.addWidget(self.preview_area, 1)
        layout.addLayout(buttons)
        return page

    def set_shortcuts(self, shortcuts: dict[str, dict[str, str]]) -> None:
        self._shortcuts = merge_with_defaults(shortcuts)
        self._label_center_button()

    def _label_center_button(self) -> None:
        key = self._shortcuts[CAPTURE]["recompute_frame"]
        text = t("check_frames.center_button", shortcut=display_key(key))
        self.center_button.setText(text if key else text.partition(" (")[0])

    # --- loading -------------------------------------------------------------

    def load(self, session: CaptureSession, runner: ExportRunner, decoder: RawDecoder) -> None:
        """Shows the campaign's frames. While files are still being redone, the
        screen keeps what it holds instead of reading the frames again."""
        if not (self.is_regenerating() and session is self._session):
            self.stop_loading()
            self._session, self._runner, self._decoder = session, runner, decoder
            records = load_records(session)
            self._records = {record.name: record for record in records}
            self._squares = {r.name: r.square for r in records if r.square is not None}
            self._failed.clear()
            self._pending.clear()
            self._images.clear()
            self._previews.clear()
            self._message = ""
            self._fill_grid()
        self._editing = self._shown = None
        self._pages.setCurrentIndex(0)
        self.to_check_button.setChecked(True)
        self._apply_filter()
        self._start_loading()
        self.grid.setFocus()

    def _fill_grid(self) -> None:
        self._first = {name for name in self._records if self._doubts(name)}
        ordered = sorted(self._records, key=lambda name: name not in self._first)
        self.grid.clear()
        self._items = {}
        placeholder = QPixmap(_ICON_SIZE, _ICON_SIZE * 2 // 3)
        placeholder.fill(Qt.GlobalColor.black)
        for name in ordered:
            item = QListWidgetItem(QIcon(placeholder), name)
            item.setData(_NAME_ROLE, name)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.grid.addItem(item)
            self._items[name] = item
            self._refresh_item(name)

    def _start_loading(self) -> None:
        jobs = []
        for name, record in self._records.items():
            if name in self._images or record.context is None:
                continue
            key = self._cache_keys[name] = _cache_key(record.context.raw_path)
            cached = self._thumbs.get(key) if key is not None else None
            if cached is not None:
                self._on_loaded(name, cached)
            else:
                jobs.append((name, record.context.raw_path))
        self._loaded_count, self._to_load = 0, len(jobs)
        if jobs and self._decoder is not None:
            threads = min(_LOAD_THREADS, default_threads())
            loader = _LoadWorker(jobs, self._decoder, _THUMB_PIXELS, threads=threads)
            loader.loaded.connect(lambda n, image, w=loader: self._on_thumbnail(w, n, image))
            loader.unreadable.connect(lambda n, _e, w=loader: self._on_thumbnail(w, n, None))
            self._loader = loader
            loader.start()
        self._update_status()

    def _on_thumbnail(self, loader: _LoadWorker, name: str, image: _Image | None) -> None:
        if loader is not self._loader:
            return  # a run of an earlier opening
        self._loaded_count += 1
        if image is not None:
            self._on_loaded(name, image)
        self._update_status()

    def _on_loaded(self, name: str, image: _Image) -> None:
        record = self._records.get(name)
        if record is None or record.context is None:
            return
        if (key := self._cache_keys.get(name)) is not None:
            self._thumbs[key] = image
        self._images[name] = image
        if name not in self._first and self._doubts(name):
            self._move_to_first(name)
        self._refresh_item(name)
        self._apply_filter()

    def _move_to_first(self, name: str) -> None:
        """Puts a newly doubtful image after the ones listed before it in the inventory."""
        order = list(self._records)
        position = sum(1 for other in self._first if order.index(other) < order.index(name))
        current = self.grid.currentItem()
        item = self.grid.takeItem(self.grid.row(self._items[name]))
        self.grid.insertItem(position, item)
        self._first.add(name)
        if current is not None:
            self.grid.setCurrentItem(current)

    def stop_loading(self) -> None:
        for worker in (self._loader, *self._preview_loaders.values()):
            if worker is not None:
                worker.cancel()
        self._loader = None
        self._preview_loaders.clear()

    # --- grid ----------------------------------------------------------------

    def _doubts(self, name: str) -> list[str]:
        record = self._records[name]
        if record.problem:
            return [record.problem]
        doubts = []
        if name in self._failed:
            doubts.append(FAILED)
        elif record.interrupted:
            doubts.append(INTERRUPTED)
        if record.confirmed:
            return doubts  # the operator looked at it: only unwritten files remain
        if record.enlarged:
            doubts.append(ENLARGED)
        image = self._images.get(name)
        if image is not None and not record.chart:
            doubts += frame_doubts(
                self._squares.get(name),
                image.detection,
                image.size,
                corrected=record.corrected,
                margin_pct=self._margin_pct(),
            )
        square = self._squares.get(name)
        if square is not None and any(
            self._squares.get(other.name, square)[2] != square[2]
            for other in self._records.values()
            if other.number == record.number
        ):
            doubts.append(SIZES)
        return doubts

    def _margin_pct(self) -> float:
        return self._session.campaign.master.coin_margin_pct

    def _status_text(self, name: str) -> str:
        if self._pending.get(name):
            return t("check_frames.pending")
        doubts = self._doubts(name)
        if doubts:
            return ", ".join(t(f"check_frames.doubt.{code}") for code in doubts)
        record = self._records[name]
        if record.corrected:
            return t("check_frames.corrected")
        return t("check_frames.confirmed") if record.confirmed else ""

    def _refresh_item(self, name: str) -> None:
        item = self._items.get(name)
        if item is None:
            return
        item.setText(f"{name}\n{self._status_text(name)}")
        image = self._images.get(name)
        if image is not None:
            item.setIcon(QIcon(self._thumbnail(name, image)))

    def _thumbnail(self, name: str, image: _Image) -> QPixmap:
        rotation = self._rotation(name)
        pixels = np.ascontiguousarray(np.rot90(image.pixels, k=-(rotation // 90) % 4))
        pixmap = _to_pixmap(pixels)
        square = self._squares.get(name)
        if square is None:
            return pixmap
        level = _REVIEW if self._doubts(name) else RELIABLE
        return draw_frame_overlay(pixmap, _display_frame(square, image, rotation, level))

    def _rotation(self, name: str) -> int:
        context = self._records[name].context
        return context.rotation_deg if context is not None else 0

    def _apply_filter(self) -> None:
        to_check = [name for name in self._records if self._doubts(name)]
        self.to_check_button.setText(t("check_frames.filter_to_check", count=len(to_check)))
        self.all_button.setText(t("check_frames.filter_all", count=len(self._records)))
        only_doubtful = self.to_check_button.isChecked()
        kept = set(to_check)
        for name, item in self._items.items():
            item.setHidden(only_doubtful and name not in kept)
        visible = self._visible_names()
        current = self.grid.currentItem()
        if visible and (current is None or current.isHidden()):
            self.grid.setCurrentItem(self._items[visible[0]])
        if not self._records:
            text = t("check_frames.empty")
        elif not visible and self._loaded_count >= self._to_load:
            text = t("check_frames.nothing_to_check")
        else:
            text = ""
        self.empty_label.setText(text)
        self.empty_label.setVisible(bool(text))

    def _visible_names(self) -> list[str]:
        items = (self.grid.item(row) for row in range(self.grid.count()))
        return [item.data(_NAME_ROLE) for item in items if not item.isHidden()]

    def _update_status(self) -> None:
        parts = []
        if self._loaded_count < self._to_load:
            parts.append(t("check_frames.reading", done=self._loaded_count, total=self._to_load))
        left = self.pending_count()
        if left:
            parts.append(t("check_frames.regenerating", count=left))
        if self._failed:
            parts.append(
                t("check_frames.regenerate_failed", names=", ".join(sorted(self._failed)[:5]))
            )
        if self._message:
            parts.append(self._message)
        if self._pages.currentIndex() == 0:
            parts.append(t("check_frames.hint"))
        self.status_label.setText(" ".join(parts))

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        self._sequence = self._visible_names()
        self.open_image(item.data(_NAME_ROLE))

    # --- one image, large ----------------------------------------------------

    def open_image(self, name: str) -> None:
        record = self._records.get(name)
        if record is None:
            return
        if record.context is None:
            reason = t(f"check_frames.doubt.{record.problem}")
            self._message = t("check_frames.not_editable", reason=reason)
            self._update_status()
            return
        if name not in self._sequence:
            self._sequence = self._visible_names() or [name]
        self._message = ""
        self._editing, self._edit_square, self._shown = name, self._squares[name], None
        self._pages.setCurrentIndex(1)
        self.setFocus()
        if name in self._previews:
            self._previews.move_to_end(name)
            self._update_edit_view()
            self._read_neighbours()
        else:
            self.preview_area.show_message(t("check_frames.loading", name=name))
            self._update_edit_labels()
            self._read_preview(name)
        self._update_status()

    def _read_preview(self, name: str) -> None:
        """Reads the large image of `name` in the background, unless it is there
        or on its way."""
        record = self._records.get(name)
        if record is None or record.context is None or self._decoder is None:
            return
        if name in self._previews or name in self._preview_loaders:
            return
        loader = _LoadWorker(
            [(name, record.context.raw_path)],
            self._decoder,
            _EDIT_PIXELS,
            found=self._images.get(name),
        )
        loader.loaded.connect(lambda n, image, w=loader: self._on_preview(w, n, image))
        loader.unreadable.connect(lambda n, e, w=loader: self._on_preview_failed(w, n, e))
        self._preview_loaders[name] = loader
        loader.start()

    def _read_neighbours(self) -> None:
        """Reads the next and the previous image ahead of the operator."""
        name = self._editing
        if name is None or name not in self._sequence:
            return
        index = self._sequence.index(name)
        for other in (index + 1, index - 1):
            if 0 <= other < len(self._sequence):
                self._read_preview(self._sequence[other])

    def _on_preview(self, loader: _LoadWorker, name: str, image: _Image) -> None:
        if self._preview_loaders.get(name) is not loader:
            return  # a run of an earlier opening
        del self._preview_loaders[name]
        self._previews[name] = image
        if self._editing in self._previews:  # the one on screen is the last to go
            self._previews.move_to_end(self._editing)
        while len(self._previews) > _EDIT_CACHE:
            self._previews.popitem(last=False)
        if name == self._editing and self._shown != name:
            self._update_edit_view()
            self._read_neighbours()

    def _on_preview_failed(self, loader: _LoadWorker, name: str, error: str) -> None:
        if self._preview_loaders.get(name) is not loader:
            return
        del self._preview_loaders[name]
        if name == self._editing:
            self.preview_area.show_message(t("check_frames.unreadable", error=error))
            self._read_neighbours()

    def is_ready(self) -> bool:
        """True when the large view shows its image and takes corrections."""
        return self._editing is not None and self._editing in self._previews

    def _update_edit_view(self) -> None:
        name, square = self._editing, self._edit_square
        if name is None or square is None or name not in self._previews:
            return
        image, rotation = self._previews[name], self._rotation(name)
        if self._shown != name:
            turned = np.ascontiguousarray(np.rot90(image.pixels, k=-(rotation // 90) % 4))
            self.preview_area.show_image(turned)
            self._shown = name
        changed = square != self._squares[name]
        level = _REVIEW if not changed and self._doubts(name) else RELIABLE
        self.preview_area.set_frame_overlay(_display_frame(square, image, rotation, level))
        self._update_edit_labels()

    def _update_edit_labels(self) -> None:
        name = self._editing
        if name is None:
            return
        position = self._sequence.index(name) + 1 if name in self._sequence else 1
        title = t(
            "check_frames.position", name=name, index=position, total=max(1, len(self._sequence))
        )
        self.name_label.setText(title)
        changed = self._edit_square != self._squares.get(name)
        note = t("check_frames.changed") if changed else self._status_text(name)
        self.note_label.setText(self._message or note)
        self.undo_button.setEnabled(changed)
        self.confirm_button.setEnabled(self.is_ready() and (changed or self._confirmable(name)))
        self.center_button.setEnabled(self.is_ready() and not self._records[name].chart)
        self.previous_button.setEnabled(position > 1)
        self.next_button.setEnabled(position < len(self._sequence))

    def show_grid(self) -> None:
        name = self._editing
        if name is None:
            return
        self._commit()
        self._editing = self._shown = None
        self._message = ""
        self._pages.setCurrentIndex(0)
        self._apply_filter()
        item = self._items.get(name)
        if item is not None and not item.isHidden():
            self.grid.setCurrentItem(item)
            self.grid.scrollToItem(item)
        self.grid.setFocus()
        self._update_status()

    def _step(self, delta: int) -> None:
        name = self._editing
        if name is None or name not in self._sequence:
            return
        self._commit()
        index = max(0, min(len(self._sequence) - 1, self._sequence.index(name) + delta))
        self.open_image(self._sequence[index])

    # --- corrections ---------------------------------------------------------

    def _set_edit_square(self, square: Square) -> None:
        self._edit_square = square
        self._message = ""

    def _on_frame_dragged(self, frame: FrameResult) -> None:
        name = self._editing
        if not self.is_ready() or name is None or self._edit_square is None:
            return
        image = self._previews[name]
        scale = image.pixels.shape[1] / image.size[0]
        frame = _canonical_frame_from_display(
            frame, self._rotation(name), image.pixels.shape[0], image.pixels.shape[1]
        )
        side = frame.width / scale
        # A move keeps the side to the pixel: a change of side spreads to the other faces.
        if abs(side - self._edit_square[2]) < 1.5 / scale:
            side = self._edit_square[2]
        self._set_edit_square(clamp_square(frame.x / scale, frame.y / scale, side, image.size))
        self._update_edit_labels()

    def nudge(self, dx: int, dy: int, *, large: bool = False) -> None:
        """Moves the frame one screen step (ten with `large`) as seen on screen."""
        if not self.is_ready() or self._edit_square is None:
            return
        name = self._editing
        image = self._previews[name]
        step = max(1, round(image.size[0] / image.pixels.shape[1])) * (10 if large else 1)
        dx, dy = _rotate_delta_to_canonical(dx * step, dy * step, self._rotation(name))
        x, y, side = self._edit_square
        self._set_edit_square(clamp_square(x + dx, y + dy, side, image.size))
        self._update_edit_view()

    def resize_frame(self, factor: float) -> None:
        if not self.is_ready() or self._edit_square is None:
            return
        size = self._previews[self._editing].size
        x, y, side = self._edit_square
        new_side = round(side * factor)
        if new_side == side:
            new_side += 1 if factor > 1 else -1
        cx, cy = x + side / 2, y + side / 2
        self._set_edit_square(clamp_square(cx - new_side / 2, cy - new_side / 2, new_side, size))
        self._update_edit_view()

    def center_on_coin(self) -> None:
        name = self._editing
        if not self.is_ready() or name is None or self._session is None:
            return
        record, image = self._records[name], self._previews[name]
        if record.chart:
            return
        if not image.detection.confident:
            self._message = t("check_frames.coin_not_found")
            self._update_edit_labels()
            return
        others = [
            loaded.detection
            for other, loaded in self._images.items()
            if other != name
            and self._records[other].number == record.number
            and loaded.detection.confident
        ]
        margin = self._session.campaign.master.coin_margin_pct
        chosen = [
            self._squares[other.name][2]
            for other in self._records.values()
            if other.number == record.number
            and other.name != name
            and other.corrected
            and other.name in self._squares
        ]
        self._set_edit_square(
            automatic_square(
                image.detection,
                others,
                image.size,
                margin,
                chosen_side=max(chosen) if chosen else None,
            )
        )
        self._update_edit_view()

    def _confirmable(self, name: str) -> bool:
        """Doubtful for its frame only: files still to redo cannot be waved through."""
        doubts = self._doubts(name)
        return (
            bool(doubts)
            and not self._pending.get(name)
            and FAILED not in doubts
            and INTERRUPTED not in doubts
        )

    def confirm_current(self) -> None:
        """ "Frame is right": the image leaves the ones to check, nothing is rewritten,
        and the next one is shown. A frame just changed is applied as on leaving."""
        name = self._editing
        if not self.is_ready() or name is None or self._session is None:
            return
        if self._edit_square == self._squares[name]:
            if not self._confirmable(name):
                return
            error = confirm_frame(self._session, name, self._records[name].context.raw_path)
            if error:
                self._message = t("check_frames.confirm_failed", error=error)
                self._update_edit_labels()
                return
            record = self._records[name]
            record.confirmed, record.enlarged = True, False
            self._refresh_item(name)
            self._apply_filter()
        if name in self._sequence and self._sequence.index(name) + 1 < len(self._sequence):
            self._step(1)
        else:
            self.show_grid()

    def undo_changes(self) -> None:
        if self._editing is None:
            return
        self._set_edit_square(self._squares[self._editing])
        self._update_edit_view()

    def _commit(self) -> None:
        """Queues the files to redo for the image open large, when its frame changed
        (or its files were left unfinished)."""
        name = self._editing
        if not self.is_ready() or name is None or self._edit_square is None:
            return
        record = self._records[name]
        changed = self._edit_square != self._squares[name]
        if not (changed or name in self._failed or record.interrupted):
            return
        sizes = {other: image.size for other, image in self._images.items()}
        sizes[name] = self._previews[name].size
        plan = plan_corrections(
            list(self._records.values()),
            self._squares,
            name,
            self._edit_square,
            sizes,
            mark=changed or record.corrected,
            coins=self._coins(name),
        )
        for correction in plan:
            other = self._records[correction.name]
            if correction.square != self._squares.get(correction.name):
                other.confirmed, other.enlarged = False, correction.coin_fit
            self._squares[correction.name] = correction.square
            other.corrected, other.interrupted = correction.mark, False
            self._failed.discard(correction.name)
            self._pending[correction.name] = self._pending.get(correction.name, 0) + 1
        self._jobs.append(plan)
        self._start_next()
        for correction in plan:
            self._refresh_item(correction.name)

    def _coins(self, name: str) -> dict[str, CoinDetection]:
        """The coins found so far; the one of the image open large, from its view."""
        coins = {other: image.detection for other, image in self._images.items()}
        coins[name] = self._previews[name].detection
        return coins

    def _start_next(self) -> None:
        if self._applier is not None or not self._jobs:
            return
        if reason := self.write_refusal():
            # Kept queued, tried again: two writers never share the files.
            self._message = self._waiting = reason
            self._retry.start()
            self._update_status()
            return
        if self._waiting and self._message == self._waiting:
            self._message = ""
        self._waiting = ""
        assert self._session is not None and self._runner is not None
        applier = _ApplyWorker(self._session, self._runner, self._jobs.popleft())
        applier.done.connect(self._on_applied)
        applier.finished.connect(self._on_applier_finished)
        self._applier = applier
        applier.start()

    def _on_applied(self, results: list[CorrectionResult]) -> None:
        for result in results:
            left = self._pending.get(result.name, 0) - 1
            if left > 0:
                self._pending[result.name] = left
            else:
                self._pending.pop(result.name, None)
            if result.error:
                self._failed.add(result.name)
            else:
                self._failed.discard(result.name)
        for result in results:
            self._refresh_item(result.name)
        self._apply_filter()
        self._update_edit_labels()

    def _on_applier_finished(self) -> None:
        self._applier = None
        self._start_next()
        self._update_status()

    def is_regenerating(self) -> bool:
        """True while files are being redone: nothing else may rewrite them meanwhile."""
        return self._applier is not None or bool(self._jobs)

    def pending_count(self) -> int:
        return sum(1 for count in self._pending.values() if count)

    def flush(self) -> None:
        """Queues what the operator changed and has not left yet (quitting, leaving)."""
        self._commit()

    def drop_pending(self) -> None:
        """Gives up the corrections not started; the one under way is finished."""
        self._jobs.clear()

    def leave(self) -> None:
        self.flush()
        self.stop_loading()
        self._editing = self._shown = None
        self._pages.setCurrentIndex(0)
        self.closed.emit()

    # --- keys ----------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if self._pages.currentIndex() == 0:
            if key == Qt.Key.Key_Escape:
                self.leave()
                return
            super().keyPressEvent(event)
            return
        modifiers = event.modifiers()
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        arrows = {
            Qt.Key.Key_Left: (-1, 0),
            Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1),
            Qt.Key.Key_Down: (0, 1),
        }
        if key == Qt.Key.Key_Escape:
            self.show_grid()
        elif modifiers == Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_Z:
            self.undo_changes()
        elif key in arrows:
            self.nudge(*arrows[key], large=shift)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.resize_frame(1.05 if shift else 1.01)
        elif key == Qt.Key.Key_Minus:
            self.resize_frame(0.95 if shift else 0.99)
        elif key in (Qt.Key.Key_PageDown, Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Not past an image not yet on screen: a second press must not skip it.
            if self.is_ready():
                self._step(1)
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_Backspace):
            self._step(-1)
        elif matches(event, self._shortcuts[CAPTURE]["recompute_frame"]):
            self.center_on_coin()
        elif key == Qt.Key.Key_O:
            self.confirm_current()
        else:
            super().keyPressEvent(event)


def _cache_key(raw_path: Path) -> tuple[Path, int, int] | None:
    """A photo taken again under the same name must not show the old one."""
    stamp = file_stamp(raw_path)
    return None if stamp is None else (raw_path, *stamp)


def _shrink(pixels: np.ndarray, long_edge: int) -> np.ndarray:
    ratio = long_edge / max(pixels.shape[:2])
    if ratio >= 1.0:
        return np.ascontiguousarray(pixels)
    return cv2.resize(pixels, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)


def _to_pixmap(pixels: np.ndarray) -> QPixmap:
    height, width = pixels.shape[:2]
    image = QImage(pixels.tobytes(), width, height, width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(image)


def _display_frame(square: Square, image: _Image, rotation: int, level: str) -> FrameResult:
    """The square in the pixels of the shown image, turned as the image is."""
    scale = image.pixels.shape[1] / image.size[0]
    x, y, side = square
    frame = FrameResult(
        x=x * scale,
        y=y * scale,
        width=side * scale,
        height=side * scale,
        angle_deg=0.0,
        confidence=1.0,
        level=level,
        components=_NO_COMPONENTS,
    )
    if rotation % 360 == 0:
        return frame
    return _frame_after_rotation(frame, rotation, image.pixels.shape[0], image.pixels.shape[1])
