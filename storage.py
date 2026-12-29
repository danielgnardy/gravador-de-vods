"""Persistência local em SQLite: alvos, autenticação por plataforma e histórico de gravações."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS targets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    platform    TEXT NOT NULL,
    handle      TEXT NOT NULL,
    url         TEXT,
    label       TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    state       TEXT NOT NULL DEFAULT 'monitorando',
    last_error  TEXT,
    last_check  REAL,
    created_at  REAL NOT NULL,
    UNIQUE(platform, handle)
);
CREATE TABLE IF NOT EXISTS platform_auth (
    platform     TEXT PRIMARY KEY,
    cookies_file TEXT,
    headers_json TEXT,
    updated_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recordings (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id      INTEGER NOT NULL,
    title          TEXT,
    started_at     REAL NOT NULL,
    ended_at       REAL,
    duration_s     REAL,
    size_bytes     INTEGER,
    work_dir       TEXT,
    parts_json     TEXT DEFAULT '[]',
    final_path     TEXT,
    status         TEXT NOT NULL DEFAULT 'gravando',   -- gravando | concluida | vazia | interrompida
    convert_status TEXT NOT NULL DEFAULT 'pendente',   -- pendente | ok | falhou
    error          TEXT
);
"""

# Estados de alvo
ST_MONITOR = "monitorando"
ST_RECORDING = "gravando"
ST_PAUSED = "pausado"
ST_ERROR = "erro"
ST_AUTH = "auth_necessaria"
ST_UNSUPPORTED = "nao_suportado"
ST_NOSPACE = "sem_espaco"


class Storage:
    def __init__(self, db_path: str | Path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # -- helpers --------------------------------------------------------
    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    # -- alvos ----------------------------------------------------------
    def add_target(self, platform: str, handle: str, url: str | None = None, label: str | None = None) -> int:
        cur = self._exec(
            "INSERT INTO targets(platform, handle, url, label, created_at) VALUES (?,?,?,?,?)",
            (platform.lower(), handle.strip(), url, label, time.time()),
        )
        return cur.lastrowid

    def list_targets(self, active_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM targets" + (" WHERE active=1" if active_only else "") + " ORDER BY platform, handle"
        return self._all(sql)

    def get_target(self, target_id: int) -> dict | None:
        return self._one("SELECT * FROM targets WHERE id=?", (target_id,))

    def set_active(self, target_id: int, active: bool) -> None:
        self._exec(
            "UPDATE targets SET active=?, state=? WHERE id=?",
            (1 if active else 0, ST_MONITOR if active else ST_PAUSED, target_id),
        )

    def set_state(self, target_id: int, state: str, error: str | None = None) -> None:
        self._exec("UPDATE targets SET state=?, last_error=? WHERE id=?", (state, error, target_id))

    def set_label_if_empty(self, target_id: int, label: str) -> None:
        self._exec("UPDATE targets SET label=? WHERE id=? AND (label IS NULL OR label='')", (label, target_id))

    def touch_check(self, target_id: int) -> None:
        self._exec("UPDATE targets SET last_check=? WHERE id=?", (time.time(), target_id))

    def remove_target(self, target_id: int) -> None:
        self._exec("DELETE FROM targets WHERE id=?", (target_id,))

    # -- autenticação ---------------------------------------------------
    def set_auth(self, platform: str, cookies_file: str | None = None, headers: dict | None = None) -> None:
        self._exec(
            "INSERT INTO platform_auth(platform, cookies_file, headers_json, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(platform) DO UPDATE SET cookies_file=excluded.cookies_file, "
            "headers_json=excluded.headers_json, updated_at=excluded.updated_at",
            (platform.lower(), cookies_file, json.dumps(headers or {}), time.time()),
        )

    def get_auth(self, platform: str) -> dict:
        row = self._one("SELECT * FROM platform_auth WHERE platform=?", (platform.lower(),))
        if not row:
            return {}
        return {
            "cookies_file": row["cookies_file"],
            "headers": json.loads(row["headers_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    # -- gravações ------------------------------------------------------
    def start_recording(self, target_id: int, work_dir: str, title: str | None = None) -> int:
        cur = self._exec(
            "INSERT INTO recordings(target_id, title, started_at, work_dir) VALUES (?,?,?,?)",
            (target_id, title, time.time(), work_dir),
        )
        return cur.lastrowid

    def update_recording(self, rec_id: int, **fields) -> None:
        if "parts" in fields:
            fields["parts_json"] = json.dumps(fields.pop("parts"))
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE recordings SET {cols} WHERE id=?", (*fields.values(), rec_id))

    def list_recordings(self, limit: int = 50, target_id: int | None = None) -> list[dict]:
        sql = (
            "SELECT r.*, t.platform, t.handle FROM recordings r "
            "LEFT JOIN targets t ON t.id=r.target_id "
        )
        params: tuple = ()
        if target_id is not None:
            sql += "WHERE r.target_id=? "
            params = (target_id,)
        sql += "ORDER BY r.started_at DESC LIMIT ?"
        return self._all(sql, (*params, limit))

    def unfinished_recordings(self) -> list[dict]:
        return self._all(
            "SELECT r.*, t.platform, t.handle FROM recordings r LEFT JOIN targets t ON t.id=r.target_id "
            "WHERE r.status='gravando' OR (r.status IN ('concluida','interrompida') AND r.convert_status IN ('pendente','falhou') AND r.work_dir IS NOT NULL)"
        )

    def oldest_finished(self) -> list[dict]:
        return self._all(
            "SELECT * FROM recordings WHERE final_path IS NOT NULL AND convert_status='ok' "
            "ORDER BY started_at ASC"
        )

    def reset_recording_states(self) -> None:
        """Na inicialização, nenhum alvo pode estar 'gravando'."""
        self._exec("UPDATE targets SET state=? WHERE state=? AND active=1", (ST_MONITOR, ST_RECORDING))
