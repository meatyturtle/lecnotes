"""Stage 5: generate LaTeX notes from the parsed lecture bundle in a chosen style."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import llm, render, transcribe
from .ingest import frame_time
from .slides import handout_text, page_label
from .workspace import PKG, Lecture, fmt_ts

MAX_SLIDE_IMAGES_PER_SECTION = 4


@dataclass
class Style:
    name: str
    description: str
    strategy: str  # "section" | "whole"
    template: str  # "notes" | "cheatsheet"
    effort: str
    prompt: str


def load_style(name: str) -> Style:
    path = PKG / "styles" / f"{name}.md"
    if not path.exists():
        raise SystemExit(f"Unknown style {name!r}. Available: {', '.join(list_styles())}")
    raw = path.read_text()
    m = re.match(r"---\n(.*?)\n---\n(.*)", raw, re.S)
    meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    return Style(
        name=name,
        description=meta.get("description", ""),
        strategy=meta.get("strategy", "section"),
        template=meta.get("template", "notes"),
        effort=meta.get("effort", "high"),
        prompt=m.group(2).strip(),
    )


def list_styles() -> list[str]:
    return sorted(p.stem for p in (PKG / "styles").glob("*.md"))


class Bundle:
    """Everything the parse phase produced for one lecture."""

    def __init__(self, lec: Lecture):
        self.lec = lec
        if not lec.has("sections.json"):
            if not (lec.has("transcript.json") and lec.has("slides.json")):
                raise SystemExit(f"{lec.id} is not fully parsed. Re-run `lecnotes parse` on the video.")
            from . import align  # finish an interrupted parse (e.g. it stopped at the API step)
            print("  finishing parse: aligning sections…")
            align.run(lec, lec.read("transcript.json"), lec.read("slides.json"))
        self.meta = lec.read("meta.json")
        self.segs = lec.read("transcript.json")
        self.pages = lec.read("slides.json")
        self.sections = lec.read("sections.json")

    @property
    def title(self) -> str:
        return self.meta.get("title") or self.lec.id

    def transcript_by_section(self) -> str:
        parts = []
        for s in self.sections:
            if s["kind"] == "break":
                continue
            parts.append(
                f"## Section {s['id']}: {s['title']} ({s['kind']}, handout pages {s['pages']}) "
                f"[{fmt_ts(s['start'])}–{fmt_ts(s['end'])}]\n"
                + transcribe.render(self.segs, s["start"], s["end"])
            )
        return "\n\n".join(parts)

    def system_blocks(self, extra: str) -> list[dict]:
        """Large, stable context first (cached), the style-specific instruction last."""
        writer = (PKG / "prompts" / "writer.md").read_text()
        handout = handout_text(self.pages) or "(no handout provided)"
        return [
            llm.text_block(f"{writer}\n\n<handout>\n{handout}\n</handout>", cache=True),
            llm.text_block(extra),
        ]


def _style_instruction(style: Style, ask: str | None) -> str:
    s = f"# Output style: {style.name}\n{style.prompt}"
    if ask:
        s += f"\n\n# Additional instructions from the student (these take priority over the style)\n{ask}"
    return s


GLOSSARY_MARK = "%%GLOSSARY"


def _split_glossary(text: str) -> tuple[str, dict[str, str]]:
    if GLOSSARY_MARK not in text:
        return text, {}
    body, _, gl = text.partition(GLOSSARY_MARK)
    terms = {}
    for line in gl.splitlines():
        if "::" in line:
            k, v = line.split("::", 1)
            k = k.strip(" -*%")
            if k:
                terms[k] = v.strip()
    return body, terms


def _new_outdir(lec: Lecture, base: str, meta: dict) -> Path:
    """Resume an identical unfinished run; otherwise create base, base-v2, base-v3…"""
    n = 1
    while True:
        name = base if n == 1 else f"{base}-v{n}"
        d = lec.outputs_dir / name
        if not d.exists():
            (d / "fragments").mkdir(parents=True)
            (d / lec.name("meta.json")).write_text(json.dumps(meta, indent=2))
            return d
        mpath = d / lec.name("meta.json")
        old = json.loads(mpath.read_text()) if mpath.exists() else {}
        if old == meta and not render.pdf_path(lec, d).exists():
            print(f"  resuming unfinished run in {d.name}")
            return d
        n += 1


def generate(lec: Lecture, style_name: str, ask: str | None = None, name: str | None = None) -> Path:
    b = Bundle(lec)
    style = load_style(style_name)
    meta = {"style": style.name, "ask": ask, "template": style.template, "parent": None}
    outdir = _new_outdir(lec, name or style.name, meta)
    system = b.system_blocks(_style_instruction(style, ask))
    log = lec.p("usage.jsonl")
    print(f"  style={style.name} ({style.strategy}) → {outdir.relative_to(lec.dir)}")

    if style.strategy == "whole":
        _generate_whole(b, system, style, outdir, log)
    else:
        _generate_sections(b, system, style, outdir, log)

    subtitle = f"Lecture notes ({style.name}) generated from the recording and handout"
    pdf = render.compile_pdf(lec, outdir, style.template, b.title, subtitle)
    print(f"  ✓ {pdf}")
    return pdf


def _generate_sections(b: Bundle, system, style: Style, outdir: Path, log: Path) -> None:
    todo = [s for s in b.sections if s["kind"] != "break"]
    outline = "\n".join(f"{s['id']}. {s['title']} ({s['kind']})" for s in todo)
    glossary: dict[str, str] = {}
    gpath = outdir / b.lec.name("glossary.json")
    if gpath.exists():
        glossary = json.loads(gpath.read_text())

    def work(sec: dict) -> dict[str, str]:
        frag = outdir / "fragments" / f"{sec['id']:03d}.tex"
        if frag.exists():
            return {}
        content: list[dict] = []
        for p in sec["pages"][:MAX_SLIDE_IMAGES_PER_SECTION]:
            content.append(llm.text_block(f"Handout page {p}:"))
            content.append(llm.image_block(b.lec.p(f"slides/{p:02d}.png")))
        for kf in sec.get("keyframes", []):
            content.append(llm.text_block(
                f"Board/projector frame `{kf}` at {fmt_ts(frame_time(Path(kf)))}:"))
            content.append(llm.image_block(b.lec.p(kf)))
        task = (
            f"Lecture outline (other sections are written separately; avoid duplicating them):\n{outline}\n\n"
            f"Write section {sec['id']}: \"{sec['title']}\" (kind: {sec['kind']}, handout pages {sec['pages']}, "
            f"video {fmt_ts(sec['start'])}–{fmt_ts(sec['end'])}).\n"
            + ("This is course logistics: write a short `\\section{Course logistics}`-style summary "
               "of deadlines, homework and exam information only.\n" if sec["kind"] == "admin" else "")
            + f"\n<transcript>\n{transcribe.render(b.segs, sec['start'], sec['end'])}\n</transcript>\n\n"
            f"After the LaTeX, output a line `{GLOSSARY_MARK}` followed by up to 8 key technical terms "
            "introduced in this section, one per line as `Term :: one-line definition` (plain text, no LaTeX "
            "except inline math)."
        )
        content.append(llm.text_block(task))
        text = llm.complete(
            system=system,
            messages=[{"role": "user", "content": content}],
            effort=style.effort,
            log_path=log,
            label=f"{style.name} §{sec['id']}",
        )
        body, terms = _split_glossary(text)
        frag.write_text(body.strip() + "\n")
        return terms

    print(f"  writing {len(todo)} sections ({llm.parallelism()} in parallel)…")
    with ThreadPoolExecutor(llm.parallelism()) as ex:
        for terms in ex.map(work, todo):
            glossary.update(terms)
    if style.template == "notes" and style.name in ("detailed", "concise"):
        esc = lambda x: x if "$" in x else render.latex_escape(x)  # noqa: E731
        gpath.write_text(json.dumps({esc(k): esc(v) for k, v in glossary.items()},
                                    indent=2, ensure_ascii=False))


def _generate_whole(b: Bundle, system, style: Style, outdir: Path, log: Path) -> None:
    frag = outdir / "fragments" / "001.tex"
    if frag.exists():
        return
    content: list[dict] = []
    for p in b.pages:
        content.append(llm.text_block(f"{page_label(p)}:"))
        content.append(llm.image_block(b.lec.p(p["image"])))
    content.append(llm.text_block(
        f"<transcript>\n{b.transcript_by_section()}\n</transcript>\n\n"
        "Write the output for the whole lecture now."
    ))
    text = llm.complete(
        system=system,
        messages=[{"role": "user", "content": content}],
        effort=style.effort,
        log_path=log,
        label=f"{style.name} (whole lecture)",
    )
    body, _ = _split_glossary(text)
    frag.write_text(body.strip() + "\n")
