"""lecnotes CLI: parse once, then generate notes in any style."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from . import align, ingest, slides, transcribe
from .workspace import Lecture, WORK_ROOT

app = typer.Typer(add_completion=False, help="Turn lecture videos + handouts into LaTeX notes.")


@app.callback()
def main(
    backend: Optional[str] = typer.Option(
        None, help="claude-code (your Claude subscription, default) or api (pay-per-token API credits)"),
) -> None:
    from . import llm
    if backend:
        if backend not in ("claude-code", "api"):
            raise typer.BadParameter("backend must be claude-code or api")
        llm.BACKEND = backend


@app.command()
def parse(
    video: Path = typer.Argument(..., exists=True, dir_okay=False, help="Lecture recording (mp4/mov/…)"),
    slides_pdf: Optional[list[Path]] = typer.Option(
        None, "--slides", exists=True, dir_okay=False,
        help="Lecturer's handout PDF. Repeat to combine several (pages are numbered across them)."),
    title: Optional[str] = typer.Option(None, help="Title for the notes (default: video file name)"),
    language: str = typer.Option("en", help="Spoken language code for Whisper, or 'auto' to detect"),
    max_minutes: Optional[float] = typer.Option(None, help="Only use the first N minutes (for quick tests)"),
    force: bool = typer.Option(False, help="Recompute all parse stages"),
) -> None:
    """Slow phase: audio, transcript, handout pages and section alignment → reusable bundle."""
    lec = Lecture.from_video(video)
    src = video
    if max_minutes:
        lec = Lecture(lec.dir.with_name(f"{lec.id}-first{int(max_minutes)}m"))
        lec.dir.mkdir(parents=True, exist_ok=True)
        src = lec.p("clip.mp4")
        if not src.exists():
            ingest._ffmpeg("-i", str(video), "-t", str(int(max_minutes * 60)), "-c", "copy", str(src))
    lec.dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "video": str(video.resolve()),
        "slides": [str(s.resolve()) for s in slides_pdf] if slides_pdf else [],
        "title": title or video.stem,
        "duration": ingest.duration(src),
    }
    old = lec.read("meta.json") if lec.has("meta.json") else {}
    if old.get("slides") not in (None, meta["slides"]) and not force:
        # handouts changed: redo the handout and alignment stages, keep the transcript
        print("  handouts changed: re-rendering handout and re-aligning (transcript kept)")
        for f in ("slides.json", "sections.json"):
            if lec.has(f):
                lec.p(f).unlink()
    lec.write("meta.json", meta)
    print(f"[{lec.id}]")
    print("1/4 ingest");     ingest.run(lec, src, force)
    print("2/4 handout");    pages = slides.run(lec, slides_pdf, force)
    print("3/4 transcribe"); segs = transcribe.run(lec, slides.vocabulary(pages),
                                                   language=None if language == "auto" else language, force=force)
    print("4/4 align");      align.run(lec, segs, pages, force)
    print(f"Parsed. Next: lecnotes notes {lec.id} --style detailed")


@app.command()
def notes(
    lecture: str = typer.Argument(..., help="Lecture id (see `lecnotes list`)"),
    style: str = typer.Option("detailed", "--style", "-s", help="Preset: see `lecnotes styles`"),
    ask: Optional[str] = typer.Option(None, "--ask", "-a", help='Extra instructions, e.g. "focus on derivations"'),
    name: Optional[str] = typer.Option(None, help="Output folder name (default: style name)"),
) -> None:
    """Fast phase: generate notes from a parsed lecture in the chosen style."""
    from .generate import generate
    generate(Lecture.resolve(lecture), style, ask, name)


@app.command()
def refine(
    lecture: str = typer.Argument(...),
    output: str = typer.Argument(..., help="Existing output name, e.g. detailed or detailed-v2"),
    instruction: str = typer.Argument(..., help='e.g. "make 1.2.3 shorter and add a comparison table"'),
) -> None:
    """Revise an existing output with an instruction; saves a new version."""
    from .refine import refine as do_refine
    do_refine(Lecture.resolve(lecture), output, instruction)


@app.command()
def chat(lecture: str = typer.Argument(...)) -> None:
    """Interactive Q&A over the lecture, with /notes and /refine commands."""
    from .chat import run
    run(Lecture.resolve(lecture))


@app.command()
def run(
    video: Path = typer.Argument(..., exists=True, dir_okay=False),
    slides_pdf: Optional[list[Path]] = typer.Option(None, "--slides", exists=True, dir_okay=False),
    style: str = typer.Option("detailed", "--style", "-s"),
    ask: Optional[str] = typer.Option(None, "--ask", "-a"),
    max_minutes: Optional[float] = typer.Option(None),
) -> None:
    """parse + notes in one go."""
    parse(video, slides_pdf, None, "en", max_minutes, False)
    lec = Lecture.from_video(video)
    if max_minutes:
        lec = Lecture(lec.dir.with_name(f"{lec.id}-first{int(max_minutes)}m"))
    notes(lec.id, style, ask, None)


@app.command()
def styles() -> None:
    """List note style presets."""
    from .generate import list_styles, load_style
    for s in list_styles():
        st = load_style(s)
        print(f"  {s:<11} [{st.strategy:<7}] {st.description}")


@app.command(name="list")
def list_lectures() -> None:
    """List parsed lectures, their outputs, and API spend so far."""
    if not WORK_ROOT.exists():
        print("No lectures parsed yet.")
        return
    for d in sorted(p for p in WORK_ROOT.iterdir() if p.is_dir()):
        lec = Lecture(d)
        outs = sorted(p.name for p in lec.outputs_dir.glob("*") if p.is_dir()) if lec.outputs_dir.exists() else []
        usd = 0.0
        if lec.has("usage.jsonl"):
            usd = sum(json.loads(l)["usd"] for l in lec.p("usage.jsonl").read_text().splitlines() if l)
        ready = "parsed" if lec.has("sections.json") else "incomplete"
        print(f"  {d.name}  [{ready}]  outputs: {', '.join(outs) or '-'}  spend: ${usd:.2f}")


if __name__ == "__main__":
    app()
