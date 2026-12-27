# -*- coding: utf-8 -*-
"""`<home>/askq/phase.json`: what the hook of a pane (`askq_file.look`) tells the phase from, so that it need not import
ccbridge: {"at", "person", "plans": {open plan: {"owner", "repo", "made", "handed": when its newest task was handed out, null}},
"goals": {drafting goal: {"owner", "repo"}}, "made": {owner: when it last made a plan or goal}, "stale"?: why it is old}.

Written anew, from all dossiers, when a plan or goal is made or closed, a plan changes its owner, or a task is handed out
or linked: only while the setting `ask_queue` is on (nothing else reads it). Nothing here ever fails the command it is
part of: a file that could not be renewed says so in `stale`, and the hook then uses the last phase it knew."""
import contextlib
import os
import time

from . import askq_file, config, store_freeze

QUEUED = ("queued", "waiting_req")      # handed out, no job yet


def check_config(cfg):
    """`config.validate`: `ask_queue` is "on" or "off" (true / false count as these). -> cfg."""
    v = {True: "on", False: "off"}.get(cfg["ask_queue"], cfg["ask_queue"]) if isinstance(cfg["ask_queue"], (bool, str)) else None
    if v not in ("on", "off"):
        raise SystemExit("ccbridge: ask_queue must be on or off")
    cfg["ask_queue"] = v
    return cfg


def _handed(d):
    return bool(d.get("jobs")) or d.get("status") in QUEUED


def _plans():
    from . import orch_owner, tasks
    plans, members = {}, []
    for t in tasks.all_tasks():
        d = t.data
        if d.get("mode") != "plan":
            members.append(d)
        elif t.status() not in tasks.FINAL:
            plans[t.id] = {"owner": orch_owner.derived_owner(t)[0], "repo": _real(d.get("repo") or d.get("workdir")),
                           "made": d.get("created_ts"), "handed": None}
    for d in members:
        p = plans.get(orch_owner.plan_id_of(d)) if _handed(d) else None
        if p:
            p["handed"] = max(p["handed"] or 0, d.get("queued_ts") or d.get("created_ts") or 1)
    return plans


def _real(repo):
    return os.path.realpath(repo) if repo else ""


def _goals():
    from . import eureka_store, repoid_now
    return {g["id"]: {"owner": g.get("owner") or "", "repo": _real(repoid_now.of(g))} for g in eureka_store.all_goals()
            if g.get("state") == "drafting"}


def refresh(made=None):
    """Write phase.json anew; `made`: the owner of a plan or goal that was just created. Never raises."""
    try:
        if config.load()["ask_queue"] != "on":
            return
        from . import orch_ident
        home = config.refuse_forbidden_home("the question queue")
        with store_freeze.write(askq_file.root(home)), askq_file.locked(home, name="phase.lock"):
            path = os.path.join(askq_file.root(home), "phase.json")
            try:
                was = askq_file.read(path) or {}
            except ValueError:
                was = {}
            new = dict(was.get("made") if isinstance(was.get("made"), dict) else {}, **({made: time.time()} if made else {}))
            try:
                doc = {"at": time.time(), "person": orch_ident.person(), "plans": _plans(), "goals": _goals(), "made": new}
            except Exception as e:  # noqa: BLE001 - the store is away, a dossier cannot be read
                doc = dict(was, made=new, stale=f"{type(e).__name__}: {e}"[:300])
            askq_file.write(path, doc)
    except (Exception, SystemExit):  # noqa: BLE001 - never the command's failure
        path = os.path.join(askq_file.root(config.home()), "phase.json")
        with contextlib.suppress(Exception), store_freeze.write(path):  # an old file must not pass for a new one; frozen: it is not old
            os.unlink(path)


def handed(got):
    """A task was handed out, or waits in the queue for its start. -> `got`."""
    refresh()
    return got


def plan_made(p):
    """Plan `p` is new: the pane's count starts again, and its questions without a plan are this plan's now. -> lines."""
    owner, out = p.data.get("owner"), []
    refresh(made=owner)
    try:
        from . import askq
        got = askq.take_over(p, owner)
        out = [f"questions for Ve now of this plan: {', '.join(got)}"] if got else []
    except Exception as e:  # noqa: BLE001 - the plan exists; `ask note --plan` moves them
        out = [f"WARNING: the queued questions could not be moved to this plan: {type(e).__name__}: {e}"]
    return out


def closed(t):
    """Dossier `t` is finished or abandoned: the open questions of a plan, or of a task without one, are withdrawn. -> lines that say so."""
    from . import orch_owner
    what = "plan" if t.data.get("mode") == "plan" else "task"
    if what == "task" and orch_owner.plan_id_of(t.data):
        return []
    try:
        from . import askq
        gone = askq.plan_closed(t)
        out = [f"question {e['id']} withdrawn, its {what} is closed: {askq.short(e)}" for e in gone]
        if out:
            t.log_decision("ask", t.id, "\n".join(out), f"the {what} is closed")
    except Exception as e:  # noqa: BLE001 - the plan is closed all the same
        out = [f"WARNING: its open questions for Ve could not be withdrawn: {type(e).__name__}: {e}"]
    if what == "plan":
        refresh()
    return out
