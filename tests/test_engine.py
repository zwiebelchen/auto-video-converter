import time
from pathlib import Path

import pytest

from avc.db import DB
from avc.engine import Engine
from avc.probe import ffprobe
from avc.profiles import Profile, build_command

from .conftest import make_video


def add_profile(db, **kw):
    p = Profile(**kw)
    return db.x("INSERT INTO profiles(name,data) VALUES(?,?)", (p.name, p.model_dump_json()))


def wait_idle(db, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if not db.one("SELECT id FROM tasks WHERE status IN ('queued','running')"):
            return
        time.sleep(0.3)
    raise TimeoutError


@pytest.fixture
def engine(lib, tmp_path):
    db = DB(tmp_path / "t.sqlite3")
    e = Engine(db)
    e.start()
    yield e
    e.stop()


def test_in_place_keep_with_suffix(engine, lib):
    src = make_video(lib / "a" / "clip.mp4")
    pid = add_profile(engine.db, name="t", suffix=".hevc", preset="ultrafast")
    act = engine.scan_and_enqueue([lib], pid)
    assert act["queued"] == 1
    wait_idle(engine.db)
    t = engine.db.one("SELECT * FROM tasks")
    assert t["status"] == "done", t
    out = Path(t["output_path"])
    assert out == lib / "a" / "clip.hevc.mkv"
    assert src.exists()
    assert ffprobe(out)["vcodec"] == "hevc"
    # zweiter Lauf: nichts mehr zu tun (Quelle erledigt, Ausgabe ist hevc + eigene Datei)
    act2 = engine.scan_and_enqueue([lib], pid)
    assert act2["queued"] == 0 and act2["skipped"] == 2


def test_replace_and_archive(engine, lib, tmp_path):
    src = make_video(lib / "film.mkv")
    arch = tmp_path / "archive"
    pid = add_profile(engine.db, name="r", source_action="move", archive_dir=str(arch), preset="ultrafast")
    engine.scan_and_enqueue([lib], pid)
    wait_idle(engine.db)
    t = engine.db.one("SELECT * FROM tasks")
    assert t["status"] == "done", t
    assert Path(t["output_path"]) == src and ffprobe(src)["vcodec"] == "hevc"
    assert (arch / "film.mkv").exists() and ffprobe(arch / "film.mkv")["vcodec"] == "h264"


def test_output_dir_and_delete(engine, lib, tmp_path):
    src = make_video(lib / "x" / "y.avi", codec="mpeg4")
    outdir = tmp_path / "out"
    pid = add_profile(engine.db, name="o", video_codec="h264", container="mp4", audio="aac",
                      target_mode="output_dir", output_dir=str(outdir), source_action="delete", preset="ultrafast")
    engine.scan_and_enqueue([lib / "x"], pid)
    wait_idle(engine.db)
    t = engine.db.one("SELECT * FROM tasks")
    assert t["status"] == "done", t
    assert Path(t["output_path"]) == outdir / "x" / "y.mp4"
    assert not src.exists()


def test_min_savings_keeps_original(engine, lib):
    src = make_video(lib / "s.mkv")
    pid = add_profile(engine.db, name="s", suffix=".new", min_savings_percent=95, quality=0, preset="ultrafast")
    engine.scan_and_enqueue([lib], pid)
    wait_idle(engine.db)
    t = engine.db.one("SELECT * FROM tasks")
    assert t["status"] == "skipped" and "Ersparnis" in t["message"]
    assert not (lib / "s.new.mkv").exists() and src.exists()
    assert engine.scan_and_enqueue([lib], pid)["queued"] == 0


def test_cancel(engine, lib):
    make_video(lib / "long.mkv", seconds=30, size="1280x720")
    pid = add_profile(engine.db, name="c", suffix=".c", preset="veryslow")
    engine.scan_and_enqueue([lib], pid)
    for _ in range(100):
        t = engine.db.one("SELECT * FROM tasks")
        if t["status"] == "running":
            break
        time.sleep(0.1)
    time.sleep(1)
    assert engine.cancel_task(t["id"])
    wait_idle(engine.db)
    assert engine.db.one("SELECT status FROM tasks")["status"] == "cancelled"
    assert not list(lib.glob(".*avc-tmp*"))


def test_skip_rules_and_dry_run(engine, lib):
    make_video(lib / "h.mkv")
    make_video(lib / "already.mkv", codec="libx265")
    pid = add_profile(engine.db, name="d", suffix=".x")
    act = engine.scan_and_enqueue([lib], pid, dry_run=True)
    assert act["queued"] == 1 and act["skipped"] == 1
    assert {i["action"] for i in act["items"]} == {"queue", "skip"}
    assert engine.db.one("SELECT COUNT(*) n FROM tasks")["n"] == 0


def test_path_outside_library_rejected(engine, tmp_path):
    pid = add_profile(engine.db, name="p", suffix=".x")
    with pytest.raises(ValueError):
        engine.scan_and_enqueue([tmp_path], pid)


@pytest.mark.parametrize("hw", ["cpu", "vaapi", "qsv", "nvenc"])
@pytest.mark.parametrize("codec", ["hevc", "h264", "av1"])
def test_build_command(hw, codec):
    p = Profile(name="b", hw=hw, video_codec=codec, max_height=720, suffix=".x")
    cmd = build_command(Path("/l/in.mp4"), Path("/l/.in.avc-tmp.mkv"), p, {"height": 1080, "acodecs": ["dts"]})
    assert cmd[0].endswith("ffmpeg") and cmd[-1] == "/l/.in.avc-tmp.mkv"
    assert "-c:v" in cmd and "scale=-2:720" in " ".join(cmd)


def test_profile_validation():
    with pytest.raises(ValueError):
        Profile(name="x")  # in_place + keep ohne Suffix
    with pytest.raises(ValueError):
        Profile(name="x", target_mode="output_dir")
    with pytest.raises(ValueError):
        Profile(name="x", source_action="move")


def test_small_preset_matches_user_command():
    from avc.profiles import DEFAULT_PROFILES
    p = DEFAULT_PROFILES[0]
    cmd = build_command(Path("/l/Film.mkv"), Path("/l/.Film_small.avc-tmp.mkv"), p, {"height": 1080, "acodecs": ["dts"]})
    s = " ".join(cmd)
    for part in ["-c:v libx264", "-crf 22", "-maxrate 2500k", "-bufsize 5000k", "-profile:v high",
                 "-level 4.1", "-pix_fmt yuv420p", "-c:a copy", "-map 0:s?", "-c:s copy"]:
        assert part in s, part
    from avc.profiles import target_path
    assert target_path(Path("/l/Film.mkv"), p).name == "Film_small.mkv"


def test_shutdown_requeues_running_task(lib, tmp_path):
    db = DB(tmp_path / "s.sqlite3")
    e = Engine(db)
    e.start()
    make_video(lib / "lang.mkv", seconds=30, size="1280x720")
    pid = add_profile(db, name="s", suffix=".s", preset="veryslow")
    e.scan_and_enqueue([lib], pid)
    for _ in range(100):
        if db.one("SELECT status FROM tasks")["status"] == "running":
            break
        time.sleep(0.1)
    time.sleep(1)
    e.stop()
    for _ in range(50):
        t = db.one("SELECT * FROM tasks")
        if t["status"] != "running":
            break
        time.sleep(0.1)
    assert t["status"] == "queued" and t["started_at"] is None
    assert not list(lib.glob(".*avc-tmp*"))


def test_cancel_queued_has_message(engine, lib):
    engine.set_paused(True)
    make_video(lib / "q.mkv")
    pid = add_profile(engine.db, name="q", suffix=".q")
    engine.scan_and_enqueue([lib], pid)
    tid = engine.db.one("SELECT id FROM tasks")["id"]
    assert engine.cancel_task(tid)
    t = engine.db.one("SELECT * FROM tasks")
    assert t["status"] == "cancelled" and "Warteschlange" in t["message"]


def make_hdr_video(path: Path) -> Path:
    import subprocess
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=2:size=640x360:rate=25",
         "-vf", "format=yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast",
         "-x265-params", "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
         "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", str(path)],
        check=True,
    )
    return path


def test_hdr_tonemapped_to_sdr_h264(engine, lib):
    src = make_hdr_video(lib / "hdr.mkv")
    info = ffprobe(src)
    assert info["color_transfer"] == "smpte2084"
    pid = add_profile(engine.db, name="h", video_codec="h264", skip_codecs=[], suffix="_sdr",
                      preset="ultrafast", max_height=240)
    engine.scan_and_enqueue([lib], pid)
    wait_idle(engine.db)
    t = engine.db.one("SELECT * FROM tasks")
    assert t["status"] == "done", t["log"]
    out = ffprobe(t["output_path"])
    assert out["vcodec"] == "h264" and out["pix_fmt"] == "yuv420p"
    assert out["color_transfer"] == "bt709" and out["height"] == 240
    assert "tonemap=tonemap=hable" in t["log"]


def test_tonemap_decision():
    from avc.profiles import needs_tonemap
    hdr = {"color_transfer": "smpte2084"}
    sdr = {"color_transfer": "bt709"}
    assert needs_tonemap(hdr, Profile(name="a", video_codec="h264", suffix=".x"))
    assert not needs_tonemap(sdr, Profile(name="a", video_codec="h264", suffix=".x"))
    assert not needs_tonemap(hdr, Profile(name="a", video_codec="hevc", suffix=".x"))  # x265 hält HDR
    assert needs_tonemap(hdr, Profile(name="a", video_codec="hevc", hw="vaapi", suffix=".x"))
    assert needs_tonemap(hdr, Profile(name="a", video_codec="hevc", hdr_to_sdr="always", suffix=".x"))
    assert not needs_tonemap(hdr, Profile(name="a", video_codec="h264", hdr_to_sdr="off", suffix=".x"))
    assert not needs_tonemap(hdr, Profile(name="a", video_codec="copy", suffix=".x"))
