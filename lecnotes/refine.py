"""Revise an existing output with a free-text instruction, saving it as a new version."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from . import llm, render
from .generate import Bundle, _new_outdir, _style_instruction, load_style
from .workspace import Lecture

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["edits", "summary"],
    "properties": {
        "summary": {"type": "string"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fragment", "tex"],
                "properties": {
                    "fragment": {"type": "string"},
                    "tex": {"type": "string"},
                },
            },
        },
    },
}

INSTRUCTIONS = """You are revising existing notes according to the student's request.
The current document is split into numbered fragments. Return only the fragments you change:
- To change a fragment, return its id and its complete new LaTeX.
- To delete a fragment, return its id with an empty `tex`.
- To insert new material, use a new id that sorts where it belongs, e.g. `004a` goes between `004` and `005`.
Leave every fragment the request does not concern untouched. Use the transcript and handout as the source
of truth for any content you add. In `summary`, tell the student in one or two sentences what you changed."""


def resolve_output(lec: Lecture, name: str) -> Path:
    d = lec.outputs_dir / name
    if not d.is_dir():
        have = ", ".join(sorted(p.name for p in lec.outputs_dir.glob("*") if p.is_dir())) or "none"
        raise SystemExit(f"No output {name!r} for {lec.id}. Existing outputs: {have}")
    return d


def refine(lec: Lecture, source_name: str, instruction: str) -> Path:
    src = resolve_output(lec, source_name)
    src_meta = json.loads((src / lec.name("meta.json")).read_text())
    style = load_style(src_meta["style"])
    base = re.sub(r"-v\d+$", "", src.name)
    meta = {**src_meta, "parent": src.name, "refine": instruction}
    out = _new_outdir(lec, base, meta)
    for f in render.fragment_paths(src):
        if not (out / "fragments" / f.name).exists():
            shutil.copy(f, out / "fragments" / f.name)
    if (src / lec.name("glossary.json")).exists():
        shutil.copy(src / lec.name("glossary.json"), out / lec.name("glossary.json"))

    b = Bundle(lec)
    frags = render.fragment_paths(out)
    doc = "\n\n".join(f'<fragment id="{p.stem}">\n{p.read_text()}\n</fragment>' for p in frags)
    system = b.system_blocks(_style_instruction(style, src_meta.get("ask")) + "\n\n" + INSTRUCTIONS)
    print(f"  revising {src.name} → {out.name}…")
    data = llm.complete_json(
        schema=SCHEMA,
        system=system,
        messages=[{
            "role": "user",
            "content": f"<transcript>\n{b.transcript_by_section()}\n</transcript>\n\n"
                       f"<current_document>\n{doc}\n</current_document>\n\n"
                       f"<request>\n{instruction}\n</request>",
        }],
        effort="high",
        log_path=lec.p("usage.jsonl"),
        label=f"refine {out.name}",
    )
    for e in data["edits"]:
        fid = re.sub(r"[^0-9a-z]", "", e["fragment"].lower()) or "999"
        path = out / "fragments" / f"{fid}.tex"
        if e["tex"].strip():
            path.write_text(e["tex"].strip() + "\n")
            print(f"    edited {fid}")
        elif path.exists():
            path.unlink()
            print(f"    deleted {fid}")
    print(f"  {data['summary']}")

    subtitle = f"Lecture notes ({style.name}, revised) generated from the recording and handout"
    pdf = render.compile_pdf(lec, out, style.template, b.title, subtitle)
    print(f"  ✓ {pdf}")
    return pdf
