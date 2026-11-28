# How lecnotes works

lecnotes turns a lecture recording and the lecturer's handout PDF into study notes, typeset as a PDF. The notes fill the handout's blanks and expand its terse points with what the lecturer actually said, linking back to timestamps in the video.

It is built around one idea: **parse once, transform many times.**

- **Parse** (slow, mostly local, done once per lecture): extract audio and frames, transcribe the speech, render the handout, and split the lecture into sections mapped to handout pages. The result is a reusable *lecture bundle* on disk.
- **Transform** (fast, one model call per section): turn the bundle into notes in any style, like detailed, concise, one-page cheat sheet, exam prep or flashcards. You can also give free-text instructions or revise an existing output. None of this re-transcribes anything.

```
                    ┌──────────────── PARSE (once) ────────────────┐
lecture.mp4 ──► 1 ingest ──► audio.wav, frames/
                    │
handout.pdf ──► 2 handout ─► slides/NN.png, slides.json ──┐ (domain vocabulary)
                    │                                     ▼
                    └──────► 3 transcribe (Whisper, local) ─► transcript.json
                                                          │
                             4 align (Claude) ◄───────────┘
                                 └─► sections.json (+ board keyframes)
                    └──────────────────────────────────────────────┘
                                         │
                    ┌──────────── TRANSFORM (many) ────────────────┐
  --style / --ask ─► 5 generate (Claude, per section or whole lecture)
                                 └─► outputs/<style>/fragments/NNN.tex
                     6 render: template + lint + tectonic + auto-fix
                                 └─► outputs/<style>/dayN_<style>.pdf
          refine ──► edits fragments of an existing output → <style>-vN
          chat   ──► Q&A over the bundle (interactive)
                    └──────────────────────────────────────────────┘
```

## Stages

| # | Module | Input | Output | Runs on |
|---|--------|-------|--------|---------|
| 1 | `ingest.py` | video | `audio.wav` (16 kHz mono), `frames/NNNNNN.jpg` (one every 2 s) | ffmpeg, local |
| 2 | `slides.py` | handout PDF | `slides/NN.png`, `slides.json` (text per page) | pypdfium2, local |
| 3 | `transcribe.py` | audio, handout vocabulary | `transcript.json` (`start`, `end`, `text` segments) | mlx-whisper, local GPU |
| 4 | `align.py` | transcript, handout text, frames | `sections.json` | Claude (low effort) + numpy |
| 5 | `generate.py` | the bundle, a style | `outputs/<name>/fragments/*.tex`, `glossary.json` | Claude |
| 6 | `render.py` | fragments, template | `outputs/<name>/dayN_<name>.pdf` | tectonic, plus Claude for fixes |

### 1. Ingest
ffmpeg extracts mono 16 kHz audio, which is what Whisper expects. It also extracts one frame every 2 seconds (`ingest.FRAME_INTERVAL`). Frame `n` corresponds to time `(n-1) × 2` s (`ingest.frame_time`).

### 2. Handout
`--slides` can be given more than once. Pages are numbered consecutively across the handouts, and each page records its `source` file and `source_page`, so the writer can cite the original. If you re-run `parse` with a different set of handouts, only this stage and alignment are redone; the transcript is kept.

Each PDF page is rendered at 2× scale to PNG, which is used as the image Claude sees and as the figure embedded in the notes. Its text layer is also extracted. `slides.vocabulary()` picks up to 50 domain terms from the handout: words from section headings first, then the most frequent terms, with stop words removed and plurals grouped. These terms prime the speech recogniser.

### 3. Transcribe
`mlx_whisper` with `whisper-large-v3-turbo` runs on the Apple Silicon GPU. A 2h16m lecture takes about 7 minutes on an M4.
- `initial_prompt` lists the handout vocabulary, which nudges Whisper towards spellings like *lamina* and *orthotropic*.
- `condition_on_previous_text=False` prevents the repetition loops Whisper falls into on long audio.
- Segments that Whisper itself rates as probably-not-speech are dropped (`_hallucination`). This filters the "Thank you." it invents over silence.
- The language defaults to English (`--language auto` to detect). Mandarin passages are rendered in English later, by the writer.

**Expect errors.** With accented speech, terms come out wrong: "lamina" as "Lebanon"/"lemon", "laminate" as "level net". The pipeline doesn't try to fix this at the ASR stage. The writer in stage 5 sees the handout and the transcript side by side and corrects terms in context.

### 4. Align
The transcript is cut into 3-minute windows (`align.WINDOW_SECS`). One Claude call, with structured JSON output and the schema in `align.SCHEMA`, receives:
- a compact index of handout pages
- all windows

It returns an ordered list of sections. Each section has a title, the handout pages it covers, a window range, and a `kind`:
- `content`: teaching
- `admin`: logistics, homework, exams; kept, because students need them
- `break`: dropped

Post-processing enforces invariants the model may not respect:
- neighbouring `admin`/`break` sections are merged, since writing them separately duplicates content
- windows are clamped so sections are contiguous and never overlap

For each content section, `pick_keyframes` picks up to 3 frames just after the largest visual changes (new board writing, slide changes), at least 60 s apart. The classroom camera is 480p, so projected slides are usually unreadable in frames. That is why handout pages come from the PDF, and frames only help with large board writing.

### 5. Generate
The output style comes from a preset in `lecnotes/styles/*.md`: YAML-like frontmatter plus a prompt.

```markdown
---
description: one line shown by `lecnotes styles`
strategy: section     # section = one call per lecture section; whole = one call for the whole lecture
template: notes       # notes (article with TOC + glossary) or cheatsheet (3-column landscape page)
effort: high          # low | medium | high
---
Instructions for this style...
```

The system prompt is built in two parts (`Bundle.system_blocks`):
1. `prompts/writer.md` (rules for content and the allowed LaTeX subset) plus the **full handout text**. This part is identical for every call in a run, so it is cached.
2. The style prompt and the student's `--ask` text. `--ask` takes priority over the style.

With the **section** strategy, each non-break section is written independently and in parallel: 2 at a time on the subscription backend, 4 on the API. A section request contains:
- the handout page images for that section (up to 4)
- the board keyframes
- the section's timestamped transcript
- the full lecture outline, so the writer knows what other sections cover

After the LaTeX, the writer emits `%%GLOSSARY` and `Term :: definition` lines. These are collected into `glossary.json` and printed as an appendix for the `detailed` and `concise` styles.

With the **whole** strategy (`onepager`, `flashcards`), one call receives every handout page plus the full transcript grouped by section.

The writer outputs **body LaTeX only**. The preamble is fixed in templates, so the model can't break the document structure. It can use a small set of custom commands defined in `templates/_macros.tex.j2`:

| Command | Purpose |
|---|---|
| `\ts{12:34}` | video timestamp |
| `\slide{7}` | embed handout page 7 |
| `\keyframe{frames/000123.jpg}` | embed a board frame |
| `\note{...}` | the writer's own clarification, visually distinct from what the lecturer said |
| `keypoint`, `definition{Term}`, `example` | coloured boxes |

Runs are resumable. A fragment that already exists is not regenerated. If a run with the same style and `--ask` was interrupted, the next run continues it. Otherwise a new version folder is created (`detailed`, `detailed-v2`, ...).

### 6. Render
`render.compile_pdf` repeats the following until the PDF compiles, with up to 3 fix rounds:
1. **Sanitize** each fragment:
   - strip code fences and stray preamble commands
   - drop CJK characters, since the notes are English-only and the default font has no CJK glyphs
   - escape `50%` → `50\%`
   - expand `\slide{N}` to the real image path
2. **Lint** for unbalanced braces. LaTeX reports these with no usable line number, so they are caught before compiling.
3. **Assemble** the fragments into a Jinja template. The delimiters are `<< >>` and `<% %>`, so they don't clash with LaTeX braces. Each fragment is wrapped in `%%% FRAGMENT n BEGIN/END` markers.
4. **Compile** with tectonic, a self-contained XeTeX that downloads the packages it needs.
5. On failure, find the failing line from `l.N` in `main.log` (not from tectonic's warnings) and map it to a fragment via the markers. That fragment and the error go to Claude (`prompts/fix_latex.md`) for a minimal fix.

## Refine and chat

- **`lecnotes refine <lecture> <output> "<instruction>"`**: Claude receives the transcript, the handout, every fragment of the existing output, and the instruction. It returns structured edits: replace a fragment, delete it (empty `tex`), or insert a new one (an id like `004a`, which sorts between `004` and `005`). Untouched fragments are copied as-is into a new version folder, so earlier versions are never overwritten.
- **`lecnotes chat <lecture>`**: on the subscription backend, this opens an interactive Claude Code session with the handout and transcript appended to its system prompt. It can also run `lecnotes notes`/`refine` for you. On the API backend, it is a built-in REPL with `/notes` and `/refine` commands.

## Model backends (`llm.py`)

Every model call goes through `llm.complete()` / `llm.complete_json()`, which dispatch on `llm.BACKEND`:

| Backend | How | Billing | Use for |
|---|---|---|---|
| `claude-code` (default) | runs headless `claude -p` with `--system-prompt-file`, `--json-schema`, `--effort`; images are passed as file paths that Claude Code opens with its Read tool (`--tools Read --add-dir`) | your Claude Pro/Max subscription (counts toward its usage limits) | personal use |
| `api` | Anthropic Python SDK, `claude-opus-5-5`, streaming, server-side refusal fallback (`fallbacks: "default"`), prompt caching | pay-per-token API credits | a hosted product |

Select it with `lecnotes --backend api <command>`, or with `LECNOTES_BACKEND=api`. `LECNOTES_CC_MODEL=sonnet` picks a lighter model on the subscription backend.

Every call is logged to `work/<lecture>/usage.jsonl` with token counts and time. On the API backend, the log also records the dollar cost. On the subscription backend, it records `api_equiv_usd`, the notional API price of the call. `lecnotes list` totals spend per lecture.

## On-disk layout

```
work/<lecture-id>/                 # lecture-id = slug of the video file name
  dayN_meta.json                   # video path, handout path, title, duration
  dayN_audio.wav  frames/  slides/ # stage 1–2 artefacts
  dayN_slides.json  dayN_transcript.json  dayN_sections.json   # the lecture bundle
  dayN_usage.jsonl                 # one line per model call
  outputs/<style>[-vN]/
    dayN_meta.json                 # style, --ask, parent version, refine instruction
    fragments/NNN.tex              # one per section (the source of truth)
    dayN_glossary.json
    dayN_main.tex  dayN_main.log  dayN_<name>.pdf
```

Every file is prefixed `dayN_` when the video file name contains "Day N" (`Lecture.prefix`); otherwise there is no prefix. Folders and the files inside `frames/`, `slides/` and `fragments/` are not prefixed.

Every stage checks for its output before running, so you can delete one file to redo one step. For example, deleting `dayN_sections.json` re-runs only alignment; `lecnotes notes` finishes an interrupted parse on its own.

## Repository layout

```
lecnotes/
  cli.py          commands: parse, notes, refine, chat, run, styles, list; --backend
  workspace.py    Lecture paths, JSON helpers, timestamp formatting
  llm.py          model backends, usage logging
  ingest.py  slides.py  transcribe.py  align.py      parse stages
  generate.py     styles, Bundle, section/whole generation
  refine.py  chat.py  render.py
  prompts/        align.md, writer.md, fix_latex.md
  styles/         detailed, concise, onepager, exam, flashcards
  templates/      _macros.tex.j2, notes.tex.j2, cheatsheet.tex.j2
docs/how-it-works.md
```

## Extending

- **New style:** copy a file in `lecnotes/styles/`, edit the frontmatter and prompt. It shows up in `lecnotes styles` immediately.
- **New layout:** add `templates/<name>.tex.j2` that includes `_macros.tex.j2` and loops over `fragments`, then set `template: <name>` in a style.
- **Different speech model:** pass another MLX Whisper repo to `transcribe.run(model=...)`.

## Known limitations

- **ASR accuracy** depends on the speaker's accent. The writer corrects terms in context, but names and numbers in garbled passages can be wrong. The notes mark these with `\note{}` instead of guessing.
- **Board content** is only recovered when the writing is large enough to read in a 480p frame.
- **Sections are written independently**, so a little repetition between neighbouring sections is possible.
- **Subscription usage limits:** on a Pro plan a call can stall for minutes. If Claude Code reports that the usage limit was reached, the call waits 5 hours and retries, up to 3 times (`LECNOTES_LIMIT_WAIT_HOURS`, `LECNOTES_LIMIT_RETRIES`). For long batches, run under `caffeinate -i` so the Mac doesn't idle-sleep. Re-running also resumes from the last finished section.
- **Privacy:** frames sent to the model can show students in the room.

## Roadmap

- **Product:** web upload, a job queue, cloud ASR (WhisperX on a GPU), and the Batch API for cost.
- **ML:**
  - an evaluation set: hand-corrected transcript minutes for word error rate (WER), plus a rubric for note quality
  - fine-tuning Whisper on corrected transcripts
  - embedding-based slide↔speech alignment
  - board OCR
