# -*- coding: utf-8 -*-
"""Runs inside a cell (`cell.py`) and does what the scenario asks: one JSON object a line on stdin, one answer a line on stdout, each with the
`id` of its question. Questions run side by side, so that a scenario can ask for twenty starts at once. Standard library only."""
import json
import os
import signal
import subprocess
import sys
import threading

OUT = threading.Lock()


def start(q, **pipes):
    return subprocess.Popen(q["argv"], env=q["env"], cwd=q["cwd"], start_new_session=True, **pipes)


def run(q):
    """A program to its end: its exit code (None: cut at the limit) and what it wrote."""
    p = start(q, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    try:
        out, err = p.communicate(q.get("input") or "", timeout=q["limit"])
        return {"code": p.returncode, "out": out, "err": err}
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()                                # its pipes may be held by a detached child: they are not read to the end
        return {"code": None, "out": "", "err": f"no end within {q['limit']} s"}


def spawn(q):
    """A program that goes on; what it writes goes to the file `log`."""
    with open(q["log"], "ab") as log:
        p = start(q, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    threading.Thread(target=p.wait, daemon=True).start()       # no zombie: "gone" has to mean gone
    return {"pid": p.pid}


def kill(q):
    try:
        (os.killpg if q["group"] else os.kill)(q["pid"], q["sig"])
        return {"sent": True}
    except ProcessLookupError:
        return {"sent": False}


def ps(_q):
    """Every live process of the cell: pid, parent, session, start ticks, words."""
    rows = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
                f = fh.read().rpartition(")")[2].split()
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                argv = [a.decode(errors="replace") for a in fh.read().split(b"\0")[:-1]]
            try:
                exe = os.readlink(f"/proc/{pid}/exe")
            except PermissionError:             # it has a user namespace of its own: it lives all the same
                exe = ""
        except (OSError, IndexError):
            continue
        if f[0] not in "ZX":
            rows.append({"pid": int(pid), "parent": int(f[1]), "session": int(f[3]), "start": int(f[19]), "exe": exe, "argv": argv})
    return {"rows": rows}


DOES = {"run": run, "spawn": spawn, "kill": kill, "ps": ps}


def answer(q):
    try:
        a = DOES[q["do"]](q)
    except Exception as e:                      # the scenario gets it as its own error
        a = {"error": f"{type(e).__name__}: {e}"}
    with OUT:
        sys.stdout.write(json.dumps(dict(a, id=q["id"])) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    os.umask(0o022)
    print(json.dumps({"id": 0}), flush=True)
    for line in sys.stdin:
        threading.Thread(target=answer, args=(json.loads(line),), daemon=True).start()
