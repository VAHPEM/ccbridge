# -*- coding: utf-8 -*-
"""The orchestrator's channel into a beacon run's ledger.

Runs a short script with beacon's own python (beacon_python + PYTHONPATH=beacon_home), so ccbridge
stays stdlib-only and uses beacon's rules unchanged. Every write is made as actor `orchestrator`
(beacon's HUMAN_ACTORS): allowed what the human may do, recorded under its own name.
"""
import json
import os
import subprocess
import time

from . import proctree

HELPER = r'''
import json, sys
from beacon.ledger import Ledger, LedgerError
a = json.loads(sys.argv[1])
L = Ledger.open(a["run"])
rows = lambda rs: [dict(r) for r in rs]
def last_change_ts(L, probs):
    # when a problem last changed, by the ledger's own clock: beacon's nodes.updated_seq is an events.seq,
    # and events.ts its time (the fake ledger stamps updated_ts); None when the ledger cannot say
    seqs = [p["updated_seq"] for p in probs if isinstance(p.get("updated_seq"), int)]
    if seqs and hasattr(L, "db"):
        try:
            row = L.db.execute("SELECT ts FROM events WHERE seq=?", (max(seqs),)).fetchone()
            return float(row[0]) if row else None
        except Exception:  # noqa: BLE001 - an unknown schema: no time, never a failed state
            return None
    ts = [p["updated_ts"] for p in probs if isinstance(p.get("updated_ts"), (int, float))]
    return max(ts) if ts else None
try:
    op = a["op"]
    if op == "config":   # the effective config and what the run set itself (beacon's defaults left out)
        stored = L._meta_get("config", {}) if hasattr(L, "_meta_get") else None
        out = {"config": dict(L.config()), "set": dict(stored or {}) if stored is not None else None,
               "workdir": L.workdir() if hasattr(L, "workdir") else None}   # where beacon runs a verify
    elif op == "set_config":
        def coerce(v):  # the coercion of beacon's own config command (beacon/cli.py _coerce)
            low = v.strip().lower()
            if low in ("true", "false"):
                return low == "true"
            for f in (int, float):
                try:
                    return f(v)
                except ValueError:
                    pass
            return v
        for k, v in a["pairs"]:
            L.set_config(k, coerce(v), actor="orchestrator")
        out = {"config": dict(L.config()), "set": [k for k, _ in a["pairs"]]}
    elif op == "state":
        probs = rows(L.problems())
        out = {"questions": rows(L.questions("open")), "problems": probs,
               "pending": [p for p in probs if p["status"] == "pending_verification"],
               "proposed": [p for p in probs if p["status"] == "proposed"],
               "integrity": list(L.verify_integrity()), "last_change_ts": last_change_ts(L, probs)}
    elif op == "answer":
        out = L.answer(int(a["qid"]), a["text"], actor="orchestrator")
    elif op == "verify":
        out = L.verify(a["problem"], bool(a["accept"]), a["note"], actor="orchestrator")
    elif op == "accept_problem":
        out = L.accept_problem(a["problem"], accept=bool(a["accept"]), note=a.get("note") or "", actor="orchestrator")
    elif op == "add_problem":  # propose (+ accept when it comes back proposed) (+ set its verify): one call
        r = L.propose_problem(a["title"], a.get("rationale") or "", (), actor="orchestrator")
        out = {"id": r["id"], "status": r["status"], "proposed": r["status"] == "proposed", "verify_cmd": None,
               "failed_step": None, "error": None}
        step = None
        try:
            if r["status"] == "proposed":     # problem_approval=human: the orchestrator is the approver
                step = "accept"
                L.accept_problem(r["id"], accept=True, note=a.get("note") or "", actor="orchestrator")
                out["status"] = "todo"
            if a.get("verify"):
                step = "set_verify"
                if not hasattr(L, "set_verify_cmd"):
                    raise LedgerError("this beacon has no set_verify_cmd")
                L.set_verify_cmd(r["id"], a["verify"], actor="orchestrator")
                out["verify_cmd"] = a["verify"]
        except Exception as e:  # noqa: BLE001 - the problem exists: report what does, never lose it
            out.update(failed_step=step, error=(type(e).__name__ + ": " if not isinstance(e, LedgerError) else "")
                       + str(e))
    elif op == "set_verify":
        out = L.set_verify_cmd(a["problem"], a["verify"], actor="orchestrator")
    elif op == "pick":
        out = L.pick(a["node"], actor="orchestrator")
    elif op == "reopen":
        out = L.reopen(a["node"], a.get("note") or "", actor="orchestrator")
    elif op == "add":
        out = L.add_node(a["parent"], a["title"], rationale=a.get("rationale") or "",
                         kind=a.get("kind") or None, actor="orchestrator")
    elif op == "start":
        out = L.start(a["node"], actor="orchestrator")
    elif op == "evidence":
        r = L.attach_evidence(a["node"], a["summary"], ref=a.get("ref") or "", content=a.get("content"),
                              kind=a.get("kind") or "output", actor="orchestrator")
        out = {"id": r[0], "new": r[1]} if isinstance(r, tuple) else r
    elif op == "status":
        out = L.set_status(a["node"], a["status"], reason=a.get("reason") or "", assumption=a.get("assumption") or "",
                           evidence_ids=a.get("evidence") or (), actor="orchestrator")
    elif op == "propose":
        out = L.propose_done(a["problem"], a["candidate"], a.get("evidence") or [], summary=a.get("summary") or "",
                             actor="orchestrator")
    elif op == "graph":
        out = None
    else:
        raise LedgerError("unknown op " + str(op))
    graph = None
    if op not in ("state", "config", "set_config"):
        try:  # keep <run>/graph.html current: the page reloads itself while "live" is ticked
            from beacon.board import write_board
            graph = write_board(L)
        except Exception as e:  # noqa: BLE001 - a graph problem never blocks a ledger write
            graph = "error: " + str(e)
    print(json.dumps({"ok": True, "result": out, "graph": graph}, default=str))
except LedgerError as e:
    print(json.dumps({"ok": False, "error": str(e)}))
finally:
    L.close()
'''


class LedgerOpError(Exception):
    pass


# How long one helper call may take. Ops that only read or write the ledger are quick: SHORT_TIMEOUT.
# `propose` runs beacon's propose_done, which runs the problem's verify command synchronously inside the
# helper (bounded by the run's `verify_timeout`): it gets that verify_timeout + VERIFY_MARGIN.
# Both are injectable (tests) through CCBRIDGE_LEDGER_TIMEOUT / CCBRIDGE_LEDGER_VERIFY_MARGIN (seconds).
SHORT_TIMEOUT = 90
VERIFY_MARGIN = 60
BEACON_VERIFY_TIMEOUT = 100      # beacon's default `verify_timeout` (beacon/ledger.py DEFAULTS)
VERIFY_OPS = ("propose",)        # ops whose beacon call runs a verify command


def _seconds(env, default):
    try:
        v = float(os.environ.get(env) or default)
    except ValueError:
        return float(default)
    return v if v > 0 else float(default)


def short_timeout():
    return _seconds("CCBRIDGE_LEDGER_TIMEOUT", SHORT_TIMEOUT)


def verify_margin():
    return _seconds("CCBRIDGE_LEDGER_VERIFY_MARGIN", VERIFY_MARGIN)


def run_verify_timeout(beacon_python, beacon_home, run):
    """The run's `verify_timeout` in seconds (beacon's default when unset or unreadable)."""
    try:
        cfg = (_run(beacon_python, beacon_home, run, "config", {}, short_timeout()) or {}).get("config") or {}
        v = float(cfg.get("verify_timeout"))
    except (LedgerOpError, TypeError, ValueError):
        return float(BEACON_VERIFY_TIMEOUT)
    return v if v > 0 else float(BEACON_VERIFY_TIMEOUT)


def check_context(beacon_python, beacon_home, run):
    """-> (the run's workdir, its verify_timeout): where and how long beacon runs a problem's verify command
    (beacon's `Ledger.workdir()`, the ledger meta `workdir` set at init; the run's own directory by default).
    Raises LedgerOpError when the helper cannot say."""
    res = _run(beacon_python, beacon_home, run, "config", {}, short_timeout()) or {}
    wd = res.get("workdir")
    if not wd:
        raise LedgerOpError("this beacon does not say where it runs a verify command (no Ledger.workdir)")
    try:
        v = float((res.get("config") or {}).get("verify_timeout"))
    except (TypeError, ValueError):
        v = 0.0
    return wd, (v if v > 0 else float(BEACON_VERIFY_TIMEOUT))


def op_timeout(beacon_python, beacon_home, run, op):
    """-> (timeout in seconds, the run's verify_timeout, or None for an op that runs no verify command)."""
    if op in VERIFY_OPS:
        vt = run_verify_timeout(beacon_python, beacon_home, run)
        return vt + verify_margin(), vt
    return short_timeout(), None


def _fmt(sec):
    return f"{sec:g} s"


def timeout_message(op, args, timeout, vt, task=None):
    """What a timed-out op says: the op, the limit and what to do. For a propose (it runs the problem's verify
    command, also under a limit the caller forced) that the verify may still have been running, and that the
    candidate is probably left pending_verification (beacon records it before it runs the verify)."""
    if op in VERIFY_OPS:
        prob = args.get("problem") or "P<n>"
        tk = task or "<task>"
        limit = (f"{_fmt(timeout)} (the run's verify_timeout {_fmt(vt)} + {_fmt(timeout - vt)} margin)"
                 if vt is not None else f"{_fmt(timeout)} (a limit set by the caller)")
        return (f"ledger op '{op}' timed out after {limit}: beacon's verify command for {prob} may still have been "
                f"running when the helper was stopped (a verify still running then is killed with the helper's "
                f"whole process group). beacon records the candidate before it runs the verify, so {prob} is probably left "
                f"pending_verification: look at it (`ccbridge board`, the graph). Then either check the candidate "
                f"yourself and decide it with `ccbridge verify {tk} {prob} --accept --why ...` (or "
                f"`--reject REASON --why ...`), or give the run a larger verify_timeout with "
                f"`ccbridge config {tk} verify_timeout=<seconds>` (or make the verify command faster) and propose "
                f"again: beacon accepts a new propose while the problem is pending_verification.")
    return (f"ledger op '{op}' timed out after {_fmt(timeout)}: beacon's helper did not finish (a locked ledger?). "
            f"The write may or may not have been made: look at the ledger (`ccbridge board`, the graph) before "
            f"retrying.")


def _ps_table():
    """The process snapshot `_kill_group` decides from (`proctree.ps_table`; looked up here at call time, the tests'
    seam)."""
    return proctree.ps_table()


def _popen_tagged(args, env, **kw):
    """Popen in its own session with a fresh kill tag in its environment (inherited by its descendants: how
    `_kill_group` finds one re-parented to pid 1)."""
    tag = proctree.new_tag()
    p = subprocess.Popen(args, env=proctree.tagged_env(env, tag), start_new_session=True, **kw)
    p.ccb_kill_tag = tag
    return p


def _kill_group(p):
    """Kill the helper (or a pre-check's shell), its whole process group and every process it started that can still
    be found (`proctree.kill_tree`: descendants by ppid, also in a session / process group of their own (beacon's
    verify child runs with start_new_session), plus processes carrying its kill tag (re-parented ones), each
    identity-checked (pid + start time) before any kill, anything stopped and dropped resumed; a helper already reaped
    is never signalled), then reap the helper. Without ps: the helper's group only."""
    proctree.kill_tree(p, getattr(p, "ccb_kill_tag", None), snapshot=lambda: _ps_table())
    try:     # reap; the pipes reach EOF once every process holding them is gone
        return p.communicate(timeout=5)     # -> (stdout, stderr): everything they wrote, before the kill too
    except (subprocess.TimeoutExpired, OSError, ValueError):
        for fh in (p.stdout, p.stderr):
            try:
                if fh:
                    fh.close()
            except OSError:
                pass
        p.wait()
    return None, None


CHECK_TAIL = 15      # lines of a pre-check's output shown


def helper_env(beacon_home, base=None):
    """The helper's environment (and so that of a verify command beacon runs inside it, `plan propose`): ours
    (or `base`) with PYTHONPATH = beacon_home."""
    env = dict(os.environ if base is None else base)
    env["PYTHONPATH"] = beacon_home
    return env


def run_check(cmd, cwd, timeout, env=None):
    """Run a verify command once the way beacon runs it (beacon/shellrun.py: `/bin/sh -c CMD`, stdout and stderr
    merged, the candidate only in BEACON_CANDIDATE: empty here, there is no candidate yet), in `cwd`, with `env`
    (the environment beacon's verify will get; ours by default), in its own session with a kill tag; on timeout its whole process
    group and tree are killed and reaped (`_kill_group`) and the output written so far is kept (beacon: "its output so far").
    -> {"exit": int or None, "timed_out": bool, "tail": last CHECK_TAIL lines, "seconds": float}."""
    env = dict(os.environ if env is None else env, BEACON_CANDIDATE="")
    t0 = time.monotonic()
    p = _popen_tagged(cmd, env, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        out, _ = p.communicate(timeout=timeout)
        code, timed_out = p.returncode, False
    except subprocess.TimeoutExpired as e:
        out = _kill_group(p)[0]
        if out is None:              # not readable after the kill (a process outside the group holds the pipe)
            out = e.output.decode("utf-8", "replace") if isinstance(e.output, bytes) else (e.output or "")
        code, timed_out = None, True
    except BaseException:            # Ctrl-C: never leave the verify's group running
        _kill_group(p)
        raise
    tail = "\n".join((out or "").rstrip().splitlines()[-CHECK_TAIL:])
    return {"exit": code, "timed_out": timed_out, "tail": tail, "seconds": time.monotonic() - t0}


def _run(beacon_python, beacon_home, run, op, args, timeout, vt=None, task=None):
    env = helper_env(beacon_home)
    payload = json.dumps(dict(args, op=op, run=run))
    try:
        # its own session, so its own process group, and a kill tag: a timeout kills everything it started
        p = _popen_tagged([beacon_python, "-c", HELPER, payload], env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=run)
    except (OSError, subprocess.SubprocessError) as e:
        raise LedgerOpError(f"ledger op '{op}' could not start beacon's python {beacon_python!r}: {e}. Check "
                            f"beacon_python / beacon_home (`ccbridge config`, `ccbridge doctor`).")
    try:
        stdout, stderr = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(p)
        raise LedgerOpError(timeout_message(op, args, timeout, vt, task))
    except BaseException:            # Ctrl-C or anything else: never leave the helper's group running
        _kill_group(p)
        raise
    line = (stdout.strip().splitlines() or [""])[-1]
    try:
        res = json.loads(line)
    except ValueError:
        out = (stderr or stdout).strip()[-800:] or "no output"
        raise LedgerOpError(f"ledger op '{op}': beacon's helper failed (exit {p.returncode}): {out}. The write may "
                            f"or may not have been made: look at the ledger (`ccbridge board`, the graph) and run "
                            f"`ccbridge doctor` before retrying.")
    if not res.get("ok"):
        raise LedgerOpError(res.get("error") or "refused")
    return res.get("result")


def call(beacon_python, beacon_home, run, op, timeout=None, task=None, **args):
    """Run one ledger op as `orchestrator`. timeout: seconds; by default derived from the op (op_timeout).
    task: the ccbridge task id, named in a timeout's advice."""
    if not run or not os.path.exists(os.path.join(run, "ledger.db")):
        raise LedgerOpError(f"no beacon run at {run}")
    vt = None
    if timeout is None:
        timeout, vt = op_timeout(beacon_python, beacon_home, run, op)
    return _run(beacon_python, beacon_home, run, op, args, timeout, vt, task)


def state(beacon_python, beacon_home, run):
    return call(beacon_python, beacon_home, run, "state")


# --- the graph in a browser ------------------------------------------------------------------------
# Claude in Chrome does not open file:// pages, so the runs directory is served on localhost only.
def server_url(cfg):
    return f"http://127.0.0.1:{int(cfg['graph_port'])}"


def _probe(url):
    """-> (None when nothing answers at `url`, True for ccbridge's graph server (its mark header), False for another
    program or an older ccbridge's plain `http.server` (no Host check); the `X-Ccbridge-Code` header or None)."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            h = r.headers
    except urllib.error.HTTPError as e:
        h = e.headers
    except Exception:  # noqa: BLE001
        return None, None
    return h.get("X-Ccbridge-Graph") == "1", h.get("X-Ccbridge-Code")


def _answers(url):
    return _probe(url)[0]


def _old_server(pidfile, port):
    """The pid in graph-server.pid when it is an older ccbridge's `-m http.server PORT` (to replace), else None."""
    from .graphserver import pid_command
    pid, cmd = pid_command(pidfile)
    return pid if pid and "-m http.server" in cmd and f" {port} " in f" {cmd} " else None


def _own_server(pidfile, port):
    from .graphserver import own_server
    return own_server(pidfile, port)


def ensure_server(cfg):
    """Serve beacon_runs on 127.0.0.1:graph_port (`ccbridge.graphserver`: 403 to a foreign Host header; started
    detached once). Replaced: ccbridge's own server (graph-server.pid names it and its mark header answers) running
    code other than this checkout's (`X-Ccbridge-Code` != `graphserver.fingerprint()`, none from a server older than
    the header) when this is the main ccbridge checkout (`graphserver.main_checkout`: never a task worktree or a
    copy), and an older ccbridge's plain http.server; another program on the port is left alone. Under
    `graph-server.lock`, so two callers never both start or stop one. -> (base url, what happened)."""
    from . import config, jobs
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with jobs.locked(config.home() / "graph-server.lock"):
        return _ensure_server(cfg)


def _stop_stale(pid, url):
    """SIGTERM ccbridge's graph server `pid`, wait until the port lets go. -> None, or why nothing is started."""
    import signal
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:          # gone meanwhile, or not ours to signal
        return f"pid {pid} could not be stopped: {e}"
    for _ in range(30):
        if _answers(url + "/") is None:
            return None
        time.sleep(0.1)
    return None if _answers(url + "/") is None else f"pid {pid} did not stop"


def _ensure_server(cfg):
    import sys
    from . import config, graphserver
    root = config.expand(cfg["beacon_runs"])
    os.makedirs(root, exist_ok=True)
    url, port = server_url(cfg), int(cfg["graph_port"])
    pidfile = config.home() / "graph-server.pid"
    ours, code = _probe(url + "/")
    if ours and code == graphserver.fingerprint():
        return url, "already running"
    replaced = ""
    if ours:
        if not graphserver.main_checkout(cfg):
            return url, (f"port {port}: ccbridge's graph server runs other code; only the main ccbridge checkout "
                         f"replaces it, not {config.repo_root()}: left alone")
        old = _own_server(pidfile, port)
        if old is None:
            return url, (f"port {port}: a ccbridge graph server runs other code, but graph-server.pid does not name "
                         "it: left alone (stop it, then run `ccbridge graph` again)")
        why = _stop_stale(old, url)
        if why:
            return url, f"port {port}: the graph server running other code: {why}: not started"
        replaced = f"replaced the graph server running other code (pid {old}); "
    elif ours is False:
        old = _old_server(pidfile, port)
        if old is None:
            return url, f"port {port} is taken by another program (not ccbridge's graph server): not started"
        why = _stop_stale(old, url)
        if why:
            return url, f"port {port} is taken ({why}): not started"
        replaced = f"replaced the old server without a Host check (pid {old}); "
    log = open(config.home() / "graph-server.log", "ab")
    env = dict(os.environ, PYTHONPATH=str(config.repo_root()))
    p = subprocess.Popen([sys.executable, "-m", "ccbridge.graphserver", str(port), root],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                         start_new_session=True, close_fds=True, cwd=str(config.repo_root()))
    log.close()
    pidfile.write_text(f"{p.pid}\n")
    for _ in range(30):
        if _answers(url + "/"):
            return url, replaced + "started"
        time.sleep(0.1)
    return url, replaced + "started (not answering yet)"


def graph_url(cfg, run):
    """The browser URL of <run>/graph.html: through the local server when the run is under beacon_runs."""
    import urllib.parse
    from . import config
    root = os.path.realpath(config.expand(cfg["beacon_runs"]))
    rel = os.path.relpath(os.path.realpath(run), root)
    if rel.startswith(".."):
        return "file://" + os.path.join(run, "graph.html")
    return f"{server_url(cfg)}/{urllib.parse.quote(rel)}/graph.html"
