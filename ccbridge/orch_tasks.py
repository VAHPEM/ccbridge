# -*- coding: utf-8 -*-
"""Task lifecycle: create a task (worktree decision), start it (beacon init + setup + watch), continue
it (with a note for the next job), change the resources it holds."""
import contextlib
import json
import os
import time

from . import ab_experiment, apiday, billing, box, config, ext, gitsafe, jobhand, jobs, leanstart, ledgerio, model_table, pause, resources, stopall, tasks, untrusted, view
from .contract import beacon_prompt, task_node
from .runner import beacon_command, beacon_env, display_command
from .orch_base import (
    OperationFailed, OrchestratorError, WORKER_OPEN, beacon_paths, fail_job, init_steps, inside, ledger_state,
    refuse_inside_worker, refuse_mac_access, run_steps, setup_step, write_graph)
from .orch_finish import backups_in, is_wired
from .untrusted import auto_log, kept_on_failure
from . import askq_phase, desk, eureka_pane, labcheck, localmodel, model_route, names_store, orch_labback, orch_person, orch_problems, orch_reqtasks, orch_trigger, queue_round, store_routes, task_kinds, testenv_broker, watch_round, worktree


# --- Mast: only through the plugin (`ext`, `untrusted`), FAIL CLOSED -------------------------------------------
def _mast(t):
    """A start / continue is refused: --mast, the plugin absent or broken; direct lab access, no labhand server; `desk.refusal`; another person's task."""
    orch_person.refuse(t)
    if why := desk.refusal(t.data, config.load()) or labcheck.refusal(t.data.get("allow_labhand"), t.data.get("mast"), t.data.get("workdir")):
        raise OrchestratorError(why)
    if t.data.get("mast"):
        return _mast_hook(f"task {t.id} runs with Mast", None)


def _mast_hook(why, name, *a):
    """Mast hook `name` (None: only required): a refusal (plugin absent / broken, the hook raised) -> OrchestratorError;
    an OrchestratorError of the hook's own passes unchanged."""
    try:
        return untrusted.hook(why, name, *a, keep=(OrchestratorError,)) if name else ext.require_mast(why)
    except untrusted.MastRefused as e:
        raise OrchestratorError(str(e)) from e


# --- tasks ---------------------------------------------------------------------------------------
def create_task(cfg, repo, title, spec_text, checklist_text, worktree_mode="auto", links=(), model="",
                mode=None, sets=(), allow_labhand=False, window=True, holds=(), task_id=None, extra=None,
                allow_mac=False, mast_policy=None, plan=None, chrome=None, req=None, after=None, base=None,
                mast_auto=None, start=True, no_ab=False, model_why="", kind=None, no_req=None, open_model=False):
    """-> (task, list of lines describing what happened). `holds`: the exclusive resources its jobs hold.
    `allow_mac`: setup-project --allow-mac (the labhand-mac server); implies the hold `mac-desktop`.
    `task_id` / `extra`: an exact task id and extra task.json fields (a token-audit follow-up). `plan`: its plan's id.
    `mast_policy`: None = no Mast; "" = config `mast_policy`; else a policy path (needs `allow_labhand`).
    `mast_auto`: the automatic Mast decision (`untrusted.auto_decide`), kept in task.json and logged in decisions.md.
    `req` / `after` / `base`: `task new --req / --after / --base` (`orch_reqtasks.on_create`).
    `start=False`: status `held` (no job, no queue place): `tick` never starts it, only `task continue` does.
    `no_ab`: `--no-ab`, never an arm of an A/B experiment (`ab_experiments`, off by default). `model_why`: `model_table.stored`. `kind`, `no_req`: `task_kinds.fields`."""
    refuse_inside_worker()
    if start:
        stopall.refuse()         # Stop all: no task starts (nothing is created) until Restart all
    in_ab = ab_experiment.eligible(cfg, model, sets, req, after, extra, no_ab, kind, open_model)      # before defaults fill them
    allow_mac, asked, model = refuse_mac_access(allow_mac), model, _worker_model(cfg, model)
    why_mast = "; ".join((mast_auto or {}).get("reasons") or []) or "--mast"
    try:
        mast_info = untrusted.check_mast(cfg, mast_policy, allow_labhand, why_mast)
        untrusted.require_info(mast_auto, mast_info)
    except untrusted.MastRefused as e:
        raise OrchestratorError(str(e)) from e
    try:
        holds, added = resources.asked(list(holds or ()) + ([resources.MAC] if allow_mac else []))
    except resources.ResourceError as e:
        raise OrchestratorError(str(e))
    bhome, _ = beacon_paths(cfg)
    repo = tasks.utf8_only(config.expand(repo))      # before git, whose answer could not be read
    if not os.path.isdir(repo):
        raise OrchestratorError(f"--repo {repo} is not a directory")
    if not checklist_text.strip():
        raise OrchestratorError("the checklist is empty")
    top = worktree.toplevel(repo) if (is_git := worktree.is_repo(repo)) else repo
    if inside(bhome, top):
        raise OrchestratorError(f"the repo contains the beacon copy that would supervise it ({bhome}); point beacon_home / beacon_python at a frozen copy outside it")
    rq = orch_reqtasks.on_create(cfg, req, after, base, sets, worktree_mode, top)
    sets, worktree_mode = rq["sets"], rq["worktree_mode"]
    can_wt = is_git and worktree.has_commits(top)
    try:
        mast_auto = untrusted.repo_test_check(mast_auto, top, can_wt)     # --repo-test commits: before the task exists
    except untrusted.MastRefused as e:
        raise OrchestratorError(str(e)) from e
    held = _mast_hook(why_mast, "held_by", top, mast_info, bhome) if mast_info else []
    mode = mode if mode is not None else cfg["permission_mode"]
    with apiday.share_place() as with_share, contextlib.ExitStack() as guard:       # the decision and task.json's `worktree` vs. an Eureka pane opening meanwhile
        guard.enter_context(eureka_pane.guard_lock())
        use_wt, why = eureka_pane.decide_worktree(top, worktree_mode, can_wt, held)
        all_links, base_at = list(cfg["worktree_links"]) + list(links), rq["fields"].get("base_req_commit")
        if no_lab := labcheck.refusal(allow_labhand, mast_info, top, use_wt, base_at, all_links):
            raise OrchestratorError(no_lab)
        # after every refusal: a refused task uses up no draw; one arm per experiment, each from its own blocks
        model, sets, ab_all = ab_experiment.assign([x for x in in_ab if ab_experiment.in_repos(x, top)], model, sets)
        t = tasks.new_task(title, task_id=task_id, repo=top, mode="beacon", permission_mode=mode, worktree=use_wt, model=model, model_why=model_table.stored(cfg, asked, model, model_why, ab_all, extra, open_model),
                           sets=list(sets or []), allow_labhand=allow_labhand, draft=True, allow_mac=allow_mac, holds=holds, **resources.given(holds), mast=mast_info,
                           want_chrome=chrome, **with_share(cfg, extra, mast=mast_info, allow_labhand=allow_labhand, holds=holds, want_chrome=chrome, model=model), **({"plan": plan} if plan else {}),
                           **({"mast_auto": mast_auto} if mast_auto else {}), **ab_experiment.fields(ab_all), **task_kinds.fields(kind, no_req, req, extra))
        if use_wt or t.draft is None:       # else (store on) held until a pane can see the task
            guard.close()
        wt, branch, made = os.path.join(config.expand(cfg["worktrees_dir"]), t.id), f"ccbridge/{t.id}", []
        guard.enter_context(t.drafting(lambda: worktree.drop(top, wt, branch, made)))
        auto_log(t, mast_auto)
        t.write("spec.md", spec_text)
        t.write("checklist.md", checklist_text)
        lines = [f"task {t.id} created" + (f" · holds {', '.join(holds)}" if holds else "") + (" · Mac access (labhand-mac)" if allow_mac else "") + (f" · {desk.told(dict(extra or {}, holds=holds))}" if desk.given(extra) else "")
                 + (f" · lab tools through Mast ({mast_info['policy']})" if mast_info else "")] + added + desk.hint(holds, extra)
        if ab_all:
            lines += [ab_experiment.line(a) for a in ab_all] + [f"  {ab_experiment.HINT}"]
        fields = {"beacon_run": os.path.join(config.expand(cfg["beacon_runs"]), t.id), "worktree": use_wt, "worktree_reason": why}
        if use_wt:
            try:
                base_branch, base_commit, linked = worktree.create(top, wt, branch, all_links, base=base_at, made=made)
            except worktree.GitError as e:
                t.update(status="failed_to_start", error=str(e))
                t.save(asked)
                raise OperationFailed(f"could not create the worktree: {e}")
            fields.update(workdir=wt, branch=branch, base_branch=base_branch, base_commit=base_commit, linked=linked)
            lines.append(f"worktree {wt} on branch {branch} (from {base_branch or 'detached'} {base_commit[:10]}; {why})" + (f"; linked {', '.join(linked)}" if linked else "") + (f"; {raw}" if (raw := gitsafe.left_raw(wt, "HEAD")) else ""))
            lines += _mast_hook(why_mast, "link_warning", mast_info, links, linked) if mast_info else []
        else:
            # what was already changed in the checkout is Ve's, never part of the task's commit
            fields.update(workdir=top, base_branch=worktree.current_branch(top) if can_wt else "", base_commit=worktree.head(top) if can_wt else "",
                          dirty_at_start=worktree.checkout_status(top) if is_git else [])
            lines.append(f"works in the checkout {top}")
        fields.update(pre_wired=is_wired(fields["workdir"]), bak_before=backups_in(fields["workdir"]), **rq["fields"],
                      **({"status": orch_reqtasks.WAITING} if rq["waiting"] else {} if start else {"status": tasks.HELD}))
        t.update(**fields)
        untrusted.repo_test_fill(t)
        d = t.data       # one key=value line; free text JSON-quoted (`; ` never splits it)
        t.log_decision("task new", t.id, f"title={json.dumps(title)}; repo={os.path.basename(os.path.normpath(d['repo']))}"
                       f"; worktree={'yes' if d.get('worktree') else 'no'}; mode={d.get('mode') or '-'}; model={model or 'default'}; model_why={json.dumps(d.get('model_why') or '', ensure_ascii=False)}", "")
        t.save(asked)
    names_store.allocate(t)     # T<n> of its plan / REQ / repo, a review's R<n> (display only)
    if after:        # req.lock after the task.lock writes, never under them; a `--req` task's link: after its start
        orch_reqtasks.link_task(rq["req_id"], t.id, waits=True)
    if rq["waiting"]:
        return askq_phase.handed(t), lines + [f"waiting for {rq['req_id']} (status waiting_req): it starts after {rq['req_id']} ends and `req ack`"]
    if not start:
        return t, lines + [f"held: not started; `ccbridge task continue {t.id}` starts it"]
    full = len(jobs.active_jobs()) >= cfg["max_parallel"]
    if full:
        _queue(t)
        lines.append(f"queued: {cfg['max_parallel']} job(s) already running (`ccbridge tick` starts it)")
    warn = _mast_hook(why_mast, "link_warning", mast_info, links, fields.get("linked", [])) if mast_info else []
    with kept_on_failure(warn):
        _job, more = orch_reqtasks.first_start(start_task, t, cfg, window, None if after else rq["req_id"], full)
    return askq_phase.handed(t), lines + more


def _queue(t, why="", waiting_for=None):
    """Mark the task queued; a task already queued keeps its place in the queue (queued_ts)."""
    def change(d):
        if not (d.get("status") == "queued" and d.get("queued_ts")):
            d.update(queued=jobs.now_iso(), queued_ts=time.time(), **({"round_why": None} if d.get("round_why") else {}))
    t.update(change, status="queued", queued_reason=why or None, waiting_for=waiting_for or None)


def _worker_model(cfg, explicit):
    try:
        return localmodel.checked(cfg, config.worker_model(cfg, explicit))      # --model, else config worker_model; "" = Claude Code's own
    except ValueError as e:
        raise OrchestratorError(f"--model: {e}")


def _new_task_job(t, d, wd, run, bhome, bpy, cfg, away=""):
    """The job's meta.json, called under the start lock (`resources.lock()`): -> (job, None), or (None, the line
    saying why it was queued): another task's live job holds one of its resources, an older queued task waits for
    one (`resources.blockers`), or `max_parallel` jobs already run. Every job records its starter (pid + start time), so it counts as
    starting (a slot, its working tree, its holds) while that process lives. A REQ's task that may not start now: `start_refusal`."""
    def look():
        if busy := jobs.active_job_in(wd):
            raise OrchestratorError(f"job {busy.id} already runs in {wd}")
        blocked = resources.blockers(t.id, resources.claims(d), given=d.get("hold_amounts") or {})
        return blocked, not blocked and len(jobs.active_jobs()) >= cfg["max_parallel"]
    queue_round.still(t)             # from the queue: nobody else took it since
    blocked, full = look()
    if why := orch_reqtasks.start_refusal(d):
        raise OrchestratorError(why)
    if held := pause.line(cfg):      # paused, or an app of `pause_apps` is open: every task start ends here
        _queue(t, held)
        return None, f"queued: {held}"
    if not blocked and not full and watch_round.on():     # it would start: from a new look, not the round's
        with watch_round.anew():
            blocked, full = look()
    resources._race_hook("checked")
    if blocked:
        _queue(t, why := resources.reason(blocked), waiting_for=sorted({b[0] for b in blocked}))
        return None, f"queued: {why} (`ccbridge tick` starts it when the resource is free)"
    if full:
        _queue(t)
        return None, f"queued: {cfg['max_parallel']} job(s) already running (`ccbridge tick` starts it)"
    if d.get("req"):                 # the REQ's caps as they are now, into the run's beacon config
        orch_reqtasks.apply_caps(cfg, t, d)
    me, more = os.getpid(), dict(billing.for_job(cfg, d), **resources.of_task(d))
    # as a bare job's meta: `worker_sandbox.worker_mcp_servers` keeps labhand only for allow_labhand without Mast
    more.update(allow_labhand=bool(d.get("allow_labhand")), mast=d.get("mast") or None, allow_desktop=desk.given(d), **leanstart.task_meta(d))
    try:
        with model_table.fitted(t, cfg, away):
            return jobs.new_job(d["title"], "beacon", cwd=wd, beacon_home=bhome, beacon_python=bpy, beacon_run=run,
                                permission_mode=d.get("permission_mode"), model=d.get("model"), model_why=d.get("model_why") or "", session_id=None, task=t.id,
                                repo=d.get("repo"), starter_pid=me, starter_start=jobs.proc_start(me), **more), None
    except resources.NotNow as e:        # store on: the claim has the last word, nothing was changed
        _queue(t, str(e), waiting_for=e.names)
        return None, f"queued: {e} (`ccbridge tick` starts it when it is free)"


def start_task(t, cfg, window=True):
    """Start (or restart) the task's beacon job: init and setup-project the first time, then beacon watch.
    -> (job, lines), or (None, lines) when it was queued because another task's live job holds a resource."""
    stopall.refuse()             # Stop all: before anything (`tick`, `task new`, `continue`)
    _mast(t)                     # FAIL CLOSED: before any job exists
    bhome, bpy = beacon_paths(cfg)
    # lock order: the start lock, then a file's own lock (task.lock / meta.lock); never the other way round
    wd, run, away = t.data["workdir"], t.data["beacon_run"], model_table.away(t.data, cfg)       # asks the server: not under the lock
    with resources.lock():       # the start lock: from the checks until the new job's meta is written
        d = t.data_now           # as it is now (a `task hold` may have changed its holds meanwhile)
        job, why = _new_task_job(t, model_table.fallen(d, away), wd, run, bhome, bpy, cfg, away)
        if job is None:
            return None, [why]
        try:
            model_table.fall_back(t, d, cfg, away)       # only now: a queued task keeps its model
            t.add_job(job)
        except BaseException as e:
            queue_round.broke(t, job, e)
            raise
    try:
        localmodel.require_up(t, job, cfg)      # `--model local` with a refused address
        if d.get("worktree") and os.path.isdir(wd):
            # links are removed before a commit (task finish); a task continued after a refused merge needs them back
            if relinked := worktree.link(d["repo"], wd, d.get("linked") or []):
                t.note(f"relinked {', '.join(relinked)} into the worktree")
        note = d.get("pending_note") or ""     # `task continue --note`: for this session, then cleared
        hand, left = orch_problems.handoff_status(cfg, t), jobhand.before(t)
        adv = ab_experiment.pretask_advice(cfg, t, job, wd)     # A/B feature advice: the coach's `pretask advise`
        rt = _mast_hook(f"task {t.id} runs with --repo-test", "repo_test_paragraph", t) \
            if untrusted.gate_options(t) else ""                  # --repo-test: its rules, once
        append = beacon_prompt(t.id, t.read("spec.md"), note=note, handoff=hand, left=left, advice=adv, mast=rt, holds=resources.told(job.meta), node=task_node(d), testenv=testenv_broker.told(cfg, d), boxed=box.on(cfg))
        job.p("append_prompt.txt").write_text(append, encoding="utf-8")
        steps, first = [], not os.path.exists(os.path.join(run, "ledger.db"))
        wires = not orch_labback.unwire(cfg, t)
        if wires:
            # with Mast in front, setup does not pre-approve the direct labhand tools (the Mast wiring denies them)
            steps.append(setup_step(bpy, wd, d.get("allow_labhand") and not d.get("mast"), d.get("allow_mac")))
        else:
            _refuse_mac_leak(t, job, wd)      # setup skipped: nothing would re-wire the directory
        with t.as_file("checklist.md") as path:
            if first:
                steps.insert(0, init_steps(bpy, run, path, wd, d["title"], d.get("permission_mode"), localmodel.sets(cfg, d),
                                           defaults=config.beacon_default_sets(cfg)))
            try:
                out = run_steps(job, steps, beacon_env(job.meta), wd)
            except OrchestratorError:
                t.update(status="active", queued_reason=None, waiting_for=None)
                raise
        if wires:
            t.update(wired=True)
            _refuse_mac_leak(t, job, wd)      # a setup-project that kept a labhand-mac server it found
        elif d.get("allow_mac") and d.get("pre_wired") and not _has_mac_server(wd):
            out.append("WARNING: --allow-mac not applied: the project was wired before this task (setup-project "
                       "skipped) and its .mcp.json has no labhand-mac server")
        orch_labback.refuse_leak(t, job, wd)
        out += orch_problems.features_start(cfg, t, job, first)     # A/B features logfilter / handoff
        if "logfilter" in (d.get("features") or []) and job.meta.get("settings_hook"):     # the hook is in place
            append = beacon_prompt(t.id, t.read("spec.md"), note=note, handoff=hand, left=left, logfilter=True, advice=adv, mast=rt, holds=resources.told(job.meta), node=task_node(d), testenv=testenv_broker.told(cfg, d), boxed=box.on(cfg))
            job.p("append_prompt.txt").write_text(append, encoding="utf-8")
        if d.get("mast"):
            out += _wire_mast(t, job, wd, run)
        elif d.get("allow_labhand"):
            out += [w for w in [_mast_hook("--allow-labhand", "direct_denied_warning", wd) if ext.mast() else None] if w]
        if url := write_graph(cfg, t):
            t.update(graph_url=url)
        job.update(command=display_command(beacon_command(job.meta, append), append_prompt=append))
        pid = jobs.spawn_runner(job)
        # error: a refused start's reason (`failed_to_start`), stale once a job runs
        store_routes.started(t, job, _delivered(note), status="active", queued_reason=None, waiting_for=None, error=None)
    except BaseException as e:
        queue_round.broke(t, job, e)       # a job that never got its runner must not stay "starting", nor its task queued
        raise
    out.append(f"job {job.id} started (runner pid {pid}) · cwd {wd} · run {run}"
               + (f" · holds {', '.join(resources.told(job.meta))}" if job.meta.get("holds") else ""))
    out += [f"run board: {url}"] if url else []
    if cfg.get("window") and window:
        ok, why = view.open_window(job)
        out.append("Terminal window opened" if ok else f"(no Terminal window: {why})")
    return job, out


def mac_leak(wd, allow_mac):
    """The refusal text when the directory's MCP config names labhand-mac (Mac control) while the job has no
    `--allow-mac` (so it holds no `mac-desktop`), else None."""
    if allow_mac or not _has_mac_server(wd):
        return None
    return (f"{os.path.join(wd, MCP_CONFIG)} names the labhand-mac server (Mac control), wired before without --allow-mac: run `beacon teardown-project` on {wd}, or start with --allow-mac (a task: recreate it "
            "with --allow-mac)")


def _refuse_mac_leak(t, job, wd):
    """Refuse the start (the job failed, the task `failed_to_start`) when `mac_leak` finds labhand-mac."""
    why = mac_leak(wd, t.data.get("allow_mac"))
    if why:
        fail_job(job, why)
        t.update(status="failed_to_start", error=why, queued_reason=None, waiting_for=None)
        raise OrchestratorError(why)


MCP_CONFIG = ".mcp.json"     # the project's MCP config, where beacon's setup-project wires its servers


def _has_mac_server(wd):
    """Whether the project's MCP config (beacon's wiring) names the labhand-mac server."""
    try:
        with open(os.path.join(wd, ".mcp.json"), encoding="utf-8") as fh:
            return "labhand-mac" in (json.load(fh).get("mcpServers") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        return False


NOTE_SEP = "\n\n"   # between the notes of several `task continue --note` that reach the same next job


def _delivered(note):
    """A `Task.update` change that clears from `pending_note` only the `note` this start put in its prompt: a note a
    concurrent `task continue --note` appended meanwhile (always at the end) stays pending for the next session."""
    def change(d):
        cur = d.get("pending_note") or ""
        if note and cur.startswith(note):
            rest = cur[len(note):]
            if not rest or rest.startswith(NOTE_SEP):
                d["pending_note"] = rest[len(NOTE_SEP):] or None
    return change


def continue_task(t, cfg, note=None, window=True, accept_policy=False, apply=None):
    """`accept_policy`: the orchestrator re-approves a changed source policy of a --mast task (pol-rev5 F3).
    `apply`: writes a change of the task (`localmodel.change`: --model, --billing), called after every refusal here; None: `model_route.by_itself`."""
    refuse_inside_worker()
    stopall.refuse()             # before any note or queueing
    if (st := t.status()) == "running":
        raise OrchestratorError(f"task {t.id} is running")
    if st in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is {st}")
    _mast(t)                     # FAIL CLOSED: a --mast task never continues without the plugin
    if why := orch_reqtasks.start_refusal(t.data):     # also checked under the start lock; here before any queueing
        raise OrchestratorError(why)
    try:
        s = ledger_state(cfg, t)
    except ledgerio.LedgerOpError:
        s = None
    if s is not None:
        workable = [p for p in s["problems"] if p["status"] in WORKER_OPEN]
        blocked = [p for p in s["problems"] if p["status"] == "blocked"]
        if not workable and not blocked and (proposed := [p["id"] for p in s.get("proposed") or []]):
            raise OrchestratorError(f"nothing left for the worker but the proposed problem(s) {', '.join(proposed)}: "
                                    "`ccbridge problems` then `ccbridge accept|reject` first")
        if not workable and blocked and s["questions"]:
            ids = ", ".join(f"#{q['id']}" for q in s["questions"])
            raise OrchestratorError(f"every open problem waits on a question: answer {ids} first")
        if not workable and not blocked:
            pend = [p["id"] for p in s["pending"]]
            raise OrchestratorError("nothing left for the worker" + (f"; verify {', '.join(pend)} first" if pend
                                                                    else "; check the work and `ccbridge task finish`"))
    trig = orch_trigger.capture(t)      # before anything starts: the last job's end, the trigger since (decisions.md)
    if accept_policy:
        _accept_policy(t)
    (apply or (lambda: model_route.by_itself(t, cfg)))()
    if note:
        # the next session gets it in its appended system prompt (also when it starts later from the queue).
        # A retry after a refused start already left it pending: keep it once.
        note, added = note.strip(), []

        def change(d):
            prev = d.get("pending_note") or ""
            if note and (NOTE_SEP + note + NOTE_SEP) not in (NOTE_SEP + prev + NOTE_SEP):
                d["pending_note"] = (prev + NOTE_SEP + note) if prev else note
                added.append(note)
        t.update(change)
        if added:
            t.note(note)
    if len(jobs.active_jobs()) >= cfg["max_parallel"] and not pause.line(cfg):
        _queue(t)
        return askq_phase.handed(trig.log(None, [f"queued: {cfg['max_parallel']} job(s) running (`ccbridge tick` starts it)"]))
    return askq_phase.handed(trig.log(*start_task(t, cfg, window=window)))


def _accept_policy(t):
    if not t.data.get("mast"):
        raise OrchestratorError(f"--accept-policy: task {t.id} has no --mast")
    _mast_hook(f"task {t.id} runs with Mast", "accept_policy", t)


def _wire_mast(t, job, wd, run):
    """Put Mast in front of the lab tools (the plugin's `wire_task`); any failure refuses the start."""
    try:        # the plugin's own failure (OrchestratorError) already failed the job and the start
        lines = untrusted.hook(f"task {t.id} runs with Mast", "wire_task", t, job, wd, run, keep=(OrchestratorError,))
        untrusted.check_free(t, job)
        return lines
    except untrusted.MastRefused as e:
        why = f"--mast wiring failed: {e}"
        fail_job(job, why)
        t.update(status="failed_to_start", error=why, queued_reason=None, waiting_for=None)
        raise OrchestratorError(why) from e


def set_holds(t, holds=(), clear=False, why="", no_mast=False):
    """`ccbridge task hold TASK R [R ...]` / `--clear`: the resources the task's NEXT job holds. -> lines."""
    refuse_inside_worker()
    if bool(clear) == bool(holds):
        raise OrchestratorError("give resources or --clear, not both" if clear else "name at least one resource, or --clear")
    try:
        new, added = ([], []) if clear else resources.asked(holds)
    except resources.ResourceError as e:
        raise OrchestratorError(str(e))
    d = t.data
    if d.get("mode") == "plan":
        raise OrchestratorError(f"{t.id} is a plan: plans start no job, so they hold nothing")
    st = t.status()
    if st in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is {st}")
    kept = d.get("allow_mac") and resources.MAC not in new
    if kept:     # --allow-mac implies mac-desktop for as long as the task has Mac access: never dropped silently
        new = sorted(new + [resources.MAC])
    old = list(d.get("holds") or [])
    model_table.hold(d, new)
    try:
        mast_lines = untrusted.hold_check(t, new, no_mast, why)     # refused before the holds change
    except untrusted.MastRefused as e:
        raise OrchestratorError(str(e)) from e
    with resources.lock(), tasks.together([t]):         # the lock: no start between the look at its jobs and the change
        t.update(holds=new, **model_table.gave_back(t), **({"hold_amounts": resources.amounts(new) or None} if tasks.on() else {}))
        t.log_decision("hold", t.id, f"holds: {', '.join(map(resources.shown, new)) or '(none)'} (was {', '.join(old) or '(none)'})", why)
    out = [f"task {t.id} holds {', '.join(map(resources.shown, new)) or 'nothing'} (was {', '.join(old) or 'nothing'})"] + added + mast_lines
    if kept:
        out.append(f"{resources.MAC} kept: the task was created with --allow-mac (the labhand-mac tools drive this Mac's one mouse and keyboard)")
    j = t.last_job
    if st == "running" and j is not None:
        now = jobs.holds_now(j)
        out.append(f"takes effect for its next job: job {j.id} is running and keeps holding "
                   f"{', '.join(now) or 'nothing'} until it ends")
    else:
        out.append("takes effect for its next job")
    return out


def ask_ve(t, question=None, clear=False):
    """`ccbridge task ask-ve TASK "QUESTION"` / `--clear`: flag (or unflag) a decision only Ve can make (the run
    board's "Needs you": NEED kind `decision`, who "ve"), logged in decisions.md (`Task.ask_ve`). -> lines."""
    refuse_inside_worker()
    try:
        return t.ask_ve(question, clear)
    except ValueError as e:
        raise OrchestratorError(str(e))
