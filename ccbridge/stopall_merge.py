# -*- coding: utf-8 -*-
"""Stop all and the merge queue while the store does not answer (docs/design/STORE.md 5, step 6b): its rows say which batch runs, and cannot
be read. What runs is found from files of this home alone: a runner holds `mergeq/<repo>/runner.lock` for its whole life and, with the store
on, has written its pid and start time into it (`mergeq_store.sign`; `runner.pid` will not do: a second start overwrites it, and ends).

`end` stops the runner's whole process tree: it is frozen first (SIGSTOP), so it never sees the red suite that its killing makes; a step of its
own under way (git, in its process group) is let through to its end; then its suite, verify commands and helpers, each a group of its own, are
frozen too, until nobody new appears, and killed, and the runner. The board server it may have started lives on. The batch's row stays open:
the next runner puts the batch back at the front, as after a crash, and no task is called failed. Standard library only."""
import json
import os
import signal
import subprocess
import time

from . import brake_people, config, jobs, mergeq, mergeq_outside, proctree, stopall_items, store, suite_scope

WAIT_S = 20.0               # for a step of the runner's own
BOARD = tuple(f" -m {m} " for m in proctree.SERVERS.values())       # the board and the terminal server


def runner(name, lock="runner.lock"):
    """{"pid", "start"} of the process that is the queue's runner now, None without one. RuntimeError: there is one, and which is not known."""
    for _ in range(10):                     # it signs the lock right after it took it
        if mergeq.runner_free(name, lock):
            return None
        try:
            r = json.loads((mergeq.qdir(name) / lock).read_text(encoding="utf-8"))
            if _same(r):
                return {"pid": int(r["pid"]), "start": r["start"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.2)
    raise RuntimeError(f"merge queue {name} has a runner, but its {lock} does not say which process: not stopped")


def _same(r):
    return bool(r["start"]) and jobs.proc_start(int(r["pid"])) == r["start"]


def stored():
    """The running batches as the queues' state says it, files or rows; with rows only this person's (`stopall_items.mine`)."""
    out = []
    for name, st in mergeq.states(everyones=True):
        r = st.get("running")
        if r and not (r.get("ff") or r.get("about")):       # fast-forwarded: main moved already, its recovery finishes it
            es = r.get("entries") or [{}]
            if stopall_items.mine("merge", {"tasks": [e.get("task") for e in es if e.get("task")]}):
                out.append({"repo": es[0].get("repo"), "batch": r.get("id"), "name": name})
        for x in mergeq_outside.live(name, st):
            if stopall_items.mine("merge", {"tasks": x.pop("tasks")}):
                out.append(x)
    return out


def live(look):
    """`look()`; when the store does not answer, the queues with a runner, or with tests that a killed one left in their scope. Their
    `batch` is not known (None), of `repo` only the folder's name."""
    try:
        return look()
    except store.StoreError:
        out = []
    for p in sorted((config.home() / "mergeq").glob("*/*.lock")):
        if p.name not in ("runner.lock", mergeq_outside.LOCK):
            continue
        try:
            r = runner(p.parent.name, p.name)
            if r and brake_people.others_batch(p.parent.name, r["pid"], brake_people.NAME if p.name == "runner.lock" else mergeq_outside.WHOSE):
                continue
            if r is None and not suite_scope.still(_wt(p.parent.name, p.name == mergeq_outside.LOCK)):
                continue
        except ValueError:                  # no queue's folder
            continue
        except RuntimeError:                # listed: `end` says why it cannot stop it
            pass
        out.append({"repo": p.parent.name, "batch": mergeq_outside.BATCH if p.name == mergeq_outside.LOCK else None, "name": p.parent.name})
    return out


def stop(x, usual):
    """`usual(x)` for a batch the store named; `end(x)` for a runner found without it, or when it went away since."""
    if x["batch"] == mergeq_outside.BATCH:  # nothing of a merge: its whole tree is killed, the tests run again after Restart all
        end(x)
        mergeq_outside.stopped(x["name"])
        return x
    if x["batch"] is not None:
        try:
            return usual(x)
        except store.StoreError:
            pass
    return end(x)


def _table():
    """{pid: (ppid, pgid, stat)} of every process."""
    out = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid=,pgid=,stat="], capture_output=True, text=True, timeout=5,
                         env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}).stdout
    return {int(a): (int(b), int(c), d) for a, b, c, d in (f for f in map(str.split, out.splitlines()) if len(f) == 4)}


def _tree(table, tops):
    """The descendants of `tops` in a table whose rows begin with the parent's pid."""
    kids, found, todo = {}, set(), list(tops)
    for p, row in table.items():
        kids.setdefault(row[0], []).append(p)
    while todo:
        new = [p for p in kids.get(todo.pop(), ()) if p not in found and p not in tops]
        found.update(new)
        todo += new
    return found


def _kill_below(pid):
    """Kill all that runs below the frozen runner `pid`, but the board server and what is below that. The suite goes on starting processes, also
    in sessions of their own: everything is frozen, look after look, until a look finds nobody new (`proctree.freeze`), and killed then.
    RuntimeError when `ps` failed: nothing was killed, all of it goes on."""
    seen, last = {}, []

    def look():
        last[:] = [proctree._ps(proctree.PS_NOENV)]
        return last[0]

    def find(table):
        table = {p: row for p, row in table.items() if not any(b in f" {row[3]} " for b in BOARD)}
        old = {p for p, start in seen.items() if p in table and table[p][2] == start}    # also one whose parent has ended since
        found = old | _tree(table, {pid, *old})
        groups = {p for p in found if table[p][1] == p}
        found |= {p for p, row in table.items() if row[1] in groups}        # left in a group of the suite by a parent that has ended
        seen.update((p, table[p][2]) for p in found)
        return found
    proctree.kill_found(find, look)
    if last[0] is None:
        raise RuntimeError("the processes of its suite could not be listed (ps failed): not stopped; try again")


def _send(pid, sig):
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _wt(name, outside):
    return mergeq.qdir(name) / ("outside" if outside else "") / "wt"


def end(x):
    """Stop the runner of the queue `x["name"]` and all it runs. -> x. RuntimeError when it cannot be told, or is still in a step."""
    outside = x["batch"] == mergeq_outside.BATCH
    r, wt = runner(x["name"], mergeq_outside.LOCK if outside else "runner.lock"), _wt(x["name"], outside)
    if r is None:                           # it ended by itself, or was killed; an open batch waits for the next one
        suite_scope.end_left(wt)            # a scope does not end with its starter
        return x
    pid, until = r["pid"], time.monotonic() + WAIT_S
    done = False
    try:
        while True:
            if not _same(r):                # looked at before each signal: never a stranger with its pid
                done = True
                suite_scope.end_left(wt)
                return x
            _send(pid, signal.SIGSTOP)
            table = _table()
            own = [p for p in _tree(table, {pid}) if table[p][1] == table[pid][1] and not table[p][2].startswith("Z")] if pid in table else []
            if pid in table and table[pid][2].startswith("T") and not own:
                break
            _send(pid, signal.SIGCONT)      # git moves main, or a commit is made: to its end
            if time.monotonic() > until:
                raise RuntimeError("its runner is still in a step (prepare / merge): not stopped; try again")
            time.sleep(0.2)
        _kill_below(pid)
        _send(pid, signal.SIGKILL)
        done = True
        suite_scope.end_left(wt)
    finally:
        if not done and _same(r):
            _send(pid, signal.SIGCONT)
    while time.monotonic() < until and jobs.pid_alive(pid, fresh=True) and _same(r):
        time.sleep(0.05)
    return x
