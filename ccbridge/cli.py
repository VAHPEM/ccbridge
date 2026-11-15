# -*- coding: utf-8 -*-
"""ccbridge command line. Exit codes: 0 ok, 1 error, 2 usage, 3 job still running (wait)."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import __version__, config, digest, jobs, view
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


def read_brief(args):
    if getattr(args, "prompt", None):
        return args.prompt
    if args.brief == "-":
        return sys.stdin.read()
    if args.brief:
        try:
            return Path(config.expand(args.brief)).read_text(encoding="utf-8")
        except OSError as e:
            raise UsageError(f"cannot read the brief: {e}")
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


def spawn_runner(job):
    env = dict(os.environ)
    root = str(config.repo_root())
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    with open(job.p("runner.log"), "ab") as log:
        p = subprocess.Popen([sys.executable, "-m", "ccbridge", "_runner", str(job.dir)], cwd=str(job.dir),
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                             start_new_session=True, close_fds=True)
    job.p("runner.pid").write_text(f"{p.pid}\n")
    return p.pid


def wait_for(job, timeout, interval=3.0):
    deadline = time.time() + max(0.0, timeout)
    while job.status() in jobs.ACTIVE and time.time() < deadline:
        time.sleep(max(0.1, min(interval, deadline - time.time())))
    return job.status()


def launch(job, cfg, args):
    pid = spawn_runner(job)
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


def fail_job(job, error, **extra):
    jobs.write_json(job.p("result.json"), dict({"status": "failed", "error": error}, **extra))
    job.update(status="failed", ended=jobs.now_iso(), ended_ts=time.time())


# --- commands -----------------------------------------------------------------------------------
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
        raise UsageError(f"claude CLI not found ({claude}); set \"claude\" in ~/.ccbridge/config.json")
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
        raise UsageError("a beacon job continues with `ccbridge beacon --run <run> --cwd <project>`")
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


def _inside(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def cmd_beacon(args):
    cfg = config.load()
    project = config.expand(args.cwd)
    if not os.path.isdir(project):
        raise UsageError(f"--cwd {project} is not a directory")
    bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
    if not os.path.isfile(os.path.join(bhome, "beacon", "__init__.py")):
        raise UsageError(f"no beacon package in {bhome} (config key beacon_home)")
    if not _executable(bpy):
        raise UsageError(f"beacon python {bpy} is not executable (config key beacon_python)")
    if _inside(bhome, project):
        raise UsageError("the project contains the beacon copy that would supervise it; run beacon from a frozen "
                         "copy outside the project (see beacon/README.md, 'Running beacon on a repo that "
                         "contains beacon') and point beacon_home / beacon_python at it")
    mode = check_mode(args.permission_mode or cfg["permission_mode"])
    run = config.expand(args.run) if args.run else ""
    existing = bool(run) and os.path.exists(os.path.join(run, "ledger.db"))
    if not existing and not args.checklist:
        raise UsageError("a new beacon run needs --checklist FILE (or --run an existing run)")
    checklist_text = ""
    if args.checklist:
        try:
            checklist_text = Path(config.expand(args.checklist)).read_text(encoding="utf-8")
        except OSError as e:
            raise UsageError(f"cannot read the checklist: {e}")
    title = args.title or title_of(checklist_text, os.path.basename(project))
    job = jobs.new_job(title, "beacon", cwd=project, beacon_home=bhome, beacon_python=bpy, beacon_run=run,
                       permission_mode=mode, model=args.model or cfg["model"], session_id=None)
    if not run:
        run = os.path.join(config.expand(cfg["beacon_runs"]), job.id)
        job.update(beacon_run=run)
    env = beacon_env(job.meta)
    steps = []
    if not existing:
        job.p("checklist.md").write_text(checklist_text, encoding="utf-8")
        cmd = [bpy, "-m", "beacon", "init", run, "--checklist", str(job.p("checklist.md")), "--workdir", project,
               "--title", title]
        if mode:
            cmd += ["--set", f"permission_mode={mode}"]
        for kv in args.set or []:
            cmd += ["--set", kv]
        steps.append(cmd)
    if not args.no_setup:
        cmd = [bpy, "-m", "beacon", "setup-project", project, "--python", bpy, "--mcp-python", bpy]
        if args.allow_labhand:
            cmd.append("--allow-labhand")
        steps.append(cmd)
    with open(job.p("setup.log"), "a", encoding="utf-8") as log:
        for cmd in steps:
            log.write("$ " + " ".join(cmd) + "\n")
            try:
                p = subprocess.run(cmd, cwd=project, env=env, capture_output=True, text=True, timeout=180)
            except (OSError, subprocess.SubprocessError) as e:
                fail_job(job, f"{cmd[3]} failed: {e}")
                raise UsageError(f"beacon {cmd[3]} failed: {e}")
            log.write(p.stdout + p.stderr + f"[exit {p.returncode}]\n")
            print(f"$ beacon {cmd[3]} …  exit {p.returncode}")
            if p.stdout.strip():
                print("  " + p.stdout.strip().replace("\n", "\n  ")[:3000])
            if p.returncode != 0:
                fail_job(job, f"beacon {cmd[3]} exited {p.returncode}", output=(p.stdout + p.stderr)[-3000:])
                raise UsageError(f"beacon {cmd[3]} exited {p.returncode}: {(p.stderr or p.stdout).strip()[-800:]}")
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
    job = jobs.resolve(args.job)
    print(digest.digest(job, full=args.full, max_chars=args.max_chars))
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
    ok, why = view.open_window(job)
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
    rows = jobs.all_jobs()[-args.n:]
    if not rows:
        print("no jobs yet")
        return 0
    for j in rows:
        m, r = j.meta, j.result or {}
        print(f"{j.id:<50} {j.status():<11} {m.get('kind', '?'):<6} {digest.fmt_dur(j.elapsed()):>7} "
              f"{digest.fmt_cost(r.get('cost_usd')) if r.get('cost_usd') is not None else '':>7}  "
              f"{os.path.basename(m.get('cwd') or '')}")
    return 0


def cmd_doctor(args):
    cfg = config.load()
    rows = []

    def row(level, what, detail=""):
        rows.append(level)
        print(f"{level:<4} {what}" + (f": {detail}" if detail else ""))

    row("OK", "ccbridge", f"{__version__} at {config.repo_root()} · python {sys.version.split()[0]}")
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
    home = config.home()
    try:
        config.jobs_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        row("OK", "jobs dir", str(config.jobs_dir()))
    except OSError as e:
        row("FAIL", "jobs dir", f"{home}: {e}")
    if sys.platform == "darwin":
        row("OK" if shutil.which("open") else "WARN", "Terminal windows", "open -a Terminal <job>/view.command")
    bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
    if os.path.isfile(os.path.join(bhome, "beacon", "__init__.py")):
        row("OK", "beacon home", bhome)
    else:
        row("WARN", "beacon home", f"no beacon package in {bhome} (only `ccbridge beacon` needs it)")
    if _executable(bpy):
        p = subprocess.run([bpy, "-c", "import mcp; print('mcp ok')"], capture_output=True, text=True, timeout=60)
        row("OK" if p.returncode == 0 else "WARN", "beacon python", f"{bpy} · {(p.stdout or p.stderr).strip()[:120]}")
    else:
        row("WARN", "beacon python", f"{bpy} not executable")
    if not (os.environ.get("BEACON_API_KEY") or os.environ.get("BEACON_API_KEY_FILE")):
        row("INFO", "BEACON_API_KEY", "not set: beacon's lighthouse / decider / classifier fall back to heuristics")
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

    p = sub.add_parser("run", help="start Claude Code on a brief")
    p.add_argument("--cwd", required=True, help="the project directory Claude Code works in")
    p.add_argument("--add-dir", action="append", help="another directory Claude Code may use")
    task_args(p)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("resume", help="send a follow-up to a finished job's session (keeps its context)")
    p.add_argument("job")
    task_args(p)
    p.set_defaults(fn=cmd_resume)

    p = sub.add_parser("beacon", help="run Claude Code under a beacon run (beacon watch)")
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

    sub.add_parser("doctor", help="check claude, login, paths, beacon").set_defaults(fn=cmd_doctor)

    p = sub.add_parser("_runner", help=argparse.SUPPRESS)
    p.add_argument("job_dir")
    p.set_defaults(fn=lambda a: __import__("ccbridge.runner", fromlist=["main"]).main(a.job_dir))
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return args.fn(args) or 0
    except UsageError as e:
        print(f"ccbridge: {e}", file=sys.stderr)
        return 2
    except LookupError as e:
        print(f"ccbridge: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
