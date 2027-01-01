# -*- coding: utf-8 -*-
"""CLI: `config` (ccbridge's file, or a task's run config), `doctor`, `cleanup` and the hidden `_window`."""
import json
import os
import shutil
import subprocess
import sys

from . import __version__, api_rest, billing, cli_account, commit_author, config, jobs, logs, orchestrator, proctree, tasks, untrusted
from .orchestrator import OrchestratorError
from .cli_base import UsageError, _executable, find_claude


def cleanup_args(p):
    p.add_argument("--dry-run", action="store_true", help="only list what would be closed")
    p.add_argument("--worktrees", action="store_true", help="instead: list the worktrees of finished reviews, how large they are, "
                   "and which stay and why; changes nothing without --apply")
    p.add_argument("--apply", action="store_true", help="with --worktrees: remove those that can go, with their branches")
    p.set_defaults(fn=cmd_cleanup)


def cleanup_worktrees(args):
    """`cleanup --worktrees [--apply]`: one line per tree as soon as it is known; hundreds take minutes. A tree that stays is no error."""
    orchestrator.refuse_inside_worker()
    from . import review_trees
    for line in review_trees.listing(config.load(), apply=args.apply and not args.dry_run):
        print(line, flush=True)
    return 0


def cmd_cleanup(args):
    if args.apply and not args.worktrees:
        raise UsageError("--apply goes with --worktrees")
    if args.worktrees:
        return cleanup_worktrees(args)
    if not args.dry_run:
        orchestrator.refuse_inside_worker()     # closing windows acts for Ve
    from .macos import windows      # at the command's start: Linux loads it for `cleanup` only
    rep = windows.cleanup(dry_run=args.dry_run)
    for line in windows.report_lines(rep, args.dry_run):
        print(line)
    for line in untrusted.cleanup(args.dry_run):     # ended bare --mast jobs' wiring (pol-rev3 F9); never raises
        print(line)
    from . import testenv
    for line in testenv.cleanup(args.dry_run):       # containers and snapshots whose `ccbridge test` is gone
        print(line)
    try:
        for line in logs.cleanup(dry_run=args.dry_run):     # the log's day files older than log_keep_days
            print(line)
    except (logs.LogError, OSError) as e:
        print(f"ccbridge: log cleanup: {e}", file=sys.stderr)
        return 1
    return 1 if rep.get("errors") else 0


def cmd_window_internal(args):
    """Hidden `_window`: steps run inside Terminal windows (see macos/windows.py)."""
    from .macos import windows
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
    if args.init or args.pairs:
        orchestrator.refuse_inside_worker()     # the file rules every pane's tasks (`ab on` refuses the same)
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
        if updates.get("door") in ("on", True):
            from . import store_version
            store_version.may_switch(updates)
        config.save(updates)
        print(f"updated {config.path()}: {', '.join(updates)}")
        if updates.get("api_billing") is True and api_rest.over():
            print("the API's rest is over: the next jobs try it again")
    cfg = config.load()
    print(f"# {config.path()}" + ("" if config.path().exists() else " (not created: defaults; `ccbridge config --init`)"))
    print(json.dumps(commit_author.masked(cfg), indent=2, ensure_ascii=False))
    return 0


MAC_COMMAND_ENV = "LABHAND_MAC_MCP_COMMAND"
MAC_DEFAULT_COMMAND = ("~/.local/bin/cua-driver", "mcp")      # Cua Driver; its CuaDriver.app holds the permissions
MAC_VERSION_TIMEOUT = 5


def mac_command():
    """The labhand-mac server's argv as beacon's `setup-project --allow-mac` writes it (beacon.project.mac_command):
    $LABHAND_MAC_MCP_COMMAND (a JSON array of strings: the program, then its args; blank = unset), else
    `~/.local/bin/cua-driver mcp`. A program given as a path (`~` or a separator) is made absolute, a bare name stays
    (PATH lookup), args as given. Returns (argv, None), or (None, why) for a malformed value."""
    raw = os.environ.get(MAC_COMMAND_ENV, "").strip()
    if not raw:
        argv = list(MAC_DEFAULT_COMMAND)
    else:
        try:
            argv = json.loads(raw)
        except (ValueError, RecursionError) as e:     # RecursionError: absurdly deep nesting
            return None, f"not valid JSON ({str(e)[:120]})"
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv) and argv[0].strip()):
            return None, f"not a non-empty JSON array of strings with a non-empty program: {raw[:120]!r}"
    prog = argv[0]
    if prog.startswith("~") or os.sep in prog or (os.altsep and os.altsep in prog):
        prog = os.path.abspath(os.path.expanduser(prog))
    return [prog] + argv[1:], None


def _version_of(prog):
    """`prog --version`'s first line, or why there is none. Output goes to a file, not a pipe (a child left behind
    cannot hold doctor up), in a session of its own, whose group is killed on timeout."""
    import signal
    import tempfile
    with tempfile.TemporaryFile() as out:
        try:
            p = subprocess.Popen([prog, "--version"], stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True, cwd="/",
                                 env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
        except OSError as e:
            return f"--version could not run ({e.strerror or e})"
        try:
            rc = p.wait(timeout=MAC_VERSION_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
            return f"--version gave no answer within {MAC_VERSION_TIMEOUT} s"
        out.seek(0)
        text = out.read(4096).decode("utf-8", "replace").strip()
    first = (text.splitlines() or [""])[0][:120]
    if rc != 0:
        return f"--version exited {rc}" + (f" ({first})" if first else "")
    return first or "--version printed nothing"


def _mac_row(row):
    """doctor: informational only (OK / INFO, never FAIL): the labhand-mac command beacon writes for `--allow-mac`."""
    src = f"${MAC_COMMAND_ENV}" if os.environ.get(MAC_COMMAND_ENV, "").strip() else "default, no $" + MAC_COMMAND_ENV
    argv, bad = mac_command()
    if bad:
        row("INFO", "labhand-mac", f"${MAC_COMMAND_ENV} is malformed: {bad}; expected a JSON array, the program then "
            'its args, e.g. ["/path/to/engine", "mcp"]: `--allow-mac` setup refuses it')
        return
    prog, cmd = argv[0], " ".join(argv)
    path = prog if os.path.isabs(prog) else shutil.which(prog)
    if not path or not os.path.exists(path):
        row("INFO", "labhand-mac", f"{cmd} ({src}): {prog} not found: `--allow-mac` tasks get no Mac tools")
    elif not _executable(path):
        row("INFO", "labhand-mac", f"{cmd} ({src}): {path} is not an executable file: `--allow-mac` tasks get no "
            "Mac tools")
    else:
        row("OK", "labhand-mac", f"{cmd} ({src}) · {_version_of(path)}")


def _coach_row(cfg, row):
    """agent-usage-coach (A/B features logfilter / handoff): interpreter, package folder, `logfilter hook-command`,
    `handoff --help` (an older coach has no `handoff`)."""
    co = config.coach(cfg)
    if co["problem"]:
        row("WARN", "coach", f"not usable, A/B features logfilter / handoff are not applied: {co['problem']}")
        return
    r = config.coach_run(co, ["logfilter", "hook-command", "--log-dir", os.path.join(co["home"], "logs", "doctor")],
                         timeout=60)
    ok = r is not None and r.returncode == 0 and (r.stdout or "").strip()
    lacks = config.coach_lacks(co, "handoff")
    head = f"{co['pkg']} · {co['python']} {'.'.join(map(str, co['version']))} · "
    row("OK" if ok else "WARN", "coach", head + ("`logfilter hook-command` answers" if ok else
                                                config.coach_failed("logfilter hook-command", r) + ": not usable"))
    row("WARN" if lacks else "OK", "coach", head + (f"{lacks}: handoff not applied" if lacks else
                                                    "`handoff --help` answers"))


LINUX_PROGRAMS = (      # program (None: `proctree.PS`), the Debian / Kali package, what is missing without it: its level
    ("git", "git", "FAIL", "tasks, worktrees and merges need it"),
    (None, "procps", "FAIL", "ccbridge finds its jobs and panes with it"),
    ("rsync", "rsync", "WARN", "`ccbridge refresh-frozen` needs it"),
    ("xdg-open", "xdg-utils", "WARN", "links in the app open in the browser with it"))
LINUX_VENV = ("python3 -m venv ~/venvs/beacon && ~/venvs/beacon/bin/pip install 'mcp>=1.7,<3'; then "
              "~/beacon-frozen/py runs that Python (README, Linux)")      # beacon's pyproject: the range it supports
LINUX_CLAUDE = "curl -fsSL https://claude.ai/install.sh | bash"


def linux_rows(row):
    """doctor on Linux: the parts that exist only on a Mac, then each program ccbridge starts, a missing one with the
    command that installs it."""
    for what, why in (("Terminal windows", "Terminal.app; a job's output: `ccbridge tail JOB`, the board"),
                      ("keep awake", "caffeinate"),
                      ("labhand-mac", "`--allow-mac` is refused")):
        row("INFO", what, f"Mac only ({why})")
    from . import termnotify
    row(*termnotify.linux_row())
    from . import reqbg_bwrap
    try:
        level, detail = reqbg_bwrap.doctor_row()
        row(level, "REQ background runs", detail)
    except Exception as e:  # noqa: BLE001 - a doctor row never breaks doctor
        row("WARN", "REQ background runs", f"could not tell: {e}")
    from . import box_check
    box_check.doctor_rows(config.load(), row)
    for prog, package, level, why in LINUX_PROGRAMS:
        path = shutil.which(prog) if prog else proctree.PS if _executable(proctree.PS) else None
        row("OK" if path else level, prog or "ps", path or f"not found: {why}: sudo apt install {package}")


def linux_beacon_fix(error):
    """What to run on Linux for a beacon that does not start: `error` is its Python's output or `beacon_paths`' refusal."""
    if "no beacon package" in error or "'beacon" in error:
        return "mkdir -p ~/beacon-frozen && ccbridge refresh-frozen (copies it from config frozen_source: the labhand checkout beside ccbridge's, else ~/labhand)"
    return LINUX_VENV


def _beacon_row(cfg, row):
    linux = proctree._linux()
    try:
        bhome, bpy = orchestrator.beacon_paths(cfg)
        p = subprocess.run([bpy, "-c", "import mcp, beacon.ledger as l; print('mcp ok; orchestrator actor:', "
                                       "'orchestrator' in getattr(l, 'HUMAN_ACTORS', ()))"],
                           capture_output=True, text=True, timeout=60, env=dict(os.environ, PYTHONPATH=bhome))
        out = (p.stdout or p.stderr).strip()[:160]
        if linux and p.returncode != 0:         # the last line names the missing module, the first 160 letters do not
            last = ((p.stderr or p.stdout).strip().splitlines() or [f"exit {p.returncode}"])[-1][:160]
            out = f"{last}: {linux_beacon_fix(last)}" if "No module named" in last else last
        row("OK" if p.returncode == 0 and "True" in out else "WARN", "beacon", f"{bhome} · {out}")
    except OrchestratorError as e:
        row("WARN", "beacon", f"{e}: {linux_beacon_fix(str(e))}" if linux else str(e))
    except (OSError, subprocess.SubprocessError) as e:
        if not linux:
            raise
        row("WARN", "beacon", f"{e}: {LINUX_VENV}")


def cmd_doctor(args):
    cfg = config.load()
    rows, linux = [], proctree._linux()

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
            cli_account.doctor_rows(claude, row, linux)
        except (OSError, subprocess.SubprocessError) as e:
            row("FAIL", "claude", str(e))
    else:
        row("FAIL", "claude", f"not found ({claude})" + (f": {LINUX_CLAUDE}" if linux else ""))
    if os.environ.get("ANTHROPIC_API_KEY"):
        row("WARN", "ANTHROPIC_API_KEY is set", "Claude Code will bill the API instead of the subscription")
    row(*billing.doctor_row(cfg))
    from . import ntfy
    nrow = ntfy.doctor_row()
    if nrow:
        row(nrow[0], "phone notices", nrow[1])
    row("OK", "permission mode", cfg["permission_mode"] or "Claude Code default")
    row("OK", "parallel jobs", f"at most {cfg['max_parallel']}")
    try:
        config.jobs_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        row("OK", "jobs dir", str(config.jobs_dir()))
    except OSError as e:
        row("FAIL", "jobs dir", str(e))
    from . import tmpspace
    row(*tmpspace.doctor_row())
    if sys.platform == "darwin":
        from .macos import winprofile, winstart
        level, detail = winstart.doctor_row(shutil.which)
        row(level, "Terminal windows", detail)
        level, detail = winprofile.profile_drift()
        row(level, "Terminal profile", detail)
    if linux:
        linux_rows(row)
    _beacon_row(cfg, row)
    from .cli_frozen import frozen_row
    row("INFO", "frozen copy", frozen_row(cfg))
    from . import labcheck
    row(*labcheck.doctor_row(cfg))
    from . import desk
    row(*desk.doctor_row())
    from . import autostart_linux, pane_scope
    try:
        if linux:
            for r in autostart_linux.doctor_rows(cfg):
                row(*r)
            row(*pane_scope.doctor_row(cfg))
    except Exception as e:  # noqa: BLE001 - a doctor row never breaks doctor
        row("WARN", "board started by systemd", f"could not tell: {e}")
    from . import jobunit
    jobunit.doctor_rows(cfg, row)
    if not linux:
        _mac_row(row)
    from .ext import doctor_rows        # Mast plugin FAIL when absent / broken, token audit INFO
    doctor_rows(row)
    _coach_row(cfg, row)
    from .cli_stray import stray_rows
    from .cli_pause import doctor_row
    doctor_row(row)
    stray_rows(row)     # pol-rev5 F4: started while a job ran, outside its dir, alive after it ended
    waits = orchestrator.usage_waits(cfg)
    if waits:
        row("WARN", "usage limit", orchestrator.usage_warning(waits).replace("WARNING: ", "", 1))
    if not cfg.get("git_name") or not cfg.get("git_email"):
        row("INFO", "git identity", "git_name / git_email not set: task commits use git's own config")
    if not (os.environ.get("BEACON_API_KEY") or os.environ.get("BEACON_API_KEY_FILE")):
        row("INFO", "BEACON_API_KEY", "not set: beacon's lighthouse / decider / classifier fall back; "
                                     "the orchestrator answers what reaches it")
    from . import rulepack
    row(*rulepack.doctor_row(cfg))
    from .cli_store import doctor_rows as store_rows
    store_rows(cfg, row)
    hold_rows(cfg, row)
    notes_rows(row)
    from . import testenv
    testenv.doctor_rows(cfg, row)
    from . import otlp_usage
    otlp_usage.doctor_rows(cfg, row, config.jobs_dir())
    if cfg["traces_otlp_url"]:
        from . import otlp_traces
        otlp_traces.doctor_rows(row, [j.meta or {} for j in jobs.all_jobs()[-50:]])
    return 1 if "FAIL" in rows else 0


def hold_rows(cfg, row):
    """One line per hold without a health check (`health.unchecked`): after a restart, recover resumes its tasks
    without waiting for it."""
    from . import health
    for h in health.unchecked(cfg):
        row("INFO", f"hold {h}", "no health check (config hold_health): after a restart, `recover` resumes its "
                                 "tasks without waiting for it")


def notes_rows(row):
    """`repo notes`: a pane sees only the first `termlaunch.OVERRIDE_MAX` characters of its repo's notes. Reads the
    files' text only to count characters; never prints it, never raises."""
    from . import termlaunch
    cap = termlaunch.OVERRIDE_MAX
    d = termlaunch.override_path("x").parent
    try:
        files = sorted(d.glob("*.md")) if d.is_dir() else []
    except OSError as e:
        row("WARN", "repo notes", f"could not read {d}: {e.__class__.__name__}")
        return
    bad = 0
    for f in files:
        try:
            n = len(f.read_text(encoding="utf-8", errors="replace"))
        except OSError as e:
            row("WARN", "repo notes", f"could not read {f.name}: {e.__class__.__name__}")
            bad += 1
            continue
        if n > cap:
            row("WARN", "repo notes", f"{f.name} is {n} characters, the cap is {cap}: panes see a cut copy: trim it")
            bad += 1
    if not bad:
        row("OK", "repo notes", f"{len(files)} file(s), none over {cap} characters")
