"""Preview extraction + frame detection off the main thread.

`imaging.preview.extract_preview()` (disk I/O, JPEG decoding) and
`imaging.framing.detect_frame()` (OpenCV) both touch disk or burn CPU:
calling them from the Qt thread would violate the "never blocked > 100 ms"
budget. `PreviewWorker` runs them one after the other in a dedicated
`QThread` and delivers the result via signal. When a frame has to be
detected, the image is delivered first and the frame afterwards, since
detection takes far longer than reading the image. When asked, it then
measures the clipped highlights on the RAW mosaic and delivers that apart,
so the preview never waits for it.

Detections of images already left behind go on to the end, since their exports
need the frame: `DetectionSlots` bounds how many run at once.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from scanassistant.gui import kept_thread
from scanassistant.imaging.coin_detect import CoinDetection, detect_coin
from scanassistant.imaging.framing import FrameResult, budget_to_params, detect_frame
from scanassistant.imaging.preview import Preview, extract_preview
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.techlog import get_logger
from scanassistant.project.campaign import FramingConfig


@dataclass(frozen=True)
class PreviewResult:
    preview: Preview
    frame: FrameResult | None  # None if automatic framing is disabled (campaign.framing.enabled)
    # `master`: the coin, in the pixels of the reference image; `None` when not asked
    # (or when it failed: `coin_error` says why).
    coin: CoinDetection | None = None
    coin_error: str = ""


# A single detection is mostly one core: two side by side cost little, so the image at
# hand does not wait for the previous one; a burst beyond that queues up.
_DETECTIONS_AT_ONCE = 2
_SLOT_WAIT_S = 30.0


class DetectionSlots:
    """Au plus `size` détections à la fois, servies dans l'ordre des demandes."""

    def __init__(self, size: int = _DETECTIONS_AT_ONCE, max_wait_s: float = _SLOT_WAIT_S) -> None:
        self._size = size
        self._max_wait_s = max_wait_s
        self._changed = threading.Condition()
        self._waiting: deque[object] = deque()
        self._running = 0

    @contextmanager
    def turn(self, cancelled: threading.Event) -> Iterator[bool]:
        """Vrai quand la détection peut partir, faux si elle n'est plus voulue.

        Une détection qui ne finit pas ne retient pas les autres au-delà de l'attente
        maximale : elles partent alors quand même.
        """
        ticket = object()
        with self._changed:
            self._waiting.append(ticket)
            self._changed.wait_for(
                lambda: (
                    cancelled.is_set()
                    or (self._waiting[0] is ticket and self._running < self._size)
                ),
                timeout=self._max_wait_s,
            )
            self._waiting.remove(ticket)
            granted = not cancelled.is_set()
            if granted:
                self._running += 1
            self._changed.notify_all()
        try:
            yield granted
        finally:
            if granted:
                with self._changed:
                    self._running -= 1
                    self._changed.notify_all()

    def wake(self) -> None:
        """Fait revoir leur tour aux détections en attente."""
        with self._changed:
            self._changed.notify_all()


def wait_for_running_workers(timeout_ms: int) -> None:
    """Attend tous les workers d'aperçu encore actifs, sous une borne globale.

    Le worker courant d'un écran n'est pas le seul à tourner : un plus ancien, dont la
    détection est plus lente, ne vit que dans le registre.
    """
    kept_thread.wait_for(PreviewWorker, timeout_ms)


class PreviewWorker(kept_thread.KeptThread):
    # Detection can last several seconds and outlive the widget that started it (next
    # image, application closing): kept alive by the registry until it has finished.
    # `PreviewResult` without its frame, emitted only when a detection follows.
    preview_ready = Signal(object)
    succeeded = Signal(object)  # PreviewResult
    failed = Signal(str)
    # `HighlightStats`, or None when the file has no sensor mosaic to measure.
    highlights_measured = Signal(object)
    highlights_failed = Signal(str)

    def __init__(
        self,
        path: Path,
        decoder: RawDecoder,
        framing_config: FramingConfig,
        parent: QObject | None = None,
        *,
        skip_detection: bool = False,
        user_wb: list[float] | None = None,
        measure_highlights: bool = False,
        find_coin: bool = False,
        slots: DetectionSlots | None = None,
    ) -> None:
        super().__init__(parent)
        self._path = path
        self._decoder = decoder
        self._framing_config = framing_config
        # Reopening an already-finalized image for correction (history side
        # panel): its frame is already known (session history) and must not
        # be silently overwritten by a fresh, possibly different detection.
        self._skip_detection = skip_detection
        self._user_wb = user_wb
        self._measure_highlights = measure_highlights
        self._find_coin = find_coin
        # What `succeeded` carries, kept for a caller that cannot wait for the
        # event loop; `delivered` is set once it is there, or once it failed.
        self.result: PreviewResult | None = None
        self.delivered = threading.Event()
        self._slots = slots
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        """Skips a detection that has not started: nobody wants its frame."""
        self._cancelled.set()
        if self._slots is not None:
            self._slots.wake()

    @property
    def detects_frame(self) -> bool:
        return not self._skip_detection and self._framing_config.enabled

    def run(self) -> None:
        try:
            preview: Preview = extract_preview(self._path, self._decoder, user_wb=self._user_wb)
            frame = None
            if self.detects_frame:
                self.preview_ready.emit(PreviewResult(preview=preview, frame=None))
                slot = self._slots.turn(self._cancelled) if self._slots else nullcontext(True)
                with slot as wanted:
                    if not wanted:
                        self.delivered.set()
                        return
                    frame = self._detect_frame(preview)
        except Exception as exc:  # unreadable/corrupt RAW (E-05)
            self.delivered.set()
            self.failed.emit(str(exc))
            return
        coin, coin_error = self._detect_coin(preview) if self._find_coin else (None, "")
        self.result = PreviewResult(preview=preview, frame=frame, coin=coin, coin_error=coin_error)
        self.delivered.set()
        self.succeeded.emit(self.result)
        if self._measure_highlights:
            self._run_highlights()

    def _detect_coin(self, preview: Preview) -> tuple[CoinDetection | None, str]:
        """The coin, in reference pixels. A failure leaves the preview intact: it is
        journaled for the technical log and returned as text for the status line."""
        try:
            return detect_coin(preview.pixels).scaled(preview.scale_factor), ""
        except Exception as exc:
            get_logger().exception("coin detection failed on %s", self._path.name)
            return None, f"{type(exc).__name__}: {exc}"

    def _run_highlights(self) -> None:
        """Mesure sur le RAW, après l'aperçu : un échec n'enlève rien à l'aperçu
        déjà livré, il est journalisé et signalé à l'écran."""
        measure = getattr(self._decoder, "measure_highlights", None)
        if measure is None:
            self.highlights_measured.emit(None)
            return
        try:
            stats = measure(self._path)
        except Exception as exc:
            get_logger().exception("highlight measurement failed on %s", self._path.name)
            self.highlights_failed.emit(str(exc))
            return
        self.highlights_measured.emit(stats)

    def _detect_frame(self, preview: Preview) -> FrameResult:
        config = self._framing_config
        working_long_edge_px, grabcut_iters = budget_to_params(config.detection_budget_s)
        return detect_frame(
            preview.pixels,
            margin_pct=config.margin_pct,
            max_deskew_deg=config.max_deskew_deg,
            reliable_threshold=config.reliable_threshold,
            review_threshold=config.review_threshold,
            working_long_edge_px=working_long_edge_px,
            grabcut_iters=grabcut_iters,
        )
