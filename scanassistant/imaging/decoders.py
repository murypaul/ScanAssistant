"""Choix du décodeur d'une prise selon l'extension de son fichier.

Un RAW passe par `RawpyDecoder`, un TIFF, PNG ou JPEG par `RasterDecoder`.
Le choix ne lit que le suffixe : aucune détection de format sur le chemin
chaud.
"""

from __future__ import annotations

from pathlib import Path

from scanassistant.imaging.raster import RasterDecoder, is_raster_path
from scanassistant.imaging.raw import RawDecoder, RawDevelopment, RawpyDecoder, RawThumbnail


class SuffixDecoder:
    """Décodeur composite : délègue à `RasterDecoder` pour une extension
    raster, à `RawpyDecoder` pour toute autre (le comportement historique)."""

    def __init__(self, raw: RawDecoder | None = None, raster: RawDecoder | None = None) -> None:
        self._raw: RawDecoder = raw or RawpyDecoder()
        self._raster: RawDecoder = raster or RasterDecoder()

    def decoder_for(self, path: Path) -> RawDecoder:
        return self._raster if is_raster_path(path) else self._raw

    def read_thumbnail(self, path: Path) -> RawThumbnail:
        return self.decoder_for(path).read_thumbnail(path)

    def read_full_preview(self, path: Path, *, user_wb: list[float] | None = None) -> RawThumbnail:
        return self.decoder_for(path).read_full_preview(path, user_wb=user_wb)

    def develop(
        self,
        path: Path,
        *,
        user_wb: list[float] | None = None,
        linear: bool = False,
        gamma: tuple[float, float] | None = None,
    ) -> RawDevelopment:
        decoder = self.decoder_for(path)
        if gamma is None:
            return decoder.develop(path, user_wb=user_wb, linear=linear)
        return decoder.develop(path, user_wb=user_wb, linear=linear, gamma=gamma)


def default_decoder() -> SuffixDecoder:
    """Décodeur de production : RAW par `rawpy`, raster par `RasterDecoder`."""
    return SuffixDecoder()
