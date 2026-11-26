"""Stage 1: extract 16 kHz mono audio and low-rate frames with ffmpeg."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .workspace import Lecture

FRAME_INTERVAL = 2.0  # seconds between sampled frames


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def duration(video: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(out.strip())


def run(lec: Lecture, video: Path, force: bool = False) -> None:
    lec.dir.mkdir(parents=True, exist_ok=True)
    if force or not lec.audio.exists():
        print("  extracting audio…")
        _ffmpeg("-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(lec.audio))
    if force or not lec.frames_dir.exists() or not any(lec.frames_dir.iterdir()):
        print("  extracting frames…")
        lec.frames_dir.mkdir(exist_ok=True)
        _ffmpeg(
            "-i", str(video),
            "-vf", f"fps=1/{FRAME_INTERVAL},scale=854:-2",
            "-q:v", "4",
            str(lec.frames_dir / "%06d.jpg"),
        )


def frame_time(path: Path) -> float:
    """ffmpeg numbers frames from 1; frame n is sampled at (n-1)*interval."""
    return (int(path.stem) - 1) * FRAME_INTERVAL
