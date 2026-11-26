"""Stage 2: local speech-to-text with mlx-whisper (Apple Silicon)."""

from __future__ import annotations

import time

from .workspace import Lecture, fmt_ts

DEFAULT_MODEL = "mlx-community/whisper-large-v3-turbo"


def run(
    lec: Lecture,
    vocab: list[str],
    *,
    model: str = DEFAULT_MODEL,
    language: str | None = "en",
    force: bool = False,
) -> list[dict]:
    if lec.has("transcript.json") and not force:
        return lec.read("transcript.json")

    import mlx_whisper  # imported lazily: heavy, and only needed for this stage

    prompt = None
    if vocab:
        prompt = "University lecture. Key terms: " + ", ".join(vocab) + "."
    print(f"  transcribing with {model} (this takes a while for long lectures)…")
    t0 = time.time()
    result = mlx_whisper.transcribe(
        str(lec.audio),
        path_or_hf_repo=model,
        language=language,
        initial_prompt=prompt,
        condition_on_previous_text=False,  # avoids repetition loops on long audio
        verbose=False,
    )
    segs = [
        {"start": round(s["start"], 2), "end": round(s["end"], 2), "text": s["text"].strip()}
        for s in result["segments"]
        if s["text"].strip() and not _hallucination(s)
    ]
    lec.write("transcript.json", segs)
    print(f"  {len(segs)} segments in {time.time() - t0:.0f}s")
    return segs


def _hallucination(seg: dict) -> bool:
    """Whisper invents text ("Thank you.") over silence; drop segments it is unsure contain speech."""
    return seg.get("no_speech_prob", 0) > 0.6 and seg.get("avg_logprob", 0) < -0.8


def render(segs: list[dict], start: float = 0, end: float = float("inf")) -> str:
    """Transcript as `[mm:ss] text` lines, restricted to [start, end)."""
    return "\n".join(
        f"[{fmt_ts(s['start'])}] {s['text']}" for s in segs if start <= s["start"] < end
    )
