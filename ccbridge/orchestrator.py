# -*- coding: utf-8 -*-
"""Tasks under beacon, driven by the orchestrator: create (with a worktree when needed), start, continue,
answer / verify through the ledger, finish (teardown, commit, merge), and the board / tick that tell the
orchestrator what needs it."""
import filecmp
import glob
import json
import os
import re
import shlex
import subprocess
import time

from . import config, digest, jobs, ledgerio, resources, stream, tasks, view, worktree
from .contract import beacon_prompt
from .runner import beacon_command, beacon_env, display_command, notify

# Files beacon's setup-project changes; its backups sit next to them as <file>.beacon-bak.
WIRED_FILES = ("CLAUDE.md", ".mcp.json", ".claude/settings.local.json", ".claude/settings.json", ".claude/beacon")
WORKER_OPEN = ("todo", "in_progress")


class OrchestratorError(Exception):
    pass


def refuse_inside_worker():
    """The orchestrator's commands act for Ve; a Claude Code session (the worker) must not reach them."""
    for var in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE"):
        if os.environ.get(var):
            raise OrchestratorError(f"refused: {var} is set, so this runs inside a Claude Code session; the "
                                    "orchestrator's commands (answer, verify, task finish, ...) are not for the worker")


def beacon_paths(cfg):
    bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
    if not os.path.isfile(os.path.join(bhome, "beacon", "__init__.py")):
        raise OrchestratorError(f"no beacon package in {bhome} (config key beacon_home)")
    if not (os.path.isfile(bpy) and os.access(bpy, os.X_OK)):
        raise OrchestratorError(f"beacon python {bpy} is not executable (config key beacon_python)")
    return bhome, bpy


def inside(child, parent):
    try:
        return os.path.commonpath([os.path.realpath(child), os.path.realpath(parent)]) == os.path.realpath(parent)
    except ValueError:
        return False


def identity(cfg):
    return {"name": cfg.get("git_name") or "", "email": cfg.get("git_email") or ""}


def is_wired(path):
    try:
        with open(os.path.join(path, ".mcp.json"), encoding="utf-8") as fh:
            if '"beacon"' in fh.read():
                return True
    except OSError:
        pass
    return os.path.exists(os.path.join(path, ".claude", "beacon"))


def backups_in(path):
    return sorted(f + ".beacon-bak" for f in WIRED_FILES if os.path.exists(os.path.join(path, f + ".beacon-bak")))


def backup_files(path):
    """Every beacon backup of a wired file in `path`: <file>.beacon-bak and <file>.beacon-bak.old* (relative)."""
    out = set(backups_in(path))
    for f in WIRED_FILES:
        pat = glob.escape(os.path.join(path, f + ".beacon-bak.old")) + "*"
        out.update(os.path.relpath(g, path) for g in glob.glob(pat))
    return sorted(out)


def worktree_backups(d):
    """Every backup a worktree still holds, which removing the worktree would destroy: beacon's backups of the
    wired files, the ones teardown kept, and any untracked or ignored `*.beacon-bak*` (git status hides ignored
    files; `git worktree remove` deletes them). -> relative paths."""
    wd = d["workdir"]
    if not os.path.isdir(wd):
        return []
    out = set(backup_files(wd)) | set(worktree.untracked_backups(wd))
    out.update(b for b in d.get("kept_backups") or [] if os.path.lexists(os.path.join(wd, b)))
    return sorted(out)


def redundant_backup(path, bak):
    """None when `bak` (<file>.beacon-bak, relative to `path`) is byte for byte its file (safe to delete), else
    why it is kept: it may hold the only copy of the user's content."""
    f = bak[:-len(".beacon-bak")]
    fp, bp = os.path.join(path, f), os.path.join(path, bak)
    if not os.path.isfile(bp) or os.path.islink(bp):
        return "not a regular file"
    if not os.path.lexists(fp):
        return f"{f} is missing; it may hold the only copy"
    if not os.path.isfile(fp) or not filecmp.cmp(fp, bp, shallow=False):
        return f"differs from {f}; it may hold the only copy"
    return None


def run_steps(job, steps, env, cwd):
    """Run beacon's synchronous steps (init, setup-project); log them; raise on the first failure."""
    out = []
    with open(job.p("setup.log"), "a", encoding="utf-8") as log:
        for cmd in steps:
            name = cmd[3]
            log.write("$ " + " ".join(cmd) + "\n")
            try:
                p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
            except (OSError, subprocess.SubprocessError) as e:
                fail_job(job, f"beacon {name} failed: {e}")
                raise OrchestratorError(f"beacon {name} failed: {e}")
            log.write(p.stdout + p.stderr + f"[exit {p.returncode}]\n")
            out.append(f"$ beacon {name} … exit {p.returncode}" + (("\n  " + p.stdout.strip().replace("\n", "\n  ")[:3000])
                                                                   if p.stdout.strip() else ""))
            if p.returncode != 0:
                fail_job(job, f"beacon {name} exited {p.returncode}", output=(p.stdout + p.stderr)[-3000:])
                raise OrchestratorError(f"beacon {name} exited {p.returncode}: {(p.stderr or p.stdout).strip()[-800:]}")
    return out


def fail_job(job, error, **extra):
    jobs.write_json(job.p("result.json"), dict({"status": "failed", "error": error}, **extra))
    job.update(status="failed", ended=jobs.now_iso(), ended_ts=time.time())


# beacon makes no model calls in a ccbridge run: the orchestrator is its lighthouse, decider and classifier.
# (beacon's own defaults are 0 too since labhand 2026-11-15; set explicitly for older copies.)
NO_MODEL_SETS = ("max_lighthouse_calls=0", "max_decider_calls=0", "max_classifier_calls=0", "max_followup_calls=0")
# A problem the worker proposes waits for the orchestrator (`ccbridge accept|reject`) before it is worked on.
APPROVAL_SETS = ("problem_approval=human",)
# A plan's verify commands run from the orchestrator's shell (`ccbridge plan propose`), not inside a Claude Code
# tool call, so beacon's default verify_timeout (100 s, under Claude Code's 2-minute tool limit) is too short for
# one that runs a test suite. Tasks keep beacon's default. The user's own --set verify_timeout=... wins.
PLAN_SETS = ("verify_timeout=600",)
# beacon's MIN_REASON: a rejected proposal needs a reason at least this long (checked before calling beacon).
MIN_REASON = 8
# Gate endings that mean "stalled": the lighthouse's moment, which is the orchestrator's now.
STALL_WHYS = ("lighthouse_exhausted", "lighthouse_dry", "soft_budget", "hard_budget", "max_sessions")


def init_steps(bpy, run, checklist, workdir, title, mode, sets, defaults=()):
    cmd = [bpy, "-m", "beacon", "init", run, "--checklist", checklist, "--workdir", workdir, "--title", title]
    if mode:
        cmd += ["--set", f"permission_mode={mode}"]
    given = {kv.partition("=")[0] for kv in sets or []}
    ours = NO_MODEL_SETS + APPROVAL_SETS + tuple(defaults)
    for kv in [s for s in ours if s.partition("=")[0] not in given] + list(sets or []):
        cmd += ["--set", kv]
    return cmd


def write_graph(cfg, run):
    """Rewrite <run>/graph.html now (beacon's hooks keep it current during a session) and make sure the
    local server runs. -> the URL to open in Chrome."""
    bhome, bpy = beacon_paths(cfg)
    try:
        ledgerio.call(bpy, bhome, run, "graph")
    except ledgerio.LedgerOpError:
        return None
    ledgerio.ensure_server(cfg)
    return ledgerio.graph_url(cfg, run)


def setup_step(bpy, project, allow_labhand):
    cmd = [bpy, "-m", "beacon", "setup-project", project, "--python", bpy, "--mcp-python", bpy]
    return cmd + (["--allow-labhand"] if allow_labhand else [])


# --- tasks ---------------------------------------------------------------------------------------
def create_task(cfg, repo, title, spec_text, checklist_text, worktree_mode="auto", links=(), model="",
                mode=None, sets=(), allow_labhand=False, window=True, holds=()):
    """-> (task, list of lines describing what happened). `holds`: the exclusive resources its jobs hold."""
    refuse_inside_worker()
    try:
        holds = resources.parse(holds)
    except resources.ResourceError as e:
        raise OrchestratorError(str(e))
    bhome, _ = beacon_paths(cfg)
    repo = config.expand(repo)
    if not os.path.isdir(repo):
        raise OrchestratorError(f"--repo {repo} is not a directory")
    if not checklist_text.strip():
        raise OrchestratorError("the checklist is empty")
    is_git = worktree.is_repo(repo)
    top = worktree.toplevel(repo) if is_git else repo
    if inside(bhome, top):
        raise OrchestratorError(f"the repo contains the beacon copy that would supervise it ({bhome}); point "
                                "beacon_home / beacon_python at a frozen copy outside it")
    can_wt = is_git and worktree.has_commits(top)
    use_wt, why = False, ""
    if worktree_mode == "yes":
        if not can_wt:
            raise OrchestratorError("--worktree yes needs a git repository with at least one commit")
        use_wt, why = True, "asked for"
    elif worktree_mode == "auto" and can_wt:
        others = tasks.open_tasks_on(top)
        if others:
            use_wt, why = True, f"task {others[-1].id} is open on the same repo"
        elif jobs.active_job_in(top):
            use_wt, why = True, f"job {jobs.active_job_in(top).id} runs in the checkout"
        elif worktree.status_lines(top):
            use_wt, why = True, "the checkout has uncommitted or untracked changes"
    if not use_wt and jobs.active_job_in(top):
        raise OrchestratorError(f"job {jobs.active_job_in(top).id} already runs in {top}; use --worktree")
    mode = mode if mode is not None else cfg["permission_mode"]
    t = tasks.new_task(title, repo=top, mode="beacon", permission_mode=mode, model=model or cfg["model"],
                       sets=list(sets or []), allow_labhand=allow_labhand, holds=holds)
    t.p("spec.md").write_text(spec_text, encoding="utf-8")
    t.p("checklist.md").write_text(checklist_text, encoding="utf-8")
    lines = [f"task {t.id} created" + (f" · holds {', '.join(holds)}" if holds else "")]
    fields = {"beacon_run": os.path.join(config.expand(cfg["beacon_runs"]), t.id), "worktree": use_wt,
              "worktree_reason": why}
    if use_wt:
        wt = os.path.join(config.expand(cfg["worktrees_dir"]), t.id)
        branch = f"ccbridge/{t.id}"
        try:
            base_branch, base_commit, linked = worktree.create(top, wt, branch, list(cfg["worktree_links"]) + list(links))
        except worktree.GitError as e:
            t.update(status="failed_to_start", error=str(e))
            raise OrchestratorError(f"could not create the worktree: {e}")
        fields.update(workdir=wt, branch=branch, base_branch=base_branch, base_commit=base_commit, linked=linked)
        lines.append(f"worktree {wt} on branch {branch} (from {base_branch or 'detached'} {base_commit[:10]}; {why})"
                     + (f"; linked {', '.join(linked)}" if linked else ""))
    else:
        # what was already changed in the checkout is Ve's, never part of the task's commit
        fields.update(workdir=top, base_branch=worktree.current_branch(top) if can_wt else "",
                      base_commit=worktree.head(top) if can_wt else "",
                      dirty_at_start=worktree.status_lines(top) if is_git else [])
        lines.append(f"works in the checkout {top}")
    fields.update(pre_wired=is_wired(fields["workdir"]), bak_before=backups_in(fields["workdir"]))
    t.update(**fields)
    if len(jobs.active_jobs()) >= cfg["max_parallel"]:
        _queue(t)
        lines.append(f"queued: {cfg['max_parallel']} job(s) already running (`ccbridge tick` starts it)")
        return t, lines
    _job, more = start_task(t, cfg, window=window)
    return t, lines + more


def _queue(t, why="", waiting_for=None):
    """Mark the task queued; a task already queued keeps its place in the queue (queued_ts)."""
    d = t.data
    keep = d.get("status") == "queued" and d.get("queued_ts")
    t.update(status="queued", queued_reason=why or None, waiting_for=waiting_for or None,
             **({} if keep else {"queued": jobs.now_iso(), "queued_ts": time.time()}))


def _new_task_job(t, d, wd, run, bhome, bpy):
    """The job's meta.json, written under the resource lock when the task holds something: -> (job, None), or
    (None, the reason) when another task's live job holds one of its resources, or an older queued task waits
    for one (`resources.blockers`; the task is then queued)."""
    fields = dict(cwd=wd, beacon_home=bhome, beacon_python=bpy, beacon_run=run, permission_mode=d.get("permission_mode"),
                  model=d.get("model"), session_id=None, task=t.id)
    holds = list(d.get("holds") or [])
    if not holds:
        return jobs.new_job(d["title"], "beacon", **fields), None
    with resources.lock():           # from the check until the new job's meta is written
        blocked = resources.blockers(t.id, holds)
        resources._race_hook("checked")
        if blocked:
            why = resources.reason(blocked)
            _queue(t, why, waiting_for=sorted({b[0] for b in blocked}))
            return None, why
        me = os.getpid()
        return jobs.new_job(d["title"], "beacon", holds=holds, starter_pid=me, starter_start=jobs.proc_start(me),
                            **fields), None


def start_task(t, cfg, window=True):
    """Start (or restart) the task's beacon job: init and setup-project the first time, then beacon watch.
    -> (job, lines), or (None, lines) when it was queued because another task's live job holds a resource."""
    bhome, bpy = beacon_paths(cfg)
    d = t.data
    wd, run = d["workdir"], d["beacon_run"]
    busy = jobs.active_job_in(wd)
    if busy:
        raise OrchestratorError(f"job {busy.id} already runs in {wd}")
    job, why = _new_task_job(t, d, wd, run, bhome, bpy)
    if job is None:
        return None, [f"queued: {why} (`ccbridge tick` starts it when the resource is free)"]
    try:
        t.add_job(job)
        if d.get("worktree") and os.path.isdir(wd):
            # links are removed before a commit (task finish); a task continued after a refused merge needs them back
            relinked = worktree.link(d["repo"], wd, d.get("linked") or [])
            if relinked:
                t.note(f"relinked {', '.join(relinked)} into the worktree")
        note = d.get("pending_note") or ""     # `task continue --note`: for this session, then cleared
        append = beacon_prompt(t.id, t.read("spec.md"), note=note)
        job.p("append_prompt.txt").write_text(append, encoding="utf-8")
        steps = []
        if not os.path.exists(os.path.join(run, "ledger.db")):
            steps.append(init_steps(bpy, run, str(t.p("checklist.md")), wd, d["title"], d.get("permission_mode"),
                                    d.get("sets")))
        if not d.get("pre_wired") and not d.get("wired"):
            steps.append(setup_step(bpy, wd, d.get("allow_labhand")))
        try:
            out = run_steps(job, steps, beacon_env(job.meta), wd)
        except OrchestratorError:
            t.update(status="active", queued_reason=None, waiting_for=None)
            raise
        if any(s[3] == "setup-project" for s in steps):
            t.update(wired=True)
        url = write_graph(cfg, run)
        if url:
            t.update(graph_url=url)
        job.update(command=display_command(beacon_command(job.meta, append), append_prompt=append))
        pid = jobs.spawn_runner(job)
    except BaseException as e:
        # a job that never got its runner must not stay "starting": it would hold its resources for as long
        # as this process lives (a `tick --wait` can live for minutes)
        if job.meta.get("status") in jobs.ACTIVE and not job.runner_pid:
            fail_job(job, f"start interrupted: {type(e).__name__}: {e}")
        raise
    t.update(status="active", pending_note=None, queued_reason=None, waiting_for=None)
    out.append(f"job {job.id} started (runner pid {pid}) · cwd {wd} · run {run}"
               + (f" · holds {', '.join(job.meta.get('holds'))}" if job.meta.get("holds") else ""))
    if url:
        out.append(f"graph {url}")
    if cfg.get("window") and window:
        ok, why = view.open_window(job)
        out.append("Terminal window opened" if ok else f"(no Terminal window: {why})")
    return job, out


def create_plan(cfg, title, checklist_text=None, workdir=None, run=None, sets=()):
    """A plan: the orchestrator's own work tracked like a beacon run (ledger + graph), no Claude Code job.
    With `run` an existing run is adopted. -> (task, lines)."""
    refuse_inside_worker()
    bhome, bpy = beacon_paths(cfg)
    workdir = config.expand(workdir or os.getcwd())
    existing = bool(run) and os.path.exists(os.path.join(config.expand(run), "ledger.db"))
    if not existing and not (checklist_text or "").strip():
        raise OrchestratorError("a new plan needs a checklist (or --run an existing beacon run)")
    t = tasks.new_task(title, repo=workdir, mode="plan", workdir=workdir, worktree=False, sets=list(sets or []))
    run = config.expand(run) if run else os.path.join(config.expand(cfg["beacon_runs"]), t.id)
    t.update(beacon_run=run, status="active")
    lines = [f"plan {t.id} created"]
    if existing:
        lines.append(f"adopted the beacon run {run}")
        try:
            lines += adopt_config(bpy, bhome, run, t, sets)
        except OrchestratorError as e:
            t.update(status="failed_to_start", error=str(e)[-800:])
            raise
    else:
        t.p("checklist.md").write_text(checklist_text, encoding="utf-8")
        cmd = init_steps(bpy, run, str(t.p("checklist.md")), workdir, title, None, sets, defaults=PLAN_SETS)
        p = subprocess.run(cmd, cwd=workdir, env=dict(os.environ, PYTHONPATH=bhome), capture_output=True, text=True,
                           timeout=180)
        if p.returncode != 0:
            t.update(status="failed_to_start", error=(p.stderr or p.stdout).strip()[-800:])
            raise OrchestratorError(f"beacon init failed: {(p.stderr or p.stdout).strip()[-800:]}")
        lines.append(f"beacon run {run}")
    url = write_graph(cfg, run)
    t.update(graph_url=url)
    lines.append(f"graph {url}  (open it with Claude in Chrome)")
    return t, lines


def ledger_state(cfg, t):
    d = t.data
    bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
    return ledgerio.state(bpy, bhome, d.get("beacon_run"))


def ledger_op(cfg, t, op, **args):
    refuse_inside_worker()
    bhome, bpy = beacon_paths(cfg)
    try:
        return ledgerio.call(bpy, bhome, t.data.get("beacon_run"), op, task=t.id, **args)
    except ledgerio.LedgerOpError as e:
        msg = str(e)   # a timeout or a helper failure names the op itself; beacon's refusals do not
        raise OrchestratorError(msg if msg.startswith("ledger op '") else f"{op} refused: {msg}")


def _pairs(sets):
    out = []
    for kv in sets or ():
        k, sep, v = kv.partition("=")
        if not sep or not k.strip():
            raise OrchestratorError(f"expected KEY=VALUE, got {kv!r}")
        out.append((k.strip(), v))
    return out


def adopt_config(bpy, bhome, run, t, sets):
    """An adopted run (`plan new --run`): the user's --set values go to the run (beacon's set_config, actor
    orchestrator); the plan's default verify_timeout only when the run has none of its own. -> report lines."""
    pairs = _pairs(sets)
    given = {k for k, _ in pairs}
    try:
        have = (ledgerio.call(bpy, bhome, run, "config", task=t.id) or {}).get("set")
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"could not read the adopted run's config: {e}")
    defaults = [tuple(kv.split("=", 1)) for kv in PLAN_SETS
                if kv.partition("=")[0] not in given and kv.partition("=")[0] not in (have or {})]
    if have is None:        # this beacon cannot tell its own settings from its defaults: leave it alone
        defaults = []
    todo = pairs + defaults
    if not todo:
        return [f"run config kept: verify_timeout {(have or {}).get('verify_timeout', 'beacon default')}"]
    try:
        ledgerio.call(bpy, bhome, run, "set_config", task=t.id, pairs=todo)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"could not set the adopted run's config: {e}")
    why = " + ".join((["the user's --set"] if pairs else [])
                     + (["the plan default (the run had no verify_timeout)"] if defaults else []))
    t.log_decision("config", run, ", ".join(f"{k}={v}" for k, v in todo), f"plan new --run: {why}")
    return ([f"run config set: {', '.join(f'{k}={v}' for k, v in pairs)} (your --set)"] if pairs else []) + \
           ([f"run config set: {', '.join(f'{k}={v}' for k, v in defaults)} (plan default: the run had none)"]
            if defaults else [])


def run_config(cfg, t, sets=(), why=""):
    """`ccbridge config <task> [KEY=VALUE ...]`: no pairs = the run's config; pairs = beacon's set_config as
    orchestrator (beacon validates), logged in decisions.md. -> (effective config, keys set)."""
    pairs = _pairs(sets)
    if not t.data.get("beacon_run"):
        raise OrchestratorError(f"task {t.id} has no beacon run yet")
    if not pairs:
        bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
        try:
            r = ledgerio.call(bpy, bhome, t.data["beacon_run"], "config", task=t.id) or {}
        except ledgerio.LedgerOpError as e:
            raise OrchestratorError(f"config refused: {e}")
        return r.get("config") or {}, []
    r = ledger_op(cfg, t, "set_config", pairs=pairs) or {}
    t.log_decision("config", t.id, ", ".join(f"{k}={v}" for k, v in pairs), why or "")
    return r.get("config") or {}, [k for k, _ in pairs]


NOTE_SEP = "\n\n"   # between the notes of several `task continue --note` that reach the same next job


def continue_task(t, cfg, note=None, window=True):
    refuse_inside_worker()
    st = t.status()
    if st == "running":
        raise OrchestratorError(f"task {t.id} is running")
    if st in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is {st}")
    try:
        s = ledger_state(cfg, t)
    except ledgerio.LedgerOpError:
        s = None
    if s is not None:
        workable = [p for p in s["problems"] if p["status"] in WORKER_OPEN]
        blocked = [p for p in s["problems"] if p["status"] == "blocked"]
        proposed = [p["id"] for p in s.get("proposed") or []]
        if not workable and not blocked and proposed:
            raise OrchestratorError(f"nothing left for the worker but the proposed problem(s) {', '.join(proposed)}: "
                                    "`ccbridge problems` then `ccbridge accept|reject` first")
        if not workable and blocked and s["questions"]:
            ids = ", ".join(f"#{q['id']}" for q in s["questions"])
            raise OrchestratorError(f"every open problem waits on a question: answer {ids} first")
        if not workable and not blocked:
            pend = [p["id"] for p in s["pending"]]
            raise OrchestratorError("nothing left for the worker" + (f"; verify {', '.join(pend)} first" if pend
                                                                    else "; check the work and `ccbridge task finish`"))
    if note:
        # the next session gets it in its appended system prompt (also when it starts later from the queue).
        # A retry after a refused start already left it pending: keep it once.
        prev, note = t.data.get("pending_note") or "", note.strip()
        if note and (NOTE_SEP + note + NOTE_SEP) not in (NOTE_SEP + prev + NOTE_SEP):
            t.note(note)
            t.update(pending_note=(prev + NOTE_SEP + note) if prev else note)
    if len(jobs.active_jobs()) >= cfg["max_parallel"]:
        _queue(t)
        return None, [f"queued: {cfg['max_parallel']} job(s) running (`ccbridge tick` starts it)"]
    return start_task(t, cfg, window=window)


def set_holds(t, holds=(), clear=False, why=""):
    """`ccbridge task hold TASK R [R ...]` / `--clear`: the resources the task's NEXT job holds. -> lines."""
    refuse_inside_worker()
    if clear and holds:
        raise OrchestratorError("give resources or --clear, not both")
    if not clear and not holds:
        raise OrchestratorError("name at least one resource, or --clear")
    try:
        new = [] if clear else resources.parse(holds)
    except resources.ResourceError as e:
        raise OrchestratorError(str(e))
    d = t.data
    if d.get("mode") == "plan":
        raise OrchestratorError(f"{t.id} is a plan: plans start no job, so they hold nothing")
    st = t.status()
    if st in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is {st}")
    old = list(d.get("holds") or [])
    t.update(holds=new)
    t.log_decision("hold", t.id, f"holds: {', '.join(new) or '(none)'} (was {', '.join(old) or '(none)'})", why)
    out = [f"task {t.id} holds {', '.join(new) or 'nothing'} (was {', '.join(old) or 'nothing'})"]
    j = t.last_job
    if st == "running" and j is not None:
        now = jobs.holds_now(j)
        out.append(f"takes effect for its next job: job {j.id} is running and keeps holding "
                   f"{', '.join(now) or 'nothing'} until it ends")
    else:
        out.append("takes effect for its next job")
    return out


TRAILER_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]*)[ \t]*:(.*)$")


def _trailer_key(line):
    """A line's identity as a trailer: key case-insensitive, `Key:value` = `key :  value`; other lines by
    their words."""
    m = TRAILER_RE.match(line.strip())
    if m:
        return m.group(1).casefold() + ": " + " ".join(m.group(2).split()).casefold()
    return " ".join(line.split()).casefold()


def dedupe_trailers(trailers, message=""):
    """The trailers not already in `message` (as a whole line, ignoring case and spacing), each once."""
    seen = {_trailer_key(ln) for ln in (message or "").splitlines() if ln.strip()}
    out = []
    for tr in trailers:
        k = _trailer_key(tr)
        if k and k not in seen:
            seen.add(k)
            out.append(tr.strip())
    return out


def _ends_in_trailer_block(message):
    """True when the message's last paragraph (not its subject) is a trailer block: every line `Key: value`
    or an indented continuation, the first one a `Key: value`."""
    paras = [p for p in re.split(r"\n[ \t]*\n", message.strip("\n")) if p.strip()]
    if len(paras) < 2:
        return False
    lines = paras[-1].splitlines()
    return bool(TRAILER_RE.match(lines[0])) and all(TRAILER_RE.match(ln) or ln[:1] in (" ", "\t") for ln in lines)


def with_trailers(message, trailers):
    """`message` plus the trailers it does not already hold; appended to its trailer block when it ends in one
    (a blank line before them would orphan that block), else as a new paragraph."""
    extra = dedupe_trailers(trailers, message)
    if not extra:
        return message
    body = message.rstrip()
    sep = "\n" if _ends_in_trailer_block(body) else "\n\n"
    return body + sep + "\n".join(extra) + "\n"


def _default_message(t, s, trailers):
    lines = [t.data["title"][:72], ""]
    for p in (s or {}).get("problems", []):
        cand = stream.one_line(p.get("candidate") or "", 160)
        lines.append(f"- {p['id']} {stream.one_line(p['title'], 90)}: {p['status']}" + (f" ({cand})" if cand else ""))
    lines += ["", f"ccbridge task {t.id}; beacon run {t.data.get('beacon_run')}."]
    if trailers:
        lines += [""] + list(trailers)
    return "\n".join(lines) + "\n"


def teardown(cfg, t):
    """Remove beacon's wiring that this task added (never wiring that was there before), and the
    backups beacon made of the project's files. -> list of what changed."""
    d = t.data
    if not d.get("wired") or d.get("pre_wired"):
        return []
    bhome, bpy = beacon_paths(cfg)
    wd = d["workdir"]
    code = ("import json, sys\nfrom beacon.project import teardown_project\n"
            "print(json.dumps(teardown_project(sys.argv[1], dry_run=False)))")
    p = subprocess.run([bpy, "-c", code, wd], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, PYTHONPATH=bhome), cwd=wd)
    if p.returncode != 0:
        raise OrchestratorError(f"beacon teardown failed: {(p.stderr or p.stdout).strip()[-800:]}")
    try:
        changes = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        changes = [p.stdout.strip()[-500:]]
    # beacon (new) removes its redundant backups itself and keeps one that differs from its file on purpose; an
    # old beacon leaves redundant ones. Only a backup equal to its file is deleted here, and only one this task's
    # setup made; any other, and every *.beacon-bak.old*, may hold the only copy of Ve's content: kept and named.
    before = d.get("bak_before") or []
    kept = []
    for bak in backup_files(wd):
        if bak.endswith(".beacon-bak") and bak not in before:
            why = redundant_backup(wd, bak)
            if why is None:
                os.remove(os.path.join(wd, bak))
                changes.append(f"removed {bak} (same bytes as its file)")
                continue
        elif bak in before:
            why = "it was there before the task"
        else:
            why = "an older run's backup moved aside; it may hold the only copy"
        kept.append(bak)
        changes.append(f"kept: {bak}: {why}")
    claude_dir = os.path.join(wd, ".claude")
    if os.path.isdir(claude_dir) and not os.listdir(claude_dir):
        os.rmdir(claude_dir)
    t.update(wired=False, kept_backups=kept)
    return changes


def finish_task(t, cfg, commit=True, message=None, trailers=None, force=False):
    """Teardown, commit as Ve, merge a worktree's branch into the checkout, close the task."""
    refuse_inside_worker()
    st = t.status()
    if st == "running":
        raise OrchestratorError(f"task {t.id} is running; stop it or wait")
    if st in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is already {st}")
    d = t.data
    try:
        s = ledger_state(cfg, t)
    except ledgerio.LedgerOpError:
        s = None
    if s is not None and not force:
        left = [f"{p['id']} {p['status']}" for p in s["problems"] if p["status"] not in ("done", "abandoned")]
        if left:
            raise OrchestratorError("problems not done: " + ", ".join(left) + " (verify them, or --force)")
    trailers = dedupe_trailers(list(cfg.get("commit_trailers") or []) + list(trailers or []))
    msg = with_trailers(message, trailers) if message else _default_message(t, s, trailers)
    # Check what can refuse the merge before touching anything: a refusal then leaves the task as it was
    # (wiring, links, uncommitted work), ready for `task continue` or another `task finish`.
    if commit and d.get("worktree") and d.get("base_branch"):
        ok, why = worktree.can_merge(d["repo"], d["base_branch"])
        if not ok:
            t.update(finish_error=why)
            raise OrchestratorError(f"merge not possible: {why}. Nothing was changed; fix it, then `task finish` again")
    out = teardown(cfg, t)
    wd, repo, ident = d["workdir"], d["repo"], identity(cfg)
    result = {"commit": None, "merged": False}
    if d.get("worktree") and not commit:
        # --no-commit never creates a commit (no merge commit either) and never discards work: the worktree
        # and its branch stay for Ve when they hold any, else they are removed (_kept_worktree). The symlinked links go, so a later `git add -A` there cannot sweep them in.
        worktree.unlink_links(wd, d.get("linked"))
        out += _kept_worktree(t.data)     # after teardown: its kept_backups
    elif d.get("worktree"):
        worktree.unlink_links(wd, d.get("linked"))
        result["commit"] = worktree.commit_all(wd, msg, ident, exclude=backup_files(wd))
        out.append(f"committed {result['commit'][:10]} on {d['branch']}" if result["commit"] else "nothing to commit")
        if not d.get("base_branch"):
            out.append(f"the checkout was on a detached HEAD: branch {d['branch']} is left for Ve to merge")
        else:
            ok, detail = worktree.merge_into(repo, d["branch"], d["base_branch"],
                                             f"Merge ccbridge task {t.id}: {d['title'][:60]}\n\n" + "\n".join(trailers),
                                             ident)
            out.append(detail)
            if not ok:
                t.update(finish_error=detail)
                t.note(f"finish: merge not done: {detail}. Branch {d['branch']} and worktree {wd} kept.")
                raise OrchestratorError(f"merge not done: {detail}. The work is committed on {d['branch']} "
                                        f"(worktree {wd} kept); resolve, then run `task finish` again")
            result["merged"] = True
            left = worktree_backups(t.data)
            if left:   # `git worktree remove --force` would delete a backup that may hold the only copy
                out.append(f"worktree {wd} and branch {d['branch']} kept: the worktree still holds "
                           f"{', '.join(left)} (not committed; it may hold the only copy). Save what you need, then "
                           f"`git worktree remove --force {wd}` and `git branch -d {d['branch']}`")
            else:
                out += worktree.remove(repo, wd, d["branch"])
    elif d.get("mode") == "plan":
        out.append("plan: nothing to commit (the orchestrator commits its own work in each repo as it goes)")
    elif commit and worktree.is_repo(repo):
        if d.get("dirty_at_start"):
            out.append(f"the checkout had {len(d['dirty_at_start'])} uncommitted change(s) before the task started: "
                       "the task's changes are left uncommitted so Ve's are not swept into its commit")
        else:
            result["commit"] = worktree.commit_all(repo, msg, ident, exclude=backup_files(repo))
            out.append(f"committed {result['commit'][:10]}" if result["commit"] else "nothing to commit")
    t.update(status="done", finished=jobs.now_iso(), finish_error=None, **result)
    t.note("finished:\n" + "\n".join(out))
    notify(cfg, "ccbridge: task done", d["title"])
    return out


def _kept_worktree(d):
    """--no-commit on a worktree task: nothing is committed or merged. With nothing to lose (no uncommitted
    change, tracked or untracked, once the links are gone, no commit of the branch's own, and no backup in it,
    ignored or not: `worktree_backups`) the worktree is removed and the branch deleted; otherwise both are kept
    for Ve. -> output lines."""
    wd, branch, repo = d["workdir"], d["branch"], d["repo"]
    if not os.path.isdir(wd):
        return [f"--no-commit: nothing committed or merged; worktree {wd} is gone, branch {branch} kept"]
    dirty = worktree.status_lines(wd)
    own = worktree.own_commits(repo, branch, d.get("base_commit") or d.get("base_branch"))
    left = worktree_backups(d)    # ignored ones included: `git worktree remove` would delete them
    if not dirty and own == 0 and not left:
        removed = worktree.remove_clean(repo, wd, branch)
        if removed is not None:
            return [f"--no-commit: nothing committed or merged; nothing uncommitted and no commits of its own, so "
                    + (", ".join(removed) or f"worktree {wd} and branch {branch} removed")]
    base = d.get("base_branch")
    ahead = ""
    if base:
        p = worktree.git(["rev-list", "--count", f"{base}..{branch}"], wd, check=False)
        if p.returncode == 0 and p.stdout.strip() not in ("", "0"):
            ahead = f", {p.stdout.strip()} commit(s) not in {base}"
    held = f"; it holds {', '.join(left)}, which may hold the only copy" if left else ""
    return [f"--no-commit: nothing committed or merged; worktree {wd} and branch {branch} kept for Ve "
            f"({len(dirty)} uncommitted change(s){ahead}{held})"]


def abandon_task(t, cfg, why):
    refuse_inside_worker()
    if t.status() == "running":
        jobs.stop(t.last_job)
    out = []
    try:   # beacon's wiring is ccbridge's: never leave it in Ve's checkout
        out += teardown(cfg, t)
    except OrchestratorError as e:
        out.append(f"(beacon wiring not removed: {e})")
    t.update(status="abandoned", abandoned_why=why, finished=jobs.now_iso())
    t.note(f"abandoned: {why}")
    d = t.data
    keep = f"; work kept in worktree {d['workdir']} on branch {d['branch']}" if d.get("worktree") else ""
    return out + [f"task {t.id} abandoned (beacon wiring removed{keep})"]


# --- board / tick --------------------------------------------------------------------------------
def _ctx(run):
    f = digest._latest_session_file(run) if run else None
    if not f:
        return 0
    return stream.summarize(stream.load_events(f)).get("context_tokens") or 0


def task_view(cfg, t, held=None, queued=None):
    """`held` / `queued`: resources.holders() / queued_oldest_first() computed once for a whole board (None:
    computed here when needed)."""
    d, st = t.data, t.status()
    j = t.last_job
    holds = list(d.get("holds") or [])
    waiting = ""
    if st == "queued" and holds:
        waiting = resources.reason(resources.blockers(t.id, holds, held, queued))
    v = {"holds": holds, "waiting": waiting, "id": t.id, "title": d.get("title"), "status": st, "repo": os.path.basename(d.get("repo") or ""),
         "worktree": bool(d.get("worktree")), "job": j.id if j else None, "job_status": j.status() if j else None,
         "elapsed": digest.fmt_dur(j.elapsed()) if j else "", "why": (j.result or {}).get("why") if j else None,
         "questions": [], "pending": [], "proposed": [], "problems": [], "ctx": 0, "error": d.get("finish_error") or d.get("error")}
    if d.get("beacon_run") and os.path.exists(os.path.join(d["beacon_run"], "ledger.db")) and st not in tasks.FINAL:
        try:
            s = ledger_state(cfg, t)
            v.update(questions=s["questions"], pending=s["pending"], problems=s["problems"],
                     proposed=s.get("proposed") or [p for p in s["problems"] if p["status"] == "proposed"])
        except ledgerio.LedgerOpError as e:
            v["error"] = str(e)
        v["ctx"] = _ctx(d["beacon_run"])
    return v


def attention(v):
    """What the orchestrator has to do for this task, or None."""
    n_q, n_p = len(v["questions"]), len(v["pending"])
    st = v["status"]
    if st == "queued":
        if v.get("waiting"):    # waiting only for a resource: not the orchestrator's move; its start is
            return None
        return "waiting for a free slot (tick starts it)"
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
    probs = v["problems"]
    if st == "plan":
        if probs and all(p["status"] in ("done", "abandoned") for p in probs):
            parts.append(f"plan complete: `ccbridge task finish {v['id']}`")
        return "; ".join(parts) or None   # otherwise it is the orchestrator's own work in progress
    if st == "review":
        parts.append("all problems settled: check the work yourself, then `ccbridge task finish " + v["id"] + "`")
    elif st == "needs_orchestrator":
        why = v["why"] or v["job_status"]
        if any(why and why.endswith(s) for s in STALL_WHYS):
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
    if v["questions"] or v["pending"] or v.get("proposed") or v["error"]:
        return False
    if v["status"] == "review":
        return True
    return v["status"] == "plan" and bool(v["problems"]) and all(p["status"] in ("done", "abandoned")
                                                                 for p in v["problems"])


def signals(v):
    """What makes this task need the orchestrator, as tokens that stay the same while nothing changes: each
    question, candidate and proposed problem by id, and the task's state (status, job, error) unless it runs."""
    out = {f"q:{q['id']}" for q in v["questions"]}
    out |= {f"v:{p['id']}" for p in v["pending"]}
    out |= {f"p:{p['id']}" for p in v.get("proposed") or []}
    if v["status"] != "running":
        out.add(f"state:{v['status']}:{v['job']}:{v['error'] or ''}")
    return sorted(out)


def board(cfg, include_done=3):
    text, items = board_items(cfg, include_done)
    return text, bool(items)


def board_items(cfg, include_done=3):
    """-> (board text, [{"id", "status", "attention", "waits_for_finish"} for each task that needs the orchestrator])."""
    ts = tasks.all_tasks()
    live = [t for t in ts if t.status() not in tasks.FINAL]
    done = [t for t in ts if t.status() in tasks.FINAL][-include_done:] if include_done else []
    act = jobs.active_jobs()
    held, queued = resources.holders(), resources.queued_oldest_first()
    lines = [f"ccbridge board · {len(act)}/{cfg['max_parallel']} job(s) running · {len(live)} open task(s)"]
    todo, items = [], []
    for t in live:
        v = task_view(cfg, t, held, queued)
        probs = v["problems"]
        n_done = sum(1 for p in probs if p["status"] == "done")
        lines.append(f"  {v['id']:<34} {v['status']:<18} {v['repo']}{' (wt)' if v['worktree'] else ''} · "
                     f"{n_done}/{len(probs)} done · q{len(v['questions'])} v{len(v['pending'])} "
                     f"p{len(v['proposed'])}"
                     + (f" · job {v['job_status']} {v['elapsed']}" if v["job"] else "")
                     + (f" · ctx {v['ctx'] // 1000}k" if v["ctx"] else "")
                     + (f" · holds {','.join(v['holds'])}" if v["holds"] else "")
                     + (f" · {v['waiting']}" if v["waiting"] else ""))
        a = attention(v)
        if a:
            todo.append(f"  {v['id']}: {a}")
            items.append({"id": v["id"], "status": v["status"], "attention": a, "waits_for_finish": waits_for_finish(v),
                          "signals": signals(v)})
    for t in done:
        lines.append(f"  {t.id:<34} {t.status():<18} {os.path.basename(t.data.get('repo') or '')} · "
                     f"finished {t.data.get('finished', '')}")
    other = [j for j in act if not j.meta.get("task")]
    for j in other:
        lines.append(f"  (job {j.id} · {j.meta.get('kind')} · {j.status()} · no task)")
    lines.append("")
    lines += (["NEEDS YOU (the orchestrator):"] + todo) if todo else ["Nothing needs the orchestrator right now."]
    return "\n".join(lines), items


def tick(cfg, window=True):
    """Start queued tasks while slots are free, then return (board text, needs)."""
    text, items = tick_items(cfg, window)
    return text, bool(items)


def tick_items(cfg, window=True):
    """Start queued tasks while slots are free (the one queued first first; a task whose resource another task's
    live job holds, or an older queued task waits for, stays queued and the next one gets its chance), then return (board text, board items). A task
    started after waiting for a resource is an item of its own (signal `started:<job>`): its start needs the
    orchestrator, its wait did not."""
    started, extra = [], []
    for t in resources.queued_oldest_first():
        if t.status() != "queued":
            continue
        if len(jobs.active_jobs()) >= cfg["max_parallel"]:
            break
        waited = t.data.get("queued_reason") if t.data.get("waiting_for") else None
        try:
            job, lines = start_task(t, cfg, window=window)
        except OrchestratorError as e:
            started.append(f"could not start {t.id}: {e}")
            continue
        if job is None:
            started.append(f"still queued {t.id}: {t.data.get('queued_reason')}")
            continue
        started.append(f"started queued task {t.id} (job {job.id})" + (f"; it was {waited}" if waited else ""))
        if waited:
            extra.append({"id": t.id, "status": "running", "waits_for_finish": False,
                          "attention": f"started job {job.id} (it was {waited})", "signals": [f"started:{job.id}"]})
    text, items = board_items(cfg)
    return ("\n".join(started) + "\n\n" if started else "") + text, items + extra


def questions_text(cfg, t):
    s = ledger_state(cfg, t)
    out = [f"task {t.id} · {t.data.get('title')}"]
    if not s["questions"] and not s["pending"]:
        out.append("  no open questions, nothing to verify")
    if s.get("proposed"):
        out.append(f"  {len(s['proposed'])} proposed problem(s) to review: `ccbridge problems {t.id}`")
    for q in s["questions"]:
        opts = json.loads(q.get("options") or "[]") if isinstance(q.get("options"), str) else (q.get("options") or [])
        out.append(f"  #{q['id']} [{q['kind']}] on {q.get('node_id') or '-'}: {q['question']}"
                   + (f"  options: {opts}" if opts else ""))
    for p in s["pending"]:
        out.append(f"  {p['id']} pending verification: {p['title']}\n    candidate: {p.get('candidate')}"
                   + (f"\n    verify: {p['verify_cmd']}" if p.get("verify_cmd") else ""))
    return "\n".join(out)


def problems_text(cfg, t):
    """The problems the worker proposed, waiting for `ccbridge accept|reject`."""
    s = ledger_state(cfg, t)
    prop = s.get("proposed") or [p for p in s["problems"] if p["status"] == "proposed"]
    out = [f"task {t.id} · {t.data.get('title')}"]
    if not prop:
        out.append("  no proposed problems")
    for p in prop:
        out.append(f"  {p['id']} proposed by {p.get('source') or 'the worker'}: {p['title']}\n"
                   f"    rationale: {stream.one_line(p.get('rationale') or '(none given)', 1200)}")
    if prop:
        out.append(f"  decide: `ccbridge accept {t.id} P<n> --why ...` (it becomes part of the run) or "
                   f"`ccbridge reject {t.id} P<n> --why ...` (at least {MIN_REASON} characters)")
    return "\n".join(out)


def review_problem(cfg, t, problem, accept, why):
    """Accept or reject a problem the worker proposed, through beacon's accept_problem as `orchestrator`;
    logged in decisions.md. -> beacon's result."""
    refuse_inside_worker()
    why = (why or "").strip()
    if not why:
        raise OrchestratorError("--why must say why (spec section, Ve's answer, evidence)")
    if not accept and len(why) < MIN_REASON:
        raise OrchestratorError(f"a rejection needs a reason of at least {MIN_REASON} characters (beacon's MIN_REASON); "
                                f"--why {why!r} is too short: say why the problem is out of scope or not a problem")
    try:
        s = ledger_state(cfg, t)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"task {t.id}: ledger not readable ({e})")
    p = next((p for p in s["problems"] if p["id"] == problem), None)
    if p is None:
        raise OrchestratorError(f"task {t.id} has no problem {problem}")
    if p["status"] != "proposed":
        raise OrchestratorError(f"{problem} is not a proposed problem (it is {p['status']})")
    r = ledger_op(cfg, t, "accept_problem", problem=problem, accept=accept, note=why)
    t.log_decision("accept problem" if accept else "reject problem", problem,
                   f"{p['title']}\nRationale: {stream.one_line(p.get('rationale') or '', 1200)}", why)
    return r


# --- problems of the orchestrator's own (a review round's findings) ---------------------------------------
MIN_TITLE = 8       # beacon's propose_problem: a title of at least 8 characters


BEACON_API_URL = "https://api.anthropic.com/v1/messages"   # beacon's MCP server default (beacon/project.py)


def check_env(cfg, t):
    """The environment beacon's verify command gets (beacon's run_verify: its own process's environment plus
    BEACON_CANDIDATE, which run_check adds, empty).
    - a task: beacon's MCP server runs it (the worker's propose_done). That server inherits Claude Code's
      environment = the runner's `child_env()` (ccbridge's checkout off PYTHONPATH, no API key) + what `beacon
      watch` adds for its session (BEACON_RUN, BEACON_WATCHDOG=1), then the `env` block beacon's setup-project
      writes into the MCP config (beacon/project.py merge_mcp: PYTHONPATH = beacon_home, BEACON_RUN,
      BEACON_API_KEY / BEACON_API_KEY_FILE expanded from that environment (so empty), BEACON_API_URL with its
      default). Not reproduced: whatever Claude Code itself adds to an MCP server's environment.
    - a plan: `ccbridge plan propose` runs it inside ledgerio's helper: ours with PYTHONPATH = beacon_home
      (`ledgerio.helper_env`, the helper's own environment)."""
    bhome, _bpy = beacon_paths(cfg)
    if t.data.get("mode") == "plan":
        return ledgerio.helper_env(bhome)
    from .runner import child_env
    env = child_env()
    run = t.data.get("beacon_run") or ""
    env.update(BEACON_RUN=run, BEACON_WATCHDOG="1")                      # beacon watch, for its session
    env.update(PYTHONPATH=os.path.abspath(bhome), BEACON_RUN=run,           # the MCP config's env block
               BEACON_API_KEY=env.get("BEACON_API_KEY") or "",
               BEACON_API_KEY_FILE=env.get("BEACON_API_KEY_FILE") or "",
               BEACON_API_URL=env.get("BEACON_API_URL") or BEACON_API_URL)
    return env


def _check_where(cfg, t):
    """-> (working directory the verify runs in, the run's verify_timeout), asked from the run itself: beacon
    runs a problem's verify in its ledger's `workdir` (Ledger.workdir(), set at beacon init; for an adopted plan
    it need not be the directory ccbridge recorded)."""
    run = t.data.get("beacon_run")
    if not run or not os.path.exists(os.path.join(run, "ledger.db")):
        raise OrchestratorError(f"task {t.id} has no beacon run yet")
    bhome, bpy = beacon_paths(cfg)
    try:
        wd, vt = ledgerio.check_context(bpy, bhome, run)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"task {t.id}: could not ask the run where beacon runs a verify ({e}); nothing "
                                "was changed")
    if not os.path.isdir(wd):
        raise OrchestratorError(f"the run's working directory {wd} does not exist: the verify command cannot be "
                                "checked on the current code; nothing was changed")
    return wd, vt


def check_verify_fails(cfg, t, cmd, allow_passing=False):
    """Run CMD once on the current code, as beacon will (sh -c, from the run's working directory, the run's
    verify_timeout, its own process group killed on timeout). A verify that already passes cannot tell done
    from not done: refused unless allow_passing. A timeout counts as not passing (reported).
    -> (report lines, check result)."""
    cmd = (cmd or "").strip()
    if not cmd:
        raise OrchestratorError("the verify command is empty")
    wd, vt = _check_where(cfg, t)
    try:
        r = ledgerio.run_check(cmd, wd, vt, env=check_env(cfg, t))
    except OSError as e:
        raise OrchestratorError(f"could not run the verify command in {wd}: {e}; nothing was changed")
    tail = "".join(f"\n    | {ln}" for ln in r["tail"].splitlines())
    if r["timed_out"]:
        return [f"verify checked in {wd}: did not finish within {vt:g} s (the run's verify_timeout); its process "
                f"group was killed. Counted as not passing, but beacon will time it out the same way: make it "
                f"faster or raise the limit (`ccbridge config {t.id} verify_timeout=<seconds>`)."
                + (f" Its output so far:{tail}" if tail else " It wrote no output.")], r
    if r["exit"] == 0:
        if not allow_passing:
            raise OrchestratorError(f"refused: this verify already passes on the current code (exit 0 in {wd}, "
                                    f"{r['seconds']:.1f} s): it cannot tell done from not done; pass "
                                    f"--allow-passing if that is intended. Nothing was changed.{tail}")
        return [f"verify checked in {wd}: exit 0, it already passes on the current code (--allow-passing){tail}"], r
    return [f"verify checked in {wd}: exit {r['exit']} in {r['seconds']:.1f} s: it fails on the current code, "
            f"as it should{tail}"], r


def _norm(title):
    """beacon's _norm_title (ledger.py): lowercase, every non-alphanumeric character dropped."""
    return re.sub(r"[^0-9a-z]+", "", (title or "").lower())


def _finish_hint(t, pid, status, verify, allow_passing):
    """The commands that finish a partly added problem: accept it if still proposed, set its verify if missing."""
    steps = []
    if status == "proposed":
        steps.append(f"ccbridge accept {t.id} {pid} --why '...'")
    if verify:
        steps.append(f"ccbridge problem set-verify {t.id} {pid} {shlex.quote(verify)}"
                     + (" --allow-passing" if allow_passing else "") + " --why '...'")
    return " && ".join(steps)


def _state(cfg, t):
    try:
        return ledger_state(cfg, t)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"task {t.id}: ledger not readable ({e})")


def add_problem(cfg, t, title, rationale, verify=None, allow_passing=False, why=""):
    """`ccbridge problem add`: a problem of the orchestrator's own (e.g. a review round's finding), with a verify
    command that fails on the current code. One helper call: beacon's propose_problem as orchestrator, its
    accept_problem when the run holds it `proposed` (problem_approval=human: the orchestrator is the approver),
    then set_verify_cmd. Logged in decisions.md. -> (beacon's result, report lines)."""
    refuse_inside_worker()
    why, title, rationale = (why or "").strip(), (title or "").strip(), (rationale or "").strip()
    if not why:
        raise OrchestratorError("--why must say why (the review finding, spec section, Ve's answer)")
    if len(title) < MIN_TITLE:
        raise OrchestratorError(f"the title must say what the problem is (at least {MIN_TITLE} characters)")
    if len(rationale) < MIN_REASON:
        raise OrchestratorError(f"--rationale must say why it is a problem of its own and how it was found (at "
                                f"least {MIN_REASON} characters)")
    if verify is not None and not verify.strip():
        raise OrchestratorError("the verify command is empty")
    _check_where(cfg, t)
    before = _state(cfg, t)["problems"]
    dup = next((p for p in before if _norm(p["title"]) == _norm(title)), None)
    if dup:
        raise OrchestratorError(f"refused: {dup['id']} is already that problem ({dup['status']}); nothing was added"
                                + (f" (`ccbridge problem set-verify {t.id} {dup['id']} ...` replaces its verify)"
                                   if dup["status"] not in ("done", "abandoned") else ""))
    lines = []
    if verify is not None:
        verify = verify.strip()
        lines, _ = check_verify_fails(cfg, t, verify, allow_passing)
    try:
        r = ledger_op(cfg, t, "add_problem", title=title, rationale=rationale, verify=verify or "",
                      note=f"added by the orchestrator: {why}")
    except OrchestratorError as e:
        if not str(e).startswith("ledger op '"):        # beacon refused propose_problem: nothing exists
            raise OrchestratorError("\n".join(lines + [f"problem add refused by beacon: "
                                                       f"{str(e).partition('refused: ')[2] or e}; nothing was added"]))
        # a helper crash or timeout: the write may or may not have been made. Say what exists now.
        try:
            s = ledger_state(cfg, t)
        except (ledgerio.LedgerOpError, OrchestratorError) as e2:
            raise OrchestratorError(f"{e}\nThe ledger could not be read afterwards ({e2}): look at it "
                                    f"(`ccbridge board`, the graph) before retrying.")
        old = {p["id"] for p in before}
        p = next((p for p in s["problems"] if p["id"] not in old and _norm(p["title"]) == _norm(title)), None)
        if p is None:
            raise OrchestratorError(f"{e}\nNothing was added (no new problem titled {title!r} in the ledger).")
        have = p.get("verify_cmd") or None
        hint = _finish_hint(t, p["id"], p["status"], verify if verify and have != verify else None, allow_passing)
        t.log_decision("problem add (partial)", p["id"], f"{title}\nRationale: {rationale}\n"
                       f"Exists now: {p['status']}, verify {have or '(none)'}\nError: {e}", why)
        raise OrchestratorError(f"{e}\nNow: {p['id']} exists ({p['status']}, verify {have or '(none)'})."
                                + (f" To finish it: {hint}" if hint else ""))
    pid, status, verify_now = r["id"], r["status"], r.get("verify_cmd")
    t.log_decision("problem add", pid, f"{title}\nRationale: {rationale}\nVerify: {verify_now or '(none)'}"
                   + (f"\n{lines[0].splitlines()[0]}" if lines else "")
                   + (f"\nFAILED at {r['failed_step']}: {r['error']}" if r.get("failed_step") else ""), why)
    if r.get("failed_step"):
        hint = _finish_hint(t, pid, status, verify if verify and not verify_now else None, allow_passing)
        raise OrchestratorError("\n".join(lines + [
            f"{pid} was added but {r['failed_step']} failed: {r['error']}",
            f"Now: {pid} exists ({status}, verify {verify_now or '(none)'})." + (f" To finish it: {hint}" if hint else "")]))
    accepted = " (accepted at once: the run has problem_approval=human)" if r.get("proposed") else ""
    return r, lines + [f"added {pid} [{status}]{accepted}: {title}", f"  verify: {verify_now or '(none)'}"]


def set_verify(cfg, t, problem, cmd, allow_passing=False, why=""):
    """`ccbridge problem set-verify`: replace a problem's verify command (beacon's set_verify_cmd as orchestrator)
    with one that fails on the current code; logged in decisions.md. -> report lines."""
    refuse_inside_worker()
    why, cmd = (why or "").strip(), (cmd or "").strip()
    if not why:
        raise OrchestratorError("--why must say why (the review finding, spec section, Ve's answer)")
    if not cmd:
        raise OrchestratorError("the verify command is empty")
    _check_where(cfg, t)
    p = next((p for p in _state(cfg, t)["problems"] if p["id"] == problem), None)
    if p is None:     # checked before the verify runs: no need to wait for a long verify to learn this
        raise OrchestratorError(f"set-verify refused: task {t.id} has no problem {problem}; nothing was changed")
    if p["status"] in ("done", "abandoned"):    # beacon refuses these: say so before the verify runs
        raise OrchestratorError(f"set-verify refused: {problem} is {p['status']}; reopen it first (`ccbridge "
                                f"reopen {t.id} {problem} --note '...' --why '...'`) or add the finding as a new "
                                f"problem (`ccbridge problem add {t.id} TITLE --rationale ... --verify CMD --why ...`)"
                                "; nothing was changed, the verify was not run")
    lines, _ = check_verify_fails(cfg, t, cmd, allow_passing)
    try:
        ledger_op(cfg, t, "set_verify", problem=problem, verify=cmd)
    except OrchestratorError as e:
        raise OrchestratorError("\n".join(lines + [f"{e}; {problem}'s verify is unchanged "
                                                   f"({p.get('verify_cmd') or '(none)'})"
                                                   if not str(e).startswith("ledger op '") else str(e)]))
    old = p.get("verify_cmd")
    t.log_decision("set verify", problem, f"{p['title']}\nOld verify: {old or '(none)'}\nNew verify: {cmd}\n"
                   f"{lines[0].splitlines()[0]}", why)
    return lines + [f"{problem} verify set (was {old or '(none)'})", f"  verify: {cmd}"]
