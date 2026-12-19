# -*- coding: utf-8 -*-
"""Who runs an orchestrator command (README "Orchestrators talk"): an address for messages and an owner for dossiers,
NEVER a privilege (nothing may grant priority or permissions from it).

- a Terminal-tab Claude pane (1-6) or a repo's Eureka pane (7), by process ancestry: the pane's PTY host above us
  (`orch_base.pane_host_ancestor`, the check `refuse_inside_worker` uses) -> `<repo name>/p<N>`, `<repo name>/eureka`;
- otherwise `--as NAME` (`set_as`, the global option) or env `CCBRIDGE_ORCH`: `app:<name>` (an app-chat orchestrator);
- otherwise `unknown`. A caller with a worker above it (`worker_above`: an ancestor's kill tag or beacon variable in
  `ps -E`, F1) is `unknown` too, whatever its own environment says. A Claude Code or kill-tagged process that is no pane (a worker job, a verify) is `unknown`
  whatever it claims: workers never get an identity (`refuse_inside_worker` refuses them anyway). Limit: a fully
  detached daemon (double fork + setsid + `env -i`: no runner, job session or tag above) is not seen (P10).

While a pane host lives, the ancestry check runs for every caller (one `ps` snapshot, docs/LESSONS.md "A security
gate cannot depend on the caller's environment"): a pane cannot pass for an app chat by dropping CLAUDECODE. The
result is kept per process (`whoami`). `cheap()` never runs `ps`: it only serves `last_seen` touches."""
import os
import re

from . import orch_base, proctree
from .orch_base import OrchestratorError

APP_RE = re.compile(r"^app:[a-z0-9][a-z0-9-]{0,39}$")
PANE_RE = re.compile(r"^[^\s/][^/]{0,199}/(p[1-6]|eureka)$")
ENV = "CCBRIDGE_ORCH"
UNKNOWN = "unknown"
SYSTEM = "ccbridge"
OVERVIEW = "overview"              # the Overview pane (one per Mac): by its pane dir only (`pane_of_dir`), never env
HOW = (f"set who you are: `ccbridge --as app:<name> ...` or env {ENV}=app:<name> (lowercase letters, digits, '-'); "
       "a run board pane (1-7) is known by its pane")
_WORKER_VARS = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR)
_state = {"as": None, "memo": None}


def valid_app(name) -> bool:
    return isinstance(name, str) and bool(APP_RE.match(name))


def valid(ident) -> bool:
    """An orchestrator identity a message may be addressed to (not `unknown`, not `ccbridge`)."""
    return valid_app(ident) or ident == OVERVIEW or (isinstance(ident, str) and bool(PANE_RE.match(ident)))


def set_as(name):
    """`--as NAME` (cli.main, before the handler). OrchestratorError (exit 2) on a bad name."""
    if name is not None and not valid_app(name):
        raise OrchestratorError(f"refused: --as {name!r} is not app:<name> ({HOW})")
    _state["as"], _state["memo"] = name, None


def forget():
    """Drop the per-process result and `--as` (tests)."""
    _state["as"], _state["memo"] = None, None


def _claimed():
    """The app name claimed by `--as` or the environment, or None (a bad env value claims nothing)."""
    name = _state["as"] or os.environ.get(ENV) or None
    return name if valid_app(name) else None


def _workerish():
    return any(os.environ.get(v) for v in _WORKER_VARS)


_ANCESTOR_RE = re.compile(r"(?:^|\s)(" + "|".join(v for v in _WORKER_VARS if v != "CLAUDECODE") + r")=(\S*)")


def worker_above(host_tag=None):
    """True when a process above us runs under a worker (F1: a worker's child that drops its environment): one `ps -E`
    walk of the ppid chain; an ancestor with a beacon run / watchdog variable, or a kill tag other than `host_tag` (the
    pane host's, which a pane's own claude carries), counts. A failed `ps` counts too (fail closed), and
    so does a process above us whose environment could not be read, or whose start time changed between the looks.
    A hidden environment does not: macOS hides that of platform binaries (/bin/sh), Linux that of non-dumpable and
    other users' processes (the residual): `orch_base.job_linked` (a runner above, or its session / group) needs none
    (P10)."""
    withenv, plain = proctree._ps(proctree.PS_CMD), proctree._ps(proctree.PS_NOENV)
    if not withenv or plain is None or orch_base.job_linked(plain) or orch_base.reqbg_linked(plain):   # P10, req bg
        return True
    pid, seen = os.getppid(), set()
    while pid in withenv and pid > 1 and pid not in seen:
        seen.add(pid)
        ppid, _pgid, start, text = withenv[pid]
        base = plain.get(pid)
        if pid in getattr(withenv, "unread", ()) or (base and base[2] != start):
            return True
        env = text[len(base[3]):] if base and text.startswith(base[3]) else text
        for var, val in _ANCESTOR_RE.findall(env):
            if var != proctree.TAG_VAR or any(t and t != host_tag for t in val.split(",")):
                return True
        pid = ppid
    return False


def pane_of_dir(d):
    """A pane dir -> (identity, repo realpath) when its name is pane 1-7 of a repo it records (role.json, state.json,
    spec.json, started.json `repo`) or the Overview pane's (`overview`, its home), else None. The dir name decides (sha of repo key + pane), as `eureka_role`."""
    from . import jobs, overview_ids, termsess, webterm
    ep = getattr(termsess, "EUREKA_PANE", 7)
    if overview_ids.is_overview_dir(d):                 # the Overview pane: its name is the hash of its fixed key
        return OVERVIEW, os.path.realpath(overview_ids.home())
    seen = []
    for name in ("role.json", "state.json", "spec.json", "started.json"):
        doc = jobs.read_json(d / name, {})
        repo = doc.get("repo") if isinstance(doc, dict) else None
        if not isinstance(repo, str) or not repo or repo in seen:
            continue
        seen.append(repo)
        try:
            key = webterm.repo_key(repo)
            for p in range(1, ep + 1):
                if termsess.pane_path(key, p).name == d.name:
                    real = os.path.realpath(repo)
                    base = os.path.basename(real) or real
                    return f"{base}/{'eureka' if p == ep else f'p{p}'}", real
        except Exception:  # noqa: BLE001 - a term_dir refusal or a bad repo: this repo tells nothing
            continue
    return None


def live_panes():
    """{identity: repo realpath} of every live pane host's pane 1-7 (a glob of pane states, no `ps`)."""
    out = {}
    for d, _tag, _start in orch_base._known_pane_hosts().values():
        hit = pane_of_dir(d)
        if hit:
            out[hit[0]] = hit[1]
    return out


def _pane_caller():
    """(identity, repo) of the pane whose live PTY host is our ancestor, or None. No live pane host: no `ps`."""
    hosts = orch_base._known_pane_hosts()
    if not hosts:
        return None
    tag = orch_base.pane_host_ancestor()
    if not tag:
        return None
    dirs = [d for d, t, _s in hosts.values() if t == tag]
    hit = pane_of_dir(dirs[0]) if len(dirs) == 1 else None
    return (hit[0], hit[1], tag) if hit else None


def whoami():
    """-> (identity, repo realpath or None, source "pane" | "as" | "env" | "unknown"). Kept per process."""
    if _state["memo"] is not None:
        return _state["memo"]
    hit = _pane_caller()
    if hit:
        res = (hit[0], hit[1], "pane") if not worker_above(hit[2]) else (UNKNOWN, None, "worker")
    elif _workerish():
        res = (UNKNOWN, None, "unknown")
    else:
        name = _claimed()
        res = (name, None, "as" if _state["as"] else "env") if name else (UNKNOWN, None, "unknown")
        if name and worker_above():
            res = (UNKNOWN, None, "worker")
    _state["memo"] = res
    return res


def cached() -> bool:
    return _state["memo"] is not None


def identity() -> str:
    return whoami()[0]


def cheap():
    """The identity for a `last_seen` touch without a `ps`: the resolved one when this process has it, else the
    claimed app name of a caller that is no Claude Code / job process, else None. A touch only stamps a time."""
    if _state["memo"] is not None:
        return _state["memo"][0] if _state["memo"][0] != UNKNOWN else None
    if _workerish():
        return None
    return _claimed()


def require():
    """The caller's identity for a write (`orch msg` / `orch status`): workers and `unknown` refused (exit 2)."""
    orch_base.refuse_inside_worker()
    me, _repo, src = whoami()
    if src == "worker":
        raise OrchestratorError("refused: a process above this one runs under a worker job (or `ps` failed), so this "
                                "is no orchestrator; workers never send or set a status")
    if me == UNKNOWN:
        raise OrchestratorError(f"refused: this caller has no orchestrator identity; {HOW}")
    return me


def require_sender():
    """`require()` for a plain `orch msg` (no `--from-ve`): the Overview pane (by ancestry, `pane_of_dir`) is refused
    (exit 2): it only relays Ve's words. Every other identity: as `require()`."""
    me = require()
    if me == OVERVIEW:
        raise OrchestratorError("refused: the Overview pane only relays Ve's own words: send them with "
                                "`ccbridge orch msg <to> --from-ve \"<Ve's exact words>\"`")
    return me
