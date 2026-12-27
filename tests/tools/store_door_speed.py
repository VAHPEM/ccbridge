#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Measures a command's way to the store through the door (`store_door`) against one that opens its own connection (docs/design/STORE.md 3.2).

    python3 tests/tools/store_door_speed.py [--rounds N]

Core and callers are processes of their own, on the suite's cluster and a temporary home. Direct and door take turns, so the machine's load
meets both. A line per question: the median and the fastest of N, in ms.
first: a new process's first read, connection or line included. read / change: one more on a line that is open. command: `ccbridge task list` whole."""
import argparse
import json
import os
import pathlib
import statistics
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT), str(HERE.parent)]

CHILD = """
import json, sys, time
from ccbridge import cli, orch_base, orch_ident, store, store_kv, store_tasks
orch_base.refuse_inside_worker = lambda: None
store.enabled(); t = time.perf_counter
def ms(fn, n=1):
    a = t()
    for _ in range(n): fn()
    return (t() - a) * 1000 / n
out = {"first": ms(lambda: store_kv.read("ve/x"))}
out["read"] = ms(lambda: store_kv.read("ve/x"), 50)
store_kv.change("ve/x", lambda d: {"n": 0})
out["change"] = ms(lambda: store_kv.change("ve/x", lambda d: {"n": d["n"] + 1}), 50)
print(json.dumps(out))
"""
CORE = """
import sys, threading
from ccbridge import store_door, store_door_switch, store_door_worker
store_door_worker_real = store_door_worker.check
def check(pid, person):                     # the look is made and paid for; this tool may run below a job, whose answer is no
    try: store_door_worker_real(pid, person)
    except store_door_worker.Refused: pass
store_door_worker.check = check
store_door_switch.core()
d = store_door.Door(); print("up", flush=True); sys.stdin.read(); d.close()
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=15)
    n = ap.parse_args().rounds
    import store_cluster
    with tempfile.TemporaryDirectory(prefix="ccb-speed-") as d:
        home = pathlib.Path(d) / "h"
        home.mkdir(mode=0o700)
        os.environ["CCBRIDGE_HOME"] = str(home)
        db = store_cluster.Database(home)
        from ccbridge import store
        client = str(pathlib.Path(store.client().__file__).parent.parent)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "BEACON"))}
        env["PYTHONPATH"] = os.pathsep.join([str(ROOT), client])
        (home / "config.json").write_text('{"store": "on"}')
        other = pathlib.Path(d) / "door-on.json"
        other.write_text('{"store": "on", "door": "on"}')
        off = pathlib.Path(d) / "door-off.json"
        off.write_text('{"store": "on"}')
        core = subprocess.Popen([sys.executable, "-c", CORE], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            assert core.stdout.readline().strip() == "up"
            homes = {"direct": off, "door": other}
            got = {w: {} for w in homes}
            for i in range(n + 1):
                for way in (homes if i % 2 else reversed(homes)):
                    tmp = home / "config.json.new"
                    tmp.write_text(homes[way].read_text())
                    os.replace(tmp, home / "config.json")
                    said = json.loads(subprocess.run([sys.executable, "-c", CHILD], env=env, stdout=subprocess.PIPE, check=True, text=True).stdout)
                    a = time.perf_counter()
                    subprocess.run([sys.executable, "-m", "ccbridge", "task", "list"], env=env, check=True, capture_output=True)
                    said["command"] = (time.perf_counter() - a) * 1000
                    if i:                                   # the first turn warms the caches
                        for k, v in said.items():
                            got[way].setdefault(k, []).append(v)
        finally:
            core.stdin.close()
            core.wait(30)
            db.drop()
    print(f"{n} rounds, ms: median (fastest); load {os.getloadavg()[0]:.0f} on {os.cpu_count()} threads")
    for k in ("first", "read", "change", "command"):
        print(f"{k:8}" + "".join(f"  {w} {statistics.median(got[w][k]):7.2f} ({min(got[w][k]):6.2f})" for w in got))


if __name__ == "__main__":
    main()
