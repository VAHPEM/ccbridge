# -*- coding: utf-8 -*-
"""Token audit in `tick` / `watch` / the board: `tick_step` (at most one step per call, `tokaudit_policy` decides),
`items` (the attention lines: auto_off, Ask-Ve items waiting for Ve), `followup_items` (held follow-up tasks), `status_lines` (`ccbridge audit status`) and
`board_info` (the run board's per-repo audit fields)."""
import os
import time

from ccbridge import tasks, termalias

from . import tokaudit_policy as policy, tokaudit_state as state, tokaudit_worker as worker

FINAL_TASK = ("done", "abandoned", "failed_to_start", "lost")
FAILED_TASK = ("failed_to_start", "lost")       # final without a change: an attention line, never "open" forever


def tick_step(cfg, now=None, alerts=None, orchestrator=None):
    """-> lines of what was done (none most of the time). Never raises: a broken audit must not break `tick`."""
    if not cfg.get("token_audit", True):
        return []
    if policy.config_error(cfg):                # refused config: nothing runs; `items` shows the line
        return []
    now = time.time() if now is None else now
    if orchestrator is None:
        from ccbridge import orchestrator
    try:
        with state.held(wait=0):
            return _step(cfg, now, alerts or policy.default_alerts, orchestrator)
    except state.Busy:
        return []
    except Exception as e:                       # noqa: BLE001 - reported, the rest of tick goes on
        return [f"token audit: skipped this round ({type(e).__name__}: {str(e)[:200]})"]


def _task_state(tid):
    try:
        t = tasks.resolve(tid)
    except Exception:                            # noqa: BLE001 - removed dossier: treat as abandoned
        return "abandoned", None
    st = t.status()
    return st, (t.data.get("finished_ts") or policy._ts(t.data.get("finished")) if st in FINAL_TASK else None)


def _step(cfg, now, alerts, orch):
    states = state.all_states()
    for st in states:                            # audits in flight first: their bookkeeping, then their steps
        for a in st.get("audits") or []:
            if a.get("status") == "running":
                line = worker.poll(cfg, st, a, now)
                if line:
                    state.save(st)
                    return [line]
            elif a.get("status") == "written" and not a.get("task"):
                line = worker.followup(cfg, st, a, orch)
                state.save(st)
                return [line]
            elif a.get("task") and not a.get("task_done"):
                ts, done = _task_state(a["task"])
                if ts in FINAL_TASK:
                    a["task_done"] = done if isinstance(done, (int, float)) and done <= now else now
                    if ts == "abandoned" or ts in FAILED_TASK:
                        a.update(measured=now, outcome=ts)
                    if ts in FAILED_TASK:
                        a["task_failed"] = ts
                        state.save(st)
                        return [f"token audit {policy._name(st)}: follow-up task {a['task']} ended {ts}"]
                    state.save(st)
            if a.get("task_done") and not a.get("measured"):
                seen = a.get("jobs_after")
                if policy.measure(cfg, st, a, now):
                    state.save(st)
                    gain = a.get("gain")
                    return [f"token audit {policy._name(st)}: measured after {a['task']}: tokens per turn "
                            + (f"{gain * -100:+.0f}%" if gain is not None else "not measurable")
                            + ("; automatic audits OFF: " + st["auto_off"]["reason"] if st.get("auto_off") else "")]
                if a.get("jobs_after") != seen:
                    state.save(st)
    g = state.global_state()
    every = policy._c(cfg, "token_audit_check_every_min", 15) * 60
    lc = g.get("last_check")
    if not isinstance(lc, (int, float)) or lc > now or now - lc >= every:
        for st in policy.check(states, alerts(cfg), now):
            state.save(st)
        g["last_check"] = now
        state.save_global(g)
        return []
    for st in states:
        if st.get("pending_worker") and not policy.sustained(st, now, cfg):
            st.update(pending_worker=None, note="the alert stopped before a worker could start")
            state.save(st)
        elif (policy.sustained(st, now, cfg) and not policy.blocked(st, now, cfg) and not st.get("pending_worker")
                and policy.analysis_due(st, now, cfg)):
            line = policy.run_analysis(st, now, cfg)
            state.save(st)
            return [line]
    for st in states:
        if not st.get("pending_worker") or policy.blocked(st, now, cfg):
            continue
        why = policy.worker_gate(cfg, st, states, now)
        if why:
            if st.get("waiting") != why:
                st["waiting"] = why
                state.save(st)
            continue
        pw = st["pending_worker"]
        job = worker.start(cfg, st, now)
        if job is None:
            continue
        st.setdefault("audits", []).append({"stamp": pw["stamp"], "started": now, "signals": pw["signals"],
                                            "new": pw["new"], "job": job.id, "status": "running"})
        st.update(pending_worker=None, waiting=None, note=f"audit worker {job.id} started {policy._date(now)}")
        state.save(st)
        return [f"token audit {policy._name(st)}: worker job {job.id} started (new signals: {', '.join(pw['new'])})"]
    return []


def items(cfg):
    """Attention items (read-only): one per repo whose automatic audits are off, one per repo with Ask-Ve items."""
    if not cfg.get("token_audit", True):
        return []
    out, bad = [], policy.config_error(cfg)
    if bad:
        out.append({"id": "audit-config", "status": "config", "waits_for_finish": False, "kind": "audit",
                    "attention": "token audit: config refused: " + bad, "signals": [f"audit:config:{bad}"]})
    for st in state.all_states():               # ids per repo key and kind: distinct (`cli_board._tick_baseline`)
        name, key = policy._name(st), st["key"]
        if st.get("auto_off"):
            out.append({"id": f"audit-off:{key}", "status": "auto_off", "waits_for_finish": False, "kind": "audit",
                        "attention": f"token audit {name}: automatic audits off ({st['auto_off'].get('reason', '')})",
                        "signals": [f"audit:off:{st['auto_off'].get('ts')}"]})
        ask = [a for a in st.get("audits") or [] if a.get("ask_ve") and not a.get("ask_acked")]
        if ask:
            n = sum(len(a["ask_ve"]) for a in ask)
            what = ", ".join(sorted({b["method"] for a in ask for b in a["ask_ve"]}))[:200]
            out.append({"id": f"audit-ask:{key}", "status": "ask_ve", "waits_for_finish": False, "kind": "audit",
                        "attention": f"token audit {name}: {n} item(s) to ask Ve about ({what}); nothing is installed "
                                     f"without his yes; `ccbridge audit ack {st['repo']}` once he answered",
                        "signals": [f"audit:askve:{a['stamp']}" for a in ask]})
        for a in st.get("audits") or []:
            if a.get("task_failed") and not a.get("task_failed_acked"):
                out.append({"id": f"audit-task:{key}:{a['task']}", "status": a["task_failed"], "waits_for_finish": False,
                            "kind": "audit", "attention": f"token audit {name}: follow-up task {a['task']} ended "
                            f"{a['task_failed']}: `ccbridge task show {a['task']}`, then abandon it (a new audit may follow); "
                            f"`ccbridge audit ack {st['repo']}` clears this line",
                            "signals": [f"audit:task:{a['task']}:{a['task_failed']}"]})
    return out


def followup_items(ts, sts):
    """One attention item per repo whose follow-up task is `held` (created, never started): that repo's orchestrator
    reads and starts it. Read from the tasks (`ts`, `sts`: {id: status}), not the audit state: the item ends with the
    status (start, finish, abandon), and a task created before `token_audit` was turned off still shows. `repo`: a
    filtered `watch` prints it when it watches a task of that repo."""
    by = {}
    for t in ts:
        if sts[t.id] == tasks.HELD and t.data.get("token_audit"):
            by.setdefault(t.data["token_audit"], []).append(t)
    out = []
    for key, held in sorted(by.items()):
        repo, ids = held[0].data.get("repo") or "", [t.id for t in held]
        bare = [t.id for t in held if t.data.get("docs_tests") == 0]
        none = f"; no docs test found for {', '.join(bare)} (its checklist runs none)" if bare else ""
        out.append({"id": f"audit-followup:{key}", "status": tasks.HELD, "waits_for_finish": False, "kind": "audit",
                    "repo": repo, "attention": "token audit: apply safe changes waiting for this repo's orchestrator: "
                    f"{', '.join(ids)} ({os.path.basename(repo)}): read its spec, then "
                    f"`ccbridge task continue {ids[0]}`{none}",
                    "signals": [f"audit:followup:{i}" for i in ids]})
    return out


def board_info(repo, cfg, now=None, rows=None):
    """The run board's audit fields of one repo, or None when it never had an audit state. Read as it will be once the
    lock's next holder has moved a renamed repo's state (`tokaudit_state.placed`). `rows`: `termalias.renames()`."""
    rows = termalias.renames() if rows is None else rows
    keys = dict((state.repo_key(p), p) for p in reversed(termalias.origins(repo, rows)))
    found = [state.load(k, p) for k, p in keys.items() if state.state_path(k).exists()]
    if rows:
        found = state.placed(found, rows)
    st = next((st for st in found if st["key"] == state.repo_key(repo)), None)
    return _fields(st, cfg, time.time() if now is None else now) if st else None


def _fields(st, cfg, now):
    last = policy.last_audit(st)
    cd = policy._c(cfg, "token_audit_cooldown_h", 24) * 3600
    left = int(max(0, cd - max(0, now - last["started"]))) if last else 0
    la = st.get("last_analysis") or {}
    return {"enabled": bool(cfg.get("token_audit", True)), "last_audit": policy._date(last["started"]) if last else None,
            "last_status": (last or {}).get("status"), "signals": (last or {}).get("signals") or la.get("signals") or [],
            "last_analysis": policy._date(la["ts"]) if la.get("ts") else None, "cooldown_left_s": left,
            "auto_off": (st.get("auto_off") or {}).get("reason"), "note": st.get("note") or "",
            "blocked": policy.blocked(st, now, cfg),
            "ask_ve": sum(len(a.get("ask_ve") or []) for a in st.get("audits") or [] if not a.get("ask_acked"))}


def status_lines(cfg, repo=None, now=None):
    now = time.time() if now is None else now
    sts = [state.load(state.repo_key(repo), repo)] if repo else state.all_states()
    out = [] if cfg.get("token_audit", True) else ["token audits are OFF (config token_audit false)"]
    if policy.config_error(cfg):
        out.append("config refused: " + policy.config_error(cfg))
    for st in sts:
        b = _fields(st, cfg, now)                           # each state file as it is, under the path it has
        la = st.get("last_analysis") or {}
        out.append(f"{policy._name(st)} ({st['repo']}): "
                   + (f"last audit {b.get('last_audit')} ({b.get('last_status')})" if b.get("last_audit") else "no audit yet")
                   + (f", cooldown {policy._left(now, now, b['cooldown_left_s'])} left" if b.get("cooldown_left_s") else "")
                   + (f"; alert {'+'.join(st['alert_kinds'])} since {policy._date(st['alert_since'])}"
                      if st.get("alert_kinds") else "; no alert"))
        if la:
            out.append(f"  analysis {policy._date(la.get('ts'))}: {', '.join(la.get('signals') or []) or 'no signal'}"
                       f" ({la.get('md')})")
        for k in ("note", "waiting"):
            if st.get(k):
                out.append(f"  {k}: {st[k]}")
        if b.get("blocked"):
            out.append(f"  no new audit: {b['blocked']}")
    return out or ["no token audit state yet"]

