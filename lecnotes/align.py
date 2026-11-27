"""Stage 4: split the lecture into sections mapped to handout pages, and pick board keyframes."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from . import llm
from .ingest import frame_time
from .workspace import PKG, Lecture, fmt_ts

WINDOW_SECS = 180  # transcript window granularity given to the aligner

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sections"],
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "pages", "start_window", "end_window", "kind"],
                "properties": {
                    "title": {"type": "string"},
                    "pages": {"type": "array", "items": {"type": "integer"}},
                    "start_window": {"type": "integer"},
                    "end_window": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["content", "admin", "break"]},
                },
            },
        }
    },
}


def _windows(segs: list[dict]) -> list[dict]:
    if not segs:
        return []
    end = segs[-1]["end"]
    wins, t, i = [], 0.0, 0
    while t < end:
        lines = [s for s in segs if t <= s["start"] < t + WINDOW_SECS]
        wins.append({"i": i, "start": t, "end": min(t + WINDOW_SECS, end), "segs": lines})
        t += WINDOW_SECS
        i += 1
    return wins


def _slide_index(pages: list[dict]) -> str:
    out = []
    for p in pages:
        snippet = " ".join(p["text"].split())[:350]
        src = f" [{p['source']} p.{p['source_page']}]" if "source" in p else ""
        out.append(f"p{p['page']}{src}: {snippet}")
    return "\n".join(out) or "(no handout provided)"


def run(lec: Lecture, segs: list[dict], pages: list[dict], force: bool = False) -> list[dict]:
    if lec.has("sections.json") and not force:
        return lec.read("sections.json")

    wins = _windows(segs)
    win_text = "\n\n".join(
        f"### Window {w['i']} [{fmt_ts(w['start'])}–{fmt_ts(w['end'])}]\n"
        + " ".join(s["text"] for s in w["segs"])
        for w in wins
    )
    prompt = (PKG / "prompts" / "align.md").read_text()
    print(f"  aligning {len(wins)} transcript windows to {len(pages)} handout pages…")
    data = llm.complete_json(
        schema=SCHEMA,
        system=prompt,
        messages=[{
            "role": "user",
            "content": f"<handout_pages>\n{_slide_index(pages)}\n</handout_pages>\n\n"
                       f"<transcript_windows>\n{win_text}\n</transcript_windows>",
        }],
        effort="low",
        max_tokens=16000,
        log_path=lec.p("usage.jsonl"),
        label="align",
    )

    n_pages = len(pages)
    # Merge neighbouring admin/break sections: written separately they duplicate each other.
    merged: list[dict] = []
    for s in data["sections"]:
        prev = merged[-1] if merged else None
        if prev and s["kind"] != "content" and prev["kind"] == s["kind"]:
            prev["end_window"] = s["end_window"]
            prev["pages"] = sorted(set(prev["pages"]) | set(s["pages"]))
            if s["kind"] == "admin":
                prev["title"] = "Course logistics"
        else:
            merged.append(dict(s))
    sections = []
    prev_b = -1
    for s in merged:
        # enforce contiguous, non-overlapping windows even if the model overlaps them
        a = max(prev_b + 1, min(s["start_window"], len(wins) - 1))
        b = min(s["end_window"], len(wins) - 1)
        if a > b:
            continue
        prev_b = b
        k = len(sections)
        sec = {
            "id": k + 1,
            "title": s["title"],
            "kind": s["kind"],
            "pages": [p for p in s["pages"] if 1 <= p <= n_pages],
            "start": wins[a]["start"],
            "end": wins[b]["end"],
        }
        sec["keyframes"] = pick_keyframes(lec, sec["start"], sec["end"]) if sec["kind"] == "content" else []
        sections.append(sec)
    lec.write("sections.json", sections)
    for s in sections:
        print(f"    {s['id']:>2}. [{fmt_ts(s['start'])}–{fmt_ts(s['end'])}] {s['kind']:<7} p{s['pages']} {s['title']}")
    return sections


def _thumb(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("L").resize((96, 54)), dtype=np.float32)


def pick_keyframes(lec: Lecture, start: float, end: float, k: int = 3, min_gap: float = 60) -> list[str]:
    """Frames just after the biggest visual changes (new board writing / slide change)."""
    frames = [f for f in sorted(lec.frames_dir.glob("*.jpg")) if start <= frame_time(f) < end]
    if len(frames) < 3:
        return [str(f.relative_to(lec.dir)) for f in frames[:k]]
    thumbs = [_thumb(f) for f in frames]
    diffs = np.array([np.abs(thumbs[i] - thumbs[i - 1]).mean() for i in range(1, len(thumbs))])
    order = np.argsort(-diffs)
    chosen: list[int] = []
    for idx in order:
        # take the frame a few seconds *after* the change so the board has settled
        j = min(idx + 1 + 2, len(frames) - 1)
        t = frame_time(frames[j])
        if all(abs(t - frame_time(frames[c])) >= min_gap for c in chosen):
            chosen.append(j)
        if len(chosen) >= k:
            break
    if not chosen:  # static video: fall back to evenly spaced frames
        chosen = [int(x) for x in np.linspace(0, len(frames) - 1, k)]
    return [str(frames[j].relative_to(lec.dir)) for j in sorted(chosen)]
