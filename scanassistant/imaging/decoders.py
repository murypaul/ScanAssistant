"""Choix du décodeur d'une prise selon l'extension de son fichier.

Un RAW passe par `RawpyDecoder`, un TIFF, PNG ou JPEG par `RasterDecoder`.
Le choix ne lit que le suffixe : aucune détection de format sur le chemin
chaud.
"""

from __future__ import annotations

from pathlib import Path

from scanassistant.imaging.highlights import HighlightStats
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

    def measure_highlights(self, path: Path) -> HighlightStats | None:
        """Hautes lumières brûlées d'un RAW ; `None` pour un fichier raster
        (pas de mosaïque, donc pas de saturation du capteur à mesurer) ou un
        décodeur sans cette mesure."""
        decoder = self.decoder_for(path)
        measure = getattr(decoder, "measure_highlights", None)
        return measure(path) if measure is not None else None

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
