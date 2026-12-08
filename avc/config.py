"""Konfiguration über Umgebungsvariablen (für den Docker-Betrieb gedacht)."""

from __future__ import annotations

import os
from pathlib import Path


def _paths(value: str) -> list[Path]:
    return [Path(p).resolve() for p in value.split(":") if p.strip()]


class Config:
    def __init__(self) -> None:
        # Persistente Daten (SQLite-DB, Logs)
        self.data_dir = Path(os.environ.get("AVC_DATA_DIR", "/config"))
        # Library-Wurzeln, mehrere mit ":" getrennt. Nur innerhalb dieser Pfade
        # darf die Web-UI browsen und Dateien in die Queue stellen.
        self.library_roots = _paths(os.environ.get("AVC_LIBRARY_PATHS", "/library"))
        self.host = os.environ.get("AVC_HOST", "0.0.0.0")
        self.port = int(os.environ.get("AVC_PORT", "8080"))
        # Startwert; zur Laufzeit in den Einstellungen änderbar
        self.default_workers = int(os.environ.get("AVC_WORKERS", "1"))
        self.max_workers = int(os.environ.get("AVC_MAX_WORKERS", "8"))
        self.timezone = os.environ.get("TZ", "Europe/Berlin")
        self.ffmpeg = os.environ.get("AVC_FFMPEG", "ffmpeg")
        self.ffprobe = os.environ.get("AVC_FFPROBE", "ffprobe")
        self.video_extensions = {
            e.strip().lower().lstrip(".")
            for e in os.environ.get(
                "AVC_VIDEO_EXTENSIONS",
                "mkv,mp4,m4v,avi,mov,wmv,flv,webm,ts,m2ts,mts,mpg,mpeg,vob,3gp,ogv,divx,asf",
            ).split(",")
            if e.strip()
        }

    @property
    def db_path(self) -> Path:
        return self.data_dir / "avc.sqlite3"


config = Config()
