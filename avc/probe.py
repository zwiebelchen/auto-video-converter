"""ffprobe-Aufruf und Datei-Katalog."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

from .config import config
from .db import DB

TMP_MARKER = ".avc-tmp."


def ffprobe(path: Path | str, timeout: int = 600) -> dict[str, Any]:
    """Liefert die wichtigsten Eckdaten einer Mediendatei."""
    proc = subprocess.run(
        [config.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "ffprobe fehlgeschlagen").strip()[-500:])
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio = [s.get("codec_name") for s in streams if s.get("codec_type") == "audio"]
    subs = [s.get("codec_name") for s in streams if s.get("codec_type") == "subtitle"]
    duration = fmt.get("duration") or (video or {}).get("duration")
    return {
        "vcodec": (video or {}).get("codec_name"),
        "width": (video or {}).get("width"),
        "height": (video or {}).get("height"),
        "pix_fmt": (video or {}).get("pix_fmt"),
        "color_transfer": (video or {}).get("color_transfer"),
        "color_primaries": (video or {}).get("color_primaries"),
        "acodecs": audio,
        "scodecs": subs,
        "duration": float(duration) if duration else None,
        "bitrate": int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
        "format_name": fmt.get("format_name"),
    }


def is_video_file(path: Path) -> bool:
    return (
        path.suffix.lower().lstrip(".") in config.video_extensions
        and TMP_MARKER not in path.name
        and not path.name.startswith("._")
    )


def iter_videos(paths: Iterable[Path | str]) -> Iterator[Path]:
    """Alle Videodateien unterhalb der Pfade (Dateien direkt, Ordner rekursiv)."""
    seen: set[str] = set()
    for p in paths:
        p = Path(p)
        if p.is_file():
            if is_video_file(p) and str(p) not in seen:
                seen.add(str(p))
                yield p
            continue
        if not p.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                f = Path(dirpath) / name
                if is_video_file(f) and str(f) not in seen:
                    seen.add(str(f))
                    yield f


def catalog(db: DB, path: Path, st: os.stat_result | None = None) -> dict[str, Any]:
    """Liest Datei-Infos aus dem Katalog; probt neu, wenn sich Größe/mtime geändert haben."""
    st = st or path.stat()
    row = db.one("SELECT * FROM files WHERE path=?", (str(path),))
    if row and row["size"] == st.st_size and row["mtime"] == st.st_mtime:
        row["acodecs"] = json.loads(row["acodecs"] or "[]")
        return row
    info: dict[str, Any]
    err = None
    try:
        info = ffprobe(path)
    except Exception as exc:  # noqa: BLE001 – Fehler wird gespeichert
        info, err = {}, str(exc)
    values = (
        str(path),
        st.st_size,
        st.st_mtime,
        path.suffix.lower().lstrip("."),
        info.get("vcodec"),
        json.dumps(info.get("acodecs", [])),
        info.get("width"),
        info.get("height"),
        info.get("duration"),
        info.get("bitrate"),
        err,
        time.time(),
    )
    db.x(
        "INSERT INTO files(path,size,mtime,container,vcodec,acodecs,width,height,duration,bitrate,probe_error,probed_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
        "size=excluded.size, mtime=excluded.mtime, container=excluded.container, vcodec=excluded.vcodec, "
        "acodecs=excluded.acodecs, width=excluded.width, height=excluded.height, duration=excluded.duration, "
        "bitrate=excluded.bitrate, probe_error=excluded.probe_error, probed_at=excluded.probed_at",
        values,
    )
    row = db.one("SELECT * FROM files WHERE path=?", (str(path),))
    assert row is not None
    row["acodecs"] = json.loads(row["acodecs"] or "[]")
    return row
