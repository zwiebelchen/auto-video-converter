"""Dünne, threadsichere SQLite-Schicht."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id          INTEGER PRIMARY KEY,
    path        TEXT UNIQUE NOT NULL,
    size        INTEGER,
    mtime       REAL,
    container   TEXT,
    vcodec      TEXT,
    acodecs     TEXT,
    width       INTEGER,
    height      INTEGER,
    duration    REAL,
    bitrate     INTEGER,
    probe_error TEXT,
    probed_at   REAL
);
CREATE TABLE IF NOT EXISTS profiles (
    id   INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    profile_id  INTEGER NOT NULL,
    paths       TEXT NOT NULL,
    cron        TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1,
    last_run    REAL,
    last_result TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL,
    profile_id  INTEGER NOT NULL,
    job_id      INTEGER,
    force       INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL,
    progress    REAL NOT NULL DEFAULT 0,
    created_at  REAL,
    started_at  REAL,
    finished_at REAL,
    size_before INTEGER,
    size_after  INTEGER,
    output_path TEXT,
    message     TEXT,
    log         TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_path ON tasks(path);
-- Merkt sich, was schon erledigt ist, damit Cron-Läufe nichts doppelt kodieren.
-- kind = 'source' (Quelle wurde mit diesem Profil verarbeitet, liegt noch da)
--      | 'output' (von uns erzeugte Datei, wird nie wieder angefasst)
CREATE TABLE IF NOT EXISTS processed (
    id         INTEGER PRIMARY KEY,
    path       TEXT NOT NULL,
    size       INTEGER,
    profile_id INTEGER,
    kind       TEXT NOT NULL,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_processed_path ON processed(path);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class DB:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.executescript(SCHEMA)

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def q(self, sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def x(self, sql: str, args: tuple | list = ()) -> int:
        """Führt eine Änderung aus; gibt lastrowid (INSERT) bzw. rowcount zurück."""
        with self._lock:
            cur = self.conn.execute(sql, args)
            return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount

    # --- Einstellungen -------------------------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.x(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    # --- Erledigt-Markierungen ----------------------------------------------
    def mark_processed(self, path: str, size: int | None, profile_id: int | None, kind: str) -> None:
        self.x(
            "INSERT INTO processed(path,size,profile_id,kind,created_at) VALUES(?,?,?,?,?)",
            (path, size, profile_id, kind, time.time()),
        )

    def is_processed(self, path: str, size: int, profile_id: int) -> str | None:
        """Grund als Text, wenn die Datei übersprungen werden soll, sonst None."""
        rows = self.q("SELECT size, profile_id, kind FROM processed WHERE path=?", (path,))
        for r in rows:
            if r["size"] != size:
                continue  # Datei hat sich seitdem geändert
            if r["kind"] == "output":
                return "vom Konverter erzeugte Datei"
            if r["profile_id"] == profile_id:
                return "bereits mit diesem Profil verarbeitet"
        return None

    def forget_processed(self, path: str) -> None:
        self.x("DELETE FROM processed WHERE path=?", (path,))
