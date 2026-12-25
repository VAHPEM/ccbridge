# -*- coding: utf-8 -*-
"""The plan of a REQ, and its name in front of it (Ve, 17 Dec 2026: "P1: REQ...", else nobody can tell which work a REQ
belongs to). `Plans(reqs).name(req)` -> "P21" (a plan of another repo: "ccbridge P21", as `names` shows it), the goal id
("G-11") when no plan is found, else None; `label(req)` -> "P21: REQ-57: <title>" (`req_titles.req_label` alone
without a plan or a goal). First hit wins:

1. the REQ's own `plan` field (`req new --plan`; a follow-up inherits it);
2. the plan whose `decisions.json` has a step of kind `req` with this id; several: the EARLIEST `at` (a later plan
   citing the REQ does not rename it). Only the `req` field counts, never `reason` / `why` text;
3. `from_task`: that task when it is a plan, else its plan (P0 / REQ tasks: none);
4. the follow-up chain: the plan of `follow_up_of`, back to the first REQ, then forward (a REQ that follows this one),
   by steps 1-3 for each REQ. A plan step's marker is overwritten when a follow-up takes the step over, so the chain
   is what still names the first REQs. Cycles end the walk;
5. the REQ's goal id.

Cost: a plan's decisions.json is opened only when its (mtime_ns, size, ino) changed (a poll with nothing changed
stats them, opens none); a broken file or store counts as "no marker", never a failed view. Standard library only."""
import itertools
import json
import os
import threading
from datetime import datetime

from . import config, names, names_store, repoid, tasks
from .req_titles import req_label

_lock = threading.Lock()
_best = None                # (the markers' identities, {req id: plan id}) of the last look
_serial = itertools.count(1)  # one number per read of a decisions.json: never repeats
_marks = {}               # plan id -> ((mtime_ns, size, ino) | store on: the hash of `store_plans.marked` | None, {req id: (at sort key, at)})


def _sig(p):
    try:
        st = os.stat(p)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _when(at):
    """A sort key for a marker's `at` ("2026-12-08T18:56:44+0700"): the instant; unreadable: last."""
    try:
        return datetime.strptime(at, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return float("inf")


def _read_marks(p):
    try:
        with open(p, encoding="utf-8") as f:
            return _req_marks(json.load(f)["steps"])
    except (OSError, ValueError, UnicodeDecodeError, KeyError, TypeError, AttributeError):
        return {}


def _stored(tid):
    return tasks.store_plans().marks(tasks.Task(config.tasks_dir() / tid))


def _req_marks(steps):
    """{REQ id: (at sort key, at)} of a plan's markers."""
    try:
        out = {}
        for e in steps.values():
            if isinstance(e, dict) and e.get("kind") == "req" and isinstance(e.get("req"), str):
                at = e.get("at") if isinstance(e.get("at"), str) else ""
                key = (_when(at), at)
                if e["req"] not in out or key < out[e["req"]]:
                    out[e["req"]] = key
        return out
    except (TypeError, AttributeError):
        return {}


def _plan_marks(tid, base, revs):
    p = base / tid / "decisions.json"
    sig = _sig(p) if revs is None else revs.get(tid)
    with _lock:
        hit = _marks.get(tid)
        if hit is None or hit[0] != sig:
            hit = (sig, {} if not sig else _read_marks(p) if revs is None else _req_marks(_stored(tid)), next(_serial))
            _marks[tid] = hit
        return hit[1], hit[2]


def _earliest(plan_ids):
    """{req id: plan id} of the earliest marker, kept while no plan's decisions.json changed (one stat per plan;
    store on: one query for all)."""
    global _best
    base = config.tasks_dir()
    revs = tasks.store_plans().marked() if tasks.on() else None
    per = [(tid,) + _plan_marks(tid, base, revs) for tid in plan_ids]
    stamp = tuple((tid, n) for tid, _m, n in per)
    with _lock:
        if _best is not None and _best[0] == stamp:
            return _best[1]
    best = {}
    for tid, marks, _n in per:
        for r, key in marks.items():
            if r not in best or (key, tid) < best[r]:
                best[r] = (key, tid)
    out = {r: v[1] for r, v in best.items()}
    with _lock:
        _best = (stamp, out)
    return out


def forget():
    """Drop the kept markers (tests)."""
    global _best
    with _lock:
        _marks.clear()
        _best = None


def _order(r):
    """Follow-ups by number, not text (REQ-9 before REQ-10)."""
    tail = str(r.get("id") or "").rsplit("-", 1)[-1]
    return (int(tail) if tail.isdigit() else 0, str(r.get("id")))


class Plans:
    """Plan lookups over one list of REQ docs (`eureka_names.all_reqs()` by default); build once per view."""

    def __init__(self, reqs=None):
        if reqs is None:
            from . import eureka_names
            reqs = eureka_names.all_reqs()
        self.by_id = {r["id"]: r for r in reqs if isinstance(r, dict) and isinstance(r.get("id"), str)}
        self._info = None
        self._marked = None
        self._repos = None
        self._memo = {}

    def info(self):
        if self._info is None:
            try:
                self._info = names.index()["info"]
            except Exception:  # noqa: BLE001 - a broken store: no plan, never a failed view
                self._info = {}
        return self._info

    def _plan_ids(self):
        return [t for t, i in self.info().items() if i.get("kind") == "plan"]

    def _first_marker(self, rid):
        """The plan with the earliest marker of kind req for `rid`, else None."""
        if self._marked is None:
            self._marked = _earliest(self._plan_ids())
        return self._marked.get(rid)

    def _plan_of_task(self, tid):
        i = self.info().get(tid)
        if not i:
            return None
        if i.get("kind") == "plan":
            return tid
        if not i.get("plan") or i["plan"] == "P0":
            return None
        return next((t for t, p in self.info().items() if p.get("kind") == "plan" and p.get("rk") == i.get("rk")
                     and p.get("plan") == i["plan"]), None)

    def _own(self, r):
        """Steps 1-3 for one REQ: the plan id or None."""
        stored = r.get("plan")
        if isinstance(stored, str) and self.info().get(stored, {}).get("kind") == "plan":
            return stored
        hit = self._first_marker(r["id"])
        if hit:
            return hit
        ft = r.get("from_task")
        return self._plan_of_task(ft) if isinstance(ft, str) and ft else None

    def plan_id(self, r):
        """The plan id of REQ `r` (steps 1-4), or None."""
        rid = r["id"]
        if rid in self._memo:
            return self._memo[rid]
        out = self._own(r) or self._chain(r)
        self._memo[rid] = out
        return out

    def _chain(self, r):
        seen, cur = {r["id"]}, r
        while True:                                    # back: the REQ followed, up to the first
            up = self.by_id.get(cur.get("follow_up_of")) if isinstance(cur.get("follow_up_of"), str) else None
            if up is None or up["id"] in seen:
                break
            seen.add(up["id"])
            cur = up
            if (hit := self._own(up)):
                return hit
        kids = {}
        for x in self.by_id.values():
            if isinstance(x.get("follow_up_of"), str):
                kids.setdefault(x["follow_up_of"], []).append(x)
        todo, seen = [r["id"]], {r["id"]}
        while todo:                                    # forward: the REQs that follow it, level by level
            nxt = []
            for rid in todo:
                for k in sorted(kids.get(rid, []), key=_order):
                    if k["id"] in seen:
                        continue
                    seen.add(k["id"])
                    if (hit := self._own(k)):
                        return hit
                    nxt.append(k["id"])
            todo = nxt
        return None

    def _same_repo(self, r, i):
        """The REQ and the plan are of one repo: by identity (`names_store.Repos().key`, which follows renames), the
        folder's name when that cannot be told."""
        try:
            if self._repos is None:
                self._repos = names_store.Repos()
            if i.get("rk"):                                  # both identities known: they decide
                return self._repos.key(r["repo"], r.get("created_ts")) == i["rk"]
        except Exception:  # noqa: BLE001 - the names below
            pass
        return repoid.name(os.path.realpath(r["repo"])) == i.get("repo")

    def name(self, r):
        """"P21" / "ccbridge P21" (a plan of another repo) / the goal id / None."""
        try:
            tid = self.plan_id(r)
            i = self.info().get(tid) if tid else None
            if i:
                same = not isinstance(r.get("repo"), str) or not r["repo"] or self._same_repo(r, i)
                return i["plan"] if same else f"{i['repo']} {i['plan']}"
        except Exception:  # noqa: BLE001 - a view never fails on a plan
            pass
        g = r.get("goal")
        return g if isinstance(g, str) and g else None

    def label(self, r, mark=""):
        """"P21: REQ-57: <title>"; `mark` ("✓ ") goes before the REQ id: "P18: ✓ REQ-56: <title>"."""
        p = self.name(r)
        return (f"{p}: " if p else "") + mark + req_label(r)


def label(r, plans=None, mark=""):
    """The display label of REQ doc `r` (every view that names a REQ); `plans`: a `Plans` built once per view."""
    return (plans or Plans()).label(r, mark)


def for_new(plan, repo, prev):
    """The plan id `req new` stores: `--plan` checked (a known plan task, else OrchestratorError: refused), else the
    stored plan of the REQ it follows (`prev`, a REQ id), else None."""
    from . import eureka_store, tasks
    from .orch_base import OrchestratorError
    if plan:
        try:
            t = tasks.resolve(plan)
        except LookupError as e:
            raise OrchestratorError(f"refused: --plan {plan}: {e}")
        if t.data.get("mode") != "plan":
            raise OrchestratorError(f"refused: --plan {plan} is a task, not a plan (a plan: P<n>)")
        return t.id
    stored = eureka_store.read_req(prev).get("plan") if prev else None
    return stored if isinstance(stored, str) and stored else None


def hint(doc):
    """[one line] when the new REQ `doc` finds no plan (a goal in its name is not one): how to link it; else []."""
    from . import eureka_names
    try:
        others = [r for r in eureka_names.all_reqs() if r.get("id") != doc["id"]]
        if Plans(others + [doc]).plan_id(doc):
            return []
    except Exception:  # noqa: BLE001 - a hint never fails `req new`
        return []
    return [f"{doc['id']} has no plan in its name: link it with `ccbridge plan decide <plan> <step> --req {doc['id']} --why ..`, "
            "or create REQs with `ccbridge req new --plan P<n>`"]


def existing(found, plan, asked=True):
    """[one line] about `--plan` on a REQ that already exists: stored when it had none, else why it was not.
    `plan` = the id `for_new` returned (what is stored and printed); `asked` = a `--plan` was typed (else silent)."""
    if not plan or not asked:
        return []
    from . import eureka_store
    try:
        have = found.get("plan")
        if isinstance(have, str) and have:
            return [] if have == plan else [f"{found['id']} already has plan {have}: --plan {plan} was not stored "
                                            f"(`ccbridge plan decide <plan> <step> --req {found['id']} --why ..` links another)"]
        got = eureka_store.update_req(found["id"], lambda d: d.update(plan=plan) if not d.get("plan") else None)
        found.update(plan=got.get("plan"))
        if got.get("plan") != plan:                  # another caller's plan came first, under the REQ's lock
            return [f"{found['id']} already has plan {got.get('plan')}: --plan {plan} was not stored "
                    f"(`ccbridge plan decide <plan> <step> --req {found['id']} --why ..` links another)"]
        return [f"{found['id']} had no plan: --plan {plan} stored"]
    except Exception as e:  # noqa: BLE001 - never fails `req new`
        return [f"{found['id']}: --plan {plan} was not stored ({e})"]
