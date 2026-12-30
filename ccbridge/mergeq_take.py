# -*- coding: utf-8 -*-
"""Which queued tasks become the merge queue's next batch (`mergeq_run`; docs/ARCHITECTURE.md "Merge queue")."""
import time

from . import approvals, brake_people, config, jobs, mergeq, resources, tasks, watch_round
from . import mergeq_clones as clones

def take(name, n):
    """A running batch whose runner is gone goes back to the front; then up to `n` entries (`_arbiter`; fifo: FIFO;
    one base branch) become the running batch. -> its entries ([] = nothing to do)."""
    cfg, known, held = config.load(), None, ()
    queued = _entries(mergeq.read(name))
    if tasks.on():                      # read before the queue is locked: two questions for all, not one for each under the lock
        with watch_round.one():
            known = {t.id: t.data for t in tasks.all_tasks()}
        held = brake_people.waiting([e["task"] for e in queued], known)
    held = {*held, *approvals.waiting(queued, known)}      # they keep their place, the others go on

    def fn(st):
        front, datas = set(), {}
        if st.get("running"):
            back = mergeq.in_batch(st)                               # a result since it began: its owner was told
            ids = {e["task"] for e in back}
            st["queue"] = back + [e for e in st["queue"] if e["task"] not in ids]
            st["running"], front = None, ids
        live = []
        for e in st["queue"]:
            try:
                d = (known or {}).get(e["task"]) or tasks.resolve(e["task"]).data
            except Exception:  # noqa: BLE001 - a deleted dossier leaves the queue
                continue
            if d.get("status") not in tasks.FINAL:
                datas[e["task"]] = d
                live.append(dict(e, base_branch=d.get("base_branch"), repo=clones.first(d.get("repo"))))
        live = _arbiter(live, datas, front, cfg, known)
        batch = []
        for e in live:
            if e["task"] in held:               # its person holds everything: it keeps its place, the others go on
                continue
            if len(batch) < max(1, n) and (not batch or (e["base_branch"], e["repo"]) == (batch[0]["base_branch"],
                                                                                         batch[0]["repo"])):
                batch.append(e)
        st["queue"] = [e for e in live if e not in batch]
        if batch:
            st["seq"] = int(st.get("seq") or 0) + 1
            st["running"] = {"id": f"b{st['seq']}", "entries": batch, "since": jobs.now_iso(), "since_ts": time.time(),
                             "tasks": [e["task"] for e in batch], "base": None, "out": None}
            gone = mergeq.prune_runs(name, st)          # under the state's flock: no batch starts meanwhile
            if gone:
                mergeq.log_event(name, f"runs/ pruned: {len(gone)} old suite output(s)")
        return batch, (st["running"] or {}).get("id")
    return mergeq.update(name, fn)


def _entries(st):
    return st["queue"] + mergeq.in_batch(st)


def _arbiter(live, datas, front, cfg, known=None):
    """`live` in `resources.arbiter_order` (plan priority, aging); a lost batch (`front`) first; fifo: as is."""
    rest = [e for e in live if e["task"] not in front]
    if resources.is_fifo(cfg) or len(rest) < 2:
        return live
    alld = dict(known or {t.id: t.data for t in tasks.all_tasks()}, **datas)
    last = resources.owner_last_starts(alld)
    ws = [dict(resources.waiter(datas[e["task"]], e.get("enqueued_ts"), alld, last), entry=e) for e in rest]
    return [e for e in live if e["task"] in front] + [w["entry"] for w in resources.arbiter_order(ws, time.time(), cfg)]
