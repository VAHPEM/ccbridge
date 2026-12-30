# -*- coding: utf-8 -*-
"""What needs the orchestrator: the board, attention, signals, and tick (starting queued tasks)."""
import os
import time

from . import (accountlimit, api_rest, apiday, boardrows, card_slot, config, desk, digest, eureka_sleep, eureka_store, ext, helper_quiet, jobs, jobtokens, ledgerio, logs, orch_decisions, orch_quiet, plan_rule,
               orch_reqclose, orch_reqtasks, names, orch_headsup, pause, pause_step, repoid_now, resources, review_need, small_path, stopall, stream, tasks, tmpspace, watch_round)
from .accountended import on_now
from .orch_base import OrchestratorError, ledger_state
from .orch_tasks import start_task


STALL_WHYS = ("lighthouse_exhausted", "lighthouse_dry", "soft_budget", "hard_budget", "max_sessions")  # = stalled


def named(tid, tail=False):  # CLI lines: `P5 · T3 · <id>` keeps `<id>: ...` phrases whole; tail: ` (P5 · T3)`; unnumbered: id
    s = names.label(tid, title=False) if isinstance(tid, str) and names.number_of(tid) else ""
    return (f" ({s})" if s else "") if tail else (f"{s} · {tid}" if s else tid)


# --- board / tick --------------------------------------------------------------------------------
def verifying(s, now=None):
    """Candidates beacon's verify may still check (a verify, proposed < verify_timeout + margin ago): not ours yet."""
    try:
        window = float(s.get("verify_timeout")) + ledgerio.verify_margin()
    except (TypeError, ValueError):
        window = ledgerio.BEACON_VERIFY_TIMEOUT + ledgerio.verify_margin()
    now = time.time() if now is None else now
    return [p for p in s.get("pending") or () if p.get("verify_cmd")
            and isinstance(p.get("pending_ts"), (int, float)) and now - p["pending_ts"] < window]


def _ctx(run):
    f = digest._latest_session_file(run) if run else None
    return (stream.summarize(stream.load_events(f)).get("context_tokens") or 0) if f else 0


def task_view(cfg, t, held=None, queued=None, st=None, info=None):
    """`held`/`queued`/`info`/`st`: holders(), queued_view()'s two parts, status, once per board (None: here)."""
    d, st = t.data, (t.status() if st is None else st)
    j = t.last_job
    holds = card_slot.marked(d)
    waiting = arb = ""
    if st == "queued":
        if queued is None:
            queued, info = resources.queued_view(cfg=cfg)
        info, ids = info or {}, [q.id for q in queued]
        levels = {k: w["level"] for k, w in info.items()}
        bl = resources.blockers(t.id, resources.claims(d), held, queued, d.get("hold_amounts") or {})
        waiting = resources.explain(t.id, bl, info, cfg, time.time()) if bl else ""   # not the orchestrator's move
        prev = ids[ids.index(t.id) - 1] if t.id in ids[1:] else None       # the arbiter's order (resources.py)
        arb = "" if bl else "; ".join(x for x in (f"behind {prev} ({levels[prev]})" if prev in levels else "",
                                                  resources.explain(t.id, [], info, cfg, time.time())) if x)
    v = {"after_req": d.get("after_req"), "req": d.get("req"), "holds": holds, "waiting": waiting, "arb": arb,
         "prio": resources.task_priority(d) if st not in tasks.FINAL else "normal", "mac": bool(d.get("allow_mac")), "desktop": desk.mark(d), "mast": bool(d.get("mast")), "model": d.get("model") or "", "model_why": d.get("model_why") or "", "small": small_path.mark(d), "id": t.id, "title": d.get("title"), "status": st, "repo": os.path.basename(d.get("repo") or ""),
         "worktree": bool(d.get("worktree")), "job": j.id if j else None, "job_status": j.status() if j else None,
         "elapsed": digest.fmt_dur(j.elapsed()) if j else "", "why": (j.result or {}).get("why") if j else None,
         "questions": [], "pending": [], "proposed": [], "problems": [], "ctx": 0, "error": d.get("finish_error") or d.get("error"),
         "usage": None, "usage_ended": None, "quiet": None, "billing": j.meta.get("billing") if j else None,
         "tokens": jobtokens.of_view(t), "token_alerts": []}
    if d.get("mode") != "plan" and st not in tasks.FINAL:
        v["token_alerts"] = jobtokens.alerts(cfg, t.id, j, v["job_status"], v["tokens"])
    run = d.get("beacon_run")
    if run and j and j.meta.get("kind") == "beacon":
        if st == "running":
            v.update(accountlimit.of_meta(j.meta), usage=digest.usage_limit(run))     # a live job waiting for the usage limit's reset
            v["quiet"] = helper_quiet.mark(cfg, j.dir, j.meta, run)      # shown on its row, never an item or a signal
        elif st == "needs_orchestrator" and (v["why"] or "").endswith("usage_limit"):
            v["usage_ended"] = on_now(d.get("repo"), j.meta, digest.usage_limit(run, ended=True))
    if d.get("beacon_run") and os.path.exists(os.path.join(d["beacon_run"], "ledger.db")) and st not in tasks.FINAL:
        try:
            s = ledger_state(cfg, t)
            busy = verifying(s)
            v.update(questions=s["questions"], pending=[p for p in s["pending"] if p not in busy], verifying=busy,
                     problems=s["problems"],
                     proposed=s.get("proposed") or [p for p in s["problems"] if p["status"] == "proposed"])
        except ledgerio.LedgerOpError as e:
            v["error"] = str(e)
        v["ctx"] = _ctx(d["beacon_run"])
    return v


def attention(v):
    """What the orchestrator has to do for this task, or None."""
    n_q, n_p = len(v["questions"]), len(v["pending"])
    st = v["status"]
    if st == tasks.HELD:        # a token-audit follow-up: token audit's `followup_items` is its one item
        return None
    if st == "queued":
        if v.get("waiting"):    # waiting only for a resource: not the orchestrator's move; its start is
            return None
        return "waiting for a free slot (tick starts it)"
    if st == orch_reqtasks.WAITING:
        rid = v.get("after_req")
        if not rid or orch_reqtasks.req_gone(rid):     # never released: the task must not start without a decision
            return (f"{rid or 'its REQ'} is gone: `ccbridge task abandon {v['id']} --why ...` (create a new task if the work "
                    "is still needed)")
        return f"chờ {rid}"      # waits for a REQ: released after the REQ ends and `req ack`
    if st == "failed_to_start":
        return f"failed to start: {v['error']}"
    if v["error"] and st not in tasks.FINAL:
        return f"error: {v['error']}"
    parts = []
    if n_q:
        parts.append(f"{n_q} open question(s): `ccbridge questions {v['id']}` then `ccbridge answer`")
    if n_p:
        parts.append(f"{n_p} candidate(s) to verify: `ccbridge verify {v['id']} P<n> --accept|--reject`")
    if v.get("proposed"):
        ids = ", ".join(p["id"] for p in v["proposed"])
        parts.append(f"{len(v['proposed'])} proposed problem(s) to review ({ids}): `ccbridge problems {v['id']}` then "
                     f"`ccbridge accept|reject {v['id']} P<n> --why ...`")
    if v.get("usage"):
        parts.insert(0, digest.usage_text(v["usage"]) + ": nothing to do until then; new jobs " + ("on its Claude account " if v.get("account") else "")
                     + "would hit the same limit (the job resumes by itself)")
    parts += [text for _, text in v.get("token_alerts") or ()]       # once each in tick / watch: signals
    probs = v["problems"]
    if st == "plan":
        if probs and all(p["status"] in ("done", "abandoned") for p in probs):
            parts.append(f"plan complete: `ccbridge task finish {v['id']}`")
        return "; ".join(parts) or None   # otherwise it is the orchestrator's own work in progress
    if st == "review":
        parts.append("all problems settled: check the work yourself, then `ccbridge task finish " + v["id"] + "`")
    elif st == "needs_orchestrator":
        why = v["why"] or v["job_status"]
        if v.get("usage_ended"):
            parts.append(digest.usage_text(v["usage_ended"], ended=True, task=v["id"]))
        elif any(why and why.endswith(s) for s in STALL_WHYS):
            parts.append(f"stalled ({why}): act as the lighthouse: `ccbridge digest {v['job']}`, re-check the dead "
                         "ends' assumptions and what was never tried, add approaches with `ccbridge lead`, `reopen` "
                         f"a doubtful dead end, then `ccbridge task continue {v['id']}`")
        elif not parts:
            parts.append(f"job ended ({why}): read `ccbridge digest {v['job']}`, then `task continue` or finish")
        else:
            parts.append(f"job ended ({why}); `ccbridge task continue {v['id']}` after answering")
    return "; ".join(parts) or None


def waits_for_finish(v):
    """All problems settled and nothing else open: the task only waits for the orchestrator's `task finish`."""
    if v["questions"] or v["pending"] or v.get("verifying") or v.get("proposed") or v["error"]:
        return False
    if v["status"] == "review":
        return True
    return v["status"] == "plan" and bool(v["problems"]) and all(p["status"] in ("done", "abandoned")
                                                                 for p in v["problems"])


def signals(v):
    """What makes this task need the orchestrator, as tokens that stay the same while nothing changes: each
    question, candidate and proposed problem by id, and the task's state (status, job, error) unless it runs."""
    if v["status"] == orch_reqtasks.WAITING:     # no event: the REQ's own items say what to do
        return []
    out = {f"q:{q['id']}" for q in v["questions"]}
    out |= {f"v:{p['id']}" for p in v["pending"]}
    out |= {f"p:{p['id']}" for p in v.get("proposed") or []}
    if v["status"] not in ("running", "paused"):
        out.add(f"state:{v['status']}:{v['job']}:{v['error'] or ''}")
    if v.get("usage"):           # one token per wait: tick signals when a job enters it, not while it lasts
        out.add(f"usage:{v['job']}:{int(v['usage']['until'])}")
    out |= {sig for sig, _ in v.get("token_alerts") or ()}
    return sorted(out)


def board(cfg, include_done=3):
    """`ccbridge board`: the board text and whether anything needs the orchestrator."""
    with watch_round.one(), boardrows.page(True):         # one `ps`, one read of each file and a fixed number of questions for this board
        text, items = board_items(cfg, include_done, factory=False)
    return text, bool(items)


def _line(v, indent="  "):
    probs = v["problems"]
    n_done = sum(1 for p in probs if p["status"] == "done")
    return (f"{indent}{named(v['id']):<34} {v['status']:<18} {v['repo']}{' (wt)' if v['worktree'] else ''} · "
            f"{n_done}/{len(probs)} done · q{len(v['questions'])} v{len(v['pending'])} p{len(v['proposed'])}"
            + (_req_mark(v["req"], v.get("req_state")) if v.get("req") else "")
            + (f" · verifying {','.join(p['id'] for p in v['verifying'])}" if v.get("verifying") else "")
            + (f" · job {v['job_status']} {v['elapsed']}" if v["job"] else "")
            + (f" · ctx {v['ctx'] // 1000}k" if v["ctx"] else "")
            + (f" · {jobtokens.short(v['tokens'])}" if v.get("tokens") else "")
            + (f" · model {v['model']}" + (f" ({v['model_why'][:60]})" if v.get("model_why") else "") if v.get("model") else "") + (v.get("small") or "")    # model "" = Claude Code's own default
            + (" · mac" if v.get("mac") else "") + (f" · {v['desktop']}" if v.get("desktop") else "") + (" · API" if v.get("billing") == "api" else "")   # mac: labhand-mac
            + (" · mast" if v.get("mast") else "")     # --mast: the lab tools go through the Mast gateway
            + (f" · holds {','.join(v['holds'])}" if v["holds"] else "")
            + (f" · {v['waiting']}" if v["waiting"] else "")
            + (f" · {v['arb']}" if v.get("arb") else "")
            + (f" · prio {v['prio']}" if v.get("prio", "normal") != "normal" else "")
            + (f" · {digest.usage_text(v['usage'])}" if v.get("usage") else "")
            + (f" · {helper_quiet.text(v['quiet'])}" if v.get("quiet") else "")
            + (" · ended at the usage limit" if v.get("usage_ended") else ""))


def _req_mark(rid, state):
    """A `--req` task's mark: Eureka's to steer and finish only while its REQ is open, else the REQ's state."""
    return f" · Eureka {rid}" if state in eureka_store.OPEN else f" · {rid} {state or 'not found'}"


def _req_states():
    """{REQ id: state}; no goal / REQ ever: nothing is read or created."""
    if not eureka_store.here():
        return {}
    return {r["id"]: r.get("state") for r in eureka_store.all_reqs()}


def _eurekas(states):
    """The REQs whose `--req` tasks' items are Eureka's, not the Factory's: open and not req:nopane. A terminal REQ
    is never one: `nopane_reqs` holds open REQs only, so nobody else would show its task's items. A REQ is Eureka's only
    while it sleeps or its owner's Eureka pane host lives (owner null: the shared pane 7; another's never counts)."""
    out = {rid for rid, state in states.items() if state in eureka_store.OPEN} - orch_reqtasks.nopane_reqs()
    if out:
        live = _live_eurekas()
        out -= {r["id"] for r in eureka_store.all_reqs() if r["id"] in out and not eureka_sleep.waits(r)
                and ("eureka", repoid_now.of(r), r.get("owner") or None) not in live}
    return out


def _live_eurekas():
    """{("eureka", repo realpath, owner)} of the live Eureka pane hosts (owner None: the shared pane 7)."""
    from . import eureka_role, orch_base
    return {eureka_role._pane_role_owner(d) for d, _t, _s in orch_base._known_pane_hosts().values()}


def token_audit_step(cfg):
    return ext.call("tokaudit", "tick_step", cfg, default=[])          # no plugin: nothing to do


def token_audit_items(cfg):
    return ext.call("tokaudit", "items", cfg, default=[])


def board_items(cfg, include_done=3, factory=None):
    """-> (board text, [{"id", "status", "attention", "waits_for_finish"} for each task that needs the orchestrator]).
    Read-only (the baseline of `tick` uses it).
    One `ps` snapshot and one status per task for the whole board.
    `factory` (the Factory's view): a `--req` task keeps its line but has no attention item while its REQ is
    Eureka's (`_eurekas`); with req:nopane or a terminal REQ the Factory is who sees it. None: the caller's view
    (the Factory unless an Eureka pane): `tick`'s baseline must hide what its rounds hide, so an item that stops
    being Eureka's during a `--wait` is new. `board` passes False: it lists every item. Text: `orch_quiet.current()`."""
    with watch_round.one():
        if factory is None:
            factory = orch_reqtasks.caller()[0] == "factory"
        return _board_items(cfg, include_done, factory)


def _board_items(cfg, include_done, factory):
    from . import next_merge, next_step, orch_person
    quiet, show_rows = orch_quiet.current()
    ts = tasks.all_tasks()
    sts = {t.id: t.status() for t in ts}
    live = [t for t in ts if sts[t.id] not in tasks.FINAL]
    fin = [t for t in ts if sts[t.id] in tasks.FINAL]      # rows to list: orch_quiet.done_rows
    act = jobs.active_jobs()
    held, (queued, info) = resources.holders(), resources.queued_view(ts, sts, cfg)
    lines = [f"ccbridge board · {len(act)}/{cfg['max_parallel']} job(s) running · {len(live)} open task(s)"]
    rows, limited = [], []
    todo, items = [], []
    states = _req_states() if any(t.data.get("req") for t in live) else {}
    eurekas = None                             # computed once, and only if a --req task needs somebody
    rcache, pview = {}, pause.board_view(cfg)  # the REQ store, read at most once per board (decision markers)
    for t in live:
        v = task_view(cfg, t, held, queued, sts[t.id], info)
        pause.mark(v, pview)
        v["req_state"] = states.get(v["req"])
        if v.get("usage"):
            limited.append(v)
        rows.append(_line(v))
        a, sig = attention(v), signals(v)
        dw = _decision_warnings(t, v, rcache)
        if dw:      # a plan's decision warnings: one count line here, one signal (tick / watch line) per warning
            dl = f"{len(dw)} decision warning(s): `ccbridge plan decisions {t.id}`"
            a, sig = (f"{a}; {dl}" if a else dl), sorted(set(sig if a else ()) | {s for s, _ in dw})
        rn = review_need.of_view(cfg, t, v, ts, rcache)
        if rn:      # REVIEW-STEP: one non-blocking line (signal per tree state); `review skip` silences it
            a, sig = (f"{a}; {rn['part']}" if a else rn["part"]), sorted(set(sig) | {rn["sig"]})
        a = a and orch_person.mine(t) and a + next_step.say(cfg, t, v, ts)      # what a rule does next with it, or why none does
        wait = next_merge.signals(cfg, t) if a else {}
        sig = sorted(set(sig) | set(wait))
        if a and factory and v["req"]:
            eurekas = _eurekas(states) if eurekas is None else eurekas
            if v["req"] in eurekas:
                a = None
        if a:
            items.append({"id": v["id"], "status": v["status"], "attention": a, "waits_for_finish": waits_for_finish(v),
                          "signals": sig, "decisions": dict(dw), "lines": dict({rn["sig"]: rn["line"]} if rn else {}, **wait),
                          "pending": [{"id": p["id"], "pending_ts": p.get("pending_ts")} for p in v["pending"]]})
            todo.append((f"  {named(v['id'])}: {a}", items[-1]))
    from .orch_merge import merge_items     # merge queue results (24 h); next: held follow-ups (their repo's orchestrator; auto_off / Ask-Ve: per repo)
    followups = ext.call("tokaudit", "followup_items", live, sts, default=[])
    from .orch_owner import board_items as orphans     # `plan:orphan:<plan>`: the caller's repos only
    from .recover import board_items as recovered      # `recover:capped|refused|waits|held:...` after a restart
    for i in (followups + (token_audit_items(cfg) if factory else []) + merge_items() + _stuck_panes() + orphans(cfg)
              + recovered(ts) + next_step.items(live) + plan_rule.items(live)):
        if not orch_person.item_is_mine(i):
            continue
        todo.append((f"  {i['attention']}", i))
        items.append(i)
    todo = (orch_quiet.needs_you(todo, cfg) if quiet else [ln for ln, _ in todo]) + tmpspace.board_lines()
    if limited:
        lines.append(usage_warning(limited))
    from .jobstray import summary
    lines += filter(None, [summary()])   # pol-rev5 F4: started while a job ran, outside its dir, alive after it
    lines += rows if show_rows else []
    lines += [f"  {named(t.id):<34} {sts[t.id]:<18} {os.path.basename(t.data.get('repo') or '')} · "
              f"finished {t.data.get('finished', '')}" + (small_path.mark(t.data) and f" · model {t.data.get('model')}{small_path.mark(t.data)}") for t in orch_quiet.done_rows(fin, include_done)]
    bare = [j for j in act if show_rows and not j.meta.get("task")]
    away = boardrows.away_jobs() if bare else ()
    for j in [j for j in bare if j.id not in away]:
        lines.append(f"  (job {j.id} · {j.meta.get('kind')} · {j.status()} · no task)")
    lines.append("")
    lines += (["NEEDS YOU (the orchestrator):"] + todo) if todo else ["Nothing needs the orchestrator right now."]
    return "\n".join(lines), items


def _stuck_panes():
    """A live pane idle after a turn an API error cut (`termidle.stuck`): an item of its own; unreadable: none."""
    from . import termidle
    try:
        return termidle.stuck()
    except Exception:  # noqa: BLE001 - the pane dirs are best effort: the board never fails for them
        return []


def _decision_warnings(t, v, rcache):
    """[(signal, line)] of an open plan's not-done steps (`orch_decisions.plan_warnings`: decisions.json and the REQ
    store only, the ledger rows this board already read); a store it cannot read hides nothing else."""
    if t.data.get("mode") != "plan" or v["status"] in tasks.FINAL:
        return []
    try:
        return orch_decisions.plan_warnings(t, v["problems"], rcache)
    except Exception:  # noqa: BLE001 - one plan's store, whatever is wrong with it, never breaks the board
        return []


def usage_warning(views):
    """The board header's warning while live jobs wait for the usage limit (`views`: their task views)."""
    return accountlimit.warning(views)


def usage_waits(cfg, every=None):
    """[{"id", "usage", "billing"; with a second Claude account its `account`, `account_id`}] of every task whose live job waits for the usage limit now (`ccbridge doctor`)."""
    from . import orch_person
    out = []
    for t in tasks.all_tasks() if every is None else every:
        j, run = t.last_job, t.data.get("beacon_run")
        if run and j and j.meta.get("kind") == "beacon" and t.status() == "running" and orch_person.mine(t):     # another person's limit is on their account
            lim = digest.usage_limit(run)
            if lim:
                out.append({"id": t.id, "usage": lim, "billing": j.meta.get("billing"), **accountlimit.of_meta(j.meta)})
    return out


def tick(cfg, window=True):
    """Start queued tasks while slots are free, then return (board text, needs)."""
    text, items = tick_items(cfg, window)
    return text, bool(items)


def tick_items(cfg, window=True, only=None):
    """Start queued tasks while slots are free (`resources.arbiter_order`: a task held or behind a waiter stays queued),
    return (board text, items); a start after a wait is an item (`started:<job>`). One `ps` per round. `only(task)`:
    start only those; None: by role (Eureka: its repo's `--req` tasks; Factory: + `waiting_req`, reaps idle Eurekas)."""
    with watch_round.one():
        factory = only is None
        if factory:
            role, repo, owner = orch_reqtasks.caller_owner()
            if role != "factory":       # a Eureka: its owner's --req tasks; "eureka?": none
                factory, only = False, orch_reqtasks.req_task_filter(repo if role == "eureka" else None, owner)
        if halt := stopall.line(expire=True):   # Stop all: nothing starts (no recover, merge, round); deadline acted on
            text, items = board_items(cfg, factory=factory)
            return "\n".join([halt, *card_slot.tick(cfg)]) + "\n\n" + text, items
        return _tick_items(cfg, window, only, factory)


def _tick_items(cfg, window, only=None, factory=True):
    started, extra, held = logs.intake(cfg) + card_slot.tick(cfg), [], pause.line(cfg)       # store=on: the spool, the workers' lines
    pause_step.nudge(cfg)
    started += apiday.look()            # API jobs whose runner died, or that reached their ceiling: before any rule looks at their tasks
    if factory:
        from .recover import tick_run
        started += tick_run(cfg)            # after a Mac restart: lost jobs resume once (one boot.json read if settled)
        started += orch_reqtasks.release_waiting(cfg)
        started += orch_reqclose.abandon_canceled(cfg)     # a canceled REQ's own open tasks
        from .orch_merge import merge_tick
        from . import next_step
        started += plan_rule.sweep(cfg)     # a plan's steps follow their tasks
        started += next_step.run(cfg, window)       # the only right next step (config next_step), before the automatic round
        started += [] if held else merge_tick()     # a runner for each merge queue with work (a lost batch re-runs)
        from .orch_auto import rounds
        more, extra = rounds(cfg, window)       # `task new --small`'s second try; REQ-16's auto_round (off by default)
        started += more
    from . import orch_person
    # a live job waiting for the usage limit: a job started now on the same account would hit the same wall
    walls = api_rest.Walls(cfg, usage_waits(cfg))
    for t in [] if held else resources.queued_ordered(cfg=cfg):     # arbiter's order; a start re-checks under the lock
        if t.status() != "queued" or (only is not None and not only(t)) or not orch_person.mine(t):
            continue
        if wall := walls.of(t):
            started.append(f"still queued {t.id}: {digest.usage_text(wall)}{named(t.id, True)}")
            continue
        if len(jobs.active_jobs()) >= cfg["max_parallel"]:
            break
        waited = t.data.get("queued_reason") if t.data.get("waiting_for") else None
        try:
            job, lines = start_task(t, cfg, window=window)
        except OrchestratorError as e:
            started.append(f"could not start {t.id}: {e}{named(t.id, True)}")
            continue
        if job is None:
            if not t.data.get("waiting_for"):    # no free slot after all (another process started one meanwhile)
                break
            started.append(f"still queued {t.id}: {t.data.get('queued_reason')}{named(t.id, True)}")
            continue
        started.append(f"started queued task {t.id}{named(t.id, True)} (job {job.id})" + (f"; it was {waited}" if waited else ""))
        if waited:
            extra.append({"id": t.id, "status": "running", "waits_for_finish": False,
                          "attention": f"started job {job.id} (it was {waited})", "signals": [f"started:{job.id}"]})
    orch_headsup.step(cfg)      # heads-ups between orchestrators: after the starts, outside the lock, never raises
    if factory:
        started += orch_reqtasks.reap_panes(cfg)
        started += [] if held else token_audit_step(cfg)     # token audit: at most one step (README "Token audit")
    text, items = board_items(cfg, factory=factory)
    if factory and extra:       # a --req task's `started:` item: the same rule as its attention
        eurekas = _eurekas(_req_states())
        extra = [i for i in extra if tasks.resolve(i["id"]).data.get("req") not in eurekas]
    reqs = eureka_attention(cfg) if factory else []
    if reqs:
        text = text.replace("Nothing needs the orchestrator right now.", "NEEDS YOU (the orchestrator):")
        shown = [_req_line(sig, ln) for i in reqs for sig, ln in i["lines"].items()]
        text = text.rstrip("\n") + "".join(f"\n  {ln}" for ln in shown) + "\n"
    shown = [ln for i in items for ln in (i.get("decisions") or {}).values()]     # tick: each warning's line
    if shown:
        text = text.rstrip("\n") + "".join(f"\n    {ln}" for ln in shown) + "\n"
    return ("\n".join(([held] if held else []) + started + ["", ""]) if held or started else "") + text, items + extra + reqs


# tick only: watch's line is cut at `cli_watch.LINE_MAX`, so the whole action of a req_done does not fit in it
TICK_DONE_ACTION = "; read result.md, put the decision in the waiting tasks' specs, `req ack` once"


def _req_line(sig, line):
    return line + TICK_DONE_ACTION if sig.startswith("req:done:") else line


def eureka_attention(cfg) -> list:
    """The Factory's REQ / goal items of tick: every one `watch` delivers (`orch_reqtasks.eureka_items`, `req_done`
    until acked); none for an Eureka caller; `lines` stay watch's own. `cli_board._tick_baseline` holds every REQ
    signal: a `tick --wait` returns for a new one only."""
    if orch_reqtasks.caller()[0] != "factory":
        return []
    return orch_reqtasks.eureka_items(cfg, "factory")
