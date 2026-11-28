# lecnotes

Turn a lecture recording and the lecturer's handout PDF into complete study notes as a typeset PDF. Handout blanks get filled, explanations come from what was actually said, and every point links to a timestamp in the video.

**Parse once** (slow, local): audio → Whisper transcript, handout pages, and sections aligned to the handout.
**Transform many times** (one model call per section): detailed, concise, one-page cheat sheet, exam prep, flashcards, your own instructions, and revisions.

How it works in depth: [docs/how-it-works.md](docs/how-it-works.md).

## Requirements
- macOS on Apple Silicon (local transcription uses MLX)
- `ffmpeg` and `tectonic`: `brew install ffmpeg tectonic`
- Python 3.12
- One of:
  - **Claude Code** logged in with a Claude Pro/Max account (default, uses your subscription)
  - **Anthropic API** access via `ant auth login` or `ANTHROPIC_API_KEY` (use `--backend api`)

## Setup
```bash
/opt/homebrew/bin/python3.12 -m venv .venv
.venv/bin/pip install -e .
source .venv/bin/activate
```

## Usage
```bash
# Parse once (about 10 min for a 2-hour lecture on an M4). --max-minutes 10 for a quick test.
lecnotes parse LECTURE.mp4 --slides handout.pdf --title "Composite Materials – Ch.1"
lecnotes parse LECTURE.mp4 --slides ch0.pdf --slides ch1.pdf    # several handouts; re-run with new ones to re-align only

lecnotes list                                   # parsed lectures, their outputs, spend
lecnotes styles                                 # available presets

lecnotes notes <lecture-id> --style detailed
lecnotes notes <lecture-id> --style concise --ask "focus on orthotropic vs anisotropic, skip history"
lecnotes notes <lecture-id> --style onepager

lecnotes refine <lecture-id> detailed "make 1.2.3 shorter and add a comparison table"   # → detailed-v2
lecnotes chat <lecture-id>                      # ask questions; answers cite [mm:ss]

lecnotes --backend api notes <lecture-id>       # pay-per-token API instead of your subscription
```

Outputs are written to `work/<lecture-id>/outputs/<style>[-vN]/day<N>_<style>[-vN].pdf` (the `day<N>_` prefix comes from "Day N" in the video file name, if present). Interrupted runs resume where they stopped.

## Which Claude account pays
- **`claude-code` (default):** calls headless `claude -p`, billed to your Claude subscription and counted toward its usage limits. `LECNOTES_CC_MODEL=sonnet` uses less of the limit. If you hit the limit, calls wait 5 hours and retry automatically.
- **`api`:** the Anthropic API, billed per token. A full 2-hour lecture in the detailed style costs roughly $1.50–3. Use this for a hosted product.

## Adding a style
Drop a markdown file into `lecnotes/styles/` (copy an existing one). See [docs/how-it-works.md § Generate](docs/how-it-works.md#5-generate).
