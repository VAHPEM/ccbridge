# -*- coding: utf-8 -*-
"""Claude Code hook of a Terminal-tab Claude pane (1-7): records whether its session is idle, for `termrestart`.

Run as a plain script (`python3 -I termhook.py EVENT PANE_DIR`, from `termlaunch.hooks()`; `termsess.start` fills in the
dir. No env var carries it: a Bash child or worker job never learns it, review F02). Of ccbridge it loads only
`termask.py`, by its path. It writes `PANE_DIR/activity.json` under the flock `activity.lock`:
{"state": "busy"|"idle"|"waiting", "event", "at", "agents": [subagent ids running], "turn": the last prompt's
time, "first": the session's first prompt's time, "wait_at": when a `wait` came that nothing ended yet (`termidle`)}.
EVENT: `start` (SessionStart startup / resume / clear: idle, no agent; a `compact` one is ignored: an auto-compact
runs inside a turn that goes on, review F01) | `prompt` (UserPromptSubmit: busy) | `stop` (Stop / StopFailure: the
turn ended) | `idle` (Notification `idle_prompt`, ~60 s after Claude finished: a turn Ve ended with Esc, which runs no
Stop, or Esc on a permission dialog, review round 3 F04) | `wait` (Notification `permission_prompt` / `elicitation_*` /
`agent_needs_input`: a prompt waits for Ve) | `substart` / `substop` (the subagent's `agent_id` added / removed).
StopFailure (an API error cut the turn) keeps `failed` (when), `failed_error` (cut to ERR_MAX) until the next start /
prompt / Stop (`termidle.stuck`).
Waiting for Ve (`ask`, with `ask_at`: the board's marker and macOS notification, `termwait`): `askq` (PreToolUse
AskUserQuestion: "question", waiting) / `askdone` (its PostToolUse: answered, busy again) | `perm` (Notification
`permission_prompt`: "permission") | `elicit` (`elicitation_dialog` / `elicitation_url_dialog`: "elicitation") |
`stop`: "asked" when the turn's last assistant text asks Ve something in plain text or ends with an open list of things
waiting for Ve (`asked`, `plain_question`, `wait_list`: only that message, read from the end of `transcript_path`,
bounded; only the boolean is kept, never text), else none. A turn that simply ended waits for nothing. A `perm` while
a question is open is that dialog's own notification: it stays the same question. `prompt` / `start` clear it, `idle`
keeps only "asked" (Esc on a dialog); a key that answers a permission / input dialog, or a sent line (input.json),
clears it on the reader's side (`termwait`). An automatic restart carries "asked" over (started.json `asked_at`).
A question in plain text may not end a turn (`blocks`): the Stop hook prints `{"decision": "block", "reason": REASON}`,
(its only output; also open work with no watch, `termasleep`, and the next plan, `termnext`), Claude asks again with AskUserQuestion, the pane
stays busy. Never twice in a row (`stop_hook_active`), after AskUserQuestion in the turn, for StopFailure, nor in the Overview pane (started.json "pane"
"ov": never asks, no "asked"). A Eureka pane (role.json) has no such tool: EUREKA_REASON sends it to `req ask`, its next
Stop is judged by its text alone. `blocked`: when this hook refused a Stop of the current turn, until the next prompt or
AskUserQuestion. A repo pane's next Stop marks it "asked" whatever the text says (the choice may be restated), unless
the last line is NO_QUESTION, which REASON asks for when Claude was not asking. `wait_list` (kept as long as `blocked`): the
refused message listed things waiting for Ve: NO_QUESTION then clears nothing, nor when its own message has such a list.
`sid`: the session id of the last `start` (a UUID; `watch_cursor`: /clear is new). `dialog`: when this turn last opened
AskUserQuestion, until its end. A wrong-shaped activity.json counts as far as it is right. Never fails (exit 0).
`typed` is the PTY host's side (`ptyhost`): what Ve types goes to `input.json` {"at", "draft", "sent", "esc", "digit"} (the last three: when
a plain Enter, a bare Esc / Ctrl-C, a lone digit came last); "draft": something typed is not yet sent (`_draft`): never restarted over (F04)."""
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
_SID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")   # a session id
REASON = ("Your turn ends with a question, a choice or a list for Ve in plain text: Ve gets no notification for it. "
          "First do yourself every listed step that runs on this Mac, costs nothing and can be undone. Then ask Ve with "
          "the AskUserQuestion tool only what only Ve can decide or do (pushing, money, deleting outside the repo, a "
          "choice of goal), your recommended option first, and end the turn. A message that lists things waiting for Ve "
          "stays marked: the line below does not clear it, the pane shows Ve as waiting until Ve's next prompt, so ask "
          "what is left with AskUserQuestion. Only if your message asks Ve nothing and "
          "lists nothing waiting for Ve, end the turn with exactly this last line: " + NO_QUESTION)
EUREKA_REASON = (
    "Your turn ends with a question, a choice or a list waiting for someone. You never ask Ve: your orchestrator (the "
    "Factory pane that owns the REQ) decides and answers. Decide yourself what you can. For the rest, if not asked yet, "
    "run `ccbridge req ask REQ --question \"...\"` (what is needed, the options, your recommendation, the default). Then "
    "end the turn with one plain status line that asks nobody anything.")
# The title of a list of things waiting for Ve, whole and in lower case (`termask._units`): what may stand before and
# after the phrase is listed, so "done while waiting for Ve:" or "nothing waits for Ve:" is none
_VE = r"(?:ve|bạn|anh|chị)"
_DO_VI = (r"(?: (?:tự|làm|quyết(?: định)?|duyệt|chọn|chốt|xác nhận|trả lời|cho ý kiến|cung cấp|gửi|xem|giúp|hỗ trợ|xử lý"
          r"|và|hoặc|hay))")
_YOU = (r"(?:(?:ve|you)(?!')|(?:ve's|your) (?:input|decisions?|answers?|approval|action|call|choice|confirmation|ok"
        r"|go-ahead|review|help))")
_DO = (r"(?: to)?(?: (?:do|decide|approve|review|confirm|pick|choose|answer|check|run|send|provide|act|on|and|or))")
WAIT_TITLE = (
    r"\W*(?:\d{1,2}[.)] \W*)?(?:"
    r"(?:(?:các|những|mấy|vài|hai|ba|[1-9]\d?|phần|còn|lại|việc|mục|thứ|điều|bước|danh sách|đang|vẫn|hiện) ){0,6}"
    rf"(?:(?:chờ|đợi|cần|nhờ) (?:phía |bên )?{_VE}|{_VE} (?:cần|phải){_DO_VI}|(?:đến )?lượt (?:của )?{_VE}"
    rf"|(?:(?<=việc )|(?<=phần )|(?<=còn lại ))(?:cho|của|dành cho) {_VE}){_DO_VI}{{0,4}}"
    r"|(?:(?:still|now|currently|things?|items?|steps?|tasks?|work|actions?|what|what's|is|are|that|the|all|open|left"
    r"|remaining|only|i|i'm|we|am|next|these|those|some|a few|few|several|one|two|three|four|five|[1-9]\d?) ){0,6}"
    rf"(?:(?:(?:waiting|pending|blocked|waits?|wait) (?:for|on)|awaiting) {_YOU}|(?:needs?|needed)(?: from)? {_YOU}"
    rf"|(?:(?<=things )|(?<=items )|(?<=steps )|(?<=tasks )|(?<=actions )|(?<=left )|(?<=remaining ))"
    rf"for {_YOU}|for (?:ve|you) to do|to[ -]?do for (?:ve|you)"
    rf"|(?<![\w ])for ve(?=\W*$)|(?:ve|you) (?:needs?|has|have) to(?={_DO}|:)|(?:it's )?(?:your|ve's) turn)(?:{_DO}{{1,4}}| to)?"
    r")(?: now| today| hôm nay| khi rảnh)?"
    r"(?:(?: \(|,| [—–-] )(?!\W*(?:none|nothing|không có|không còn)(?: gì)?\W*$)(?!.*\b(?:done|no longer|meanwhile|xong"
    r"|trong lúc|resolved|closed|answered|cleared|fixed|merged|đã|hết|rồi)\b)[^:]{0,60})?")
WAIT_HEAD = re.compile(WAIT_TITLE + r"[\s:)*_👇⬇↓\ufe0f]*$")
WAIT_INLINE = re.compile(WAIT_TITLE + r"\W*:\W*1[.)] .+\W2[.)] ")       # "waiting for ve: (1) ..., (2) ..."
CLOSED_ITEM = re.compile(r"\W*(?:n/?a|(?:all )?done|xong(?: hết| rồi)?|đã xong(?: hết)?|hết rồi)\W*$")
# a short line that may follow a wait list the message ends with: a report / file path (inline code is "§"), a sign-off
TRAILER = re.compile(r"\W*(?:(?:báo cáo|report|chi tiết|details?|kết quả|results?|logs?|files?|output|đường dẫn|paths?|xem"
                     r"|see)[^.?!:\n]{0,24}:[ §]*\S{0,200}|[\w.~§-]*/[\w./~§-]+|(?:thanks|thank you|cảm ơn|cheers)\W*)$")
WAIT_SCAN = 40000                      # characters of a message's end searched for a wait list (`termask`: 8000)
_memo = [None, None]                   # ((text, rules), its `_wait_tail`): one message, looked at up to four times
AGENTS_MAX, ERR_MAX = 64, 160
_loaded = {}                           # modules beside this one (termask, termasleep), once loaded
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
    """An assistant line's text ("" if tool use only); False: a user prompt, no tool result (turn start); else None."""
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


def _rules(name="termask"):
    """The module `name`, loaded by its path (`-I`) only when a turn ends, or None when it cannot be loaded."""
    if name not in _loaded:
        try:
            spec = importlib.util.spec_from_file_location("ccbridge_" + name, os.path.abspath(f"{__file__}/../{name}.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception:  # noqa: BLE001 - a checkout half updated must not fail a turn's end
            return None
        _loaded[name] = mod
    return _loaded[name]


def plain_question(text):
    """Does the end of `text` ask Ve something (`termask`)? False when the rules cannot be loaded."""
    rules = _rules()
    return rules.plain_question(text) if rules else False


def wait_list(text, end=False):
    """Has `text` an open list of things waiting for Ve (`_wait_tail`)? `end`: one the message ends with: after it only
    short trailers (TRAILER, the NO_QUESTION line) and at most one other short paragraph. Never raises."""
    try:
        rules = _rules()
        if _memo[0] != (text, rules):
            _memo[:] = [None, _wait_tail(rules, text)]
            _memo[0] = (text, rules)
        tail = _memo[1]
    except Exception:  # noqa: BLE001 - the hook never fails a turn
        return False
    if tail is None or not end:
        return tail is not None
    rest = [u for u in tail if u[2].strip() != NO_QUESTION.lower() and not (len(u[2]) < 240 and TRAILER.match(u[2]))]
    return len(rest) < 2 and all(not u[1] and len(u[2]) < 300 for u in rest)


def _wait_tail(rules, text):
    """The units (`termask._units`, the last WAIT_SCAN characters) after the last list of `text` with a title
    (WAIT_HEAD), then open items, a table or a block; None when there is none. One paragraph may stand between a title
    with a colon (or a markdown heading) and its items."""
    units, found, k = rules._units(text, WAIT_SCAN), None, 0
    for i, (_, item, body, indent, block) in enumerate(units):
        if i < k:                                       # an item of the list just found
            continue
        title, start = rules.SENTENCE.split(body)[-1], None
        if WAIT_INLINE.match(body) or block and WAIT_HEAD.match(title):
            found = i + 1
            continue
        below, colon = units[i + 1:i + 3], title.rstrip(" )*_").endswith(":")
        if not below or not WAIT_HEAD.match(title) or any(rx.match(below[0][2]) for rx in (rules.NONE_ITEM, CLOSED_ITEM)) \
                or rules.NOTHING.search(below[0][2]):
            continue
        if below[0][1]:
            if not item or colon or below[0][3] > indent or body[:1].isdigit() and not below[0][2][:1].isdigit():
                start = i + 1
        elif colon and not item and len(below) > 1 and below[1][1]:
            start = i + 2
        if start:
            k = start + 1
            while k < len(units) and (units[k][1] or units[k][3] > units[start][3]):
                k += 1
            found = k
    return None if found is None else units[found:]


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
        if t or t is False:                       # False: Ve's prompt, the turn began there
            return t or ""
    return ""


def asked(payload):
    """Did the turn that just ended ask Ve something in its last text, or end with a list of things waiting for Ve?"""
    text = _final(payload)
    return plain_question(text) or wait_list(text, end=True)


def _no_question(payload):
    """Does the turn's last text end with the line that says it asked nothing (REASON)? Never raises."""
    try:
        return _final(payload).strip().rpartition("\n")[2].strip() == NO_QUESTION
    except Exception:  # noqa: BLE001 - the hook never fails a turn
        return False


def _cleared(doc, payload):
    """Does NO_QUESTION take back the block (`doc`: activity.json)? Not if that message or this one has a list."""
    return not doc.get("wait_list") and _no_question(payload) and not wait_list(_final(payload))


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
    """The reason to refuse this Stop with (the turn asks in plain text: see the module docstring), or False. Never raises."""
    try:
        return (payload.get("hook_event_name") == "Stop" and not payload.get("stop_hook_active")
                and _started(d).get("pane") != "ov" and asked(payload)
                and (EUREKA_REASON if _eureka(d) else not used_dialog(d, payload) and REASON))
    except Exception:  # noqa: BLE001 - a bug here must never keep a turn from ending
        return False


def _eureka(d):                                    # role.json: written by `termsess.start` for a Eureka pane only
    return os.path.exists(os.path.join(d, "role.json"))


def _started(d):
    """started.json (`termsess.start`: pane id, `asked_at` the session before an automatic restart ended with) or {}."""
    try:
        with open(os.path.join(d, "started.json")) as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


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
    out = {k: doc[k] for k in ("at", "turn", "first", "wait_at", "ask_at", "blocked", "dialog", "failed")
           if _is_time(doc.get(k))}
    out.update((k, doc[k][:ERR_MAX]) for k in ("failed_error",) if "failed" in out and isinstance(doc.get(k), str))
    right = {"state": tuple(STATES.values()), "ask": tuple(ASKS.values()) + ("asked",)}
    out.update((k, doc[k]) for k in right if doc.get(k) in right[k])
    out.update((k, True) for k in ("wait_list",) if doc.get(k) is True)
    out.update((k, doc[k]) for k in ("sid",) if isinstance(doc.get(k), str) and _SID.fullmatch(doc[k]))
    if isinstance(doc.get("agents"), list):
        out["agents"] = [a for a in doc["agents"] if isinstance(a, str)]
    return out


def _goes_on(payload):
    """Is this the end of the same turn that a Stop hook kept going (StopFailure: cut by an API error)?"""
    return bool(payload.get("stop_hook_active")) or payload.get("hook_event_name") == "StopFailure"


def _failed(event, doc, payload, now):
    """{"failed", "failed_error"?} after `event`: a StopFailure sets it, start / prompt / Stop clear it."""
    if event == "stop" and payload.get("hook_event_name") == "StopFailure":
        err = " ".join(v for v in (payload.get("error"), payload.get("error_details")) if isinstance(v, str))
        err = re.sub(r"[\x00-\x1f\x7f]+", " ", err).strip()[:ERR_MAX]
        return {"failed": now, **({"failed_error": err} if err else {})}
    return {} if event in ("start", "prompt", "stop") else {k: doc[k] for k in ("failed", "failed_error") if k in doc}


def _ask(d, event, doc, payload, now):
    """(ask, ask_at) after `event` (see the module docstring)."""
    if event == "perm" and doc.get("ask") == "question":
        return doc["ask"], doc.get("ask_at")      # the open question's own notification: one dialog, one episode
    if event in ASKS:
        return ASKS[event], now
    if event == "start" and not doc and payload.get("source") != "clear":
        at = _started(d).get("asked_at")
        return ("asked", at) if _is_time(at) and at else (None, None)
    if event == "stop":
        if doc.get("blocked") and _goes_on(payload) and not _eureka(d):
            if _cleared(doc, payload):
                return None, None
            return "asked", now                   # told to use AskUserQuestion, it did not: the question is still open
        try:
            yes = _started(d).get("pane") != "ov" and asked(payload)   # the Overview never asks: facts only
        except Exception:  # noqa: BLE001 - the hook only observes: never fails a turn
            yes = False
        return ("asked", now) if yes else (None, None)
    if event in ("start", "prompt", "askdone") or (event == "idle" and doc.get("ask") != "asked"):
        return None, None
    return doc.get("ask"), doc.get("ask_at")


def update(d, event, payload, blocked=False):
    """Record `event`; `blocked`: this Stop was refused, the turn goes on (busy: no restart, no "asked")."""
    path = os.path.join(d, "activity.json")
    waits = blocked and wait_list(_final(payload))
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
        mine = now if blocked else doc.get("blocked")
        waits = waits if blocked else doc.get("wait_list")
        ends = not blocked and (event in ("start", "prompt", "askq") or (event == "stop" and (not _goes_on(payload) or _cleared(doc, payload))))
        mine = None if ends else mine
        sid = payload.get("session_id") if event == "start" else doc.get("sid")     # the conversation (watch cursor)
        dialog = now if event == "askq" else None if event in ("start", "prompt", "stop") else doc.get("dialog")
        _write(path, {"state": state, "event": event, "at": now, "agents": agents,
                      "turn": now if event == "prompt" else doc.get("turn"), "first": first, "wait_at": wait_at,
                      "ask": ask, "ask_at": ask_at, **({"blocked": mine} if mine else {}),
                      **({"wait_list": True} if mine and waits else {}), **({"dialog": dialog} if dialog else {}),
                      **({"sid": sid} if isinstance(sid, str) and _SID.fullmatch(sid) else {}), **_failed(event, doc, payload, now)})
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
    look = lambda name, ask: getattr(_rules(name), ask, lambda *a: "")(argv[2], payload)  # noqa: E731
    unwatched = argv[1] == "stop" and (look("termasleep", "unwatched") or not blocked and look("termnext", "pushed"))
    try:                               # refused for the watch alone: busy again; a question in it stays open (`blocked`)
        held = bool(blocked or unwatched and asked(payload))
        update(argv[2], "askdone" if unwatched and not held else argv[1], payload, held)
    except Exception:  # noqa: BLE001 - the hook never fails a turn
        pass
    if blocked or unwatched:
        try:
            os.write(1, json.dumps({"decision": "block", "reason": "\n\n".join(r for r in (blocked, unwatched) if r)}).encode() + b"\n")
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
