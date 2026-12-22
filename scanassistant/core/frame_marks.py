"""What the journal says of an image's square frame: placed by hand in the frame
check, or left half regenerated. No dependency on PySide6.
"""

from __future__ import annotations

from dataclasses import dataclass

from scanassistant.imaging.coin_detect import CoinDetection

CORRECTION_STARTED = "correction_started"  # the files are being rewritten
CORRECTED = "corrected"  # the frame the operator placed in the frame check
CONFIRMED = "confirmed"  # the operator looked at the frame and found it right

_FRAME_KEYS = ("x", "y", "width", "height", "angle_deg")
# Resizes that follow another face of the number: the operator's placing stands.
_SIZE_ONLY_REASONS = frozenset(
    {"number_side_raised", "number_side_reduced", "number_side_corrected"}
)
_AUTOMATIC_ACTIONS = frozenset({"centered", "recentered", "recomputed"})


@dataclass(frozen=True)
class FrameMarks:
    corrected: bool = False  # placed by hand in the frame check: kept by a recentering
    interrupted: bool = False  # a regeneration started and never finished
    automatic: bool = False  # the frame follows the detected coin
    confirmed: bool = False  # found right since the frame last changed
    enlarged: bool = False  # a size chosen by hand was raised to keep a coin whole


def marks_of(entries: list[dict]) -> FrameMarks:
    """Marks of an image from its own journal entries, oldest first."""
    corrected = interrupted = automatic = confirmed = enlarged = False
    for entry in entries:
        if entry.get("type") != "FRAMING":
            continue
        action = entry.get("action")
        details = entry.get("details") or {}
        if action == CONFIRMED:
            confirmed = True
        elif action == CORRECTION_STARTED:
            interrupted = True
        elif all(key in details for key in _FRAME_KEYS):
            interrupted = confirmed = False
            if action == "resized" and details.get("reason") in _SIZE_ONLY_REASONS:
                enlarged = enlarged or bool(details.get("coin_fit"))
                continue  # who placed the frame does not change
            enlarged = bool(details.get("coin_fit"))
            corrected = action == CORRECTED
            automatic = action in _AUTOMATIC_ACTIONS
    return FrameMarks(corrected, interrupted, automatic, confirmed, enlarged)


def coin_of(entries: list[dict]) -> CoinDetection | None:
    """The latest coin journaled for an image (reference pixels), if any."""
    for entry in reversed(entries):
        details = entry.get("details") or {}
        if entry.get("type") != "FRAMING" or "coin_cx" not in details:
            continue
        try:
            return CoinDetection(
                float(details["coin_cx"]),
                float(details["coin_cy"]),
                float(details["coin_diameter_px"]),
                float(details.get("coin_confidence", 1.0)),
            )
        except (KeyError, TypeError, ValueError):
            return None
    return None
