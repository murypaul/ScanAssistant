"""Model, validation, and persistence for `campaign.json`.

This module also handles campaign creation/opening
(`create_campaign`, `open_campaign`), tying together `layout`,
`inventory`, `state`, and `journal`.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from scanassistant.core.fs import FileSystem, RealFileSystem
from scanassistant.core.naming import (
    CharTransform,
    CounterConfig,
    FileSafe,
    NamingContext,
    NamingError,
    NamingTemplate,
    is_series_name,
    name_base,
    render,
)
from scanassistant.core.recovery import entries_of_image, read_journal_entries
from scanassistant.i18n import msg
from scanassistant.imaging import framing
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.project.errors import (
    InvalidCampaignError,
    InvalidCsvError,
    MissingInventoryError,
)
from scanassistant.project.inventory import (
    MAX_NAME_LENGTH,
    NAME_ALIASES,
    SOURCE_FILE_COLUMN,
    STATUS_COLUMN,
    Inventory,
    import_csv,
    load_inventory,
)
from scanassistant.project.layout import CampaignPaths, create_campaign_tree
from scanassistant.project.state import ProjectState, load_state, save_state
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.persistence import (
    Persisted,
    Reader,
    SchemaError,
    SchemaMigrations,
    SchemaTooNewError,
    to_plain,
)

SCHEMA_VERSION = 1
_UNTAKEN = ["todo", ""]  # status and source file of a row with no photo

# Steps bringing an older `campaign.json` to `SCHEMA_VERSION`; none yet.
MIGRATIONS = SchemaMigrations(SCHEMA_VERSION)

MODE_FULL = "full"
MODE_NEGATIVE = "negative"
MODE_SIMPLE = "simple"
MODE_MASTER = "master"
MODE_BOOK = "book"
BOOK_DIGITS = (3, 4)
# `full` is the former spelling of `negative`: still read, and written back as
# it was read. A new negative campaign is written `negative`.
CAMPAIGN_MODES = (MODE_FULL, MODE_NEGATIVE, MODE_SIMPLE, MODE_MASTER, MODE_BOOK)


def is_negative(mode: str) -> bool:
    """True for the inverted-positive mode, under either of its two spellings."""
    return mode in (MODE_FULL, MODE_NEGATIVE)


DEFAULT_RAW_EXTENSIONS = [".nef", ".nrw", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".orf", ".rw2"]

_INVALID_FOLDER_NAME_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


@dataclass
class EquipmentConfig(Persisted):
    camera_body: str = ""
    lens: str = ""
    column_height_cm: float | None = None


@dataclass
class CaptureConfig(Persisted):
    watched_folder: str = ""
    extensions: list[str] = field(default_factory=lambda: list(DEFAULT_RAW_EXTENSIONS))
    stabilization_delay_s: float = 2.0
    stabilization_timeout_s: int = 120
    watch_mode: str = "auto"  # auto | native | polling
    verify_checksum: bool = True
    # Filename suffixes to ignore in the watched folder, on top of the
    # built-in ones (watcher.monitor.IGNORED_NAME_SUFFIXES) — never a
    # replacement for them. For camera/card software producing junk-file
    # patterns the built-in list doesn't already know about.
    extra_ignored_suffixes: list[str] = field(default_factory=list)


NAMING_SOURCES = ("csv", "idno")
DEFAULT_IDNO_TEMPLATE = "{idno}-###"
DEFAULT_CHART_TEMPLATE = "{idno}-000"
IDNO_COLUMN = "idno"
KIND_COLUMN = "kind"
MAX_REGEX_LENGTH = 200
_IDNO_FIELD = "idno"
# `naming` keys written only when `source` is "idno": a CSV campaign's
# `campaign.json` stays byte for byte what earlier versions wrote.
_IDNO_NAMING_KEYS = (
    "source", "template", "counter_start", "transforms", "idno_pattern", "chart_template",
)  # fmt: skip
# Idnos tried against the chart template to prove it never reads as a series name.
_CHART_PROBE_IDNOS = ("A", "2024.5.4", "X-001", "1", "0")


def _default_transforms() -> list[dict[str, Any]]:
    return [{"old": ".", "new": "_"}]


@dataclass
class NamingConfig(Persisted):
    csv_column: str = "filename"
    # "csv": names come from the inventory CSV. "idno": names are built from
    # the idno of the label read before each series (`template`), no CSV.
    # The keys below only matter for "idno" and are never written for "csv".
    source: str = "csv"
    template: str = DEFAULT_IDNO_TEMPLATE
    counter_start: int = 1
    # Items `{old, new, regex, scope, fields}` as `CharTransform`; kept as
    # read (unknown item keys included), built by `build_transforms`.
    transforms: list[dict[str, Any]] = field(default_factory=_default_transforms)
    idno_pattern: str = ""
    chart_template: str = DEFAULT_CHART_TEMPLATE
    # Posé par `Campaign` en mode Livre (jamais écrit) : la cote tapée devient un nom.
    cote_names = False

    def build_template(self) -> NamingTemplate:
        """Name formula with its counter starting at `counter_start`."""
        return _build_template(self, "naming.template", self.template)

    def build_chart_template(self) -> NamingTemplate:
        return _build_chart_template(self.chart_template)

    def build_transforms(self) -> tuple[CharTransform, ...]:
        built = _build_transforms(self.transforms)
        if not self.cote_names:
            return built
        # Livre : seule la cote devient un nom. Les remplacements de l'opérateur passent
        # d'abord, dans l'ordre où ils s'appliquent à elle, puis ce qui reste refusé.
        return (
            *(t for t in built if t.scope == "field"),
            *(replace(t, scope="field", fields=()) for t in built if t.scope == "name"),
            FileSafe(),
        )


@dataclass
class FramingConfig(Persisted):
    enabled: bool = True
    default_orientation: str = "horizontal"  # horizontal | vertical
    margin_pct: float = 2.0
    # Originally calibrated against 2024_5_1's journal under the *original*
    # Otsu-based detector. **Superseded**: the
    # detector itself was replaced (GrabCut, `imaging.framing.detect_frame`)
    # after confirming Otsu systematically under-crops (excludes the
    # negative's own unexposed border) — re-measured on the same campaign's
    # 120 real auto/manual pairs under the new detector.
    # `reliable_threshold` (0.93, unchanged — the value happens to still
    # fit): the "reliable" bucket now covers 98% of images (vs. 15% before)
    # at a *better* median accuracy (IoU 0.93 vs 0.89) — raising it further
    # was measured to cost review-queue volume for no accuracy gain (IoU
    # flat across [0.90, 0.98] on real data). `review_threshold` raised
    # 0.60 → 0.85: GrabCut's confidence distribution sits much higher
    # overall (p10 ≈ 0.95 on real data) than Otsu's did, so 0.60 would now
    # essentially never trigger the "impossible" safety net at all.
    reliable_threshold: float = 0.93
    review_threshold: float = 0.85
    max_deskew_deg: float = 5.0
    # Deprecated, Otsu-specific (the Otsu-based detector was retired) —
    # kept only so an existing campaign.json with this key still loads;
    # `imaging.framing.detect_frame` no longer reads it.
    threshold_bias: int = 0
    # Capture-time detection quality/time budget
    # (`imaging.framing.BUDGET_TIERS_S`) — one of the defined tiers in
    # seconds (currently 2/3/4/5/7/10/15); an unrecognized value falls back
    # to the nearest tier at or below it, or the cheapest tier if lower
    # than all of them (`imaging.framing.budget_to_params`).
    detection_budget_s: float = 4.0
    size_mode: str = "native"  # native | fixed
    final_dimensions_px: list[int] = field(default_factory=lambda: [6016, 4016])


JPEG_SUBSAMPLINGS = ("4:4:4", "4:2:0")
DEFAULT_ASSEMBLY_TEMPLATE = "{idno}-000"
_ASSEMBLY_FIELD = "master.assembly.template"


@dataclass
class AssemblyConfig(Persisted):
    """Obverse + reverse view of an object (`imaging.assembly`)."""

    enabled: bool = False
    template: str = DEFAULT_ASSEMBLY_TEMPLATE
    quality: int = 90  # JPEG quality of the assembled view
    blend_seam: bool = True  # even out the background where the two faces meet


@dataclass
class MasterConfig(Persisted):
    """Settings of the `master` mode; written to `campaign.json` only in that mode."""

    # Side of the initial square frame, % of the short side of the developed image.
    square_side_pct: float = 100.0
    jpeg_subsampling: str = "4:4:4"  # 4:4:4 | 4:2:0
    # The square frame is centered on the coin found in each new image, its side
    # following the coin (see `coin_margin_pct`). `square_side_pct` then only sizes
    # the first frame, before any coin has been found.
    auto_center: bool = True
    # Margin on each side of the coin, % of its diameter: side = diameter x (1 + 2 x margin).
    coin_margin_pct: float = 10.0
    assembly: AssemblyConfig = field(default_factory=AssemblyConfig)


@dataclass
class TiffExportConfig(Persisted):
    enabled: bool = True
    bits: int = 16  # 8 | 16
    compression: str = "lzw"  # none | lzw
    colorspace: str = "srgb"  # srgb | gray


@dataclass
class JpegMasterExportConfig(Persisted):
    enabled: bool = True
    quality: int = 92
    long_edge_px: int = 0  # 0 = full size


@dataclass
class JpegPositiveExportConfig(Persisted):
    enabled: bool = True
    quality: int = 90
    long_edge_px: int = 0  # 0 = full size
    horizontal_flip: bool = True
    suffix: str = "-POS"  # appended to <NAME> in JPEG_POSITIVE/<NAME><suffix>.jpg


@dataclass
class ExportsConfig(Persisted):
    tiff: TiffExportConfig = field(default_factory=TiffExportConfig)
    jpeg_master: JpegMasterExportConfig = field(default_factory=JpegMasterExportConfig)
    jpeg_positive: JpegPositiveExportConfig = field(default_factory=JpegPositiveExportConfig)


@dataclass
class IptcConfig(Persisted):
    creator: str = ""
    institution: str = ""
    copyright: str = ""
    collection: str = ""
    keywords: list[str] = field(default_factory=list)


@dataclass
class OptionsConfig(Persisted):
    raw_xmp_sidecar: bool = True
    error_beep: bool = False


@dataclass
class ImagingConfig(Persisted):
    # `rawpy.postprocess(user_wb=...)` multipliers [R, G1, B, G2], normalized
    # to G=1.0 — picked once by the operator from a neutral point in the
    # session (light table background) and reused for every development
    # instead of the camera's own per-shot white balance, which drifts since
    # the scene is otherwise constant across the session. None = camera
    # white balance (`use_camera_wb=True`), the previous unconditional
    # behavior.
    white_balance: list[float] | None = None


@dataclass
class BookConfig(Persisted):
    digits: int = BOOK_DIGITS[0]  # digits of a page number: 3, or 4 for a large register


@dataclass
class Campaign(Persisted):
    name: str
    schema_version: int = SCHEMA_VERSION
    description: str = ""
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    operator: str = ""
    institution: str = ""
    media_type: str = "photo_negative"
    negative_format: str = ""
    # "negative": crop detection + positive + TIFF/JPEG exports (the original
    # behavior, formerly written "full"). "simple": watch → stabilize → assign name → move the RAW
    # as-is, nothing else — enforced by validate() forcing framing/exports
    # off below rather than trusting every caller to have set them
    # consistently. "master": TIFF + JPEG master of an object, no inversion,
    # square frame carried over from one image to the next. "full" is still
    # read as "negative" (see `CAMPAIGN_MODES`).
    mode: str = MODE_NEGATIVE  # negative | simple | master | book (| full, read only)
    equipment: EquipmentConfig = field(default_factory=EquipmentConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    naming: NamingConfig = field(default_factory=NamingConfig)
    framing: FramingConfig = field(default_factory=FramingConfig)
    exports: ExportsConfig = field(default_factory=ExportsConfig)
    iptc: IptcConfig = field(default_factory=IptcConfig)
    options: OptionsConfig = field(default_factory=OptionsConfig)
    imaging: ImagingConfig = field(default_factory=ImagingConfig)
    # Written only when `mode` is "master" (`_to_dict`).
    master: MasterConfig = field(default_factory=MasterConfig)
    # Written only when `mode` is "book" (`_to_dict`). "book": RAW only, like
    # "simple", named page by page from the call number of the register.
    book: BookConfig = field(default_factory=BookConfig)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name not in ("mode", "naming"):
            return
        naming = self.__dict__.get("naming")
        book = self.__dict__.get("mode") == MODE_BOOK
        if isinstance(naming, NamingConfig) and naming.cote_names != book:
            naming = replace(naming)  # l'objet peut être partagé avec une autre campagne
            naming.cote_names = book
            super().__setattr__("naming", naming)

    def validate(self) -> None:
        """Validates `campaign.json`. Raises `InvalidCampaignError` (E-10)."""
        if self.schema_version != SCHEMA_VERSION:
            raise InvalidCampaignError(
                "schema_version", msg("msg.value.unsupported_schema", version=self.schema_version)
            )
        if not self.name or _INVALID_FOLDER_NAME_CHARS.search(self.name):
            raise InvalidCampaignError("name", msg("msg.value.folder_name", name=self.name))

        if not isinstance(self.mode, str) or self.mode not in CAMPAIGN_MODES:
            raise InvalidCampaignError(
                "mode",
                msg("msg.value.one_of_got", choices=", ".join(CAMPAIGN_MODES), value=self.mode),
            )
        if self.mode == MODE_MASTER:
            _validate_master(self)
        if self.mode == MODE_BOOK:
            if self.naming.source != "idno":
                raise InvalidCampaignError(
                    "naming.source", msg("msg.book.idno_required", value=self.naming.source)
                )
            if type(self.book.digits) is not int or self.book.digits not in BOOK_DIGITS:
                raise InvalidCampaignError(
                    "book.digits",
                    msg("msg.value.one_of_got", choices="3, 4", value=self.book.digits),
                )
        if self.mode in (MODE_SIMPLE, MODE_BOOK):
            if self.framing.enabled:
                raise InvalidCampaignError(
                    "framing.enabled", msg("msg.value.false_when_mode", mode=self.mode)
                )
            if (
                self.exports.tiff.enabled
                or self.exports.jpeg_master.enabled
                or self.exports.jpeg_positive.enabled
            ):
                key = (
                    "msg.book.no_exports"
                    if self.mode == MODE_BOOK
                    else "msg.value.simple_no_exports"
                )
                raise InvalidCampaignError("exports", msg(key))

        if self.capture.watch_mode not in {"auto", "native", "polling"}:
            raise InvalidCampaignError(
                "capture.watch_mode",
                msg(
                    "msg.value.one_of_got",
                    choices="auto, native, polling",
                    value=self.capture.watch_mode,
                ),
            )
        if not self.capture.extensions:
            raise InvalidCampaignError("capture.extensions", msg("msg.value.not_empty"))
        for ext in self.capture.extensions:
            if not ext.startswith("."):
                raise InvalidCampaignError(
                    "capture.extensions", msg("msg.value.extension_dot", extension=ext)
                )
        for suffix in self.capture.extra_ignored_suffixes:
            if not suffix:
                raise InvalidCampaignError(
                    "capture.extra_ignored_suffixes", msg("msg.value.suffixes_not_empty")
                )
            if suffix.lower() in {ext.lower() for ext in self.capture.extensions}:
                raise InvalidCampaignError(
                    "capture.extra_ignored_suffixes",
                    msg("msg.value.suffix_is_raw", suffix=suffix),
                )
        if not 0.5 <= self.capture.stabilization_delay_s <= 30:
            raise InvalidCampaignError(
                "capture.stabilization_delay_s", msg("msg.value.within", low=0.5, high=30)
            )
        if not 10 <= self.capture.stabilization_timeout_s <= 3600:
            raise InvalidCampaignError(
                "capture.stabilization_timeout_s", msg("msg.value.within", low=10, high=3600)
            )

        if not self.naming.csv_column:
            raise InvalidCampaignError("naming.csv_column", msg("msg.value.not_empty"))
        _validate_naming(self.naming)

        if self.framing.size_mode not in {"native", "fixed"}:
            raise InvalidCampaignError(
                "framing.size_mode",
                msg("msg.value.one_of_got", choices="native, fixed", value=self.framing.size_mode),
            )
        if self.framing.default_orientation not in {"horizontal", "vertical"}:
            raise InvalidCampaignError(
                "framing.default_orientation",
                msg("msg.value.one_of", choices="horizontal, vertical"),
            )
        if not 0 <= self.framing.margin_pct <= 20:
            raise InvalidCampaignError(
                "framing.margin_pct", msg("msg.value.within", low=0, high=20)
            )
        if not 0 <= self.framing.review_threshold < self.framing.reliable_threshold <= 1:
            raise InvalidCampaignError(
                "framing.reliable_threshold",
                msg("msg.value.thresholds_order"),
            )
        if not 0 <= self.framing.max_deskew_deg <= 15:
            raise InvalidCampaignError(
                "framing.max_deskew_deg", msg("msg.value.within", low=0, high=15)
            )
        if not -80 <= self.framing.threshold_bias <= 80:
            raise InvalidCampaignError(
                "framing.threshold_bias", msg("msg.value.within", low=-80, high=80)
            )
        if self.framing.detection_budget_s not in framing.BUDGET_TIERS_S:
            raise InvalidCampaignError(
                "framing.detection_budget_s",
                msg(
                    "msg.value.one_of_got",
                    choices=str(sorted(framing.BUDGET_TIERS_S)),
                    value=self.framing.detection_budget_s,
                ),
            )
        if len(self.framing.final_dimensions_px) != 2 or not all(
            512 <= v <= 20000 for v in self.framing.final_dimensions_px
        ):
            raise InvalidCampaignError("framing.final_dimensions_px", msg("msg.value.dimensions"))

        if self.exports.tiff.bits not in {8, 16}:
            raise InvalidCampaignError(
                "exports.tiff.bits", msg("msg.value.one_of", choices="8, 16")
            )
        if self.exports.tiff.compression not in {"none", "lzw"}:
            raise InvalidCampaignError(
                "exports.tiff.compression", msg("msg.value.one_of", choices="none, lzw")
            )
        if self.exports.tiff.colorspace not in {"srgb", "gray"}:
            raise InvalidCampaignError(
                "exports.tiff.colorspace", msg("msg.value.one_of", choices="srgb, gray")
            )

        for label, jpeg in (
            ("jpeg_master", self.exports.jpeg_master),
            ("jpeg_positive", self.exports.jpeg_positive),
        ):
            if not 1 <= jpeg.quality <= 100:
                raise InvalidCampaignError(
                    f"exports.{label}.quality", msg("msg.value.within", low=1, high=100)
                )
            if jpeg.long_edge_px != 0 and not 512 <= jpeg.long_edge_px <= 20000:
                raise InvalidCampaignError(
                    f"exports.{label}.long_edge_px",
                    msg("msg.value.zero_or_within", low=512, high=20000),
                )

        if _INVALID_FOLDER_NAME_CHARS.search(self.exports.jpeg_positive.suffix):
            raise InvalidCampaignError(
                "exports.jpeg_positive.suffix",
                msg("msg.value.path_separators"),
            )

        if self.imaging.white_balance is not None:
            if len(self.imaging.white_balance) != 4:
                raise InvalidCampaignError(
                    "imaging.white_balance", msg("msg.value.four_multipliers")
                )
            if not all(0.1 <= v <= 10 for v in self.imaging.white_balance):
                raise InvalidCampaignError(
                    "imaging.white_balance", msg("msg.value.multiplier_range")
                )


def _validate_master(self: Campaign) -> None:
    """E-10 unless a `master` campaign has its fixed framing and exports."""
    if not self.framing.enabled:
        raise InvalidCampaignError(
            "framing.enabled", msg("msg.value.true_when_mode", mode="master")
        )
    if self.framing.size_mode != "native":
        raise InvalidCampaignError(
            "framing.size_mode", msg("msg.value.value_when_mode", value="native", mode="master")
        )
    if not (self.exports.tiff.enabled and self.exports.jpeg_master.enabled):
        raise InvalidCampaignError("exports", msg("msg.value.master_exports"))
    if self.exports.jpeg_positive.enabled:
        raise InvalidCampaignError(
            "exports.jpeg_positive.enabled", msg("msg.value.false_when_mode", mode="master")
        )
    master = self.master
    _require_type("master.square_side_pct", master.square_side_pct, (int, float))
    if not 20 <= master.square_side_pct <= 100:
        raise InvalidCampaignError(
            "master.square_side_pct", msg("msg.value.within", low=20, high=100)
        )
    if not isinstance(master.jpeg_subsampling, str) or master.jpeg_subsampling not in (
        JPEG_SUBSAMPLINGS
    ):
        raise InvalidCampaignError(
            "master.jpeg_subsampling",
            msg(
                "msg.value.one_of_got",
                choices=", ".join(JPEG_SUBSAMPLINGS),
                value=master.jpeg_subsampling,
            ),
        )
    _require_type("master.auto_center", master.auto_center, bool)
    _require_type("master.coin_margin_pct", master.coin_margin_pct, (int, float))
    if not 0 <= master.coin_margin_pct <= 50:
        raise InvalidCampaignError(
            "master.coin_margin_pct", msg("msg.value.within", low=0, high=50)
        )
    assembly = master.assembly
    _require_type("master.assembly.enabled", assembly.enabled, bool)
    _require_type("master.assembly.blend_seam", assembly.blend_seam, bool)
    _require_type("master.assembly.quality", assembly.quality, int)
    if not 50 <= assembly.quality <= 100:
        raise InvalidCampaignError(
            "master.assembly.quality", msg("msg.value.within", low=50, high=100)
        )
    template = _parse_idno_template(_ASSEMBLY_FIELD, assembly.template, counters=0)
    if self.naming.source == "idno":
        _check_assembly_template(self.naming, template, assembly.enabled)
    elif assembly.enabled:
        raise InvalidCampaignError("master.assembly.enabled", msg("msg.value.needs_idno"))


def _check_assembly_template(naming: NamingConfig, assembly: NamingTemplate, enabled: bool) -> None:
    """The assembled view's name is never a series name, nor the chart's once it is enabled."""
    transforms = naming.build_transforms()
    series = naming.build_template()
    chart = naming.build_chart_template()
    for idno in _CHART_PROBE_IDNOS:
        context = NamingContext(values={_IDNO_FIELD: idno})
        try:
            name = render(assembly, context, transforms=transforms).name
            chart_name = render(chart, context, transforms=transforms).name
        except NamingError as exc:
            raise InvalidCampaignError(_ASSEMBLY_FIELD, exc.reason) from exc
        if is_series_name(series, name_base(idno, transforms), name):
            raise InvalidCampaignError(
                _ASSEMBLY_FIELD,
                msg("msg.value.series_name", name=name, idno=idno),
            )
        if enabled and name == chart_name:
            raise InvalidCampaignError(
                _ASSEMBLY_FIELD,
                msg("msg.value.chart_name", name=name, idno=idno),
            )


def _validate_naming(naming: NamingConfig) -> None:
    """E-10 on an invalid `naming` section; the idno settings only count for "idno"."""
    if not isinstance(naming.source, str) or naming.source not in NAMING_SOURCES:
        raise InvalidCampaignError(
            "naming.source",
            msg("msg.value.one_of_got", choices=", ".join(NAMING_SOURCES), value=naming.source),
        )
    if naming.source != "idno":
        return
    reserved = {STATUS_COLUMN, SOURCE_FILE_COLUMN, IDNO_COLUMN, KIND_COLUMN}
    if naming.csv_column.strip().lower() in reserved:
        raise InvalidCampaignError(
            "naming.csv_column", msg("msg.value.managed_column", columns=str(sorted(reserved)))
        )
    _require_type("naming.counter_start", naming.counter_start, int)
    if naming.counter_start < 1:
        raise InvalidCampaignError("naming.counter_start", msg("msg.value.at_least", low=1))
    naming.build_template()
    transforms = naming.build_transforms()
    _require_type("naming.idno_pattern", naming.idno_pattern, str)
    _check_regex("naming.idno_pattern", naming.idno_pattern)
    _check_chart_template(naming, transforms)


def _require_type(field_name: str, value: Any, kind: type | tuple[type, ...]) -> None:
    if (isinstance(value, bool) and kind is not bool) or not isinstance(value, kind):
        names = " or ".join(k.__name__ for k in (kind if isinstance(kind, tuple) else (kind,)))
        raise InvalidCampaignError(field_name, msg("msg.value.type_got", kind=names, value=value))


def _check_regex(field_name: str, pattern: str) -> None:
    if len(pattern) > MAX_REGEX_LENGTH:
        raise InvalidCampaignError(
            field_name, msg("msg.value.regex_too_long", max=MAX_REGEX_LENGTH)
        )
    try:
        re.compile(pattern)
    except re.error as exc:
        raise InvalidCampaignError(
            field_name, msg("msg.naming.invalid_regex", error=str(exc))
        ) from exc


def _parse_idno_template(field_name: str, pattern: Any, *, counters: int) -> NamingTemplate:
    """Parses a formula that holds `{idno}` and no other field, with `counters` counters."""
    _require_type(field_name, pattern, str)
    try:
        template = NamingTemplate(pattern)
    except NamingError as exc:
        raise InvalidCampaignError(field_name, exc.args[0]) from exc
    others = [label for label in template.field_labels if label != _IDNO_FIELD]
    if others:
        raise InvalidCampaignError(
            field_name, msg("msg.value.only_idno_field", fields=", ".join(others))
        )
    if _IDNO_FIELD not in template.field_labels:
        raise InvalidCampaignError(field_name, msg("msg.value.contains_idno"))
    if template.counter_count != counters:
        raise InvalidCampaignError(
            field_name, msg("msg.value.one_counter" if counters else "msg.value.no_counter")
        )
    return template


def _build_template(naming: NamingConfig, field_name: str, pattern: Any) -> NamingTemplate:
    _parse_idno_template(field_name, pattern, counters=1)
    return NamingTemplate(pattern, counters=(CounterConfig(start=naming.counter_start),))


def _build_chart_template(pattern: Any) -> NamingTemplate:
    return _parse_idno_template("naming.chart_template", pattern, counters=0)


def _build_transforms(items: Any) -> tuple[CharTransform, ...]:
    if not isinstance(items, list):
        raise InvalidCampaignError("naming.transforms", msg("msg.value.list"))
    built: list[CharTransform] = []
    for index, item in enumerate(items):
        where = f"naming.transforms[{index}]"
        if not isinstance(item, dict):
            raise InvalidCampaignError(where, msg("msg.value.object"))
        old, new = item.get("old"), item.get("new", "")
        regex, scope = item.get("regex", False), item.get("scope", "field")
        fields = item.get("fields", [])
        for key, value, kind in (
            ("old", old, str),
            ("new", new, str),
            ("regex", regex, bool),
            ("scope", scope, str),
        ):
            if not isinstance(value, kind):
                raise InvalidCampaignError(
                    f"{where}.{key}", msg("msg.value.type", kind=kind.__name__)
                )
        if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            raise InvalidCampaignError(f"{where}.fields", msg("msg.value.string_list"))
        if not old:
            raise InvalidCampaignError(f"{where}.old", msg("msg.value.not_empty"))
        if scope not in ("field", "name"):
            raise InvalidCampaignError(
                f"{where}.scope", msg("msg.value.one_of", choices="field, name")
            )
        try:
            transform = CharTransform(old, new, regex, scope, tuple(fields))
        except NamingError as exc:
            raise InvalidCampaignError(f"{where}.old", exc.reason) from exc
        try:
            transform.apply("")  # a replacement that does not compile only fails when applied
        except NamingError as exc:
            raise InvalidCampaignError(f"{where}.new", exc.reason) from exc
        built.append(transform)
    return tuple(built)


def _check_chart_template(naming: NamingConfig, transforms: tuple[CharTransform, ...]) -> None:
    """The chart name must never be a name the counter can give to a series."""
    chart = naming.build_chart_template()
    series = naming.build_template()
    for idno in _CHART_PROBE_IDNOS:
        try:
            name = render(chart, NamingContext(values={_IDNO_FIELD: idno}), transforms=transforms)
        except NamingError as exc:
            raise InvalidCampaignError("naming.chart_template", exc.reason) from exc
        if is_series_name(series, name_base(idno, transforms), name.name):
            raise InvalidCampaignError(
                "naming.chart_template",
                msg("msg.value.series_name", name=name.name, idno=idno),
            )


def load_campaign(path: Path) -> Campaign:
    """Loads and validates `campaign.json` (E-10 if invalid, blocks opening)."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:  # not JSON, or not even text
        raise InvalidCampaignError(
            path.name, msg("msg.value.invalid_json", error=str(exc))
        ) from exc
    if not isinstance(data, dict):
        raise InvalidCampaignError(path.name, msg("msg.value.top_level"))
    try:
        data = MIGRATIONS.upgrade(data)
    except SchemaTooNewError as exc:
        raise InvalidCampaignError(
            "schema_version",
            msg("msg.value.newer_version", found=exc.found, supported=exc.supported),
        ) from exc
    except SchemaError as exc:
        raise InvalidCampaignError("schema_version", str(exc)) from exc
    try:
        campaign = _from_dict(data, Reader(path))
        campaign.validate()
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise InvalidCampaignError(path.name, f"{type(exc).__name__}: {exc}") from exc
    return campaign


def save_campaign(campaign: Campaign, path: Path) -> None:
    """Writes `campaign.json` atomically."""
    campaign.validate()
    atomic_write_text(
        Path(path), json.dumps(_to_dict(campaign), indent=2, ensure_ascii=False) + "\n"
    )


@dataclass
class CreatedCampaign:
    campaign: Campaign
    state: ProjectState
    inventory: Inventory
    paths: CampaignPaths


def create_campaign(
    root: Path,
    campaign: Campaign,
    csv_source: Path | None,
    *,
    has_header: bool = True,
    max_name_length: int = MAX_NAME_LENGTH,
) -> CreatedCampaign:
    """Creates a complete campaign on disk.

    The source CSV is fully validated (in memory, `import_csv`) before
    anything is created on disk: a rejected CSV (E-11) leaves no trace.

    `csv_source` is `None` exactly for a campaign whose names come from an
    idno (`naming.source == "idno"`): its inventory starts with a header
    row only and grows one row per image.

    `has_header`: only relevant for this one-time import of `csv_source` — the
    internal `inventory.csv` this creates always has a header row (written by
    `Inventory.save`), so reloading it later never needs this parameter.

    `max_name_length`: operator-configurable (config.json:csv.max_name_length).

    `campaign.naming.csv_column` is set to the column the names were actually
    read from, which every later reload of the inventory looks for.

    A folder that already holds a campaign is refused, never written over.
    """
    campaign.validate()
    existing = CampaignPaths(Path(root))
    if any(p.exists() for p in (existing.campaign_json, existing.inventory_csv)):
        raise FileExistsError(msg("msg.campaign.exists", folder=str(root)))
    by_idno = campaign.naming.source == "idno"
    if by_idno != (csv_source is None):
        raise ValueError("csv_source is required for a CSV campaign and forbidden for an idno one")
    if csv_source is None:
        inventory = _empty_idno_inventory(campaign.naming.csv_column)
        imported = None
    else:
        imported = import_csv(
            csv_source,
            campaign.naming.csv_column,
            has_header=has_header,
            max_name_length=max_name_length,
        )
        inventory = imported.inventory
        campaign.naming.csv_column = inventory.name_column
        campaign.validate()  # before anything is written: an empty title is refused

    paths = create_campaign_tree(root)
    if campaign.mode == MODE_MASTER and campaign.master.assembly.enabled:
        paths.assembly_dir.mkdir(exist_ok=True)
    save_campaign(campaign, paths.campaign_json)
    inventory.save(paths.inventory_csv)

    state = ProjectState(csv_cursor=inventory.cursor)
    save_state(state, paths.state_json)

    journal = Journal(paths.logs_dir)
    journal.log("PROJECT", "created", details={"name": campaign.name})
    if imported is not None:
        journal.log(
            "CSV",
            "imported",
            details={"rows": imported.rows_imported, "fixes": len(imported.character_fixes)},
        )

    return CreatedCampaign(campaign=campaign, state=state, inventory=inventory, paths=paths)


def _empty_idno_inventory(name_column: str) -> Inventory:
    return Inventory(
        fieldnames=[name_column, STATUS_COLUMN, SOURCE_FILE_COLUMN, IDNO_COLUMN, KIND_COLUMN],
        rows=[],
        name_column=name_column,
        delimiter=";",
    )


@dataclass
class OpenedCampaign:
    campaign: Campaign
    state: ProjectState
    inventory: Inventory
    paths: CampaignPaths
    name_column_fallback: str | None = None
    """Column the names were read from, when the campaign named one the inventory lacks."""
    state_rebuilt: str = ""
    """Name the damaged `state.json` was kept under, when the state had to be rebuilt."""


def open_campaign(root: Path) -> OpenedCampaign:
    """Reloads an existing campaign (`campaign.json` + `state.json` + `inventory.csv`).

    Does not acquire the instance lock (`project.lock`, a separate
    concern) nor perform crash recovery: the caller orchestrates those
    steps around this call.
    """
    paths = CampaignPaths(Path(root))
    campaign = load_campaign(paths.campaign_json)
    damaged: Exception | None = None
    try:
        state = load_state(paths.state_json)
    except SchemaTooNewError as exc:
        raise InvalidCampaignError(
            "state.json schema_version",
            msg("msg.value.newer_version", found=exc.found, supported=exc.supported),
        ) from exc
    except (ValueError, TypeError, KeyError, AttributeError, InvalidCampaignError) as exc:
        state, damaged = ProjectState(), exc
    if not paths.inventory_csv.exists():
        raise MissingInventoryError(has_backup=paths.inventory_csv_bak.exists())
    try:
        inventory = load_inventory(paths.inventory_csv, campaign.naming.csv_column)
    except InvalidCsvError as exc:  # said of this file, not of an import
        name = paths.inventory_csv.name
        raise InvalidCsvError([f"{name}: {p}" for p in exc.details["problems"]]) from exc
    except (ValueError, TypeError, KeyError, csv.Error) as exc:
        raise InvalidCampaignError(paths.inventory_csv.name, f"{exc}") from exc
    fallback = adopt_name_column(campaign, inventory, paths)
    kept = ""
    if damaged is not None:
        state, kept = _repair_state(campaign, inventory, paths, damaged)
    inventory.cursor = state.csv_cursor
    return OpenedCampaign(
        campaign=campaign,
        state=state,
        inventory=inventory,
        paths=paths,
        name_column_fallback=fallback,
        state_rebuilt=kept,
    )


def _repair_state(
    campaign: Campaign, inventory: Inventory, paths: CampaignPaths, error: Exception
) -> tuple[ProjectState, str]:
    """Keeps the damaged `state.json` aside and writes the one the folders describe."""
    from scanassistant.core import state_rebuild  # it reads the campaign model

    kept = state_rebuild.keep_damaged(paths.state_json)
    state = state_rebuild.rebuild_state(campaign, inventory, paths)
    save_state(state, paths.state_json)
    get_logger().warning("state.json damaged (%s), rebuilt; kept as %s", error, kept.name)
    try:
        Journal(paths.logs_dir).log(
            "PROJECT",
            "state_rebuilt",
            level="warn",
            details={"error": f"{type(error).__name__}: {error}", "kept": kept.name},
        )
    except OSError:
        get_logger().warning("state rebuild not written to the journal", exc_info=True)
    return state, kept.name


def adopt_name_column(campaign: Campaign, inventory: Inventory, paths: CampaignPaths) -> str | None:
    """A reloaded inventory may lack the column the campaign names: the only other one
    was then read. Records it on `campaign` and in the logs, and returns it so the
    operator can be told; `None` when the names come from the expected column."""
    requested, used = campaign.naming.csv_column, inventory.name_column
    if used.lower() in (requested.lower(), *NAME_ALIASES):
        return None
    campaign.naming.csv_column = used
    get_logger().warning("inventory: no column %r, names read from %r", requested, used)
    try:
        Journal(paths.logs_dir).log(
            "CSV",
            "name_column_fallback",
            level="warn",
            details={"requested": requested, "used": used},
        )
    except OSError:
        get_logger().warning("inventory: fallback not written to the journal", exc_info=True)
    return used


# --- progress that never reached inventory.csv --------------------------------


def backup_inventory(paths: CampaignPaths, fs: FileSystem, *, now: datetime) -> Path:
    """Verified copy of `inventory.csv` to `BACKUP/`, to be made before overwriting a
    version the application did not write."""
    name = paths.inventory_csv.name
    stem = f"{now.strftime('%Y%m%dT%H%M%S')}__{Path(name).stem}"
    target = paths.backup_dir / f"{stem}{paths.inventory_csv.suffix}"
    number = 1
    while fs.exists(target):
        number += 1
        target = paths.backup_dir / f"{stem}__{number}{paths.inventory_csv.suffix}"
    fs.copy_verified(paths.inventory_csv, target)
    return target


class Restored(NamedTuple):
    missing: list[str]  # captured names whose row is gone
    not_saved: bool  # nothing was written: the file could not be copied first
    # Names whose status is left unwritten: no image in RAW/, and the journal does
    # not show that it was taken and kept.
    unconfirmed: tuple[str, ...] = ()


def restore_unwritten(
    inventory: Inventory,
    state: ProjectState,
    paths: CampaignPaths,
    fs: FileSystem | None = None,
) -> Restored:
    """Puts the changes kept in `state.json` on the list as read from the file, then
    writes it, after a copy of that file to `BACKUP/`."""
    changes = state.unwritten_rows
    if not changes:
        return Restored([], False)
    fs = fs or RealFileSystem()
    try:
        images = {p.stem for p in fs.list_dir(paths.raw_dir) if p.suffix.lower() != ".xmp"}
    except OSError:
        images = None
    unconfirmed: tuple[str, ...] = ()
    if images is not None:
        # An image moved off the disk since (emptied after the campaign) was still
        # taken: the journal says so.
        gone = [
            name
            for name, change in changes.items()
            if name not in images and change.get("to", _UNTAKEN) != _UNTAKEN
        ]
        kept = _kept_by_the_journal(paths, fs, {name: changes[name]["to"] for name in gone})
        unconfirmed = tuple(sorted(set(gone) - kept))
        images |= kept
    missing = inventory.apply_unwritten(changes, images)
    applied = sorted(inventory.unwritten_rows())  # what now differs from the file
    journal = Journal(paths.logs_dir)
    try:
        backup = backup_inventory(paths, fs, now=datetime.now()) if applied else None
    except OSError as exc:
        # No date matches this one: the next write raises E-13, and its "Overwrite"
        # copies the file first.
        inventory.file_mtime = -1.0
        get_logger().warning("inventory: no copy, nothing written", exc_info=True)
        _log_quietly(journal, "unwritten_not_saved", level="error", details={"error": str(exc)})
        return Restored(missing, True, unconfirmed)
    try:
        if applied:
            inventory.save(paths.inventory_csv)
        state.unwritten_rows = {}
        save_state(state, paths.state_json)
    except OSError:  # kept in memory and in state.json, written at the next occasion
        get_logger().warning("inventory: unwritten rows not saved yet", exc_info=True)
    left = set(changes) - set(applied) - set(missing) - set(unconfirmed)
    details = {"rows": applied, "left": sorted(left)}
    if backup is not None:
        details["backup"] = backup.name
    _log_quietly(journal, "unwritten_restored", details=details)
    for action, names in (("unwritten_missing", missing), ("unwritten_no_image", unconfirmed)):
        if names:
            rows = {name: changes[name]["to"] for name in names}
            _log_quietly(journal, action, level="warn", details={"rows": rows})
    return Restored(missing, False, unconfirmed)


def _kept_by_the_journal(
    paths: CampaignPaths, fs: FileSystem, targets: dict[str, list[str]]
) -> set[str]:
    """Those of `targets` (name -> status, source file) whose image the journal shows
    as taken, and neither rejected nor asked again since, with no copy of it in
    `REJECTED/`. Empty if this cannot be checked."""
    if not targets:
        return set()
    try:
        entries = read_journal_entries(paths, fs)
        rejected = {p.stem for p in fs.list_dir(paths.rejected_dir)}
    except OSError:
        get_logger().warning("inventory: journal or REJECTED/ not readable", exc_info=True)
        return set()
    kept = set()
    for name, (status, source) in targets.items():
        if rejected & {name, f"{Path(source).stem}__{name}"}:
            continue
        history = entries_of_image(entries, name)
        if not any(e.get("type") == "NAMING" for e in history):
            continue
        given_back = False
        validated = False
        for entry in history:
            kind, action = entry.get("type"), entry.get("action")
            if kind == "NAMING" and action in ("assigned", "renamed"):
                given_back = validated = False
            elif kind == "REJECT" and action == "rejected":
                given_back, validated = True, False
            elif kind == "CSV" and action == "status":
                validated = (entry.get("details") or {}).get("after") == "done"
                given_back = not validated
        if not given_back and (validated or status != "done"):
            kept.add(name)
    return kept


def _log_quietly(journal: Journal, action: str, **entry: Any) -> None:
    try:
        journal.log("CSV", action, **entry)
    except OSError:
        get_logger().warning("inventory: %s not written to the journal", action, exc_info=True)


def _find_cursor(inventory: Inventory, context: dict[str, Any]) -> int:
    """Where the next expected name now stands in a list that may have been edited.

    The index is kept unless something shows that the row moved: its name found
    elsewhere, or neighbouring names that moved.
    """
    names = [row[inventory.name_column] for row in inventory.rows]
    position = {name: index for index, name in enumerate(names)}
    name, status = context["name"], context["status"]
    slot = position[name] if name in position else _slot_from_neighbours(position, context)
    if slot < len(names) and (status == "done" or inventory.rows[slot][STATUS_COLUMN] == "todo"):
        return slot
    todo = [i for i, row in enumerate(inventory.rows) if row[STATUS_COLUMN] == "todo"]
    after = next((i for i in todo if i >= slot), None)
    if after is not None:
        return after
    # A finished list stays finished; a row skipped earlier is only taken back when the
    # expected one is no longer to be done and nothing else follows.
    return todo[0] if name and todo else len(names)


def _slot_from_neighbours(position: dict[str, int], context: dict[str, Any]) -> int:
    index = context["index"]
    below = next(
        ((n, position[name]) for n, name in enumerate(context["before"], 1) if name in position),
        None,
    )
    above = next(
        ((n, position[name]) for n, name in enumerate(context["after"], 1) if name in position),
        None,
    )
    if below and above and above[1] <= below[1]:  # reordered: nothing to conclude
        return index
    if below:
        offset, at = below
        ceiling = above[1] - 1 if above else len(position) - 1
        return min(at + offset, max(at + 1, ceiling))
    if above:
        offset, at = above
        return max(0, at - offset)
    return index


def resume_inventory(
    campaign: Campaign, inventory: Inventory, state: ProjectState, paths: CampaignPaths
) -> Restored:
    """At opening, once the lock is held: writes what was left unwritten, and finds the
    next expected name again if the file was edited meanwhile."""
    restored = restore_unwritten(inventory, state, paths)
    context = state.cursor_row
    # A record older than the cursor (written by another version) says nothing.
    current = context is not None and context["index"] == state.csv_cursor
    if campaign.naming.source != "idno" and current:
        cursor = _find_cursor(inventory, context)
        if cursor != state.csv_cursor:
            state.csv_cursor = cursor
            state.cursor_row = inventory.cursor_context(cursor)
            try:
                save_state(state, paths.state_json)
            except OSError:
                get_logger().warning("inventory: cursor not saved", exc_info=True)
    inventory.cursor = state.csv_cursor
    return restored


def reload_inventory(
    campaign: Campaign,
    inventory: Inventory,
    loaded: Inventory,
    state: ProjectState,
    paths: CampaignPaths,
) -> Restored:
    """Replaces the list, in place, with `loaded` (the operator's file). What the
    application could not write is carried over, and the next expected name is found
    again."""
    context = inventory.cursor_context(state.csv_cursor)
    state.unwritten_rows = inventory.unwritten_rows()
    inventory.replace_content(loaded)
    restored = restore_unwritten(inventory, state, paths)
    if campaign.naming.source != "idno":
        state.csv_cursor = _find_cursor(inventory, context)
    inventory.cursor = state.csv_cursor
    state.cursor_row = inventory.cursor_context(state.csv_cursor)
    try:
        save_state(state, paths.state_json)
    except OSError:
        get_logger().warning("inventory: cursor not saved", exc_info=True)
    return restored


# --- (de)serialization -------------------------------------------------------


def _to_dict(campaign: Campaign) -> dict[str, Any]:
    data: dict[str, Any] = to_plain(campaign)
    if campaign.naming.source == "csv":
        for key in _IDNO_NAMING_KEYS:
            data["naming"].pop(key, None)
    if campaign.mode != MODE_MASTER:
        data.pop("master", None)
    if campaign.mode != MODE_BOOK:
        data.pop("book", None)
    return data


_CAMPAIGN_KEYS = frozenset(
    {
        "name", "schema_version", "description", "created", "operator", "institution",
        "media_type", "negative_format", "mode", "equipment", "capture", "naming",
        "framing", "exports", "iptc", "options", "imaging", "master", "book",
    }
)  # fmt: skip


def _from_dict(data: dict[str, Any], reader: Reader | None = None) -> Campaign:
    reader = reader or Reader("campaign.json")
    try:
        campaign = Campaign(
            name=data["name"],
            schema_version=data.get("schema_version", SCHEMA_VERSION),
            description=data.get("description", ""),
            created=data.get("created", ""),
            operator=data.get("operator", ""),
            institution=data.get("institution", ""),
            media_type=data.get("media_type", "photo_negative"),
            negative_format=data.get("negative_format", ""),
            mode=data.get("mode", MODE_NEGATIVE),
            equipment=reader.build(EquipmentConfig, data.get("equipment", {}), "equipment"),
            capture=reader.build(CaptureConfig, data.get("capture", {}), "capture"),
            naming=reader.build(NamingConfig, data.get("naming", {}), "naming"),
            framing=reader.build(FramingConfig, data.get("framing", {}), "framing"),
            exports=_exports_from_dict(data.get("exports", {}), reader),
            iptc=reader.build(IptcConfig, data.get("iptc", {}), "iptc"),
            options=reader.build(OptionsConfig, data.get("options", {}), "options"),
            imaging=reader.build(ImagingConfig, data.get("imaging", {}), "imaging"),
            master=_master_from_dict(data.get("master", {}), reader),
            book=reader.build(BookConfig, data.get("book", {}), "book"),
        )
    except KeyError as exc:
        raise InvalidCampaignError(
            "(file)", msg("msg.value.missing_field", error=str(exc))
        ) from exc
    except TypeError as exc:
        raise InvalidCampaignError(
            "(file)", msg("msg.value.malformed_section", error=str(exc))
        ) from exc
    for key, value in data.items():
        if key not in _CAMPAIGN_KEYS:
            campaign.unknown_fields[key] = value
            reader.report(key)
    return campaign


def _master_from_dict(data: Any, reader: Reader) -> MasterConfig:
    if not isinstance(data, dict):
        raise TypeError("master: expected an object")
    master = reader.build(
        MasterConfig, {k: v for k, v in data.items() if k != "assembly"}, "master"
    )
    master.assembly = reader.build(AssemblyConfig, data.get("assembly", {}), "master.assembly")
    return master


def _exports_from_dict(data: dict[str, Any], reader: Reader) -> ExportsConfig:
    if not isinstance(data, dict):
        raise TypeError("exports: expected an object")
    jpeg_positive_data = dict(data.get("jpeg_positive", {}))
    # Deprecated, legacy-engine-only keys (the legacy engine was removed) —
    # popped rather than kept so a campaign.json written before the removal
    # loads without carrying them forward.
    jpeg_positive_data.pop("mode", None)
    jpeg_positive_data.pop("manual_settings", None)
    jpeg_positive_data.pop("engine", None)
    exports = reader.build(
        ExportsConfig,
        {k: v for k, v in data.items() if k not in {"tiff", "jpeg_master", "jpeg_positive"}},
        "exports",
    )
    exports.tiff = reader.build(TiffExportConfig, data.get("tiff", {}), "exports.tiff")
    exports.jpeg_master = reader.build(
        JpegMasterExportConfig, data.get("jpeg_master", {}), "exports.jpeg_master"
    )
    exports.jpeg_positive = reader.build(
        JpegPositiveExportConfig, jpeg_positive_data, "exports.jpeg_positive"
    )
    return exports
