# -*- coding: utf-8 -*-
"""With box=off and store=off nothing differs from the day before the box: every start is the plain call it was, no part of the box runs,
none of its modules is loaded at a start."""
import json
import os
import signal
import subprocess
import sys

import pytest

import test_ccbridge
from box_world import World
from ccbridge import box, box_check, box_login, config, jobs, labside, ledgerio, mergeq_patch, orch_review, reqbg_bwrap, reqbg_proc
from ccbridge.runner import main as runner_main

OUTSIDE = "if [ -e {}/config.json ]; then echo outside; else echo inside; fi"


@pytest.fixture
def off(tmp_path, monkeypatch):
    """box=off, and every way into the box raises."""
    w = World(tmp_path, monkeypatch, box="off")

    def never(*a, **k):
        raise AssertionError("the box was used with box=off")
    for mod, name in ((box, "popen"), (box, "Box"), (box, "worker"), (box, "checked"), (box, "helper"), (box, "suite"), (box, "reqbg"),
                      (box, "task_paths"), (box_check, "probe"), (box_login, "Login"), (labside, "Lab"), (labside, "with_relay")):
        monkeypatch.setattr(mod, name, never)
    w.look = OUTSIDE.format(w.H)
    return w


@pytest.fixture
def calls(monkeypatch):
    """What reaches `subprocess.Popen`: [(argv, keywords)]."""
    seen, real = [], subprocess.Popen

    class Popen(real):
        def __init__(self, args, **kw):
            seen.append((args, kw))
            super().__init__(args, **kw)
    monkeypatch.setattr(subprocess, "Popen", Popen)
    return seen


def test_off_is_the_default_and_either_setting_turns_it_on(off):
    assert (config.DEFAULTS["box"], config.DEFAULTS["store"], config.DEFAULTS["box_tools"]) == ("off", "off", [])
    (off.H / "config.json").unlink()
    assert not box.on() and not box.on(config.load())
    assert box.on({"store": "on", "box": "off"}) and box.on({"store": "off", "box": "on"})


def test_a_worker_starts_as_it_did(off, calls):
    prog = off.file(off.user / "claude", f"#!/bin/sh\n{off.look} > where.txt\n"
                    "echo '{\"type\": \"result\", \"subtype\": \"success\", \"is_error\": false, \"session_id\": \"s\", \"result\": \"ok\"}'\n")
    prog.chmod(0o755)
    d = off.H / "jobs" / "20260101-000000-x"
    d.mkdir(parents=True)
    (d / "brief.md").write_text("hello")
    (d / "meta.json").write_text(json.dumps({"id": d.name, "kind": "claude", "status": "starting", "cwd": str(off.wt), "repo": str(off.repo),
                                             "claude": str(prog), "session_id": "s", "title": "x"}))
    old = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
    try:
        runner_main(str(d))
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    assert jobs.Job(d).status() == "done", (d / "stderr.log").read_text()
    assert (off.wt / "where.txt").read_text() == "outside\n"
    argv, kw = next(c for c in calls if isinstance(c[0], list) and c[0][0] == str(prog) and "-p" in c[0])
    assert set(kw) == {"cwd", "env", "stdin", "stdout", "stderr", "text", "encoding", "errors", "start_new_session"}
    assert kw["start_new_session"] and kw["cwd"] == str(off.wt)
    assert not (off.H / "lab").exists() and not (off.H / "logs" / "inbox").exists()


def test_a_verify_command_and_a_demo_run_as_they_did(off, calls):
    cmd = off.look + "; exit 4"
    r = ledgerio.run_check(cmd, str(off.wt), 60)
    assert (r["exit"], r["tail"], r["timed_out"]) == (4, "outside", False)
    argv, kw = next(c for c in calls if c[0] == cmd)         # the text itself, by shell=True
    assert kw["shell"] is True and kw["start_new_session"] and kw["cwd"] == str(off.wt) and "pass_fds" not in kw
    demo = off.file(off.tmp / "demos" / "F1.sh", f'#!/bin/sh\n{off.look}\necho "DEFECT seen"\n')
    demo.chmod(0o755)
    assert orch_review.run_demo(str(demo), str(off.wt)) == (True, "DEFECT seen")


def test_beacons_helper_starts_as_it_did(off, calls):
    with pytest.raises(ledgerio.LedgerOpError):              # a Python that is none: only the start matters
        ledgerio._run("/bin/false", str(off.user), str(off.wt), "propose", {"problem": "P1", "candidate": "c"}, 60)
    argv, kw = next(c for c in calls if isinstance(c[0], list) and c[0][0] == "/bin/false")
    assert argv[1:3] == ["-c", ledgerio.HELPER] and kw["cwd"] == str(off.wt) and not kw.get("shell")


def test_a_merge_suite_runs_as_it_did(off, calls, tmp_path):
    out = tmp_path / "suite.log"
    script = off.file(off.tmp / "s.sh", off.look + "\n")
    assert mergeq_patch.run_suite(f"sh {script}", str(off.wt), out, 60) == (True, [])
    assert out.read_text() == "outside\n"
    argv, kw = next(c for c in calls if c[0] == ["sh", str(script)])
    assert set(kw) == {"cwd", "env", "stdin", "stdout", "stderr", "start_new_session"}
    assert kw["env"] == dict(os.environ, CCBRIDGE_SUITE_TMP="shared")          # the queue's switch, else what it inherited before


def test_a_req_run_keeps_its_own_sandbox(off, monkeypatch):
    got = []
    monkeypatch.setattr(reqbg_proc.proctree, "_linux", lambda: True)
    monkeypatch.setattr(reqbg_bwrap, "popen", lambda *a, **k: got.append((a, k)))
    monkeypatch.setattr(reqbg_bwrap, "probe", lambda home=None: None)
    reqbg_proc.popen(["true"], cwd="/", out="/nowhere", stdin=1)
    assert got == [((["true"], None, "/"), {"stdin": 1})]     # `out` belongs to the box alone
    assert reqbg_proc.preflight() is None


def test_a_review_names_the_spec_where_it_was(off):
    class Impl:
        id, data = "t-impl", {"workdir": str(off.wt), "base_commit": "HEAD"}

        @staticmethod
        def p(*a):
            return off.H.joinpath("tasks", "t-impl", *a)
    assert f"The implementer's spec: `{Impl.p('spec.md')}`." in orch_review.review_spec(Impl)


def test_no_module_of_the_box_and_no_client_is_loaded(off):
    """A start of ccbridge loads `box.py` alone (config checks its two settings); it brings nothing else of the box."""
    code = ("import sys\nfrom ccbridge import cli, runner, config\nconfig.load()\n"
            "print([m for m in sys.modules if m.startswith('psycopg') or m in "
            "('ccbridge.box_job', 'ccbridge.box_login', 'ccbridge.labside', 'ccbridge.lab_relay')])")
    p = subprocess.run([sys.executable, "-c", code], cwd=str(test_ccbridge.ROOT), capture_output=True, text=True, env=dict(os.environ))
    assert (p.returncode, p.stdout.strip()) == (0, "[]"), p.stderr


def test_doctor_only_says_it_is_off(off):
    rows = []
    box_check.doctor_rows(config.load(), lambda *a: rows.append(a))
    assert len(rows) == 1 and rows[0][:2] == ("INFO", "box") and rows[0][2].startswith("off")


def test_the_pid_to_signal_is_the_childs_own():
    class P:
        pid = 7
    assert box.pid(P()) == 7
