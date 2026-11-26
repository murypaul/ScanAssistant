"""Tolerant reading and versioned migration of the persisted JSON files.

Three guarantees shared by `campaign.json`, `state.json`, `config.json`
and `positive_overrides.json`:

- an unknown key (written by a newer version) never makes the read fail:
  it is logged once per read and per field, kept on the model
  (`Persisted.unknown_fields`) and written back as is, so an older version
  never erases data it does not understand;
- a missing key takes the dataclass default;
- the `schema_version` stamp is read first and the file is brought to the
  current version through a chain of registered migrations
  (`SchemaMigrations`); a version newer than the one known is refused
  (`SchemaTooNewError`) rather than read in a way that would lose data.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, TypeVar

# Same logger as `journal.techlog` (which depends on `config`, hence not
# imported here).
_logger = logging.getLogger("scanassistant")

UNKNOWN_FIELDS = "unknown_fields"

T = TypeVar("T")
Migration = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class Persisted:
    """Base of every persisted model: carries the keys this version does not know."""

    unknown_fields: dict[str, Any] = field(
        default_factory=dict, kw_only=True, repr=False, compare=False
    )


class SchemaError(ValueError):
    """`schema_version` unreadable, or no migration path to the current version."""


class SchemaTooNewError(SchemaError):
    """The file was written by a newer version than this one understands."""

    def __init__(self, found: int, supported: int) -> None:
        super().__init__(f"schema version {found} is newer than the supported {supported}")
        self.found = found
        self.supported = supported


class SchemaMigrations:
    """Registry of `migrate_vN_to_vN+1` steps for one file, and the chain runner."""

    def __init__(self, current: int) -> None:
        self.current = current
        self._steps: dict[int, Migration] = {}

    def register(self, from_version: int) -> Callable[[Migration], Migration]:
        """Decorator: registers the step taking a document from `from_version` to the next."""

        def decorator(step: Migration) -> Migration:
            self._steps[from_version] = step
            return step

        return decorator

    def version_of(self, data: dict[str, Any]) -> int:
        """Stamped version; a file without stamp predates versioning, so version 1."""
        version = data.get("schema_version", 1)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise SchemaError(f"invalid schema_version {version!r}")
        return version

    def upgrade(self, data: dict[str, Any]) -> dict[str, Any]:
        """Applies the steps in chain up to the current version.

        Returns `data` itself when already current, otherwise an upgraded
        copy (the input is left untouched). Each step receives a document
        at version N and returns it at N+1; the stamp is updated here.
        """
        version = self.version_of(data)
        if version > self.current:
            raise SchemaTooNewError(version, self.current)
        if version == self.current:
            return data
        upgraded = copy.deepcopy(data)
        while version < self.current:
            step = self._steps.get(version)
            if step is None:
                raise SchemaError(f"no migration from schema version {version}")
            upgraded = step(upgraded)
            version += 1
            upgraded["schema_version"] = version
        return upgraded


class Reader:
    """Builds the sub-models of one file, keeping and reporting unknown keys.

    One instance per read: a given unknown field is logged once, however
    many list items carry it.
    """

    def __init__(self, file: Path | str) -> None:
        self.file = str(file)
        self._reported: set[str] = set()

    def build(self, cls: type[T], data: Any, where: str = "") -> T:
        """`cls(**known keys)`, the other keys going to `unknown_fields`.

        `where` is the dotted path of the object in the file, used for the
        log (list items use `name[]`).
        """
        if not isinstance(data, dict):
            raise TypeError(f"{where or 'root'}: expected an object, got {type(data).__name__}")
        known_names = {f.name for f in fields(cls) if f.name != UNKNOWN_FIELDS}  # type: ignore[arg-type]
        known = {k: v for k, v in data.items() if k in known_names}
        extra = {k: v for k, v in data.items() if k not in known_names and k != UNKNOWN_FIELDS}
        for key in extra:
            self.report(f"{where}.{key}" if where else key)
        obj = cls(**known)
        if extra:
            getattr(obj, UNKNOWN_FIELDS).update(extra)
        return obj

    def report(self, path: str) -> None:
        if path not in self._reported:
            self._reported.add(path)
            _logger.warning(
                "%s: unknown field %r kept as is (written by a newer version?)", self.file, path
            )


def to_plain(obj: Any) -> Any:
    """JSON-ready structure of a model; replaces `asdict` and re-emits `unknown_fields`.

    Known fields come first in declaration order, then the unknown keys
    (never overriding a known one).
    """
    if is_dataclass(obj) and not isinstance(obj, type):
        result = {
            f.name: to_plain(getattr(obj, f.name)) for f in fields(obj) if f.name != UNKNOWN_FIELDS
        }
        for key, value in getattr(obj, UNKNOWN_FIELDS, {}).items():
            result.setdefault(key, copy.deepcopy(value))
        return result
    if isinstance(obj, dict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj
