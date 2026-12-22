"""What may not run together on one campaign, in one place.

Each entry point of the interface asks `refused_by` before starting anything that
rewrites, reads back or releases the campaign's files. No dependency on PySide6.
"""

from __future__ import annotations

from enum import Enum


class Activity(Enum):
    """What is going on. The order is the one the reason is picked in."""

    CAPTURE = "capture"
    RECENTERING = "recentering"
    FRAME_WRITING = "frame_writing"  # Check frames is redoing files
    FRAME_CHECK = "frame_check"  # its screen is open: it may write at any moment
    COPY = "copy"
    REGENERATION = "regeneration"  # exports queued outside a capture
    POSITIVE_REVIEW = "positive_review"


class Request(Enum):
    CAPTURE = "capture"
    RECENTER = "recenter"
    CHECK_FRAMES = "check_frames"
    FRAME_WRITE = "frame_write"  # Check frames starting on the next files
    REDO = "redo"
    REGENERATE = "regenerate"  # Statistics > Regenerate selection
    COPY = "copy"
    POSITIVE_REVIEW = "positive_review"
    OPEN_PROJECT = "open_project"  # releases the lock of the campaign left


_A = Activity
_REWRITERS = frozenset({_A.RECENTERING, _A.FRAME_WRITING, _A.FRAME_CHECK, _A.COPY})

_REFUSED: dict[Request, frozenset[Activity]] = {
    Request.CAPTURE: _REWRITERS | {_A.POSITIVE_REVIEW},
    Request.RECENTER: _REWRITERS | {_A.CAPTURE, _A.REGENERATION, _A.POSITIVE_REVIEW},
    Request.CHECK_FRAMES: frozenset(
        {_A.CAPTURE, _A.RECENTERING, _A.COPY, _A.REGENERATION, _A.POSITIVE_REVIEW}
    ),
    Request.FRAME_WRITE: frozenset({_A.RECENTERING, _A.COPY, _A.REGENERATION}),
    Request.REDO: _REWRITERS | {_A.CAPTURE, _A.POSITIVE_REVIEW},
    # During a capture, and next to other queued exports, the same queue takes it.
    Request.REGENERATE: _REWRITERS,
    Request.COPY: _REWRITERS - {_A.COPY} | {_A.CAPTURE, _A.REGENERATION, _A.POSITIVE_REVIEW},
    Request.POSITIVE_REVIEW: _REWRITERS | {_A.CAPTURE},
    # A running capture is stopped by the opening itself.
    Request.OPEN_PROJECT: frozenset({_A.RECENTERING, _A.FRAME_WRITING, _A.COPY, _A.REGENERATION}),
}

# Catalogue keys: the action to take about what is going on...
_REASONS: dict[Activity, str] = {
    _A.CAPTURE: "copy.blocked_capture",
    _A.RECENTERING: "busy.recentering",
    _A.FRAME_WRITING: "check_frames.busy",
    _A.FRAME_CHECK: "busy.frame_check",
    _A.COPY: "busy.copy",
    _A.REGENERATION: "check_frames.refused.exports_pending",
    _A.POSITIVE_REVIEW: "busy.positive_review",
}
# ... unless the entry point has its own words for it.
_OWN_REASONS: dict[tuple[Request, Activity], str] = {
    (Request.CAPTURE, _A.RECENTERING): "capture.blocked_recentering",
    (Request.CAPTURE, _A.COPY): "capture.blocked_copy",
    (Request.CHECK_FRAMES, _A.RECENTERING): "check_frames.refused.recentering",
    (Request.REDO, _A.CAPTURE): "project.redo_unavailable_while_capturing",
    (Request.OPEN_PROJECT, _A.COPY): "copy.busy_open",
}


def refused_by(request: Request, active: set[Activity]) -> Activity | None:
    """The activity that forbids `request`, `None` when it may go ahead."""
    return next((a for a in Activity if a in active and a in _REFUSED[request]), None)


def reason_key(request: Request, activity: Activity) -> str:
    return _OWN_REASONS.get((request, activity), _REASONS[activity])
