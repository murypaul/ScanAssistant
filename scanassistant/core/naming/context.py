"""Valeurs disponibles pour un nom : saisie directe, ligne de CSV, horloge fournie."""

from __future__ import annotations

import csv
import io
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from scanassistant.project.inventory import DELIMITER_CANDIDATES

FieldValue = str | int


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).strip().casefold()


@dataclass(frozen=True)
class NamingContext:
    """Origines combinables d'un nom.

    - `values` : saisie directe (champ nommé -> valeur) ; prioritaire.
    - `columns` : ligne de CSV, toutes les colonnes (`{col:<nom>}`, ou `{nom}` si
      `values` n'a pas ce champ et que la colonne a un nom d'identifiant).
    - `now` : date de référence de `{date}` ; le moteur ne lit jamais l'horloge.
    """

    values: Mapping[str, FieldValue] = field(default_factory=dict)
    columns: Mapping[str, str] = field(default_factory=dict)
    now: datetime | None = None

    @classmethod
    def from_row(
        cls,
        row: Mapping[str, str],
        values: Mapping[str, FieldValue] | None = None,
        now: datetime | None = None,
    ) -> NamingContext:
        """Contexte d'une ligne de CSV, complété d'éventuelles saisies directes."""
        return cls(values=dict(values or {}), columns=dict(row), now=now)

    def column(self, name: str) -> str | None:
        """Valeur d'une colonne : nom exact, sinon sans casse ni espaces de bord (NFC)."""
        if name in self.columns:
            return self.columns[name]
        wanted = _fold(name)
        for key, value in self.columns.items():
            if _fold(key) == wanted:
                return value
        return None

    def get(self, name: str) -> str | None:
        """Valeur d'un champ simple : saisie directe d'abord, puis colonne de même nom."""
        if name in self.values:
            return str(self.values[name])
        return self.column(name)

    def with_values(self, **values: FieldValue) -> NamingContext:
        """Copie avec des saisies directes ajoutées ou remplacées."""
        return NamingContext({**self.values, **values}, self.columns, self.now)


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    """Lit un CSV quelconque (première ligne = noms de colonnes) ; lignes vides ignorées.

    Aucune colonne n'est imposée : toutes sont exposées. UTF-8 (avec ou sans BOM),
    repli cp1252 ; séparateur détecté parmi `;`, `,` et tabulation.
    """
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    delimiter = ";"
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters="".join(DELIMITER_CANDIDATES))
        if dialect.delimiter in DELIMITER_CANDIDATES:
            delimiter = dialect.delimiter
    except csv.Error:
        pass
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    rows: list[dict[str, str]] = []
    for record in reader:
        row = {(k or "").strip(): (v or "") for k, v in record.items() if k is not None}
        if any(v.strip() for v in row.values()):
            rows.append(row)
    return rows


def contexts_from_rows(
    rows: list[dict[str, str]],
    start: int = 0,
    values: Mapping[str, FieldValue] | None = None,
    now: datetime | None = None,
) -> Iterator[NamingContext]:
    """Contextes des lignes à partir de `start` (la « ligne suivante » de l'inventaire)."""
    for row in rows[start:]:
        yield NamingContext.from_row(row, values, now)
