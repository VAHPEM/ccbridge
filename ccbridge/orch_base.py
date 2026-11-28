# -*- coding: utf-8 -*-
"""Shared by the orchestrator modules: OrchestratorError, refuse_inside_worker, paths and identity,
the beacon init / setup / graph steps, running a job's steps, ledger state / ops of a task or plan."""
import os
import subprocess
import time

from . import config, jobs, ledgerio


# Files beacon's setup-project changes; its backups sit next to them as <file>.beacon-bak.
WIRED_FILES = ("CLAUDE.md", ".mcp.json", ".claude/settings.local.json", ".claude/settings.json", ".claude/beacon")
WORKER_OPEN = ("todo", "in_progress")


class OrchestratorError(Exception):
    """A refusal: nothing was changed; fix the call or the state, then retry (exit 2)."""


class OperationFailed(OrchestratorError):
    """Something was attempted and failed (a beacon step, teardown, a finish commit, a merge, a ledger helper,
    a copy): inspect the state before retrying (exit 1)."""


def refuse_inside_worker():
    """The orchestrator's commands act for Ve; a Claude Code session (the worker) must not reach them."""
    for var in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE"):
        if os.environ.get(var):
            if var == "CLAUDECODE" and _orchestrator_pane():
                continue
            raise OrchestratorError(f"refused: {var} is set, so this runs inside a Claude Code session; the "
                                    "orchestrator's commands (answer, verify, task finish, ...) are not for the worker")


def _orchestrator_pane():
    """A run board orchestrator pane (`termlaunch.pane_command`: an interactive claude, so CLAUDECODE is set) acts for
    Ve: it carries the machine's pane token and no job marker. A kill tag counts as a job marker unless it is exactly
    the pane's own PTY host tag (`ptyhost.HOST_TAG_VAR`, set by the host next to its tag): a job started from a pane
    gets the pane variables stripped (`runner.child_env`) and its own tag appended, so it is still refused."""
    from . import proctree, ptyhost, termlaunch
    tag, host_tag = os.environ.get(proctree.TAG_VAR), os.environ.get(ptyhost.HOST_TAG_VAR)
    return (not tag or tag == host_tag) and termlaunch.is_orchestrator_pane()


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
                           env=dict(os.environ, PYTHONPATH=bhome), stdin=subprocess.DEVNULL, timeout=120)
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
