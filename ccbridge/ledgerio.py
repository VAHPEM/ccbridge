# -*- coding: utf-8 -*-
"""The orchestrator's channel into a beacon run's ledger.

Runs a short script with beacon's own python (beacon_python + PYTHONPATH=beacon_home), so ccbridge
stays stdlib-only and uses beacon's rules unchanged. Every write is made as actor `orchestrator`
(beacon's HUMAN_ACTORS): allowed what the human may do, recorded under its own name.
"""
import contextlib
import json
import os
import subprocess
import time

from . import box, config, demo_room, proctree, rustpath, termlaunch, testenv_broker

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
               "pending": [dict(p, pending_ts=last_change_ts(L, [p])) for p in probs
                           if p["status"] == "pending_verification"],      # pending_ts: when it was proposed
               "verify_timeout": dict(L.config()).get("verify_timeout"),
               "proposed": [p for p in probs if p["status"] == "proposed"],
               "integrity": list(L.verify_integrity()), "last_change_ts": last_change_ts(L, probs)}
    elif op == "evidence_of":    # {problem: its and its nodes' evidence: how many, the last ones}
        out = {}
        for pid in a["problems"]:
            got = {e["id"]: e for n in L.subtree_ids(pid) for e in rows(L.evidence(n))}
            out[pid] = {"all": len(got), "last": [got[i] for i in sorted(got)[-int(a["last"]):]]}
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
    else:
        raise LedgerError("unknown op " + str(op))
    graph = None
    if op not in ("state", "config", "set_config", "evidence_of"):
        try:  # keep <run>/graph.json current after the orchestrator's write: the run board reads it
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


def _popen_tagged(args, env, inside=None, **kw):
    """Popen in its own session with a fresh kill tag in its environment (inherited by its descendants: how
    `_kill_group` finds one re-parented to pid 1). `inside`: the box it starts in (`box.Box`; None: none)."""
    tag = proctree.new_tag()
    kw.update(env=proctree.tagged_env(env, tag), start_new_session=True)
    p = box.popen(inside, args, **kw) if inside else subprocess.Popen(args, **kw)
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
PANE_VARS = ("CCBRIDGE_TERM_TOKEN", "CCBRIDGE_TERM_PANE", "CCBRIDGE_TERM_HOST_TAG", "CCBRIDGE_TERM_DIR")   # a pane's: never a verify's


def helper_env(beacon_home, base=None):
    """The helper's environment (and so that of a verify command beacon runs inside it, `plan propose`): ours
    (or `base`) with PYTHONPATH = beacon_home, without a Terminal pane's variables (`PANE_VARS`), the markers of a
    Claude Code session we run in (`termlaunch.SESSION_MARKERS`) or any API key (`API_KEYS`), as `runner.child_env`."""
    drop = PANE_VARS + termlaunch.SESSION_MARKERS + termlaunch.API_KEYS
    env = {k: v for k, v in termlaunch.no_screen(os.environ if base is None else base).items() if k not in drop}
    env["PYTHONPATH"] = beacon_home
    return rustpath.add(env)


def run_check(cmd, cwd, timeout, env=None, tree=None, run=None):
    """Run a verify command once the way beacon runs it (beacon/shellrun.py: `/bin/sh -c CMD`, stdout and stderr
    merged, the candidate only in BEACON_CANDIDATE: empty here, there is no candidate yet), in `cwd`, with `env`
    (the environment beacon's verify will get; ours by default), in its own session with a kill tag; on timeout its whole process
    group and tree are killed and reaped (`_kill_group`) and the output written so far is kept (beacon: "its output so far").
    With the box on it runs in one that writes only `tree` (default: `cwd`); no box: BoxError (an OSError), nothing ran.
    `ccbridge test` works in it: its broker, for `tree` (`run`: the beacon run it belongs to), is up before the clock starts.
    -> {"exit": int or None, "timed_out": bool, "tail": last CHECK_TAIL lines, "seconds": float}."""
    with testenv_broker.beside(config.load(), tree or cwd, run) as broker, demo_room.held() as room:
        return _check(cmd, cwd, timeout, env, tree, broker, room)


def _check(cmd, cwd, timeout, env, tree, broker, room):
    env = {k: v for k, v in (os.environ if env is None else env).items() if k not in PANE_VARS}
    env["BEACON_CANDIDATE"], env[demo_room.ENV] = "", room
    cfg = config.load()
    inside = box.checked(cfg, tree or cwd, cwd, room) if box.on(cfg) else None
    testenv_broker.give(broker, env, inside)
    t0 = time.monotonic()
    p = _popen_tagged(["/bin/sh", "-c", cmd] if inside else cmd, env, inside, shell=not inside, cwd=cwd,
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                      errors="replace")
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
    cfg = config.load() if op in VERIFY_OPS else None
    tree = box.run_tree(run) if cfg and cfg.get("test_env") else ""
    with testenv_broker.beside(cfg, tree, run) as broker, demo_room.held() if cfg else contextlib.nullcontext("") as room:
        return _helper(beacon_python, beacon_home, run, op, args, timeout, vt, task, cfg, broker, room)       # broker: `ccbridge test`


def _helper(beacon_python, beacon_home, run, op, args, timeout, vt, task, cfg, broker, room):
    env = helper_env(beacon_home)
    if room:
        env[demo_room.ENV] = room
    payload = json.dumps(dict(args, op=op, run=run))
    try:
        # its own session, so its own process group, and a kill tag: a timeout kills everything it started. An op that runs
        # a verify command runs what a worker wrote: with the box on the whole helper goes in one
        inside = box.helper(cfg, box.run_tree(run), run, room) if cfg and box.on(cfg) else None
        testenv_broker.give(broker, env, inside)
        p = _popen_tagged([beacon_python, "-c", HELPER, payload], env, inside, stdin=subprocess.DEVNULL,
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


# --- the run board ----------------------------------------------------------------------------------------------
# Its start lives in `boardserver`, re-exported here (callers and tests use `ledgerio.ensure_server`).
from .boardserver import ensure_server  # noqa: E402,F401
