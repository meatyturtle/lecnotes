"""Model calls, via one of two backends:

- "claude-code" (default): runs `claude -p` headless, billed to your Claude subscription (Pro/Max)
  instead of API credits. Good for personal use; subject to the plan's usage limits.
- "api": the Anthropic API via the Python SDK, billed per token. Needed for a hosted product.

Select with `lecnotes --backend api ...` or the LECNOTES_BACKEND environment variable.
"""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

import anthropic

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# $ per million tokens for claude-opus-5-5
PRICE_IN, PRICE_OUT, PRICE_CACHE_READ, PRICE_CACHE_WRITE = 4.00, 20.00, 0.20, 5.00

BACKEND = os.environ.get("LECNOTES_BACKEND", "claude-code")
CC_MODEL = os.environ.get("LECNOTES_CC_MODEL")  # e.g. "sonnet"; default: your Claude Code default
CC_TIMEOUT = 30 * 60

_client: anthropic.Anthropic | None = None


def parallelism() -> int:
    """Concurrent section calls. Kept low on a subscription to stay inside its rate limits."""
    return 2 if BACKEND == "claude-code" else 4


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


class LLMError(RuntimeError):
    pass


def image_block(path: Path) -> dict:
    media = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    data = base64.standard_b64encode(path.read_bytes()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data},
            "_path": str(path.resolve())}


def text_block(text: str, cache: bool = False) -> dict:
    b = {"type": "text", "text": text}
    if cache:
        b["cache_control"] = {"type": "ephemeral"}
    return b


def complete(
    *,
    system: list[dict] | str,
    messages: list[dict],
    effort: str = "high",
    max_tokens: int = 64000,
    schema: dict | None = None,
    log_path: Path | None = None,
    label: str = "",
) -> str:
    """Run one request and return the text output (JSON text when `schema` is given)."""
    if BACKEND == "claude-code":
        return _complete_cc(system=system, messages=messages, effort=effort, schema=schema,
                            log_path=log_path, label=label)
    messages = _strip_private(messages)
    output_config: dict = {"effort": effort}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}

    t0 = time.time()
    with client().beta.messages.stream(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=messages,
        output_config=output_config,
        betas=[FALLBACK_BETA],
        fallbacks="default",
    ) as stream:
        msg = stream.get_final_message()

    if msg.stop_reason == "refusal":
        detail = getattr(msg, "stop_details", None)
        raise LLMError(f"[{label}] model declined: {detail}")
    if msg.stop_reason == "max_tokens":
        raise LLMError(f"[{label}] output truncated at max_tokens={max_tokens}")

    text = "".join(b.text for b in msg.content if b.type == "text")
    _log_usage(msg, label, time.time() - t0, log_path)
    return text


def _strip_private(messages: list[dict]) -> list[dict]:
    messages = copy.deepcopy(messages)
    for m in messages:
        if isinstance(m.get("content"), list):
            for b in m["content"]:
                b.pop("_path", None)
    return messages


# Subscription usage limit: wait and retry instead of failing the run.
LIMIT_WAIT_SECS = float(os.environ.get("LECNOTES_LIMIT_WAIT_HOURS", "5")) * 3600
LIMIT_RETRIES = int(os.environ.get("LECNOTES_LIMIT_RETRIES", "3"))
_LIMIT_RE = re.compile(r"usage limit|hit your (usage )?limit|limit reached|limit will reset|"
                       r"out of (extra )?usage|rate[_ ]limit", re.I)


def _usage_limit(text: str) -> str | None:
    """The matching line if claude -p stopped because the subscription limit was reached."""
    for line in text.splitlines():
        if _LIMIT_RE.search(line):
            return line.strip()
    return None


def _succeeded(stdout: str) -> bool:
    try:
        out = json.loads(stdout)
    except json.JSONDecodeError:
        return False
    return not out.get("is_error") and out.get("subtype") == "success"


def _wait_until(deadline: float, why: str) -> None:
    """Sleep in short steps against the wall clock, so a laptop waking from sleep resumes on time."""
    print(f"    ⏸ {why}; retrying at {time.strftime('%a %H:%M', time.localtime(deadline))}", flush=True)
    while (left := deadline - time.time()) > 0:
        time.sleep(min(60, left))
    print("    ▶ retrying now", flush=True)


def _complete_cc(*, system, messages, effort, schema, log_path, label) -> str:
    """Same request through headless Claude Code. Images are passed as file paths it reads."""
    if len(messages) != 1 or messages[0]["role"] != "user":
        raise ValueError("claude-code backend supports single-turn requests only")
    sys_text = system if isinstance(system, str) else "\n\n".join(b["text"] for b in system)
    content = messages[0]["content"]
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content

    parts, images = [], []
    for b in blocks:
        if b["type"] == "text":
            parts.append(b["text"])
        elif b["type"] == "image":
            images.append(b["_path"])
            parts.append(f"[image file: {b['_path']}]")
    prompt = "\n\n".join(parts)
    if images:
        prompt = ("First use the Read tool to view every `[image file: …]` referenced below "
                  "(read them all in parallel). Then reply with only the requested output, "
                  "no commentary.\n\n" + prompt)
    else:
        prompt = "Reply with only the requested output, no commentary.\n\n" + prompt

    with tempfile.TemporaryDirectory() as tmp:
        sp = Path(tmp) / "system.md"
        sp.write_text(sys_text)
        cmd = [
            "claude", "-p",
            "--output-format", "json",
            "--system-prompt-file", str(sp),
            "--tools", "Read" if images else "",
            "--no-session-persistence", "--strict-mcp-config",
            "--effort", effort,
        ]
        if images:
            cmd += ["--allowedTools", "Read"]
            for d in sorted({str(Path(i).parent) for i in images}):
                cmd += ["--add-dir", d]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema)]
        if CC_MODEL:
            cmd += ["--model", CC_MODEL]
        for attempt in range(LIMIT_RETRIES + 1):
            t0 = time.time()
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=tmp, timeout=CC_TIMEOUT)
            hit = None if _succeeded(r.stdout) else _usage_limit(r.stdout + "\n" + r.stderr)
            if hit is None:
                break
            if attempt == LIMIT_RETRIES:
                raise LLMError(f"[{label}] still at the usage limit after {LIMIT_RETRIES} retries: {hit}")
            _wait_until(time.time() + LIMIT_WAIT_SECS, f"[{label}] usage limit hit ({hit[:120]})")

    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        raise LLMError(f"[{label}] claude -p failed (exit {r.returncode}): {(r.stderr or r.stdout)[-1500:]}")
    if out.get("is_error") or out.get("subtype") != "success":
        raise LLMError(f"[{label}] claude -p error: {out.get('result') or out.get('subtype')}")
    text = json.dumps(out["structured_output"]) if schema is not None else out.get("result", "")

    u = out.get("usage", {})
    rec = {"label": label, "backend": "claude-code", "input": u.get("input_tokens", 0),
           "output": u.get("output_tokens", 0), "cache_read": u.get("cache_read_input_tokens", 0),
           "usd": 0.0, "api_equiv_usd": round(out.get("total_cost_usd", 0), 4),
           "secs": round(time.time() - t0, 1)}
    print(f"    · {label}: out={rec['output']} {rec['secs']:.0f}s (subscription; API-equivalent ${rec['api_equiv_usd']:.3f})")
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")
    return text


def complete_json(*, schema: dict, **kw) -> dict:
    return json.loads(complete(schema=schema, **kw))


def _log_usage(msg, label: str, secs: float, log_path: Path | None) -> None:
    u = msg.usage
    cr = getattr(u, "cache_read_input_tokens", 0) or 0
    cw = getattr(u, "cache_creation_input_tokens", 0) or 0
    cost = (
        u.input_tokens * PRICE_IN
        + u.output_tokens * PRICE_OUT
        + cr * PRICE_CACHE_READ
        + cw * PRICE_CACHE_WRITE
    ) / 1e6
    rec = {
        "label": label,
        "model": msg.model,
        "input": u.input_tokens,
        "output": u.output_tokens,
        "cache_read": cr,
        "cache_write": cw,
        "usd": round(cost, 4),
        "secs": round(secs, 1),
    }
    print(f"    · {label}: in={u.input_tokens} out={u.output_tokens} cache_read={cr} ${cost:.3f} {secs:.0f}s")
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")
