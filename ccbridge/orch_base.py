# -*- coding: utf-8 -*-
"""Shared by the orchestrator modules: OrchestratorError, refuse_inside_worker, paths and identity,
the beacon init / setup / graph steps, running a job's steps, ledger state / ops of a task or plan."""
import contextlib
import os
import shlex
import subprocess
import time

from . import config, jobs, leanstart, ledgerio, proctree, store_freeze, watch_round
from .harness import WIRED_FILES   # noqa: F401  (the files beacon's setup-project changes)
from .runner import beacon_env


WORKER_OPEN = ("todo", "in_progress")
REQBG_VAR = "CCBRIDGE_REQBG_RUN"   # a REQ background run's processes (`reqbg_proc.main`): a refusal, never a pass
OUTSIDE = frozenset()   # pids `job_linked` never looks past (in-process only: the test suite's own ancestors, conftest)


class OrchestratorError(Exception):
    """A refusal: nothing was changed; fix the call or the state, then retry (exit 2)."""


class OperationFailed(OrchestratorError):
    """Something was attempted and failed (a beacon step, teardown, a finish commit, a merge, a ledger helper,
    a copy): inspect the state before retrying (exit 1)."""


def refuse_inside_worker():
    """The orchestrator's commands act for Ve; a Claude Code session (the worker) must not reach them. A kill tag (a
    job's, a ledger helper's, a verify's) refuses with or without CLAUDECODE, which `ledgerio.helper_env` and
    `runner.child_env` drop. Only a pane (`_orchestrator_pane`) passes with either."""
    if os.environ.get(REQBG_VAR):        # set for a run's ARGV by its wrapper: refuses on presence, grants nothing
        raise OrchestratorError(f"refused: {REQBG_VAR} is set, so this runs under a REQ background run (`ccbridge req "
                                "bg`); the orchestrator's commands are not for it")
    from . import reqbg_proc
    if reqbg_proc.confined():            # P6: a run's sandbox, inherited by every descendant however detached
        raise OrchestratorError("refused: this process runs in a REQ background run's sandbox (`ccbridge req bg`), so "
                                "a Eureka's script chose it; the orchestrator's commands are not for it")
    guarded = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR)
    found = [v for v in guarded if os.environ.get(v)]
    if found and (set(found) - {"CLAUDECODE", proctree.TAG_VAR} or not _orchestrator_pane()):
        raise OrchestratorError(f"refused: {found[0]} is set, so this runs inside a Claude Code session or a job's or "
                                "check's process; the orchestrator's commands (answer, verify, task finish, ...) are "
                                "not for the worker")
    # P10: a job's child that scrubbed its environment (`env -i`) still descends from the job. P12: always one `ps`,
    # never gated on the caller's CCBRIDGE_HOME (a scrubbed child picks that freely: a symlink farm with no jobs/).
    plain = proctree._ps(proctree.PS_NOENV)
    if plain is None or job_linked(plain):
        raise OrchestratorError("refused: this process descends from a ccbridge job's runner (or `ps` failed: "
                                "retry), so it is a worker's; the orchestrator's commands are not for the worker")
    # P5 (REQ bg): a `req bg` run's processes carry no kill tag, no CLAUDECODE and no pane host, yet a Eureka chose
    # their argv: they are recognised by the wrapper's command line on the ppid chain or the session / group it leads.
    if reqbg_linked(plain):
        raise OrchestratorError("refused: this process runs under a REQ background run (`ccbridge req bg`), so a "
                                "Eureka's script chose it; the orchestrator's commands are not for it")


def _is_runner(text):
    """A job runner's command line (`jobs.spawn_runner`: `... -m ccbridge _runner <jobs dir>/<id>`), whatever home its
    jobs dir is in: the caller's CCBRIDGE_HOME defines nothing here (P12: a scrubbed child chooses it; P11: nor do
    path spellings matter, no path is compared)."""
    _head, sep, path = text.rstrip().rpartition(" _runner ")
    return bool(sep and path.strip())


def _is_reqbg(text):
    """A REQ background run's wrapper (`reqbg_proc.spawn`: `<python> [flags] -m ccbridge.reqbg_proc RID ...`), of any
    home: a python's own `-m` argument among its first words; no path compared (`rg -m ccbridge.reqbg_proc`: none)."""
    words = text.split()[:6]
    if not words or not os.path.basename(words[0]).lower().startswith("python"):
        return False
    return any(w == "-m" and words[i + 1:i + 2] == ["ccbridge.reqbg_proc"] for i, w in enumerate(words))


def reqbg_linked(plain, start=None):
    """`job_linked` for a REQ background run's wrapper: on our ppid chain, or leading our session / group (the wrapper
    is its run's session leader, `stopall_bg.OS.spawn`), so a grandchild whose parent exited is still linked."""
    return _linked(plain, _is_reqbg, start)


def job_linked(plain, start=None):
    return _linked(plain, _is_runner, start)


def _linked(plain, is_top, start=None):
    """True when this process descends from a live job runner (`is_top`: its command line test; any home) by a link that
    needs no environment (P10: macOS `ps -E` / KERN_PROCARGS2 hide the environment of platform binaries such as /bin/sh,
    so a kill-tagged `sh` shows no tag): a process on the ppid chain from `start` (default: our parent) is a job runner
    (by its command line), or our session / process group, or a chain process's group, is led by a runner or a runner's
    child (`runner.py` starts the child with `start_new_session`; a process that left the chain by a double fork keeps
    that session and group unless it calls setsid). `plain`: {pid: (ppid, pgid, start, command)} of a `ps` without -E.
    Limit: a fully detached daemon (setsid + reparented to launchd + `env -i`) keeps no link."""

    def runner(p):
        return p in plain and is_top(plain[p][3])

    chain, p = [], os.getppid() if start is None else start
    while p in plain and p > 1 and p not in chain and p not in OUTSIDE:
        chain.append(p)
        p = plain[p][0]
    if any(runner(c) for c in chain):
        return True
    leaders = {plain[c][1] for c in chain}
    for get in (os.getsid, os.getpgid):
        try:
            leaders.add(get(0))
        except OSError:
            pass
    return any(runner(x) or (x in plain and runner(plain[x][0])) for x in leaders
               if x and x > 1 and x not in OUTSIDE)


def _orchestrator_pane():
    """A run board orchestrator pane (`termlaunch.pane_command`: an interactive claude, so CLAUDECODE is set) acts for
    Ve. It is recognised by process ancestry, never by a secret in its environment (R2 A01: `ps -Eww` shows every
    environment of the user's processes): `pane_host_ancestor()` must find the pane's PTY host above us, and our
    own kill tags may only be that host's tag (a job started from a pane appends its own: refused)."""
    with watch_round.anew():      # the guard looks itself: one `ps` of its own for all pane hosts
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
    table = (snapshot or watch_round.table)() or {}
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


def perhaps_above(mine, snapshot=None):
    """For a gate that `pane_host_ancestor` gave no host: [pane dir] of the panes `mine(dir)` whose host may still be
    above this process, because a look failed: `ps` could not tell whether the host lives, its start was never recorded
    or differs, no process table, or a parent that ended while it was listed. Unknown counts as above. []: surely none
    (every such host is gone, or the whole ppid chain is known without it, or a job of its own runs below it).
    No such pane says running: no `ps`."""
    from . import termsess
    left = {}
    for st_path in (config.home() / "term").glob("*/state.json"):
        d, st = st_path.parent, termsess.read_state(st_path.parent)
        if termsess._host(st) and mine(d) and termsess.host_alive(st, d) is not False:
            left[d] = st
    if not left:
        return []
    table = (snapshot or watch_round.table)() or {}
    chain, pid = [], os.getpid()
    while pid in table and pid > 1 and pid not in chain:
        chain.append(pid)
        pid = table[pid][0]
    if pid > 1 and not _other_users(pid):          # the chain breaks off: what is above is not known
        return list(left) if chain or _runs(pid) else []         # (asked for a process that ended: nothing is above it)
    foreign = {t for p in chain for t in (table[p][3] if len(table[p]) > 3 else ())}
    return [d for d, st in left.items() if st["host_pid"] in chain and not (
        st.get("host_start") == proctree._start(table[st["host_pid"]]) and foreign - {st.get("tag")})]


def _runs(pid):
    try:
        proctree.probe(pid)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _other_users(pid):
    """Is `pid` a live process of another user (which `ps` may hide)? No pane host runs as one."""
    try:
        proctree.probe(pid)
    except PermissionError:
        return True
    except OSError:
        pass
    return False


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
    from . import corehome
    if corehome.is_core():                  # its merges: each one's author is its task's person, and nobody else's name stands beside it
        return {"name": "ccbridge factory", "email": "factory@localhost"}
    return {"name": cfg.get("git_name") or "", "email": cfg.get("git_email") or ""}


def run_steps(job, steps, env, cwd):
    """Run beacon's synchronous steps (init, setup-project); log them; raise on the first failure."""
    out = []
    with open(job.p("setup.log"), "a", encoding="utf-8") as log:
        for cmd in steps:
            name = cmd[3]
            if name == "setup-project":
                cmd = cmd + leanstart.supervised_args(job.meta, cmd, env, cwd)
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
    """End a job whose start failed. Store on and no answer: the caller goes on with its own error; a job without a runner is given up by a file
    (`jobfind.give_up`), and its row says so once the server is back."""
    res = dict({"status": "failed", "error": error}, **extra)
    try:
        job.end("failed", res)
    except OperationFailed:                 # the store's; with files there is none
        from . import jobfind
        if job.runner_pid or not jobfind.give_up(job, res):
            raise


def fail_start(job, e):
    """The start of `job` broke with `e`: without a runner it must not stay "starting", it would hold its slot, tree and resources for as long
    as this process lives (a watch: for hours). Never raises the store's error in place of `e`."""
    if job.runner_pid:
        return
    try:
        if job.meta.get("status") in jobs.ACTIVE:
            fail_job(job, f"start interrupted: {type(e).__name__}: {e}")
    except OperationFailed:                 # the status could not be asked: an end that is recorded stays
        with contextlib.suppress(OperationFailed):
            fail_job(job, f"start interrupted: {type(e).__name__}: {e}")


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


def board_open(cfg, task):
    """The command that shows a task or plan (a `tasks.Task` or its id) in the app: `ccbridge app open ID`. A system
    without the app: the one that prints it."""
    tid = task if isinstance(task, str) else task.id
    return shlex.join(["ccbridge", "app", "open", tid] if proctree._linux() else ["ccbridge", "task", "show", tid])


def write_graph(cfg, t):
    """Rewrite task `t`'s run graph now (`beacon graph --run RUN --no-open`, valid with old and new beacon; its
    hooks keep graph.json current during a session) and make sure the board runs. -> the command that
    shows it (`board_open`), None when it has no run or beacon cannot read it."""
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
    return board_open(cfg, t)


def refuse_mac_access(allow_mac):
    """`--allow-mac` is a Mac's own desktop: on Linux refused before anything is made. -> it as a bool."""
    if allow_mac and proctree._linux():
        raise OrchestratorError("refused: --allow-mac is Mac only (the labhand-mac desktop tools)")
    return bool(allow_mac)


def setup_step(bpy, project, allow_labhand, allow_mac=False):
    """beacon's setup-project; `--allow-labhand` (the lab VMs) and `--allow-mac` (the labhand-mac server: this
    Mac's own desktop) are independent of each other."""
    cmd = [bpy, "-m", "beacon", "setup-project", project, "--python", bpy, "--mcp-python", bpy]
    return cmd + (["--allow-labhand"] if allow_labhand else []) + (["--allow-mac"] if allow_mac else [])


def ledger_state(cfg, t):
    d = t.data
    bhome, bpy = config.expand(cfg["beacon_home"]), config.expand(cfg["beacon_python"])
    return ledgerio.state(bpy, bhome, d.get("beacon_run"))


@store_freeze.whole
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
