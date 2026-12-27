"""Global user configuration (`config.json`).

Distinct from `campaign.json` (campaign settings, `project/campaign.py`):
this module covers preferences valid for the whole application,
regardless of which campaign is open.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

import platformdirs

from scanassistant.i18n import LANGUAGES, msg
from scanassistant.project.inventory import MAX_NAME_LENGTH, MAX_NAME_LENGTH_CEILING
from scanassistant.utils.atomic import atomic_write_bytes, atomic_write_text
from scanassistant.utils.persistence import (
    Persisted,
    Reader,
    SchemaError,
    SchemaMigrations,
    SchemaTooNewError,
    to_plain,
)

_logger = logging.getLogger("scanassistant")

SCHEMA_VERSION = 2
# Screen language of a new installation.
DEFAULT_LANGUAGE = "fr"

# Steps bringing an older `config.json` to `SCHEMA_VERSION`.
MIGRATIONS = SchemaMigrations(SCHEMA_VERSION)


@MIGRATIONS.register(1)
def _french_by_default(data: dict[str, Any]) -> dict[str, Any]:
    # English was the only language then: a stored "en" is not a choice the operator made.
    ui = data.get("ui")
    if isinstance(ui, dict) and ui.get("language") == "en":
        ui["language"] = "fr"
    return data


APP_NAME = "scanassistant"
MAX_RECENT_PROJECTS = 10


@dataclass
class GeneralConfig(Persisted):
    reopen_last: bool = True
    recent_projects: list[str] = field(default_factory=list)

    def with_recent_project(self, path: str) -> GeneralConfig:
        """Moves `path` to the front of recent projects (deduplicated, max 10)."""
        entries = [p for p in self.recent_projects if p != path]
        entries.insert(0, path)
        return replace(self, recent_projects=entries[:MAX_RECENT_PROJECTS])


@dataclass
class UiConfig(Persisted):
    brightness: str = "normal"  # normal | dimmed | minimal
    # fr | en, applied at the next start.
    language: str = field(default_factory=lambda: DEFAULT_LANGUAGE)
    # Base64 of QMainWindow.saveState(): visibility, dock area, floating
    # position/size and tab order of the Export queue / Session history /
    # Positive settings panels. Empty until the app has been closed once.
    dock_layout: str = ""
    # Post-processing, Image step: frame with the same margin on the four sides.
    equal_margins: bool = False
    # Post-processing, Views step: last folder of views chosen (start of the folder picker).
    stitching_views_folder: str = ""
    # Shows the Post-processing mode (stitching). No control in Preferences; read at startup.
    show_postprocessing: bool = False
    # Capture: the photo stays under a veil until its frame is found.
    veil_until_framed: bool = True


@dataclass
class ProcessingConfig(Persisted):
    workers: int = 1  # [1;4]
    drain_on_exit: bool = True
    positive_finalize_workers: int = 3  # [1;4] — separate pool from
    # `workers`: the positive-finalize pass (imaging.print_engine, run
    # after capture rather than during it) must never compete with or slow
    # down the TIFF/JPEG master export path, which must never fall behind
    # capture.


@dataclass
class PathsConfig(Persisted):
    exiftool: str = ""  # empty = search the PATH automatically


@dataclass
class ThresholdsConfig(Persisted):
    disk_warn_gb: int = 10  # [1;500]
    disk_critical_gb: int = 2  # [1;100], must be < disk_warn_gb
    # E-15 — early-warning banner only, never a hard limit: exports queued
    # past this size still all run, just slower than they're arriving.
    export_queue_warn: int = 20  # [5;500]
    # Share of clipped sensor photosites (percent, in any one color channel)
    # above which the capture screen flags burnt highlights.
    highlight_clip_pct: float = 0.1  # [0.01;50]


@dataclass
class CsvConfig(Persisted):
    # Bounded by MAX_NAME_LENGTH_CEILING so a reload of an existing
    # inventory.csv (project.inventory.load_inventory, always permissive)
    # never rejects a name that was valid when imported under a looser
    # setting than whatever is configured now.
    max_name_length: int = MAX_NAME_LENGTH  # [10;MAX_NAME_LENGTH_CEILING]


@dataclass
class UpdatesConfig(Persisted):
    # Opt-in only (the one exception to the offline rule): when true,
    # a single `git fetch`-based check runs once at startup. Never
    # periodic, never silent about its result either way.
    check_enabled: bool = False


@dataclass
class CameraConfig(Persisted):
    # Opt-in only: when false, the camera package is never even imported.
    # Remote trigger + live view only, never full tethering.
    enabled: bool = False
    # Forced on connect and re-read to confirm it stuck: keeping capture on
    # the card (rather than the body's internal RAM) means a shot still
    # survives a dropped tether or a crash mid-download. The RAW is *also*
    # downloaded straight over the same PTP session right after the
    # trigger, into the campaign's watched folder — no second, gvfs-mounted
    # connection to the camera is opened for that, since the camera can
    # only hold one session at a time.
    capture_target: str = "card"
    # None = unlimited (throttled only by what the camera actually
    # delivers); otherwise one of LIVE_VIEW_FPS_CHOICES.
    live_view_fps: int | None = None
    live_view_opacity: float = 1.0  # [0.0;1.0]
    # Rig-dependent: a camera mounted upside-down over the negative (common
    # in a copy-stand setup) delivers an already-inverted preview — this
    # only ever affects the on-screen live view image, never the RAW
    # itself (the body writes that the same way regardless).
    live_view_rotate_180: bool = False
    # `master`: each new photo starts turned by 180 degrees (same habit as the live view).
    rotate_photos_180: bool = False
    # Where the collapsed vignette sits, as a fraction of the space it can
    # slide within (0.0 = flush against the left/top edge, 1.0 = flush
    # against the right/bottom) — `None` (default) means "the built-in
    # bottom-right corner", never overwritten until the operator actually
    # drags it once. Expanded mode is always centered regardless.
    live_view_x_fraction: float | None = None
    live_view_y_fraction: float | None = None
    # Width of the collapsed vignette as a fraction of the preview area, set
    # by stretching its edges; `None` keeps the built-in size.
    live_view_width_fraction: float | None = None
    # Centering aid drawn over the live view image: hidden by default.
    live_view_guide_visible: bool = False
    # "auto": full cross in master mode, cross otherwise.
    live_view_guide_symbol: str = "auto"  # one of LIVE_VIEW_GUIDE_SYMBOLS
    live_view_guide_color: str = "red"  # one of LIVE_VIEW_GUIDE_COLORS


LIVE_VIEW_FPS_CHOICES: tuple[int, ...] = (10, 15, 20, 25, 30)
LIVE_VIEW_GUIDE_SYMBOLS: tuple[str, ...] = ("auto", "full", "cross", "reticle", "dot")
LIVE_VIEW_GUIDE_COLORS: tuple[str, ...] = ("red", "yellow", "green", "cyan", "white")

SCANNER_MODES = ("keyboard", "serial")


@dataclass
class ScannerConfig(Persisted):
    """Hand scanner (barcode reader) setup, filled by the first-connection check.

    `section` omitted from `config.json` while untouched (`dumps_config`).
    """

    checked: bool = False
    mode: str = "keyboard"  # keyboard | serial (reserved)
    prefix_key: str = ""  # key seen at the last check ("F2") or empty
    layout: str = ""  # keyboard layout identifier at the last check
    checked_at: str = ""  # ISO date of the last successful check
    device: str = ""  # free text (VID:PID or name), informative only


@dataclass
class CampaignCopyConfig(Persisted):
    # Last choices of "Export results…". An empty list means the default selection.
    destination: str = ""
    groups: list[str] = field(default_factory=list)


@dataclass
class GlobalConfig(Persisted):
    schema_version: int = SCHEMA_VERSION
    general: GeneralConfig = field(default_factory=GeneralConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    processing: ProcessingConfig = field(default_factory=ProcessingConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    thresholds: ThresholdsConfig = field(default_factory=ThresholdsConfig)
    csv: CsvConfig = field(default_factory=CsvConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    scanner: ScannerConfig = field(default_factory=ScannerConfig)
    campaign_copy: CampaignCopyConfig = field(default_factory=CampaignCopyConfig)
    # context -> action -> key string (e.g. "R", "Ctrl+N"). Deliberately kept
    # a plain dict here rather than validated against the allowed key class:
    # that check needs Qt (scanassistant.gui.shortcuts), and this module has
    # no PySide6 dependency. Missing/invalid entries fall back to the
    # built-in default wherever the GUI actually reads this map.
    shortcuts: dict[str, dict[str, str]] = field(default_factory=dict)

    def validate(self) -> None:
        """Checks the normative bounds. Raises `ValueError` otherwise."""
        if not 1 <= self.processing.workers <= 4:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="processing.workers",
                    rule=msg("msg.value.within", low=1, high=4),
                )
            )
        if not 1 <= self.processing.positive_finalize_workers <= 4:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="processing.positive_finalize_workers",
                    rule=msg("msg.value.within", low=1, high=4),
                )
            )
        if not 1 <= self.thresholds.disk_warn_gb <= 500:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="thresholds.disk_warn_gb",
                    rule=msg("msg.value.within", low=1, high=500),
                )
            )
        if not 1 <= self.thresholds.disk_critical_gb <= 100:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="thresholds.disk_critical_gb",
                    rule=msg("msg.value.within", low=1, high=100),
                )
            )
        if not self.thresholds.disk_critical_gb < self.thresholds.disk_warn_gb:
            raise ValueError(msg("msg.config.disk_order"))
        if not 5 <= self.thresholds.export_queue_warn <= 500:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="thresholds.export_queue_warn",
                    rule=msg("msg.value.within", low=5, high=500),
                )
            )
        if not 0.01 <= self.thresholds.highlight_clip_pct <= 50:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="thresholds.highlight_clip_pct",
                    rule=msg("msg.value.within", low=0.01, high=50),
                )
            )
        if self.ui.brightness not in {"normal", "dimmed", "minimal"}:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="ui.brightness",
                    rule=msg("msg.value.one_of", choices="normal, dimmed, minimal"),
                )
            )
        if self.ui.language not in LANGUAGES:
            # An unknown language never keeps the application from starting.
            self.ui.language = "en"
        if not 10 <= self.csv.max_name_length <= MAX_NAME_LENGTH_CEILING:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="csv.max_name_length",
                    rule=msg("msg.value.within", low=10, high=MAX_NAME_LENGTH_CEILING),
                )
            )
        if len(self.general.recent_projects) > MAX_RECENT_PROJECTS:
            raise ValueError(
                f"general.recent_projects must contain at most {MAX_RECENT_PROJECTS} entries"
            )
        if not isinstance(self.shortcuts, dict) or not all(
            isinstance(actions, dict) and all(isinstance(v, str) for v in actions.values())
            for actions in self.shortcuts.values()
        ):
            raise ValueError("shortcuts must be a mapping of context -> action -> key string")
        if self.camera.capture_target not in {"card", "sdram"}:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="camera.capture_target",
                    rule=msg("msg.value.one_of", choices="card, sdram"),
                )
            )
        if (
            self.camera.live_view_fps is not None
            and self.camera.live_view_fps not in LIVE_VIEW_FPS_CHOICES
        ):
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="camera.live_view_fps",
                    rule=msg("msg.value.one_of", choices=f"None, {LIVE_VIEW_FPS_CHOICES}"),
                )
            )
        if not 0.0 <= self.camera.live_view_opacity <= 1.0:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="camera.live_view_opacity",
                    rule=msg("msg.value.within", low=0.0, high=1.0),
                )
            )
        width_fraction = self.camera.live_view_width_fraction
        if width_fraction is not None and not (
            isinstance(width_fraction, (int, float)) and 0.0 < width_fraction <= 1.0
        ):
            # A remembered size is only a convenience: a bad value is dropped (default
            # size) rather than refused, so it can never keep the application from starting.
            self.camera.live_view_width_fraction = None
        if self.camera.live_view_guide_symbol not in LIVE_VIEW_GUIDE_SYMBOLS:
            symbols = ", ".join(LIVE_VIEW_GUIDE_SYMBOLS)
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="camera.live_view_guide_symbol",
                    rule=msg("msg.value.one_of", choices=symbols),
                )
            )
        if self.camera.live_view_guide_color not in LIVE_VIEW_GUIDE_COLORS:
            colors = ", ".join(LIVE_VIEW_GUIDE_COLORS)
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="camera.live_view_guide_color",
                    rule=msg("msg.value.one_of", choices=colors),
                )
            )
        if self.scanner.mode not in SCANNER_MODES:
            raise ValueError(
                msg(
                    "msg.config.rule",
                    key="scanner.mode",
                    rule=msg("msg.value.one_of", choices=", ".join(SCANNER_MODES)),
                )
            )
        if not isinstance(self.campaign_copy.destination, str):
            raise ValueError("campaign_copy.destination must be a string")
        if not isinstance(self.campaign_copy.groups, list) or not all(
            isinstance(g, str) for g in self.campaign_copy.groups
        ):
            raise ValueError("campaign_copy.groups must be a list of strings")
        for key in ("prefix_key", "layout", "checked_at", "device"):
            if not isinstance(getattr(self.scanner, key), str):
                raise ValueError(f"scanner.{key} must be a string")
        if not isinstance(self.scanner.checked, bool):
            raise ValueError("scanner.checked must be a boolean")


def config_dir() -> Path:
    return Path(platformdirs.user_config_dir(APP_NAME))


def config_path() -> Path:
    return config_dir() / "config.json"


def _upgrade(data: dict, path: Path) -> dict:
    """Brings `data` to the current schema; a newer file is read tolerantly.

    Unlike `campaign.json`, a `config.json` stamped newer than this version
    is not refused: these are the workstation's own preferences, and
    refusing would keep the application from starting on a machine with no
    terminal. Known fields are read, unknown ones are kept and written
    back, and the file's own (newer) stamp is preserved so the newer
    version still recognizes its file.
    """
    try:
        return MIGRATIONS.upgrade(data)
    except SchemaTooNewError as exc:
        _logger.warning(
            "%s: schema version %d is newer than the supported %d; read tolerantly, "
            "unknown fields kept",
            path,
            exc.found,
            exc.supported,
        )
        return data
    except SchemaError as exc:
        raise ValueError(f"config.json: {exc}") from exc


def read_config_file(path: Path) -> GlobalConfig:
    """Strict read of a file the operator chose to import: any defect raises `ValueError`."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config.json: top level must be a JSON object")
    try:
        config = _from_dict(_upgrade(data, path), Reader(path))
        config.validate()
    except TypeError as exc:
        raise ValueError(f"config.json: {exc}") from exc
    return config


def load_config(path: Path | None = None) -> GlobalConfig:
    """Loads the workstation's `config.json`; returns defaults if absent.

    A damaged file never keeps the application from starting: each invalid
    value or section goes back to its default, the others are kept, and the
    original is copied aside before anything can rewrite it.
    """
    path = path or config_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return GlobalConfig()
    except OSError as exc:
        _logger.warning("%s cannot be read (%s): default settings used", path, exc)
        return GlobalConfig()
    config, problems = _read_tolerant(raw, path, Reader(path))
    if problems:
        for problem in problems:
            _logger.warning("%s: %s; default used", path, problem)
        _keep_original(path, raw)
    return config


def peek_language(path: Path | None = None) -> str:
    """Screen language of the configuration, read without touching or reporting anything."""
    path = path or config_path()
    try:
        raw = path.read_bytes()
        return _read_tolerant(raw, path, _QuietReader(path))[0].ui.language
    except OSError:
        return DEFAULT_LANGUAGE


class _QuietReader(Reader):
    """Reader of the check before writing: nothing to report a second time."""

    def report(self, path: str) -> None:
        pass


def _read_tolerant(raw: bytes, path: Path, reader: Reader) -> tuple[GlobalConfig, list[str]]:
    """The settings readable from `raw`, and what had to be replaced by defaults."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        return GlobalConfig(), [f"unreadable JSON ({exc})"]
    if not isinstance(data, dict):
        return GlobalConfig(), ["top level is not an object"]

    problems: list[str] = []
    try:
        data = MIGRATIONS.upgrade(data)
    except SchemaTooNewError:
        if not isinstance(reader, _QuietReader):
            _upgrade(data, path)  # says that a newer file is read tolerantly
    except SchemaError as exc:
        problems.append(str(exc))
        data = {**data, "schema_version": SCHEMA_VERSION}

    clean = dict(data)
    defaults = GlobalConfig()
    for name in _GLOBAL_KEYS - {"schema_version", "shortcuts"}:
        if name not in data:
            continue
        if isinstance(data[name], dict):
            cls = type(getattr(defaults, name))
            clean[name] = _clean_section(name, cls, data[name], problems)
        else:
            problems.append(f"{name}: not an object")
            del clean[name]
    if "shortcuts" in data:
        clean["shortcuts"] = _clean_shortcuts(data["shortcuts"], problems)

    try:
        config = _from_dict(clean, reader)
        config.validate()
    except (ValueError, TypeError) as exc:
        return GlobalConfig(), [*problems, str(exc)]
    return config, problems


def _matching(value: Any, hint: Any) -> tuple[bool, Any]:
    """Whether `value` has the annotated type `hint`, with the value to use."""
    origin = get_origin(hint)
    if origin in (Union, UnionType):
        for option in get_args(hint):
            if option is type(None):
                if value is None:
                    return True, None
            elif (match := _matching(value, option))[0]:
                return match
        return False, value
    if hint is int:
        if isinstance(value, float) and value.is_integer():
            return True, int(value)
        return type(value) is int, value
    if hint is float:
        return type(value) in (int, float), value
    return isinstance(value, origin or hint), value


# Repaired by `validate()` itself, without a warning.
_SELF_REPAIRING = {("camera", "live_view_width_fraction"), ("ui", "language")}
# Bounded by one another: tried together before each on its own.
_LINKED_KEYS = ("disk_warn_gb", "disk_critical_gb")


def _fits(section: str, values: dict[str, Any]) -> bool:
    candidate = GlobalConfig()
    for key, value in values.items():
        setattr(getattr(candidate, section), key, value)
    try:
        candidate.validate()
    except (ValueError, TypeError):
        return False
    return True


def _clean_section(name: str, cls: type, section: dict, problems: list[str]) -> dict:
    """`section` without the known values of the wrong type or out of bounds."""
    hints = get_type_hints(cls)
    hints.pop("unknown_fields", None)
    kept = {k: v for k, v in section.items() if k not in hints}
    typed: dict[str, Any] = {}
    for key, hint in hints.items():
        if key not in section:
            continue
        value = section[key]
        if (name, key) in _SELF_REPAIRING:
            typed[key] = value
            continue
        matches, value = _matching(value, hint)
        if not matches:
            problems.append(f"{name}.{key}: {value!r} has the wrong type")
            continue
        if get_origin(hint) is list:
            items = [item for item in value if isinstance(item, str)]
            if key == "recent_projects":
                items = items[:MAX_RECENT_PROJECTS]
            if items != value:
                problems.append(f"{name}.{key}: invalid entries dropped")
                value = items
        typed[key] = value

    if _fits(name, typed):
        return {**kept, **typed}
    units = [{k: typed[k] for k in _LINKED_KEYS if k in typed}]
    units += [{k: v} for k, v in typed.items() if k not in _LINKED_KEYS]
    accepted: dict[str, Any] = {}
    for unit in filter(None, units):
        if _fits(name, {**accepted, **unit}):
            accepted.update(unit)
            continue
        for key, value in unit.items():
            if _fits(name, {**accepted, key: value}):
                accepted[key] = value
            else:
                problems.append(f"{name}.{key}: {value!r} is not allowed")
    return {**kept, **accepted}


def _clean_shortcuts(value: Any, problems: list[str]) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        problems.append("shortcuts: not an object")
        return {}
    cleaned: dict[str, dict[str, str]] = {}
    for context, actions in value.items():
        if isinstance(actions, dict):
            cleaned[context] = {a: k for a, k in actions.items() if isinstance(k, str)}
        if cleaned.get(context) != actions:
            problems.append(f"shortcuts.{context}: invalid entries dropped")
    return cleaned


def _keep_original(path: Path, raw: bytes) -> bool:
    """Copies a damaged file aside, once per content; never overwrites a copy."""
    for number in range(1, 21):
        suffix = ".invalid.bak" if number == 1 else f".invalid-{number}.bak"
        backup = path.with_name(path.name + suffix)
        try:
            if backup.exists():
                if backup.read_bytes() == raw:
                    return True
                continue
            atomic_write_bytes(backup, raw)
        except OSError as exc:
            _logger.warning("%s: damaged file not copied aside (%s)", path, exc)
            return False
        _logger.warning("%s: damaged file copied to %s", path, backup.name)
        return True
    return True  # twenty earlier copies: the first originals are all there


def _original_is_safe(path: Path) -> bool:
    """Whether writing over `path` loses nothing that is not kept elsewhere."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not _read_tolerant(raw, path, _QuietReader(path))[1]:
        return True
    return _keep_original(path, raw)


def save_config(config: GlobalConfig, path: Path | None = None) -> None:
    """Writes `config.json` atomically."""
    config.validate()
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not _original_is_safe(path):
        _logger.warning("%s not rewritten: the damaged original could not be kept", path)
        return
    atomic_write_text(path, dumps_config(config))


_OMITTED_AT_DEFAULT_CAMERA_KEYS = (
    "live_view_guide_visible",
    "live_view_guide_symbol",
    "live_view_guide_color",
    "live_view_width_fraction",
    "rotate_photos_180",
)

_OMITTED_AT_DEFAULT_THRESHOLDS_KEYS = ("highlight_clip_pct",)

_OMITTED_AT_DEFAULT_UI_KEYS = (
    "equal_margins",
    "stitching_views_folder",
    "show_postprocessing",
    "veil_until_framed",
)


# Centering symbols that 1.25.0 refuses, at the price of not starting: written
# as its "cross", the real choice in a key it ignores and writes back.
_GUIDE_STYLE_KEY = "live_view_guide_style"
_GUIDE_STYLES = ("full", "cross")


def _restore_guide_style(data: dict) -> dict:
    camera = data.get("camera")
    if not isinstance(camera, dict) or _GUIDE_STYLE_KEY not in camera:
        return data
    camera = dict(camera)
    style = camera.pop(_GUIDE_STYLE_KEY)
    # A symbol changed by an older version since then wins over the kept choice.
    if style in _GUIDE_STYLES and camera.get("live_view_guide_symbol", "cross") == "cross":
        camera["live_view_guide_symbol"] = style
    return {**data, "camera": camera}


# Versions up to 1.26.1 accept "en" only, and 1.25.0 does not start otherwise: the chosen
# language is written in a key they ignore and write back.
_LANGUAGE_KEY = "display_language"


def _restore_language(data: dict) -> dict:
    ui = data.get("ui")
    if not isinstance(ui, dict) or _LANGUAGE_KEY not in ui:
        return data
    ui = dict(ui)
    chosen = ui.pop(_LANGUAGE_KEY)
    if chosen in LANGUAGES and ui.get("language", "en") == "en":
        ui["language"] = chosen
    return {**data, "ui": ui}


def dumps_config(config: GlobalConfig) -> str:
    """JSON text of `config` (unknown keys of a newer version included)."""
    data = to_plain(config)
    if data["scanner"] == to_plain(ScannerConfig()):
        # Absent from files written before the section existed: rewritten as is.
        del data["scanner"]
    if data["campaign_copy"] == to_plain(CampaignCopyConfig()):
        del data["campaign_copy"]
    camera_defaults = to_plain(CameraConfig())
    for key in _OMITTED_AT_DEFAULT_CAMERA_KEYS:
        # Same reason: an untouched centering symbol leaves older files as they were.
        if data["camera"].get(key) == camera_defaults[key]:
            del data["camera"][key]
    ui_defaults = to_plain(UiConfig())
    for key in _OMITTED_AT_DEFAULT_UI_KEYS:
        if data["ui"].get(key) == ui_defaults[key]:
            del data["ui"][key]
    symbol = data["camera"].get("live_view_guide_symbol")
    if symbol in _GUIDE_STYLES:
        data["camera"][_GUIDE_STYLE_KEY] = symbol
        data["camera"]["live_view_guide_symbol"] = "cross"
    if data["ui"]["language"] != "en":
        data["ui"][_LANGUAGE_KEY] = data["ui"]["language"]
        data["ui"]["language"] = "en"
    thresholds_defaults = to_plain(ThresholdsConfig())
    for key in _OMITTED_AT_DEFAULT_THRESHOLDS_KEYS:
        if data["thresholds"].get(key) == thresholds_defaults[key]:
            del data["thresholds"][key]
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


_GLOBAL_KEYS = frozenset(
    {
        "schema_version", "general", "ui", "processing", "paths", "thresholds", "csv",
        "updates", "camera", "scanner", "campaign_copy", "shortcuts",
    }
)  # fmt: skip


def _from_dict(data: dict, reader: Reader | None = None) -> GlobalConfig:
    reader = reader or Reader("config.json")
    data = _restore_language(_restore_guide_style(data))
    config = GlobalConfig(
        schema_version=data.get("schema_version", SCHEMA_VERSION),
        general=reader.build(GeneralConfig, data.get("general", {}), "general"),
        ui=reader.build(UiConfig, data.get("ui", {}), "ui"),
        processing=reader.build(ProcessingConfig, data.get("processing", {}), "processing"),
        paths=reader.build(PathsConfig, data.get("paths", {}), "paths"),
        thresholds=reader.build(ThresholdsConfig, data.get("thresholds", {}), "thresholds"),
        csv=reader.build(CsvConfig, data.get("csv", {}), "csv"),
        updates=reader.build(UpdatesConfig, data.get("updates", {}), "updates"),
        camera=reader.build(CameraConfig, data.get("camera", {}), "camera"),
        scanner=reader.build(ScannerConfig, data.get("scanner", {}), "scanner"),
        campaign_copy=reader.build(
            CampaignCopyConfig, data.get("campaign_copy", {}), "campaign_copy"
        ),
        shortcuts=data.get("shortcuts", {}),
    )
    for key, value in data.items():
        if key not in _GLOBAL_KEYS:
            config.unknown_fields[key] = value
            reader.report(key)
    return config
