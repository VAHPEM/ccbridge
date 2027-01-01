# -*- coding: utf-8 -*-
"""Each kind of process of the design's table starts in its box when box=on, and does not start when there is none
(docs/design/STORE.md, section 3). Real boxes, a stand-in for Claude Code and for beacon."""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time

import pytest

import test_ccbridge
from box_world import cfg, no_bwrap, real_box, run, world  # noqa: F401  (world: a fixture)
from ccbridge import box, box_check, jobs, leanstart, ledgerio, mergeq_patch, orch_review, reqbg_bwrap, reqbg_proc
from ccbridge.runner import main as runner_main

pytestmark = real_box
OK = "\necho '{\"type\": \"result\", \"subtype\": \"success\", \"is_error\": false, \"session_id\": \"s\", \"result\": \"ok\"}'\n"
JOB = '20260101-000000-x%d' % os.getpid()


def mark(w):
    """A shell line that says where it runs: a box shows the ccbridge home without its config."""
    return f"if [ -e {w.H}/config.json ]; then echo outside; else echo inside; fi"


def started(w, script, **meta):
    """A job of a stand-in Claude Code (a shell script), run by the real runner in this process -> the job."""
    prog = w.file(w.user / "venvs" / "claude", "#!/bin/sh\n" + script)
    prog.chmod(0o755)
    d = w.H / "jobs" / JOB
    d.mkdir(parents=True)
    (d / "brief.md").write_text("hello")
    m = dict({"id": d.name, "kind": "claude", "status": "starting", "cwd": str(w.wt), "repo": str(w.repo), "claude": str(prog),
              "session_id": "s", "title": "x"}, **meta)
    (d / "meta.json").write_text(json.dumps(m))
    old = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
    try:
        runner_main(str(d))
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    return jobs.Job(d)


def test_worker_runs_in_its_box(world):  # noqa: F811
    job = started(world, mark(world) + " > where.txt; ls -A $HOME/.claude > claude.txt" + OK)
    assert job.status() == "done", (job.result, job.p("stderr.log").read_text())
    assert (world.wt / "where.txt").read_text() == "inside\n"
    assert "projects" in (world.wt / "claude.txt").read_text().split()


def test_lean_start_reaches_the_command_inside_the_box(world):  # noqa: F811
    """What the program in the box gets: the lean set, with every deny rule; `lean_starts` false: the same command without the set."""
    def inside():
        job = started(world, f"""{mark(world)} > where.txt; for a in "$@"; do printf '%s\\0' "$a"; done > argv.bin""" + OK)
        assert job.status() == "done", (job.result, job.p("stderr.log").read_text())
        assert (world.wt / "where.txt").read_text() == "inside\n"
        shutil.rmtree(job.dir)
        argv = (world.wt / "argv.bin").read_text().split("\0")[:-1]
        given = json.loads(argv.pop(argv.index("--settings") + 1))
        return argv, given
    argv, given = inside()
    at = argv.index("--disallowedTools")
    assert argv[at + 1] == ",".join(leanstart.WORKER_TOOLS)
    lean = {"syncClaudeAiSkills": False, "syncClaudeAiPlugins": False, "disableBundledSkills": True}
    assert {k: given.pop(k) for k in lean} == lean and given["permissions"]["deny"]
    world.set(box="on", lean_starts=False)
    assert inside() == (argv[:at] + argv[at + 2:], given)


def test_worker_without_a_box_is_not_started(world, monkeypatch):  # noqa: F811
    no_bwrap(monkeypatch)
    job = started(world, "touch ran.txt" + OK)
    assert job.status() == "failed" and "bwrap" in job.result["error"]
    assert not (world.wt / "ran.txt").exists()


def test_worker_whose_seal_fails_is_not_started(world, monkeypatch, tmp_path):  # noqa: F811
    """A kernel without the Landlock scopes: bwrap itself runs, and still nothing starts."""
    with open(box.SEAL, encoding="utf-8") as fh:
        s = fh.read()
    assert "CREATE, RESTRICT = 444" in s
    monkeypatch.setattr(box, "SEAL", str(world.file(tmp_path / "seal.py", s.replace("RESTRICT = 444", "RESTRICT = 999"))))
    job = started(world, "touch ran.txt" + OK)
    assert job.status() == "failed" and "Landlock" in job.result["error"]
    assert not (world.wt / "ran.txt").exists()
    assert "Landlock" in box_check.probe(cfg())


def test_a_task_that_works_in_the_home_itself_is_refused(world):  # noqa: F811
    for bad in (world.user, world.H, world.user / ".ssh"):
        with pytest.raises(box.BoxError):
            box.checked(cfg(), str(bad))


def test_review_reads_the_tree_under_review_and_writes_its_own(world):  # noqa: F811
    impl = world.task("t-impl", workdir=str(world.other))
    world.file(impl / "reviews" / "r1" / "pre" / "spec.md", "the implementer's spec\n")
    world.task("t-rev", review_of="t-impl")
    job = started(world, f"""cat {world.other}/a.py > got.txt; cat {impl}/reviews/r1/pre/spec.md >> got.txt
cp -r {world.other} tree && echo copied >> got.txt; (echo y > {world.other}/a.py) 2>/dev/null && echo WROTE >> got.txt
git -C {world.other} status --porcelain && echo git >> got.txt; cat {impl}/task.json 2>/dev/null >> got.txt; {mark(world)} >> got.txt""" + OK,
                  task="t-rev")
    assert job.status() == "done", job.p("stderr.log").read_text()
    assert (world.wt / "got.txt").read_text() == "x = 1\nthe implementer's spec\ncopied\ngit\ninside\n"
    assert (world.other / "a.py").read_text() == "x = 1\n"


def test_a_review_made_before_the_switch_finds_the_spec_it_names(world):  # noqa: F811
    """Made with the box off, its text names the implementer's own spec.md; its job starts, or goes on, with the box on."""
    impl = world.task("t-impl", workdir=str(world.other))
    world.file(impl / "spec.md", "the implementer's spec\n")
    world.task("t-rev", review_of="t-impl")
    job = started(world, f"cat {impl}/spec.md > got.txt; echo x 2>/dev/null >> {impl}/spec.md; {mark(world)} >> got.txt" + OK, task="t-rev")
    assert job.status() == "done", job.p("stderr.log").read_text()
    assert (world.wt / "got.txt").read_text() == "the implementer's spec\ninside\n" and (impl / "spec.md").read_text() == "the implementer's spec\n"


def test_review_text_names_the_spec_the_box_shows(world):  # noqa: F811
    class Impl:
        id, data = "t-impl", {"workdir": str(world.wt), "base_commit": "HEAD"}

        @staticmethod
        def p(*a):
            return world.H.joinpath("tasks", "t-impl", *a)
    pre = str(Impl.p("reviews", "r1", "pre", "spec.md"))
    text = orch_review.review_spec(Impl, spec=pre)
    assert pre in text and str(Impl.p("spec.md")) not in text
    assert str(Impl.p("spec.md")) in orch_review.review_spec(Impl)


def test_verify_command(world, monkeypatch):  # noqa: F811
    r = ledgerio.run_check(mark(world) + "; touch new.txt", str(world.wt), 60)
    assert (r["exit"], r["tail"]) == (0, "inside") and (world.wt / "new.txt").exists()
    assert ledgerio.run_check("echo a; exit 3", str(world.wt), 60)["exit"] == 3
    r = ledgerio.run_check("echo before; sleep 60", str(world.wt), 1)
    assert r["timed_out"] and r["tail"] == "before"
    no_bwrap(monkeypatch)
    with pytest.raises(OSError):
        ledgerio.run_check("touch ran.txt", str(world.wt), 60)
    assert not (world.wt / "ran.txt").exists()


def test_a_verify_finds_the_users_own_python_packages(world):  # noqa: F811
    """`pip install --user pytest`: seen on the Linux workstation, where without them no verify and no suite runs."""
    d = world.user / ".local" / "lib" / f"python3.{sys.version_info[1]}" / "site-packages"
    world.file(d / "made_up_package.py", "x = 7\n")
    r = ledgerio.run_check(f"cat {d}/made_up_package.py; touch {d}/new.py", str(world.wt), 60)
    assert r["tail"].startswith("x = 7\n") and not (d / "new.py").exists(), r["tail"]


def test_review_demo(world, monkeypatch):  # noqa: F811
    demo = world.file(world.task("t-impl") / "reviews" / "r1" / "demos" / "F1.sh",
                      f'#!/bin/sh\n[ "$({mark(world)})" = inside ] && echo "DEFECT seen inside"; exit 0\n')
    demo.chmod(0o755)
    assert orch_review.run_demo(str(demo), str(world.wt)) == ("defect", "DEFECT seen inside")
    demo.write_text('#!/bin/sh\necho x > "$TMPDIR/build" && case "$1:$TMPDIR" in */demo/*/c:*/demo/*/t) echo "DEFECT on the disk";; '
                    '*) echo "$1 $TMPDIR";; esac\n')
    assert orch_review.run_demo(str(demo), str(world.wt)) == ("defect", "DEFECT on the disk")
    no_bwrap(monkeypatch)
    with pytest.raises(OSError):
        orch_review.run_demo(str(demo), str(world.wt))


FAKE_LEDGER = """import os, subprocess
class LedgerError(Exception): pass
class Ledger:
    def __init__(self, run): self.run = run
    @classmethod
    def open(cls, run): return cls(run)
    def config(self): return {}
    def close(self): pass
    def _where(self): return "outside" if os.path.exists(os.environ["CCBRIDGE_HOME"] + "/config.json") else "inside"
    def propose_done(self, *a, **k):
        with open(self.run + "/ledger.db", "a") as fh:
            fh.write("proposed")
        return self._where() + ":" + subprocess.run(["cat", self.run + "/mast/x"], capture_output=True, text=True).stdout
    def answer(self, *a, **k): return self._where()
"""


def test_beacons_helper_for_a_propose(world, monkeypatch):  # noqa: F811
    """The helper process itself is in the box (its verify is a child of it) and writes the ledger; an op without a verify stays out."""
    lib, r = world.user / "venvs" / "lib", world.user / "runs" / "r1"
    world.file(lib / "beacon" / "__init__.py", "")
    world.file(lib / "beacon" / "ledger.py", FAKE_LEDGER)
    book = world.file(r / "ledger.db", "")
    world.file(r / "mast" / "x", "lab only")
    world.task("t-1", beacon_run=str(r))
    a = (sys.executable, str(lib), str(r))
    assert ledgerio.call(*a, "propose", timeout=60, problem="P1", candidate="c") == "inside:"
    assert book.read_text() == "proposed"
    assert ledgerio.call(*a, "answer", timeout=60, qid=1, text="x") == "outside"
    no_bwrap(monkeypatch)
    with pytest.raises(ledgerio.LedgerOpError, match="bwrap"):
        ledgerio.call(*a, "propose", timeout=60, problem="P1", candidate="c")
    assert book.read_text() == "proposed"


def test_merge_suite(world, monkeypatch, tmp_path):  # noqa: F811
    out = tmp_path / "suite.log"
    ok, _ = mergeq_patch.run_suite("sh -c " + shlex.quote(mark(world) + "; touch new.txt; echo '1 passed'"), str(world.wt), out, 60)
    # all of the log, but for a start before it that ended with a mount of another program (it says so)
    assert ok and out.read_text().rpartition(reqbg_bwrap.AGAIN)[2] == "inside\n1 passed\n" and (world.wt / "new.txt").exists()
    no_bwrap(monkeypatch)
    ok, _ = mergeq_patch.run_suite("touch ran.txt", str(world.wt), out, 60)
    assert not ok and "suite did not start" in out.read_text() and not (world.wt / "ran.txt").exists()


def test_req_background_run(world, monkeypatch):  # noqa: F811
    out = world.H / "work" / "bg" / "a"
    out.mkdir(parents=True)

    def go(script):
        p = reqbg_proc.popen(["/bin/sh", "-c", script], cwd=str(world.repo), out=out, stdout=subprocess.PIPE, text=True)
        return p.communicate(timeout=60)[0]
    assert reqbg_proc.preflight() is None
    assert go(f"{mark(world)}; touch {out}/new; cat a.py; (touch b.py) 2>/dev/null || echo read-only") == "inside\nx = 1\nread-only\n"
    assert (out / "new").exists()
    no_bwrap(monkeypatch)
    with pytest.raises(RuntimeError):
        reqbg_proc.preflight()
    with pytest.raises(OSError):
        go("true")


def test_a_box_that_never_answers_is_ended(world, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(box, "SEAL", str(world.file(tmp_path / "seal.py", "import time; time.sleep(600)\n")))
    monkeypatch.setattr(box, "START_S", 0.5)
    with pytest.raises(box.BoxError, match="no word"):
        run(box.suite(cfg(), str(world.wt)), ["true"])


def test_box_own_exit_code_is_reported(world, monkeypatch):  # noqa: F811
    fake = world.file(world.tmp / "fake-bwrap.sh",
                      "#!/bin/sh\nexec /usr/bin/python3 -c 'import os, sys, time; os.closerange(3, 256); "
                      "time.sleep(0.2); sys.exit(3)'\n")
    fake.chmod(0o755)
    monkeypatch.setattr(box, "BWRAP", str(fake))
    with pytest.raises(box.BoxError, match="exit 3"):
        box.popen(box.suite(cfg(), str(world.wt)), ["true"], str(world.wt))


def test_the_exit_code_and_a_signal_reach_the_program_alone(world):  # noqa: F811
    old = signal.signal(signal.SIGINT, signal.default_int_handler)      # a suite in a shell's background has it ignored, and children inherit that
    try:
        p = box.popen(box.suite(cfg(), str(world.wt)), ["/bin/sh", "-c", "trap 'echo ended by itself; exit 7' INT; echo up; while :; do sleep 0.05; done"],
                      str(world.wt), leader=True, stdout=subprocess.PIPE, text=True, start_new_session=True)
    finally:
        signal.signal(signal.SIGINT, old)
    assert p.stdout.readline() == "up\n"
    assert box.pid(p) != p.pid and os.getpgid(box.pid(p)) == box.pid(p)
    os.kill(box.pid(p), signal.SIGINT)
    assert p.communicate(timeout=30)[0] == "ended by itself\n" and p.returncode == 7


def test_nothing_survives_the_starter(world):  # noqa: F811
    """The runner dies: its box and what runs in it die too."""
    code = f"""import sys, time; sys.path.insert(0, {str(test_ccbridge.ROOT)!r})
from ccbridge import box, config
p = box.popen(box.suite(config.load(), {str(world.wt)!r}), ["sleep", "600"], "/")
print(box.pid(p), flush=True); time.sleep(600)"""
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    inner = int(p.stdout.readline())
    assert jobs.pid_alive(inner, fresh=True)
    p.kill()
    p.wait()
    p.stdout.close()
    end = time.time() + 20
    while jobs.pid_alive(inner, fresh=True) and time.time() < end:
        time.sleep(0.05)
    assert not jobs.pid_alive(inner, fresh=True)


def test_doctor_says_whether_it_stands(world, monkeypatch):  # noqa: F811
    rows = []
    box_check.doctor_rows(cfg(), lambda *a: rows.append(a))
    assert rows[0][:2] == ("OK", "box")
    no_bwrap(monkeypatch)
    rows.clear()
    box_check.doctor_rows(cfg(), lambda *a: rows.append(a))
    assert rows[0][:2] == ("FAIL", "box") and "bubblewrap" in rows[0][2]


class TestBeaconJob(test_ccbridge.Base):
    """Through the command line, with the suite's stand-in for beacon."""

    def setUp(self):
        super().setUp()
        self.home.mkdir(exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"box": "on", "box_tools": [str(self.fake)]}))
        self.beacon_log = self.project / "beacon-args.jsonl"        # the only folder both sides write
        self.env.update(FAKE_BEACON_LOG=str(self.beacon_log), FAKE_CLAUDE_ARGS=str(self.project / "claude-args.jsonl"))
        self.ck = self.tmp / "ck.md"
        self.ck.write_text("# Toy run\n- [ ] P1: solve it\n  verify: true\n")

    def test_beacon_run_ends_as_without_a_box(self):
        self.cc("beacon", "--cwd", str(self.project), "--checklist", str(self.ck), "--wait", "120")
        job = jobs.resolve()
        self.assertEqual((job.status(), job.result.get("why")), ("done", "gate_no_open_problems"), job.p("stderr.log").read_text())
        self.assertTrue(job.result["report_path"].endswith("REPORT.md"))
        self.assertEqual([json.loads(x)[0] for x in self.beacon_log.read_text().splitlines()][-1], "watch")

    def test_lean_start_reaches_beacons_worker_inside_the_box(self):
        self.cc("beacon", "--cwd", str(self.project), "--checklist", str(self.ck), "--wait", "120")
        self.assertEqual(jobs.resolve().status(), "done")
        watch = [json.loads(x) for x in self.beacon_log.read_text().splitlines()][-1]
        extra = watch[watch.index("--extra") + 1:]
        self.assertEqual(extra[extra.index("--disallowedTools") + 1], ",".join(leanstart.WORKER_TOOLS))
        given = json.loads(extra[extra.index("--settings") + 1])
        self.assertIs(given["syncClaudeAiPlugins"], False)
        self.assertTrue(given["disableBundledSkills"] and given["permissions"]["deny"])

    def test_stop_lets_it_end_its_turn(self):
        self.cc("beacon", "--cwd", str(self.project), "--checklist", str(self.ck), extra_env={"FAKE_BEACON_SLEEP": "60"})
        job = jobs.resolve()
        end = time.time() + 60
        while not job.child_pid and time.time() < end:
            time.sleep(0.1)
        self.assertTrue(job.child_pid)
        self.cc("stop", job.id)
        self.assertEqual(jobs.Job(job.dir).status(), "stopped")
        self.assertFalse(jobs.pid_alive(job.child_pid, fresh=True))
