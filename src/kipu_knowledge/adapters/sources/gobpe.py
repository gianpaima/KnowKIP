"""Adaptador de `www.gob.pe` (directorio de funcionarios y buscador de normas).

Separa las funciones puras de parseo (`parse_officials_page`, `parse_norms_search`)
de las llamadas HTTP vivas (`GobpeAdapter`), de modo que todas las pruebas corran
sin red sobre capturas reales congeladas.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from datetime import date
from typing import Any

from lxml import html as lxml_html

from kipu_knowledge.adapters.sources.curl_http import CivicHttpError, fetch_bytes
from kipu_knowledge.config import Settings, get_settings
from kipu_knowledge.domain.civic_models import (
    GobpeNormRecord,
    GobpeNormsBatch,
    GobpeOfficialRecord,
    GobpeOfficialsBatch,
    RawCaptureBlob,
)
from kipu_knowledge.domain.normalization import normalize_person_name

GOBPE_BASE = "https://www.gob.pe"

_SPANISH_MONTHS: dict[str, int] = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}


def _strip_html(fragment: str | None) -> str:
    if not fragment:
        return ""
    if "<" not in fragment:
        return " ".join(fragment.split())
    try:
        node = lxml_html.fromstring(f"<div>{fragment}</div>")
        return " ".join(node.text_content().split())
    except Exception:
        return " ".join(re.sub(r"<[^>]+>", " ", fragment).split())


def _extract_href(fragment: str | None) -> str | None:
    if not fragment:
        return None
    if "<" not in fragment:
        return fragment.strip() or None
    try:
        node = lxml_html.fromstring(f"<div>{fragment}</div>")
        links = node.xpath(".//a/@href")
        if links:
            return urllib.parse.urljoin(GOBPE_BASE, str(links[0]).strip())
    except Exception:
        pass
    return None


def parse_gobpe_date(raw: str | None) -> date | None:
    """Interpreta fechas de gob.pe (`2026-08-06`, `06/08/2026`, `6 de agosto de 2026`)."""
    text = (raw or "").strip()
    if not text:
        return None
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    dmy = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
    if dmy:
        try:
            return date(int(dmy.group(3)), int(dmy.group(2)), int(dmy.group(1)))
        except ValueError:
            return None
    verbose = re.search(
        r"(\d{1,2})\s+de\s+([a-záéíóúñ]+)\s+de\s+(\d{4})",
        text.lower(),
    )
    if verbose:
        month = _SPANISH_MONTHS.get(verbose.group(2))
        if month:
            try:
                return date(int(verbose.group(3)), month, int(verbose.group(1)))
            except ValueError:
                return None
    return None


def _extract_roles_from_html(html_bytes: bytes | None) -> dict[str, tuple[str, str]]:
    """Extrae `{nombre_normalizado: (cargo, profile_url)}` desde la hoja HTML de funcionarios."""
    if not html_bytes:
        return {}
    try:
        # Decodificar explícitamente en UTF-8: lxml asume Latin-1 sobre bytes sin <meta charset>
        # temprano y corrompía tildes ("DirecciÃ³n"), rompiendo además el cruce con el JSON.
        doc = lxml_html.fromstring(html_bytes.decode("utf-8", errors="replace"))
    except Exception:
        return {}
    container = doc.xpath("//div[contains(@class, 'officials-index')]")
    root = container[0] if container else doc
    mapping: dict[str, tuple[str, str]] = {}
    for anchor in root.xpath(".//a[@href]"):
        href = str(anchor.get("href") or "")
        if "/funcionarios/" not in href:
            continue
        link_text = " ".join(anchor.text_content().split())
        if not link_text or link_text == "Ver perfil profesional":
            continue
        parent = anchor.getparent()
        if parent is None:
            continue
        raw_lines = [line.strip() for line in parent.itertext() if line and line.strip()]
        if not raw_lines:
            continue
        name_card = raw_lines[0]
        role_card = raw_lines[1] if len(raw_lines) > 1 else ""
        key = normalize_person_name(name_card)
        if key:
            mapping[key] = (role_card, urllib.parse.urljoin(GOBPE_BASE, href))
    return mapping


def parse_officials_page(
    json_bytes: bytes, html_bytes: bytes | None = None
) -> list[GobpeOfficialRecord]:
    """Parsea una página JSON (+ HTML opcional para cargo/perfil) del directorio."""
    try:
        data: dict[str, Any] = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise CivicHttpError("La respuesta de funcionarios de gob.pe no es JSON válido") from exc

    role_map = _extract_roles_from_html(html_bytes)
    records: list[GobpeOfficialRecord] = []
    for raw in data.get("officials") or []:
        name = " ".join(str(raw.get("name") or "").split())
        if not name:
            continue
        dni_raw = str(raw.get("num_document") or "").strip() or None
        role_from_html, profile_from_html = role_map.get(normalize_person_name(name), ("", ""))
        role_title = str(raw.get("role") or role_from_html or "").strip()
        profile_url = str(raw.get("profile_url") or profile_from_html or "").strip() or None
        started_raw = str(raw.get("started_at") or "").strip() or None
        phone_base = str(raw.get("phone1") or "").strip()
        annex = str(raw.get("annex1") or "").strip()
        phone = (
            f"{phone_base} Anexo {annex}".strip() if phone_base and annex else phone_base or None
        )
        records.append(
            GobpeOfficialRecord(
                full_name=name,
                dni=dni_raw,
                role_title=role_title,
                started_at_raw=started_raw,
                started_at=parse_gobpe_date(started_raw),
                resolution_raw=str(raw.get("resolution") or "").strip() or None,
                email=str(raw.get("email") or "").strip() or None,
                phone=phone,
                profile_url=profile_url,
            )
        )
    return records


def parse_norms_search(json_bytes: bytes) -> tuple[int, list[GobpeNormRecord]]:
    """Parsea la respuesta JSON de `https://www.gob.pe/busquedas.json`."""
    try:
        raw: dict[str, Any] = json.loads(json_bytes.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise CivicHttpError("La respuesta de busquedas.json de gob.pe no es JSON válido") from exc

    attrs = (raw.get("data") or {}).get("attributes") or {}
    results = attrs.get("results") or []
    total_declared = int(attrs.get("total_count") or len(results))
    norms: list[GobpeNormRecord] = []
    for item in results:
        ext_id = str(item.get("id") or "").strip()
        page_url = _extract_href(item.get("url"))
        title = _strip_html(item.get("url")) or str(item.get("name_with_parent") or "").strip()
        if not ext_id:
            ext_id = page_url or title
        if not ext_id or not title:
            continue
        pub_raw = str(item.get("publication") or "").strip() or None
        norms.append(
            GobpeNormRecord(
                external_id=ext_id,
                code=str(item.get("name_with_parent") or "").strip() or None,
                title=title,
                doc_type=str(item.get("document_type") or item.get("searchable_type") or "").strip()
                or None,
                published_date=parse_gobpe_date(pub_raw),
                published_raw=pub_raw,
                issuer=str(item.get("content_sub_title_card") or "").strip() or None,
                summary=_strip_html(item.get("content") or item.get("subject")) or None,
                page_url=page_url,
                pdf_url=str(item.get("action_url") or "").strip() or None,
            )
        )
    return total_declared, norms


class GobpeAdapter:
    """Adaptador vivo para `www.gob.pe` (implementa `GobpeClient`)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()

    def fetch_officials(self, slug: str, *, max_pages: int = 50) -> GobpeOfficialsBatch:
        clean_slug = slug.strip().lower()
        base_url = f"{GOBPE_BASE}/institucion/{clean_slug}/funcionarios"
        seen: set[tuple[str, str]] = set()
        officials: list[GobpeOfficialRecord] = []
        captures: list[RawCaptureBlob] = []

        for page in range(1, max_pages + 1):
            url = base_url if page == 1 else f"{base_url}?sheet={page}"
            status_j, _, body_j, cap_j = fetch_bytes(
                url, accept="application/json", settings=self._settings
            )
            if status_j != 200:
                if page == 1:
                    raise CivicHttpError(
                        f"gob.pe respondió HTTP {status_j} en {url}", status_code=status_j
                    )
                break
            captures.append(
                RawCaptureBlob(url=url, content=body_j, capture=cap_j, representation="JSON")
            )

            _, _, body_h, cap_h = fetch_bytes(url, accept="text/html", settings=self._settings)
            captures.append(
                RawCaptureBlob(url=url, content=body_h, capture=cap_h, representation="HTML")
            )

            parsed = parse_officials_page(body_j, body_h)
            if not parsed:
                break
            added = 0
            for record in parsed:
                key = (record.full_name.upper(), record.dni or "")
                if key in seen:
                    continue
                seen.add(key)
                officials.append(record)
                added += 1
            if added == 0:
                break
            if self._settings.crawler_rate_limit_seconds > 0:
                time.sleep(min(self._settings.crawler_rate_limit_seconds, 1.0))

        return GobpeOfficialsBatch(
            institution_slug=clean_slug,
            officials=tuple(officials),
            captures=tuple(captures),
        )

    def fetch_norms(
        self,
        slug: str,
        *,
        term: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 100,
    ) -> GobpeNormsBatch:
        clean_slug = slug.strip().lower()
        params: list[tuple[str, str]] = [
            ("institucion[]", clean_slug),
            ("contenido[]", "normas"),
            ("limit", str(min(max(limit, 1), 500))),
        ]
        if term.strip():
            params.append(("term", term.strip()))
        if date_from.strip():
            params.append(("desde", date_from.strip()))
        if date_to.strip():
            params.append(("hasta", date_to.strip()))

        url = f"{GOBPE_BASE}/busquedas.json"
        status, _, body, cap = fetch_bytes(
            url, params=params, accept="application/json", settings=self._settings
        )
        if status != 200:
            raise CivicHttpError(
                f"gob.pe busquedas.json respondió HTTP {status}", status_code=status
            )
        total, norms = parse_norms_search(body)
        return GobpeNormsBatch(
            institution_slug=clean_slug,
            total_declared=total,
            norms=tuple(norms[:limit]),
            captures=(
                RawCaptureBlob(
                    url=cap.requested_url or url,
                    content=body,
                    capture=cap,
                    representation="JSON",
                ),
            ),
        )
