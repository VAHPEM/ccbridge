# -*- coding: utf-8 -*-
"""Shared by the orchestrator modules: OrchestratorError, refuse_inside_worker, paths and identity,
the beacon init / setup / graph steps, running a job's steps, ledger state / ops of a task or plan."""
import os
import subprocess
import time

from . import config, jobs, ledgerio, proctree
from .runner import beacon_env


# Files beacon's setup-project changes; its backups sit next to them as <file>.beacon-bak.
WIRED_FILES = ("CLAUDE.md", ".mcp.json", ".claude/settings.local.json", ".claude/settings.json", ".claude/beacon")
WORKER_OPEN = ("todo", "in_progress")


class OrchestratorError(Exception):
    """A refusal: nothing was changed; fix the call or the state, then retry (exit 2)."""


class OperationFailed(OrchestratorError):
    """Something was attempted and failed (a beacon step, teardown, a finish commit, a merge, a ledger helper,
    a copy): inspect the state before retrying (exit 1)."""


def refuse_inside_worker():
    """The orchestrator's commands act for Ve; a Claude Code session (the worker) must not reach them. A kill tag (a
    job's, a ledger helper's, a verify's) refuses with or without CLAUDECODE, which `ledgerio.helper_env` and
    `runner.child_env` drop. Only a pane (`_orchestrator_pane`) passes with either."""
    guarded = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR)
    found = [v for v in guarded if os.environ.get(v)]
    if found and (set(found) - {"CLAUDECODE", proctree.TAG_VAR} or not _orchestrator_pane()):
        raise OrchestratorError(f"refused: {found[0]} is set, so this runs inside a Claude Code session or a job's or "
                                "check's process; the orchestrator's commands (answer, verify, task finish, ...) are "
                                "not for the worker")


def _orchestrator_pane():
    """A run board orchestrator pane (`termlaunch.pane_command`: an interactive claude, so CLAUDECODE is set) acts for
    Ve. It is recognised by process ancestry, never by a secret in its environment (R2 A01: `ps -Eww` shows every
    environment of the user's processes): `pane_host_ancestor()` must find the pane's PTY host above us, and our
    own kill tags may only be that host's tag (a job started from a pane appends its own: refused)."""
    host_tag = pane_host_ancestor()
    tags = [t for t in os.environ.get(proctree.TAG_VAR, "").split(",") if t]
    return bool(host_tag) and all(t == host_tag for t in tags)


def _known_pane_hosts():
    """{host pid: (pane dir, host's tag, host start)} of every pane state.json under `<CCBRIDGE_HOME>/term` that says
    running and whose host still runs as recorded (`termsess.host_alive`: pid, `-m ccbridge.ptyhost <dir>`, start)."""
    from . import termsess
    hosts = {}
    for st_path in (config.home() / "term").glob("*/state.json"):
        st = termsess.read_state(st_path.parent)
        tag = st.get("tag")
        if st.get("host_start") and isinstance(tag, str) and tag and termsess.host_alive(st, st_path.parent):
            hosts[st["host_pid"]] = (st_path.parent, tag, st["host_start"])
    return hosts


def pane_host_ancestor(snapshot=None):
    """-> the kill tag of the live pane PTY host that is an ancestor of this process, or None. Walks the whole ppid
    chain (one `ps` snapshot; the host's start time checked against its pane's state.json). None when any process on
    the chain, the host included, carries a kill tag other than that host's own: a worker job's claude and the job's
    other children carry their job's tag, and a real host carries none (`termsess.start` drops it). A worker job
    never has a real pane host as an ancestor (hosts are double-forked: their parent is launchd)."""
    from . import proctree
    hosts = _known_pane_hosts()
    if not hosts:
        return None
    table = (snapshot or proctree.ps_table)() or {}
    chain, pid = [], os.getpid()
    while pid in table and pid > 1 and pid not in chain:
        chain.append(pid)
        pid = table[pid][0]
    found = [p for p in chain if p in hosts and proctree._start(table[p]) == hosts[p][2]]
    if len(found) != 1:
        return None
    tag = hosts[found[0]][1]
    if any(t != tag for p in chain for t in (table[p][3] if len(table[p]) > 3 else ())):
        return None
    return tag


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
                raise OperationFailed(f"beacon {name} failed: {e}")
            log.write(p.stdout + p.stderr + f"[exit {p.returncode}]\n")
            out.append(f"$ beacon {name} … exit {p.returncode}" + (("\n  " + p.stdout.strip().replace("\n", "\n  ")[:3000])
                                                                   if p.stdout.strip() else ""))
            if p.returncode != 0:
                fail_job(job, f"beacon {name} exited {p.returncode}", output=(p.stdout + p.stderr)[-3000:])
                raise OperationFailed(f"beacon {name} exited {p.returncode}: {(p.stderr or p.stdout).strip()[-800:]}")
    return out


def fail_job(job, error, **extra):
    jobs.write_json(job.p("result.json"), dict({"status": "failed", "error": error}, **extra))
    job.update(status="failed", ended=jobs.now_iso(), ended_ts=time.time())


# beacon makes no model calls in a ccbridge run: the orchestrator is its lighthouse, decider and classifier.
# (beacon's own defaults are 0 too since labhand 2026-11-15; set explicitly for older copies.)
NO_MODEL_SETS = ("max_lighthouse_calls=0", "max_decider_calls=0", "max_classifier_calls=0", "max_followup_calls=0")
# A problem the worker proposes waits for the orchestrator (`ccbridge accept|reject`) before it is worked on.
APPROVAL_SETS = ("problem_approval=human",)


def init_steps(bpy, run, checklist, workdir, title, mode, sets, defaults=()):
    cmd = [bpy, "-m", "beacon", "init", run, "--checklist", checklist, "--workdir", workdir, "--title", title]
    if mode:
        cmd += ["--set", f"permission_mode={mode}"]
    given = {kv.partition("=")[0] for kv in sets or []}
    ours = NO_MODEL_SETS + APPROVAL_SETS + tuple(defaults)
    for kv in [s for s in ours if s.partition("=")[0] not in given] + list(sets or []):
        cmd += ["--set", kv]
    return cmd


def board_url(cfg, task):
    """The run board's link to a task or plan (a `tasks.Task` or its id): `http://127.0.0.1:<graph_port>/` +
    `webruns.board_route` (`#/r/<project>/plan/<id>`, `#/r/<project>/run/<id>`, named as runs.json names them)."""
    from . import tasks, webruns
    t = tasks.resolve(task) if isinstance(task, str) else task
    return f"{ledgerio.server_url(cfg)}/{webruns.board_route(t.data, t.id, cfg['beacon_runs'])}"


def write_graph(cfg, t):
    """Rewrite task `t`'s run graph now (`beacon graph --run RUN --no-open`, valid with old and new beacon; its
    hooks keep graph.json current during a session) and make sure the local server runs. -> the run board's link
    to it (`board_url`), None when it has no run or beacon cannot read it."""
    bhome, bpy = beacon_paths(cfg)
    run = t.data.get("beacon_run") or ""
    if not run or not os.path.isdir(run):
        return None
    try:
        p = subprocess.run([bpy, "-m", "beacon", "graph", "--run", run, "--no-open"], capture_output=True,
                           env=beacon_env({"beacon_home": bhome}), stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    ledgerio.ensure_server(cfg)
    return board_url(cfg, t)


def setup_step(bpy, project, allow_labhand, allow_mac=False):
    """beacon's setup-project; `--allow-labhand` (the lab VMs) and `--allow-mac` (the labhand-mac server: this
    Mac's own desktop) are independent of each other."""
    cmd = [bpy, "-m", "beacon", "setup-project", project, "--python", bpy, "--mcp-python", bpy]
    return cmd + (["--allow-labhand"] if allow_labhand else []) + (["--allow-mac"] if allow_mac else [])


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
        msg = str(e)   # a timeout or a helper failure names the op itself (exit 1); beacon's refusals do not (exit 2)
        if msg.startswith("ledger op '"):
            raise OperationFailed(msg)
        raise OrchestratorError(f"{op} refused: {msg}")
