# -*- coding: utf-8 -*-
"""Watch / board items of REQs and goals (split from orch_reqtasks.py, which re-exports every name here).

Names tests patch on `orch_reqtasks` (`pane_alive`, `exhausted`, `_budget_text`) are looked up there at call time
(`_rt()`), so a patch of `orch_reqtasks.X` still reaches this code."""
import datetime
import os
import time

from . import eureka_docs, eureka_guard, eureka_ids, eureka_pane, eureka_release, eureka_sleep, eureka_store as store, repoid, repoid_now, tasks
from . import orch_reqchain as chain

LINE_MAX = 240                       # = cli_watch.LINE_MAX: one watch line
NOPANE_AFTER = 300                   # s without an Eureka pane while a REQ is open -> req:nopane (Factory)
UNTAKEN_AFTER = 300                  # s submitted, its Eureka pane running (and not busy with a REQ) -> req:untaken
GOAL_FRESH = 86400                   # s: a locked goal is announced (goal:locked) for a day at most


def _rt():
    from . import orch_reqtasks
    return orch_reqtasks


def _age(iso):  # jobs.now_iso writes +HHMM, which fromisoformat rejects before 3.11; %z reads +HHMM and +HH:MM
    try:
        return time.time() - datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return 0.0


def _q(text, n=60):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 3] + "..."


def pane_alive(repo, owner=None, ran=False) -> bool:
    """A live host of the Eureka of `owner` (None: the shared pane 7) for `repo` (pane states + host identity; no
    process snapshot). `ran`: one with a turn since its host started (a pane at a startup prompt has none; a missing
    time: none). An owner's Eureka is known by its dir's name, the hash of (repo key, `e:<owner>`)."""
    from . import eureka_ids, eureka_role, orch_base, termsess, termwait as w, webterm
    real = os.path.realpath(repo or "")
    if owner is None:
        def match(d):
            return eureka_role._pane_role(d) == ("eureka", real)
    else:
        try:
            name = termsess.pane_path(webterm.repo_key(real), eureka_ids.of_owner(owner)).name
        except (ValueError, OSError):
            return False

        def match(d):
            return d.name == name
    return any(match(d) and (not ran or (w._time(w._json(d / "activity.json").get("turn")) or 0) >= (
        w._time(w._json(d / "state.json").get("started")) or float("inf")))
        for d, _t, _s in orch_base._known_pane_hosts().values())


def _key(r):
    """(real repo, owner whose Eureka works `r`: `eureka_sched.owner_of`, None = shared)."""
    from . import eureka_sched
    return repoid_now.of(r), eureka_sched.owner_of(r)


def nopane_reqs() -> set:
    """Ids of open REQs that are not asleep whose owner's Eureka (of their repo) has had no live host for `NOPANE_AFTER` s
    (since the REQ's last change or wake, and since the round closed the owner's released one).
    Whether the scheduler knows why: `eureka_items` (req:eureka_wait instead of req:nopane)."""
    alive, out, shut = {}, set(), None
    for r in (store.all_reqs() if store.here() else []):
        if not eureka_sleep.wants(r) or _age(r.get("updated") or r.get("created")) < NOPANE_AFTER:
            continue
        if time.time() - (eureka_sleep.woke(r) or (0,))[0] < NOPANE_AFTER:      # woken by its time, no round wrote it yet
            continue
        k = _key(r)
        if k not in alive:
            alive[k] = _rt().pane_alive(k[0], k[1])
            if not alive[k]:
                shut = eureka_docs.closes() if shut is None else shut
                alive[k] = time.time() - (eureka_release.closed_at(*k, shut) or 0) < NOPANE_AFTER
        if not alive[k]:
            out.add(r["id"])
    return out


def _waits(cfg, reqs):
    """{(real repo, owner): the scheduler's wait reason} of each owner with open REQs whose Eureka has no live host,
    wiring too (`eureka_items` drops it where a marker's `req:wiring` says it); memory read once."""
    from . import eureka_sched
    live, mem, out = eureka_sched._live(), [], {}

    def memory(c):
        if not mem:
            mem.append(eureka_sched._memory(c))
        return mem[0]
    for r in reqs:
        k = _key(r)
        if not eureka_sleep.wants(r) or k in out or _rt().pane_alive(k[0], k[1]):
            continue
        why = eureka_sched.why(cfg, k[0], k[1], docs=reqs, live=live, memory=memory)
        out[k] = why
    return out


def _oldest(reqs):
    """{(real repo, owner): id of the owner's oldest open REQ} (the scheduler's FIFO key)."""
    from . import eureka_sched
    return {(rp, o): rid for rp, order in eureka_sched._want(reqs).items() for o, rid in order}


def _next_step(rid, r):
    """What the Factory does with a finished REQ, by verdict (short: the watch line holds `LINE_MAX` characters)."""
    v, ack = r.get("verdict"), f"`req ack {rid}"
    if r.get("state") == "completed" and v in ("adopt", "adopt_conditional"):
        return f"ONE implementation task (criteria: the conditions), {ack} --task T --why ..`"
    if r.get("state") == "completed" and v == "reject":
        return f"waiting tasks keep the old approach, {ack} --none --why ..`"
    if v == "inconclusive":
        return f"`req new --follow-up {rid}` (else ask Ve), {ack} --task T|--none --why ..`"
    return f"the default stands, {ack} --task T|--none --why ..`"


def _done_line(rid, r, w):
    """req_done's line; the waiting tasks' ids give way to their count when the line would be cut."""
    ids, n = (", ".join(w) if w else "none"), f"{len(w)} task(s)"
    for wt, dl in ((ids, 24), (n, 24), (n, 12), (n, 4)):
        line = (f"{rid}: req_done: {r.get('state')} verdict {r.get('verdict')}; default \"{_q(r.get('default'), dl)}\"; "
                f"waiting tasks start after `req ack`: {wt}; `req show {rid}`; next: {_next_step(rid, r)}")
        if len(line) <= 240:
            break
    return line


def _waiting(rid, all_t):
    return [t.id for t in all_t if t.data.get("after_req") == rid and t.status() not in tasks.FINAL]


def eureka_items(cfg, role="factory", repo=None) -> list:
    """Watch / board items of REQs (and, for the Factory, freshly locked goals): {"id", "status", "attention",
    "signals", "waits_for_finish": False, "lines": {signal: watch line}}. Factory: req:input:<k>, req:done:<state>:
    <verdict> (until acked), req:budget, req:nopane, req:eureka_wait, req:untaken, goal:locked, req:wiring,
    req:follow_up. Eureka (its repo only): req:new, req:reply:<k>, req:budget. Both: req:bg:<run>:<seq>."""
    if not store.here():      # no goal / REQ ever: a watch round creates nothing
        return []
    items, all_t = [], None
    real = repoid.main(repo) if repo else None
    nopane = nopane_reqs() if role == "factory" else set()
    reqs = store.all_reqs()       # a pane that ran a turn and works a REQ of its owner is at no prompt: no req:untaken
    busy = {_key(r) for r in reqs if r.get("state") in ("working", "input_required") and not eureka_sleep.waits(r)}
    waits, oldest = (_waits(cfg, reqs), _oldest(reqs)) if role == "factory" else ({}, {})
    marked = {os.path.realpath(x[0]) for x in eureka_guard.waiting_pids()} if waits else set()
    for r in reqs:
        rid, st = r["id"], r.get("state")
        if role == "eureka" and repoid_now.of(r) != real:
            continue
        name, lines = os.path.basename(repoid_now.of(r)), chain.lines(r, reqs, cfg) if role == "factory" else {}
        inputs = r.get("input") or []
        lines.update(_bg_lines(rid))                    # req:bg:<run>:<seq>: a background run's change, both sides
        if st in store.OPEN and r.get("tasks") and _rt().exhausted(r):      # no task yet: nothing used
            lines["req:budget"] = (f"{rid}: req_budget_exhausted: {_rt()._budget_text(r)}: Eureka returns inconclusive "
                                   "or cancels")
        if role == "eureka":
            if st == "submitted" and not eureka_release.released(real, eureka_ids.of_owner(_key(r)[1])):
                lines["req:new"] = f"{rid}: req_new: {r.get('kind')} on {name}: \"{_q(r.get('question'))}\": " \
                                   f"`ccbridge req show {rid}`"
            for k, q in enumerate(inputs, 1):
                if st in store.OPEN and q.get("answer") is not None:
                    lines[f"req:reply:{k}"] = f"{rid}: req_reply: answer to question {k}: `ccbridge req show {rid}`"
        else:
            if st == "input_required" and inputs and inputs[-1].get("answer") is None:
                k = len(inputs)
                lines[f"req:input:{k}"] = (f"{rid}: req_input: Eureka asks: \"{_q(inputs[-1].get('question'))}\": "
                                           f"`ccbridge req reply {rid} --answer ...`")
            if st in store.TERMINAL and not r.get("ack"):
                all_t = tasks.all_tasks() if all_t is None else all_t
                lines[f"req:done:{st}:{r.get('verdict')}"] = _done_line(rid, r, _waiting(rid, all_t))
            k = _key(r)
            if (st == "submitted" and _age(r.get("created")) >= UNTAKEN_AFTER and _rt().pane_alive(k[0], k[1]) and not (
                    k in busy and _rt().pane_alive(k[0], k[1], ran=True))
                    and not eureka_release.handing_over(*k, UNTAKEN_AFTER)):
                lines["req:untaken"] = (f"{rid}: req_untaken: not taken by Eureka for 5 min; the pane may wait on a "
                                        "prompt (folder trust): ask Ve to answer it in the board's Terminal tab")
                rel = eureka_release.released(k[0], eureka_ids.of_owner(k[1]))
                if rel:
                    more = f" --owner {k[1]}" if k[1] else ""
                    lines["req:untaken"] = (f"{rid}: req_untaken: the old Eureka pane does not close ({rel['req']} is "
                                            f"{rel['why']}): `ccbridge eureka close --force --repo {k[0]}{more}`")
            why = waits.get(k)
            if why and not (why.startswith("wiring") and k[0] in marked) and oldest.get(k) == rid:  # req:wiring
                lines["req:eureka_wait"] = (f"{rid}: req_eureka_wait: owner {k[1] or 'shared'} waits for a Eureka of "
                                            f"{name}: {why}")[:LINE_MAX]
            if rid in nopane and why is None:
                more = f" --owner {k[1]}" if k[1] else ""
                lines["req:nopane"] = (f"{rid}: req_nopane: no Eureka pane for {name} for 5 min: "
                                       f"`ccbridge eureka open --repo {k[0]}{more}`")
        if lines:
            items.append({"id": rid, "status": st, "attention": "; ".join(lines.values()), "signals": sorted(lines),
                          "waits_for_finish": False, "lines": lines, "kind": "req", "repo": repoid_now.of(r) or None,
                          "from_task": r.get("from_task"), "blocks": list(r.get("blocks") or []), "owner": r.get("owner")})
    return items + (_goal_items() + eureka_pane.wiring_items() if role == "factory" else [])


def _bg_lines(rid):
    """`orch_reqbg.lines` of REQ `rid`; a bad bg.json never stops the other items."""
    try:
        from . import orch_reqbg
        return orch_reqbg.lines(rid)
    except Exception:  # noqa: BLE001 - one REQ's run record is never a reason to lose the watch round
        return {}


def _goal_items():
    out, reqs = [], None
    for g in store.all_goals():
        if g.get("state") != "locked" or _age(g.get("locked_at")) > GOAL_FRESH:
            continue
        gid = g["id"]
        if g.get("exit") == "build":
            what = "exit build: plan the Factory tasks directly (no discovery REQ)"
        else:
            reqs = store.all_reqs() if reqs is None else reqs
            if any(r.get("goal") == gid for r in reqs):
                continue
            what = "discovery REQs may be created"
        line = f"{gid}: goal_locked: \"{_q(g.get('title'), 50)}\" ({os.path.basename(repoid_now.of(g))}): {what}"
        out.append({"id": gid, "status": "locked", "attention": line, "signals": ["goal:locked"],
                    "waits_for_finish": False, "lines": {"goal:locked": line}, "kind": "goal", "repo": repoid_now.of(g) or None,
                    "owner": g.get("owner")})
    return out
