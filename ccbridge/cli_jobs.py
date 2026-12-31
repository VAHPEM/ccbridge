# -*- coding: utf-8 -*-
"""CLI: single jobs (`run`, `resume`, `beacon`) and the job readers (`status`, `wait`, `digest`, `result`,
`tail`, `view`, `window`, `stop`, `list`)."""
import contextlib
import json
import os
import sys
import uuid

from . import billing, brief, config, desk, digest, eureka_guard, jobfind, jobs, localmodel, model_table, orchestrator, resources, tasks, untrusted, view
from .orchestrator import OperationFailed, OrchestratorError
from .runner import beacon_command, beacon_env, claude_command, display_command
from .cli_base import (
    EXIT_RUNNING, UsageError, _executable, check_mode, find_claude, read_brief, read_text_arg, title_of, wait_for
)


def _with_fallback(cfg, d, bill):
    """`run` / `resume`: -> (model, reason) the job `d` starts with. `--model local` with a refused address or `--billing api`
    is refused before a job exists; its server away or not set up: the fallback (`model_table.instead`)."""
    try:
        localmodel.checked(cfg, d["model"], bill)
    except localmodel.Refused as e:
        raise UsageError(f"--model: {e}")
    return model_table.instead(cfg, d)


def _busy_text(busy, cwd):
    return (f"job {busy.id} already runs in {cwd} (one job per working tree; "
            "use `ccbridge task new --worktree yes` for parallel work in one repo)")


def _named(model):
    try:
        return config.check_model(model)
    except ValueError as e:
        raise UsageError(f"--model: {e}")


def _new_job(title, kind, holds=None, **fields):
    """A single job's meta.json, written under the start lock (`resources.lock()`, the one every job start takes:
    task jobs in `orch_tasks._new_task_job`) right after its checks: one job per working tree, and for what
    it holds or may use (`resources.claims`) no live job and no queued task in its way. Records its starter (pid + start
    time), so the job counts as starting for as long as this process lives (beacon's first steps can be slow).
    The local model kept for a card's time slot: the fallback, as when its server is away (`_with_fallback`)."""
    with resources.lock():
        busy = jobs.active_job_in(fields["cwd"])
        cfg, blocked = config.load(), [] if busy else resources.blockers(_NO_TASK, resources.claims(dict(fields, holds=holds)))
        if slot := [b for b in blocked if b[0] == resources.MODEL]:
            fields["model"], fields["model_why"] = model_table.instead(cfg, dict(fields, holds=holds), resources.reason(slot))
            blocked = [b for b in blocked if b not in slot]
        resources._race_hook("checked")
        if busy:
            raise UsageError(_busy_text(busy, fields["cwd"]))
        if blocked:
            flag = {resources.MAC: "--allow-mac", desk.HOLD: f"--hold {desk.HOLD}"}.get(blocked[0][0], "--allow-labhand")
            raise UsageError(f"{flag}: {resources.reason(blocked)}; try again when it is free")
        me, own = os.getpid(), {"billing": fields.pop("billing", None)}     # its own --billing -> the decision
        try:
            return jobs.new_job(title, kind, starter_pid=me, starter_start=jobs.proc_start(me), **({"holds": holds} if holds
                                else {}), **fields, **billing.for_job(cfg, dict(fields, **own)))
        except resources.NotNow as e:       # store on: the claim
            raise UsageError(f"no job was started: {e}; try again when it is free")


def launch(job, cfg, args):
    busy = jobs.active_job_in(job.meta["cwd"], exclude=job.id)
    if busy:          # cannot happen while every start takes the start lock; kept as a last check
        orchestrator.fail_job(job, f"job {busy.id} already runs in {job.meta['cwd']}")
        raise UsageError(_busy_text(busy, job.meta["cwd"]))
    try:
        pid = jobs.spawn_runner(job)
    except OSError as e:
        orchestrator.fail_job(job, str(e))
        raise
    m = job.meta
    print(f"job {job.id} started (runner pid {pid})")
    print(f"  kind {m['kind']} · cwd {m['cwd']} · mode {m.get('permission_mode') or 'default'}"
          + f" · model {model_table.shown(m)}"
          + (f" · session {m['session_id']}" if m.get("session_id") else "")
          + (f" · run {m['beacon_run']}" if m.get("beacon_run") else "")
          + (f" · {desk.told(m)}" if desk.given(m) else ""))
    print(f"  files {job.dir}")
    if cfg.get("window") and not getattr(args, "no_window", False):
        ok, why = view.open_window(job)
        print("  Terminal window opened" if ok else f"  (no Terminal window: {why})")
    if getattr(args, "wait", None):
        st = wait_for(job, args.wait)
        print(digest.status_line(job))
        return 0 if st not in jobs.ACTIVE else EXIT_RUNNING
    return 0


# --- single jobs --------------------------------------------------------------------------------
def cmd_run(args):
    cfg = config.load()
    model, why = model_table.new_job(args)
    model, cwd = _named(model), config.expand(args.cwd)
    if not os.path.isdir(cwd):
        raise UsageError(f"--cwd {cwd} is not a directory")
    prompt = read_brief(args)
    if not prompt.strip():
        raise UsageError("the brief is empty")
    claude = find_claude(cfg)
    if not _executable(claude):
        raise UsageError(f"claude CLI not found ({claude}); set \"claude\" in {config.path()}")
    mode = check_mode(args.permission_mode or cfg["permission_mode"])
    _refuse_mac_leak(cwd)      # `run` has no --allow-mac: claude would load the directory's labhand-mac
    _billing_check(args, cfg)
    model, why = _with_fallback(cfg, {"model": model, "model_why": why}, args.billing)
    job = _new_job(args.title or title_of(prompt, "task"), "claude", cwd=cwd, claude=claude,
                       permission_mode=mode, model=model, model_why=why, session_id=str(uuid.uuid4()),
                       resume=False, parent=None, max_budget_usd=args.max_budget_usd, billing=args.billing,
                       add_dirs=[config.expand(d) for d in args.add_dir or []], contract=not args.no_contract)
    job.p("brief.md").write_text(prompt, encoding="utf-8")
    job.update(command=display_command(claude_command(job.meta, cfg, prompt), prompt))
    return launch(job, cfg, args)


def _billing_check(args, cfg):
    try:
        billing.check(args.billing, cfg=cfg)        # config worker_chrome gives the job Chrome: no API (F4)
    except billing.Refused as e:
        raise UsageError(str(e))
    billing.tell(args.billing)


def cmd_resume(args):
    cfg = config.load()
    parent = jobs.resolve(args.job)
    pm = parent.meta
    if pm.get("kind") != "claude":
        raise UsageError("a beacon job continues with `ccbridge task continue <task>` (or `beacon --run`)")
    if parent.status() in jobs.ACTIVE:
        raise UsageError(f"job {parent.id} is still {parent.status()}: wait for it or stop it first")
    sid = (parent.result or {}).get("session_id") or pm.get("session_id")
    if not sid:
        raise UsageError(f"job {parent.id} has no session id to resume")
    busy = [j.id for j in jobs.where("session_id", sid) if j.status() in jobs.ACTIVE]
    if busy:
        raise UsageError(f"session {sid} is in use by running job {busy[0]}")
    prompt = read_brief(args)
    if not prompt.strip():
        raise UsageError("the brief is empty")
    claude = find_claude(cfg)
    if not _executable(claude):
        raise UsageError(f"claude CLI not found ({claude})")
    mode = check_mode(args.permission_mode or pm.get("permission_mode") or cfg["permission_mode"])
    _refuse_mac_leak(pm["cwd"])
    _billing_check(args, cfg)
    model, why = model_table.continuing(args, pm)
    model, why = _with_fallback(cfg, dict(pm, model=_named(model), model_why=why), args.billing)
    job = _new_job(args.title or ("follow-up: " + title_of(prompt, pm.get("title", "task")))[:70], "claude",
                       cwd=pm["cwd"], claude=claude, permission_mode=mode,
                       model=model, model_why=why,
                       session_id=sid, resume=True, parent=parent.id, max_budget_usd=args.max_budget_usd,
                       billing=args.billing or (pm.get("billing") if pm.get("billing_why") == "job" else None),
                       add_dirs=pm.get("add_dirs") or [], contract=pm.get("contract", True) and not args.no_contract)
    job.p("brief.md").write_text(prompt, encoding="utf-8")
    job.update(command=display_command(claude_command(job.meta, cfg, prompt), prompt))
    return launch(job, cfg, args)


def cmd_beacon(args):
    """A bare beacon job (no task dossier). Tasks (`ccbridge task new`) are the normal path."""
    cfg = config.load()
    if args.model == localmodel.NAME:
        raise UsageError("--model local is for `task new`, `task continue` and `run`, not for a bare beacon job")
    model, why = model_table.new_job(args)
    project = config.expand(args.cwd)
    if not os.path.isdir(project):
        raise UsageError(f"--cwd {project} is not a directory")
    try:
        bhome, bpy = orchestrator.beacon_paths(cfg)
    except OrchestratorError as e:
        raise UsageError(str(e))
    if orchestrator.inside(bhome, project):
        raise UsageError("the project contains the beacon copy that would supervise it; run beacon from a frozen "
                         "copy outside the project (see beacon/README.md, 'Running beacon on a repo that "
                         "contains beacon') and point beacon_home / beacon_python at it")
    mode = check_mode(args.permission_mode or cfg["permission_mode"])
    run = config.expand(args.run) if args.run else ""
    existing = bool(run) and os.path.exists(os.path.join(run, "ledger.db"))
    if not existing and not args.checklist:
        raise UsageError("a new beacon run needs --checklist FILE (or --run an existing run)")
    checklist_text = read_text_arg(args.checklist, "checklist") if args.checklist else ""
    title = args.title or title_of(checklist_text, os.path.basename(project))
    fields = dict(cwd=project, beacon_home=bhome, beacon_python=bpy, beacon_run=run, permission_mode=mode,
                  model=_named(model), model_why=why, session_id=None, allow_labhand=bool(args.allow_labhand),
                  allow_mac=bool(getattr(args, "allow_mac", False)), allow_desktop=desk.given(vars(args)))
    orchestrator.refuse_mac_access(fields["allow_mac"])
    screen = [args.hold] if getattr(args, "hold", None) else []
    if why := desk.new_refusal(args, screen, cfg):
        raise UsageError(why)
    try:        # Mast on by itself for untrusted work (untrusted.auto_decide); every refusal before the job exists
        policy, rec, mast_lines = untrusted.auto_decide(cfg, args.mast, args.no_mast, args.why, args.untrusted,
                                                        args.allow_labhand)
        fields["mast"] = orchestrator.check_mast(cfg, policy, args.allow_labhand,
                                                 "; ".join((rec or {}).get("reasons") or []) or "--mast")
        untrusted.require_info(rec, fields["mast"], args.allow_labhand, project)
    except (OrchestratorError, untrusted.MastRefused) as e:     # ext.MastUnavailable too: plugin absent / broken
        raise UsageError(str(e))
    if rec:
        fields["mast_auto"] = rec
    for line in mast_lines:
        print(line)
    if args.no_setup:
        _refuse_mac_leak(project, fields["allow_mac"])
    wires = not args.no_setup or bool(fields["mast"])
    if wires:                     # before any job exists; checked again under the lock that covers the wiring
        with eureka_guard.guard_lock():
            _refuse_eureka_pane(project)
    job = _new_job(title, "beacon", holds=screen + ([resources.MAC] if fields["allow_mac"] else []) or None, **fields)
    for line in desk.hint(screen, fields):
        print(line)
    if not run:
        run = os.path.join(config.expand(cfg["beacon_runs"]), job.id)
        job.update(beacon_run=run)
    if not existing:
        job.p("checklist.md").write_text(checklist_text, encoding="utf-8")
        _run_steps(job, [orchestrator.init_steps(bpy, run, str(job.p("checklist.md")), project, title, mode,
                                                 model_table.marks(model, args.set), defaults=config.beacon_default_sets(cfg))], project)
    # An Eureka pane must not open between the check and the wiring (`eureka_guard`): one lock over both.
    with eureka_guard.guard_lock() if wires else contextlib.nullcontext():
        if wires:
            try:
                _refuse_eureka_pane(project)
            except UsageError as e:
                orchestrator.fail_job(job, str(e))
                raise
        if not args.no_setup:
            _run_steps(job, [orchestrator.setup_step(bpy, project, args.allow_labhand and not fields["mast"],
                                                     fields["allow_mac"])], project)
        why = orchestrator.mac_leak(project, fields["allow_mac"])    # a setup-project that kept a labhand-mac
        if why:
            orchestrator.fail_job(job, why)
            raise UsageError(why)
        if fields["allow_labhand"] and not fields["mast"]:
            try:
                warn = untrusted.direct_denied_warning(project)
            except untrusted.MastRefused as e:
                orchestrator.fail_job(job, str(e))
                raise UsageError(str(e))
            if warn:
                print(warn)
        if fields["mast"]:      # a bare job has no teardown: its runner strips the record in its meta at the end
            try:            # the plugin's wire_bare: take over an ended bare job's entries, wire, record mast_dir
                lines = untrusted.hook("bare --mast job", "wire_bare", job, project, run, fields["mast"])
            except untrusted.MastRefused as e:
                e = e.error if isinstance(e, untrusted.HookFailed) else e
                orchestrator.fail_job(job, f"--mast wiring failed: {e}")
                raise OperationFailed(f"--mast wiring failed: {e}")
            for line in lines:
                print(line)
    job.update(command=beacon_command(job.meta))
    return launch(job, cfg, args)


def _run_steps(job, steps, project):
    try:
        for line in orchestrator.run_steps(job, steps, beacon_env(job.meta), project):
            print(line)
    except OperationFailed:
        raise                     # a beacon step was attempted and failed: exit 1, as for a task
    except OrchestratorError as e:
        raise UsageError(str(e))


def _refuse_eureka_pane(project):
    try:
        eureka_guard.refuse_wiring(project)
    except OrchestratorError as e:
        raise UsageError(str(e))


def _refuse_mac_leak(cwd, allow_mac=False):
    """A job whose directory is wired with labhand-mac (e.g. left by a bare `beacon --allow-mac` job) needs
    `--allow-mac` (and with it the `mac-desktop` hold): refused before any job exists."""
    why = orchestrator.mac_leak(cwd, allow_mac)
    if why:
        raise UsageError(why)


_NO_TASK = "(single job)"   # blockers' task id for a job without a task: every live holder and queued task counts


def cmd_status(args):
    job = jobs.resolve(args.job)
    if args.json:
        print(json.dumps(digest.info(job), indent=2, ensure_ascii=False, default=str))
    else:
        print(digest.status_line(job))
    return 0


def cmd_wait(args):
    job = jobs.resolve(args.job)
    st = wait_for(job, args.timeout, args.interval)
    print(digest.status_line(job))
    return 0 if st not in jobs.ACTIVE else EXIT_RUNNING


def cmd_digest(args):
    job = jobs.resolve(args.job)
    # a --mast task: sample-derived spans marked, a header line first (the Mast plugin); refused when it cannot be
    asked = getattr(args, "max_chars", None)
    whole = digest.digest(job, full=args.full, max_chars=16000 if asked is None else asked)
    text = _marked(job, untrusted.job_text, whole)
    if asked is None and text == whole and brief.on(args):   # a marked text is the plugin's: left whole
        text = brief.digest(text, job.id)
    print(text)
    return 0


def _task_data(job):
    try:
        return tasks.resolve(job.meta["task"]).data if job.meta.get("task") else {}
    except Exception:  # noqa: BLE001 - a task removed since: the job's meta alone decides
        return {}


def _marked(job, mark, value):
    """digest / result through `untrusted` (FAIL CLOSED): a refusal is a usage refusal, nothing shown."""
    try:
        return mark(job, value, _task_data(job))
    except untrusted.MastRefused as e:
        raise UsageError(str(e))


def cmd_result(args):
    job = jobs.resolve(args.job)
    r = job.result
    if r is None:
        print(f"job {job.id} is {job.status()}: no result yet")
        return EXIT_RUNNING if job.status() in jobs.ACTIVE else 1
    header, r = _marked(job, untrusted.job_result, r)     # a --mast task: marked strings, the header ...
    if header:     # ... in the JSON (field `mast_marking`) and on stderr: stdout stays one JSON document
        print(header, file=sys.stderr)
        r = dict(r, mast_marking=header) if isinstance(r, dict) else {"mast_marking": header, "result": r}
    print(json.dumps(r, indent=2, ensure_ascii=False, default=str))
    return 0


def cmd_tail(args):
    from . import stream
    job = jobs.resolve(args.job)
    if job.meta.get("kind") == "beacon":
        f = digest._latest_session_file(job.meta.get("beacon_run") or "")
        evs = stream.load_events(f) if f else []
    else:
        evs = stream.load_events(job.p("stream.jsonl"))
    for line in stream.timeline(evs, width=args.width, last=args.n):
        print(line)
    print(digest.status_line(job).splitlines()[0])
    return 0


def cmd_view(args):
    return view.view(jobs.resolve(args.job), follow=args.follow)


def cmd_window(args):
    job = jobs.resolve(args.job)
    # a running job's window closes itself at the end; a finished job's waits for Enter
    ok, why = view.open_window(job, autoclose=job.status() in jobs.ACTIVE)
    print("Terminal window opened" if ok else f"could not open a window: {why}")
    return 0 if ok else 1


def cmd_stop(args):
    job = jobs.resolve(args.job)
    if job.status() not in jobs.ACTIVE:
        print(f"job {job.id} is already {job.status()}")
        return 0
    for line in jobs.stop(job):
        print(line)
    wait_for(job, 15, 0.5)
    print(digest.status_line(job))
    return 0


def cmd_list(args):
    rows = jobfind.shown()[-args.n:]
    if not rows:
        print("no jobs yet")
        return 0
    for j in rows:
        m, r = j.meta, j.result or {}
        print(f"{j.id:<50} {j.status():<11} {m.get('kind', '?'):<6} {digest.fmt_dur(j.elapsed()):>7} "
              f"{digest.fmt_cost(r.get('cost_usd')) if r.get('cost_usd') is not None else '':>7}  "
              f"{m.get('task') or os.path.basename(m.get('cwd') or '')}")
    return 0
