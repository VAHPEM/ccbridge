# -*- coding: utf-8 -*-
"""Claude Code hook of a Terminal-tab Claude pane (1-7): records whether its session is idle, for `termrestart`.

Run as a plain script (`python3 -I termhook.py EVENT PANE_DIR`, the command `termlaunch.hooks()` puts into the pane's
`--settings`; `termsess.start` writes the pane's own dir into that command line. No env var carries it: a Bash
child of the pane, and a worker job it starts, never learns the pane dir (review F02). It imports nothing of
ccbridge.) It writes `PANE_DIR/activity.json` under the flock `activity.lock`:
{"state": "busy"|"idle"|"waiting", "event", "at", "agents": [subagent ids running], "turn": the last prompt's
time, "first": the session's first prompt's time, "wait_at": when a `wait` came that nothing ended yet (`termidle`)}.
EVENT: `start` (SessionStart startup / resume / clear: idle, no agent; a `compact` one is ignored: an auto-compact
runs inside a turn that goes on, review F01) | `prompt` (UserPromptSubmit: busy) | `stop` (Stop / StopFailure: the
turn ended) | `idle` (Notification `idle_prompt`, "Claude finished and is waiting for input": the end of a turn Ve
interrupted with Esc, which runs no Stop; also after Esc on a permission dialog, review round 3 F04: Claude Code's
hooks docs say idle_prompt means "Claude finished responding about 60 seconds ago and you haven't typed since", which a
turn still waiting on a dialog has not) | `wait` (Notification `permission_prompt` / `elicitation_*` /
`agent_needs_input`: a prompt waits for Ve) | `substart` / `substop` (SubagentStart / SubagentStop: the subagent's
`agent_id` added / removed: background agents).
Waiting for Ve (`ask`, with `ask_at`: the board's marker and macOS notification, `termwait`): `askq` (PreToolUse
AskUserQuestion: "question", waiting) / `askdone` (its PostToolUse: answered, busy again) | `perm` (Notification
`permission_prompt`: "permission") | `elicit` (`elicitation_dialog` / `elicitation_url_dialog`: "elicitation") |
`stop`: "asked" when the turn's last assistant text ends its last paragraph with a question mark (`asked`: only
that message, read from the end of `transcript_path`, bounded; only the boolean is kept, never text), else none. A
turn that simply ended waits for nothing. A `perm` while a question is open is that dialog's own notification: it stays
the same question. `prompt` / `start` clear it, `idle` keeps only "asked" (Esc on a dialog); a key that answers a
permission / input dialog, or a sent line (input.json), clears it on the reader's side (`termwait`). The first
`start` of a session ccbridge restarted by itself takes over the old one's "asked" (started.json `asked_at`).
Never prints, never fails the hook (exit 0 always): it only observes. Standard library only.

`typed` is the PTY host's side (`ptyhost`): what Ve types into the pane goes to `input.json` {"at", "draft", "sent",
"esc", "digit"} (the last three: when a plain Enter, a bare Esc / Ctrl-C, a lone digit was typed last); "draft"
is true while something typed is not yet sent (no plain Enter after it: `_draft`): `termrestart` never restarts over
it (F04)."""
import fcntl
import json
import os
import re
import sys
import time

STATES = {"start": "idle", "prompt": "busy", "stop": "idle", "idle": "idle", "wait": "waiting", "askq": "waiting",
          "askdone": "busy", "perm": "waiting", "elicit": "waiting"}
ASKS = {"askq": "question", "perm": "permission", "elicit": "elicitation"}
TAIL_MAX = 512 * 1024                 # bytes of the transcript read from its end for the turn's last assistant text
TRAIL = " \t\r\n*_`\"')]>~"               # markdown / quotes after a question's mark
AGENTS_MAX = 64
DIGITS = tuple(b"%d" % i for i in range(1, 10))        # a permission dialog's shortcuts
# input that is no typing: what the terminal sends by itself. Focus in / out, mouse reports, and xterm's answers to
# queries in the output, sent again at every replay: device attributes (c), status / cursor position (n, R), DECRPM
# ($y), window size (t), keyboard flags (?u), OSC / DCS replies. It leaves the draft state as it was; so does a bare
# Esc (it interrupts a turn, never sends nor clears the input line)
NOISE = re.compile(rb"\x1b\[(?:I|O|<[0-9;]*[Mm])|\x1b\[M[\x20-\xff]{3}|\x1b\[[?>=]?[0-9;]*[cnR]"
                   rb"|\x1b\[\??[0-9;]*\$y|\x1b\[[0-9;]+t|\x1b\[\?[0-9]*u|\x1b[\]P][^\x07\x1b]*(?:\x07|\x1b\\)")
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
    """Record typed `payload` in `path` (input.json); `last` = [time written, draft(, last byte, answer keys)] of the
    previous call (updated). Written when the draft state changes or a key that may answer a dialog came, else at most
    once a second. Never raises."""
    now = time.time() if now is None else now
    rest = NOISE.sub(b"", bytes(payload))
    if not rest:
        return
    last += [b"", {}][len(last) - 2:] if len(last) < 4 else []
    keys, at, draft = last[3], now, last[1]
    if rest == b"\x1b":                       # no typing ("at", "draft" stay), but it closes a dialog
        key, at = "esc", last[0]
    else:
        draft, last[2] = _draft(rest, last[2]), rest[-1:]
        key = ("esc" if rest[-1:] == b"\x03" else "sent") if not draft else "digit" if rest in DIGITS else None
    if key:
        keys[key] = now
    elif draft == last[1] and now - last[0] < 1:
        return
    try:
        _write(path, dict(keys, at=at, draft=draft))
        last[0], last[1] = at, draft
    except OSError:
        pass


def _text(entry):
    """The text of a transcript line's assistant message, "" when it has none (tool use only), None if no
    assistant line; False for a user prompt (not a tool result): the turn began there."""
    if not isinstance(entry, dict):
        return None
    msg = entry.get("message") if isinstance(entry.get("message"), dict) else {}
    body = msg.get("content")
    if entry.get("type") == "user":
        if isinstance(body, list) and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in body):
            return None
        return False
    if entry.get("type") != "assistant":
        return None
    if isinstance(body, str):
        return body
    return "\n\n".join(b.get("text") for b in body or [] if isinstance(b, dict) and b.get("type") == "text"
                       and isinstance(b.get("text"), str))


def ends_with_question(text):
    """Does the last paragraph of `text` end with a question mark (after trailing markdown / quotes)?"""
    paras = [p for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return bool(paras) and paras[-1].rstrip(TRAIL).endswith(("?", "\uff1f"))


def asked(payload):
    """Did the turn that just ended ask Ve something in its last assistant text? Never raises."""
    last = payload.get("last_assistant_message")
    if isinstance(last, str):
        return ends_with_question(last)
    path = payload.get("transcript_path")
    try:
        if not isinstance(path, str) or not os.path.isfile(path):
            return False
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            cut = fh.tell() > TAIL_MAX
            fh.seek(max(0, fh.tell() - TAIL_MAX))
            lines = fh.read(TAIL_MAX).split(b"\n")[1 if cut else 0:]    # a line cut by the seek is skipped
    except OSError:
        return False
    for line in reversed(lines):
        try:
            t = _text(json.loads(line))
        except ValueError:
            continue
        if t is False:
            return False
        if t:
            return ends_with_question(t)
    return False


def _carried(d):
    """`asked_at` of started.json: the question the session before an automatic restart ended with, or None."""
    try:
        with open(os.path.join(d, "started.json")) as fh:
            at = json.load(fh).get("asked_at")
    except (OSError, ValueError, AttributeError):
        return None
    return at if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def _ask(d, event, doc, payload, now):
    """(ask, ask_at) after `event` (see the module docstring)."""
    if event == "perm" and doc.get("ask") == "question":
        return doc["ask"], doc.get("ask_at")      # the open question's own notification: one dialog, one episode
    if event in ASKS:
        return ASKS[event], now
    if event == "start" and not doc and payload.get("source") != "clear":
        at = _carried(d)
        return ("asked", at) if at else (None, None)
    if event == "stop":
        try:
            yes = asked(payload)
        except Exception:  # noqa: BLE001 - the hook only observes: never fails a turn
            yes = False
        return ("asked", now) if yes else (None, None)
    if event in ("start", "prompt", "askdone") or (event == "idle" and doc.get("ask") != "asked"):
        return None, None
    return doc.get("ask"), doc.get("ask_at")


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
        ask, ask_at = _ask(d, event, doc, payload, now)
        first = now if event == "prompt" and not doc.get("turn") else doc.get("first")
        wait_at = now if event == "wait" else doc.get("wait_at") if state == "waiting" else None
        _write(path, {"state": state, "event": event, "at": now, "agents": agents,
                      "turn": now if event == "prompt" else doc.get("turn"), "first": first, "wait_at": wait_at,
                      "ask": ask, "ask_at": ask_at})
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
