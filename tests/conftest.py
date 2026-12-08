import subprocess
from pathlib import Path

import pytest

from avc.config import config


def make_video(path: Path, seconds: int = 2, codec: str = "libx264", size: str = "320x240") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=25",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", codec, "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


@pytest.fixture
def lib(tmp_path, monkeypatch):
    root = (tmp_path / "library").resolve()
    root.mkdir()
    monkeypatch.setattr(config, "library_roots", [root])
    monkeypatch.setattr(config, "data_dir", tmp_path / "config")
    return root
