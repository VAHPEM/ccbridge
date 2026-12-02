# -*- coding: utf-8 -*-
"""Claude Code hook of a Terminal-tab Claude pane (1-7): records whether its session is idle, for `termrestart`.

Run as a plain script (`python3 -I termhook.py EVENT PANE_DIR`, the command `termlaunch.hooks()` puts into the pane's
`--settings`; `termsess.start` writes the pane's own dir into that command line. No env var carries it: a Bash
child of the pane, and a worker job it starts, never learns the pane dir (review F02). It imports nothing of
ccbridge.) It writes `PANE_DIR/activity.json` under the flock `activity.lock`:
{"state": "busy"|"idle"|"waiting", "event", "at", "agents": [subagent ids running], "turn": the last prompt's
time}.
EVENT: `start` (SessionStart startup / resume / clear: idle, no agent; a `compact` one is ignored: an auto-compact
runs inside a turn that goes on, review F01) | `prompt` (UserPromptSubmit: busy) | `stop` (Stop / StopFailure: the
turn ended) | `idle` (Notification `idle_prompt`, "Claude finished and is waiting for input": the end of a turn Ve
interrupted with Esc, which runs no Stop; also after Esc on a permission dialog, review round 3 F04: Claude Code's
hooks docs say idle_prompt means "Claude finished responding about 60 seconds ago and you haven't typed since", which a
turn still waiting on a dialog has not) | `wait` (Notification `permission_prompt` / `elicitation_*` /
`agent_needs_input`: a prompt waits for Ve) | `substart` / `substop` (SubagentStart / SubagentStop: the subagent's
`agent_id` added / removed: background agents).
Never prints, never fails the hook (exit 0 always): it only observes. Standard library only.

`typed` is the PTY host's side (`ptyhost`): what Ve types into the pane goes to `input.json` {"at", "draft"}; "draft"
is true while something typed is not yet sent (no plain Enter after it: `_draft`): `termrestart` never restarts over
it (F04)."""
import fcntl
import json
import os
import re
import sys
import time

STATES = {"start": "idle", "prompt": "busy", "stop": "idle", "idle": "idle", "wait": "waiting"}
AGENTS_MAX = 64
# input that is no typing: focus in / out and mouse reports the terminal sends by itself, a bare Esc (it interrupts
# a turn, never sends nor clears the input line): they leave the draft state as it was
NOISE = re.compile(rb"\x1b\[(?:I|O|<[0-9;]*[Mm])|\x1b\[M[\x20-\xff]{3}")
PASTE = re.compile(rb"\x1b\[200~.*?(?:\x1b\[201~|$)", re.S)     # a bracketed paste: text, its newlines send nothing


def _draft(rest, prev):
    """Is something typed still unsent after `rest` (`prev` = the last byte of the previous chunk)? Only a plain Enter
    (`\\r` after neither `\\` nor Esc) sends and Ctrl-C clears; Ctrl-J (`\\n`), `\\` + Enter and Option+Enter
    (`\\x1b\\r`) add a line to the draft (review round 3, F01)."""
    rest = PASTE.sub(b"x", rest)
    if rest[-1:] == b"\x03":
        return False
    if rest[-1:] != b"\r":
        return True
    before = rest[-2:-1] or prev
    return before in (b"\\", b"\x1b")


def _write(path, doc):
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(doc, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def typed(path, payload, last, now=None):
    """Record typed `payload` in `path` (input.json); `last` = [time written, draft(, last byte)] of the previous call
    (updated). Written when the draft state changes, else at most once a second. Never raises."""
    now = time.time() if now is None else now
    rest = NOISE.sub(b"", bytes(payload))
    if not rest or rest == b"\x1b":
        return
    if len(last) < 3:
        last.append(b"")
    draft, last[2] = _draft(rest, last[2]), rest[-1:]
    if draft == last[1] and now - last[0] < 1:
        return
    try:
        _write(path, {"at": now, "draft": draft})
        last[0], last[1] = now, draft
    except OSError:
        pass


def update(d, event, payload):
    path = os.path.join(d, "activity.json")
    fd = os.open(os.path.join(d, "activity.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with open(path) as fh:
                doc = json.load(fh)
            doc = doc if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            doc = {}
        agents = [a for a in doc.get("agents") or [] if isinstance(a, str)] if event != "start" else []
        aid = payload.get("agent_id")
        if event == "substart" and isinstance(aid, str) and aid not in agents:
            agents = (agents + [aid])[-AGENTS_MAX:]
        elif event == "substop" and aid in agents:
            agents.remove(aid)
        now, state = time.time(), STATES.get(event, doc.get("state"))
        _write(path, {"state": state, "event": event, "at": now, "agents": agents,
                      "turn": now if event == "prompt" else doc.get("turn")})
    finally:
        os.close(fd)


def main(argv):
    if len(argv) < 3 or argv[1] not in tuple(STATES) + ("substart", "substop") or not os.path.isdir(argv[2]):
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError):
        payload = {}
    payload = payload if isinstance(payload, dict) else {}
    if argv[1] == "start" and payload.get("source") not in (None, "startup", "resume", "clear"):
        return 0                       # compact (inside a running turn) / fork: the turn's state stays as it was
    try:
        update(argv[2], argv[1], payload)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
