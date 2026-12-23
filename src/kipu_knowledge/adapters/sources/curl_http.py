"""Cliente HTTP sobre `curl.exe` nativo para portales del Estado peruano.

Aprovecha la pila TLS local de Windows para evitar bloqueos WAF (`HTTP 418`)
en `gob.pe` y los portales del OECE/SEACE, respetando siempre la regla 5
(`LIVE_SOURCE_ENABLED=true` obligatorio antes de cualquier petición viva).
"""

from __future__ import annotations

import shutil
import subprocess
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from kipu_knowledge import __version__
from kipu_knowledge.config import Settings, get_settings
from kipu_knowledge.domain.contracts import CaptureRecord

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)


class CivicHttpError(RuntimeError):
    """Error al consultar una fuente pública externa."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LiveSourceRequiredError(CivicHttpError):
    """Se intentó consultar la red con `LIVE_SOURCE_ENABLED=false`."""


def require_live_source(settings: Settings | None = None) -> Settings:
    cfg = settings or get_settings()
    if not cfg.live_source_enabled:
        raise LiveSourceRequiredError(
            "La consulta en vivo está deshabilitada (LIVE_SOURCE_ENABLED=false). "
            "Actívala explícitamente para esta ejecución tras revisar docs/source-policy.md."
        )
    return cfg


def _curl_executable() -> str | None:
    return shutil.which("curl.exe") or shutil.which("curl")


def fetch_bytes(
    url: str,
    *,
    params: dict[str, str] | list[tuple[str, str]] | None = None,
    accept: str = "application/json, text/html;q=0.9, */*;q=0.8",
    referer: str | None = None,
    timeout: int = 45,
    settings: Settings | None = None,
) -> tuple[int, str, bytes, CaptureRecord]:
    """Ejecuta GET y devuelve `(status_code, content_type, raw_bytes, CaptureRecord)`."""
    require_live_source(settings)
    full_url = url
    if params:
        qs = urllib.parse.urlencode(params)
        sep = "&" if "?" in url else "?"
        full_url = f"{url}{sep}{qs}"

    curl_bin = _curl_executable()
    marker = b"\n___KIPU_CURL_META___"
    now = datetime.now(UTC)

    if curl_bin:
        cmd = [
            curl_bin,
            "-sS",
            "-L",
            "--compressed",
            "--max-time",
            str(timeout),
            "--connect-timeout",
            "20",
            "-A",
            _BROWSER_UA,
            "-H",
            f"Accept: {accept}",
            "-H",
            "Accept-Language: es-PE,es;q=0.9,en;q=0.8",
        ]
        if referer:
            cmd += ["-H", f"Referer: {referer}"]
        cmd += ["-w", "\n___KIPU_CURL_META___%{http_code}|%{content_type}", full_url]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout + 15,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CivicHttpError(f"Error ejecutando curl contra {full_url}: {exc}") from exc

        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise CivicHttpError(f"curl falló ({proc.returncode}) en {full_url}: {err}")

        if marker not in proc.stdout:
            raise CivicHttpError(f"Respuesta inesperada de curl para {full_url}")

        body, meta_bytes = proc.stdout.rsplit(marker, 1)
        meta = meta_bytes.decode("ascii", errors="replace").strip()
        status_str, _, content_type = meta.partition("|")
        status_code = int(status_str) if status_str.isdigit() else 0
    else:
        headers = {
            "User-Agent": _BROWSER_UA,
            "Accept": accept,
            "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
        }
        if referer:
            headers["Referer"] = referer
        req = urllib.request.Request(full_url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status_code = int(resp.status)
                content_type = resp.headers.get("Content-Type", "")
                body = resp.read()
        except Exception as exc:
            raise CivicHttpError(f"Error HTTP en {full_url}: {exc}") from exc

    capture = CaptureRecord(
        requested_url=full_url,
        final_url=full_url,
        http_status=status_code,
        content_type=content_type or None,
        byte_length=len(body),
        captured_at=now,
        crawler_version=f"kipu-civic/{__version__}",
    )
    return status_code, content_type, body, capture


def download_file(
    url: str,
    destination: Path,
    *,
    timeout: int = 900,
    settings: Settings | None = None,
) -> int:
    """Descarga un archivo binario grande (p. ej. Excel CONOSCE) a `destination`."""
    require_live_source(settings)
    curl_bin = _curl_executable()
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")

    if curl_bin:
        cmd = [
            curl_bin,
            "-sS",
            "-L",
            "-A",
            _BROWSER_UA,
            "--max-time",
            str(timeout),
            "--connect-timeout",
            "30",
            "--speed-limit",
            "2000",
            "--speed-time",
            "60",
            "-w",
            "%{http_code}",
            "-o",
            str(partial),
            url,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout + 15,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            partial.unlink(missing_ok=True)
            raise CivicHttpError(f"Error descargando {url}: {exc}") from exc
        if proc.returncode != 0:
            partial.unlink(missing_ok=True)
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise CivicHttpError(f"curl falló ({proc.returncode}) descargando {url}: {err}")
        status_str = proc.stdout.decode("ascii", errors="replace").strip()
        status_code = int(status_str) if status_str.isdigit() else 0
    else:
        req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status_code = int(resp.status)
                partial.write_bytes(resp.read())
        except Exception as exc:
            partial.unlink(missing_ok=True)
            raise CivicHttpError(f"Error descargando {url}: {exc}") from exc

    if status_code == 200:
        partial.replace(destination)
    else:
        partial.unlink(missing_ok=True)
    return status_code
