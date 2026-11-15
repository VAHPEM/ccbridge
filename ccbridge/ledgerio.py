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
               "integrity": list(L.verify_integrity())}
    elif op == "answer":
        out = L.answer(int(a["qid"]), a["text"], actor="orchestrator")
    elif op == "verify":
        out = L.verify(a["problem"], bool(a["accept"]), a["note"], actor="orchestrator")
    elif op == "pick":
        out = L.pick(a["node"], actor="orchestrator")
    elif op == "reopen":
        out = L.reopen(a["node"], a.get("note") or "", actor="orchestrator")
    elif op == "add":
        out = L.add_node(a["parent"], a["title"], rationale=a.get("rationale") or "",
                         kind=a.get("kind") or None, actor="orchestrator")
    else:
        raise LedgerError("unknown op " + str(op))
    print(json.dumps({"ok": True, "result": out}, default=str))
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
