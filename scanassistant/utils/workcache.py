"""Dossier de travail à résultats intermédiaires réutilisables.

Chaque résultat est rangé sous une clé calculée à partir de ce dont il
dépend (empreinte du fichier source, paramètres) : une relance retrouve ce
qui est déjà calculé, un changement de paramètre ou de source ne réutilise
rien d'obsolète. Les écritures sont atomiques : un arrêt en cours de calcul
ne laisse jamais un résultat à moitié écrit.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from scanassistant.journal.techlog import get_logger
from scanassistant.utils.atomic import atomic_write_bytes, atomic_write_text


def content_key(*parts: object) -> str:
    """Clé stable (20 hexa) des éléments donnés : texte, nombres, listes, dictionnaires."""
    text = json.dumps(parts, sort_keys=True, default=_plain, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


def _plain(obj: object) -> object:
    if hasattr(obj, "tolist"):
        return obj.tolist()  # type: ignore[attr-defined]
    return str(obj)


def file_fingerprint(path: Path, *, chunk: int = 1 << 20) -> str:
    """Empreinte SHA-256 du contenu d'un fichier."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


class WorkCache:
    """Dossier de travail : un sous-dossier par genre de résultat."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path(self, kind: str, key: str, ext: str) -> Path:
        folder = self.root / kind
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{key}.{ext}"

    def has(self, kind: str, key: str, ext: str = "npz") -> bool:
        return (self.root / kind / f"{key}.{ext}").is_file()

    def write_npz(self, kind: str, key: str, meta: Mapping[str, Any], **arrays: np.ndarray) -> Path:
        """Archive `npz` (non compressée, relue vite) : `meta` en JSON plus les tableaux."""
        buffer = io.BytesIO()
        np.savez(buffer, meta=np.array(json.dumps(meta, default=_plain)), **arrays)
        target = self.path(kind, key, "npz")
        atomic_write_bytes(target, buffer.getvalue())
        return target

    def read_npz(self, kind: str, key: str) -> tuple[dict[str, Any], dict[str, np.ndarray]] | None:
        """`(meta, tableaux)`, ou `None` si absent ou illisible (recalcul)."""
        target = self.root / kind / f"{key}.npz"
        try:
            with np.load(target, allow_pickle=False) as archive:
                meta = json.loads(str(archive["meta"]))
                arrays = {name: archive[name] for name in archive.files if name != "meta"}
            return meta, arrays
        except (OSError, ValueError, KeyError):
            return None

    def write_npy(self, kind: str, key: str, array: np.ndarray) -> Path:
        buffer = io.BytesIO()
        np.save(buffer, array)
        target = self.path(kind, key, "npy")
        atomic_write_bytes(target, buffer.getvalue())
        return target

    def read_npy(self, kind: str, key: str, *, mmap: bool = False) -> np.ndarray | None:
        target = self.root / kind / f"{key}.npy"
        try:
            return np.load(target, mmap_mode="r" if mmap else None, allow_pickle=False)
        except (OSError, ValueError):
            return None

    def write_json(self, kind: str, key: str, data: Any) -> Path:
        target = self.path(kind, key, "json")
        atomic_write_text(target, json.dumps(data, ensure_ascii=False, default=_plain))
        return target

    def read_json(self, kind: str, key: str) -> Any | None:
        try:
            return json.loads((self.root / kind / f"{key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None


class AppendOnlyIndex:
    """Table clé -> valeur JSON, en fichier JSONL où l'on n'ajoute que des lignes.

    Une ligne finale tronquée par un arrêt est ignorée à la lecture.
    Sûre entre fils du même processus ; un seul processus écrit.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._values: dict[str, Any] = {}
        try:
            with open(self.path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        entry = json.loads(line)
                        self._values[entry["k"]] = entry["v"]
                    except (ValueError, KeyError, TypeError):
                        continue
        except FileNotFoundError:
            pass
        except OSError as exc:
            # Un index illisible repart à vide : le travail sera refait, jamais faux.
            get_logger().warning("work cache index unreadable, empty: %s: %s", self.path, exc)

    def get(self, key: str) -> Any | None:
        return self._values.get(key)

    def __contains__(self, key: str) -> bool:
        return key in self._values

    def __len__(self) -> int:
        return len(self._values)

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._values[key] = value
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"k": key, "v": value}) + "\n")
                handle.flush()
