# -*- coding: utf-8 -*-
"""Watch / board items of REQs and goals (split from orch_reqtasks.py, which re-exports every name here).

Names tests patch on `orch_reqtasks` (`pane_alive`, `exhausted`, `_budget_text`) are looked up there at call time
(`_rt()`), so a patch of `orch_reqtasks.X` still reaches this code."""
import datetime
import os
import time

from . import config, eureka_pane, eureka_store as store, orch_reqchain as chain, tasks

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


def pane_alive(repo, ran=False) -> bool:
    """A live Eureka pane host of `repo` (pane states + host identity; no process snapshot). `ran`: one with a turn
    since its host started (a pane at a startup prompt has none; a missing time: none)."""
    from . import eureka_role, orch_base, termwait as w
    real = os.path.realpath(repo or "")
    return any(eureka_role._pane_role(d) == ("eureka", real) and (not ran or (w._time(w._json(d / "activity.json").get(
        "turn")) or 0) >= (w._time(w._json(d / "state.json").get("started")) or float("inf")))
        for d, _t, _s in orch_base._known_pane_hosts().values())


def nopane_reqs() -> set:
    """Ids of open REQs whose repo has had no Eureka pane for `NOPANE_AFTER` s (since the REQ's last change)."""
    alive, out = {}, set()
    for r in (store.all_reqs() if (config.home() / "eureka").is_dir() else []):
        if r.get("state") not in store.OPEN or _age(r.get("updated") or r.get("created")) < NOPANE_AFTER:
            continue
        repo = r.get("repo") or ""
        if repo not in alive:
            alive[repo] = _rt().pane_alive(repo)
        if not alive[repo]:
            out.add(r["id"])
    return out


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
    <verdict> (until acked), req:budget, req:nopane, req:untaken, goal:locked, req:wiring, req:follow_up. Eureka
    (its repo only): req:new, req:reply:<k>, req:budget."""
    if not (config.home() / "eureka").is_dir():      # no goal / REQ ever: a watch round creates nothing
        return []
    items, all_t = [], None
    real = os.path.realpath(repo) if repo else None
    nopane = nopane_reqs() if role == "factory" else set()
    reqs = store.all_reqs()       # a pane that ran a turn and works a REQ of its repo is at no prompt: no req:untaken
    busy = {os.path.realpath(r.get("repo") or "") for r in reqs if r.get("state") in ("working", "input_required")}
    for r in reqs:
        rid, st = r["id"], r.get("state")
        if role == "eureka" and os.path.realpath(r.get("repo") or "") != real:
            continue
        name, lines = os.path.basename(r.get("repo") or ""), chain.lines(r, reqs, cfg) if role == "factory" else {}
        inputs = r.get("input") or []
        if st in store.OPEN and r.get("tasks") and _rt().exhausted(r):      # no task yet: nothing used
            lines["req:budget"] = (f"{rid}: req_budget_exhausted: {_rt()._budget_text(r)}: Eureka returns inconclusive "
                                   "or cancels")
        if role == "eureka":
            if st == "submitted":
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
            if (st == "submitted" and _age(r.get("created")) >= UNTAKEN_AFTER and _rt().pane_alive(r.get("repo")) and not (
                    os.path.realpath(r.get("repo") or "") in busy and _rt().pane_alive(r.get("repo"), ran=True))):
                lines["req:untaken"] = (f"{rid}: req_untaken: not taken by Eureka for 5 min; the pane may wait on a "
                                        "prompt (folder trust): ask Ve to answer it in the board's Terminal tab")
            if rid in nopane:
                lines["req:nopane"] = (f"{rid}: req_nopane: no Eureka pane for {name} for 5 min: "
                                       f"`ccbridge eureka open --repo {r.get('repo')}`")
        if lines:
            items.append({"id": rid, "status": st, "attention": "; ".join(lines.values()), "signals": sorted(lines),
                          "waits_for_finish": False, "lines": lines, "kind": "req", "repo": r.get("repo"),
                          "from_task": r.get("from_task"), "blocks": list(r.get("blocks") or [])})
    return items + (_goal_items() + eureka_pane.wiring_items() if role == "factory" else [])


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
        line = f"{gid}: goal_locked: \"{_q(g.get('title'), 50)}\" ({os.path.basename(g.get('repo') or '')}): {what}"
        out.append({"id": gid, "status": "locked", "attention": line, "signals": ["goal:locked"],
                    "waits_for_finish": False, "lines": {"goal:locked": line}, "kind": "goal", "repo": g.get("repo")})
    return out
