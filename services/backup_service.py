"""Database Backup & Restore Service for EduNexa (SQLite hot backup)."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from config import Config
from models.db import is_postgres


def _safe_backup_path(filename: str) -> Path:
    clean = Path(filename).name
    target = (Config.BACKUP_DIR / clean).resolve()
    if Config.BACKUP_DIR.resolve() not in target.parents:
        raise ValueError("Invalid backup filename.")
    return target


def create_backup(label: str = "manual") -> dict[str, Any]:
    Config.ensure_dirs()
    if is_postgres():
        return {"ok": False, "error": "PostgreSQL backups should be scheduled via pg_dump on the database host."}
    if not Config.SQLITE_PATH.exists():
        return {"ok": False, "error": "SQLite database file not found."}
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_label = "".join(c for c in label if c.isalnum() or c in ("-", "_"))[:24] or "manual"
    dest = Config.BACKUP_DIR / f"edunexa_{safe_label}_{stamp}.db"
    src_conn = sqlite3.connect(str(Config.SQLITE_PATH))
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return {"ok": True, "filename": dest.name, "size_kb": round(dest.stat().st_size / 1024, 1), "path": str(dest)}


def list_backups() -> list[dict[str, Any]]:
    Config.ensure_dirs()
    items = []
    for p in sorted(Config.BACKUP_DIR.glob("*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        items.append(
            {
                "filename": p.name,
                "size_kb": round(st.st_size / 1024, 1),
                "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    return items


def restore_backup(filename: str) -> dict[str, Any]:
    if is_postgres():
        return {"ok": False, "error": "Restore PostgreSQL databases using pg_restore."}
    src = _safe_backup_path(filename)
    if not src.exists():
        return {"ok": False, "error": "Backup file not found."}
    # Validate SQLite integrity before restoring
    con = sqlite3.connect(str(src))
    try:
        check = con.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            return {"ok": False, "error": "Backup integrity check failed."}
    finally:
        con.close()
    # Create safety snapshot before overwriting
    create_backup("pre_restore")
    shutil.copy2(str(src), str(Config.SQLITE_PATH))
    return {"ok": True, "restored": src.name}


def delete_backup(filename: str) -> dict[str, Any]:
    target = _safe_backup_path(filename)
    if not target.exists():
        return {"ok": False, "error": "Backup file not found."}
    target.unlink()
    return {"ok": True, "deleted": target.name}


def get_backup_file(filename: str) -> Path:
    target = _safe_backup_path(filename)
    if not target.exists():
        raise FileNotFoundError("Backup not found.")
    return target
