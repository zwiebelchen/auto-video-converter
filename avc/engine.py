"""Queue, Worker, Scan-Läufe und Cron-Scheduler."""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat as statmod
import subprocess
import threading
import time
import uuid
from collections import Counter, deque
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import config
from .db import DB
from .probe import catalog, ffprobe, iter_videos
from .profiles import (
    DEFAULT_PROFILES,
    Profile,
    archive_path,
    build_command,
    library_root_of,
    should_process,
    target_path,
    temp_path,
    unique_path,
)

log = logging.getLogger("avc")

ACTIVE = ("queued", "running")


class PathError(ValueError):
    pass


def check_library_path(path: str | Path) -> Path:
    """Nur Pfade innerhalb der Library-Wurzeln sind erlaubt."""
    p = Path(path).resolve()
    if library_root_of(p) is None:
        raise PathError(f"Pfad liegt außerhalb der Library: {path}")
    if not p.exists():
        raise PathError(f"Pfad existiert nicht: {path}")
    return p


def parse_cron(expr: str) -> CronTrigger:
    try:
        return CronTrigger.from_crontab(expr.strip(), timezone=config.timezone)
    except ValueError as exc:
        raise ValueError(f"Ungültiger Cron-Ausdruck '{expr}': {exc}") from exc


class Engine:
    def __init__(self, db: DB) -> None:
        self.db = db
        self.activities: dict[str, dict[str, Any]] = {}
        self._procs: dict[int, subprocess.Popen] = {}
        self._cancel: set[int] = set()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.scheduler = BackgroundScheduler(timezone=config.timezone)

    # ------------------------------------------------------------------ setup
    def start(self) -> None:
        self._seed_profiles()
        # Nach einem Absturz/Neustart hängengebliebene Tasks wieder einreihen
        self.db.x("UPDATE tasks SET status='queued', progress=0 WHERE status='running'")
        for i in range(config.max_workers):
            t = threading.Thread(target=self._worker_loop, args=(i,), name=f"worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        self.scheduler.start()
        self.sync_schedule()

    def stop(self) -> None:
        # Laufende ffmpeg-Prozesse beenden; die Tasks werden NICHT als abgebrochen
        # markiert, sondern wieder eingereiht und nach dem Neustart neu begonnen.
        self._stop.set()
        for proc in list(self._procs.values()):
            proc.kill()  # Ergebnis wird ohnehin verworfen, kein Flush nötig
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def _seed_profiles(self) -> None:
        if self.db.one("SELECT id FROM profiles LIMIT 1"):
            return
        for p in DEFAULT_PROFILES:
            self.db.x("INSERT INTO profiles(name,data) VALUES(?,?)", (p.name, p.model_dump_json()))

    # --------------------------------------------------------------- settings
    @property
    def workers(self) -> int:
        return int(self.db.get_setting("workers", config.default_workers))

    def set_workers(self, n: int) -> None:
        self.db.set_setting("workers", max(0, min(int(n), config.max_workers)))

    @property
    def paused(self) -> bool:
        return bool(self.db.get_setting("paused", False))

    def set_paused(self, value: bool) -> None:
        self.db.set_setting("paused", bool(value))

    # --------------------------------------------------------------- profiles
    def get_profile(self, profile_id: int) -> Profile:
        row = self.db.one("SELECT * FROM profiles WHERE id=?", (profile_id,))
        if not row:
            raise KeyError(f"Profil {profile_id} nicht gefunden")
        data = json.loads(row["data"])
        data["name"] = row["name"]
        return Profile(**data)

    # -------------------------------------------------------------- activity
    def _new_activity(self, kind: str, label: str) -> dict[str, Any]:
        act = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "label": label,
            "status": "running",
            "scanned": 0,
            "queued": 0,
            "skipped": 0,
            "reasons": {},
            "items": [],
            "error": None,
            "started": time.time(),
            "finished": None,
        }
        self.activities[act["id"]] = act
        # alte Aktivitäten aufräumen
        done = sorted(
            (a for a in self.activities.values() if a["finished"]), key=lambda a: a["finished"], reverse=True
        )
        for old in done[20:]:
            self.activities.pop(old["id"], None)
        return act

    def run_in_background(self, kind: str, label: str, fn: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        act = self._new_activity(kind, label)

        def runner() -> None:
            try:
                fn(act)
                act["status"] = "done"
            except Exception as exc:  # noqa: BLE001
                log.exception("Aktivität %s fehlgeschlagen", label)
                act["status"] = "error"
                act["error"] = str(exc)
            finally:
                act["finished"] = time.time()

        threading.Thread(target=runner, name=f"act-{act['id']}", daemon=True).start()
        return act

    # ------------------------------------------------------- scan + enqueue
    def scan_and_enqueue(
        self,
        paths: Iterable[str | Path],
        profile_id: int,
        *,
        job_id: Optional[int] = None,
        force: bool = False,
        dry_run: bool = False,
        act: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Sucht Videos unter `paths` und stellt passende in die Queue (oder zeigt sie nur an)."""
        profile = self.get_profile(profile_id)
        act = act if act is not None else self._new_activity("scan", "Scan")
        reasons: Counter[str] = Counter()
        roots = [check_library_path(p) for p in paths]

        for f in iter_videos(roots):
            if self._stop.is_set():
                break
            act["scanned"] += 1
            try:
                st = f.stat()
                info = catalog(self.db, f, st)
            except OSError as exc:
                reasons[f"nicht lesbar: {exc.strerror}"] += 1
                continue

            reason: Optional[str] = None
            if self.db.one(
                "SELECT id FROM tasks WHERE path=? AND status IN ('queued','running') LIMIT 1", (str(f),)
            ):
                reason = "bereits in der Warteschlange"
            elif not force:
                reason = self.db.is_processed(str(f), st.st_size, profile_id)
                if reason is None:
                    ok, why = should_process(info, profile)
                    reason = None if ok else why

            if reason:
                act["skipped"] += 1
                reasons[_reason_group(reason)] += 1
                if dry_run and len(act["items"]) < 2000:
                    act["items"].append({"path": str(f), "action": "skip", "reason": reason,
                                         "vcodec": info.get("vcodec"), "size": st.st_size})
            else:
                act["queued"] += 1
                if dry_run:
                    if len(act["items"]) < 2000:
                        act["items"].append({"path": str(f), "action": "queue", "reason": "",
                                             "vcodec": info.get("vcodec"), "size": st.st_size})
                else:
                    self.db.x(
                        "INSERT INTO tasks(path,profile_id,job_id,force,status,created_at,size_before) "
                        "VALUES(?,?,?,?, 'queued', ?, ?)",
                        (str(f), profile_id, job_id, int(force), time.time(), st.st_size),
                    )
            act["reasons"] = dict(reasons)
        return act

    def run_job(self, job_id: int, *, dry_run: bool = False) -> dict[str, Any]:
        job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise KeyError(f"Job {job_id} nicht gefunden")
        for a in self.activities.values():
            if a["kind"] == f"job:{job_id}" and a["status"] == "running" and not dry_run:
                return a  # läuft schon
        paths = json.loads(job["paths"])

        def fn(act: dict[str, Any]) -> None:
            self.scan_and_enqueue(paths, job["profile_id"], job_id=job_id, dry_run=dry_run, act=act)
            if not dry_run:
                summary = f"{act['scanned']} gefunden, {act['queued']} eingereiht, {act['skipped']} übersprungen"
                self.db.x("UPDATE jobs SET last_run=?, last_result=? WHERE id=?", (time.time(), summary, job_id))

        kind = f"preview:{job_id}" if dry_run else f"job:{job_id}"
        label = ("Vorschau: " if dry_run else "Job: ") + job["name"]
        return self.run_in_background(kind, label, fn)

    # -------------------------------------------------------------- schedule
    def sync_schedule(self) -> None:
        for j in self.scheduler.get_jobs():
            j.remove()
        for job in self.db.q("SELECT * FROM jobs WHERE enabled=1 AND cron IS NOT NULL AND cron != ''"):
            try:
                trigger = parse_cron(job["cron"])
            except ValueError:
                log.warning("Job %s hat ungültigen Cron-Ausdruck %r", job["id"], job["cron"])
                continue
            self.scheduler.add_job(
                self._scheduled_run, trigger, args=[job["id"]], id=f"job-{job['id']}",
                max_instances=1, coalesce=True, misfire_grace_time=3600,
            )

    def _scheduled_run(self, job_id: int) -> None:
        log.info("Geplanter Lauf von Job %s", job_id)
        try:
            self.run_job(job_id)
        except KeyError:
            pass

    def next_run(self, job_id: int) -> Optional[float]:
        j = self.scheduler.get_job(f"job-{job_id}")
        return j.next_run_time.timestamp() if j and j.next_run_time else None

    # ---------------------------------------------------------------- tasks
    def cancel_task(self, task_id: int) -> bool:
        if self.db.x("UPDATE tasks SET status='cancelled', finished_at=?, message=? WHERE id=? AND status='queued'",
                     (time.time(), "aus der Warteschlange entfernt", task_id)):
            return True
        proc = self._procs.get(task_id)
        if proc:
            self._cancel.add(task_id)
            proc.kill()  # Ergebnis wird ohnehin verworfen, kein Flush nötig
            return True
        return False

    def retry_task(self, task_id: int, force: bool = True) -> Optional[int]:
        t = self.db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not t or t["status"] in ACTIVE:
            return None
        return self.db.x(
            "INSERT INTO tasks(path,profile_id,job_id,force,status,created_at) VALUES(?,?,?,?, 'queued', ?)",
            (t["path"], t["profile_id"], t["job_id"], int(force), time.time()),
        )

    def _claim(self) -> Optional[dict[str, Any]]:
        with self.db.lock:
            t = self.db.one("SELECT * FROM tasks WHERE status='queued' ORDER BY id LIMIT 1")
            if not t:
                return None
            self.db.x("UPDATE tasks SET status='running', started_at=?, progress=0 WHERE id=?",
                      (time.time(), t["id"]))
            return t

    def _worker_loop(self, index: int) -> None:
        while not self._stop.is_set():
            if self.paused or index >= self.workers:
                self._stop.wait(2)
                continue
            task = self._claim()
            if not task:
                self._stop.wait(2)
                continue
            try:
                self._process(task)
            except Exception as exc:  # noqa: BLE001
                log.exception("Task %s fehlgeschlagen", task["id"])
                self._finish(task["id"], "failed", message=str(exc))

    def _finish(self, task_id: int, status: str, **fields: Any) -> None:
        fields.update(status=status, finished_at=time.time())
        if status == "done":
            fields.setdefault("progress", 1.0)
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.x(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))

    def _process(self, task: dict[str, Any]) -> None:
        tid = task["id"]
        src = Path(task["path"])
        if not src.is_file():
            return self._finish(tid, "failed", message="Quelldatei existiert nicht mehr")
        profile = self.get_profile(task["profile_id"])
        st = src.stat()
        info = ffprobe(src)
        info["size"] = st.st_size
        if not task["force"]:
            ok, why = should_process(info, profile)
            if not ok:
                return self._finish(tid, "skipped", message=why, size_before=st.st_size)

        final = target_path(src, profile)
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = temp_path(final)
        cmd = build_command(src, tmp, profile, info)
        self.db.x("UPDATE tasks SET size_before=?, log=? WHERE id=?",
                  (st.st_size, "$ " + " ".join(_q(c) for c in cmd), tid))

        rc, stderr_tail = self._run_ffmpeg(tid, cmd, info.get("duration"))
        cmdline = "$ " + " ".join(_q(c) for c in cmd)
        if self._stop.is_set() and tid not in self._cancel:
            # Container/Dienst wird beendet: Task beim nächsten Start neu beginnen
            tmp.unlink(missing_ok=True)
            self.db.x("UPDATE tasks SET status='queued', progress=0, started_at=NULL WHERE id=?", (tid,))
            return None
        if tid in self._cancel:
            self._cancel.discard(tid)
            tmp.unlink(missing_ok=True)
            return self._finish(tid, "cancelled", message="während der Kodierung abgebrochen", log=cmdline + "\n" + stderr_tail)
        if rc != 0:
            tmp.unlink(missing_ok=True)
            last = stderr_tail.strip().splitlines()[-1:] or [f"ffmpeg Exit-Code {rc}"]
            return self._finish(tid, "failed", message=last[0][:300], log=cmdline + "\n" + stderr_tail)

        # Ergebnis prüfen
        try:
            out = ffprobe(tmp)
        except Exception as exc:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            return self._finish(tid, "failed", message=f"Ausgabe nicht lesbar: {exc}", log=cmdline + "\n" + stderr_tail)
        if not out.get("vcodec"):
            tmp.unlink(missing_ok=True)
            return self._finish(tid, "failed", message="Ausgabe hat keinen Videostream", log=cmdline)
        d_in, d_out = info.get("duration"), out.get("duration")
        if d_in and d_out and abs(d_in - d_out) > max(2.0, d_in * 0.01):
            tmp.unlink(missing_ok=True)
            return self._finish(tid, "failed", log=cmdline + "\n" + stderr_tail,
                                message=f"Laufzeit weicht ab ({d_in:.1f}s → {d_out:.1f}s), Ergebnis verworfen")

        size_after = tmp.stat().st_size
        if profile.min_savings_percent and size_after > st.st_size * (1 - profile.min_savings_percent / 100):
            tmp.unlink(missing_ok=True)
            self.db.mark_processed(str(src), st.st_size, task["profile_id"], "source")
            saved = 100 - size_after * 100 / max(st.st_size, 1)
            return self._finish(tid, "skipped", size_after=size_after, log=cmdline,
                                message=f"Ersparnis nur {saved:.0f} % (< {profile.min_savings_percent} %), Original bleibt")

        final_path, note = self._finalize(src, tmp, final, profile, st)
        self.db.mark_processed(str(final_path), size_after, task["profile_id"], "output")
        if profile.source_action == "keep":
            self.db.mark_processed(str(src), st.st_size, task["profile_id"], "source")
        saved = 100 - size_after * 100 / max(st.st_size, 1)
        change = f"{saved:.0f} % kleiner" if saved >= 0 else f"{-saved:.0f} % größer"
        self._finish(tid, "done", size_after=size_after, output_path=str(final_path),
                     message=change + note,
                     log=cmdline + "\n" + stderr_tail)

    def _finalize(self, src: Path, tmp: Path, final: Path, p: Profile, st: os.stat_result) -> tuple[Path, str]:
        note = ""
        # Rechte, Besitzer und Zeitstempel der Quelle übernehmen
        try:
            os.chmod(tmp, statmod.S_IMODE(st.st_mode))
            if os.geteuid() == 0:
                os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
        if p.keep_mtime:
            try:
                os.utime(tmp, (st.st_atime, st.st_mtime))
            except OSError:
                pass

        def move_source() -> str:
            dest = unique_path(archive_path(src, p))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            return f", Original → {dest}"

        if final == src:
            # gleicher Name und Ort: Quelle muss Platz machen
            if p.source_action == "move":
                note = move_source()
            os.replace(tmp, final)  # bei 'delete' überschreibt das atomar
            return final, note

        final = unique_path(final)
        os.replace(tmp, final)
        if p.source_action == "move":
            note = move_source()
        elif p.source_action == "delete":
            src.unlink()
            note = ", Original gelöscht"
        return final, note

    def _run_ffmpeg(self, tid: int, cmd: list[str], duration: Optional[float]) -> tuple[int, str]:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                errors="replace", bufsize=1)
        self._procs[tid] = proc
        tail: deque[str] = deque(maxlen=60)
        reader = threading.Thread(target=lambda: tail.extend(proc.stderr), daemon=True)  # type: ignore[arg-type]
        reader.start()
        last_update = 0.0
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                key, _, val = line.strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and duration and val.isdigit():
                    now = time.time()
                    if now - last_update >= 1.5:
                        last_update = now
                        prog = min(int(val) / 1_000_000 / duration, 0.999)
                        self.db.x("UPDATE tasks SET progress=? WHERE id=?", (prog, tid))
            proc.wait()
            reader.join(timeout=5)
        finally:
            self._procs.pop(tid, None)
        return proc.returncode, "".join(tail)


def _reason_group(reason: str) -> str:
    if reason.startswith("ffprobe-Fehler"):
        return "ffprobe-Fehler"
    return reason


def _q(arg: str) -> str:
    return arg if arg and all(c.isalnum() or c in "-_./:=+,@%" for c in arg) else "'" + arg.replace("'", "'\\''") + "'"
