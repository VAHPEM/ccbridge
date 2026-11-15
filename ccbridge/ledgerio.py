# -*- coding: utf-8 -*-
"""The orchestrator's channel into a beacon run's ledger.

Runs a short script with beacon's own python (beacon_python + PYTHONPATH=beacon_home), so ccbridge
stays stdlib-only and uses beacon's rules unchanged. Every write is made as actor `orchestrator`
(beacon's HUMAN_ACTORS): allowed what the human may do, recorded under its own name.
"""
import json
import os
import subprocess

HELPER = r'''
import json, sys
from beacon.ledger import Ledger, LedgerError
a = json.loads(sys.argv[1])
L = Ledger.open(a["run"])
rows = lambda rs: [dict(r) for r in rs]
try:
    op = a["op"]
    if op == "state":
        probs = rows(L.problems())
        out = {"questions": rows(L.questions("open")), "problems": probs,
               "pending": [p for p in probs if p["status"] == "pending_verification"],
               "proposed": [p for p in probs if p["status"] == "proposed"],
               "integrity": list(L.verify_integrity())}
    elif op == "answer":
        out = L.answer(int(a["qid"]), a["text"], actor="orchestrator")
    elif op == "verify":
        out = L.verify(a["problem"], bool(a["accept"]), a["note"], actor="orchestrator")
    elif op == "accept_problem":
        out = L.accept_problem(a["problem"], accept=bool(a["accept"]), note=a.get("note") or "", actor="orchestrator")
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
    if op not in ("state",):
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


def call(beacon_python, beacon_home, run, op, **args):
    if not run or not os.path.exists(os.path.join(run, "ledger.db")):
        raise LedgerOpError(f"no beacon run at {run}")
    env = dict(os.environ)
    env["PYTHONPATH"] = beacon_home
    payload = json.dumps(dict(args, op=op, run=run))
    try:
        p = subprocess.run([beacon_python, "-c", HELPER, payload], capture_output=True, text=True,
                           timeout=90, env=env, cwd=run)
    except (OSError, subprocess.SubprocessError) as e:
        raise LedgerOpError(f"could not run beacon's python: {e}")
    line = (p.stdout.strip().splitlines() or [""])[-1]
    try:
        res = json.loads(line)
    except ValueError:
        raise LedgerOpError(f"beacon helper failed (exit {p.returncode}): {(p.stderr or p.stdout).strip()[-800:]}")
    if not res.get("ok"):
        raise LedgerOpError(res.get("error") or "refused")
    return res.get("result")


def state(beacon_python, beacon_home, run):
    return call(beacon_python, beacon_home, run, "state")


# --- the graph in a browser ------------------------------------------------------------------------
# Claude in Chrome does not open file:// pages, so the runs directory is served on localhost only.
def server_url(cfg):
    return f"http://127.0.0.1:{int(cfg['graph_port'])}"


def _answers(url):
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status < 500
    except Exception:  # noqa: BLE001
        return False


def ensure_server(cfg):
    """Serve beacon_runs on 127.0.0.1:graph_port (started detached once). -> (base url, what happened)."""
    import sys
    from . import config
    root = config.expand(cfg["beacon_runs"])
    os.makedirs(root, exist_ok=True)
    url = server_url(cfg)
    if _answers(url + "/"):
        return url, "already running"
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    log = open(config.home() / "graph-server.log", "ab")
    p = subprocess.Popen([sys.executable, "-m", "http.server", str(int(cfg["graph_port"])), "--bind", "127.0.0.1",
                          "--directory", root], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, close_fds=True, cwd=root)
    log.close()
    (config.home() / "graph-server.pid").write_text(f"{p.pid}\n")
    import time
    for _ in range(30):
        if _answers(url + "/"):
            return url, "started"
        time.sleep(0.1)
    return url, "started (not answering yet)"


def graph_url(cfg, run):
    """The browser URL of <run>/graph.html: through the local server when the run is under beacon_runs."""
    import urllib.parse
    from . import config
    root = os.path.realpath(config.expand(cfg["beacon_runs"]))
    rel = os.path.relpath(os.path.realpath(run), root)
    if rel.startswith(".."):
        return "file://" + os.path.join(run, "graph.html")
    return f"{server_url(cfg)}/{urllib.parse.quote(rel)}/graph.html"
