"""Rebuilds `state.json` when the file is damaged.

From `RAW/`, the inventory, `book.json` and the journal: no name is given twice and no
photo already in `RAW/` is stored again.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from scanassistant.core.completeness import missing_export_kinds
from scanassistant.core.fs import RealFileSystem
from scanassistant.core.recovery import read_journal_entries
from scanassistant.project.book_store import BookStore
from scanassistant.project.campaign import IDNO_COLUMN, MODE_BOOK, Campaign
from scanassistant.project.inventory import STATUS_COLUMN, Inventory
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.state import ExportQueueEntry, IgnoredFile, ProjectState
from scanassistant.utils.atomic import atomic_write_bytes


def keep_damaged(path: Path) -> Path:
    """Copies a damaged file beside itself, never over an earlier copy."""
    kept, number = path.with_name(f"{path.name}.invalid"), 1
    while kept.exists():
        number += 1
        kept = path.with_name(f"{path.name}.invalid{number}")
    atomic_write_bytes(kept, path.read_bytes())
    return kept


def rebuild_state(campaign: Campaign, inventory: Inventory, paths: CampaignPaths) -> ProjectState:
    """The state the folders describe. Marks as validated the rows whose RAW is there."""
    fs = RealFileSystem()
    entries = read_journal_entries(paths, fs)
    extensions = {e.lower() for e in campaign.capture.extensions}
    raws = {
        p.stem: p
        for p in fs.list_dir(paths.raw_dir)
        if p.suffix.lower() in extensions and not p.name.startswith(".")
    }
    state = ProjectState()
    column = inventory.name_column
    session = SimpleNamespace(campaign=campaign, fs=fs, paths=paths)
    changed = False
    for row in inventory.rows:
        name = row[column]
        if name not in raws:
            continue
        if row[STATUS_COLUMN] == "todo":
            inventory.set_status(name, "done")
            changed = True
        if campaign.mode != MODE_BOOK and (kinds := missing_export_kinds(session, name)):
            state.export_queue.append(ExportQueueEntry(name=name, tasks=kinds))
    state.csv_cursor = next(
        (i for i, row in enumerate(inventory.rows) if row[STATUS_COLUMN] == "todo"),
        len(inventory.rows),
    )
    state.current_idno = _idno(campaign, inventory, paths, entries)
    state.ignored_files = _leftovers(campaign, paths, raws, entries)
    if changed:
        inventory.save(paths.inventory_csv)
    return state


def _idno(campaign: Campaign, inventory: Inventory, paths: CampaignPaths, entries: list) -> str:
    if campaign.mode == MODE_BOOK:
        try:
            books, _ = BookStore(paths.root).load([])
            if books.current_idno:
                return books.current_idno
        except ValueError:
            pass  # a newer book.json: told when the capture starts
    for entry in reversed(entries):
        if entry.get("action") == "idno_set":
            return str(entry.get("details", {}).get("idno", ""))
    return inventory.rows[-1].get(IDNO_COLUMN, "") if inventory.rows else ""


def _leftovers(
    campaign: Campaign, paths: CampaignPaths, raws: dict[str, Path], entries: list
) -> list[IgnoredFile]:
    """Watched-folder files already stored in `RAW/`, not to be stored again."""
    watched = campaign.capture.watched_folder
    if not watched:
        return []
    folder = Path(watched)
    fs = RealFileSystem()
    stored = [e.get("details", {}) for e in entries if e.get("action") == "ingested"]
    sizes: dict[int, list[Path]] = {}
    for raw in raws.values():
        sizes.setdefault(raw.stat().st_size, []).append(raw)
    found: list[IgnoredFile] = []
    digests: dict[Path, str] = {}  # uncompressed photos all have the same size

    def digest(raw: Path) -> str:
        if raw not in digests:
            digests[raw] = fs.sha256(raw)
        return digests[raw]

    try:
        files = [p for p in fs.list_dir(folder) if p.is_file()]
        for path in files:
            stat = fs.stat(path)
            logged = any(
                d.get("from") == path.name
                and d.get("size") == stat.size
                and d.get("mtime") == stat.mtime
                for d in stored
            )
            same = sizes.get(stat.size, [])
            if logged or (same and digest(path) in {digest(raw) for raw in same}):
                found.append(IgnoredFile(path.name, stat.size, stat.mtime, "leftover"))
    except OSError:
        return found  # out of reach: its files will be asked about at the start
    return found
