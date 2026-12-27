# -*- coding: utf-8 -*-
"""A stand-in for `systemd-run --user --scope` and for the control groups it makes, for the tests of `suite_scope` (no systemd is asked).

A process is in a "group" when it carries that group's number as its limit for message queues (RLIMIT_MSGQUEUE, which nothing here uses):
like a control group every child has it too, also in a session of its own, without a parent, or in a box. `install` lets `jobunit` read these
groups. How the stand-in answers is in the file `mode`: ok, refuse (exit 1), hang, other (it answers, and the group is not the one named)."""
import json
import os
import sys
from pathlib import Path

PROGRAM = r'''
import json, os, resource, sys, time
top = os.environ["SCOPE_STAND_IN"]
args, prog = sys.argv[1:sys.argv.index("--")], sys.argv[sys.argv.index("--") + 1:]
mode = open(top + "/mode").read().strip()
with open(top + "/calls", "a") as fh:
    fh.write(json.dumps({"pid": os.getpid(), "args": args, "mode": mode}) + "\n")
if mode == "refuse":
    sys.exit("Failed to connect to user scope bus via local transport:\nFAILED tests/none.py::test_none - No medium found")
if mode == "hang":
    time.sleep(600)
unit = next(a for a in args if a.startswith("--unit=")).split("=", 1)[1]
path = "/ccb.slice/" + unit
number = int.from_bytes(os.urandom(2), "big") * 10 + 1000
os.makedirs(top + "/groups" + path)
with open(f"{top}/numbers/{number}", "w") as fh:
    fh.write("/ccb.slice/other.scope" if mode == "other" else path)
resource.setrlimit(resource.RLIMIT_MSGQUEUE, (number, resource.getrlimit(resource.RLIMIT_MSGQUEUE)[1]))
os.environ["INVOCATION_ID"] = "made-up"         # as systemd-run does
os.execvp(prog[0], prog)
'''


def make(top):
    """The stand-in's folder. -> its environment"""
    top = Path(top)
    for d in ("groups", "numbers"):
        (top / d).mkdir(parents=True)
    prog = top / "systemd-run"
    prog.write_text(f"#!{sys.executable} -IS\n{PROGRAM}")
    prog.chmod(0o755)
    say(top, "ok")
    return {"SCOPE_STAND_IN": str(top), "CCBRIDGE_SYSTEMD_RUN": str(prog)}


def say(top, mode):
    (Path(top) / "mode").write_text(mode)


def calls(top):
    f = Path(top) / "calls"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def number(pid):
    """The number of a process that runs, 0 without one."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            if fh.read().rpartition(b")")[2].split()[0] in (b"Z", b"X"):
                return 0
        with open(f"/proc/{pid}/limits", encoding="ascii") as fh:
            return next((int(ln.split()[3]) for ln in fh if ln.startswith("Max msgqueue size") and ln.split()[3].isdigit()), 0)
    except OSError:
        return 0


def cgroup(pid="self"):
    try:
        return Path(os.environ["SCOPE_STAND_IN"], "numbers", str(number(pid))).read_text()
    except OSError:
        return ""


def members(path):
    """{pid} in the group `path`."""
    want = {int(f.name) for f in Path(os.environ["SCOPE_STAND_IN"], "numbers").iterdir() if f.read_text() == path}
    return {int(d) for d in os.listdir("/proc") if d.isdigit() and number(d) in want}


def install():
    """`jobunit` reads the stand-in's groups, in this process."""
    from ccbridge import jobunit
    jobunit.CGROUP = os.environ["SCOPE_STAND_IN"] + "/groups"
    jobunit.cgroup = cgroup
    real = jobunit._folder
    jobunit.pids = lambda meta: members(meta["unit_cgroup"][0]) if real(meta) else set()


def installed(monkeypatch, top):
    """`make` and `install` for one test."""
    from ccbridge import jobunit
    for k, v in make(top).items():
        monkeypatch.setenv(k, v)
    for k in ("CGROUP", "cgroup", "pids"):
        monkeypatch.setattr(jobunit, k, getattr(jobunit, k))
    install()
