# -*- coding: utf-8 -*-
"""Claude Code hook of a Terminal-tab Claude pane (1-7): records whether its session is idle, for `termrestart`.

Run as a plain script (`python3 -I termhook.py EVENT PANE_DIR`, the command `termlaunch.hooks()` puts into the pane's
`--settings`; `termsess.start` writes the pane's own dir into that command line. No env var carries it: a Bash
child of the pane, and a worker job it starts, never learns the pane dir (review F02). It imports nothing of
ccbridge but `termask.py`, by its path.) It writes `PANE_DIR/activity.json` under the flock `activity.lock`:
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
`stop`: "asked" when the turn's last assistant text asks Ve something in plain text (`asked`, `plain_question`: only
that message, read from the end of `transcript_path`, bounded; only the boolean is kept, never text), else none. A
turn that simply ended waits for nothing. A `perm` while a question is open is that dialog's own notification: it stays
the same question. `prompt` / `start` clear it, `idle` keeps only "asked" (Esc on a dialog); a key that answers a
permission / input dialog, or a sent line (input.json), clears it on the reader's side (`termwait`). The first
`start` of a session ccbridge restarted by itself takes over the old one's "asked" (started.json `asked_at`).
A question in plain text may not end a turn (`blocks`): the Stop hook then prints `{"decision": "block", "reason":
REASON}`, its only output ever, and Claude asks again with AskUserQuestion; the turn goes on, so the pane stays busy.
Never twice in a row (`stop_hook_active`), not for a turn that used AskUserQuestion, not for StopFailure, not in the
Eureka pane (role.json: it asks through `req ask`): there the question only marks the pane "asked".
`blocked`: when this hook refused a Stop of the current turn, until the next prompt or AskUserQuestion. The next Stop of
that turn marks the pane "asked" whatever its text says (Claude may restate the choice in words no rule knows), unless
its last line is NO_QUESTION, which REASON asks for when Claude was not asking: a wrong block leaves no false badge.
`dialog`: when this turn last opened AskUserQuestion, until its end (the transcript's tail may no longer show it).
An activity.json of the wrong shape counts as far as it is right (`_load`); the next event writes it whole again.
Never fails the hook (exit 0 always). Standard library only.

`typed` is the PTY host's side (`ptyhost`): what Ve types into the pane goes to `input.json` {"at", "draft", "sent",
"esc", "digit"} (the last three: when a plain Enter, a bare Esc / Ctrl-C, a lone digit was typed last); "draft"
is true while something typed is not yet sent (no plain Enter after it: `_draft`): `termrestart` never restarts over
it (F04)."""
import fcntl
import importlib.util
import json
import os
import re
import sys
import time

STATES = {"start": "idle", "prompt": "busy", "stop": "idle", "idle": "idle", "wait": "waiting", "askq": "waiting",
          "askdone": "busy", "perm": "waiting", "elicit": "waiting"}
ASKS = {"askq": "question", "perm": "permission", "elicit": "elicitation"}
TAIL_MAX = 512 * 1024                 # bytes of the transcript read from its end for the turn's last assistant text
NO_QUESTION = "No question for Ve."
REASON = ("Your turn ends with a question or a choice for the user in plain text: they get no notification for it. Ask "
          "the same question now with the AskUserQuestion tool (the same options, your recommended one first), then "
          "end the turn. If you were not asking the user anything, end the turn with exactly this last line: " + NO_QUESTION)
AGENTS_MAX = 64
_termask = None                        # the module termask.py, once loaded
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


def plain_question(text):
    """Does the end of `text` ask Ve something (`termask`, loaded only when a turn ends: `-I` keeps ccbridge's folder
    off sys.path, so by its path)? False when it cannot be loaded."""
    global _termask
    if _termask is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "termask.py")
        try:
            spec = importlib.util.spec_from_file_location("ccbridge_termask", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception:  # noqa: BLE001 - a checkout half updated must not fail a turn's end
            return False
        _termask = mod
    return _termask.plain_question(text)


def _tail(path):
    """The transcript's last lines, parsed, the newest first ([] when unreadable); at most TAIL_MAX bytes."""
    try:
        if not isinstance(path, str) or not os.path.isfile(path):
            return
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            cut = fh.tell() > TAIL_MAX
            fh.seek(max(0, fh.tell() - TAIL_MAX))
            lines = fh.read(TAIL_MAX).split(b"\n")[1 if cut else 0:]    # a line cut by the seek is skipped
    except OSError:
        return
    for line in reversed(lines):
        try:
            yield json.loads(line)
        except (ValueError, RecursionError):
            continue


def _final(payload):
    """The last assistant text of the turn that just ended, "" when there is none."""
    last = payload.get("last_assistant_message")
    if isinstance(last, str):
        return last
    for entry in _tail(payload.get("transcript_path")):
        t = _text(entry)
        if t is False:
            return ""
        if t:
            return t
    return ""


def asked(payload):
    """Did the turn that just ended ask Ve something in its last assistant text?"""
    return plain_question(_final(payload))


def _no_question(payload):
    """Does the turn's last text end with the line that says it asked nothing (REASON)? Never raises."""
    try:
        return _final(payload).strip().rpartition("\n")[2].strip() == NO_QUESTION
    except Exception:  # noqa: BLE001 - the hook never fails a turn
        return False


def used_dialog(d, payload):
    """Did this turn call AskUserQuestion (`dialog` of activity.json, or the transcript's tail, back to Ve's prompt)?"""
    if _load(d).get("dialog"):
        return True
    for entry in _tail(payload.get("transcript_path")):
        if not isinstance(entry, dict) or entry.get("isMeta") or entry.get("isSidechain"):
            continue
        if _text(entry) is False:
            return False
        body = entry["message"].get("content") if isinstance(entry.get("message"), dict) else None
        tools = [b.get("name") for b in body if isinstance(b, dict) and b.get("type") == "tool_use"] \
            if isinstance(body, list) else []
        if entry.get("type") == "assistant" and "AskUserQuestion" in tools:
            return True
    return False


def blocks(d, payload):
    """Must this Stop be refused, so that Claude asks with AskUserQuestion (see the module docstring)? Never raises."""
    try:
        if payload.get("hook_event_name") != "Stop" or payload.get("stop_hook_active"):
            return False
        return not os.path.exists(os.path.join(d, "role.json")) and asked(payload) and not used_dialog(d, payload)
    except Exception:  # noqa: BLE001 - a bug here must never keep a turn from ending
        return False


def _carried(d):
    """`asked_at` of started.json: the question the session before an automatic restart ended with, or None."""
    try:
        with open(os.path.join(d, "started.json")) as fh:
            at = json.load(fh).get("asked_at")
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    return at if _is_time(at) else None


def _is_time(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _load(d):
    """The pane's activity.json without the fields that have a wrong type ({} when it is missing or broken)."""
    try:
        with open(os.path.join(d, "activity.json")) as fh:
            doc = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {k: doc[k] for k in ("at", "turn", "first", "wait_at", "ask_at", "blocked", "dialog") if _is_time(doc.get(k))}
    right = {"state": tuple(STATES.values()), "ask": tuple(ASKS.values()) + ("asked",)}
    out.update((k, doc[k]) for k in right if doc.get(k) in right[k])
    if isinstance(doc.get("agents"), list):
        out["agents"] = [a for a in doc["agents"] if isinstance(a, str)]
    return out


def _goes_on(payload):
    """Is this the end of the same turn that a Stop hook kept going (StopFailure: cut by an API error)?"""
    return bool(payload.get("stop_hook_active")) or payload.get("hook_event_name") == "StopFailure"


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
        if doc.get("blocked") and _goes_on(payload):
            if _no_question(payload):
                return None, None
            return "asked", now                   # told to use AskUserQuestion, it did not: the question is still open
        try:
            yes = asked(payload)
        except Exception:  # noqa: BLE001 - the hook only observes: never fails a turn
            yes = False
        return ("asked", now) if yes else (None, None)
    if event in ("start", "prompt", "askdone") or (event == "idle" and doc.get("ask") != "asked"):
        return None, None
    return doc.get("ask"), doc.get("ask_at")


def update(d, event, payload, blocked=False):
    """Record `event`; `blocked`: this Stop was refused, the turn goes on (busy: no restart, no "asked")."""
    path = os.path.join(d, "activity.json")
    fd = os.open(os.path.join(d, "activity.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        doc = _load(d)
        agents = doc.get("agents", []) if event != "start" else []
        aid = payload.get("agent_id")
        if event == "substart" and isinstance(aid, str) and aid not in agents:
            agents = (agents + [aid])[-AGENTS_MAX:]
        elif event == "substop" and aid in agents:
            agents.remove(aid)
        now, state = time.time(), STATES.get(event, doc.get("state"))
        ask, ask_at = (None, None) if blocked else _ask(d, event, doc, payload, now)
        state = "busy" if blocked else state
        first = now if event == "prompt" and not doc.get("turn") else doc.get("first")
        wait_at = now if event == "wait" else doc.get("wait_at") if state == "waiting" else None
        mine = doc.get("blocked")
        if blocked:
            mine = now
        elif event in ("start", "prompt", "askq") or (event == "stop" and (not _goes_on(payload) or _no_question(payload))):
            mine = None
        dialog = now if event == "askq" else None if event in ("start", "prompt", "stop") else doc.get("dialog")
        _write(path, {"state": state, "event": event, "at": now, "agents": agents,
                      "turn": now if event == "prompt" else doc.get("turn"), "first": first, "wait_at": wait_at,
                      "ask": ask, "ask_at": ask_at, **({"blocked": mine} if mine else {}),
                      **({"dialog": dialog} if dialog else {})})
    finally:
        os.close(fd)


def main(argv):
    if len(argv) < 3 or argv[1] not in tuple(STATES) + ("substart", "substop") or not os.path.isdir(argv[2]):
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (OSError, ValueError, RecursionError):
        payload = {}
    payload = payload if isinstance(payload, dict) else {}
    if argv[1] == "start" and payload.get("source") not in (None, "startup", "resume", "clear"):
        return 0                       # compact (inside a running turn) / fork: the turn's state stays as it was
    blocked = argv[1] == "stop" and blocks(argv[2], payload)
    try:
        update(argv[2], argv[1], payload, blocked)
    except Exception:  # noqa: BLE001 - the hook never fails a turn
        pass
    if blocked:
        try:
            os.write(1, json.dumps({"decision": "block", "reason": REASON}).encode() + b"\n")
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
