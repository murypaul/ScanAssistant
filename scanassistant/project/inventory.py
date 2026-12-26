"""Full CSV contract."""

from __future__ import annotations

import csv
import io
import itertools
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from scanassistant.i18n import msg
from scanassistant.project.errors import InvalidCsvError
from scanassistant.utils.atomic import atomic_write_bytes, atomic_write_text

STATUS_COLUMN = "status"
SOURCE_FILE_COLUMN = "source_file"
NAME_ALIASES = ("filename", "name", "nom_fichier", "fichier", "nom")
MAX_NAME_LENGTH = 100  # default; operator-configurable (config.json:csv.max_name_length)
MAX_NAME_LENGTH_CEILING = 300  # hard ceiling: config.py validates against this
DELIMITER_CANDIDATES = (";", ",", "\t")

_NEIGHBOURS = 5  # names kept on each side of the cursor
_INVALID_CHARS_PATTERN = re.compile(r"[^A-Za-z0-9._-]")
_TODO_STATUS_ALIASES = {"", "todo", "à faire", "a faire", "a_faire"}
_DONE_STATUS_ALIASES = {"done", "fait"}


@dataclass
class Inventory:
    """In-memory model of `inventory.csv`: columns, rows, cursor.

    `cursor` is the in-memory source of truth; its persisted copy is
    `state.json:csv_cursor` — kept in sync by the caller after any
    mutation (the link between the two is made by `core.session`).
    """

    fieldnames: list[str]
    rows: list[dict[str, str]]
    name_column: str
    delimiter: str
    cursor: int = 0
    file_mtime: float | None = field(default=None, compare=False)
    """Modification time of the file when these rows were last read from it or written
    to it: a file that no longer has it was changed by another program."""
    _written: dict[str, tuple[str, str]] = field(
        default_factory=dict, init=False, compare=False, repr=False
    )

    def replace_content(self, other: Inventory) -> None:
        """Takes the rows of a reload, in place: every holder of this inventory sees them."""
        for attribute in fields(self):
            setattr(self, attribute.name, getattr(other, attribute.name))

    # --- progress not yet in the file ------------------------------------

    def _progress(self) -> dict[str, tuple[str, str]]:
        return {
            row[self.name_column]: (
                row.get(STATUS_COLUMN, "todo"),
                row.get(SOURCE_FILE_COLUMN, ""),
            )
            for row in self.rows
        }

    def unwritten_rows(self) -> dict[str, dict[str, Any]]:
        """What the application changed since the file was last read or written, by name.
        `to`: `[status, source_file]` now, absent for a row it removed or renamed; `was`:
        the same in the file; `row`: the other columns of a row the file never had."""
        progress = self._progress()
        managed = (self.name_column, STATUS_COLUMN, SOURCE_FILE_COLUMN)
        changes: dict[str, dict[str, Any]] = {}
        for row in self.rows:
            name = row[self.name_column]
            if name not in self._written:
                others = {key: value for key, value in row.items() if key not in managed}
                changes[name] = {"to": list(progress[name]), "row": others}
            elif progress[name] != self._written[name]:
                changes[name] = {"to": list(progress[name]), "was": list(self._written[name])}
        for name, written in self._written.items():
            if name not in progress:
                changes[name] = {"was": list(written)}
        return changes

    def apply_unwritten(
        self, changes: dict[str, dict[str, Any]], images: set[str] | None = None
    ) -> list[str]:
        """Puts those changes on a list read from the file. Returns the captured names
        whose row is no longer there.

        `images`: the names that have a file in `RAW/` (`None` when unknown): a name is
        not marked as captured without one, nor its row removed with one. A row changed
        to something else since is left as it is.
        """
        blank = ("todo", "")
        missing = []
        for name, change in changes.items():
            target = tuple(change["to"]) if "to" in change else None
            was = tuple(change.get("was", blank))
            row = self.row(name)
            current = self._progress()[name] if row is not None else None
            if target is None:
                if current in (was, blank) and (images is None or name not in images):
                    self.remove_row(name)
                continue
            taken = target != blank
            if taken and images is not None and name not in images:
                continue
            if "row" in change:
                row = self._restore_row(name, change["row"])
                current = self._progress()[name]
            if row is None:
                if taken:
                    missing.append(name)
                continue
            if current in (was, target) or (taken and current == blank):
                row[STATUS_COLUMN], row[SOURCE_FILE_COLUMN] = target
        return missing

    def _restore_row(self, name: str, values: dict[str, str]) -> dict[str, str]:
        """The row of `name`, added at the end if there is none; `values` only fill
        what is empty."""
        for column in values:
            if column not in self.fieldnames:
                self.fieldnames.append(column)
                for row in self.rows:
                    row[column] = ""
        row = self.row(name)
        if row is None:
            row = dict.fromkeys(self.fieldnames, "")
            row[self.name_column] = name
            row[STATUS_COLUMN] = "todo"
            self.rows.append(row)
        for column, value in values.items():
            row[column] = row.get(column) or value
        return row

    # --- cursor --------------------------------------------------------

    def current_index(self) -> int | None:
        if 0 <= self.cursor < len(self.rows):
            return self.cursor
        return None

    def cursor_context(self, index: int) -> dict[str, Any]:
        """What identifies the row at `index` in a list edited later: its name and status
        (empty past the end) and the names around it, nearest first."""
        names = [row[self.name_column] for row in self.rows]
        inside = 0 <= index < len(names)
        return {
            "index": index,
            "name": names[index] if inside else "",
            "status": self.rows[index].get(STATUS_COLUMN, "todo") if inside else "",
            "before": names[max(0, index - _NEIGHBOURS) : index][::-1],
            "after": names[index + 1 : index + 1 + _NEIGHBOURS],
        }

    def current_name(self) -> str | None:
        index = self.current_index()
        return self.rows[index][self.name_column] if index is not None else None

    def is_exhausted(self) -> bool:
        """CSV exhausted: no more `todo` row from the cursor onward."""
        return self.current_index() is None

    def advance_to_next_todo(self) -> None:
        """Advances the cursor to the next `todo` row."""
        for i in range(self.cursor + 1, len(self.rows)):
            if self.rows[i][STATUS_COLUMN] == "todo":
                self.cursor = i
                return
        self.cursor = len(self.rows)

    def go_to_previous_todo(self) -> bool:
        """Previous name (←). Returns `True` if the cursor moved."""
        for i in range(self.cursor - 1, -1, -1):
            if self.rows[i][STATUS_COLUMN] == "todo":
                self.cursor = i
                return True
        return False

    def go_to_next_todo(self) -> bool:
        """Next name (→). Returns `True` if the cursor moved."""
        for i in range(self.cursor + 1, len(self.rows)):
            if self.rows[i][STATUS_COLUMN] == "todo":
                self.cursor = i
                return True
        return False

    def go_to_name(self, name: str) -> None:
        """Go-to (G) / "Set cursor here": refuses a `done` row."""
        index = self._find_row_index(name)
        if index is None:
            raise ValueError(msg("msg.name.unknown", name=name))
        if self.rows[index][STATUS_COLUMN] != "todo":
            raise ValueError(msg("msg.name.not_todo", name=name))
        self.cursor = index

    # --- reads -----------------------------------------------------------

    def row(self, name: str) -> dict[str, str] | None:
        index = self._find_row_index(name)
        return self.rows[index] if index is not None else None

    def _find_row_index(self, name: str) -> int | None:
        for i, row in enumerate(self.rows):
            if row[self.name_column] == name:
                return i
        return None

    def _require_row_index(self, name: str) -> int:
        index = self._find_row_index(name)
        if index is None:
            raise ValueError(msg("msg.name.unknown", name=name))
        return index

    # --- mutation ----------------------------------------------------------

    def set_source_file(self, name: str, source_file: str) -> None:
        """Ingestion: records the original camera file name, status unchanged."""
        self.rows[self._require_row_index(name)][SOURCE_FILE_COLUMN] = source_file

    def set_status(self, name: str, status: str) -> None:
        """Validation (`done`) or rejection (`todo`)."""
        if status not in ("todo", "done"):
            raise ValueError(f"Invalid status: {status!r}")
        self.rows[self._require_row_index(name)][STATUS_COLUMN] = status

    def add_free_name(self, name: str, source_file: str) -> None:
        """Free-form off-list name: new row, `done` right away.

        The cursor doesn't move: a free-form name never consumes an
        existing inventory row.
        """
        validate_name(name)
        if self._find_row_index(name) is not None:
            raise ValueError(msg("msg.name.exists", name=name))

        new_row = dict.fromkeys(self.fieldnames, "")
        new_row[self.name_column] = name
        new_row[STATUS_COLUMN] = "done"
        new_row[SOURCE_FILE_COLUMN] = source_file
        self.rows.append(new_row)

    def add_row(
        self,
        name: str,
        source_file: str,
        values: dict[str, str] | None = None,
        *,
        max_name_length: int = MAX_NAME_LENGTH,
    ) -> None:
        """Adds a row for an idno-named image: status `todo`, validated later.

        `values`: other columns (`idno`, `kind`), created when the file lacks them.
        The cursor doesn't move: it has no meaning for such a campaign.
        """
        validate_name(name, max_name_length=max_name_length)
        if self._find_row_index(name) is not None:
            raise ValueError(msg("msg.name.exists", name=name))
        for column in values or {}:
            if column not in self.fieldnames:
                self.fieldnames.append(column)
                for row in self.rows:
                    row[column] = ""
        new_row = dict.fromkeys(self.fieldnames, "")
        new_row[self.name_column] = name
        new_row[STATUS_COLUMN] = "todo"
        new_row[SOURCE_FILE_COLUMN] = source_file
        new_row.update(values or {})
        self.rows.append(new_row)

    def rename_row(self, old: str, new: str, *, max_name_length: int = MAX_NAME_LENGTH) -> None:
        """Renames a row in place, every other column kept (idno-named campaigns)."""
        validate_name(new, max_name_length=max_name_length)
        index = self._require_row_index(old)
        if self._find_row_index(new) is not None:
            raise ValueError(msg("msg.name.exists", name=new))
        self.rows[index][self.name_column] = new

    def remove_row(self, name: str) -> None:
        """Removes the row of `name` (idno-named campaigns: reject, restart).

        The cursor keeps pointing at the same row, or stays in range when
        the removed row sat before it.
        """
        index = self._require_row_index(name)
        del self.rows[index]
        if index < self.cursor:
            self.cursor -= 1

    # --- persistence -------------------------------------------------------

    def save(self, path: Path) -> None:
        """Rewrites `inventory.csv` in full, atomically, same dialect.

        `.bak` is only ever copied once, before the very first rewrite of
        an already-existing file (absent right after initial creation).
        """
        path = Path(path)
        if path.exists():
            bak_path = path.with_name(path.name + ".bak")
            if not bak_path.exists():
                atomic_write_bytes(bak_path, path.read_bytes())

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=self.fieldnames, delimiter=self.delimiter)
        writer.writeheader()
        writer.writerows(self.rows)
        atomic_write_text(path, buffer.getvalue())
        self.file_mtime = _mtime(path)
        self._written = self._progress()


@dataclass
class ImportedInventory:
    """Result of a CSV import."""

    inventory: Inventory
    warnings: list[str] = field(default_factory=list)
    rows_imported: int = 0
    rows_skipped_blank: int = 0
    character_fixes: list[tuple[str, str]] = field(default_factory=list)


def import_csv(
    source_path: Path,
    name_column: str = "filename",
    *,
    fix_invalid_characters: bool = True,
    has_header: bool = True,
    max_name_length: int = MAX_NAME_LENGTH,
    skip_managed_columns: bool = False,
) -> ImportedInventory:
    """Imports an external CSV (also used to reload `inventory.csv`).

    Raises `InvalidCsvError` (E-11) without writing anything to disk if the
    CSV is rejected: all validation happens in memory.

    `has_header`: whether the first physical line is a column-name row
    (default) or already real data. There is no content-based detection —
    a headerless, single-column CSV would otherwise silently lose its
    first name (swallowed as the "column name"), so the caller (CSV
    wizard step) must say which case this is.

    `max_name_length`: operator-configurable (config.json:csv.max_name_length,
    [10;MAX_NAME_LENGTH_CEILING]); `load_inventory()` below always passes the
    ceiling instead, so a reload never rejects a name that was valid at
    import time under a looser setting than whatever is configured now.

    `skip_managed_columns`: reload only. The `status` and `source_file` columns
    the application added do not count when looking for a lone name column.
    """
    raw = Path(source_path).read_bytes()
    text, warnings = _decode_csv_bytes(raw)
    delimiter = _sniff_delimiter(text)

    # `csv.reader` (rather than `DictReader`): `DictReader` silently
    # swallows blank lines without exposing them, but they must be counted.
    raw_reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    first_row = next(raw_reader, [])
    if not first_row:
        message = msg("msg.csv.no_header" if has_header else "msg.csv.empty")
        raise InvalidCsvError([message])

    if has_header:
        original_fieldnames = first_row
        data_rows: Iterable[tuple[int, list[str]]] = enumerate(raw_reader, start=2)
    else:
        # No real header text to match aliases against: the first column is
        # named after the requested `name_column` directly, so it resolves
        # below without ambiguity; extra columns get positional names.
        original_fieldnames = [name_column] + [f"column_{i}" for i in range(2, len(first_row) + 1)]
        data_rows = itertools.chain([(1, first_row)], enumerate(raw_reader, start=2))

    managed = (STATUS_COLUMN, SOURCE_FILE_COLUMN)
    candidates = original_fieldnames
    if skip_managed_columns:
        candidates = [f for f in original_fieldnames if f not in managed]
    resolved_name_column = _resolve_name_column(candidates, name_column)
    if resolved_name_column.lower() in managed:
        # The application writes these columns: names held there would be overwritten.
        raise InvalidCsvError([msg("msg.csv.managed_column", column=resolved_name_column)])

    problems: list[str] = []
    character_fixes: list[tuple[str, str]] = []
    seen_names: dict[str, int] = {}
    blank_skipped = 0
    processed_rows: list[dict[str, str]] = []

    for line_number, raw_fields in data_rows:
        if not raw_fields:
            blank_skipped += 1
            continue
        raw_row = {
            field_name: (raw_fields[i] if i < len(raw_fields) else "")
            for i, field_name in enumerate(original_fieldnames)
        }
        if _is_blank_row(raw_row):
            blank_skipped += 1
            continue
        name = (raw_row.get(resolved_name_column) or "").strip()
        if not name:
            blank_skipped += 1
            continue
        if _has_extension(name):
            problems.append(msg("msg.csv.extension", line=line_number, name=name))
            continue
        if len(name) > max_name_length:
            problems.append(
                msg("msg.csv.too_long", line=line_number, max=max_name_length, name=name)
            )
            continue
        if _INVALID_CHARS_PATTERN.search(name):
            fixed = _INVALID_CHARS_PATTERN.sub("_", name)
            if not fix_invalid_characters:
                problems.append(msg("msg.csv.invalid_characters", line=line_number, name=name))
                continue
            character_fixes.append((name, fixed))
            name = fixed
        if name in seen_names:
            first_line = seen_names[name]
            problems.append(msg("msg.csv.duplicate", line=line_number, name=name, first=first_line))
            continue
        seen_names[name] = line_number

        raw_row[resolved_name_column] = name
        processed_rows.append(raw_row)

    if problems:
        raise InvalidCsvError(problems)

    fieldnames = list(original_fieldnames)
    if STATUS_COLUMN not in fieldnames:
        fieldnames.append(STATUS_COLUMN)
    if SOURCE_FILE_COLUMN not in fieldnames:
        fieldnames.append(SOURCE_FILE_COLUMN)

    final_rows: list[dict[str, str]] = []
    for row in processed_rows:
        normalized = {name: (row.get(name) or "") for name in fieldnames}
        status, status_unrecognized = _normalize_status(row.get(STATUS_COLUMN) or "")
        if status_unrecognized:
            warnings.append(
                f"unrecognized status {row.get(STATUS_COLUMN)!r} for "
                f"{row[resolved_name_column]!r}, defaulted to 'todo'"
            )
        normalized[STATUS_COLUMN] = status
        final_rows.append(normalized)

    cursor = next(
        (i for i, row in enumerate(final_rows) if row[STATUS_COLUMN] == "todo"), len(final_rows)
    )

    inventory = Inventory(
        fieldnames=fieldnames,
        rows=final_rows,
        name_column=resolved_name_column,
        delimiter=delimiter,
        cursor=cursor,
    )
    return ImportedInventory(
        inventory=inventory,
        warnings=warnings,
        rows_imported=len(final_rows),
        rows_skipped_blank=blank_skipped,
        character_fixes=character_fixes,
    )


def load_inventory(path: Path, name_column: str) -> Inventory:
    """Reloads `inventory.csv` for an already-created campaign (same rules as import,
    except that a single column besides the application's own is taken for the names).

    Always permissive on name length (`MAX_NAME_LENGTH_CEILING`, never the
    live `csv.max_name_length` setting): every row here was already valid
    when written, under whatever setting was active then.
    """
    # Taken before reading: a change made during the read is then seen as one.
    mtime = _mtime(path)
    inventory = import_csv(
        path, name_column, max_name_length=MAX_NAME_LENGTH_CEILING, skip_managed_columns=True
    ).inventory
    inventory.file_mtime = mtime
    inventory._written = inventory._progress()
    return inventory


def export_inventory(inventory_path: Path, destination: Path) -> None:
    """Project ▸ CSV ▸ Export to…: copies the file as-is, no transformation."""
    shutil.copyfile(inventory_path, destination)


def has_been_modified_externally(path: Path, known_mtime: float) -> bool:
    """Detects a third-party modification of `inventory.csv`."""
    return Path(path).stat().st_mtime != known_mtime


# --- internal helpers -------------------------------------------------------


def _mtime(path: Path) -> float | None:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def validate_name(name: str, *, max_name_length: int = MAX_NAME_LENGTH) -> None:
    """Rules common to every image name: free-form name or conflict

    resolution (`<NAME>_BIS`/`<NAME>_OLD`). Raises `ValueError` on an
    invalid name; does not check uniqueness (depends on the calling
    context: internal CSV or on-disk file names).
    """
    if _has_extension(name):
        raise ValueError(msg("msg.name.extension", name=name))
    if not name:
        raise ValueError(msg("msg.name.empty"))
    if len(name) > max_name_length:
        raise ValueError(msg("msg.name.too_long", max=max_name_length, name=name))
    if _INVALID_CHARS_PATTERN.search(name):
        raise ValueError(msg("msg.name.invalid_characters", name=name))


def _has_extension(name: str) -> bool:
    return bool(Path(name).suffix)


def _is_blank_row(row: dict[str, str]) -> bool:
    return all(value.strip() == "" for value in row.values())


def _normalize_status(value: str) -> tuple[str, bool]:
    normalized = value.strip().lower()
    if normalized in _TODO_STATUS_ALIASES:
        return "todo", False
    if normalized in _DONE_STATUS_ALIASES:
        return "done", False
    return "todo", True


def _resolve_name_column(fieldnames: list[str], requested: str) -> str:
    lower_map = {f.lower(): f for f in fieldnames}
    if requested.lower() in lower_map:
        return lower_map[requested.lower()]
    for alias in NAME_ALIASES:
        if alias in lower_map:
            return lower_map[alias]
    if len(fieldnames) == 1:
        return fieldnames[0]
    raise InvalidCsvError(
        [msg("msg.csv.no_name_column", requested=requested, aliases=str(NAME_ALIASES))]
    )


def _sniff_delimiter(text: str) -> str:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(DELIMITER_CANDIDATES))
        if dialect.delimiter in DELIMITER_CANDIDATES:
            return dialect.delimiter
    except csv.Error:
        pass
    return ";"


def _decode_csv_bytes(raw: bytes) -> tuple[str, list[str]]:
    warnings: list[str] = []
    try:
        return raw.decode("utf-8-sig"), warnings
    except UnicodeDecodeError:
        pass
    warnings.append("CSV is not valid UTF-8; decoded as cp1252 (fallback).")
    return raw.decode("cp1252", errors="replace"), warnings
