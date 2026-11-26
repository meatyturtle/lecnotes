"""Interactive REPL over a parsed lecture: ask questions, or generate/refine outputs."""

from __future__ import annotations

import shlex

from . import llm
from .generate import Bundle, generate, list_styles
from .refine import refine
from .slides import handout_text
from .workspace import Lecture

SYSTEM = """You answer a student's questions about a recorded university lecture, using its transcript
(speech-to-text, with [mm:ss] timestamps and possible recognition errors, possibly containing Mandarin) and the
lecturer's handout. Answer in clear English, concisely. Cite the moments in the video with [mm:ss] so the student
can jump there. If the lecture does not cover something, say so, and then answer from general knowledge,
labelled as such."""

HELP = """Commands:
  <question>                         ask anything about the lecture
  /notes <style> [extra instructions]  generate notes ({styles})
  /refine <output> <instruction>     revise an existing output, e.g. /refine detailed make 1.2.3 shorter
  /help, /quit"""


def run(lec: Lecture) -> None:
    b = Bundle(lec)
    if llm.BACKEND == "claude-code":
        return _run_claude_code(lec, b)
    system = [
        llm.text_block(SYSTEM),
        llm.text_block(
            f"<handout>\n{handout_text(b.pages)}\n</handout>\n\n<transcript>\n{b.transcript_by_section()}\n</transcript>",
            cache=True,
        ),
    ]
    history: list[dict] = []
    print(f"Chatting about {b.title}. " + HELP.format(styles=", ".join(list_styles())))
    while True:
        try:
            line = input("\n› ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line:
            continue
        if line in ("/quit", "/exit"):
            return
        if line == "/help":
            print(HELP.format(styles=", ".join(list_styles())))
            continue
        if line.startswith("/notes"):
            parts = shlex.split(line)[1:]
            if not parts:
                print("usage: /notes <style> [extra instructions]")
                continue
            generate(lec, parts[0], " ".join(parts[1:]) or None)
            continue
        if line.startswith("/refine"):
            parts = line.split(maxsplit=2)
            if len(parts) < 3:
                print("usage: /refine <output> <instruction>")
                continue
            refine(lec, parts[1], parts[2])
            continue

        history.append({"role": "user", "content": line})
        with llm.client().beta.messages.stream(
            model=llm.MODEL,
            max_tokens=16000,
            system=system,
            messages=history,
            output_config={"effort": "medium"},
            betas=[llm.FALLBACK_BETA],
            fallbacks="default",
        ) as stream:
            for chunk in stream.text_stream:
                print(chunk, end="", flush=True)
            msg = stream.get_final_message()
        print()
        if msg.stop_reason == "refusal":
            history.pop()
            print("(the model declined to answer that)")
            continue
        history.append({"role": "assistant", "content": msg.content})


def _run_claude_code(lec: Lecture, b: Bundle) -> None:
    """Open an interactive Claude Code session that already has the lecture loaded."""
    import os
    import sys

    ctx = lec.p("chat_context.md")
    ctx.write_text(
        f"{SYSTEM}\n\nYou can also generate or revise notes by running these shell commands from "
        f"{lec.dir.parent.parent}:\n"
        f"  {sys.executable} -m lecnotes.cli notes {lec.id} --style <style> [--ask \"...\"]\n"
        f"  {sys.executable} -m lecnotes.cli refine {lec.id} <output> \"<instruction>\"\n"
        f"Styles: {', '.join(list_styles())}. Outputs live in {lec.outputs_dir}.\n\n"
        f"<handout>\n{handout_text(b.pages)}\n</handout>\n\n"
        f"<transcript>\n{b.transcript_by_section()}\n</transcript>\n"
    )
    print(f"Opening Claude Code with {b.title} loaded…")
    os.chdir(lec.dir.parent.parent)
    os.execvp("claude", ["claude", "--append-system-prompt-file", str(ctx)])
