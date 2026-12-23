"""Montage d'une session de capture : dossier surveillé, exécuteurs d'exports et seuils.

La ligne de commande, l'écran de capture et la session hors capture passent par ici :
un paramètre de session s'ajoute à ce seul endroit. Les classes de rendu et d'écriture
des métadonnées sont passées par l'appelant qui doit pouvoir les remplacer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scanassistant.config import GlobalConfig
from scanassistant.core.export_runner import MasterExportRunner
from scanassistant.core.fs import FileSystem, RealFileSystem
from scanassistant.core.positive_finalize_runner import PositiveFinalizeRunner
from scanassistant.core.queue import ExportExecutor, ExportRunner, PooledExportExecutor
from scanassistant.core.session import CaptureSession, SessionHistoryEntry
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.journal import Journal
from scanassistant.metadata.writer import ExifToolMetadataWriter, MetadataWriter
from scanassistant.project.campaign import Campaign, CampaignPaths
from scanassistant.project.inventory import MAX_NAME_LENGTH, Inventory
from scanassistant.project.state import ProjectState
from scanassistant.watcher.monitor import FolderMonitor

WriterClass = Callable[..., MetadataWriter]
RunnerClass = Callable[..., ExportRunner]


@dataclass(frozen=True)
class SessionSettings:
    """Réglages de l'application repris par une session.

    Les défauts sont ceux d'une session qui ne lit pas la configuration (ligne de
    commande) : seuils d'origine et exiftool du PATH.
    """

    exiftool_executable: str = ""
    disk_warn_gb: float = 10.0
    disk_critical_gb: float = 2.0
    max_name_length: int = MAX_NAME_LENGTH
    export_queue_warn_threshold: int = 20

    @classmethod
    def from_config(cls, config: GlobalConfig) -> SessionSettings:
        return cls(
            exiftool_executable=config.paths.exiftool,
            disk_warn_gb=config.thresholds.disk_warn_gb,
            disk_critical_gb=config.thresholds.disk_critical_gb,
            max_name_length=config.csv.max_name_length,
            export_queue_warn_threshold=config.thresholds.export_queue_warn,
        )


def build_export_runner(
    *,
    campaign: Campaign,
    paths: CampaignPaths,
    journal: Journal,
    decoder: RawDecoder,
    exiftool_executable: str = "",
    runner_class: RunnerClass = MasterExportRunner,
    writer_class: WriterClass = ExifToolMetadataWriter,
) -> ExportRunner:
    """Rendu des dérivés (TIFF, JPEG), pour un seul fil appelant."""
    return runner_class(
        decoder=decoder,
        campaign=campaign,
        paths=paths,
        metadata_writer=writer_class(executable=exiftool_executable),
        journal=journal,
    )


def build_positive_pool(
    *,
    campaign: Campaign,
    paths: CampaignPaths,
    journal: Journal,
    decoder: RawDecoder,
    workers: int,
    exiftool_executable: str = "",
    writer_class: WriterClass = ExifToolMetadataWriter,
) -> tuple[ExportRunner, ExportExecutor]:
    """Rendu des positifs et les fils qui lui sont propres.

    Un positif prend plusieurs secondes : sur le fil unique des autres dérivés, il
    ferait prendre du retard à l'export sur la prise de vue.
    """
    runner = PositiveFinalizeRunner(
        decoder=decoder,
        campaign=campaign,
        paths=paths,
        metadata_writer=writer_class(executable=exiftool_executable),
        journal=journal,
    )
    return runner, PooledExportExecutor(worker_count=workers)


def build_session(
    *,
    campaign: Campaign,
    state: ProjectState,
    inventory: Inventory,
    paths: CampaignPaths,
    journal: Journal,
    watched_folder: Path,
    export_runner: ExportRunner,
    fs: FileSystem | None = None,
    export_executor: ExportExecutor | None = None,
    positive_finalize: tuple[ExportRunner, ExportExecutor] | None = None,
    settings: SessionSettings | None = None,
    session_history: list[SessionHistoryEntry] | None = None,
) -> CaptureSession:
    """Une session prête, ni surveillance démarrée ni balayage initial.

    Sans `export_executor`, les exports se font dans le fil appelant ; sans
    `positive_finalize`, les positifs suivent le même chemin que les autres dérivés.
    """
    settings = settings or SessionSettings()
    # Toujours « polling » : l'appelant cadence `tick()` lui-même, le mode natif
    # suppose le fil que `FolderMonitor.start()` lancerait.
    monitor = FolderMonitor(
        watched_folder,
        campaign.capture.extensions,
        watch_mode="polling",
        stabilization_delay_s=campaign.capture.stabilization_delay_s,
        stabilization_timeout_s=campaign.capture.stabilization_timeout_s,
        extra_ignored_suffixes=tuple(campaign.capture.extra_ignored_suffixes),
    )
    positive_runner, positive_executor = positive_finalize or (None, None)
    return CaptureSession(
        paths=paths,
        campaign=campaign,
        inventory=inventory,
        state=state,
        journal=journal,
        fs=fs or RealFileSystem(),
        monitor=monitor,
        export_runner=export_runner,
        export_executor=export_executor,
        positive_finalize_runner=positive_runner,
        positive_finalize_executor=positive_executor,
        disk_warn_gb=settings.disk_warn_gb,
        disk_critical_gb=settings.disk_critical_gb,
        max_name_length=settings.max_name_length,
        export_queue_warn_threshold=settings.export_queue_warn_threshold,
        session_history=session_history,
    )
