"""Claude Code hook helper for the Rotom desktop pet.

Usage (called by hooks in ~/.claude/settings.json):
    python rotom_event.py working   # prompt submitted, Claude is busy
    python rotom_event.py update    # after each tool call: shows Claude's newest text
    python rotom_event.py done      # Claude finished; shows its last message
    python rotom_event.py ask       # Claude needs input; shows the question
    python rotom_event.py idle      # reset

Hooks pass a JSON payload on stdin. This script uses:
    session_id, cwd            identify the session
    transcript_path            read Claude's text messages (update, done)
    tool_input.questions       the question being asked (AskUserQuestion)
    message                    notification text (fallback)

Progress messages written between tool calls are shown with a white bullet (●).

Runs fully locally: no network calls, no model calls, no tokens.
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path.home() / ".claude" / "rotom"
STATE = ROOT / "state.json"
VALID = {"idle", "working", "done", "ask", "update"}
MAX_SESSIONS = 20
MAX_CHARS = 150
BULLET = "● "   # white circle used to mark progress messages


def load_state() -> dict:
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def clean(text: str) -> str:
    text = " ".join(str(text).split())
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1].rstrip() + "…"
    return text


def last_assistant_text(transcript: str):
    """Return (uuid, text) of the newest assistant text message in a transcript, or None."""
    if not transcript:
        return None
    try:
        lines = Path(transcript).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        msg = entry.get("message") if isinstance(entry, dict) else None
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "\n".join(b.get("text", "") for b in content
                             if isinstance(b, dict) and b.get("type") == "text")
        else:
            text = ""
        if text.strip():
            return entry.get("uuid", ""), text
    return None


def question_text(payload: dict) -> str:
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        questions = tool_input.get("questions")
        if isinstance(questions, list) and questions and isinstance(questions[0], dict):
            return str(questions[0].get("question", ""))
    return ""


def main() -> int:
    event = sys.argv[1] if len(sys.argv) > 1 else "done"
    state = event if event in VALID else "idle"
    if state == "update":
        state = "working"

    payload = {}
    if not sys.stdin.isatty():
        try:
            payload = json.loads(sys.stdin.read() or "{}")
            if not isinstance(payload, dict):
                payload = {}
        except (ValueError, OSError):
            payload = {}

    session_id = str(payload.get("session_id", ""))
    cwd = str(payload.get("cwd", ""))
    key = session_id or "default"
    now = time.time()
    ROOT.mkdir(parents=True, exist_ok=True)

    data = load_state()
    sessions = data.get("sessions", {})
    if not isinstance(sessions, dict):
        sessions = {}
    previous_entry = sessions.get(key, {})
    previous = previous_entry.get("message", "")
    seen_uuid = previous_entry.get("text_uuid", "")
    new_uuid = seen_uuid
    message = previous

    if event in ("update", "done"):
        found = last_assistant_text(str(payload.get("transcript_path", "")))
        if found is not None:
            uuid, text = found
            if event == "done":
                # the final message replaces the bullet progress, no bullet
                message = clean(text)
                new_uuid = uuid
            elif uuid and uuid != seen_uuid:
                # a new progress message written between tool calls
                message = clean(BULLET + " ".join(text.split()))
                new_uuid = uuid
        if event == "done" and found is None:
            message = clean(str(payload.get("message", ""))) or previous
    elif event == "ask":
        new_text = question_text(payload) or str(payload.get("message", ""))
        if new_text.strip():
            message = clean(new_text)

    sessions[key] = {
        "state": state,
        "message": message,
        "text_uuid": new_uuid,
        "project": Path(cwd).name if cwd else previous_entry.get("project", ""),
        "ts": now,
    }
    newest = sorted(sessions.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)
    sessions = dict(newest[:MAX_SESSIONS])

    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sessions": sessions, "ts": now}), encoding="utf-8")
    os.replace(tmp, STATE)  # atomic, so the pet never reads a half-written file
    return 0


if __name__ == "__main__":
    sys.exit(main())
