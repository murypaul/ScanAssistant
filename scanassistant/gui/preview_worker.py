"""Preview extraction + frame detection off the main thread.

`imaging.preview.extract_preview()` (disk I/O, JPEG decoding) and
`imaging.framing.detect_frame()` (OpenCV) both touch disk or burn CPU:
calling them from the Qt thread would violate the "never blocked > 100 ms"
budget. `PreviewWorker` runs them one after the other in a dedicated
`QThread` and delivers the result via signal. When asked, it then measures
the clipped highlights on the RAW mosaic and delivers that apart, so the
preview never waits for it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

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


# Detection (the GrabCut-based `detect_frame`, several seconds depending on
# `framing.detection_budget_s`) can outlive the widget that started it — the
# operator moves to the next image, or closes the app, while one is still
# running. Nothing else may then hold a reference to the worker; if Python
# garbage-collects it while its thread is still running, Qt aborts the whole
# process rather than raising a catchable error. Kept alive here,
# independent of any widget's lifetime, until `finished` fires.
_running_workers: set[PreviewWorker] = set()


def wait_for_running_workers(timeout_ms: int) -> None:
    """Attend tous les workers encore actifs, sous une borne globale.

    Le worker courant d'un écran n'est pas le seul à tourner : un plus ancien,
    dont la détection est plus lente, ne vit que dans le registre. Les workers
    terminés sont retirés du registre sans attendre la file d'événements Qt.
    """
    deadline = time.monotonic() + timeout_ms / 1000
    for worker in list(_running_workers):
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if worker.wait(remaining_ms) or not worker.isRunning():
            _running_workers.discard(worker)


class PreviewWorker(QThread):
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

    def start(self, *args, **kwargs) -> None:
        _running_workers.add(self)
        self.finished.connect(lambda: _running_workers.discard(self))
        super().start(*args, **kwargs)

    def run(self) -> None:
        try:
            preview: Preview = extract_preview(self._path, self._decoder, user_wb=self._user_wb)
            if self._skip_detection or not self._framing_config.enabled:
                frame = None
            else:
                frame = self._detect_frame(preview)
        except Exception as exc:  # unreadable/corrupt RAW (E-05)
            self.failed.emit(str(exc))
            return
        coin, coin_error = self._detect_coin(preview) if self._find_coin else (None, "")
        self.succeeded.emit(
            PreviewResult(preview=preview, frame=frame, coin=coin, coin_error=coin_error)
        )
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
