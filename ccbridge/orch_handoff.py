# -*- coding: utf-8 -*-
"""Hand an orphan plan to a NEW orchestrator pane (`plan orphans`, `plan handoff`; Restart all's adopt list).

- `orphans()`: the plans `orch_owner.orphans` finds (all repos), each with `suggest`: its owner is a pane
  (`<repo>/p<N>`, `<repo>/eureka`) whose host is gone (`ps` failed: no), whatever its age; an `app:*` owner (its chat
  survives a restart), `legacy-unknown` and others: never.
- `handoff(plan, by)`: an orphan plan of a Terminal repo gets a NEW Claude Code pane in the first free slot 1-5 (no live
  host, not in the intended-running record), started through `termsess.start` (the Terminal tab's and the boot
  restore's path: orchestrator rules, record entry). Its first message goes through the launch argv (`restart`
  mode "summary": a new conversation whose first message is the text; nothing typed): fixed text and validated
  values only. task.json `handoff` {repo, key, pane, by, ts}: a second handoff while that pane lives is refused.
  Logged in decisions.md and the log (kind decision). Pane names: main has no pane-name mechanism yet: none set.
- `handoff --mine PLAN...`, a LIVE owner's plans of one repo to one new pane: `orch_give`, over the seams here.
Lock order: `<orch dir>/handoff.lock`, `adopt.lock` (`--mine`), then the plan's flock (`Task.update`)."""
import datetime
import os
import re
import time

from . import config, jobs, orch_comm, tasks, termclose
from .orch_base import OrchestratorError, refuse_inside_worker

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_BY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/ -]{0,63}$")
TITLE_MAX = 120
SLOTS = range(1, termclose.LIMIT + 1)


def _iso(ts):
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or ts <= 0:
        return None
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def orphans(cfg=None, now=None):
    """[{"plan", "title", "repo", "owner", "last_seen": iso|None, "suggest", "why"}] of every orphan plan."""
    from . import orch_owner
    cfg = config.load() if cfg is None else cfg
    now = time.time() if now is None else now
    from . import orch_ident
    out, hosts = [], None
    for o in orch_owner.orphans(cfg, now=now):
        seen = o.get("last_seen")
        # only a pane owner whose host is gone (an app chat survives a restart: quiet, not gone)
        fresh = orch_ident.is_pane(o.get("owner"))
        if fresh:
            hosts = orch_owner.pane_hosts() if hosts is None else hosts
            fresh = hosts.get(o["owner"], False) is False
        out.append({"plan": o["plan"], "title": o.get("title") or "", "repo": o.get("repo") or "",
                    "owner": o.get("owner") or "", "last_seen": _iso(seen), "suggest": bool(fresh),
                    "why": o.get("why") or ""})
    return out


def orphan_line(o):
    s = "suggested" if o["suggest"] else "not suggested"
    return (f'{o["plan"]} "{o["title"]}" repo {o["repo"]} owner {o["owner"]} last seen {o["last_seen"] or "never"} '
            f'({s}): ccbridge plan handoff {o["plan"]}')


# --- seams (tests replace them) -----------------------------------------------------------------------------------
def terminal_repos():
    """{real path: key} of the Terminal tab's repos (`webterm.repos` over the board's runs root)."""
    from . import webterm
    rows = webterm.repos(config.load()["beacon_runs"])
    return {os.path.realpath(r["path"]): r["key"] for r in rows}


def pane_running(key, repo, pane):
    """True: a live host (or `ps` could not tell) under any key spelling of `repo`; False: none."""
    from . import termrepos, termsess
    for k in dict.fromkeys([key] + termrepos.pane_keys(repo)):
        if termsess.pane_path(k, pane).is_dir() and termsess.status(k, pane).get("state") == "running":
            return True
    return False


def recorded(key, repo):
    """Pane numbers of `repo` in the intended-running record (a stopped one there waits for Restart / boot restore)."""
    from . import termrecord, termrepos
    keys = set([key] + termrepos.pane_keys(repo))
    return {e.get("pane") for e in termrecord.read_record().values()
            if isinstance(e, dict) and (e.get("key") in keys or e.get("repo") == repo)}


def free_slots(key, repo):
    taken = recorded(key, repo)
    return [n for n in SLOTS if n not in taken and not pane_running(key, repo, n)
            and (termclose.exists(key, n) or not termclose.full(key, n))]


def start_pane(key, repo, pane, message):
    from . import termsess
    return termsess.start(key, repo, pane, restart={"mode": "summary", "handoff": message})


def started_ours(key, pane, message):
    """True when the start that launched the pane's host carried `message`: a host someone else started between the
    free-slot check and our start (`termsess.start` -> "running") is not ours. By started.json `first`, or by the argv in
    spec.json, which a host deletes as soon as it has read it."""
    from . import termsess
    d = termsess.pane_path(key, pane)
    spec, started = (jobs.read_json(d / name, None) for name in ("spec.json", "started.json"))
    argv = spec.get("argv") if isinstance(spec, dict) else None
    if isinstance(argv, list) and any(isinstance(a, str) and message in a for a in argv):
        return True
    return isinstance(started, dict) and started.get("first") == termsess.first_mark(message)


def stopped_why():
    """Stop all's refusal while it holds, else None (T1's `stopall`; absent: never stopped)."""
    try:
        from . import stopall
    except ImportError:
        return None
    try:
        held = stopall.stopped()
    except Exception as e:  # noqa: BLE001 - its state unreadable: fail closed
        return f"refused: Stop all's state could not be read ({type(e).__name__})"
    return "refused: Stop all holds every start: run `ccbridge restart-all` first" if held else None


# --- the first message --------------------------------------------------------------------------------------------
def _clean(text, cap):
    from .orch_adopt import clean_text
    return clean_text(text).replace('"', "'")[:cap]


def first_message(plan, title, owner, last_seen, by, again=False):
    """Fixed text + validated values (`plan`: an id; title / owner: one line, control characters stripped, capped).
    `again`: the new pane has the gone owner's own identity (its slot was the only free one): no `plan adopt`."""
    if not _ID.match(plan or ""):
        raise ValueError(f"not a plan id: {plan!r}")
    why = "handed off by Restart all" if by in ("board", "restart-all") else f"handed off by {by}"
    gone = f"(gone since {last_seen or 'an unknown time'})"
    head = (f'[ccbridge] You are again the owner of plan {plan} "{_clean(title, TITLE_MAX)}": its previous '
            f"orchestrator in this pane {gone} ended. Continue it. " if again else
            f'[ccbridge] You take over plan {plan} "{_clean(title, TITLE_MAX)}" from {_clean(owner, 80)} '
            f"{gone}. First run `ccbridge plan adopt {plan} --why \"{why}\"`. ")
    return (head + f"Then read the plan: `ccbridge task show {plan}`, its `plan next` line (`ccbridge plan show {plan}`), "
            "its tasks' dossiers and their open questions. Then run the plan to its end under its rules. "
            "Ask Ve only at the plan's stop conditions.")


# --- handoff ------------------------------------------------------------------------------------------------------
def handoff(plan, by, *, dry_run=False, now=None, after_restart=False):
    """-> {"plan", "repo", "pane", "ok", "why"}. Refusals and failures: ok False, nothing written. `after_restart`
    (dry run only): previews the handoff `restart-all --adopt` makes once its restart cleared Stop all's lock."""
    refuse_inside_worker()
    res = {"plan": plan, "repo": None, "pane": None, "ok": False, "why": ""}
    if not isinstance(by, str) or not _BY.match(by):
        return dict(res, why="refused: `by` must be a short label")
    try:
        p = tasks.resolve(plan)
    except LookupError as e:
        return dict(res, why=f"refused: {e}")
    res["plan"] = p.id
    if p.data.get("mode") != "plan":
        return dict(res, why=f"refused: {p.id} is a task, not a plan")
    from . import orch_person
    try:
        orch_person.refuse(p)
    except OrchestratorError as e:
        return dict(res, why=str(e))
    with jobs.locked(orch_comm._dir() / "handoff.lock"):
        return _handoff(p, by, dry_run, res, time.time() if now is None else now, dry_run and after_restart)


def _handoff(p, by, dry_run, res, now, lock_ends=False):
    from . import orch_ident, orch_owner
    p = tasks.Task(p.dir)                               # read again under the lock
    d, cfg = p.data, config.load()
    if not (d.get("repo") or d.get("workdir")):
        return dict(res, why=f"refused: plan {p.id} names no repo")
    repo = os.path.realpath(d.get("repo") or d.get("workdir"))
    res["repo"] = repo
    if p.status() in tasks.FINAL:
        return dict(res, why=f"refused: plan {p.id} is closed ({p.status()})")
    h = d.get("handoff")
    if isinstance(h, dict) and isinstance(h.get("pane"), int) and isinstance(h.get("key"), str) and not h.get("done"):
        from . import orch_give                         # (`done`: a `--mine` offer that is used up)
        if orch_give.same_host(h) and pane_running(h["key"], h.get("repo") or repo, h["pane"]):
            return dict(res, pane=h["pane"], why=f"refused: plan {p.id} was handed off to "
                        f"{orch_ident.pane_name(os.path.basename(repo), h['pane'])} at {h.get('ts')}, and that pane still runs")
    yes, how = orch_owner.orphaned(p, now, orch_owner.boot_ts(), cfg)
    if not yes:
        return dict(res, why=f"refused: plan {p.id} is not orphaned ({how})")
    stop = None if lock_ends else stopped_why()
    if stop:
        return dict(res, why=stop)
    try:
        key = terminal_repos().get(repo)
    except Exception as e:  # noqa: BLE001 - the Terminal tab's list unreadable: no start
        return dict(res, why=f"refused: the Terminal tab's repos could not be read ({type(e).__name__}: {e})"[:300])
    if not key:
        return dict(res, why=f"refused: {repo} is not a repo of the Terminal tab")
    free = free_slots(key, repo)
    owner = orch_owner.derived_owner(p)[0]
    from .termlaunch import repo_name
    name = repo_name(repo)
    # the gone owner's own slot gives the new pane the owner's identity (`plan adopt`: "already yours"): last choice
    pane = next((n for n in free if orch_ident.pane_name(name, n) != owner), free[0] if free else None)
    if pane is None:
        return dict(res, why=f"no free pane in {repo} (1-5 run or wait to be restored)")
    who = orch_ident.pane_name(name, pane)
    seen = orch_owner.last_seen(owner, p) if orch_ident.valid(owner) else orch_owner.plan_activity(p)
    msg = first_message(p.id, d.get("title") or "", owner, _iso(seen), by, who == owner)
    if dry_run:
        return dict(res, pane=pane, ok=True, why=f"would start {who} for plan {p.id} (dry run)")
    try:
        got = start_pane(key, repo, pane, msg)
    except Exception as e:  # noqa: BLE001 - TermError, OSError: the start failed, nothing recorded
        return dict(res, pane=pane, why=f"pane {who} did not start: {type(e).__name__}: {e}"[:300])
    if got != "running":
        return dict(res, pane=pane, why=f"pane {who} did not start: {got}")
    if not started_ours(key, pane, msg):          # a host someone else started after the free-slot check (review F1)
        return dict(res, pane=pane, why=f"not handed off: pane {who} was started by someone else meanwhile; "
                    "run the handoff again")
    ts = jobs.now_iso()
    p.update(handoff={"repo": repo, "key": key, "pane": pane, "by": by, "ts": ts, "from": owner})
    p.log_decision("handoff", p.id, f"handed off to {who} by {by} (owner was {owner}: {how})", "", attr=False)
    _log(f"Plan \"{_clean(d.get('title') or p.id, 80)}\" had no live orchestrator, so {by} started a new one in "
         f"pane {pane} of {os.path.basename(repo)} to take it over.", repo)
    return dict(res, pane=pane, ok=True, why=f"started {who} for plan {p.id}")


def _log(text, repo):
    try:
        from . import logs
        logs.write(text[:200], repo=repo or None, source="ccbridge", kind="decision")
    except Exception:  # noqa: BLE001 - the log is a view: decisions.md holds the record
        pass
