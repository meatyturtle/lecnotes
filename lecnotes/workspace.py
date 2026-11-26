"""Per-lecture working directory: every stage reads/writes here so reruns are cached."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK_ROOT = ROOT / "work"
PKG = Path(__file__).resolve().parent


def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return s[:60] or "lecture"


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


@dataclass
class Lecture:
    dir: Path

    @classmethod
    def from_video(cls, video: Path) -> "Lecture":
        return cls(WORK_ROOT / slugify(video.stem))

    @classmethod
    def resolve(cls, ref: str) -> "Lecture":
        """Accept a lecture id (folder name under work/) or a path to it."""
        p = Path(ref)
        if p.is_dir():
            return cls(p.resolve())
        cand = WORK_ROOT / ref
        if cand.is_dir():
            return cls(cand)
        raise SystemExit(f"No parsed lecture found for {ref!r}. Run `lecnotes parse` first.")

    @property
    def id(self) -> str:
        return self.dir.name

    @property
    def prefix(self) -> str:
        """"day2_" when the video name contains "Day 2"; empty otherwise."""
        m = re.search(r"(?:^|-)day-?(\d+)(?:-|$)", self.id)
        return f"day{m.group(1)}_" if m else ""

    def name(self, base: str) -> str:
        """File name for an artefact of this lecture, e.g. glossary.json -> day2_glossary.json."""
        return f"{self.prefix}{base}"

    # --- paths -------------------------------------------------------------
    def p(self, *parts: str) -> Path:
        """Path inside the lecture folder. A bare file name (e.g. "transcript.json") gets the day
        prefix; paths into subfolders ("slides/01.png", "frames/000123.jpg") are left as-is."""
        if len(parts) == 1 and "/" not in parts[0] and "." in parts[0]:
            return self.dir / self.name(parts[0])
        return self.dir.joinpath(*parts)

    @property
    def audio(self) -> Path:
        return self.p("audio.wav")

    @property
    def frames_dir(self) -> Path:
        return self.p("frames")

    @property
    def slides_dir(self) -> Path:
        return self.p("slides")

    @property
    def outputs_dir(self) -> Path:
        return self.p("outputs")

    # --- json helpers ------------------------------------------------------
    def read(self, name: str):
        return json.loads(self.p(name).read_text())

    def write(self, name: str, data) -> Path:
        path = self.p(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        return path

    def has(self, name: str) -> bool:
        return self.p(name).exists()
