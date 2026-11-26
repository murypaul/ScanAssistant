"""Model, validation, and persistence for `campaign.json`.

This module also handles campaign creation/opening
(`create_campaign`, `open_campaign`), tying together `layout`,
`inventory`, `state`, and `journal`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from scanassistant.imaging import framing
from scanassistant.journal.journal import Journal
from scanassistant.project.errors import InvalidCampaignError, MissingInventoryError
from scanassistant.project.inventory import (
    MAX_NAME_LENGTH,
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

# Steps bringing an older `campaign.json` to `SCHEMA_VERSION`; none yet.
MIGRATIONS = SchemaMigrations(SCHEMA_VERSION)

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


@dataclass
class NamingConfig(Persisted):
    csv_column: str = "filename"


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
class Campaign(Persisted):
    name: str
    schema_version: int = SCHEMA_VERSION
    description: str = ""
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    operator: str = ""
    institution: str = ""
    media_type: str = "photo_negative"
    negative_format: str = ""
    # "full": crop detection + positive + TIFF/JPEG exports (the original
    # behavior). "simple": watch → stabilize → assign name → move the RAW
    # as-is, nothing else — enforced by validate() forcing framing/exports
    # off below rather than trusting every caller to have set them
    # consistently.
    mode: str = "full"  # full | simple
    equipment: EquipmentConfig = field(default_factory=EquipmentConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    naming: NamingConfig = field(default_factory=NamingConfig)
    framing: FramingConfig = field(default_factory=FramingConfig)
    exports: ExportsConfig = field(default_factory=ExportsConfig)
    iptc: IptcConfig = field(default_factory=IptcConfig)
    options: OptionsConfig = field(default_factory=OptionsConfig)
    imaging: ImagingConfig = field(default_factory=ImagingConfig)

    def validate(self) -> None:
        """Validates `campaign.json`. Raises `InvalidCampaignError` (E-10)."""
        if self.schema_version != SCHEMA_VERSION:
            raise InvalidCampaignError(
                "schema_version", f"unsupported schema version {self.schema_version}"
            )
        if not self.name or _INVALID_FOLDER_NAME_CHARS.search(self.name):
            raise InvalidCampaignError("name", f"not a valid folder name: {self.name!r}")

        if self.mode not in {"full", "simple"}:
            raise InvalidCampaignError("mode", f"must be one of full, simple: {self.mode!r}")
        if self.mode == "simple":
            if self.framing.enabled:
                raise InvalidCampaignError("framing.enabled", "must be false when mode is 'simple'")
            if (
                self.exports.tiff.enabled
                or self.exports.jpeg_master.enabled
                or self.exports.jpeg_positive.enabled
            ):
                raise InvalidCampaignError(
                    "exports", "every export kind must be disabled when mode is 'simple'"
                )

        if self.capture.watch_mode not in {"auto", "native", "polling"}:
            raise InvalidCampaignError(
                "capture.watch_mode",
                f"must be one of auto, native, polling: {self.capture.watch_mode!r}",
            )
        if not self.capture.extensions:
            raise InvalidCampaignError("capture.extensions", "must not be empty")
        for ext in self.capture.extensions:
            if not ext.startswith("."):
                raise InvalidCampaignError(
                    "capture.extensions", f"extension must start with '.': {ext!r}"
                )
        for suffix in self.capture.extra_ignored_suffixes:
            if not suffix:
                raise InvalidCampaignError(
                    "capture.extra_ignored_suffixes", "suffixes must not be empty"
                )
            if suffix.lower() in {ext.lower() for ext in self.capture.extensions}:
                raise InvalidCampaignError(
                    "capture.extra_ignored_suffixes",
                    f"{suffix!r} matches a RAW extension — would hide captured files",
                )
        if not 0.5 <= self.capture.stabilization_delay_s <= 30:
            raise InvalidCampaignError("capture.stabilization_delay_s", "must be within [0.5, 30]")
        if not 10 <= self.capture.stabilization_timeout_s <= 3600:
            raise InvalidCampaignError(
                "capture.stabilization_timeout_s", "must be within [10, 3600]"
            )

        if not self.naming.csv_column:
            raise InvalidCampaignError("naming.csv_column", "must not be empty")

        if self.framing.size_mode not in {"native", "fixed"}:
            raise InvalidCampaignError(
                "framing.size_mode", f"must be one of native, fixed: {self.framing.size_mode!r}"
            )
        if self.framing.default_orientation not in {"horizontal", "vertical"}:
            raise InvalidCampaignError(
                "framing.default_orientation", "must be one of horizontal, vertical"
            )
        if not 0 <= self.framing.margin_pct <= 20:
            raise InvalidCampaignError("framing.margin_pct", "must be within [0, 20]")
        if not 0 <= self.framing.review_threshold < self.framing.reliable_threshold <= 1:
            raise InvalidCampaignError(
                "framing.reliable_threshold",
                "reliable_threshold must be > review_threshold, both within [0, 1]",
            )
        if not 0 <= self.framing.max_deskew_deg <= 15:
            raise InvalidCampaignError("framing.max_deskew_deg", "must be within [0, 15]")
        if not -80 <= self.framing.threshold_bias <= 80:
            raise InvalidCampaignError("framing.threshold_bias", "must be within [-80, 80]")
        if self.framing.detection_budget_s not in framing.BUDGET_TIERS_S:
            raise InvalidCampaignError(
                "framing.detection_budget_s",
                f"must be one of {sorted(framing.BUDGET_TIERS_S)}: "
                f"{self.framing.detection_budget_s!r}",
            )
        if len(self.framing.final_dimensions_px) != 2 or not all(
            512 <= v <= 20000 for v in self.framing.final_dimensions_px
        ):
            raise InvalidCampaignError(
                "framing.final_dimensions_px", "each dimension must be within [512, 20000]"
            )

        if self.exports.tiff.bits not in {8, 16}:
            raise InvalidCampaignError("exports.tiff.bits", "must be one of 8, 16")
        if self.exports.tiff.compression not in {"none", "lzw"}:
            raise InvalidCampaignError("exports.tiff.compression", "must be one of none, lzw")
        if self.exports.tiff.colorspace not in {"srgb", "gray"}:
            raise InvalidCampaignError("exports.tiff.colorspace", "must be one of srgb, gray")

        for label, jpeg in (
            ("jpeg_master", self.exports.jpeg_master),
            ("jpeg_positive", self.exports.jpeg_positive),
        ):
            if not 1 <= jpeg.quality <= 100:
                raise InvalidCampaignError(f"exports.{label}.quality", "must be within [1, 100]")
            if jpeg.long_edge_px != 0 and not 512 <= jpeg.long_edge_px <= 20000:
                raise InvalidCampaignError(
                    f"exports.{label}.long_edge_px", "must be 0 or within [512, 20000]"
                )

        if _INVALID_FOLDER_NAME_CHARS.search(self.exports.jpeg_positive.suffix):
            raise InvalidCampaignError(
                "exports.jpeg_positive.suffix",
                "must not contain path separators or control characters",
            )

        if self.imaging.white_balance is not None:
            if len(self.imaging.white_balance) != 4:
                raise InvalidCampaignError(
                    "imaging.white_balance", "must have exactly 4 multipliers [R, G1, B, G2]"
                )
            if not all(0.1 <= v <= 10 for v in self.imaging.white_balance):
                raise InvalidCampaignError(
                    "imaging.white_balance", "each multiplier must be within [0.1, 10]"
                )


def load_campaign(path: Path) -> Campaign:
    """Loads and validates `campaign.json` (E-10 if invalid, blocks opening)."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InvalidCampaignError("(file)", f"not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InvalidCampaignError("(file)", "top level must be a JSON object")
    try:
        data = MIGRATIONS.upgrade(data)
    except SchemaTooNewError as exc:
        raise InvalidCampaignError(
            "schema_version",
            f"written by a newer version of ScanAssistant (schema {exc.found}, "
            f"this version reads up to {exc.supported}); update the application",
        ) from exc
    except SchemaError as exc:
        raise InvalidCampaignError("schema_version", str(exc)) from exc
    campaign = _from_dict(data, Reader(path))
    campaign.validate()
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
    csv_source: Path,
    *,
    has_header: bool = True,
    max_name_length: int = MAX_NAME_LENGTH,
) -> CreatedCampaign:
    """Creates a complete campaign on disk.

    The source CSV is fully validated (in memory, `import_csv`) before
    anything is created on disk: a rejected CSV (E-11) leaves no trace.

    `has_header`: only relevant for this one-time import of `csv_source` — the
    internal `inventory.csv` this creates always has a header row (written by
    `Inventory.save`), so reloading it later never needs this parameter.

    `max_name_length`: operator-configurable (config.json:csv.max_name_length).
    """
    campaign.validate()
    imported = import_csv(
        csv_source,
        campaign.naming.csv_column,
        has_header=has_header,
        max_name_length=max_name_length,
    )

    paths = create_campaign_tree(root)
    save_campaign(campaign, paths.campaign_json)
    imported.inventory.save(paths.inventory_csv)

    state = ProjectState(csv_cursor=imported.inventory.cursor)
    save_state(state, paths.state_json)

    journal = Journal(paths.logs_dir)
    journal.log("PROJECT", "created", details={"name": campaign.name})
    journal.log(
        "CSV",
        "imported",
        details={"rows": imported.rows_imported, "fixes": len(imported.character_fixes)},
    )

    return CreatedCampaign(
        campaign=campaign, state=state, inventory=imported.inventory, paths=paths
    )


@dataclass
class OpenedCampaign:
    campaign: Campaign
    state: ProjectState
    inventory: Inventory
    paths: CampaignPaths


def open_campaign(root: Path) -> OpenedCampaign:
    """Reloads an existing campaign (`campaign.json` + `state.json` + `inventory.csv`).

    Does not acquire the instance lock (`project.lock`, a separate
    concern) nor perform crash recovery: the caller orchestrates those
    steps around this call.
    """
    paths = CampaignPaths(Path(root))
    campaign = load_campaign(paths.campaign_json)
    try:
        state = load_state(paths.state_json)
    except SchemaTooNewError as exc:
        raise InvalidCampaignError(
            "state.json schema_version",
            f"written by a newer version of ScanAssistant (schema {exc.found}, "
            f"this version reads up to {exc.supported}); update the application",
        ) from exc
    if not paths.inventory_csv.exists():
        raise MissingInventoryError(has_backup=paths.inventory_csv_bak.exists())
    inventory = load_inventory(paths.inventory_csv, campaign.naming.csv_column)
    inventory.cursor = state.csv_cursor
    return OpenedCampaign(campaign=campaign, state=state, inventory=inventory, paths=paths)


# --- (de)serialization -------------------------------------------------------


def _to_dict(campaign: Campaign) -> dict[str, Any]:
    return to_plain(campaign)  # type: ignore[no-any-return]


_CAMPAIGN_KEYS = frozenset(
    {
        "name", "schema_version", "description", "created", "operator", "institution",
        "media_type", "negative_format", "mode", "equipment", "capture", "naming",
        "framing", "exports", "iptc", "options", "imaging",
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
            mode=data.get("mode", "full"),
            equipment=reader.build(EquipmentConfig, data.get("equipment", {}), "equipment"),
            capture=reader.build(CaptureConfig, data.get("capture", {}), "capture"),
            naming=reader.build(NamingConfig, data.get("naming", {}), "naming"),
            framing=reader.build(FramingConfig, data.get("framing", {}), "framing"),
            exports=_exports_from_dict(data.get("exports", {}), reader),
            iptc=reader.build(IptcConfig, data.get("iptc", {}), "iptc"),
            options=reader.build(OptionsConfig, data.get("options", {}), "options"),
            imaging=reader.build(ImagingConfig, data.get("imaging", {}), "imaging"),
        )
    except KeyError as exc:
        raise InvalidCampaignError("(file)", f"missing required field: {exc}") from exc
    except TypeError as exc:
        raise InvalidCampaignError("(file)", f"malformed section: {exc}") from exc
    for key, value in data.items():
        if key not in _CAMPAIGN_KEYS:
            campaign.unknown_fields[key] = value
            reader.report(key)
    return campaign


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
