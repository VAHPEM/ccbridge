# -*- coding: utf-8 -*-
"""The queue of questions for Ve on disk, and what `termhook` does with it (docs/ARCHITECTURE.md "Questions during a run").

Standard library only, nothing of ccbridge: `termhook` loads this file by its path (`-I`); `askq` imports it. Under
`<home>/askq/`: `Q<n>.json` one question (written whole: temporary file, fsync, rename) | `counter.json` {"last"} the last
number given | `pane-<pane dir's name>.json` {"count": dialog questions since `made`, "made", "phase": the last one known,
"new_at": when `ask new` last stored one} | `why-<...>.json` {"at", "why"}: why a dialog opened though the queue is on |
`phase.json` (`askq_phase`): the plans and goals the hook tells the phase from. All but the last two are changed under the
flock `queue.lock`.

**The refusal** (`refuse`, PreToolUse AskUserQuestion): one limit, `LIMIT_S`, covers phase, lock and write; Claude Code
gives the hook 10 s and opens the dialog when it takes longer. Every question of the card is on disk before the refusal is
printed. Whatever fails before that removes them again, and the dialog opens as if there were no queue. A hook killed
between the two leaves both: PostToolUse of the same call (`opened`) then withdraws the entries.
**The phase** (`phase`): "goal" (an own drafting goal brief: dialog, no cap), "upfront" (dialog up to the `CAP`th
question) or "running" (queue)."""
import contextlib
import fcntl
import json
import os
import re
import time

LIMIT_S = 3.0
CAP = 12                               # questions, not cards
GOAL, UPFRONT, RUNNING = "goal", "upfront", "running"
OPEN, ANSWERED, TAKEN, WITHDRAWN = "open", "answered", "taken", "withdrawn"
QID = re.compile(r"Q[1-9]\d{0,8}")
RECOMMENDED = "(recommended)"
TEXT_MAX, LABEL_MAX, OPTIONS_MAX = 8000, 2000, 4
MARK = "This question did not open: ccbridge put it into Ve's queue"       # `used_dialog` knows a refused call by it
DENY = (MARK + " as %s. Do not ask it again. For each id run `ccbridge ask note <id> --parks \"<what waits for the answer>\" "
        "[--task T]` now. Go on with everything that does not need this answer; park only what does. Never assume an "
        "answer: a stop condition stays closed until Ve answers.%s")
QUEUE_REASON = (
    "Your turn ends with a question, a choice or a list for Ve in plain text, and work of your plan is already handed out: "
    "Ve gets no notification for it. First do yourself every listed step that costs nothing and can be undone. Then put each "
    "question that only Ve can decide into the queue: `ccbridge ask new \"<question>\" --option \"<label>|<what it means>\" "
    "--parks \"<what waits for the answer>\" [--task T]`, your recommended option first, its label ending with "
    "\"(Recommended)\". Go on with everything that does not need the answer, then end the turn; name queued questions "
    "only by their ids. Only if your message asks Ve nothing and lists nothing waiting for Ve, end the turn with exactly "
    "this last line: ")


class Late(Exception):
    """The time limit is over."""


# --- files ----------------------------------------------------------------------------------------------------------
def root(home):
    return os.path.join(str(home), "askq")


def home_of(d):
    """ccbridge's home of the pane dir `d` (`<home>/term/<name>`)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(str(d))))


def in_time(until):
    if until is not None and time.monotonic() > until:
        raise Late("the time limit is over")


def read(path):
    """The object in the file, None when there is none. A file that is there but no JSON object: ValueError."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        return None
    except RecursionError:
        raise ValueError(f"{os.path.basename(path)} is nested too deep") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{os.path.basename(path)} is no object")
    return doc


def write(path, doc):
    """Whole or not at all, and on the disk before anybody hears of it."""
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(fd, "w", encoding="utf-8", errors="backslashreplace") as fh:
            json.dump(doc, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def locked(home, until=None, name="queue.lock"):
    """The flock on the queue. `until` (time.monotonic): give up then with `Late`; None: wait."""
    os.makedirs(root(home), mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(root(home), name), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        while until is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                in_time(until)
                time.sleep(0.02)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def path_of(home, qid):
    if not isinstance(qid, str) or not QID.fullmatch(qid):
        raise ValueError(f"no question id: {qid!r}")
    return os.path.join(root(home), qid + ".json")


def ids(home):
    """All ids, the oldest first."""
    try:
        names = os.listdir(root(home))
    except FileNotFoundError:
        return []
    return sorted((n[:-5] for n in names if n.endswith(".json") and QID.fullmatch(n[:-5])), key=lambda q: int(q[1:]))


def entries(home, until=None):
    """[entry], the oldest first. One that cannot be read raises: a question is never passed over in silence."""
    out = []
    for q in ids(home):
        in_time(until)
        doc = read(path_of(home, q))
        if doc is not None:
            out.append(doc)
    return out


# --- a new question -------------------------------------------------------------------------------------------------
def _line(text, most):
    return " ".join(str(text or "").split())[:most]


def clean(q):
    """One question of the dialog's input (`question`, `header`, `options`, `multiSelect`) as fields of an entry. ValueError
    for one that cannot be kept whole."""
    if not isinstance(q, dict) or not isinstance(q.get("question"), str) or not q["question"].strip():
        raise ValueError("a question without a text")
    text, raw = q["question"].strip(), q.get("options") or []
    if len(text) > TEXT_MAX or not isinstance(raw, list) or len(raw) > OPTIONS_MAX:
        raise ValueError(f"at most {TEXT_MAX} characters and {OPTIONS_MAX} options")
    options = []
    for o in raw:
        o = {"label": o} if isinstance(o, str) else o
        label = _line(o.get("label"), LABEL_MAX + 1) if isinstance(o, dict) else ""
        about = str(o.get("description") or "").strip() if label else ""
        if not label or max(len(label), len(about)) > LABEL_MAX or label in [x["label"] for x in options]:
            raise ValueError(f"an option needs a label of its own, at most {LABEL_MAX} characters")
        options.append({"label": label, "description": about, "recommended": label.lower().endswith(RECOMMENDED)})
    return {"header": _line(q.get("header"), 200), "text": text, "options": options, "multi": q.get("multiSelect") is True}


def _same(e, new):
    """Is `e` this question, still without an answer that was taken?"""
    whose = ("plan",) if new["plan"] or e.get("plan") else ("repo", "asked_by")
    return (e.get("state") in (OPEN, ANSWERED) and all(e.get(k) == new[k] for k in whose)
            and " ".join(str(e.get("text")).split()) == " ".join(new["text"].split())
            and [o["label"] for o in e.get("options") or []] == [o["label"] for o in new["options"]])


def store(home, questions, until=None, **common):
    """Under `locked`: write `questions` (`clean`), all or none. -> ([entry], [ids new]); one that waits already is not
    written again. `common`: repo, pane, plan, task, asked_by, parks, call."""
    have, out, made, waits = entries(home, until), [], [], []
    at = os.path.join(root(home), "counter.json")
    last = max([(read(at) or {}).get("last") or 0] + [int(e["id"][1:]) for e in have])
    for q in questions:
        new = {"id": "", "repo": "", "pane": None, "plan": "", "task": "", "asked_by": "", "asked_at": now_iso(),
               "asked_ts": time.time(), "header": "", "text": "", "options": [], "multi": False, "parks": "", "state": OPEN,
               "choice": [], "words": "", "answered_at": "", "answered_by": "", "channel": "", "taken_at": "", "why": "",
               **common, **q}
        hit = next((e for e in have + waits if _same(e, new)), None)
        if hit is None:
            last += 1
            new["id"] = f"Q{last}"
            waits.append(new)
        out.append(hit or new)
    try:
        if waits:
            write(at, {"last": last})                 # before the entries: a number is never given twice
        for e in waits:
            in_time(until)
            made.append(e["id"])
            write(path_of(home, e["id"]), e)
        in_time(until)
    except BaseException:
        remove(home, made)
        raise
    return out, made


def remove(home, made):
    """Take back entries nobody was told about. Needs no room on the disk."""
    for q in made:
        with contextlib.suppress(OSError):
            os.unlink(path_of(home, q))


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


# --- the pane and its phase -----------------------------------------------------------------------------------------
def pane_file(home, d, kind="pane"):
    return os.path.join(root(home), f"{kind}-{os.path.basename(os.path.abspath(str(d)))}.json")


def _pane(home, d):
    """What is kept of the pane in dir `d`; {} when there is nothing or it cannot be read (then a dialog opens)."""
    try:
        return read(pane_file(home, d)) or {}
    except (OSError, ValueError):
        return {}


def is_on(home):
    """Is the setting `ask_queue` on? In doubt off: the dialog opens as ever."""
    try:
        return (read(os.path.join(str(home), "config.json")) or {}).get("ask_queue") in ("on", True)
    except (OSError, ValueError):
        return False


def who(d, person="ve"):
    """(name, repo, n) of the repo pane 1-6 in dir `d`, else None: another kind of pane never asks Ve."""
    try:
        doc = read(os.path.join(str(d), "started.json")) or {}
    except (OSError, ValueError):
        return None
    n, repo = doc.get("pane"), doc.get("repo")
    if type(n) is not int or not 1 <= n <= 6 or not isinstance(repo, str) or not repo \
            or os.path.exists(os.path.join(str(d), "role.json")):
        return None
    real = os.path.realpath(repo)
    name = f"{os.path.basename(real) or real}/p{n}"
    return (name if person == "ve" else f"{person}:{name}"), real, n


def _state(home):
    """`phase.json`, or ValueError when it cannot be trusted."""
    doc = read(os.path.join(root(home), "phase.json"))
    if doc is None:
        raise ValueError("phase.json is missing")
    if doc.get("stale"):
        raise ValueError(f"phase.json is old: {doc['stale']}")
    if not all(isinstance(doc.get(k), dict) and all(isinstance(v, dict) for v in doc[k].values()) for k in ("plans", "goals")) \
            or not isinstance(doc.get("made"), dict):
        raise ValueError("phase.json has a wrong shape")
    return doc


def phase(doc, me, repo):
    """(phase, the plan a question belongs to) of the pane `me` of `repo`, from phase.json: the plan with the newest
    hand-out, without one the newest."""
    def here(x):                                       # two repositories of one folder name give one pane name
        r = x.get("repo") or repo
        return r == repo or os.path.basename(r) != os.path.basename(repo)
    mine = {p: x for p, x in doc["plans"].items() if x.get("owner") == me and here(x)}
    handed = any(x.get("handed") for x in mine.values())
    plan = max(mine, key=lambda p: (mine[p].get("handed") or 0, mine[p].get("made") or 0, p), default="")
    for g in doc["goals"].values():
        if g.get("owner") == me and here(g) or not g.get("owner") and not handed and g.get("repo") == repo:
            return GOAL, plan
    return (RUNNING if handed else UPFRONT), plan


def look(home, d, until=None):
    """-> {"me", "repo", "pane", "phase" (None: not known), "plan", "count", "doc": the pane's file, "why"}; None: no pane
    that asks Ve."""
    why, state = "", None
    try:
        state = _state(home)
    except (OSError, ValueError) as e:
        why = f"{type(e).__name__}: {e}"
    in_time(until)
    hit = who(d, str((state or {}).get("person") or "ve"))
    if not hit:
        return None
    me, repo, n = hit
    doc = _pane(home, d)
    if state is None:                                  # the last phase known holds
        ph = doc.get("phase") if doc.get("phase") in (GOAL, UPFRONT, RUNNING) else None
        me, plan = doc.get("me") or me, doc.get("plan") or ""
    else:
        ph, plan = phase(state, me, repo)
        made = state["made"].get(me)
        if made and made != doc.get("made"):           # a plan or goal of its own is new since: the count starts again
            doc = dict(doc, count=0, made=made)
    count = doc.get("count") if type(doc.get("count")) is int else 0
    doc = dict(doc, count=count, me=me, plan=plan, **({"phase": ph} if ph else {}))
    return {"me": me, "repo": repo, "pane": n, "phase": ph, "plan": plan, "count": count, "doc": doc, "why": why}


def queues(at, n=1):
    """Do `n` more questions of the pane `at` (`look`) go into the queue?"""
    return at["phase"] == RUNNING or at["phase"] == UPFRONT and at["count"] + n > CAP


# --- termhook's side: none of these raises --------------------------------------------------------------------------
def _why(home, d, text):
    with contextlib.suppress(Exception):
        os.makedirs(root(home), mode=0o700, exist_ok=True)
        write(pane_file(home, d, "why"), {"at": now_iso(), "why": _line(text, 400)})


def refuse(d, payload, out=1):
    """PreToolUse AskUserQuestion of the pane in dir `d`: store the card and print the refusal to the descriptor `out`.
    True: refused. False: the dialog opens, and nothing of this card is in the queue."""
    until, home, made = time.monotonic() + LIMIT_S, home_of(d), []
    try:
        if not is_on(home):
            return False
        card = (payload.get("tool_input") or {}).get("questions")
        if not isinstance(card, list) or not card:
            raise ValueError("the dialog's input has no questions")
        with locked(home, until):
            at = look(home, d, until)
            if at is None:
                return False
            if at["phase"] is None or not queues(at, len(card)):
                write(pane_file(home, d), dict(at["doc"], count=at["count"] + len(card)))
                if at["why"]:
                    _why(home, d, at["why"])
                return False
            got, made = store(home, [clean(q) for q in card], until, repo=at["repo"], pane=at["pane"], plan=at["plan"],
                              asked_by=at["me"], call=str(payload.get("tool_use_id") or ""))
            write(pane_file(home, d), at["doc"])
            names = list(dict.fromkeys(e["id"] for e in got))
            known = [e["id"] for e in got if e["state"] == ANSWERED]
            more = "".join(f" {q} has an answer already: run `ccbridge ask take {q}`." for q in dict.fromkeys(known))
            line = json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": DENY % (", ".join(names), more)}}).encode() + b"\n"
            in_time(until)
            if os.write(out, line) != len(line):
                raise OSError("the refusal was not printed whole")
        return True
    except Exception as e:  # noqa: BLE001 - a lost question is worse than a dialog that opens
        remove(home, made)
        _why(home, d, f"{type(e).__name__}: {e}")
        return False


def opened(d, payload):
    """PostToolUse AskUserQuestion: its dialog was open after all (the hook was killed before its refusal counted): Ve has
    seen the card there, so its open entries are withdrawn."""
    home, call = home_of(d), payload.get("tool_use_id")
    try:
        if not isinstance(call, str) or not call or not os.path.isdir(root(home)):
            return
        until = time.monotonic() + LIMIT_S
        with locked(home, until):
            for e in entries(home, until):
                if e.get("call") == call and e.get("state") == OPEN:
                    write(path_of(home, e["id"]), dict(e, state=WITHDRAWN, why="its dialog opened after all"))
    except Exception as e:  # noqa: BLE001 - the hook never fails a turn
        _why(home, d, f"{type(e).__name__}: {e}")


def stop_reason(d, last_line):
    """What a plain-text question at the end of a turn is refused with while the pane's questions go into the queue, else ""."""
    try:
        home = home_of(d)
        at = look(home, d) if is_on(home) else None
        return QUEUE_REASON + last_line if at and at["phase"] and queues(at) else ""
    except Exception:  # noqa: BLE001 - the dialog's reason stands
        return ""


def stored_since(d, ts):
    """Did `ccbridge ask new` store a question of this pane at or after `ts`?"""
    try:
        return bool(ts) and _pane(home_of(d), d).get("new_at", 0) >= ts
    except Exception:  # noqa: BLE001
        return False


SENTENCE = re.compile(r"(?<=[.!?？])\s+")
ITEM = re.compile(r"^\s*(?:[-*+•]|\(?\w{1,2}[.)])\s")
NUMBERED = re.compile(r"(?<!\w)\(?\d{1,2}[.)]\s")
NAMES = re.compile(r"\bQ[1-9]\d{0,8}\b")


def without_queued(d, text, head):
    """`text` without the sentences that name a question waiting in the queue, and without a list's title (`head`: the
    pattern) of which nothing else is left. The rest is judged as ever, so a new question beside a queued one is seen."""
    try:
        named = set(NAMES.findall(text))
        if not named:
            return text
        home, live = home_of(d), set()
        for q in named:
            if (read(path_of(home, q)) or {}).get("state") in (OPEN, ANSWERED):
                live.add(q)
        if not live:
            return text

        def queued(s):
            hits = [q for q in NAMES.findall(s) if q in live]
            return bool(hits) and len(NUMBERED.findall(ITEM.sub("", s, count=1))) <= len(hits)
        lines, gone = text.split("\n"), set()
        for i, line in enumerate(lines):
            left = [s for s in SENTENCE.split(line) if not queued(s)]
            if len(left) != len(SENTENCE.split(line)):
                lines[i] = " ".join(left)
                if not NUMBERED.sub("", ITEM.sub("", lines[i])).strip(" -*_"):
                    lines[i] = ""
                    gone.add(i)
        for i, line in enumerate(lines):
            if i in gone or not line.strip() or not head.match(line.lower().strip().lstrip("#* ")):
                continue
            below = [k for k in range(i + 1, len(lines)) if k in gone or lines[k].strip()]
            if below and below[0] in gone and not next((ITEM.match(lines[k]) for k in below if k not in gone), None):
                lines[i] = ""
        return "\n".join(lines)
    except Exception:  # noqa: BLE001 - judged whole
        return text
