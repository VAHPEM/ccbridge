# -*- coding: utf-8 -*-
"""Eureka's files under `~/.ccbridge/eureka/` (0700): goals (`goals/G-<n>/`) and requests (`reqs/REQ-<n>/`).

This module is the only writer of that tree (docs/design/EUREKA.md "Data layout"). Ids come from `ids.json` under
`ids.lock` and are never reused; every read-modify-write of `goal.json` / `req.json` holds that file's own flock
(`goal.lock` / `req.lock`); JSON goes through `jobs.write_json`, text through `write_file` (temp + `os.replace`);
appends use O_APPEND under the file's own flock. Lock order: `reqs.lock` -> `ids.lock` -> `req.lock` (creation);
`goal.lock` and `req.lock` alone otherwise. None of them is ever held with the start lock or task.lock.

REQ states follow `TRANSITIONS`; every change appends `history` {at, from, to, actor, why}."""
import contextlib
import hashlib
import math
import os
import re
from pathlib import Path

from . import config, jobs
from .orch_base import OrchestratorError

OPEN = ("submitted", "working", "input_required")
TERMINAL = ("completed", "failed", "canceled", "rejected")
TRANSITIONS = {
    "submitted": ("working", "completed", "failed", "canceled", "rejected"),
    "working": ("input_required", "completed", "failed", "canceled"),
    "input_required": ("working", "completed", "failed", "canceled"),
}
ACTORS = ("factory", "eureka", "ccbridge")
GOAL_STATES = ("drafting", "locked", "superseded")
FORBID_VAR = config.FORBID_VAR     # the suite's real homes (tests/conftest.py): never written here
_PREFIX = {"goal": "G", "req": "REQ", "idea": "I"}
_SUBDIR = {"goal": "goals", "req": "reqs", "idea": "ideas"}
IDEA_STATES = ("parked", "promoted", "dropped")


# --- rule.json schema (pure; `orch_reqs.check_rule` re-exports it) -------------------------------
RULE_KEYS = {"primary", "guardrails", "min_runs_per_arm", "arms", "baseline_arm", "confidence", "seed", "task_set",
             "method", "max_runs_per_arm", "looks", "hypotheses"}
METHODS = ("stats", "judgment")     # judgment: e.g. two prototypes shown to Ve; the verdict is the judge's choice
_PCT = re.compile(r"[0-9]+(\.[0-9]+)?%")


def _int(v):
    return not isinstance(v, bool) and isinstance(v, int)


def _amount(v, what):
    if isinstance(v, str):
        return [] if _PCT.fullmatch(v) else [f"{what} must be a number or \"<n>%\""]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        return [f"{what} must be a number >= 0 or \"<n>%\""]
    return []


def _metric(m, what, amount_key):
    if not isinstance(m, dict):
        return [f"{what} must be an object"]
    probs = []
    if not isinstance(m.get("metric"), str) or not m["metric"].strip():
        probs.append(f"{what}.metric must be a name")
    if m.get("direction") not in ("lower", "higher"):
        probs.append(f"{what}.direction must be lower or higher")
    probs += _amount(m.get(amount_key), f"{what}.{amount_key}")
    extra = set(m) - {"metric", "direction", amount_key}
    if extra:
        probs.append(f"{what}: unknown keys {', '.join(sorted(extra))}")
    return probs


def _hypotheses(h):
    if not isinstance(h, list) or not h:
        return ["hypotheses must be a non-empty list of {id, text, kept, why}"]
    probs, ids = [], set()
    for i, x in enumerate(h):
        w = f"hypotheses[{i}]"
        if not isinstance(x, dict):
            probs.append(f"{w} must be an object")
            continue
        if set(x) != {"id", "text", "kept", "why"}:
            probs.append(f"{w} must have exactly the keys id, text, kept, why")
        if not isinstance(x.get("id"), str) or not x["id"].strip() or x["id"] in ids:
            probs.append(f"{w}.id must be a unique name")
        ids.add(x.get("id") if isinstance(x.get("id"), str) else None)
        for k in ("text", "why"):
            if not isinstance(x.get(k), str) or not x[k].strip():
                probs.append(f"{w}.{k} must be a text")
        if not isinstance(x.get("kept"), bool):
            probs.append(f"{w}.kept must be true or false")
    if not probs and not any(x["kept"] for x in h):
        probs.append("hypotheses: at least one must be kept")
    return probs


def _runs(rule):
    """min_runs_per_arm, max_runs_per_arm (default min), looks (default [max]): ints, min <= max, looks strictly
    ascending in [min, max], the last == max."""
    n = rule.get("min_runs_per_arm")
    if not _int(n) or n < 2:
        return ["min_runs_per_arm must be an integer >= 2"]
    mx = rule.get("max_runs_per_arm", n)
    if not _int(mx) or mx < n:
        return [f"max_runs_per_arm must be an integer >= min_runs_per_arm ({n})"]
    looks = rule.get("looks", [mx])
    if not (isinstance(looks, list) and looks and all(_int(x) for x in looks)):
        return ["looks must be a non-empty list of integers"]
    probs = []
    if any(b <= a for a, b in zip(looks, looks[1:])):
        probs.append("looks must be strictly ascending")
    if any(not n <= x <= mx for x in looks):
        probs.append(f"looks must each be in [min_runs_per_arm, max_runs_per_arm] = [{n}, {mx}]")
    if looks[-1] != mx:
        probs.append(f"the last look must be max_runs_per_arm ({mx})")
    return probs


def rule_defaults(rule) -> dict:
    """The rule with the Round 2 defaults filled in: method stats, max_runs_per_arm = min, looks = [max]."""
    r = dict(rule)
    r.setdefault("method", "stats")
    if "min_runs_per_arm" in r:
        r.setdefault("max_runs_per_arm", r["min_runs_per_arm"])
        r.setdefault("looks", [r["max_runs_per_arm"]])
    return r


def check_rule(rule) -> list:
    """Pure schema check of rule.json (docs/design/EUREKA.md, spec Round 2); [] = valid. method judgment: the
    stats keys (primary, min_runs_per_arm, seed, task_set) are optional, checked when present."""
    if not isinstance(rule, dict):
        return ["the rule must be a JSON object"]
    probs = [f"unknown key {k}" for k in sorted(set(rule) - RULE_KEYS)]
    method = rule.get("method", "stats")
    if method not in METHODS:
        probs.append("method must be stats or judgment")
    stats = method != "judgment"
    if stats or "primary" in rule:
        probs += _metric(rule.get("primary"), "primary", "min_effect")
    g = rule.get("guardrails", [])
    if not isinstance(g, list):
        probs.append("guardrails must be a list")
    else:
        for i, x in enumerate(g):
            probs += _metric(x, f"guardrails[{i}]", "max_regression")
    if stats or any(k in rule for k in ("min_runs_per_arm", "max_runs_per_arm", "looks")):
        probs += _runs(rule)
    arms = rule.get("arms")
    if not (isinstance(arms, list) and all(isinstance(a, str) and a.strip() for a in arms) and len(set(arms)) >= 2
            and len(set(arms)) == len(arms)):
        probs.append("arms must be a list of at least 2 distinct names")
    elif rule.get("baseline_arm") not in arms:
        probs.append("baseline_arm must be one of arms")
    c = rule.get("confidence", 0.95)
    if isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 < c < 1:
        probs.append("confidence must be a number between 0 and 1")
    if (stats or "seed" in rule) and not _int(rule.get("seed")):
        probs.append("seed must be an integer")
    if (stats or "task_set" in rule) and (not isinstance(rule.get("task_set"), str) or not rule["task_set"].strip()):
        probs.append("task_set must be a name")
    probs += _hypotheses(rule.get("hypotheses"))
    return probs


# --- paths --------------------------------------------------------------------------------------
def root() -> Path:
    d = config.refuse_forbidden_home("Eureka state", OrchestratorError) / "eureka"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def goal_dir(gid) -> Path:
    return root() / "goals" / gid


def req_dir(rid) -> Path:
    return root() / "reqs" / rid


def idea_dir(iid) -> Path:
    return root() / "ideas" / iid


def sha256_text(text) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --- ids ----------------------------------------------------------------------------------------
def _num(name, prefix):
    m = re.fullmatch(rf"{prefix}-([1-9][0-9]*)", name)
    return int(m.group(1)) if m else 0


def next_id(kind) -> str:
    """-> "G-<n>" / "REQ-<n>" / "I-<n>": read-increment-write of ids.json under ids.lock. Never below an existing dir's number,
    so a lost ids.json never reuses an id."""
    prefix = _PREFIX[kind]
    r = root()
    with jobs.locked(r / "ids.lock"):
        ids = jobs.read_json(r / "ids.json", {}) or {}
        sub = r / _SUBDIR[kind]
        seen = max([_num(p.name, prefix) for p in sub.iterdir()] if sub.is_dir() else [0], default=0)
        try:
            last = int(ids.get(kind) or 0)
        except (TypeError, ValueError):
            last = 0
        n = max(last, seen) + 1
        ids[kind] = n
        jobs.write_json(r / "ids.json", ids)
    return f"{prefix}-{n}"


def _resolve(ref, kind):
    prefix = _PREFIX[kind]
    s = str(ref or "").strip()
    m = re.fullmatch(rf"(?:{prefix}-)?([1-9][0-9]*)", s, re.IGNORECASE)
    if not m:
        raise LookupError(f"not a {prefix} id: {ref!r} (give {prefix}-<n> or <n>)")
    rid = f"{prefix}-{int(m.group(1))}"
    if not (root() / _SUBDIR[kind] / rid / f"{kind}.json").is_file():
        raise LookupError(f"no {rid}")
    return rid


def resolve_req(ref) -> str:
    """"REQ-3", "req-3", "3" -> "REQ-3" when it exists; LookupError otherwise."""
    return _resolve(ref, "req")


def resolve_goal(ref) -> str:
    return _resolve(ref, "goal")


def resolve_idea(ref) -> str:
    return _resolve(ref, "idea")


# --- files --------------------------------------------------------------------------------------
def write_file(path, text, mode=0o600):
    """Atomic text write: a temp file beside it, then `os.replace` (a missing parent such as `evidence/` made 0700)."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _append(path, text):
    """O_APPEND write; the caller holds the file's own flock."""
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def read_only(path):
    """chmod 0444 (created empty when absent): a locked goal's brief / clarifications, a locked rule."""
    path = Path(path)
    if not path.exists():
        write_file(path, "")
    os.chmod(path, 0o444)


# --- goals --------------------------------------------------------------------------------------
def read_goal(gid) -> dict:
    d = jobs.read_json(goal_dir(gid) / "goal.json")
    if not isinstance(d, dict):
        raise LookupError(f"no {gid}")
    return d


def create_goal(doc) -> dict:
    d = goal_dir(doc["id"])
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    with jobs.locked(d / "goal.lock"):
        jobs.write_json(d / "goal.json", doc)
    return doc


def update_goal(gid, change) -> dict:
    """RMW of goal.json under goal.lock. `change(d)` edits d in place (it may raise to refuse: nothing written; it may
    write the goal's own files with `write_file` / `_append`, which run under the same lock)."""
    d = goal_dir(gid)
    with jobs.locked(d / "goal.lock"):
        doc = read_goal(gid)
        change(doc)
        jobs.write_json(d / "goal.json", doc)
    return doc


def all_goals() -> list:
    sub = root() / "goals"
    out = [jobs.read_json(p / "goal.json") for p in sub.iterdir()] if sub.is_dir() else []
    return sorted((g for g in out if isinstance(g, dict) and g.get("id")), key=lambda g: _num(g["id"], "G"))


# --- ideas (parked for later; Round 2) -----------------------------------------------------------
def read_idea(iid) -> dict:
    d = jobs.read_json(idea_dir(iid) / "idea.json")
    if not isinstance(d, dict):
        raise LookupError(f"no {iid}")
    return d


def create_idea(doc) -> dict:
    d = idea_dir(doc["id"])
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    with jobs.locked(d / "idea.lock"):
        jobs.write_json(d / "idea.json", doc)
    return doc


def update_idea(iid, change) -> dict:
    """RMW of idea.json under idea.lock; `change(d)` may raise to refuse (nothing written)."""
    with jobs.locked(idea_dir(iid) / "idea.lock"):
        doc = read_idea(iid)
        change(doc)
        jobs.write_json(idea_dir(iid) / "idea.json", doc)
    return doc


def all_ideas() -> list:
    sub = root() / "ideas"
    out = [jobs.read_json(p / "idea.json") for p in sub.iterdir()] if sub.is_dir() else []
    return sorted((i for i in out if isinstance(i, dict) and i.get("id")), key=lambda i: _num(i["id"], "I"))


# --- reqs ---------------------------------------------------------------------------------------
def read_req(rid) -> dict:
    d = jobs.read_json(req_dir(rid) / "req.json")
    if not isinstance(d, dict):
        raise LookupError(f"no {rid}")
    return d


def all_reqs(dirs_only=False) -> list:
    """Every REQ, by number. `dirs_only`: pass over plain files in `reqs/` (a `.DS_Store`) instead of raising."""
    sub = root() / "reqs"
    out = [jobs.read_json(p / "req.json") for p in sub.iterdir() if not dirs_only or p.is_dir()] if sub.is_dir() else []
    return sorted((r for r in out if isinstance(r, dict) and r.get("id")), key=lambda r: _num(r["id"], "REQ"))


@contextlib.contextmanager
def reqs_lock():
    """Creation + idempotency lookup: hold it around `find_by_key` and `create_req` (one section)."""
    with jobs.locked(root() / "reqs.lock"):
        yield


def find_by_key(key):
    """-> the REQ (not canceled) whose key is `key`, else None. The caller holds `reqs_lock()`."""
    for r in all_reqs():
        if r.get("key") == key and r.get("state") != "canceled":
            return r
    return None


def create_req(doc) -> dict:
    """Write a new REQ's dir and req.json (doc["id"] from `next_id("req")`). The caller holds `reqs_lock()`."""
    d = req_dir(doc["id"])
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    with jobs.locked(d / "req.lock"):
        jobs.write_json(d / "req.json", doc)
    return doc


def update_req(rid, change) -> dict:
    """RMW of req.json under req.lock (`updated` stamped). `change(d)` as in `update_goal`."""
    d = req_dir(rid)
    with jobs.locked(d / "req.lock"):
        doc = read_req(rid)
        change(doc)
        doc["updated"] = jobs.now_iso()
        jobs.write_json(d / "req.json", doc)
    return doc


def transition(rid, to, actor, why="", _check=None, **fields) -> dict:
    """Move REQ `rid` to state `to` (TRANSITIONS), append history, set `fields`; under req.lock. `_check(d)` runs
    first inside the lock (it may raise to refuse, or write the REQ's files). OrchestratorError when illegal."""
    if actor not in ACTORS:
        raise ValueError(f"actor {actor!r}")
    if "owner" in fields:     # written once by `req new` (G-13 "Owner"); no transition re-owns a REQ
        raise OrchestratorError(f"refused: {rid}'s owner is set once by `req new` and never changed")

    def change(d):
        cur = d.get("state")
        if to not in TRANSITIONS.get(cur, ()):
            raise OrchestratorError(f"refused: {rid} is {cur}; {cur} -> {to} is not allowed")
        if _check:
            _check(d)
        d.update(fields)
        d["state"] = to
        d.setdefault("history", []).append({"at": jobs.now_iso(), "from": cur, "to": to, "actor": actor,
                                            "why": why, "pane": pane})
    from .orch_trigger import label                # the caller's pane (G-11 F): looked up outside the lock
    pane = label()
    return update_req(rid, change)


def put_handoff(rid, text) -> str:
    """Store a handoff of REQ `rid` as `handoffs/<n>.md` (n: the next number; never overwritten) -> that relative path. The
    caller holds req.lock (inside `update_req` / `transition`) and has checked the text (`eureka_sleep.check_handoff`)."""
    d = req_dir(rid) / "handoffs"
    n = 1 + max([int(p.stem) for p in d.glob("*.md") if p.stem.isdecimal()] if d.is_dir() else [0], default=0)
    write_file(d / f"{n}.md", text)
    return f"handoffs/{n}.md"


# --- background runs (`orch_reqbg`) -------------------------------------------------------------
def read_bg(rid) -> dict:
    """{name: run record} of REQ `rid` (`bg.json`; {} when it has none)."""
    d = jobs.read_json(req_dir(rid) / "bg.json", {})
    return d if isinstance(d, dict) else {}


def update_bg(rid, change):
    """RMW of bg.json under bg.lock (alone, never with req.lock): `change(runs)` edits {name: record} in place and
    may raise to refuse (nothing written). -> what `change` returned."""
    d = req_dir(rid)
    with jobs.locked(d / "bg.lock"):
        runs = read_bg(rid)
        out = change(runs)
        jobs.write_json(d / "bg.json", runs)
    return out
