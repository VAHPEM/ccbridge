# -*- coding: utf-8 -*-
"""Eureka's files under `~/.ccbridge/eureka/` (0700): goals (`goals/G-<n>/`) and requests (`reqs/REQ-<n>/`).

This module is the only writer of that tree (docs/design/EUREKA.md "Data layout"). Ids come from `ids.json` under `ids.lock` and are never
reused; every read-modify-write of `goal.json` / `req.json` holds that file's own flock (`goal.lock` / `req.lock`); JSON goes through
`jobs.write_json`, text through `write_file` (temp + `os.replace`); appends use O_APPEND under the file's own flock. Lock order: `reqs.lock` ->
`ids.lock` -> `req.lock` (creation); `goal.lock` and `req.lock` alone otherwise. None is ever held with the start lock or task.lock.

Config `store` on (`on()`): the same functions keep all of it in the store's tables (`store_eureka`); a file lock is a row's lock, and only
evidence files and the folders they lie in are under the tree. Texts go by their name in the folder (`text`, `put_text`, `add_text`,
`lock_text`), so no caller opens one itself. `change(d)` runs under that lock in both: it starts no process and asks for none.

REQ states follow `TRANSITIONS`; every change appends `history` {at, from, to, actor, why}."""
import contextlib
import hashlib
import os
import re
from pathlib import Path

from . import config, corehome, jobs, store_freeze
from .eureka_rule import METHODS, RULE_KEYS, check_rule, rule_defaults  # noqa: F401 - the pure rule schema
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


def on():
    """Config `store` is "on" (`tasks.on`)."""
    from . import tasks
    return tasks.on()


def _st():
    from . import store_eureka
    return store_eureka


def here():
    """Whether there may be a goal, a REQ or an idea; no folder is made for the question."""
    return on() or (config.home() / "eureka").is_dir()


def together():
    """What is written within it is saved together or not at all (store on; the files are written one by one)."""
    return _st().transaction() if on() else contextlib.nullcontext()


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
    sub = r / _SUBDIR[kind]
    if on():                    # a folder of evidence keeps its number too
        return _st().next_id(kind, max([_num(p.name, prefix) for p in sub.iterdir()] if sub.is_dir() else [0], default=0))
    with jobs.locked(r / "ids.lock"):
        ids = jobs.read_json(r / "ids.json", {}) or {}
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
    if not (_st().exists(kind, rid) if on() else (root() / _SUBDIR[kind] / rid / f"{kind}.json").is_file()):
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
    try:
        with store_freeze.write(path), open(tmp, "w", encoding="utf-8", opener=lambda p, how: os.open(p, how, 0o600)) as fh:
            fh.write(text)
            os.chmod(tmp, mode)
            fh.flush(), os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _append(path, text):
    """O_APPEND write; the caller holds the file's own flock."""
    with store_freeze.write(path):
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, text.encode("utf-8"))
        finally:
            os.close(fd)


def read_only(path):
    """chmod 0444 (created empty when absent): a locked goal's brief / clarifications, a locked rule."""
    if not Path(path).exists():
        write_file(path, "")
    os.chmod(path, 0o444)


def _file(ident, name) -> Path:
    return (goal_dir(ident) if ident.startswith("G-") else req_dir(ident)) / name


def text(ident, name):
    """The bytes of the text `name` ("brief.md", "rule.json", "handoffs/1.md") of a goal or REQ, None without one."""
    if on():
        got = _st().text(ident, name)
        return None if got is None else got.encode("utf-8")
    p = _file(ident, name)
    return p.read_bytes() if p.is_file() else None


def plain(data) -> str:
    """The bytes of a text as a text file is read: every line end is "\\n"."""
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def put_text(ident, name, body, locked=False):
    """Write the text `name` anew. The caller holds the lock of the goal or REQ (inside `update_goal` / `update_req` / `transition`)."""
    if on():
        _st().put_text(ident, name, body, locked)
    else:
        write_file(_file(ident, name), body, mode=0o444 if locked else 0o600)


def add_text(ident, name, body):
    """Add to the text `name`; the lock as in `put_text`."""
    if on():
        _st().put_text(ident, name, body, add=True)
    else:
        _append(_file(ident, name), body)


def lock_text(ident, name):
    """Nobody changes the text `name` any more (an empty one when there is none)."""
    if on():
        _st().put_text(ident, name, "", locked=True, add=True)
    else:
        read_only(_file(ident, name))


def where(ident, name) -> str:
    """How a message names the text `name` for somebody who wants to read it: its path, or the command that prints it."""
    kind = "goal" if ident.startswith("G-") else "req"
    return f"`ccbridge {kind} show {ident} --file {name}`" if on() else str(_file(ident, name))


SHOWN = re.compile(r"brief\.md|clarifications\.md|rule\.json|analysis\.json|result\.(json|md)|handoffs/[1-9][0-9]{0,8}\.md|observations\.jsonl")


def shown_text(ident, name) -> str:
    """`goal show` / `req show --file NAME`: one text of a goal or REQ. LookupError for another name, or when it has none."""
    if not SHOWN.fullmatch(name or ""):
        raise LookupError(f"{name!r} is no text of a goal or REQ (one of brief.md, clarifications.md, rule.json, analysis.json, result.md, "
                          "result.json, observations.jsonl, handoffs/<n>.md)")
    data = "".join(observations([ident]).get(ident, [])).encode("utf-8") or None if on() and name == "observations.jsonl" else text(ident, name)
    if data is None:
        raise LookupError(f"{ident} has no {name}")
    return data.decode("utf-8", "replace")


# --- goals --------------------------------------------------------------------------------------
def read_goal(gid) -> dict:
    d = _st().read("goal", gid) if on() else jobs.read_json(goal_dir(gid) / "goal.json")
    if not isinstance(d, dict):
        raise LookupError(f"no {gid}")
    return d


def create_goal(doc) -> dict:
    if on():
        return _st().create("goal", corehome.told(doc))
    d = goal_dir(doc["id"])
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    with jobs.locked(d / "goal.lock"):
        jobs.write_json(d / "goal.json", doc)
    return doc


def update_goal(gid, change) -> dict:
    """RMW of goal.json under goal.lock. `change(d)` edits d in place (it may raise to refuse: nothing written; it may
    write the goal's own texts with `put_text` / `add_text`, which run under the same lock)."""
    if on():
        return _st().update("goal", gid, change)
    d = goal_dir(gid)
    with jobs.locked(d / "goal.lock"):
        doc = read_goal(gid)
        change(doc)
        jobs.write_json(d / "goal.json", doc)
    return doc


def all_goals() -> list:
    if on():
        return _st().docs("goal")
    sub = root() / "goals"
    out = [jobs.read_json(p / "goal.json") for p in sub.iterdir()] if sub.is_dir() else []
    return sorted((g for g in out if isinstance(g, dict) and g.get("id")), key=lambda g: _num(g["id"], "G"))


# --- ideas (parked for later; Round 2) -----------------------------------------------------------
def read_idea(iid) -> dict:
    d = _st().read("idea", iid) if on() else jobs.read_json(idea_dir(iid) / "idea.json")
    if not isinstance(d, dict):
        raise LookupError(f"no {iid}")
    return d


def create_idea(doc) -> dict:
    if on():
        return _st().create("idea", corehome.told(doc))
    d = idea_dir(doc["id"])
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    with jobs.locked(d / "idea.lock"):
        jobs.write_json(d / "idea.json", doc)
    return doc


def update_idea(iid, change) -> dict:
    """RMW of idea.json under idea.lock; `change(d)` may raise to refuse (nothing written)."""
    if on():
        return _st().update("idea", iid, change)
    with jobs.locked(idea_dir(iid) / "idea.lock"):
        doc = read_idea(iid)
        change(doc)
        jobs.write_json(idea_dir(iid) / "idea.json", doc)
    return doc


def all_ideas() -> list:
    if on():
        return _st().docs("idea")
    sub = root() / "ideas"
    out = [jobs.read_json(p / "idea.json") for p in sub.iterdir()] if sub.is_dir() else []
    return sorted((i for i in out if isinstance(i, dict) and i.get("id")), key=lambda i: _num(i["id"], "I"))


# --- reqs ---------------------------------------------------------------------------------------
def read_req(rid) -> dict:
    d = _st().read("req", rid) if on() else jobs.read_json(req_dir(rid) / "req.json")
    if not isinstance(d, dict):
        raise LookupError(f"no {rid}")
    return d


def all_reqs(dirs_only=False) -> list:
    """Every REQ, by number. `dirs_only`: pass over plain files in `reqs/` (a `.DS_Store`) instead of raising."""
    if on():
        return _st().docs("req")
    sub = root() / "reqs"
    out = [jobs.read_json(p / "req.json") for p in sub.iterdir() if not dirs_only or p.is_dir()] if sub.is_dir() else []
    return sorted((r for r in out if isinstance(r, dict) and r.get("id")), key=lambda r: _num(r["id"], "REQ"))


def stamps(ids) -> tuple:
    """Store on: the versions of these REQs (None: not there), for who keeps something made from them."""
    return _st().stamps(ids)


@contextlib.contextmanager
def reqs_lock():
    """Creation + idempotency lookup: hold it around `find_by_key` and `create_req` (store on: one transaction, no process started in it)."""
    with _st().reqs_lock() if on() else jobs.locked(root() / "reqs.lock"):
        yield


def find_by_key(key):
    """-> the REQ (not canceled) whose key is `key`, else None. The caller holds `reqs_lock()`."""
    if on():
        return _st().find_by_key(key)
    for r in all_reqs():
        if r.get("key") == key and r.get("state") != "canceled":
            return r
    return None


def create_req(doc) -> dict:
    """Write a new REQ's dir and req.json (doc["id"] from `next_id("req")`). The caller holds `reqs_lock()`."""
    if on():
        return _st().create("req", corehome.told(doc))
    d = req_dir(doc["id"])
    d.mkdir(mode=0o700, parents=True, exist_ok=False)
    with jobs.locked(d / "req.lock"):
        jobs.write_json(d / "req.json", doc)
    return doc


def update_req(rid, change) -> dict:
    """RMW of req.json under req.lock (`updated` stamped). `change(d)` as in `update_goal`."""
    if on():
        return _st().update("req", rid, change, stamp=True)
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
    if on():
        n = 1 + max([int(x[9:-3]) for x in _st().names(rid) if x.startswith("handoffs/")], default=0)
        _st().put_text(rid, f"handoffs/{n}.md", text, locked=True)
        return f"handoffs/{n}.md"
    d = req_dir(rid) / "handoffs"
    n = 1 + max([int(p.stem) for p in d.glob("*.md") if p.stem.isdecimal()] if d.is_dir() else [0], default=0)
    write_file(d / f"{n}.md", text)
    return f"handoffs/{n}.md"


def observe(rid, line):
    """Add one observation (a JSON line) of REQ `rid`; the lock as in `put_text`."""
    if on():
        _st().note(rid, line)
    else:
        _append(req_dir(rid) / "observations.jsonl", line)


def observations(rids, most=None) -> dict:
    """Store on: {REQ id: [its lines, oldest first, the newest `most`]}, in one question."""
    return _st().notes(rids, most)


def files(rid) -> list:
    """The names in the folder of REQ `rid`, with the store on those of its texts too."""
    d = req_dir(rid)
    have = {p.name for p in d.iterdir() if not p.name.endswith(".lock") and ".tmp" not in p.name} if not on() or d.is_dir() else set()
    return sorted(have | ({x.partition("/")[0] for x in _st().names(rid)} if on() else set()))


# --- background runs (`orch_reqbg`) -------------------------------------------------------------
def read_bg(rid) -> dict:
    """{name: run record} of REQ `rid` (`bg.json`; {} when it has none)."""
    if on():
        return _st().runs(rid)
    d = jobs.read_json(req_dir(rid) / "bg.json", {})
    return d if isinstance(d, dict) else {}


def update_bg(rid, change):
    """RMW of bg.json under bg.lock (alone, never with req.lock): `change(runs)` edits {name: record} in place and
    may raise to refuse (nothing written). -> what `change` returned."""
    if on():
        return _st().update_runs(rid, change)
    d = req_dir(rid)
    with jobs.locked(d / "bg.lock"):
        runs = read_bg(rid)
        out = change(runs)
        jobs.write_json(d / "bg.json", runs)
    return out
