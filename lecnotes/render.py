"""Stage 6: assemble LaTeX fragments into a document and compile with tectonic.

If compilation fails, the offending fragment is located from the error line and
sent back to Claude for a minimal fix (bounded retries).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from . import llm
from .workspace import PKG, Lecture

MAX_FIX_ROUNDS = 3


def pdf_path(lec: Lecture, outdir: Path) -> Path:
    """day2_detailed.pdf when the video name says "Day 2 …", else detailed.pdf."""
    return outdir / lec.name(f"{outdir.name}.pdf")

_env = Environment(
    loader=FileSystemLoader(PKG / "templates"),
    variable_start_string="<<", variable_end_string=">>",
    block_start_string="<%", block_end_string="%>",
    comment_start_string="<#", comment_end_string="#>",
    trim_blocks=True, lstrip_blocks=True, autoescape=False,
)

_CJK = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\u3000-\u303f]")
_FENCE = re.compile(r"^```[a-z]*\s*$", re.M)
_FORBIDDEN = re.compile(r"\\(documentclass|usepackage|begin\{document\}|end\{document\})[^\n]*")


def sanitize(tex: str) -> str:
    tex = _FENCE.sub("", tex)
    tex = _FORBIDDEN.sub("", tex)
    tex = _CJK.sub("", tex)
    tex = re.sub(r"(?<=\d)\s?(?<!\\)%", r"\\%", tex)  # unescaped "50%" would comment out the line
    tex = re.sub(r"\(\s*\)", "", tex)  # empty parens left after dropping CJK glosses
    tex = re.sub(r"\\slide\{(?:slides/)?(\d+)(?:\.png)?\}",
                 lambda m: f"\\slideimg{{slides/{int(m.group(1)):02d}.png}}", tex)
    return tex.strip()


def latex_escape(s: str) -> str:
    return re.sub(r"([&%$#_])", r"\\\1", s)


_MATH = re.compile(r"(\$[^$]+\$|\\\(.+?\\\))")


def glossary_tex(s: str) -> str:
    """Glossary lines are short mixed text/math written by the model and placed outside any
    fragment, so make them safe: keep $...$ math, escape specials (unescaped _ & # % ^) elsewhere."""
    s = sanitize(s)
    s = re.sub(r"\\+(?=[_&#%$])", r"\\", s)  # writer sometimes double-escapes: 0.2\\% -> 0.2\%
    s = s.replace("\\\\", " ")                 # no line breaks inside a glossary line
    parts = _MATH.split(s)
    for i in range(0, len(parts), 2):  # even indices are outside math
        parts[i] = re.sub(r"(?<!\\)([_&#%])", r"\\\1", parts[i])
        parts[i] = re.sub(r"(?<!\\)\^", r"\\^{}", parts[i])
    out = "".join(parts)
    return out if brace_problem(out) is None else latex_escape(re.sub(r"[{}\\$]", "", s))


def fragment_paths(outdir: Path) -> list[Path]:
    return sorted((outdir / "fragments").glob("*.tex"))


def assemble(lec: Lecture, outdir: Path, template: str, title: str, subtitle: str,
             with_glossary: bool = True) -> Path:
    frags = [sanitize(p.read_text()) for p in fragment_paths(outdir)]
    glossary = []
    gpath = outdir / lec.name("glossary.json")
    if with_glossary and gpath.exists():
        glossary = sorted(((glossary_tex(k), glossary_tex(v)) for k, v in json.loads(gpath.read_text()).items()),
                          key=lambda kv: kv[0].lower())
    tex = _env.get_template(f"{template}.tex.j2").render(
        lecdir=lec.dir.as_posix(),
        title=latex_escape(title),
        subtitle=latex_escape(subtitle),
        fragments=frags,
        glossary=glossary,
    )
    main = outdir / lec.name("main.tex")
    main.write_text(tex)
    return main


def _tectonic(main: Path) -> tuple[bool, str]:
    if shutil.which("tectonic") is None:
        raise SystemExit("tectonic not found. Install it with: brew install tectonic")
    r = subprocess.run(
        ["tectonic", "--keep-logs", main.name],
        cwd=main.parent, capture_output=True, text=True,
    )
    return r.returncode == 0, r.stdout + r.stderr


def _error_line(main: Path, log: str) -> int | None:
    """Line of the first real error. Tectonic also prints `main.tex:N:` for warnings, so prefer
    the TeX log's `l.N` marker, then `error: main.tex:N:`."""
    texlog = main.with_suffix(".log")
    sources = [texlog.read_text(errors="replace")] if texlog.exists() else []
    sources.append(log)
    for src in sources:
        m = re.search(r"^l\.(\d+)", src, re.M) or re.search(rf"error: {re.escape(main.name)}:(\d+):", src)
        if m:
            return int(m.group(1))
    return None


def _locate_fragment(main: Path, log: str) -> int | None:
    lineno = _error_line(main, log)
    if lineno is None:
        return None
    current = None
    for i, line in enumerate(main.read_text().splitlines(), start=1):
        b = re.match(r"%%% FRAGMENT (\d+) BEGIN", line)
        if b:
            current = int(b.group(1))
        elif re.match(r"%%% FRAGMENT \d+ END", line):
            if i > lineno:
                return current
            current = None
        if i == lineno:
            return current
    return None


def brace_problem(tex: str) -> str | None:
    """Unbalanced braces give errors with no usable line number, so catch them before compiling."""
    depth, opened_at = 0, []
    for ln, line in enumerate(tex.splitlines(), 1):
        line = re.sub(r"\\[{}%]", "", line).split("%")[0]
        for ch in line:
            if ch == "{":
                opened_at.append(ln)
            elif ch == "}":
                if not opened_at:
                    return f"Unbalanced braces: unexpected '}}' on line {ln}: {line.strip()[:200]}"
                opened_at.pop()
    if opened_at:
        ln = opened_at[-1]
        return f"Unbalanced braces: '{{' opened on line {ln} is never closed: {tex.splitlines()[ln-1].strip()[:200]}"
    return env_problem(tex)


def env_problem(tex: str) -> str | None:
    """An unclosed \\begin{X} only errors at \\end{document}, outside every fragment, so check here."""
    stack: list[tuple[str, int]] = []
    for ln, line in enumerate(tex.splitlines(), 1):
        line = line.split("%")[0] if "\\%" not in line else line
        for kind, env in re.findall(r"\\(begin|end)\{([^}]+)\}", line):
            if kind == "begin":
                stack.append((env, ln))
            elif not stack or stack[-1][0] != env:
                return f"Environment mismatch: \\end{{{env}}} on line {ln} does not match " + (
                    f"\\begin{{{stack[-1][0]}}} from line {stack[-1][1]}" if stack else "any open \\begin")
            else:
                stack.pop()
    if stack:
        env, ln = stack[-1]
        return f"Environment never closed: \\begin{{{env}}} on line {ln} has no matching \\end{{{env}}}"
    return None


def compile_pdf(lec: Lecture, outdir: Path, template: str, title: str, subtitle: str) -> Path:
    fix_prompt = (PKG / "prompts" / "fix_latex.md").read_text()
    with_glossary = True
    for attempt in range(MAX_FIX_ROUNDS + 2):
        lint = [(i, brace_problem(sanitize(p.read_text()))) for i, p in enumerate(fragment_paths(outdir))]
        lint = [(i, e) for i, e in lint if e]
        if lint:
            idx, errors = lint[0]
        else:
            main = assemble(lec, outdir, template, title, subtitle, with_glossary)
            ok, log = _tectonic(main)
            if ok:
                pdf = pdf_path(lec, outdir)
                shutil.move(main.with_suffix(".pdf"), pdf)
                return pdf
            errors = "\n".join(l for l in log.splitlines() if "error" in l.lower() or l.startswith("!"))[:3000]
            idx = _locate_fragment(main, log)
        if idx is None and with_glossary and (outdir / lec.name("glossary.json")).exists():
            # error outside every fragment: most likely the generated glossary; drop it rather than fail
            print("  compile error outside the sections; rebuilding without the glossary appendix")
            with_glossary = False
            continue
        if idx is None or attempt >= MAX_FIX_ROUNDS:
            raise SystemExit(f"LaTeX compilation failed (see {outdir / lec.name('main.log')}):\n{errors or log[-3000:]}")
        frag_path = fragment_paths(outdir)[idx]
        print(f"  compile error in {frag_path.name}; asking Claude to fix (round {attempt + 1})…")
        fixed = llm.complete(
            system=fix_prompt,
            messages=[{
                "role": "user",
                "content": f"<error>\n{errors}\n</error>\n\n<fragment>\n{frag_path.read_text()}\n</fragment>",
            }],
            effort="low",
            max_tokens=32000,
            log_path=lec.p("usage.jsonl"),
            label=f"fix-latex {frag_path.stem}",
        )
        frag_path.write_text(fixed)
    raise AssertionError("unreachable")
