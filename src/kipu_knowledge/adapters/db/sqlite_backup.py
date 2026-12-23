"""Respaldo online verificado de SQLite mediante `sqlite3.Connection.backup()`.

Copia la base incluso con `journal_mode=WAL` activo y lectores/escritores en
marcha, verifica `PRAGMA integrity_check` sobre la copia y escribe un archivo
`.sha256` adjunto antes de mover el snapshot a su destino final (p. ej. una
carpeta sincronizada en Drive).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


class SqliteBackupError(RuntimeError):
    """Fallo al generar o verificar un respaldo SQLite."""


@dataclass(frozen=True, slots=True)
class SqliteBackupResult:
    source_path: Path
    backup_path: Path
    checksum_path: Path
    sha256: str
    byte_length: int
    integrity_ok: bool


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def backup_sqlite_database(
    source_path: Path,
    backup_dir: Path,
    *,
    timestamp: datetime | None = None,
) -> SqliteBackupResult:
    """Genera un respaldo consistente y verificado de `source_path` en `backup_dir`."""
    resolved_source = Path(source_path).resolve()
    if not resolved_source.is_file():
        raise SqliteBackupError(f"La base SQLite no existe: {resolved_source}")

    target_dir = Path(backup_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    moment = (timestamp or datetime.now(UTC)).astimezone(UTC)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    stem = resolved_source.stem or "kipu"
    final_path = target_dir / f"{stem}-{stamp}.sqlite"
    tmp_path = target_dir / f".{final_path.name}.{os.getpid()}.tmp"

    try:
        with (
            closing(sqlite3.connect(str(resolved_source), timeout=15.0)) as src_conn,
            closing(sqlite3.connect(str(tmp_path))) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            dst_conn.commit()
            row = dst_conn.execute("PRAGMA integrity_check").fetchone()
            integrity_result = str(row[0]) if row else ""
            if integrity_result.lower() != "ok":
                raise SqliteBackupError(
                    f"El respaldo falló PRAGMA integrity_check: {integrity_result!r}"
                )

        digest = _sha256_file(tmp_path)
        size = tmp_path.stat().st_size
        tmp_path.replace(final_path)

        checksum_path = final_path.with_suffix(final_path.suffix + ".sha256")
        checksum_path.write_text(f"{digest}  {final_path.name}\n", encoding="utf-8")
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return SqliteBackupResult(
        source_path=resolved_source,
        backup_path=final_path,
        checksum_path=checksum_path,
        sha256=digest,
        byte_length=size,
        integrity_ok=True,
    )
