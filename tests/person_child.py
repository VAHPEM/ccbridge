# -*- coding: utf-8 -*-
"""One person's own process for `person_case.Two.child`: `person_child.py WHAT ARGS(json)`; prints what WHAT returns as its last line. An audit hook
notes everything it opens of the store's direct way (`OPENED`): at the door there is nothing."""
import json
import os
import sys
import time

OPENED = []


def _look(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.fsdecode(args[0])
        if p.endswith((".pass", "/server.json")):
            OPENED.append("file " + os.path.basename(p))
    elif event == "socket.connect" and "PGSQL" in str(args[1]):
        OPENED.append("PGSQL")
    elif event == "import" and args[0] == "psycopg2":
        OPENED.append("client")


def recover(boot, source="cli", at=0.0, spacing=0):
    """One pass after a restart at `boot`. A task's start is a stand-in that makes the job's row and starts nothing."""
    from ccbridge import bootinfo, config, jobs, ledgerio, orch_owner, orch_tasks
    from ccbridge import recover as rec
    orch_owner.pane_hosts = lambda: {}
    bootinfo.boot_ts = orch_owner.boot_ts = lambda: boot
    bootinfo.loop_guard = lambda cfg: (False, "normal")
    bootinfo.memory_ok = lambda cfg: (True, "ok")
    bootinfo.net_ok = lambda timeout=5: True
    rec._log = rec._notify = lambda cfg, text: None
    starts = []

    def no_ledger(cfg, t):
        raise ledgerio.LedgerOpError("no ledger in this test")

    def start(t, cfg, window=True):
        j = jobs.new_job("resumed", "beacon", cwd=t.data["workdir"], task=t.id)
        j.update(status="running", started_ts=time.time(), runner_pid=4194000)
        t.add_job(j)
        starts.append([t.id, j.id, time.time()])
        return j, [f"started job {j.id}"]
    orch_tasks.ledger_state, orch_tasks.start_task = no_ledger, start
    cfg = dict(config.load(), boot_hold_min=0, boot_start_spacing_s=spacing, notify=False, max_parallel=8)
    time.sleep(max(0.0, at - time.time()))
    return {"out": rec.run(cfg, source), "starts": starts}


def turn(gap, at=0.0, stay=0.0, until=None):
    """Asks for its turn at `at`; then lives on for `stay` s. `until`: a file that says "asked" once it has its answer."""
    from ccbridge import startturn
    time.sleep(max(0.0, at - time.time()))
    got = startturn.turn(gap)
    if until:
        with open(until, "w", encoding="utf-8") as fh:
            fh.write("asked")
    time.sleep(stay)
    return got


def job(command, cwd):
    """A job with its real, detached runner; in place of Claude Code a script that runs `command` and says the end. -> the pid of the runner"""
    from ccbridge import jobs
    said = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"})
    claude = os.path.join(cwd, "claude-stand-in")
    with open(claude, "w", encoding="utf-8") as fh:
        fh.write(f"#!/bin/sh\n{command}\necho '{said}'\n")
    os.chmod(claude, 0o700)
    j = jobs.new_job("long", "claude", cwd=cwd, claude=claude, session_id="0" * 8)
    j.p("brief.md").write_text("x", encoding="utf-8")
    return jobs.spawn_runner(j)


class NoProcesses:
    """In place of `stopall_bg.osl`: this machine's real background work is not looked at, and no signal goes to it."""
    def ps(self, env=True):
        return {}

    def launchctl(self, args):
        return (0, "", "") if list(args) == ["list"] else (None, "", "none here")

    def __getattr__(self, name):
        def none(*a, **k):
            return None
        return none


def brake(action, mode="now"):
    """Stop all, Restart all, `pause on` or `pause off` of this person, in their home."""
    from ccbridge import bootinfo, jobs, pause, pause_ollama, stopall, stopall_bg, stopall_safe
    real = jobs._wait_gone
    jobs._wait_gone = lambda pid, seconds: real(pid, min(seconds, 0.5))         # the runners here have no child whose end they wait for
    stopall_bg.osl = NoProcesses()
    pause_ollama.nudge = lambda *a, **k: None
    stopall_safe.spawn_driver = lambda: None
    bootinfo.memory_ok = lambda cfg: (True, "ok")
    stopall._log = pause._log = lambda *a, **k: None
    stopall.SPACING_S = 0.0
    got = {"stop": lambda: stopall.stop_all("test", mode=mode), "restart": lambda: stopall.restart_all("test"),
           "pause": lambda: pause.pause("test"), "go": lambda: pause.resume("test")}[action]()
    return {"answer": got, "stopall": stopall.read(), "pause": pause.read()}


def runner(name):
    """Asks for a merge runner here. -> (is this a home without the server's files, how many were started)"""
    from ccbridge import brake_people, mergeq
    started = []
    mergeq.spawn = lambda *a, **k: started.append(a) or 1
    mergeq.ensure_runner(name)
    return brake_people.elsewhere(), len(started)


def _a_persons():
    """This process stands for a person's own command, whoever runs the suite (a worker does): as the fixtures of the other store tests say it."""
    from ccbridge import orch_base, orch_ident
    orch_base.refuse_inside_worker = lambda: None
    orch_ident.worker_above = lambda host_tag=None: False


if __name__ == "__main__":
    sys.addaudithook(_look)
    _a_persons()
    said = globals()[sys.argv[1]](**json.loads(sys.argv[2]))
    print(json.dumps({"said": said, "opened": OPENED}))
