"""REST-API und Auslieferung der Web-UI."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import __version__
from .config import config
from .db import DB
from .engine import Engine, PathError, check_library_path, parse_cron
from .probe import is_video_file
from .profiles import Profile, library_root_of

STATIC = Path(__file__).parent / "static"


class EnqueueRequest(BaseModel):
    paths: list[str] = Field(min_length=1)
    profile_id: int
    force: bool = False
    dry_run: bool = False


class JobIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    profile_id: int
    paths: list[str] = Field(min_length=1)
    cron: str = ""
    enabled: bool = True


class SettingsIn(BaseModel):
    workers: Optional[int] = Field(None, ge=0)
    paused: Optional[bool] = None


def create_app(db_path: Optional[str] = None, start_engine: bool = True) -> FastAPI:
    db = DB(db_path or config.db_path)
    engine = Engine(db)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if start_engine:
            engine.start()
        yield
        engine.stop()

    app = FastAPI(title="auto-video-converter", version=__version__, lifespan=lifespan)
    app.state.db = db
    app.state.engine = engine

    def err(exc: Exception, code: int = 400) -> HTTPException:
        if isinstance(exc, ValidationError):
            msg = "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
            return HTTPException(code, msg)
        return HTTPException(code, str(exc))

    # ------------------------------------------------------------ status
    @app.get("/api/status")
    def status() -> dict[str, Any]:
        counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM tasks GROUP BY status")}
        running = db.q(
            "SELECT t.id, t.path, t.progress, t.started_at, t.size_before, p.name profile "
            "FROM tasks t LEFT JOIN profiles p ON p.id=t.profile_id WHERE t.status='running' ORDER BY t.started_at"
        )
        acts = sorted(engine.activities.values(), key=lambda a: a["started"], reverse=True)[:10]
        return {
            "version": __version__,
            "workers": engine.workers,
            "max_workers": config.max_workers,
            "paused": engine.paused,
            "counts": counts,
            "running": running,
            "activities": [{k: v for k, v in a.items() if k != "items"} for a in acts],
            "library_roots": [str(r) for r in config.library_roots],
        }

    @app.put("/api/settings")
    def put_settings(s: SettingsIn) -> dict[str, Any]:
        if s.workers is not None:
            engine.set_workers(s.workers)
        if s.paused is not None:
            engine.set_paused(s.paused)
        return {"workers": engine.workers, "paused": engine.paused}

    @app.get("/api/capabilities")
    def capabilities() -> dict[str, Any]:
        try:
            out = subprocess.run([config.ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                                 text=True, timeout=20).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        names = {line.split()[1] for line in out.splitlines() if line.startswith(" V") and len(line.split()) > 1}
        dri = sorted(str(p) for p in Path("/dev/dri").glob("renderD*")) if Path("/dev/dri").exists() else []
        try:
            version = subprocess.run([config.ffmpeg, "-version"], capture_output=True, text=True,
                                     timeout=10).stdout.splitlines()[0]
        except (OSError, subprocess.TimeoutExpired, IndexError):
            version = "ffmpeg nicht gefunden"
        return {
            "ffmpeg": version,
            "encoders": sorted(n for n in names if any(c in n for c in ("264", "265", "hevc", "av1"))),
            "render_devices": dri,
            "nvidia": bool(shutil.which("nvidia-smi")) or Path("/dev/nvidia0").exists(),
        }

    # ------------------------------------------------------------ browse
    @app.get("/api/browse")
    def browse(path: str = "") -> dict[str, Any]:
        if not path:
            return {"path": "", "parent": None, "dirs": [{"name": str(r), "path": str(r)} for r in config.library_roots],
                    "files": []}
        try:
            p = check_library_path(path)
        except PathError as exc:
            raise err(exc, 404) from exc
        if not p.is_dir():
            raise HTTPException(400, "kein Ordner")
        dirs, files = [], []
        try:
            entries = sorted(p.iterdir(), key=lambda e: e.name.lower())
        except PermissionError as exc:
            raise HTTPException(403, "keine Leserechte") from exc
        known = {r["path"]: r for r in db.q("SELECT path, vcodec, width, height, duration FROM files WHERE path LIKE ?",
                                            (str(p).rstrip("/") + "/%",))}
        for e in entries:
            if e.name.startswith("."):
                continue
            if e.is_dir():
                dirs.append({"name": e.name, "path": str(e)})
            elif e.is_file() and is_video_file(e):
                k = known.get(str(e), {})
                try:
                    size = e.stat().st_size
                except OSError:
                    size = None
                files.append({"name": e.name, "path": str(e), "size": size, "vcodec": k.get("vcodec"),
                              "width": k.get("width"), "height": k.get("height"), "duration": k.get("duration")})
        root = library_root_of(p)
        is_root = p == root
        return {"path": str(p), "root": str(root), "parent": "" if is_root else str(p.parent),
                "dirs": dirs, "files": files}

    # ------------------------------------------------------------ profiles
    def profile_out(row: dict[str, Any]) -> dict[str, Any]:
        data = json.loads(row["data"])
        data.update(id=row["id"], name=row["name"])
        return data

    @app.get("/api/profiles")
    def list_profiles() -> list[dict[str, Any]]:
        return [profile_out(r) for r in db.q("SELECT * FROM profiles ORDER BY name")]

    @app.get("/api/profiles/defaults")
    def profile_defaults() -> dict[str, Any]:
        return Profile(name="Neues Profil", suffix=".hevc").model_dump()

    @app.post("/api/profiles")
    def create_profile(data: dict[str, Any]) -> dict[str, Any]:
        try:
            p = Profile(**{k: v for k, v in data.items() if k != "id"})
        except ValidationError as exc:
            raise err(exc) from exc
        if db.one("SELECT id FROM profiles WHERE name=?", (p.name,)):
            raise HTTPException(400, "Ein Profil mit diesem Namen existiert bereits")
        pid = db.x("INSERT INTO profiles(name,data) VALUES(?,?)", (p.name, p.model_dump_json()))
        return profile_out(db.one("SELECT * FROM profiles WHERE id=?", (pid,)))

    @app.put("/api/profiles/{pid}")
    def update_profile(pid: int, data: dict[str, Any]) -> dict[str, Any]:
        if not db.one("SELECT id FROM profiles WHERE id=?", (pid,)):
            raise HTTPException(404, "Profil nicht gefunden")
        try:
            p = Profile(**{k: v for k, v in data.items() if k != "id"})
        except ValidationError as exc:
            raise err(exc) from exc
        if db.one("SELECT id FROM profiles WHERE name=? AND id!=?", (p.name, pid)):
            raise HTTPException(400, "Ein Profil mit diesem Namen existiert bereits")
        db.x("UPDATE profiles SET name=?, data=? WHERE id=?", (p.name, p.model_dump_json(), pid))
        return profile_out(db.one("SELECT * FROM profiles WHERE id=?", (pid,)))

    @app.delete("/api/profiles/{pid}")
    def delete_profile(pid: int) -> dict[str, Any]:
        if db.one("SELECT id FROM jobs WHERE profile_id=?", (pid,)):
            raise HTTPException(400, "Profil wird noch von einem Job verwendet")
        if db.one("SELECT id FROM tasks WHERE profile_id=? AND status IN ('queued','running')", (pid,)):
            raise HTTPException(400, "Profil hat noch offene Aufgaben")
        db.x("DELETE FROM profiles WHERE id=?", (pid,))
        return {"ok": True}

    # ------------------------------------------------------------ jobs
    def job_out(row: dict[str, Any]) -> dict[str, Any]:
        row = dict(row)
        row["paths"] = json.loads(row["paths"])
        row["enabled"] = bool(row["enabled"])
        row["next_run"] = engine.next_run(row["id"])
        return row

    def validate_job(j: JobIn) -> list[str]:
        if not db.one("SELECT id FROM profiles WHERE id=?", (j.profile_id,)):
            raise HTTPException(400, "Profil nicht gefunden")
        if j.cron.strip():
            try:
                parse_cron(j.cron)
            except ValueError as exc:
                raise err(exc) from exc
        try:
            return [str(check_library_path(p)) for p in j.paths]
        except PathError as exc:
            raise err(exc) from exc

    @app.get("/api/jobs")
    def list_jobs() -> list[dict[str, Any]]:
        return [job_out(r) for r in db.q("SELECT * FROM jobs ORDER BY name")]

    @app.post("/api/jobs")
    def create_job(j: JobIn) -> dict[str, Any]:
        paths = validate_job(j)
        jid = db.x("INSERT INTO jobs(name,profile_id,paths,cron,enabled) VALUES(?,?,?,?,?)",
                   (j.name, j.profile_id, json.dumps(paths), j.cron.strip(), int(j.enabled)))
        engine.sync_schedule()
        return job_out(db.one("SELECT * FROM jobs WHERE id=?", (jid,)))

    @app.put("/api/jobs/{jid}")
    def update_job(jid: int, j: JobIn) -> dict[str, Any]:
        if not db.one("SELECT id FROM jobs WHERE id=?", (jid,)):
            raise HTTPException(404, "Job nicht gefunden")
        paths = validate_job(j)
        db.x("UPDATE jobs SET name=?, profile_id=?, paths=?, cron=?, enabled=? WHERE id=?",
             (j.name, j.profile_id, json.dumps(paths), j.cron.strip(), int(j.enabled), jid))
        engine.sync_schedule()
        return job_out(db.one("SELECT * FROM jobs WHERE id=?", (jid,)))

    @app.delete("/api/jobs/{jid}")
    def delete_job(jid: int) -> dict[str, Any]:
        db.x("DELETE FROM jobs WHERE id=?", (jid,))
        engine.sync_schedule()
        return {"ok": True}

    @app.post("/api/jobs/{jid}/run")
    def run_job(jid: int, dry_run: bool = False) -> dict[str, Any]:
        try:
            return engine.run_job(jid, dry_run=dry_run)
        except KeyError as exc:
            raise err(exc, 404) from exc

    # ------------------------------------------------------------ enqueue
    @app.post("/api/enqueue")
    def enqueue(req: EnqueueRequest) -> dict[str, Any]:
        try:
            paths = [str(check_library_path(p)) for p in req.paths]
            engine.get_profile(req.profile_id)
        except (PathError, KeyError) as exc:
            raise err(exc) from exc
        label = ("Vorschau" if req.dry_run else "Manuell") + f": {len(paths)} Pfad(e)"
        return engine.run_in_background(
            "preview" if req.dry_run else "manual", label,
            lambda act: engine.scan_and_enqueue(paths, req.profile_id, force=req.force,
                                                dry_run=req.dry_run, act=act),
        )

    @app.get("/api/activities/{aid}")
    def activity(aid: str) -> dict[str, Any]:
        a = engine.activities.get(aid)
        if not a:
            raise HTTPException(404, "unbekannt")
        return a

    # ------------------------------------------------------------ tasks
    @app.get("/api/tasks")
    def list_tasks(status: str = Query("", description="kommagetrennt"), limit: int = 200, offset: int = 0):
        where, args = "", []
        if status:
            st = [s for s in status.split(",") if s]
            where = f"WHERE t.status IN ({','.join('?' * len(st))})"
            args = st
        rows = db.q(
            "SELECT t.id, t.path, t.status, t.progress, t.created_at, t.started_at, t.finished_at, t.size_before, "
            "t.size_after, t.output_path, t.message, t.job_id, t.force, p.name profile "
            f"FROM tasks t LEFT JOIN profiles p ON p.id=t.profile_id {where} "
            "ORDER BY CASE t.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, "
            "CASE WHEN t.status IN ('running','queued') THEN t.id ELSE -COALESCE(t.finished_at,0) END LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return rows

    @app.get("/api/tasks/{tid}")
    def get_task(tid: int) -> dict[str, Any]:
        t = db.one("SELECT t.*, p.name profile FROM tasks t LEFT JOIN profiles p ON p.id=t.profile_id WHERE t.id=?",
                   (tid,))
        if not t:
            raise HTTPException(404, "Task nicht gefunden")
        return t

    @app.post("/api/tasks/{tid}/cancel")
    def cancel_task(tid: int) -> dict[str, Any]:
        return {"ok": engine.cancel_task(tid)}

    @app.post("/api/tasks/{tid}/retry")
    def retry_task(tid: int) -> dict[str, Any]:
        new = engine.retry_task(tid)
        if not new:
            raise HTTPException(400, "Task kann nicht wiederholt werden")
        return {"id": new}

    @app.post("/api/tasks/cancel-queued")
    def cancel_queued() -> dict[str, Any]:
        n = db.x("UPDATE tasks SET status='cancelled', finished_at=?, message=? WHERE status='queued'",
                 (time.time(), "über „Alle wartenden abbrechen“ entfernt"))
        return {"cancelled": n}

    @app.delete("/api/tasks")
    def clear_history(status: str = "done,skipped,cancelled,failed") -> dict[str, Any]:
        st = [s for s in status.split(",") if s and s not in ("queued", "running")]
        if not st:
            return {"deleted": 0}
        n = db.x(f"DELETE FROM tasks WHERE status IN ({','.join('?' * len(st))})", st)
        return {"deleted": n}

    # ------------------------------------------------------------ processed
    @app.post("/api/forget")
    def forget(req: dict[str, str]) -> dict[str, Any]:
        """Erledigt-Markierung einer Datei löschen, damit sie erneut verarbeitet werden kann."""
        path = req.get("path", "")
        db.forget_processed(path)
        return {"ok": True}

    # ------------------------------------------------------------ UI
    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def run() -> None:
    import uvicorn

    logging.basicConfig(level=os.environ.get("AVC_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(), host=config.host, port=config.port, log_level="warning")


if __name__ == "__main__":
    run()
