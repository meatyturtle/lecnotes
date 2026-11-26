"""Stage 3: render handout PDF pages to PNG and extract their text."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium

from .workspace import Lecture


def run(lec: Lecture, pdf_path: Path | None, force: bool = False) -> list[dict]:
    if lec.has("slides.json") and not force:
        return lec.read("slides.json")
    pages: list[dict] = []
    if pdf_path is not None:
        print("  rendering handout pages…")
        lec.slides_dir.mkdir(parents=True, exist_ok=True)
        pdf = pdfium.PdfDocument(str(pdf_path))
        for i in range(len(pdf)):
            page = pdf[i]
            n = i + 1
            img = page.render(scale=2).to_pil()
            img.save(lec.slides_dir / f"{n:02d}.png")
            text = page.get_textpage().get_text_range().replace("\r", "")
            pages.append({"page": n, "image": f"slides/{n:02d}.png", "text": text.strip()})
    lec.write("slides.json", pages)
    return pages


_STOP = set(
    "the and for are with that this from have has can into which their there these those than then "
    "will would also such each other more most some when where what while used using use being been "
    "between about over under very only both either however because different various higher lower "
    "consist consists addition significantly important example examples following given called usually "
    "typically therefore thus whereas within without another number large small result results".split()
)


def _norm(w: str) -> str:
    """Crude plural folding, used only as a grouping key (the surface form is what we output)."""
    w = w.lower()
    if w.endswith("ies") and len(w) > 5:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 5:
        return w[:-1]
    return w


def vocabulary(pages: list[dict], limit: int = 50) -> list[str]:
    """Domain terms to prime the speech recogniser.

    Words from section headings (lines with § or numbering) come first, then the
    remaining terms by frequency. Plurals are folded into singulars.
    """
    heading, body = Counter(), Counter()
    surface: dict[str, Counter] = {}
    for p in pages:
        for line in p["text"].splitlines():
            is_heading = "§" in line or bool(re.match(r"\s*(\d+(\.\d+)+|[IVX]+\.)\s", line))
            for w in re.findall(r"[A-Za-z][A-Za-z\-]{4,}", line):
                n = _norm(w)
                if n in _STOP or w.lower() in _STOP:
                    continue
                surface.setdefault(n, Counter())[w.lower()] += 1
                (heading if is_heading else body)[n] += 1
    out = sorted(heading, key=lambda w: (-heading[w], w))
    out += [w for w in sorted(body, key=lambda w: (-body[w], w)) if w not in heading]
    return [surface[n].most_common(1)[0][0] for n in out[:limit]]


def handout_text(pages: list[dict]) -> str:
    return "\n\n".join(f"=== Handout page {p['page']} ===\n{p['text']}" for p in pages)
