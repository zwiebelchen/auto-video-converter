"""Profile (Zielformat + Umgang mit Dateien) und Aufbau des ffmpeg-Kommandos."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .config import config

VideoCodec = Literal["hevc", "h264", "av1", "copy"]
HwAccel = Literal["cpu", "vaapi", "qsv", "nvenc"]

ENCODERS: dict[str, dict[str, str]] = {
    "cpu": {"hevc": "libx265", "h264": "libx264", "av1": "libsvtav1"},
    "vaapi": {"hevc": "hevc_vaapi", "h264": "h264_vaapi", "av1": "av1_vaapi"},
    "qsv": {"hevc": "hevc_qsv", "h264": "h264_qsv", "av1": "av1_qsv"},
    "nvenc": {"hevc": "hevc_nvenc", "h264": "h264_nvenc", "av1": "av1_nvenc"},
}

# x264-artige Preset-Namen auf andere Encoder abbilden
SVTAV1_PRESETS = {
    "ultrafast": 12, "superfast": 11, "veryfast": 10, "faster": 9, "fast": 8,
    "medium": 7, "slow": 5, "slower": 4, "veryslow": 3,
}
NVENC_PRESETS = {
    "ultrafast": "p1", "superfast": "p1", "veryfast": "p2", "faster": "p3", "fast": "p3",
    "medium": "p4", "slow": "p5", "slower": "p6", "veryslow": "p7",
}
# Audio-Codecs, die MP4 ohne Umkodieren aufnimmt
MP4_AUDIO_OK = {"aac", "mp3", "ac3", "eac3", "opus", "alac", "flac"}


class Profile(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    # --- Zielformat ---------------------------------------------------------
    video_codec: VideoCodec = "hevc"
    hw: HwAccel = "cpu"
    quality: int = Field(23, ge=0, le=63, description="CRF (CPU) bzw. QP/CQ/global_quality (GPU)")
    preset: str = "medium"
    max_height: Optional[int] = Field(None, ge=144, le=4320, description="herunterskalieren, z. B. 1080")
    container: Literal["mkv", "mp4", "keep"] = "mkv"
    audio: Literal["copy", "aac", "opus", "ac3"] = "copy"
    audio_bitrate: str = "192k"
    subtitles: Literal["copy", "drop"] = "copy"
    # HDR -> SDR: auto = nur wenn das Ziel kein HDR halten kann (H.264, VAAPI/QSV in 8 Bit)
    hdr_to_sdr: Literal["auto", "always", "off"] = "auto"
    tonemap: Literal["hable", "mobius", "reinhard"] = "hable"
    extra_args: str = ""
    vaapi_device: str = "/dev/dri/renderD128"

    # --- Welche Dateien? ----------------------------------------------------
    skip_codecs: list[str] = Field(default_factory=lambda: ["hevc", "av1"])
    only_codecs: list[str] = Field(default_factory=list)
    min_size_mb: int = Field(0, ge=0)

    # --- Was passiert mit Ergebnis und Quelle? -------------------------------
    target_mode: Literal["in_place", "output_dir"] = "in_place"
    output_dir: str = ""
    suffix: str = ""
    source_action: Literal["keep", "delete", "move"] = "keep"
    archive_dir: str = ""
    min_savings_percent: int = Field(0, ge=0, le=95)
    keep_mtime: bool = True

    @field_validator("skip_codecs", "only_codecs", mode="before")
    @classmethod
    def _codec_list(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            v = v.split(",")
        return [c.strip().lower() for c in (v or []) if c and c.strip()]

    @model_validator(mode="after")
    def _check(self) -> "Profile":
        if self.target_mode == "output_dir" and not self.output_dir.strip():
            raise ValueError("Zielordner fehlt (Ziel = anderer Ordner)")
        if self.source_action == "move" and not self.archive_dir.strip():
            raise ValueError("Archivordner fehlt (Quelle = verschieben)")
        if self.target_mode == "in_place" and self.source_action == "keep" and not self.suffix.strip():
            raise ValueError(
                "Wenn die neue Datei neben der Quelle landet und die Quelle bleibt, "
                "ist ein Suffix nötig (z. B. '.hevc')"
            )
        if self.video_codec == "copy" and self.hw != "cpu":
            self.hw = "cpu"
        try:
            shlex.split(self.extra_args)
        except ValueError as exc:
            raise ValueError(f"Zusätzliche ffmpeg-Argumente nicht lesbar: {exc}") from exc
        return self


DEFAULT_PROFILES = [
    # entspricht: ffmpeg -i in.mkv -map 0 -c copy -c:v libx264 -crf 22 -maxrate 2500k -bufsize 5000k
    #             -profile:v high -level 4.1 -pix_fmt yuv420p in_small.mkv
    Profile(
        name="H.264 CRF 22, max. 2,5 Mbit/s – _small daneben",
        video_codec="h264",
        quality=22,
        container="mkv",
        audio="copy",
        subtitles="copy",
        extra_args="-maxrate 2500k -bufsize 5000k -profile:v high -level 4.1 -pix_fmt yuv420p",
        skip_codecs=[],
        suffix="_small",
        min_savings_percent=10,
    ),
    Profile(name="HEVC (CPU) – Quelle behalten, .hevc daneben", suffix=".hevc"),
    Profile(
        name="HEVC (CPU) – ersetzen, Original ins Archiv",
        source_action="move",
        archive_dir="/archive",
        min_savings_percent=10,
    ),
    Profile(
        name="H.264 1080p MP4 (CPU) – in Ausgabeordner",
        video_codec="h264",
        quality=21,
        max_height=1080,
        container="mp4",
        audio="aac",
        skip_codecs=[],
        target_mode="output_dir",
        output_dir="/output",
    ),
]


HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}  # PQ (HDR10, DV-Basis) und HLG


def is_hdr(info: dict[str, Any]) -> bool:
    return (info.get("color_transfer") or "").lower() in HDR_TRANSFERS


def needs_tonemap(info: dict[str, Any], p: Profile) -> bool:
    if p.video_codec == "copy" or p.hdr_to_sdr == "off" or not is_hdr(info):
        return False
    if p.hdr_to_sdr == "always":
        return True
    # auto: H.264 ist praktisch immer 8-Bit-SDR; VAAPI/QSV laden hier in nv12 (8 Bit) hoch
    return p.video_codec == "h264" or p.hw in ("vaapi", "qsv")


def tonemap_filters(p: Profile) -> list[str]:
    """HDR (PQ/HLG, BT.2020) nach SDR (BT.709, 8 Bit) – in Software per zscale + tonemap."""
    return [
        "zscale=t=linear:npl=100",
        "format=gbrpf32le",
        "zscale=p=bt709",
        f"tonemap=tonemap={p.tonemap}:desat=0",
        "zscale=t=bt709:m=bt709:r=tv",
        "format=yuv420p",
    ]


# --- Entscheidung: verarbeiten oder nicht? ----------------------------------
def should_process(info: dict[str, Any], p: Profile) -> tuple[bool, str]:
    if info.get("probe_error"):
        return False, f"ffprobe-Fehler: {info['probe_error'][:120]}"
    vcodec = (info.get("vcodec") or "").lower()
    if not vcodec:
        return False, "kein Videostream"
    if p.min_size_mb and (info.get("size") or 0) < p.min_size_mb * 1024 * 1024:
        return False, f"kleiner als {p.min_size_mb} MB"
    if p.only_codecs and vcodec not in p.only_codecs:
        return False, f"Codec {vcodec} nicht in Auswahl"
    if vcodec in p.skip_codecs:
        return False, f"bereits {vcodec}"
    return True, "ok"


# --- Pfade ------------------------------------------------------------------
def library_root_of(path: Path) -> Optional[Path]:
    for root in config.library_roots:
        try:
            path.relative_to(root)
            return root
        except ValueError:
            continue
    return None


def _relative_dir(src: Path) -> Path:
    root = library_root_of(src)
    return src.parent.relative_to(root) if root else Path()


def target_extension(src: Path, p: Profile) -> str:
    return src.suffix.lower() if p.container == "keep" else "." + p.container


def target_path(src: Path, p: Profile) -> Path:
    """Gewünschter finaler Pfad der neuen Datei (vor Kollisionsbehandlung)."""
    name = src.stem + p.suffix + target_extension(src, p)
    if p.target_mode == "output_dir":
        return Path(p.output_dir) / _relative_dir(src) / name
    return src.parent / name


def archive_path(src: Path, p: Profile) -> Path:
    return Path(p.archive_dir) / _relative_dir(src) / src.name


def temp_path(final: Path) -> Path:
    return final.parent / f".{final.stem}.avc-tmp{final.suffix}"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 1
    while True:
        cand = path.with_name(f"{path.stem}-{i}{path.suffix}")
        if not cand.exists():
            return cand
        i += 1


# --- ffmpeg-Kommando --------------------------------------------------------
def build_command(src: Path, dst: Path, p: Profile, info: dict[str, Any]) -> list[str]:
    cmd: list[str] = [config.ffmpeg, "-hide_banner", "-nostdin", "-y"]
    ext = dst.suffix.lower().lstrip(".")
    is_mp4 = ext in ("mp4", "m4v", "mov")

    if p.video_codec != "copy":
        if p.hw == "vaapi":
            cmd += ["-vaapi_device", p.vaapi_device]
        elif p.hw == "qsv":
            cmd += ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]

    cmd += ["-i", str(src)]

    # Streams: erster echter Videostream, alle Audiospuren, je nach Container Untertitel/Anhänge
    cmd += ["-map", "0:v:0", "-map", "0:a?"]
    if p.subtitles == "copy" and ext == "mkv":
        # mov_text (aus MP4) kann MKV nicht aufnehmen -> nach SRT wandeln
        sub_codec = "srt" if "mov_text" in (info.get("scodecs") or []) else "copy"
        cmd += ["-map", "0:s?", "-map", "0:t?", "-c:s", sub_codec]
    cmd += ["-map_metadata", "0", "-map_chapters", "0"]

    # Video
    if p.video_codec == "copy":
        cmd += ["-c:v", "copy"]
    else:
        filters: list[str] = []
        if p.max_height and (info.get("height") or 0) > p.max_height:
            filters.append(f"scale=-2:{p.max_height}")  # zuerst verkleinern, spart Rechenzeit
        tonemapped = needs_tonemap(info, p)
        if tonemapped:
            filters += tonemap_filters(p)
        enc = ENCODERS[p.hw][p.video_codec]
        if p.hw == "vaapi":
            filters += ["format=nv12", "hwupload"]
        elif p.hw == "qsv":
            filters += ["format=nv12", "hwupload=extra_hw_frames=64"]
        if filters:
            cmd += ["-vf", ",".join(filters)]
        cmd += ["-c:v", enc]
        if p.hw == "cpu":
            if p.video_codec == "av1":
                preset = SVTAV1_PRESETS.get(p.preset, p.preset)
                cmd += ["-crf", str(p.quality), "-preset", str(preset)]
            else:
                cmd += ["-crf", str(p.quality), "-preset", p.preset]
                if enc == "libx265":
                    cmd += ["-x265-params", "log-level=error"]
        elif p.hw == "vaapi":
            cmd += ["-rc_mode", "CQP", "-qp", str(p.quality)]
        elif p.hw == "qsv":
            cmd += ["-global_quality", str(p.quality), "-preset", p.preset]
        elif p.hw == "nvenc":
            cmd += ["-preset", NVENC_PRESETS.get(p.preset, p.preset), "-rc", "vbr", "-cq", str(p.quality), "-b:v", "0"]
        if tonemapped:
            cmd += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                    "-color_range", "tv"]
        if p.video_codec == "hevc" and is_mp4:
            cmd += ["-tag:v", "hvc1"]  # damit Apple-Geräte HEVC in MP4 abspielen

    # Audio
    audio = p.audio
    if audio == "copy" and is_mp4 and any(a not in MP4_AUDIO_OK for a in info.get("acodecs") or []):
        audio = "aac"  # z. B. DTS/TrueHD/PCM passt nicht in MP4
    if audio == "copy":
        cmd += ["-c:a", "copy"]
    else:
        codec = {"aac": "aac", "opus": "libopus", "ac3": "ac3"}[audio]
        cmd += ["-c:a", codec, "-b:a", p.audio_bitrate]

    if is_mp4:
        cmd += ["-movflags", "+faststart"]
    cmd += ["-max_muxing_queue_size", "9999"]
    cmd += shlex.split(p.extra_args)
    cmd += ["-progress", "pipe:1", "-nostats", str(dst)]
    return cmd
