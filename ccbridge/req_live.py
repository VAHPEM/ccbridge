# -*- coding: utf-8 -*-
"""What a sleeping REQ's Eureka is doing while no pane exists (Ve, 17 Dec 2026: "đang hoạt động" yet marked waiting).
`scan(reqs)` -> {req id: {"running": [names], "queued": [names], "unsure": bool}} for the REQs of `reqs` that sleep
(`eureka_sleep.asleep`): only the sleeping REQs' own tasks (req.json `tasks`, never `tasks.all_tasks()`) and at most one `ps` per call. `mark(r, found)` -> the mark of
one REQ and `owner_mark(rs, found)` the owner's (working > queued > waiting > asleep):
- working: asleep and a `--req` task has a job running, or a `req bg` run is live; names in "running" ("REQ-57 · T2");
- queued: asleep and only queued tasks; - asleep: asleep and nothing of it runs;
- waiting: awake (it waits for its pane: a slot, memory, the scheduler) or a run that could not be looked at.
`eureka_sleep._sources` words the same facts for the sleep record; here they are read only, never written. Any failure
reads as "could not look": never shown as asleep. Standard library only."""
from . import eureka_sleep

ORDER = ("working", "queued", "waiting", "asleep")      # the owner's mark: the first one any REQ has


def _task_name(t, rid):
    from . import names
    try:
        i = names.index()["info"].get(t.id)
        n = i.get("task") if i else None
    except Exception:  # noqa: BLE001 - the id then
        n = None
    return f"{rid} · {n or t.id}"


def _tasks(rid, doc, f):
    """Fill `f` from the tasks the REQ's own req.json lists (`orch_reqs.link_task`): a gone one is not running, one that
    cannot be read is "could not look". Never `tasks.all_tasks()` (1,000+ dirs per poll)."""
    from . import config, tasks
    ids = doc.get("tasks")
    for tid in ids if isinstance(ids, list) else []:
        if not isinstance(tid, str) or not tid or "/" in tid or tid.startswith("."):
            f["unsure"] = True
            continue
        d = config.tasks_dir() / tid
        if not tasks.on() and not (d / "task.json").exists():
            continue                                    # gone
        try:
            t = tasks.Task(d)
            if tasks.on() and not t.data:
                continue                                # gone
            if not t.data:
                raise ValueError("unreadable task.json")
            st = t.status()
        except Exception:  # noqa: BLE001 - could not look
            f["unsure"] = True
            continue
        if st == "running":
            f["running"].append(_task_name(t, rid))
        elif st == "queued":
            f["queued"].append(_task_name(t, rid))


def _bg(rid, f, table):
    """Live `req bg` runs of `rid` into `f`; `table` = the one `ps` of the answer (a list, filled on first use)."""
    from . import eureka_store, jobs, orch_reqbg
    if eureka_store.on():
        runs = eureka_store.read_bg(rid)
    else:
        p = eureka_store.req_dir(rid) / "bg.json"
        if not p.exists():
            return
        runs = jobs.read_json(p, None)
        if not isinstance(runs, dict) or (not runs and p.read_text().strip() != "{}"):
            f["unsure"] = True                          # exists but does not parse
            return
    for name, rec in sorted(runs.items()):
        if not isinstance(rec, dict) or rec.get("state") not in orch_reqbg.LIVE:
            continue
        if not table:
            from . import reqbg_proc
            table.append(reqbg_proc.table())
        st = orch_reqbg.state_of(rec, table[0])
        if st == "could not look":
            f["unsure"] = True
        elif st in orch_reqbg.LIVE:
            f["running"].append(f"{rid} · run {name}")


def scan(reqs):
    """The live work of the sleeping REQs among `reqs` (docs), see the module doc. Store on: one round, so the server is asked the same
    number of questions however many sleep."""
    from . import names, tasks, watch_round
    if tasks.on() and any(eureka_sleep.asleep(r) for r in reqs):
        with watch_round.one(), names.looking():
            return _scan(reqs)
    return _scan(reqs)


def _scan(reqs):
    sleepers = {r["id"]: ({"running": [], "queued": [], "unsure": False}, r) for r in reqs if eureka_sleep.asleep(r)}
    table = []
    for rid, (f, doc) in sleepers.items():
        for part in (lambda: _tasks(rid, doc, f), lambda: _bg(rid, f, table)):
            try:
                part()
            except Exception:  # noqa: BLE001 - could not look
                f["unsure"] = True
    return {rid: f for rid, (f, _) in sleepers.items()}


def mark(r, found):
    f = found.get(r.get("id"))
    if f is None:
        return "waiting"
    if f["running"]:
        return "working"
    if f["unsure"]:
        return "waiting"
    return "queued" if f["queued"] else "asleep"


def owner_mark(rs, found):
    """(mark, [running names]) of an owner with no pane whose open REQs are `rs`."""
    marks = {mark(r, found) for r in rs}
    top = next((m for m in ORDER if m in marks), "waiting")
    key = "queued" if top == "queued" else "running"       # a queued card names what is queued
    return top, [n for r in rs for n in (found.get(r.get("id")) or {}).get(key, [])]
