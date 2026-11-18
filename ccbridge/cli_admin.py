# -*- coding: utf-8 -*-
"""CLI: `config` (ccbridge's file, or a task's run config), `doctor`, `cleanup` and the hidden `_window`."""
import json
import os
import shutil
import subprocess
import sys

from . import __version__, config, jobs, orchestrator, tasks, windows
from .orchestrator import OrchestratorError
from .cli_base import UsageError, _executable, find_claude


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


def mac_python():
    """The python that runs the labhand-mac MCP server (`--allow-mac`): $LABHAND_MAC_PYTHON, else ~/venvs/lab/bin/python."""
    return os.path.expanduser(os.environ.get("LABHAND_MAC_PYTHON") or "~/venvs/lab/bin/python")


def _mac_row(row):
    """doctor: informational only (OK / INFO, never FAIL): whether `--allow-mac` tasks can start labhand-mac."""
    py = mac_python()
    if not _executable(py):
        row("INFO", "labhand-mac", f"{py} not found ($LABHAND_MAC_PYTHON): `--allow-mac` tasks get no Mac tools")
        return
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}     # as an MCP server starts: no beacon_home
    try:
        p = subprocess.run([py, "-c", "import labhand.mac_mcp_server"], capture_output=True, text=True, timeout=30,
                           env=env, cwd=os.path.expanduser("~"))
        ok, why = p.returncode == 0, ((p.stderr or p.stdout).strip().splitlines() or [""])[-1][:160]
    except (OSError, subprocess.SubprocessError) as e:
        ok, why = False, str(e)[:160]
    row("OK" if ok else "INFO", "labhand-mac", f"{py} · " + ("imports labhand.mac_mcp_server" if ok else
        f"cannot import labhand.mac_mcp_server ({why}): `--allow-mac` tasks get no Mac tools"))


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
    _mac_row(row)
    waits = orchestrator.usage_waits(cfg)
    if waits:
        row("WARN", "usage limit", orchestrator.usage_warning(waits).replace("WARNING: ", "", 1))
    if not cfg.get("git_name") or not cfg.get("git_email"):
        row("INFO", "git identity", "git_name / git_email not set: task commits use git's own config")
    if not (os.environ.get("BEACON_API_KEY") or os.environ.get("BEACON_API_KEY_FILE")):
        row("INFO", "BEACON_API_KEY", "not set: beacon's lighthouse / decider / classifier fall back; "
                                     "the orchestrator answers what reaches it")
    return 1 if "FAIL" in rows else 0
