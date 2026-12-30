"""Fiche d'une campagne Livre : le résumé par cote mis en texte."""

from __future__ import annotations

from scanassistant.i18n import t
from scanassistant.project.book_summary import BookSummary, CoteSummary

_MAX_LISTED = 40
_PROBLEMS = {
    "rebuilt": "project.book_rebuilt",
    "backup": "project.book_backup",
    "newer": "project.book_newer",
    "unreadable": "project.book_unreadable",
}


def format_book_summary(summary: BookSummary, digits: int) -> str:
    """Un bloc par cote : ce qu'elle contient, puis ce qui reste à voir."""
    blocks: list[str] = []
    notes = [t(_PROBLEMS[summary.source])] if summary.source in _PROBLEMS else []
    if summary.missing:
        notes.append(t("project.book_missing", names=_listed(summary.missing)))
    if summary.ignored:
        notes.append(t("project.book_ignored", names=_listed(summary.ignored)))
    if summary.lost:
        notes.append(t("project.book_lost", count=summary.lost))
    if notes:
        blocks.append("\n".join(notes))
    blocks += [_cote_block(cote, digits) for cote in summary.cotes]
    if not summary.cotes and summary.source not in ("newer", "unreadable"):
        blocks.append(t("project.book_none"))
    return "\n\n".join(blocks)


def _cote_block(cote: CoteSummary, digits: int) -> str:
    def page(number: int) -> str:
        return f"{number:0{digits}d}"

    key = "project.book_cote_ok" if cote.complete else "project.book_cote_check"
    lines = [t(key, cote=cote.cote, photos=cote.photos)]
    if cote.last_left or cote.last_right:
        right = page(cote.last_right) if cote.last_right else "-"
        left = page(cote.last_left) if cote.last_left else "-"
        lines.append(t("project.book_last", right=right, left=left))
    for side, last in cote.stopped:
        name = "right" if side else "left"
        if last:
            lines.append(t(f"project.book_{name}_after", page=page(last)))
        else:
            lines.append(t(f"project.book_{name}_none"))
    if cote.empty:
        lines.append(t("project.book_empty", pages=_listed([page(n) for n in cote.empty])))
    later = [t("project.book_page", page=page(n)) for n in cote.later_pages]
    later += [t("project.book_piece", page=page(n), piece=p) for n, p in cote.later_pieces]
    if later:
        lines.append(t("project.book_later", items=_listed(later)))
    if cote.redo:
        lines.append(t("project.book_redo", names=_listed(cote.redo)))
    if cote.waiting:
        lines.append(t("project.book_waiting", names=_listed(cote.waiting)))
    if cote.alerts:
        reasons = [f"{name} ({text or t('project.book_no_reason')})" for name, text in cote.alerts]
        lines.append(t("project.book_alerts", items=_listed(reasons)))
    return "\n    ".join(lines)


def _listed(items: list[str]) -> str:
    text = ", ".join(items[:_MAX_LISTED])
    if len(items) > _MAX_LISTED:
        text += f" {t('project.book_more', count=len(items) - _MAX_LISTED)}"
    return text
