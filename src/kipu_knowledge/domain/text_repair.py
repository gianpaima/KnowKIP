"""Reparación determinista de textos y nombres dañados en datos abiertos del OECE.

En los Excel mensuales de CONOSCE las letras no ASCII llegan con frecuencia
reemplazadas por `¿` o secuencias rotas de cp850/cp1252 (`QUI¿ONES`, `JOS¿`,
`ADQUISICI¿N`, `ATENCIÃ"N`). Este módulo es dominio puro (solo stdlib) y
normaliza nombres de contratistas/entidades y descripciones de órdenes sin
dependencias externas ni índices de 23 millones de filas.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Callable

WordCounter = Callable[[str], int]

_PERDIDA = "\x01"
_PERDIDA_DOBLE = "\x02"
_PERDIDA_O_SOBRA = "\x03"
_MAYUSCULAS = "ÑÁÉÍÓÚÜ"
_MAX_COMBINATIONS = 4000

_PUNTUACION: tuple[tuple[str, str], ...] = (
    ("ÔÇ£", '"'),
    ("ÔÇØ", '"'),
    ("ÔÇ¥", '"'),
    ("ÔÇÖ", "'"),
    ("ÔÇÿ", "'"),
    ("ÔÇô", "-"),
    ("ÔÇö", "-"),
    ("ÔÇª", "..."),
    ("â€œ", '"'),
    ("â€\x9d", '"'),
    ("â€™", "'"),
    ("â€˜", "'"),
    ("â€“", "-"),
    ("â€”", "-"),
)
_GRAVES = str.maketrans("ÀÈÌÒÙàèìòù", "ÁÉÍÓÚáéíóú")
_N_GRADO = re.compile(
    r"(?<![A-Za-zÁÉÍÓÚÑÜáéíóúñü])([Nn])"
    r"(?:ï¿½|´¿¢|¿é¿¿|Ã¿Âo|Â[°º§]|¿¿|[¿ø§·¬])(?=\s?\d|\s|$)"
)
_MOJIBAKE_FIJO: tuple[tuple[str, str], ...] = (
    ("Ã¡", "á"),
    ("Ã©", "é"),
    ("Ã­", "í"),
    ("Ã³", "ó"),
    ("Ãº", "ú"),
    ("Ã±", "ñ"),
    ("ÃÁ", "Á"),
    ("Ã‰", "É"),
    ("Ã\x8d", "Í"),
    ("Ã“", "Ó"),
    ("Ãš", "Ú"),
    ("Ã‘", "Ñ"),
    ("ATENCIËN", "ATENCIÓN"),
    ("CAMPAÐA", "CAMPAÑA"),
    ("CAMPA¥A", "CAMPAÑA"),
)


def strip_diacritics_upper(text: str | None) -> str:
    """Mayúsculas, sin tildes y espacios colapsados: `Peña  García` -> `PENA GARCIA`."""
    raw = unicodedata.normalize("NFD", text or "")
    stripped = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return " ".join(stripped.upper().split())


def repair_missing_letters(
    word: str,
    counter: WordCounter,
    *,
    markers: str = _PERDIDA + _PERDIDA_DOBLE + _PERDIDA_O_SOBRA,
) -> str | None:
    """Rellena marcas de letra perdida eligiendo la palabra más frecuente en `counter`."""
    slots = [i for i, ch in enumerate(word) if ch in markers]
    if not slots:
        return word
    letters = [ch for ch in word if ch.isalpha()]
    lowercase = bool(letters) and sum(ch.islower() for ch in letters) * 2 > len(letters)
    alphabet = _MAYUSCULAS.lower() if lowercase else _MAYUSCULAS

    options: list[list[str]] = []
    for idx in slots:
        ch = word[idx]
        if ch == _PERDIDA_DOBLE:
            options.append(
                list(alphabet) + ["".join(pair) for pair in itertools.product(alphabet, repeat=2)]
            )
        elif ch == _PERDIDA_O_SOBRA:
            options.append([*list(alphabet), ""])
        else:
            options.append(list(alphabet))

    total = 1
    for opts in options:
        total *= len(opts)
    if total > _MAX_COMBINATIONS:
        return None

    best: str | None = None
    best_score = 0
    for choice in itertools.product(*options):
        parts = list(word)
        for idx, replacement in zip(slots, choice, strict=True):
            parts[idx] = replacement
        candidate = "".join(parts)
        if re.search("[Üü]", candidate) and not re.search("[Gg][Üü][EeIi]", candidate):
            continue
        hits = counter(strip_diacritics_upper(candidate))
        if hits > best_score or (hits and hits == best_score and re.search("[Üü]", candidate)):
            best = candidate
            best_score = hits
    return best


def repair_entity_name(name: str, lexicon: WordCounter | None = None) -> str:
    """Repara nombres de contratistas/entidades con `¿` de CONOSCE (`QUI¿ONES` -> `QUIÑONES`)."""
    cleaned = " ".join((name or "").split())
    if not cleaned:
        return ""
    for src, dst in _PUNTUACION:
        cleaned = cleaned.replace(src, dst)
    cleaned = cleaned.translate(_GRAVES)
    if "¿" not in cleaned:
        return cleaned

    def _fix_word(match: re.Match[str]) -> str:
        word = match.group(0)
        if lexicon is not None:
            found = repair_missing_letters(word, lexicon, markers="¿")
            if found:
                return found
            inner = word.strip("¿")
            if inner and "¿" not in inner and lexicon(strip_diacritics_upper(inner)) > 0:
                return word.replace("¿", '"')
        repaired = re.sub(r"(?<=G)¿(?=[EI])", "Ü", word)
        repaired = re.sub(r"(?<=[A-Z])¿S$", "'S", repaired)
        return re.sub(r"(?:(?<=[AEIOUY])|^)¿(?=[AEIOU])", "Ñ", repaired)

    cleaned = re.sub(r"[A-Z¿]*¿[A-Z¿]*", _fix_word, cleaned)
    return re.sub(r"(?<=N)¿(?=\s?\d)|(?<=\d)¿", "°", cleaned)


def repair_order_description(text: str | None) -> str:
    """Corrige puntuación, tildes graves y secuencias mojibake frecuentes en descripciones."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    for src, dst in _PUNTUACION:
        cleaned = cleaned.replace(src, dst)
    for src, dst in _MOJIBAKE_FIJO:
        cleaned = cleaned.replace(src, dst)
    cleaned = cleaned.translate(_GRAVES)
    cleaned = _N_GRADO.sub(r"\1°", cleaned)
    cleaned = re.sub(r"\bADQUISICI(?:¿|Ã\")N\b", "ADQUISICIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bCONTRATACI(?:¿|Ã\")N\b", "CONTRATACIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bATENCI(?:¿|Ã\")N\b", "ATENCIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bREPARACI(?:¿|Ã\")N\b", "REPARACIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bINSTALACI(?:¿|Ã\")N\b", "INSTALACIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bCAPACITACI(?:¿|Ã\")N\b", "CAPACITACIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bELABORACI(?:¿|Ã\")N\b", "ELABORACIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bEVALUACI(?:¿|Ã\")N\b", "EVALUACIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bGESTI(?:¿|Ã\")N\b", "GESTIÓN", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bT(?:¿|Ã%)CNIC([OA]S?)\b", r"TÉCNIC\1", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bVEH(?:¿|Ö)CULO(S?)\b", r"VEHÍCULO\1", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\bA(?:¿|Ñ)O(S?)\b", r"AÑO\1", cleaned, flags=re.IGNORECASE)


def classify_contractor_ruc(ruc: str | None) -> str:
    """Clasifica el código de proveedor de SEACE/CONOSCE."""
    code = (ruc or "").strip().upper()
    if re.fullmatch(r"10\d{9}", code):
        return "RUC_10"
    if re.fullmatch(r"20\d{9}", code):
        return "RUC_20"
    if re.fullmatch(r"L\d+", code):
        return "FOREIGN"
    return "OTHER"
