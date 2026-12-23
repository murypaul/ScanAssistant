"""Versions de ScanAssistant et des bibliothèques dont dépend le résultat d'un rendu."""

from __future__ import annotations

import platform
from importlib import metadata

from scanassistant import __version__

LIBRARIES = ("numpy", "opencv-python", "opencv-python-headless", "rawpy", "tifffile", "pillow")
"""Distributions lues si installées : le développement des RAW, le rééchantillonnage et
l'écriture du TIFF décident des pixels."""


def software_versions() -> dict[str, str]:
    """`{nom: version}` : ScanAssistant, Python, puis chaque bibliothèque installée."""
    out = {"scanassistant": __version__, "python": platform.python_version()}
    for name in LIBRARIES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return out


def version_differences(
    recorded: dict[str, str], current: dict[str, str] | None = None
) -> list[str]:
    """Libellés des écarts entre les versions enregistrées et celles du poste courant."""
    current = current if current is not None else software_versions()
    out = []
    for name, version in recorded.items():
        now = current.get(name)
        if now is None:
            out.append(f"{name} {version} recorded, not installed")
        elif now != version:
            out.append(f"{name} {version} recorded, {now} installed")
    return out
