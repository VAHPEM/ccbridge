# -*- coding: utf-8 -*-
"""A tool call that Claude Code refused in a Terminal-tab Claude pane (auto mode, a deny rule, a hook) becomes an item of Home's "Needs you"
(docs/ARCHITECTURE.md "A refused call of a pane", with what was measured). ccbridge never types, and never acts on the refused text: it shows it.

**The hook's side** (`python3 -I termrefused.py EVENT PANE_DIR`, from `hooks`; a script of its own, so that a call costs none of `termhook`'s
parsing). EVENT: `denied` (PermissionDenied: auto mode, at once, with its reason) | `batch` (PostToolBatch: the only event after a refusal by a
deny rule or a hook, when all calls of the message are over; a refusal is known by its text) | `ran` (PostToolUse: a call succeeded). The shell in
front starts Python for a batch only when it holds one of WORDS, and for a success only while something is recorded. It writes
`PANE_DIR/refused.json` under the flock `refused.lock`: {"items": [{"id" (digest of the tool and its call: the same call again is the same item),
"tool", "call" (masked, cut), "kind" ("auto" | "rule" | "hook"), "reason", "first", "last", "count", "seen": [tool_use_ids counted], "pending":
[those whose batch is not over: it tells of them once more], "done": cleared or dismissed, kept only until then}]}. No item: no file. Never fails.
An item ends when the very same call (`_what`) succeeds in that pane, or when Ve dismisses it.

**The board's side**: `needs` (`boardfacts.needs_you`), `web` (`POST /api/term/refused` {"repo", "pane", "id"}: dismissed). The pane can write its
own dir: what is read here is checked and only shown. Standard library only; nothing of ccbridge at the top."""
import fcntl
import hashlib
import json
import os
import re
import shlex
import sys
import time

NAME = "refused.json"
ITEMS_MAX, IDS_MAX = 20, 16
CALL_MAX, REASON_MAX = 300, 300         # characters shown
SCAN = 20000                            # characters of a call or reason that are looked at
TAIL = 512 * 1024                       # bytes of the transcript's end in which a call's result is looked up
LATE = 3600.0                           # s after which a cleared item no longer waits for its batch
WORDS = ("has been denied", "was denied by the", "denied by your permission settings", " hook error: ")     # one is in each refusal's text
KINDS = {"auto": "auto mode", "rule": "a permission rule", "hook": "a hook"}
DO = {"auto": "Open the pane and tell it that it may run this, or what to do instead",
      "rule": "Open the pane and tell it what to do instead; the rule stays until you change it",
      "hook": "Open the pane and tell it what to do instead; the hook goes on refusing this"}
FILES = ("file_path", "notebook_path")
_AUTO = re.compile(r"Permission for this action (?:was denied by the Claude Code auto mode|has been denied)[^\n]*?Reason: (.*)", re.S)
_ADVICE = re.compile(r"\.? If you have other tasks that don't depend on this action.*", re.S)
_RULE = re.compile(r"(?:Permission to use .+ has been denied|File is in a directory that is denied by your permission settings)\b(.*)", re.S)
_AGENT = re.compile(r"[^\n]{0,300}?' has been denied by permission rule ('[^\n]*)")       # a rule on an agent type: `Agent(Explore)`; its transcript entry has no toolDenialKind
_HOOK = re.compile(r"PreToolUse:\S+ hook error: (.*)", re.S)
_ID = re.compile(r"[0-9a-f]{16}")

# --- secrets --------------------------------------------------------------------------------------------------------------
_NAMED = (r"[\w.-]{0,40}(?:token|secret|passw(?:or)?d|passphrase|passcode|pass(?![a-z])|pwd|(?<![a-z0-9])pw(?![a-z0-9])|credentials?|auth"
          r"|(?:api|access|private|encryption|signing|master|shared|account)key|[-_]key(?![a-z]))")
# quoted (also inside a quoted text: \"...\"), with what is escaped in it, or up to the next blank or quote; a quote that never closes: to the end
_VALUE = (r"""(?:\\"(?:[^"]|(?<=\\\\\\)")*?(?:(?<!\\\\)\\"|\Z)|\\'[^']*(?:'|\Z)|"(?:\\[\s\S]|[^"\\])*\\?(?:"|\Z)"""
          r"""|'(?:\\[\s\S]|[^'\\]|'\\'')*\\?(?:'|\Z)|(?:\\ |[^\s"'])+)""")


def _run(m):
    """A long run with `/`: a base64 key changes between small, capital and digit all the time, a path seldom (a capital before a small one: a word)."""
    n = len(re.findall(r"(?<=[a-z])[A-Z0-9]|(?<=[A-Z])[0-9]|(?<=[0-9])[A-Za-z]", m[0]))
    return "[hidden]" if n * 6 >= len(m[0]) else m[0]


MASKS = ((re.compile(r"-----BEGIN [^-]*-----.*?(?:-----END [^-]*-----|\Z)", re.S), "[hidden]"),
         (re.compile(r"(?i)\b((?:proxy-)?authorization\s*[:=]\s*)(?:(?:bearer|basic|token|digest)\s+)?[^\s\"']+"), r"\1[hidden]"),
         (re.compile(r"(?i)\b(bearer\s+)[\w.~+/=-]{8,}"), r"\1[hidden]"),
         (re.compile(rf"(?i)(\b{_NAMED}[\w-]{{0,40}}\\?[\"']?\s*[:=]\s*){_VALUE}"), r"\1[hidden]"),
         (re.compile(rf"(?i)(--?{_NAMED}[\w-]{{0,40}}\s+){_VALUE}"), r"\1[hidden]"),
         (re.compile(rf"(?i)((?<![\w/.-])(?=[\w-]{{0,80}}[_.])[\w.-]{{0,120}}?{_NAMED}[\w-]{{0,40}}[ \t]+)(?![-&|;<>]){_VALUE}"), r"\1[hidden]"),   # aws configure set a_secret X; no path's end, nor the next line
         (re.compile(rf"(?i)(\b(?:put|set)[ \t]+[\w./:-]{{0,200}}?{_NAMED}[\w-]{{0,40}}[ \t]+)(?![-&|;<>]){_VALUE}"), r"\1[hidden]"),       # consul kv put app/db_password X
         (re.compile(rf"(\b(?:mysql|mariadb)[\s\S]{{0,300}}?[\s\"']-p){_VALUE}"), r"\1[hidden]"),
         (re.compile(rf"(\blogin\b[^;|&]{{0,300}}?\s-p[\s=]*){_VALUE}"), r"\1[hidden]"),                                # docker login -p X
         (re.compile(rf"(\bsshpass\s+-p\s*){_VALUE}"), r"\1[hidden]"),
         (re.compile(r"((?:^|\s)(?:-u|--user|--proxy-user)[\s=]*[\"']?[^\s:\"']+:)[^\s\"']+"), r"\1[hidden]"),
         (re.compile(r"(://[^/\s:@]*:)[^/\s@]+@"), r"\1[hidden]@"),
         (re.compile(r"\b(?:sk-|gh[pousr]_|github_pat_|glpat-|xox[a-z]-|AKIA|ASIA|AIza|hf_|npm_|eyJ)[\w.-]{12,}"), "[hidden]"),
         (re.compile(r"[\w+/=]{32,}"), _run),
         (re.compile(r"(?<![\w+=])(?=[\w+=]*\d)(?=[\w+=]*[A-Za-z])[\w+=]{32,}"), "[hidden]"))       # a long run of letters and digits: a key, a digest


def masked(text, most):
    """`text` on one line, what looks like a secret hidden, then cut to `most` characters. Masked first: a cut would leave a half that nothing knows."""
    text = str(text)[:SCAN]
    for rx, new in MASKS:
        text = rx.sub(new, text)
    text = " ".join("".join(c if c.isprintable() or c.isspace() else "?" for c in text).split())
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


# --- what was refused -----------------------------------------------------------------------------------------------------
def _what(data):
    """What a call does, of its `tool_input`: the command, the file, else the whole input. The same words: the same call."""
    data = data if isinstance(data, dict) else {}
    for k in ("command",) + FILES:
        if isinstance(data.get(k), str) and data[k].strip():
            return data[k].strip()
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def key(tool, data):
    return hashlib.sha256(f"{tool}\0{_what(data)}".encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _text(answer):
    if isinstance(answer, list):
        answer = "\n".join(b["text"] for b in answer if isinstance(b, dict) and isinstance(b.get("text"), str))
    return answer.replace("<tool_use_error>", "").replace("</tool_use_error>", "").strip() if isinstance(answer, str) else ""


def refusal(answer, tool=None):
    """(kind, reason) when the `tool_response` of a batch says that the call was refused, else None. The whole text: a rule's words follow the command."""
    text = _text(answer)
    for kind, rx in (("auto", _AUTO), ("hook", _HOOK), ("rule", _RULE)) + ((("rule", _AGENT),) if tool in ("Agent", "Task") else ()):
        m = rx.match(text)
        if m:
            return kind, _ADVICE.sub("", m[1]).strip(" .:\n")
    return None


def _succeeded(path, uid):
    """Does the transcript certainly say that the call `uid` ran? A command can print the very words of a refusal."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - TAIL))
            rows = fh.read(TAIL).split(b"\n")
    except (OSError, TypeError, ValueError):
        return False
    for row in reversed(rows):
        if uid.encode("utf-8", "replace") not in row or b"tool_result" not in row:
            continue
        try:
            entry = json.loads(row)
            body = entry["message"]["content"]
            hit = [b for b in body if b.get("type") == "tool_result" and b.get("tool_use_id") == uid]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        if hit:
            return not hit[0].get("is_error") and "toolDenialKind" not in entry
    return False


# --- the file -------------------------------------------------------------------------------------------------------------
def _is_time(x):
    return type(x) in (int, float) and 0 < x < 4e9          # not NaN, inf or absurd: the pane's own file


def load(d):
    """The items of pane dir `d` that have their right shape."""
    try:
        with open(os.path.join(d, NAME), encoding="utf-8") as fh:
            doc = json.loads(fh.read(1024 * 1024))
    except (OSError, ValueError, RecursionError):
        return []
    items = doc.get("items") if isinstance(doc, dict) else None
    return [i for i in items if isinstance(i, dict) and all(isinstance(i.get(k), str) for k in ("id", "tool", "call", "kind", "reason"))
            and _ID.fullmatch(i["id"]) and i["kind"] in KINDS and _is_time(i.get("first")) and _is_time(i.get("last"))
            and type(i.get("count")) is int and i["count"] > 0 and all(
                isinstance(i.get(k), list) and all(isinstance(x, str) for x in i[k]) for k in ("seen", "pending"))] if isinstance(items, list) else []


def _change(d, change):
    """`change(items)` -> the new items, under the lock; the file is written when they differ and removed when none is left. -> they differ."""
    fd = os.open(os.path.join(d, "refused.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        path, was = os.path.join(d, NAME), load(d)
        new, now = change([dict(i) for i in was]), time.time()
        new = [i for i in new if not i.get("done") or i["pending"] and now - i["last"] < LATE]
        new = sorted(new, key=lambda i: (not i.get("done"), i["last"]))[-ITEMS_MAX:]
        if not new:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        elif new != was:
            tmp = f"{path}.tmp{os.getpid()}"
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", errors="replace") as fh:
                json.dump({"items": new}, fh)
            os.replace(tmp, path)
        return new != was
    finally:
        os.close(fd)


def _add(items, tool, data, uid, kind, reason, pending):
    """Count one refusal. `pending`: its batch is still to come and names it again."""
    iid = key(tool, data)
    old = next((i for i in items if i["id"] == iid), None)
    if old and uid in old["seen"]:
        old["pending"] = old["pending"] if pending else [u for u in old["pending"] if u != uid]
        return
    now, fresh = time.time(), old is None or old.get("done")
    new = {"id": iid, "tool": masked(tool, 80), "call": masked(_what(data), CALL_MAX), "kind": kind, "reason": masked(reason, REASON_MAX),
           "first": now if fresh else old["first"], "last": now, "count": 1 if fresh else old["count"] + 1,
           "seen": ((old["seen"] if old else []) + [uid])[-IDS_MAX:],
           "pending": ((old["pending"] if old else []) + ([uid] if pending else []))[-IDS_MAX:]}
    items[:] = [i for i in items if i["id"] != iid] + [new]


def _clear(items, iid):
    for i in items:
        if i["id"] == iid:
            i["done"] = True
    return items


# --- the hook -------------------------------------------------------------------------------------------------------------
def note(d, event, payload):
    """Record what `event` says (module docstring). A question that the queue took is refused by ccbridge itself: no item."""
    if event == "ran":
        iid = key(payload.get("tool_name"), payload.get("tool_input"))
        return any(i["id"] == iid and not i.get("done") for i in load(d)) and _change(d, lambda items: _clear(items, iid))
    calls = [payload] if event == "denied" else payload.get("tool_calls")
    found = []
    for c in calls if isinstance(calls, list) else []:
        tool, uid = (c.get("tool_name"), c.get("tool_use_id")) if isinstance(c, dict) else (None, None)
        if not isinstance(tool, str) or not isinstance(uid, str) or tool == "AskUserQuestion":
            continue
        got = ("auto", _text(c.get("reason"))) if event == "denied" else refusal(c.get("tool_response"), tool)
        if got and not (event == "batch" and _succeeded(payload.get("transcript_path"), uid)):
            found.append((tool, c.get("tool_input"), uid) + got)
    if not found:
        return False

    def change(items):
        for tool, data, uid, kind, reason in found:
            _add(items, tool, data, uid, kind, reason, event == "denied")
        return items
    return _change(d, change)


def hooks(out, python, slot):
    """`out` (`termlaunch.hooks`) with this module's own: every tool, each command ends with the pane's dir."""
    run = f"{shlex.quote(python)} -I {shlex.quote(os.path.abspath(__file__))}"
    some = "|".join(f'*"{w}"*' for w in WORDS)
    for event, command in (("PermissionDenied", f"{run} denied {slot}"), ("PostToolUse", f"[ ! -e {slot}/{NAME} ] || {run} ran {slot}"),
                           ("PostToolBatch", f"x=$(cat); case $x in {some}) ;; *) exit 0;; esac; printf %s \"$x\" | {run} batch {slot}")):
        out.setdefault(event, []).append({"hooks": [{"type": "command", "timeout": 10, "command": command}]})
    return out


# --- the board ------------------------------------------------------------------------------------------------------------
def needs(person, now=None):
    """The items of the live Claude panes for Home's "Needs you" (`boardfacts.needs_you` has the fields), when this home is `person`'s."""
    from . import accountlimit, boardpeople, config, eureka_ids, termpoll, termsess, termwait, webask
    out = []
    if not (config.home() / "term").is_dir() or not boardpeople.is_here(person):
        return out
    for e in sorted(os.scandir(termsess.term_dir()), key=lambda e: e.name):
        items = [i for i in load(e.path) if not i.get("done")]
        rec = termwait._json(os.path.join(e.path, "started.json")) if items else {}
        k, repo, pane = rec.get("key"), rec.get("repo"), rec.get("pane")
        if not (isinstance(k, str) and isinstance(repo, str) and (type(pane) is int and 1 <= pane <= termsess.EUREKA_PANE or eureka_ids.is_owned(pane))
                and accountlimit._mine(pane) and termwait.alive(termsess.read_state(e.path))):
            continue
        own, name = type(pane) is int and pane < termsess.EUREKA_PANE, os.path.basename(repo.rstrip("/"))
        title = termpoll.pane_name(repo, pane, person).get("name") or f"{name} · " + (f"pane {pane}" if own else "Eureka")
        for i in items:
            many = f" {i['count']} times, last at {time.strftime('%H:%M', time.localtime(i['last']))}" if i["count"] > 1 else ""
            why = webask.shown(i["reason"][:REASON_MAX]) or "no reason given"
            out.append({"id": f"{k}/{pane}:refused:{i['id']}:{i['first']:.3f}", "kind": "pane",
                        "title": f"{title}: {KINDS[i['kind']]} refused a {webask.shown(i['tool'][:80])} call",
                        "why": f"{name}: refused{many} ({why}). {DO[i['kind']]}", "since": round(i["first"]),
                        "link": f"#/terminal/{k}/{pane}" if own else f"#/eureka/{k}", "action": "Open the pane", "command": None, "plan": None,
                        "ask": None, "refused": webask.shown(i["call"][:CALL_MAX]), "dismiss": {"repo": k, "pane": pane, "id": i["id"]}})
    return sorted(out, key=lambda x: x["since"])


def dismiss(repo_key, pane, iid):
    """Ve has seen the item: it goes; the same call refused again is a new one. -> was it there?"""
    from . import termsess
    d = str(termsess.pane_path(repo_key, pane))
    return any(i["id"] == iid for i in load(d)) and _change(d, lambda items: _clear(items, iid))


def web(h, doc, path):
    """POST /api/term/refused {"repo", "pane", "id"}; `path`: the repository of that key, None: unknown."""
    from . import accountlimit, eureka_ids, webterm
    pane, iid = doc.get("pane"), doc.get("id")
    pane = pane if eureka_ids.is_owned(pane) else webterm.pane_of(pane)
    if path is None:
        webterm.send_json(h, 404, {"error": "unknown repo"})
    elif not pane or not accountlimit._mine(pane) or not isinstance(iid, str) or not _ID.fullmatch(iid):
        webterm.send_json(h, 400, {"error": "repo, pane (1..7) and id required"})
    else:
        try:
            webterm.send_json(h, 200, {"dismissed": dismiss(doc["repo"], pane, iid)})       # False: it was gone already
        except OSError as e:
            webterm.send_json(h, 500, {"error": f"not dismissed: {type(e).__name__}"})
    return True


def main(argv):
    if len(argv) == 3 and argv[1] in ("denied", "batch", "ran") and os.path.isdir(argv[2]):
        try:
            payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
            if isinstance(payload, dict):
                note(argv[2], argv[1], payload)
        except Exception:  # noqa: BLE001 - the hook only observes: it never fails a turn
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
