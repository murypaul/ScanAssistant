"""Dossiers proposés à la création d'un livre, d'après la dernière campagne ouverte."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from scanassistant.config import load_config
from scanassistant.journal.techlog import get_logger
from scanassistant.project.campaign import load_campaign
from scanassistant.project.layout import CampaignPaths


def recent_projects() -> list[str]:
    try:
        return load_config().general.recent_projects
    except Exception:  # sans la liste, les champs restent à remplir
        get_logger().warning("wizard: recent campaigns unreadable", exc_info=True)
        return []


def safe_folders(recent: Iterable[str]) -> tuple[str, str]:
    """(emplacement des campagnes, dossier surveillé) à proposer ; "" quand rien n'est sûr.

    Le dossier surveillé n'est proposé que vide : un fichier qui y attend serait rangé
    dans le nouveau livre.
    """
    for root in recent:
        try:
            paths = CampaignPaths(Path(root))
            if not paths.campaign_json.is_file():
                continue
            parent = paths.root.parent
            watched = load_campaign(paths.campaign_json).capture.watched_folder
            return str(parent), watched if _is_empty_folder(watched) else ""
        except Exception:
            get_logger().warning("wizard: campaign %s unreadable", root, exc_info=True)
    return "", ""


def _is_empty_folder(folder: str) -> bool:
    if not folder or not Path(folder).is_dir():
        return False
    return all(entry.name.startswith(".") for entry in Path(folder).iterdir())
