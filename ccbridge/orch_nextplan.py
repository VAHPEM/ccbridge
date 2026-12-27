# -*- coding: utf-8 -*-
"""What a free pane may do next in its repository (README "A free pane takes the next plan"): `choose`, one read-only look
used by `plan take` (`orch_take`), the Stop hook (`termnext`) and the watch.

- **Candidates**, nearest to its end first: plans nobody holds (`orch_owner.orphans`, its silence limits); plans of a live
  owner that wait (`_waiting`: it holds two or more open plans, this one is neither the one it worked on last nor kept by
  `plan keep`, nothing in it runs, is queued or is in the merge queue, and nothing changed for `next_plan_quiet_min`); then
  goals Ve has locked that nobody began (`goal_state`), oldest first.
- **Left out, each with its reason**: what only waits for Ve, what this pane gave back, what another
  gave back while nothing changed since (`_gave_back`; `plan refuse --clear`), Eureka's, one offered to a pane that
  runs, one that never started.
- **Is a goal begun?** A plan's `goal` (`plan new --goal`) or a REQ's `goal` says so. Work from before that field: a plan
  or task of the repository, closed ones too, that names the goal's id in its title, checklist, spec or decisions, or a plan
  with the goal's title. `claimed` holds a goal for the pane that took it until its plan is there, or its pane is gone.
- **Unreadable records** (`records`, `_whole_files`): a garbled dossier, status, merge queue, pane or REQ file reads elsewhere as an
  empty one, so its plan seems to be nobody's and its owner free. Here nobody is free then and nothing is offered: `Unreadable`.
- **Cheap**: `open_work`, `halted` and `choose` share one `records()` and, inside `watch_round.one()`, one process list.
- `halted`: Ve's pause, Stop all or a usage limit: nothing is offered while one is on."""
import hashlib
import json
import os
import re
import time

from . import config, eureka_store, jobs, orch_adopt, orch_comm, orch_ident, orch_owner, plan_links, repoid, repoid_now, tasks, watch_round, webread
from .orch_base import OrchestratorError

UNKNOWN_STEPS = 10 ** 6         # a plan whose steps cannot be read comes after all others
CLOSED = ("done", "dead_end", "superseded", "rejected", "dropped")      # a step of the ledger that is over
STARTED = ("active", "new", "plan", None)       # task.json `status` of a plan that is under way
_GOAL = re.compile(r"(?<![\w-])G-\d+(?![\w-])", re.I)       # a goal's id in a text
_PRIO = {"high": 0, "normal": 1, "low": 2}


class Unreadable(OrchestratorError):
    """A record that says who owns what cannot be read: nobody is known to be free, no plan to be nobody's."""

    def __init__(self, what):
        super().__init__(f"refused: {what} cannot be read, so it is not known who owns what: nothing is offered until it is repaired")


def _folders():
    """`tasks.all_tasks` of the files; `Unreadable` when the tasks folder or one in it cannot be looked into: that reads as "no task"
    elsewhere. No such folder is no fault on a new home, where nothing was named yet either."""
    from . import names_store
    root, out = config.tasks_dir(), []
    try:
        with os.scandir(root) as it:
            found = sorted(e.name for e in it)
    except FileNotFoundError:
        if os.path.lexists(root) or os.path.lexists(names_store.path()):
            raise Unreadable("the tasks folder")
        return []
    except OSError:
        raise Unreadable("the tasks folder")
    for name in found:
        d = root / name
        try:
            os.stat(d / "task.json")
        except FileNotFoundError:
            if os.path.lexists(d / "task.json") or os.path.islink(d) and not os.path.exists(d):      # a link to nowhere
                raise Unreadable(f"the record of {name}")
            continue
        except NotADirectoryError:              # a file beside the folders
            continue
        except OSError:
            raise Unreadable(f"the record of {name}")
        out.append(tasks.Task(d))
    return out


def records():
    """Every dossier, each readable (an object with its id and status, an owner that is text), else `Unreadable`."""
    out = tasks.all_tasks() if tasks.on() else _folders()
    for t in out:
        try:
            d = t.data
        except (OSError, RecursionError):
            d = None
        if not isinstance(d, dict) or not all(isinstance(d.get(k), str) and d[k] for k in ("id", "status")) \
                or not isinstance(d.get("owner"), (str, type(None))):
            raise Unreadable(f"the record of {t.id}")
    return out


def _garbled(path):
    """Is `path` there, but no JSON object?"""
    try:
        return not isinstance(watch_round.load(path), dict)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True


def _whole_files():
    """`Unreadable` when a file that tells of owners, merges or REQs is garbled. Store on: only the panes' are files."""
    from . import mergeq
    home, files = config.home(), []
    if not tasks.on():
        files = [orch_comm.root() / "status.json"] + [mergeq.qdir(n) / "state.json" for n in mergeq.names()]
        files += sorted((home / "eureka" / "reqs").glob("*/req.json"))
    for f in files:
        if _garbled(f):
            raise Unreadable(f"{f.parent.name}/{f.name}")
    seen = orch_comm._kv().read(orch_comm.STATUS) if orch_comm._db() else jobs.read_json(orch_comm.root() / "status.json", {})
    if not isinstance(seen, (dict, type(None))) or not all(
            isinstance(v, dict) and isinstance(v.get("last_seen"), (int, float, type(None))) for v in (seen or {}).values()):
        raise Unreadable("the record of who acted when (orch/status.json)")
    for f in sorted((home / "term").glob("*/state.json")):
        if _garbled(f) and not orch_ident.pane_of_dir(f.parent):        # one whose name is known: `orch_owner.pane_hosts` says None
            raise Unreadable(f"the state of the pane in term/{f.parent.name}")


def halted(cfg, every=None, repo=None):
    """Why nothing is offered now (Stop all, a pause, a usage limit; `repo`: one of its Claude account), None: nothing holds."""
    from . import accountlimit, orch_board, pause, stopall
    why = (stopall.line() or "Stop all is on") if stopall.stopped() else pause.peek(cfg)
    if why:
        return why
    with watch_round.one():                     # the jobs' liveness from one process list
        waits = orch_board.usage_waits(cfg, every)
    waits = accountlimit.behind(waits, repo) if repo else waits
    return f"{waits[0]['id']} waits for the usage limit" if waits else None


def is_pane(me):
    """Is `me` a repository's Claude pane (1-6)? Not Eureka's, the Overview's, an app chat or a shell."""
    return bool(me) and orch_ident.is_pane(me) and not me.endswith("/eureka") and not orch_ident.is_overview(me)


def open_work(me, every=None):
    """The open plans and tasks `me` owns: with one, it is not free. May raise `Unreadable`."""
    with watch_round.one():
        return [t for t in (records() if every is None else every)
                if t.status() not in tasks.FINAL and orch_owner.effective_owner(t) == me]


class _Look:
    """One look at the board: the tasks, panes, merge queue and REQs are read once."""

    def __init__(self, cfg, me, repo, now, every=None):
        self.cfg, self.me, self.repo, self.now = cfg, me, repoid.main(repo), now
        self.every = records() if every is None else every
        _whole_files()
        self.by_id = {t.id: t for t in self.every}
        self.parts = {}                                  # plan id -> its tasks and reviews, closed ones too
        for t in self.every:
            pid = None if t.data.get("mode") == "plan" else orch_owner.plan_id_of(t.data)
            if pid:
                self.parts.setdefault(pid, []).append(t)
        self.seen, self.hosts, self.boot = orch_comm.statuses(), orch_owner.pane_hosts(), orch_owner.boot_ts()
        self._merging = self._reqs = self._named = None

    def merging(self):
        if self._merging is None:
            from . import orch_merge
            self._merging = orch_merge.merge_pending()
        return self._merging

    def reqs(self):
        if self._reqs is None:
            self._reqs = eureka_store.all_reqs()
        return self._reqs

    def named(self):
        """{goal id: the first task of the repository that names it in its title or texts}; every text is read once."""
        if self._named is None:
            self._named = {}
            for t in self.every:
                if self.here(t.data):
                    for text in [t.data.get("title")] + [t.read(f) for f in ("checklist.md", "spec.md", "decisions.md")]:
                        for gid in _GOAL.findall(text or ""):
                            self._named.setdefault(gid.upper(), t.id)
        return self._named

    def here(self, d):
        return bool(d.get("repo")) and repoid.main(d["repo"]) == self.repo

    def members(self, p):
        """Every task of plan `p`: its own, their reviews, and those a step links."""
        out = {t.id: t for t in self.parts.get(p.id, ())}
        out.update((i, self.by_id[i]) for i in plan_links.ids(p.data.get("links")) if i in self.by_id)
        return list(out.values())

    def graph(self, p):
        run = p.data.get("beacon_run")
        return webread.read_graph(os.path.join(run, "graph.json")) if run else None

    def changed(self, p):
        """When something of plan `p` changed last: the plan, a step of it, or one of its tasks."""
        ts = [orch_owner.plan_activity(t) for t in [p] + self.members(p)]
        last = (self.graph(p) or {}).get("last") or {}
        ts, idle = max(ts + [float(last.get("ts") or 0)]), p.data.get("idle")
        try:                                    # a keep or a refusal is no work (`orch_adopt.aside`)
            return float(idle["active"]) if isinstance(idle, dict) and ts <= idle["until"] else ts
        except (KeyError, TypeError, ValueError):
            return ts

    def alive(self, o):
        """Does the orchestrator `o` live: its pane's host runs, or the app acted in time?"""
        if not orch_ident.valid(o) or orch_ident.is_unknown(o):
            return False
        if orch_ident.is_pane(o):
            return self.hosts.get(o) is True
        last = orch_owner.last_seen(o, seen=self.seen)
        return last is not None and last >= (self.boot or 0) \
            and self.now - last <= float(self.cfg.get("orphan_app_silence_min", 60)) * 60


def activity(cfg, me, p, every=None):
    """`_Look.changed` of plan `p` for a command that is about to write on it. May raise `Unreadable`."""
    with watch_round.one():
        return _Look(cfg, me, p.data.get("repo") or "", time.time(), every).changed(p)


# --- a plan -------------------------------------------------------------------------------------------------------------
def open_steps(look, p):
    """[(step id, waits for Ve?)] of plan `p`'s open steps, None when its ledger cannot be read. A step waits for Ve when
    its linked task has a question for Ve, or an open question of the ledger is about it."""
    g = look.graph(p)
    if not g or g.get("nodes") is None:
        return None
    asked = {str(q.get("node") or "").partition(".")[0] for q in g.get("questions") or ()}
    links, out = p.data.get("links"), []
    for n in g["nodes"]:
        if n["status"] not in CLOSED:
            ts = [look.by_id[i] for i in plan_links.of(links, n["id"]) if i in look.by_id]
            out.append((n["id"], n["id"] in asked or any(t.status() not in tasks.FINAL and t.data.get("needs_ve") for t in ts)))
    return out


def _gave_back(d, me, holds):
    """Why the plan or goal `d` that a pane gave back is not offered to `me`, None: it may be. A pane's own refusal stays; another's hides
    it while `holds(record)`: nothing changed since."""
    r = d.get("refused")
    r = {k: v for k, v in r.items() if isinstance(v, dict)} if isinstance(r, dict) else {}
    for who in sorted(r, key=lambda k: k != me):
        if who == me or holds(r[who]):
            why = orch_adopt.clean_text(r[who].get("why")) or "no reason"
            return f"this pane gave it back: {why}" if who == me else f"{who} gave it back, and nothing changed since: {why}"
    return None


def goal_sum(g):
    """What goal `g` says, as a short sum: another one means that it changed since a refusal."""
    doc = {k: v for k, v in g.items() if k not in ("refused", "claimed")}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _never(look, p, steps):
    """Why nobody is offered plan `p`, whoever holds it, None when it may be."""
    d = p.data
    back = _gave_back(d, look.me, lambda r: isinstance(r.get("at"), (int, float)) and look.changed(p) <= r["at"])
    if back:
        return back
    if d.get("status") not in STARTED:
        return f"it is {d.get('status')}, not under way"
    if d.get("req") or orch_owner.derived_owner(p)[0].endswith("/eureka"):
        return "it belongs to Eureka"
    if d.get("needs_ve"):
        return "it waits for Ve's answer"
    if steps and all(ve for _i, ve in steps):
        return "every open step waits for Ve's answer"
    work = [t for t in look.members(p) if t.status() not in tasks.FINAL]
    if not steps and work and all(t.data.get("needs_ve") for t in work):
        return "every open task waits for Ve's answer"
    to = _offered_to(look, p)
    return f"it is offered to {to}" if to else None


def _offered_to(look, p):
    """The other pane that was started for plan `p`, still runs and may adopt it, else None."""
    from . import orch_give
    h = p.data.get("handoff")
    if not isinstance(h, dict) or h.get("done") or not h.get("pane"):
        return None
    if orch_give._offer_of(p):
        to = orch_give._waits(p) if orch_give.same_host(h) else None
    else:                                       # an orphan's handoff names its slot only
        to = orch_ident.pane_name(os.path.basename(os.path.realpath(p.data.get("repo") or "")), h["pane"])
        to = to if orch_owner.derived_owner(p)[0] == h.get("from") else None
    return to if to and to != look.me and look.hosts.get(to, False) is not False else None


def _waiting(look, p, held):
    """-> (may it be taken from its live owner?, why). `held`: the owner's open plans."""
    d, quiet = p.data, float(look.cfg.get("next_plan_quiet_min", 30)) * 60
    o = orch_owner.derived_owner(p)[0]
    if o == look.me:
        return False, "it is this pane's own"
    if not look.alive(o):
        return False, f"its owner {o} is silent, but not for long enough yet"
    if len(held) < 2:
        return False, f"it is the only plan of {o}"
    if isinstance(d.get("keep"), dict) and d["keep"].get("by") == o:         # a former owner's does not count
        return False, f"{o} keeps it: {orch_adopt.clean_text(d['keep'].get('why'))}"
    if max(held, key=lambda x: (look.changed(x), x.id)).id == p.id:
        return False, f"{o} worked on it last"
    for t in look.members(p):
        if t.id in look.merging():
            return False, f"{t.id} is in the merge queue"
        if t.status() in ("running", "queued"):
            return False, f"{'the review ' if t.data.get('review_of') else ''}{t.id} is {t.status()}"
        if t.last_job and t.last_job.status() == "unknown":
            return False, f"the last job of {t.id} cannot be read"
    age = look.now - look.changed(p)
    if age < quiet:
        return False, f"it changed {orch_owner.age(age)} ago"
    return True, f"{o} holds {len(held)} plans, and nothing happened in this one for {orch_owner.age(age)}"


def _born(d):
    return float(d.get("created_ts") or orch_owner.epoch(d.get("created")) or 0)


def _plans(look):
    """-> (candidates, left out) of the repository's open plans."""
    orphans = {o["plan"]: o for o in orch_owner.orphans(look.cfg, repo=look.repo, now=look.now, every=look.every, hosts=look.hosts, seen=look.seen)}
    person, held, took, left = orch_ident.person(), {}, [], []
    plans = [t for t in look.every if t.data.get("mode") == "plan" and t.status() not in tasks.FINAL]
    for p in plans:
        held.setdefault(orch_owner.derived_owner(p)[0], []).append(p)
    for p in plans:
        d = p.data
        if not look.here(d):
            continue
        o, steps = orch_owner.derived_owner(p)[0], open_steps(look, p)
        whose = orch_ident.person_of(o)
        row = {"kind": "plan", "id": p.id, "title": d.get("title") or "", "owner": o,
               "steps": None if steps is None else len(steps), "orphan": p.id in orphans}
        why = f"it is {whose}'s" if whose != person else _never(look, p, steps)
        if why:
            left.append(dict(row, why=why))
            continue
        ok, why = (True, orphans[p.id]["why"]) if row["orphan"] else _waiting(look, p, held[o])
        if ok:
            rank = (UNKNOWN_STEPS if steps is None else len(steps), _PRIO.get(d.get("priority"), 1), _born(d), p.id)
            took.append((rank, dict(row, why=why)))
        else:
            left.append(dict(row, why=why))
    return [r for _rank, r in sorted(took, key=lambda x: x[0])], left


# --- a goal -------------------------------------------------------------------------------------------------------------
def goal_work(look, g):
    """What shows that goal `g` has been begun, None: nothing does (module docstring)."""
    gid = g["id"]
    for t in look.every:
        if t.data.get("goal") == gid:
            return f"{t.id} was made for it"
    for r in look.reqs():
        if r.get("goal") == gid:
            return f"{r['id']} was made for it"
    title = " ".join((g.get("title") or "").split()).casefold()
    for t in look.every:
        if t.data.get("mode") == "plan" and title and look.here(t.data) \
                and " ".join((t.data.get("title") or "").split()).casefold() == title:
            return f"{t.id} has its title"
    by = look.named().get(gid.upper())
    return f"{by} names it" if by else None


def claimed_by(look, g):
    """Who holds goal `g` before its plan is there, None: nobody, or a pane that has gone."""
    c = g.get("claimed")
    who = c.get("by") if isinstance(c, dict) else None
    return who if who and (who == look.me or look.alive(who)) else None


def goal_state(look, g):
    """-> (may it be taken?, why)."""
    back = _gave_back(g, look.me, lambda r: r.get("sum") == goal_sum(g))
    if back:
        return False, back
    if g.get("state") != "locked" or g.get("superseded_by"):
        return False, f"it is {'superseded' if g.get('superseded_by') else g.get('state')}"
    who = claimed_by(look, g)
    if who and who != look.me:
        return False, f"{who} makes its plan"
    begun = goal_work(look, g)
    if begun:
        return False, begun
    return True, "this pane took it and has not made its plan yet" if who else "Ve locked it, and nothing was begun"


def _goals(look):
    took, left = [], []
    for g in eureka_store.all_goals():
        if repoid_now.of(g) != look.repo:
            continue
        ok, why = goal_state(look, g)
        row = {"kind": "goal", "id": g["id"], "title": g.get("title") or "", "owner": claimed_by(look, g), "why": why}
        if ok:
            took.append(((orch_owner.epoch(g.get("locked_at")) or 0.0, g["id"]), row))
        else:
            left.append(row)
    return [r for _rank, r in sorted(took, key=lambda x: x[0])], left


def choose(cfg, me, repo, now=None, every=None):
    """-> (candidates in order, left out): [{"kind": "plan" | "goal", "id", "title", "owner", "why"; a plan also "steps" (how
    many are open, None: not known) and "orphan"}] for the pane `me` of `repo`. A goal it has taken already comes first: it
    is its own work. `every`: the `records()` read just before. Read-only; may raise `Unreadable`."""
    with watch_round.one():                     # one process list, each file read once
        look = _Look(cfg, me, repo, time.time() if now is None else now, every)
        plans, left = _plans(look)
        goals, more = _goals(look)
    own = [g for g in goals if g["owner"] == me]
    return own + plans + [g for g in goals if g["owner"] != me], left + more


def first(cfg, me, repo, every=None):
    """The first candidate for the free pane `me`, None: there is none, or nothing is offered now (`halted`)."""
    with watch_round.one():                     # `halted` asks for the jobs, `choose` for the hosts: the same process list
        return None if halted(cfg, every, repo) else next(iter(choose(cfg, me, repo, every=every)[0]), None)


def line(c):
    """A candidate, or what was left out, as one line of text."""
    steps = "" if c["kind"] == "goal" else ", open steps not known" if c["steps"] is None else f", {c['steps']} open step(s)"
    return f"{c['kind']} {c['id']} \"{orch_adopt.clean_text(c['title'])[:80]}\"{steps}: {c['why']}"
