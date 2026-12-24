# -*- coding: utf-8 -*-
"""The run board's Eureka data (`GET /api/eureka.json`, `docs/design/EUREKA.md` Board plan): goals, REQs and parked
ideas from ~/.ccbridge/eureka/, joined with the tasks that carry `req` / `after_req`. Read-only plain file reads, each JSON file
parsed once per (mtime_ns, size) (`webread`), session files read incrementally; no subprocess. A
malformed or half-written file is skipped and never raises: `eureka_store` owns every write.

A REQ's usage is what its `--req` tasks spent, counted the way beacon's budget counts it. sessions = the session
files of their beacon runs, without those that ended on a usage / rate limit and the cut sessions (`jobtokens.mark_cut`:
a pause, Stop all or a Mac restart cut them; what they spent is added). usd = per run the finished sessions'
`total_cost_usd` (also known while a job runs): a resumed session reports its conversation's running total, so the
largest per session id counts, once. A run's jobs' `result.json` `cost_usd` (written when a job ends) may repeat a
resumed session too, so it is not added on top: the run costs the larger of its sessions' sum and its largest job's
cost, and the sum of its jobs' costs only when no session file holds a cost.

A REQ row's `plan` is `req_plan`'s short name of its plan ("P21"; its goal id when no plan is found), or null. Its `sleep` is null, or {"until": str | null (the record's `until`; null: it waits for an event only), "text":
`eureka_sleep.text`, "live": "working" | "queued" | "unsure" | null (`req_live`: a `--req` task or `req bg` run runs / only queued /
could not look / nothing runs), "running": [names]} while `eureka_sleep.asleep`. A wake by time changes no file: eureka.json is built per request and its
ETag follows the body (`webapi._stable_body`), so the wake shows on the next poll.

A REQ row's `detail` is what the Eureka page (`web/eureka.js`) shows of one question: `_detail`. Texts are cut at `LONG_MAX`; a
part that is missing, garbled or of an unknown shape is null or empty, never an error."""
import json
import math
import os
import re
import threading

from . import config, eureka_names, eureka_sleep, eureka_store, jobs, jobtokens, localmodel, req_live, req_plan, req_titles, termalias, webruns
from .webread import read_json

GOAL_ID = re.compile(r"G-[0-9]{1,9}")
REQ_ID = re.compile(r"REQ-[0-9]{1,9}")
IDEA_ID = re.compile(r"I-[0-9]{1,9}")
GOAL_STATES = ("drafting", "locked", "superseded")
GOAL_EXITS = ("research", "build")
IDEA_STATES = ("parked", "promoted", "dropped")
OPEN_STATES = ("submitted", "working", "input_required")
TERMINAL_STATES = ("completed", "failed", "canceled", "rejected")
TEXT_MAX = webruns.TEXT_MAX
LONG_MAX = 12000                      # characters of a result.md / judgment.md / whole question
MID_MAX = 1000                        # characters of a decision, a default, a reason
WAYS = ("reading", "test", "both")    # which step answered a question
LIMIT_TEXT = re.compile(r"usage limit|rate.?limit|limit reached|hit your (?:[\w-]+ )?limit", re.IGNORECASE)
LINE_MAX = 8 << 20
SEEN_TAIL = 64 << 10                  # bytes read from the end of observations.jsonl
_sessions = {}                        # path -> _Session
_texts = {}                           # path -> ((mtime_ns, size, inode), text)
_lock = threading.Lock()


def _text(v):
    """v when it is a non-empty string (lone surrogates replaced: the answer is encoded as UTF-8), else None."""
    if not isinstance(v, str) or not v:
        return None
    return v.encode("utf-8", "replace").decode("utf-8")


def _cut(text, most=TEXT_MAX):
    return text[:most - 1] + "…" if len(text) > most else text


def _long(path):
    """The text of a small file, cut at LONG_MAX, read once per (mtime_ns, size, inode); None when there is none."""
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = _texts.get(path)
        if hit and hit[0] == key:
            return hit[1]
        with open(path, "rb") as f:
            text = f.read(4 * LONG_MAX + 4).decode("utf-8", "replace").strip()
    except (OSError, ValueError):
        return None
    text = _cut(text, LONG_MAX) or None
    _texts[path] = (key, text)
    return text


def _signed(v):
    """v when it is a finite number, else None."""
    return v if isinstance(v, (int, float)) and _number(abs(v)) is not None else None


def _number(v):
    """v when it is a finite number >= 0 (NaN / Infinity would make the answer invalid JSON), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return v if math.isfinite(v) and v >= 0 else None
    except OverflowError:             # an int too big for a float
        return None


def _docs(kind, pattern, name):
    """[(number, id, dict)] of every readable <eureka>/<kind>/<id>/<name> whose "id" is its folder's name,
    newest id first."""
    root = config.home() / "eureka" / kind
    try:
        names = os.listdir(root)
    except OSError:
        return []
    out = []
    for n in names:
        if not pattern.fullmatch(n):
            continue
        d = read_json(str(root / n / name))
        if d is not None and d.get("id") == n:
            out.append((int(n.rsplit("-", 1)[1]), n, d))
    out.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return out


def _tasks():
    """({req id: [task data]} of the `req` tasks, {req id: [task ids]} still waiting for it), oldest task first."""
    root = config.tasks_dir()
    try:
        names = os.listdir(root)
    except OSError:
        return {}, {}
    found = []
    for n in names:
        if not webruns.RUN_ID.fullmatch(n):
            continue
        d = read_json(str(root / n / "task.json"))
        if d is not None and (_text(d.get("req")) or _text(d.get("after_req"))):
            found.append((webruns.ts_of(d.get("created_ts")) or 0.0, n, d))
    own, waiting = {}, {}
    for _, tid, d in sorted(found, key=lambda x: x[:2]):
        if _text(d.get("req")):
            own.setdefault(d["req"], []).append((tid, d))
        if _text(d.get("after_req")) and d.get("status") == "waiting_req":
            waiting.setdefault(d["after_req"], []).append(tid)
    return own, waiting


class _Session:
    """What one session file says about the budget, read on from the last whole line as it grows."""
    __slots__ = ("stamp", "offset", "sid", "usd", "limited", "ended")

    def __init__(self):
        self.stamp, self.offset = None, 0
        self.sid, self.usd, self.limited, self.ended = None, None, False, False

    def feed(self, line):
        if (self.sid is not None and b'"result"' not in line) or len(line) > LINE_MAX:
            return
        try:
            e = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(e, dict):
            return
        self.sid = _text(e.get("session_id")) or self.sid
        if e.get("type") != "result":
            return
        self.ended = True
        usd = _number(localmodel.cost(e))
        if usd is not None:
            self.usd = max(usd, self.usd or 0.0)
        text = e.get("result")
        self.limited = e.get("is_error") is True and (
            e.get("api_error_status") == 429 or (isinstance(text, str) and LIMIT_TEXT.search(text) is not None))


def _session(path):
    """The _Session of one session file; an unreadable one is an empty one (it still was a session)."""
    with _lock:
        s = _sessions.get(path) or _Session()
        try:
            st = os.stat(path)
            stamp = (st.st_ino, st.st_size, st.st_mtime_ns)
            if stamp == s.stamp:
                return s
            if s.stamp is not None and (st.st_ino != s.stamp[0] or st.st_size < s.offset):
                s = _Session()                      # replaced or shrunk: from the start
            with open(path, "rb") as f:
                f.seek(s.offset)
                for line in f:
                    if line.endswith(b"\n"):
                        s.offset += len(line)
                    elif not line.rstrip().endswith(b"}"):
                        break                       # half written: read again once it grows
                    s.feed(line)                    # (feeding a line twice changes nothing)
        except (OSError, ValueError):
            return s
        s.stamp = stamp
        _sessions[path] = s
        return s


def _run_usage(d):
    """(sessions, usd) of one `--req` task (task.json data), by `jobtokens.tally` as `tasks.run_counts`."""
    rows, metas, costs = [], [], []
    run = d.get("beacon_run")
    if isinstance(run, str) and run:
        folder = os.path.join(run, "sessions")
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".jsonl"))
        except (OSError, ValueError):
            names = []
        for n in names:
            s = _session(os.path.join(folder, n))
            rows.append((n, s.sid, s.usd, s.limited, s.ended))
    jl = d.get("jobs")
    for jid in jl if isinstance(jl, list) else []:
        if isinstance(jid, str) and webruns.RUN_ID.fullmatch(jid):
            res = read_json(str(config.jobs_dir() / jid / "result.json"))
            costs.append(_number((res or {}).get("cost_usd")) or 0.0)
            metas.append(read_json(str(config.jobs_dir() / jid / "meta.json")))
    c = jobtokens.tally(rows, metas, costs)
    return c["sessions"], c["usd"]


def _usage(tasks):
    sessions, usd = 0, 0.0
    for _, d in tasks:
        try:
            s, u = _run_usage(d)
        except (OSError, ValueError, TypeError, OverflowError):    # a path or number no ccbridge writes
            continue
        sessions, usd = sessions + s, usd + u
    return {"sessions": sessions, "usd": _number(round(usd, 4)) or 0.0}


def _goal(gid, d):
    repo, state = _text(d.get("repo")), d.get("state")
    if repo is None or state not in GOAL_STATES:
        return None
    return {"id": gid, "repo": repo, "project": webruns.project_of({"repo": repo}), "title": _text(d.get("title")) or gid,
            "state": state, "created": _text(d.get("created")), "locked_at": _text(d.get("locked_at")),
            "exit": d.get("exit") if d.get("exit") in GOAL_EXITS else None}


def _sleep(d, found=None):
    """null, or {"until": str | null, "text", "live", "running"} while `eureka_sleep.asleep(d)`; a record it cannot read
    is none (awake). `found` = `req_live.scan`."""
    try:
        if not eureka_sleep.asleep(d):
            return None
        until = (d.get("sleep") or {}).get("until")
        f = (found or {}).get(d.get("id")) or {"running": [], "queued": [], "unsure": False}
        live = "working" if f["running"] else "unsure" if f["unsure"] else "queued" if f["queued"] else None
        return {"until": until if isinstance(until, str) and until else None, "text": eureka_sleep.text(d),
                "live": live, "running": list(f["running"])}
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
        return None


def _plan(d, plans):
    try:
        return _text(plans.name(d)) if plans is not None else None
    except Exception:  # noqa: BLE001 - a name never fails the board read
        return None


def _name(d, plans, found):
    """The question's name as `eureka_names.name` puts it behind "Eureka": "P21: REQ-57: <title>", "P18: ✓ REQ-56: ..", ".. (asleep)"."""
    try:
        done = d.get("state") in TERMINAL_STATES and eureka_names._taken(d)
        rest = eureka_sleep.asleep(d) and req_live.mark(d, found or {}) == "asleep"
        return _text(plans.label(d, "✓ " if done else "") + (" (asleep)" if rest else "")) if plans is not None else None
    except Exception:  # noqa: BLE001 - a name never fails the board read
        return None


def _amount(v):
    """A rule's amount: a number, or its text ("10%"); else None."""
    return _number(v) if not isinstance(v, str) else _cut(v)


def _dicts(v, most=20):
    return [x for x in v if isinstance(x, dict)][:most] if isinstance(v, list) else []


def _strs(v, most=20):
    return [_cut(x) for x in v if _text(x)][:most] if isinstance(v, list) else []


def _rule(d, rule):
    """The locked rule for people, or null: {"locked_at" (null when the history does not say), "method", "metric", "direction",
    "min_effect", "guardrails", "arms", "baseline", "confidence", "looks", "max_runs", "min_runs", "hypotheses"}; with neither
    max nor looks in the rule there is one look at all data: "looks" [], "max_runs" null."""
    if not _text(d.get("rule_sha256")) or not isinstance(rule, dict):
        return None
    r = eureka_store.rule_defaults(rule)
    open_end = "max_runs_per_arm" not in rule and "looks" not in rule
    p = r["primary"] if isinstance(r.get("primary"), dict) else {}
    at = next((h.get("at") for h in _dicts(d.get("history"), 200) if h.get("why") == "rule locked"), None)
    return {"locked_at": _text(at), "method": r["method"] if r["method"] in eureka_store.METHODS else None,
            "metric": _text(p.get("metric")), "direction": _text(p.get("direction")), "min_effect": _amount(p.get("min_effect")),
            "guardrails": [{"metric": _text(g.get("metric")), "direction": _text(g.get("direction")),
                            "max_regression": _amount(g.get("max_regression"))} for g in _dicts(r.get("guardrails"))],
            "arms": _strs(r.get("arms")), "baseline": _text(r.get("baseline_arm")),
            "confidence": _number(r.get("confidence", 0.95)), "looks": [] if open_end else [n for n in map(_number, r.get("looks") or []) if n],
            "max_runs": None if open_end else _number(r.get("max_runs_per_arm")), "min_runs": _number(r.get("min_runs_per_arm")),
            "hypotheses": [{"text": _cut(_text(h.get("text")) or ""), "kept": h.get("kept") is True, "why": _cut(_text(h.get("why")) or "")}
                           for h in _dicts(r.get("hypotheses"))]}


def _analysis(a, rule):
    """The last analysis, or null: {"arms": [{"name", "n", "mean", "lo", "hi"}], "limit", "runs", "final", "suggested",
    "reasons"}. An arm's lo..hi is its mean with the confidence interval of its paired difference from the baseline (null for
    the baseline: the others are measured against it); "limit" is the mean an arm must reach (baseline -/+ the smallest effect
    the rule accepts); "runs": per arm, all made so far; an arm's "n" stops at the last look."""
    if not isinstance(a, dict) or rule is None or not isinstance(a.get("arms"), dict) or not isinstance(a.get("primary"), dict):
        return None
    vs = a["primary"].get("vs") if isinstance(a["primary"].get("vs"), dict) else {}
    look = a["look"] if isinstance(a.get("look"), dict) else {}
    sign, arms, limit, base = (-1 if rule["direction"] == "lower" else 1), [], None, None
    for name in rule["arms"]:
        stats = a["arms"].get(name)
        m = (stats if isinstance(stats, dict) else {}).get(rule["metric"])
        m, v = (m if isinstance(m, dict) else {}), (vs.get(name) if isinstance(vs.get(name), dict) else {})
        mean, diff, ci = _signed(m.get("mean")), _signed(v.get("mean_diff")), v.get("ci")
        lo = hi = None
        if None not in (mean, diff) and isinstance(ci, list) and len(ci) == 2 and None not in map(_signed, ci):
            lo, hi = sorted(mean + sign * (c - diff) for c in ci)
        if name == rule["baseline"]:
            base = mean
        elif limit is None:
            limit = _number(v.get("min_effect"))
        arms.append({"name": name, "n": _number(m.get("n")) or 0, "mean": mean, "lo": lo, "hi": hi})
    return {"arms": arms, "limit": None if None in (limit, base) else base + sign * limit,
            "runs": _number(look.get("runs_per_arm")), "final": look.get("final") is True,
            "suggested": _text(a.get("suggested_verdict")), "reasons": _strs(a.get("reasons"))}


def _task_names(ids):
    """[{"id", "title"}] of tasks, each once; a task that is gone keeps its id."""
    out = []
    for tid in dict.fromkeys(t for t in ids if isinstance(t, str) and webruns.RUN_ID.fullmatch(t)):
        t = read_json(str(config.tasks_dir() / tid / "task.json")) or {}
        out.append({"id": tid, "title": _cut(_text(t.get("title")) or tid)})
    return out[:20]


def _seen(path, most=5):
    """(the last `most` valid observations, oldest first; whether older ones exist): `req observe` appends, so the file's end is read."""
    try:
        with open(path, "rb") as f:
            start = f.seek(max(0, f.seek(0, os.SEEK_END) - SEEN_TAIL))
            lines = f.read(SEEN_TAIL).split(b"\n")[1 if start else 0:]      # without a cut first line
    except OSError:
        return [], False
    out = []
    for line in reversed(lines):
        try:
            o = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(o, dict) and _text(o.get("metric")) and _signed(o.get("value")) is not None:
            if len(out) == most:
                return out[::-1], True
            out.append({"at": _text(o.get("at")), "metric": _cut(o["metric"]), "value": o["value"]})
    return out[::-1], start > 0


def _detail(rid, d, waiting):
    """{"question" (whole), "decision", "default", "rule" (`_rule`), "analysis" (`_analysis`), "answered_by": reading | test | both (null unless
    completed), "result" / "judgment" (text), "override" (why the verdict differs from the analysis), "ask": the open question to
    the orchestrator, "users": tasks that act on the answer or wait for it, "evidence": file names, "seen": the newest
    observations made since, oldest first, "seen_older": there are more}. "answered_by" is result.json's own `answered_by` when it names one of WAYS; else no locked rule = reading alone, a
    discovery with a rule = both, an experiment = a test."""
    folder = config.home() / "eureka" / "reqs" / rid
    rule = _rule(d, read_json(str(folder / "rule.json")))
    said = (read_json(str(folder / "result.json")) or {}).get("answered_by")
    way = said if said in WAYS else "reading" if not _text(d.get("rule_sha256")) else "both" if d.get("kind") == "discovery" else "test"
    asks = [i for i in _dicts(d.get("input"), 200) if i.get("answer") is None]
    try:
        names = sorted(n for n in os.listdir(folder / "evidence") if not n.startswith("."))[:20]
    except OSError:
        names = []
    seen, older = _seen(folder / "observations.jsonl")
    ack, over = (d.get(k) if isinstance(d.get(k), dict) else {} for k in ("ack", "override"))
    blocks = d.get("blocks") if isinstance(d.get("blocks"), list) else []
    return {"question": _cut(_text(d.get("question")) or "", LONG_MAX), "decision": _cut(_text(d.get("decision")) or "", MID_MAX),
            "default": _cut(_text(d.get("default")) or "", MID_MAX) or None, "rule": rule,
            "analysis": _analysis(read_json(str(folder / "analysis.json")), rule),
            "answered_by": way if d.get("state") == "completed" else None, "result": _long(str(folder / "result.md")),
            "judgment": _long(str(folder / "evidence" / "judgment.md")), "override": _cut(_text(over.get("why")) or "", MID_MAX) or None,
            "ask": _cut(_text(asks[-1].get("question")) or "", MID_MAX) or None if asks and d.get("state") == "input_required" else None,
            "users": _task_names([ack.get("task"), *waiting, *blocks]), "evidence": [_cut(_text(n) or "?") for n in names],
            "seen": seen, "seen_older": older}


def _detail_or_none(rid, d, waiting):
    try:
        return _detail(rid, d, waiting)
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError, OSError):   # a shape no ccbridge writes
        return None


def _req(rid, d, own, waiting, plans=None, found=None):
    repo, state, kind = _text(d.get("repo")), d.get("state"), _text(d.get("kind"))
    if repo is None or kind is None or state not in OPEN_STATES + TERMINAL_STATES:
        return None
    budget = d.get("budget") if isinstance(d.get("budget"), dict) else {}
    ack = d.get("ack")
    ack = {"task": _text(ack.get("task")), "none": ack.get("none") is True, "at": _text(ack.get("at"))} \
        if isinstance(ack, dict) else None
    tasks = own.get(rid, [])
    question = _cut(_text(d.get("question")) or "")
    return {"id": rid, "repo": repo, "project": webruns.project_of({"repo": repo}), "kind": kind,
            "question": question, "title": req_titles.req_title(d), "state": state, "verdict": _text(d.get("verdict")),
            "created": _text(d.get("created")), "updated": _text(d.get("updated")),
            "budget": {"sessions": _number(budget.get("sessions")), "usd": _number(budget.get("usd"))},
            "usage": _usage(tasks), "tasks": [tid for tid, _ in tasks], "waiting_tasks": waiting.get(rid, []),
            "ack": ack, "needs_ack": state in TERMINAL_STATES and ack is None,
            "owner": _text(d.get("owner")),       # null: the shared Eureka (and every REQ older than the field)
            "plan": _plan(d, plans),              # "P21" (`req_plan`: the plan, else the goal id), or null
            "name": _name(dict(d, id=rid), plans, found),      # as its Eureka pane is named, without "Eureka "; or null
            "detail": _detail_or_none(rid, d, waiting.get(rid, [])),
            "sleep": _sleep(dict(d, id=rid), found)}                   # null unless it sleeps; `state` stays (store, gates, CLI read it)


def _idea(iid, d):
    repo, text, state, req = _text(d.get("repo")), _text(d.get("text")), d.get("state"), _text(d.get("req"))
    if repo is None or text is None or state not in IDEA_STATES:
        return None
    return {"id": iid, "repo": repo, "project": webruns.project_of({"repo": repo}), "text": _cut(text), "state": state,
            "created": _text(d.get("created")), "from_task": _text(d.get("from_task")),
            "req": req if req and REQ_ID.fullmatch(req) else None}


def _each(entries, build):
    out, renames = [], termalias.renames()
    for _, key, d in entries:
        try:
            row = build(key, webruns.repo_now(d, renames))
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError, OSError):   # a shape no ccbridge
            continue                                                                        # writes: skip
        if row is not None:
            out.append(row)
    return out


def eureka_doc(root):
    """The eureka.json dict, goals, REQs and ideas newest first. `root` (beacon_runs) is not needed: a task names its own
    run dir; it is taken so this reads like `webruns.runs_doc`."""
    reqs = _docs("reqs", REQ_ID, "req.json")
    own, waiting = _tasks() if reqs else ({}, {})
    plans = req_plan.Plans([dict(d, id=rid) for _, rid, d in reqs if isinstance(d, dict)])
    try:
        found = req_live.scan([dict(d, id=rid) for _, rid, d in reqs if isinstance(d, dict)])
    except Exception:  # noqa: BLE001 - could not look: every sleeping REQ is "unsure", never plain asleep
        found = {rid: {"running": [], "queued": [], "unsure": True} for _, rid, d in reqs if isinstance(d, dict)}
    return {"generated": jobs.now_iso(),
            "goals": _each(_docs("goals", GOAL_ID, "goal.json"), _goal),
            "reqs": _each(reqs, lambda rid, d: _req(rid, d, own, waiting, plans, found)),
            "ideas": _each(_docs("ideas", IDEA_ID, "idea.json"), _idea)}
