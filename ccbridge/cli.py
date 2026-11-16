# -*- coding: utf-8 -*-
"""ccbridge command line. Exit codes: 0 ok, 1 error, 2 usage, 3 still running / nothing needs you yet."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import __version__, config, digest, jobs, orchestrator, resources, tasks, view, windows
from .orchestrator import OrchestratorError
from .runner import beacon_command, beacon_env, claude_command, display_command

EXIT_RUNNING = 3


class UsageError(Exception):
    pass


# --- helpers ------------------------------------------------------------------------------------
def find_claude(cfg):
    c = cfg.get("claude") or ""
    if c:
        if os.sep in c or c.startswith("~"):
            return config.expand(c)
        return shutil.which(c) or c
    return shutil.which("claude") or config.expand("~/.local/bin/claude")


def _executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def read_text_arg(value, what):
    if value == "-":
        return sys.stdin.read()
    try:
        return Path(config.expand(value)).read_text(encoding="utf-8")
    except OSError as e:
        raise UsageError(f"cannot read the {what}: {e}")


def read_brief(args):
    if getattr(args, "prompt", None):
        return args.prompt
    if args.brief:
        return read_text_arg(args.brief, "brief")
    raise UsageError("give the task with --brief FILE (or - for stdin) or --prompt TEXT")


def title_of(text, fallback):
    for line in (text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:70]
    return fallback


def check_mode(mode):
    if mode and mode not in config.PERMISSION_MODES:
        raise UsageError(f"--permission-mode must be one of {', '.join(config.PERMISSION_MODES)}")
    return mode


def wait_for(job, timeout, interval=3.0):
    deadline = time.time() + max(0.0, timeout)
    while job.status() in jobs.ACTIVE and time.time() < deadline:
        time.sleep(max(0.1, min(interval, deadline - time.time())))
    return job.status()


def launch(job, cfg, args):
    busy = jobs.active_job_in(job.meta["cwd"], exclude=job.id)
    if busy:
        orchestrator.fail_job(job, f"job {busy.id} already runs in {job.meta['cwd']}")
        raise UsageError(f"job {busy.id} already runs in {job.meta['cwd']} (one job per working tree; "
                         "use `ccbridge task new --worktree yes` for parallel work in one repo)")
    pid = jobs.spawn_runner(job)
    m = job.meta
    print(f"job {job.id} started (runner pid {pid})")
    print(f"  kind {m['kind']} · cwd {m['cwd']} · mode {m.get('permission_mode') or 'default'}"
          + (f" · session {m['session_id']}" if m.get("session_id") else "")
          + (f" · run {m['beacon_run']}" if m.get("beacon_run") else ""))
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
    cwd = config.expand(args.cwd)
    if not os.path.isdir(cwd):
        raise UsageError(f"--cwd {cwd} is not a directory")
    prompt = read_brief(args)
    if not prompt.strip():
        raise UsageError("the brief is empty")
    claude = find_claude(cfg)
    if not _executable(claude):
        raise UsageError(f"claude CLI not found ({claude}); set \"claude\" in {config.path()}")
    mode = check_mode(args.permission_mode or cfg["permission_mode"])
    job = jobs.new_job(args.title or title_of(prompt, "task"), "claude", cwd=cwd, claude=claude,
                       permission_mode=mode, model=args.model or cfg["model"], session_id=str(uuid.uuid4()),
                       resume=False, parent=None, max_budget_usd=args.max_budget_usd,
                       add_dirs=[config.expand(d) for d in args.add_dir or []], contract=not args.no_contract)
    job.p("brief.md").write_text(prompt, encoding="utf-8")
    job.update(command=display_command(claude_command(job.meta, cfg, prompt), prompt))
    return launch(job, cfg, args)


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
    busy = [j.id for j in jobs.all_jobs() if j.meta.get("session_id") == sid and j.status() in jobs.ACTIVE]
    if busy:
        raise UsageError(f"session {sid} is in use by running job {busy[0]}")
    prompt = read_brief(args)
    if not prompt.strip():
        raise UsageError("the brief is empty")
    claude = find_claude(cfg)
    if not _executable(claude):
        raise UsageError(f"claude CLI not found ({claude})")
    mode = check_mode(args.permission_mode or pm.get("permission_mode") or cfg["permission_mode"])
    job = jobs.new_job(args.title or ("follow-up: " + title_of(prompt, pm.get("title", "task")))[:70], "claude",
                       cwd=pm["cwd"], claude=claude, permission_mode=mode, model=args.model or pm.get("model") or "",
                       session_id=sid, resume=True, parent=parent.id, max_budget_usd=args.max_budget_usd,
                       add_dirs=pm.get("add_dirs") or [], contract=pm.get("contract", True) and not args.no_contract)
    job.p("brief.md").write_text(prompt, encoding="utf-8")
    job.update(command=display_command(claude_command(job.meta, cfg, prompt), prompt))
    return launch(job, cfg, args)


def cmd_beacon(args):
    """A bare beacon job (no task dossier). Tasks (`ccbridge task new`) are the normal path."""
    cfg = config.load()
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
    job = jobs.new_job(title, "beacon", cwd=project, beacon_home=bhome, beacon_python=bpy, beacon_run=run,
                       permission_mode=mode, model=args.model or cfg["model"], session_id=None)
    if not run:
        run = os.path.join(config.expand(cfg["beacon_runs"]), job.id)
        job.update(beacon_run=run)
    steps = []
    if not existing:
        job.p("checklist.md").write_text(checklist_text, encoding="utf-8")
        steps.append(orchestrator.init_steps(bpy, run, str(job.p("checklist.md")), project, title, mode, args.set))
    if not args.no_setup:
        steps.append(orchestrator.setup_step(bpy, project, args.allow_labhand))
    try:
        for line in orchestrator.run_steps(job, steps, beacon_env(job.meta), project):
            print(line)
    except OrchestratorError as e:
        raise UsageError(str(e))
    job.update(command=beacon_command(job.meta))
    return launch(job, cfg, args)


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
    print(digest.digest(jobs.resolve(args.job), full=args.full, max_chars=args.max_chars))
    return 0


def cmd_result(args):
    job = jobs.resolve(args.job)
    r = job.result
    if r is None:
        print(f"job {job.id} is {job.status()}: no result yet")
        return EXIT_RUNNING if job.status() in jobs.ACTIVE else 1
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


def cmd_cleanup(args):
    if not args.dry_run:
        orchestrator.refuse_inside_worker()     # closing windows acts for Ve
    rep = windows.cleanup(dry_run=args.dry_run)
    for line in windows.report_lines(rep, args.dry_run):
        print(line)
    return 1 if rep.get("errors") else 0


def cmd_window_internal(args):
    """Hidden `_window`: steps run inside Terminal windows (see windows.py)."""
    if args.op == "close":
        return windows.close_job_window(jobs.resolve(args.job), args.tty)
    if args.op == "wait":
        out = windows.close_if_idle(args.window, args.tty)
        windows._log(args.log, f"window {args.window}: {out}")
        return 0
    if not args.dry_run:
        orchestrator.refuse_inside_worker()     # same guard as `cleanup`: closing windows acts for Ve
    return windows.run_helper(args.out, args.dry_run, args.tty)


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
    rows = jobs.all_jobs()[-args.n:]
    if not rows:
        print("no jobs yet")
        return 0
    for j in rows:
        m, r = j.meta, j.result or {}
        print(f"{j.id:<50} {j.status():<11} {m.get('kind', '?'):<6} {digest.fmt_dur(j.elapsed()):>7} "
              f"{digest.fmt_cost(r.get('cost_usd')) if r.get('cost_usd') is not None else '':>7}  "
              f"{m.get('task') or os.path.basename(m.get('cwd') or '')}")
    return 0


# --- tasks --------------------------------------------------------------------------------------
def _holds_arg(values):
    try:
        return resources.parse(values)
    except resources.ResourceError as e:
        raise UsageError(str(e))


def cmd_task_new(args):
    holds = _holds_arg(args.hold)       # a bad name is refused before anything is read or created
    cfg = config.load()
    spec = read_text_arg(args.spec, "spec")
    checklist = read_text_arg(args.checklist, "checklist")
    title = args.title or title_of(spec, "task")
    t, lines = orchestrator.create_task(
        cfg, args.repo, title, spec, checklist, worktree_mode=args.worktree, links=args.link or [],
        model=args.model or "", mode=check_mode(args.permission_mode) if args.permission_mode else None,
        sets=args.set or [], allow_labhand=args.allow_labhand, window=not args.no_window, holds=holds)
    print("\n".join(lines))
    print(f"  dossier {t.dir}")
    if args.wait:
        return cmd_tick(argparse.Namespace(wait=args.wait, interval=10, no_window=args.no_window))
    return 0


def cmd_task_list(args):
    ts = tasks.all_tasks()
    if not args.all:
        ts = [t for t in ts if t.status() not in tasks.FINAL] + [t for t in ts if t.status() in tasks.FINAL][-3:]
    if not ts:
        print("no tasks")
    for t in ts:
        d = t.data
        print(f"{t.id:<36} {t.status():<18} {os.path.basename(d.get('repo') or '')}"
              f"{' (wt)' if d.get('worktree') else ''} · {len(d.get('jobs') or [])} job(s) · {d.get('title')}")
    return 0


def _tail(text, n):
    lines = text.rstrip("\n").splitlines()
    return "\n".join(lines[-n:])


def cmd_task_show(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    d = t.data
    print(f"TASK {t.id} · {t.status()} · {d.get('title')}")
    print(f"repo {d.get('repo')} · workdir {d.get('workdir')}"
          + (f" · branch {d.get('branch')} from {d.get('base_branch')} ({d.get('worktree_reason')})"
             if d.get("worktree") else ""))
    print(f"run {d.get('beacon_run')} · mode {d.get('permission_mode')} · wired {bool(d.get('wired'))}"
          + (" (was wired before)" if d.get("pre_wired") else ""))
    if d.get("graph_url"):
        print(f"graph {d['graph_url']}")
    holds = list(d.get("holds") or [])
    print("holds " + (", ".join(holds) if holds else "nothing") + " (exclusive resources, for each new job)")
    if t.status() == "queued":
        why = resources.reason(resources.blockers(t.id, holds)) if holds else ""
        print("queued: " + (why or "waiting for a free slot (`ccbridge tick` starts it)"))
    for j in t.jobs:
        r = j.result or {}
        held = jobs.holds_now(j)
        print(f"  job {j.id} · {j.status()} · {digest.fmt_dur(j.elapsed())}" + (f" · {r['why']}" if r.get("why") else "")
              + (f" · holds {', '.join(held)}" if held else ""))
    print("\nSPEC (head):\n" + "\n".join(t.read("spec.md").splitlines()[:args.spec_lines]))
    print("\nDECISIONS (tail):\n" + _tail(t.read("decisions.md"), args.tail))
    print("\nPROGRESS (tail):\n" + _tail(t.read("progress.md"), args.tail))
    if t.status() not in tasks.FINAL:
        try:
            print("\n" + orchestrator.questions_text(cfg, t))
        except Exception as e:  # noqa: BLE001 - the run may not exist yet
            print(f"\n(ledger not readable: {e})")
        a = orchestrator.attention(orchestrator.task_view(cfg, t))
        print("\nNEEDS YOU: " + (a or "nothing"))
    return 0


def cmd_task_continue(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    job, lines = orchestrator.continue_task(t, cfg, note=args.note, window=not args.no_window)
    print("\n".join(lines))
    return 0


def cmd_task_finish(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    msg = read_text_arg(args.message_file, "message") if args.message_file else args.message
    for line in orchestrator.finish_task(t, cfg, commit=not args.no_commit, message=msg, trailers=args.trailer,
                                         force=args.force):
        print(line)
    print(f"task {t.id} done")
    return 0


def cmd_task_abandon(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.abandon_task(t, cfg, args.why)))
    return 0


def cmd_task_hold(args):
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.set_holds(t, args.resources, clear=args.clear, why=args.why or "")))
    return 0


def cmd_resources(args):
    print(resources.report())
    return 0


def cmd_task_note(args):
    orchestrator.refuse_inside_worker()
    t = tasks.resolve(args.task)
    t.note(args.text)
    print(f"noted in {t.p('progress.md')}")
    return 0


# --- the orchestrator's answers -------------------------------------------------------------------
def cmd_questions(args):
    cfg = config.load()
    ts = [tasks.resolve(args.task)] if args.task else [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL]
    if not ts:
        print("no open tasks")
    for t in ts:
        try:
            print(orchestrator.questions_text(cfg, t))
        except Exception as e:  # noqa: BLE001
            print(f"task {t.id}: ledger not readable ({e})")
    return 0


def cmd_answer(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    s = orchestrator.ledger_state(cfg, t)
    q = next((q for q in s["questions"] if int(q["id"]) == args.qid), None)
    if q is None:
        raise UsageError(f"question #{args.qid} is not open in task {t.id}")
    r = orchestrator.ledger_op(cfg, t, "answer", qid=args.qid, text=args.text)
    t.log_decision(f"answer #{args.qid}", q.get("node_id") or "", f"Q ({q['kind']}): {q['question']}\nA: {args.text}",
                   args.why)
    print(f"answered #{args.qid} in {t.id}" + (f"; reopened {', '.join(r.get('reopened') or [])}"
                                               if isinstance(r, dict) and r.get("reopened") else ""))
    return 0


def cmd_verify(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    accept = args.reject is None
    note = args.note or ("verified by the orchestrator" if accept else args.reject)
    orchestrator.ledger_op(cfg, t, "verify", problem=args.problem, accept=accept, note=note)
    t.log_decision("verify" if accept else "reject", args.problem, note, args.why)
    print(f"{args.problem} {'accepted' if accept else 'rejected'} in {t.id}")
    return 0


def cmd_problems(args):
    cfg = config.load()
    ts = [tasks.resolve(args.task)] if args.task else [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL]
    if not ts:
        print("no open tasks")
    for t in ts:
        try:
            print(orchestrator.problems_text(cfg, t))
        except Exception as e:  # noqa: BLE001
            print(f"task {t.id}: ledger not readable ({e})")
    return 0


def cmd_review_problem(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    accept = args.review == "accept"
    orchestrator.review_problem(cfg, t, args.problem, accept, args.why)
    print(f"{args.problem} {'accepted: it is part of the run' if accept else 'rejected'} in {t.id}"
          + (f"; `ccbridge task continue {t.id}` if the worker has stopped" if accept and t.status() != "running" else ""))
    return 0


def cmd_problem_add(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    _r, lines = orchestrator.add_problem(cfg, t, args.title, args.rationale, verify=args.verify,
                                         allow_passing=args.allow_passing, why=args.why)
    print("\n".join(lines))
    print(f"logged in {t.p('decisions.md')}"
          + (f"; `ccbridge task continue {t.id} --note ...` hands it to the worker"
             if t.data.get("mode") != "plan" and t.status() != "running" else ""))
    return 0


def cmd_problem_set_verify(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.set_verify(cfg, t, args.problem, args.cmd, allow_passing=args.allow_passing,
                                            why=args.why)))
    return 0


def cmd_pick(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    orchestrator.ledger_op(cfg, t, "pick", node=args.node)
    t.log_decision("pick", args.node, f"{args.node} goes next", args.why)
    print(f"{args.node} picked in {t.id}")
    return 0


def cmd_reopen(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    orchestrator.ledger_op(cfg, t, "reopen", node=args.node, note=args.note or "")
    t.log_decision("reopen", args.node, args.note or "", args.why)
    print(f"{args.node} reopened in {t.id}")
    return 0


def cmd_lead(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    nid = orchestrator.ledger_op(cfg, t, "add", parent=args.parent, title=args.title, rationale=args.rationale or "",
                                 kind=args.kind or "")
    if args.pick:
        orchestrator.ledger_op(cfg, t, "pick", node=nid)
    t.log_decision("lead", nid, f"{args.title}" + (f"\n{args.rationale}" if args.rationale else ""), args.why)
    print(f"added {nid} under {args.parent} in {t.id}" + (" and picked it" if args.pick else ""))
    return 0


# --- plans: the orchestrator's own work, tracked like a beacon run ---------------------------------------
def cmd_plan_new(args):
    cfg = config.load()
    text = read_text_arg(args.checklist, "checklist") if args.checklist else None
    title = args.title or title_of(text or "", "plan")
    t, lines = orchestrator.create_plan(cfg, title, text, workdir=args.workdir, run=args.run, sets=args.set or [])
    print("\n".join(lines))
    print(f"  dossier {t.dir}")
    return 0


def _ledger(args, op, **kw):
    cfg = config.load()
    t = tasks.resolve(args.task)
    return t, orchestrator.ledger_op(cfg, t, op, **kw)


def cmd_plan_start(args):
    _ledger(args, "start", node=args.node)
    print(f"{args.node} in progress")
    return 0


def cmd_plan_add(args):
    _, nid = _ledger(args, "add", parent=args.parent, title=args.title, rationale=args.rationale or "",
                     kind=args.kind or "")
    print(f"added {nid}")
    return 0


def cmd_plan_evidence(args):
    content = read_text_arg(args.content_file, "content") if args.content_file else args.content
    _, r = _ledger(args, "evidence", node=args.node, summary=args.summary, content=content, ref=args.ref or "",
                   kind=args.kind)
    r = r if isinstance(r, dict) else {"id": r}
    print(f"evidence #{r.get('id')} on {args.node}"
          + (f" (same content as #{r['duplicate_of']}: does not count as new)" if r.get("duplicate_of") else ""))
    return 0


def cmd_plan_close(args):
    _ledger(args, "status", node=args.node, status=args.status, reason=args.reason or "",
            assumption=args.assumption or "", evidence=args.evidence or [])
    print(f"{args.node} -> {args.status}")
    return 0


def cmd_plan_propose(args):
    _, r = _ledger(args, "propose", problem=args.problem, candidate=args.candidate, evidence=args.evidence,
                   summary=args.summary or "")
    r = r or {}
    print(f"{args.problem}: {r.get('status')}" + (f" · {stream_one_line(r.get('detail'))}" if r.get("detail") else ""))
    return 0 if r.get("status") in ("done", "pending_verification") else 1


def stream_one_line(text, n=600):
    from . import stream
    return stream.one_line(text, n)


def cmd_graph(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    url = orchestrator.write_graph(cfg, t.data.get("beacon_run") or "")
    if not url:
        print(f"task {t.id} has no beacon run yet")
        return 1
    t.update(graph_url=url)
    print(url)
    return 0


def cmd_board(args):
    text, _ = orchestrator.board(config.load(), include_done=args.done)
    print(text)
    return 0


def cmd_tick(args):
    """Start queued tasks, then wait (up to --wait) until something needs the orchestrator.
    Exit 0 = something new needs you or nothing is running; 3 = still running, nothing new needs you yet.
    What already needed the orchestrator before the tick began (a task waiting for `task finish`, an undecided
    proposed problem, an open question or candidate, a job that had ended) does not end the wait while another
    job runs: it is listed, but only a change since the tick began (a job needing the orchestrator or ending,
    a new question, candidate or proposed problem) or the timeout returns."""
    orchestrator.refuse_inside_worker()     # tick starts queued tasks: the orchestrator's call
    cfg = config.load()
    window = not getattr(args, "no_window", False)
    deadline = time.time() + float(args.wait or 0)
    old = _tick_baseline(cfg)
    while True:
        # Look at the jobs BEFORE building the board: if nothing ran then, the board is final. A job that
        # ends while the board is built is caught by the next round instead of leaving a stale "running".
        was_running = bool(jobs.active_jobs())
        text, items = orchestrator.tick_items(cfg, window=window)
        fresh = [i for i in items if set(i.get("signals") or ()) - old.get(i["id"], set())]
        if fresh or not was_running:
            print(text)
            return 0
        if time.time() >= deadline:
            if not jobs.active_jobs():          # it ended just now: show the board as it is now
                text, _ = orchestrator.tick_items(cfg, window=window)
                print(text)
                return 0
            print(text)
            return EXIT_RUNNING
        time.sleep(max(0.2, min(float(args.interval), deadline - time.time())))


def _tick_baseline(cfg):
    """{task id: signals} of what needed the orchestrator before this tick (read-only: starts nothing).
    The state of a task whose job ran when the snapshot began is never old: if that job ended while the
    snapshot was built, the change happened during the tick."""
    ran = {j.meta.get("task") for j in jobs.active_jobs()}
    _, items = orchestrator.board_items(cfg)
    return {i["id"]: {s for s in i.get("signals") or () if not (i["id"] in ran and s.startswith("state:"))}
            for i in items}


def cmd_run_config(args, task, pairs):
    """`ccbridge config <task> [KEY=VALUE ...]`: the beacon run's config (a task's or a plan's)."""
    cfg = config.load()
    t = tasks.resolve(task)
    eff, keys = orchestrator.run_config(cfg, t, pairs, why=args.why or "")
    if keys:
        print(f"set {', '.join(f'{k}={eff.get(k)!r}' for k in keys)} on {t.id}'s run (actor orchestrator)")
    print(f"# beacon run {t.data.get('beacon_run')} ({t.id})")
    print(json.dumps(eff, indent=2, ensure_ascii=False, default=str))
    return 0


def cmd_config(args):
    if args.pairs and "=" not in args.pairs[0]:     # a task id first: that task's beacon run, not ccbridge's file
        if args.init:
            raise UsageError("--init is for ccbridge's own config file, not a task's run")
        return cmd_run_config(args, args.pairs[0], args.pairs[1:])
    if args.why:
        raise UsageError("--why goes with `ccbridge config <task> KEY=VALUE`")
    if args.init:
        if config.path().exists():
            print(f"{config.path()} already exists")
        else:
            config.save({})
            print(f"wrote {config.path()} with the defaults")
    if args.pairs:
        updates = {}
        for kv in args.pairs:
            k, sep, v = kv.partition("=")
            if not sep or k not in config.DEFAULTS:
                raise UsageError(f"KEY=VALUE with KEY one of: {', '.join(config.DEFAULTS)}")
            try:
                updates[k] = json.loads(v)
            except ValueError:
                updates[k] = v
        config.save(updates)
        print(f"updated {config.path()}: {', '.join(updates)}")
    cfg = config.load()
    print(f"# {config.path()}" + ("" if config.path().exists() else " (not created: defaults; `ccbridge config --init`)"))
    print(json.dumps(cfg, indent=2, ensure_ascii=False))
    return 0


def cmd_doctor(args):
    cfg = config.load()
    rows = []

    def row(level, what, detail=""):
        rows.append(level)
        print(f"{level:<4} {what}" + (f": {detail}" if detail else ""))

    row("OK", "ccbridge", f"{__version__} at {config.repo_root()} · python {sys.version.split()[0]}")
    row("OK" if config.path().exists() else "INFO", "config", str(config.path())
        + ("" if config.path().exists() else " (not created; defaults apply; `ccbridge config --init`)"))
    claude = find_claude(cfg)
    if _executable(claude):
        try:
            v = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
            row("OK", "claude", f"{claude} · {v}")
            a = subprocess.run([claude, "auth", "status"], capture_output=True, text=True, timeout=30).stdout
            try:
                st = json.loads(a)
                row("OK" if st.get("loggedIn") else "FAIL", "login",
                    f"{st.get('authMethod')} · {st.get('subscriptionType') or ''} · expires {st.get('loginExpiresAt')}")
            except ValueError:
                row("WARN", "login", "could not read `claude auth status`")
        except (OSError, subprocess.SubprocessError) as e:
            row("FAIL", "claude", str(e))
    else:
        row("FAIL", "claude", f"not found ({claude})")
    if os.environ.get("ANTHROPIC_API_KEY"):
        row("WARN", "ANTHROPIC_API_KEY is set", "Claude Code will bill the API instead of the subscription")
    row("OK", "permission mode", cfg["permission_mode"] or "Claude Code default")
    row("OK", "parallel jobs", f"at most {cfg['max_parallel']}")
    try:
        config.jobs_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        row("OK", "jobs dir", str(config.jobs_dir()))
    except OSError as e:
        row("FAIL", "jobs dir", str(e))
    if sys.platform == "darwin":
        row("OK" if shutil.which("open") else "WARN", "Terminal windows", "open -a Terminal <job>/view.command")
    try:
        bhome, bpy = orchestrator.beacon_paths(cfg)
        p = subprocess.run([bpy, "-c", "import mcp, beacon.ledger as l; print('mcp ok; orchestrator actor:', "
                                       "'orchestrator' in getattr(l, 'HUMAN_ACTORS', ()))"],
                           capture_output=True, text=True, timeout=60, env=dict(os.environ, PYTHONPATH=bhome))
        out = (p.stdout or p.stderr).strip()[:160]
        row("OK" if p.returncode == 0 and "True" in out else "WARN", "beacon", f"{bhome} · {out}")
    except OrchestratorError as e:
        row("WARN", "beacon", str(e))
    if not cfg.get("git_name") or not cfg.get("git_email"):
        row("INFO", "git identity", "git_name / git_email not set: task commits use git's own config")
    if not (os.environ.get("BEACON_API_KEY") or os.environ.get("BEACON_API_KEY_FILE")):
        row("INFO", "BEACON_API_KEY", "not set: beacon's lighthouse / decider / classifier fall back; "
                                     "the orchestrator answers what reaches it")
    return 1 if "FAIL" in rows else 0


# --- parser -------------------------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(prog="ccbridge", description="Drive Claude Code (claude -p) from an orchestrator.")
    ap.add_argument("--version", action="version", version=f"ccbridge {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def task_args(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--brief", help="file with the task brief (- = stdin)")
        g.add_argument("--prompt", help="the task as text")
        p.add_argument("--title")
        p.add_argument("--model")
        p.add_argument("--permission-mode")
        p.add_argument("--max-budget-usd", type=float)
        p.add_argument("--no-contract", action="store_true", help="do not append the report contract")
        p.add_argument("--no-window", action="store_true")
        p.add_argument("--wait", type=float, metavar="SECONDS", help="block up to SECONDS for the job to end")

    p = sub.add_parser("run", help="start Claude Code on a brief (no beacon)")
    p.add_argument("--cwd", required=True, help="the project directory Claude Code works in")
    p.add_argument("--add-dir", action="append", help="another directory Claude Code may use")
    task_args(p)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("resume", help="send a follow-up to a finished job's session (keeps its context)")
    p.add_argument("job")
    task_args(p)
    p.set_defaults(fn=cmd_resume)

    p = sub.add_parser("beacon", help="a bare beacon job without a task dossier")
    p.add_argument("--cwd", required=True, help="the worker project directory")
    p.add_argument("--checklist", help="checklist file for a new run")
    p.add_argument("--run", help="run directory (default: <beacon_runs>/<job id>); an existing run continues")
    p.add_argument("--title")
    p.add_argument("--model")
    p.add_argument("--permission-mode")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="beacon config for a new run")
    p.add_argument("--no-setup", action="store_true", help="the project is already wired (skip setup-project)")
    p.add_argument("--allow-labhand", action="store_true", help="setup-project --allow-labhand")
    p.add_argument("--no-window", action="store_true")
    p.add_argument("--wait", type=float, metavar="SECONDS")
    p.set_defaults(fn=cmd_beacon)

    # tasks
    tp = sub.add_parser("task", help="tasks: a request from Ve, its dossier, its beacon run")
    tsub = tp.add_subparsers(dest="task_cmd", required=True)
    p = tsub.add_parser("new", help="create a task and start it under beacon (or queue it)")
    p.add_argument("--repo", required=True)
    p.add_argument("--spec", required=True, help="spec.md: request, Ve's answers, scope, done criteria (- = stdin)")
    p.add_argument("--checklist", required=True, help="beacon checklist")
    p.add_argument("--title")
    p.add_argument("--worktree", choices=("auto", "yes", "no"), default="auto",
                   help="auto: a worktree when another task is open on the repo or the checkout is not clean")
    p.add_argument("--link", action="append", help="another untracked path the worktree gets as a symlink")
    p.add_argument("--model")
    p.add_argument("--permission-mode")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="beacon config for the run")
    p.add_argument("--allow-labhand", action="store_true")
    p.add_argument("--hold", action="append", metavar="R[,R...]",
                   help="exclusive lab resource(s) its jobs hold (repeatable): windows-desktop, utm, kali, or any "
                        "[a-z0-9][a-z0-9-]* name; the task is queued while another task's live job holds one")
    p.add_argument("--no-window", action="store_true")
    p.add_argument("--wait", type=float, metavar="SECONDS", help="then wait like `tick --wait`")
    p.set_defaults(fn=cmd_task_new)
    p = tsub.add_parser("list")
    p.add_argument("--all", action="store_true")
    p.set_defaults(fn=cmd_task_list)
    p = tsub.add_parser("show")
    p.add_argument("task", nargs="?")
    p.add_argument("--tail", type=int, default=25)
    p.add_argument("--spec-lines", type=int, default=40)
    p.set_defaults(fn=cmd_task_show)
    p = tsub.add_parser("continue", help="relaunch the task's beacon run after answering")
    p.add_argument("task")
    p.add_argument("--note")
    p.add_argument("--no-window", action="store_true")
    p.set_defaults(fn=cmd_task_continue)
    p = tsub.add_parser("finish", help="teardown beacon, commit (as configured), merge a worktree, close")
    p.add_argument("task")
    p.add_argument("--message")
    p.add_argument("--message-file")
    p.add_argument("--trailer", action="append", help="extra commit trailer line")
    p.add_argument("--no-commit", action="store_true", help="create no commit (no merge either): the changes stay uncommitted in the checkout, "
                   "or in the worktree, which is kept with its branch (removed with it when nothing is uncommitted and "
                   "the branch has no commits of its own)")
    p.add_argument("--force", action="store_true", help="finish although problems are not done")
    p.set_defaults(fn=cmd_task_finish)
    p = tsub.add_parser("abandon")
    p.add_argument("task")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_task_abandon)
    p = tsub.add_parser("hold", help="change the exclusive resources a task holds (from its next job on)")
    p.add_argument("task")
    p.add_argument("resources", nargs="*", metavar="R")
    p.add_argument("--clear", action="store_true", help="hold nothing")
    p.add_argument("--why")
    p.set_defaults(fn=cmd_task_hold)
    p = tsub.add_parser("note", help="append to the task's progress.md")
    p.add_argument("task")
    p.add_argument("text")
    p.set_defaults(fn=cmd_task_note)

    p = sub.add_parser("questions", help="open questions and candidates to verify (all open tasks by default)")
    p.add_argument("task", nargs="?")
    p.set_defaults(fn=cmd_questions)
    p = sub.add_parser("answer", help="answer a run's question as the orchestrator")
    p.add_argument("task")
    p.add_argument("qid", type=int)
    p.add_argument("text")
    p.add_argument("--why", required=True, help="why this answer (spec section, Ve's answer, evidence)")
    p.set_defaults(fn=cmd_answer)
    p = sub.add_parser("verify", help="accept or reject a candidate as the orchestrator")
    p.add_argument("task")
    p.add_argument("problem")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--accept", action="store_true")
    g.add_argument("--reject", metavar="REASON")
    p.add_argument("--note")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("problems", help="problems the workers proposed, waiting for accept / reject (all open tasks "
                                        "by default)")
    p.add_argument("task", nargs="?")
    p.set_defaults(fn=cmd_problems)
    for name, hlp in (("accept", "accept a proposed problem as the orchestrator: it becomes part of the run"),
                      ("reject", "reject a proposed problem as the orchestrator (--why: at least "
                                 f"{orchestrator.MIN_REASON} characters)")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("task")
        p.add_argument("problem")
        p.add_argument("--why", required=True, help="why (spec section, Ve's answer, evidence)")
        p.set_defaults(fn=cmd_review_problem, review=name)
    pr = sub.add_parser("problem", help="the orchestrator's own problems (a review round's findings) and their "
                                        "verify commands; a verify must fail on the current code")
    prsub = pr.add_subparsers(dest="problem_cmd", required=True)
    p = prsub.add_parser("add", help="add a problem as the orchestrator (accepted at once), with a verify command "
                                     "that fails on the current code")
    p.add_argument("task", help="task or plan id")
    p.add_argument("title", help="the done criterion")
    p.add_argument("--rationale", required=True, help="why it is a problem of its own and how it was found")
    p.add_argument("--verify", metavar="CMD", help="its verify command (run through sh from the task's working "
                                                   "directory, as beacon runs it); checked now: must fail")
    p.add_argument("--allow-passing", action="store_true", help="accept a verify that already passes today")
    p.add_argument("--why", required=True, help="why (the review finding, spec section, Ve's answer)")
    p.set_defaults(fn=cmd_problem_add)
    p = prsub.add_parser("set-verify", help="replace a problem's verify command (it must fail on the current code)")
    p.add_argument("task", help="task or plan id")
    p.add_argument("problem")
    p.add_argument("cmd", metavar="CMD")
    p.add_argument("--allow-passing", action="store_true", help="accept a verify that already passes today")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_problem_set_verify)
    p = sub.add_parser("pick", help="choose which open node goes next")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_pick)
    p = sub.add_parser("reopen")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("--note")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_reopen)
    p = sub.add_parser("lead", help="add a solution / approach of the orchestrator's own")
    p.add_argument("task")
    p.add_argument("parent")
    p.add_argument("title")
    p.add_argument("--rationale")
    p.add_argument("--kind", choices=("solution", "approach"))
    p.add_argument("--pick", action="store_true")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_lead)

    pp = sub.add_parser("plan", help="the orchestrator's own work tracked like a beacon run (ledger + graph)")
    psub = pp.add_subparsers(dest="plan_cmd", required=True)
    p = psub.add_parser("new", help="create a plan from a checklist (or adopt an existing run) and its graph")
    p.add_argument("--title")
    p.add_argument("--checklist")
    p.add_argument("--workdir", help="cwd for the checklist's verify commands (default: here)")
    p.add_argument("--run", help="adopt this existing beacon run instead of creating one")
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p.set_defaults(fn=cmd_plan_new)
    p = psub.add_parser("start", help="mark a todo solution / approach in progress")
    p.add_argument("task")
    p.add_argument("node")
    p.set_defaults(fn=cmd_plan_start)
    p = psub.add_parser("add", help="add a solution (under a problem) or an approach")
    p.add_argument("task")
    p.add_argument("parent")
    p.add_argument("title")
    p.add_argument("--rationale")
    p.add_argument("--kind", choices=("solution", "approach"))
    p.set_defaults(fn=cmd_plan_add)
    p = psub.add_parser("evidence", help="record what a step produced")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("summary")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--content")
    g.add_argument("--content-file")
    p.add_argument("--ref")
    p.add_argument("--kind", default="output", choices=("output", "file", "flag_candidate", "note"))
    p.set_defaults(fn=cmd_plan_evidence)
    p = psub.add_parser("close", help="close a solution / approach")
    p.add_argument("task")
    p.add_argument("node")
    p.add_argument("status", choices=("done", "dead_end", "blocked", "superseded", "abandoned"))
    p.add_argument("--reason")
    p.add_argument("--assumption")
    p.add_argument("--evidence", type=int, nargs="*")
    p.set_defaults(fn=cmd_plan_close)
    p = psub.add_parser("propose", help="submit a problem's result; its verify command runs now")
    p.add_argument("task")
    p.add_argument("problem")
    p.add_argument("candidate")
    p.add_argument("--evidence", type=int, nargs="+", required=True)
    p.add_argument("--summary")
    p.set_defaults(fn=cmd_plan_propose)

    p = sub.add_parser("graph", help="rewrite a task's / plan's graph.html, serve it, print the URL")
    p.add_argument("task", nargs="?")
    p.set_defaults(fn=cmd_graph)

    p = sub.add_parser("resources", help="exclusive lab resources: who holds each (task, job, since), who waits")
    p.set_defaults(fn=cmd_resources)
    p = sub.add_parser("board", help="every task and job, and what needs the orchestrator")
    p.add_argument("--done", type=int, default=3, help="also list the last N finished tasks")
    p.set_defaults(fn=cmd_board)
    p = sub.add_parser("tick", help="start queued tasks; wait until something needs the orchestrator")
    p.add_argument("--wait", type=float, default=0, metavar="SECONDS")
    p.add_argument("--interval", type=float, default=15)
    p.add_argument("--no-window", action="store_true")
    p.set_defaults(fn=cmd_tick)

    for name, fn, hlp in (("status", cmd_status, "one status line (default: the newest job)"),
                          ("result", cmd_result, "result.json of a finished job"),
                          ("view", cmd_view, "print the job as the Terminal window shows it"),
                          ("window", cmd_window, "open a Terminal window following the job"),
                          ("stop", cmd_stop, "stop a running job")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("job", nargs="?")
        if name == "status":
            p.add_argument("--json", action="store_true")
        if name == "view":
            p.add_argument("-f", "--follow", action="store_true")
        p.set_defaults(fn=fn)

    p = sub.add_parser("wait", help="block until the job ends or the timeout passes (exit 3 = still running)")
    p.add_argument("job", nargs="?")
    p.add_argument("--timeout", type=float, default=170)
    p.add_argument("--interval", type=float, default=3)
    p.set_defaults(fn=cmd_wait)

    p = sub.add_parser("digest", help="summary + timeline + final message, for the orchestrator")
    p.add_argument("job", nargs="?")
    p.add_argument("--full", action="store_true")
    p.add_argument("--max-chars", type=int, default=16000)
    p.set_defaults(fn=cmd_digest)

    p = sub.add_parser("tail", help="the last N timeline lines")
    p.add_argument("job", nargs="?")
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--width", type=int, default=160)
    p.set_defaults(fn=cmd_tail)

    p = sub.add_parser("list", help="recent jobs")
    p.add_argument("-n", type=int, default=15)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("config", help="show / create / change ~/.ccbridge/config.json; with a task first, show / "
                                      "change that task's (or plan's) beacon run config (e.g. verify_timeout=900)")
    p.add_argument("--init", action="store_true", help="write the file with the defaults if it is missing")
    p.add_argument("--why", help="with a task: why the run's config changes (logged in decisions.md)")
    p.add_argument("pairs", nargs="*", metavar="[TASK] KEY=VALUE",
                   help="ccbridge's file: JSON values (true, 3, [\"a\"]) or plain strings; a task's run: beacon's "
                        "keys and values, checked by beacon")
    p.set_defaults(fn=cmd_config)

    sub.add_parser("doctor", help="check claude, login, paths, beacon").set_defaults(fn=cmd_doctor)

    p = sub.add_parser("cleanup", help="close the Terminal windows of jobs that are no longer running")
    p.add_argument("--dry-run", action="store_true", help="only list what would be closed")
    p.set_defaults(fn=cmd_cleanup)

    p = sub.add_parser("_window", help=argparse.SUPPRESS)
    wsub = p.add_subparsers(dest="op", required=True)
    w = wsub.add_parser("close")
    w.add_argument("--job", required=True)
    w.add_argument("--tty", default="")
    w = wsub.add_parser("wait")
    w.add_argument("window", type=int)
    w.add_argument("tty")
    w.add_argument("--log", default="")
    w = wsub.add_parser("cleanup")
    w.add_argument("--out", required=True)
    w.add_argument("--dry-run", action="store_true")
    w.add_argument("--tty", default="")
    p.set_defaults(fn=cmd_window_internal)

    p = sub.add_parser("_runner", help=argparse.SUPPRESS)
    p.add_argument("job_dir")
    p.set_defaults(fn=lambda a: __import__("ccbridge.runner", fromlist=["main"]).main(a.job_dir))
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return args.fn(args) or 0
    except (UsageError, OrchestratorError) as e:
        print(f"ccbridge: {e}", file=sys.stderr)
        return 2
    except LookupError as e:
        print(f"ccbridge: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
