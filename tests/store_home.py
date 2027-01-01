# -*- coding: utf-8 -*-
"""A made-up home in the old layout: at least one file of each kind the import takes in, some that stay, some that a row replaces. Written as plain
files, so that the tests of `store_import` do not ask the code under test for its own input."""
import json
import os

TOKEN = "sk-ant-MADEUP-0123456789"            # a secret as it could stand in an environment or an argument
AT, TS = "2026-12-01T10:00:00+07:00", 1796094000.25
OLD = "2026-11-02T08:30:00.123456+07:00"
P, T, R, Q = "t1201-090000-plan", "t1201-100000-alpha", "t1201-110000-review", "t1202-100000-waits"
# what is known of the tests outside the box: one file still to run, one red
OUTSIDE = {"seen": "c1", "skips": [3], "listed": ["tests/test_a.py", "tests/test_b.py"], "red": {"tests/test_a.py::test_x": "b1"}, "owed": [], "all_ts": TS,
           "want": {"repo": "/x", "branch": "main", "head": "c1", "batch": "b1", "files": ["tests/test_b.py"], "all": False, "tasks": [T], "tries": 1}}


def readable_watches(look):
    """`store_quiet._watches` without the machine's real watches that this process may not look into (in the box: all of them). The import counts such a one,
    for it cannot tell its home; no test may depend on who works on the machine. A watch that a test started can be read. One that ended between the
    list and this look is taken out as well."""
    def closed(pid):
        try:
            with open(f"/proc/{pid}/environ", "rb"):
                return False
        except OSError:
            return True
    if not os.path.isdir("/proc/self"):         # no /proc: nothing to ask
        return look
    return lambda: [pid for pid in look() if not closed(pid)]


def put(home, path, value, mode=0o600):
    p = os.path.join(str(home), path)
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as fh:
        if isinstance(value, str):
            fh.write(value)
        else:
            json.dump(value, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    os.chmod(p, mode)
    return p


def jl(*docs):
    return "".join((d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)) + "\n" for d in docs)


def repo(folder, name, origin=None):
    d = folder / name
    (d / ".git").mkdir(parents=True)
    (d / ".git" / "config").write_text("[core]\n\tbare = false\n" + (f'[remote "origin"]\n\turl = {origin}\n' if origin else ""))
    return str(d)


def task(home, tid, title, folder, status="done", **more):
    d = dict({"id": tid, "title": title, "status": status, "repo": folder, "created": AT, "updated": AT, "jobs": []}, **more)
    put(home, f"tasks/{tid}/task.json", d)
    return d


def job(home, jid, status="ok", **more):
    d = dict({"id": jid, "kind": "task", "title": "a job", "status": status, "cwd": f"/nowhere/{jid}", "created": AT, "created_ts": TS, "started_ts": TS + 1,
              "ended_ts": TS + 60.5, "holds": [], "cost_usd": 0.125}, **more)
    put(home, f"jobs/{jid}/meta.json", d)
    return d


def small(home, folder):
    """The least that has a task, a job and a log. -> the repository"""
    r = repo(folder, "one")
    task(home, T, "Alpha", r)
    put(home, f"tasks/{T}/spec.md", "# Alpha\n")
    job(home, "j1201-100001-alpha", task=T)
    put(home, "config.json", {})
    return r


def whole(home, folder):
    """Every kind. -> {"a", "b": two repositories}"""
    from ccbridge import repoid_rows
    a, b = repo(folder, "alpha", "https://example.org/x/alpha.git"), repo(folder, "beta")
    ka, kb = repoid_rows.path_hash(a), repoid_rows.path_hash(b)
    me = repoid_rows.machine()
    put(home, "config.json", {})
    put(home, "repos.json", {"repos": {ka: {"clones": [{"machine": me, "path": a}], "origin": "example.org/x/alpha", "queue": "alpha"}}})
    _tasks(home, a, b)
    _jobs(home)
    _logs(home, a, b, ka, kb)
    _documents(home)
    _eureka(home, a, b)
    res = {"task": T, "result": "merged", "ts": TS}
    put(home, "mergeq/alpha/state.json", {"repo": a, "queue": [{"task": Q, "enqueued_ts": TS}, {"task": T, "enqueued_ts": TS - 5}], "running": None, "flakes": 2, "seq": 3, "outside": OUTSIDE,
                                          "results": [dict(res, seq=1, batch="b1"), dict(res, seq=2, batch="b1"), dict(res, seq=3)]})
    put(home, "mergeq/alpha/events.log", f"{AT} batch b1 begins\nno time here\n{OLD}  two  blanks\n")
    put(home, "mergeq/alpha/suite.json", {"pid": 1})
    put(home, "mergeq/alpha/runs/b1/out.txt", "x")
    put(home, "term/pane1/env.txt", TOKEN)
    put(home, "worktrees/w/any.py", "x = 1\n")
    return {"a": a, "b": b}


def _tasks(home, a, b):
    task(home, P, "The plan", a, "planned", mode="plan", owner="research", priority="high")
    task(home, T, "Alpha «ü» \U0001f600", a, plan=P, jobs=["j1"], finished=AT, reviews={R: {"findings": {"F1": "fixed: yes", "F2": "P3"}}}, big=2 ** 60, half=0.1)
    task(home, R, "Review", a, review_of=T)
    task(home, Q, "Waits", b, "needs_ve", plan="t0101-000000-gone", needs_ve={"question": "Which one?\nTell me", "since": AT})
    os.makedirs(os.path.join(str(home), "tasks", "t0000-empty"))
    put(home, f"tasks/{T}/spec.md", "# Spec\r\nwith a CR and no end")
    put(home, f"tasks/{T}/checklist.md", "")
    put(home, f"tasks/{T}/review_need.json", {"lines": 12, "why": ["a", None]})
    put(home, f"tasks/{T}/decisions.md", f"# Decisions\n\n## {AT} orchestrator\nyes\n\n## {OLD} ve\nno\n## not a time\n")
    put(home, f"tasks/{T}/progress.md", "")
    put(home, f"tasks/{P}/decisions.json", {"v": 1, "steps": {"s2": {"kind": "ve", "req": None, "reason": "why", "by": "ve", "at": AT}, "s1": {
        "kind": "eureka", "req": "REQ-1", "reason": "", "by": "app:x", "at": OLD, "why": "x"}}})
    put(home, f"tasks/{Q}/decisions.json", {"v": 1, "steps": {}})
    put(home, f"tasks/{T}/task.lock", "")
    put(home, f"tasks/{T}/handoff-1.sh", "echo\n")
    put(home, f"tasks/{T}/reviews/{R}/findings.json", {"findings": [{"id": "F1", "severity": "high", "title": "one"}, {"id": "F2", "severity": "low", "title": "two"}]})


def _jobs(home):
    """Ended; one whose runner died; one without a state; one with an environment; a pid without its job."""
    job(home, "j1", task=T, holds=["vm"], env={"KEY": TOKEN})
    put(home, "jobs/j1/result.json", {"result": "ok", "usage": {"tokens": 5}})
    put(home, "jobs/j1/child.pid", "123\n")
    put(home, "jobs/j1/stop.requested", AT + "\n")
    put(home, "jobs/j1/stream.jsonl", TOKEN + "\n")
    put(home, "jobs/j1/meta.lock", "")
    put(home, "jobs/j1/my notes.txt", "a file of any name")
    job(home, "j2", "running", task="t0101-000000-gone", cwd="/nowhere/j1", ended_ts=None)
    d = job(home, "j3")
    del d["status"]
    put(home, "jobs/j3/meta.json", d)
    put(home, "jobs/j4/child.pid", "77\n")


def _logs(home, a, b, ka, kb):
    line = {"at": AT, "repo": a, "level": "info", "source": "claude", "by": "orchestrator"}
    put(home, f"logs/{ka}/repo.json", {"repo": a, "name": "alpha"})
    put(home, f"logs/{ka}/2026-12-01.jsonl", jl(
        dict(line, msg="A stage is done", kind="milestone", about=T), dict(line, msg="old question", kind="needs-ve", about=Q), dict(line, msg="step", kind="progress"),
        "{not json", dict(line, msg="no kind " + "x" * 600), dict(line, msg="merged", source="mergeq", kind="merge"),
        dict(line, msg="of a job", by="job j1", kind="problem"), dict(line, msg="odd", kind="nobody-knows")))
    put(home, f"logs/{kb}/repo.json", {"repo": b, "name": "beta"})
    put(home, f"logs/{kb}/2026-12-01.jsonl", "")
    put(home, "logs/.rate.json", {"x": 1})
    m = {"v": 1, "from": "pane 1", "to": ["app:x"], "text": "hello\nyou", "kind": None, "re": None, "urgent": False}
    put(home, "orch/messages-20261120.jsonl", jl(dict(m, id="m1", ts=OLD), "garbage", dict(m, id="m2", ts=OLD, re="m1", ve_relay={"turn": "u1"})))
    for n in (1, 2, 10):                                        # rotated on one day: in this order
        put(home, f"orch/messages-20261120-{n}.jsonl", jl(dict(m, id=f"m2-{n}", ts=OLD, text=f"part {n}")))
    p = put(home, "orch/messages.jsonl", jl(dict(m, id="m3", ts=AT, **{"from": "research", "to": ["pane 1"]}), dict(m, id="m4", ts=AT, urgent=True)))
    with open(p, encoding="utf-8") as fh:
        first = fh.readline()
    put(home, "orch/reads.json", {"pane 1": {"ino": os.stat(p).st_ino, "off": len(first.encode())}, "app:x": {"ino": 1, "off": 0}})
    put(home, "orch/status.json", {"pane 1": {"text": "at work", "ts": AT}})
    put(home, "orch/headsup.json", {"x": 1.5})
    put(home, "orch/messages.lock", "")


def _documents(home):
    put(home, "overview/notified.json", {"seen": ["a"]})
    put(home, "overview/watch.json", {"n": 1})
    put(home, "overview/relayed.json", {"turns": ["u1"]})
    put(home, "plan-notices.json", {"p": 1})
    put(home, "watch/abc123.json", {"keys": [["a", "b"]]})
    put(home, "rulecards.json", {"v": 1, "conv": {"c1": {"at": AT, "steps": ["s"]}}})
    put(home, "names.json", {"v": 1, "items": {P: {"kind": "plan", "n": 1, "title": "The plan", "created": TS},
                                               T: {"kind": "task", "of": P, "n": 1, "nums": [{"plan": P, "n": 1}], "created": TS}}})
    put(home, "ab/first.json", {"arms": ["x"]})
    put(home, "ab/first.lock", "")
    put(home, "pause-models.json", {"m": 1})
    put(home, "stray_ack.json", {"s": [1, 2]})
    put(home, "stopall-notrec.json", {"items": [{"label": "com.x", "what": f"launchd job com.x --key {TOKEN}"}]})
    put(home, "pause.json", {"paused": False, "seq": 3, "app": None, "stopped": {}})
    put(home, "stopall.json", {"state": "running", "stopped": {"bg": [
        {"kind": "bg", "pid": 5, "start": "x", "argv": ["run", TOKEN], "env": {"KEY": TOKEN}, "cwd": "/x", "private": True}]}})


def _eureka(home, a, b):
    put(home, "eureka/ids.json", {"goal": 1, "req": 2, "idea": 1})
    put(home, "eureka/goals/G-1/goal.json", {"id": "G-1", "title": "Goal", "state": "locked", "repo": a, "created": AT, "updated": AT})
    put(home, "eureka/goals/G-1/brief.md", "# Brief\n", 0o444)
    put(home, "eureka/goals/G-1/clarifications.md", "none")
    put(home, "eureka/reqs/REQ-1/req.json", {"id": "REQ-1", "title": "Req", "state": "completed", "goal": "G-1", "repo": a, "owner": "research", "created": AT, "updated": AT})
    put(home, "eureka/reqs/REQ-2/req.json", {"id": "REQ-2", "title": "Open", "state": "input_required", "repo": b, "created": AT, "updated": AT,
                                          "input": [{"question": "How many?", "at": AT}]})
    put(home, "eureka/reqs/REQ-1/result.md", "# Result\n")
    put(home, "eureka/reqs/REQ-1/rule.json", '{"b": 1, "a":  2}\n', 0o444)
    put(home, "eureka/reqs/REQ-1/handoffs/1.md", "go on\n")
    put(home, "eureka/reqs/REQ-1/observations.jsonl", '{"a": 1}\nno end')
    put(home, "eureka/reqs/REQ-1/evidence/raw.txt", "x")
    put(home, "eureka/reqs/REQ-1/bg.json", {"run": {"state": "ended", "pid": 9, "exit": 0, "env": {"KEY": TOKEN}, "argv": ["true"]}})
    put(home, "eureka/ideas/I-1/idea.json", {"id": "I-1", "title": "Idea", "state": "parked", "repo": a, "created": AT, "updated": AT})
    put(home, "eureka/sched.json", {f"{a}#pane 7": {"since": AT}})
    put(home, "eureka_billing.json", {f"{a}|7": 1.5})
