# -*- coding: utf-8 -*-
"""tests/vm/temporal: what check.py takes and refuses, what trial.py keeps when something goes wrong, and what the guest counts as a pass.
Fast, without a machine."""
import asyncio
import contextlib
import copy
import importlib.util
import io
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent / "vm" / "temporal"
spec = importlib.util.spec_from_file_location("temporal_check", str(HERE / "check.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def run(ok=True, **numbers):
    return {"run": "a run", "ok": ok, "numbers": numbers, "evidence": "counted"}


def case(*runs):
    return {"verdict": check.verdict(list(runs)), "runs": list(runs), "numbers": {}, "evidence": "words"}


class Check(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.here = Path(d.name)
        (self.here / "guest").mkdir()
        (self.here / "run.sh").write_text("one\n")
        (self.here / "guest" / "worker.py").write_text("two\n")
        killed = dict(jobs=24, interrupted=24, lost=0, doubled=0, noticed_after_s={"max": 2})
        self.result = {"sha256": check.digest(self.here), "date": "2026-12-31", "releases": {"temporal": "1"}, "cases": {
            "runner": case(run(**killed), run(**killed)),
            "database": case(run(postgres="18", temporal="1", tcp_sockets_of_postgres=0))}}

    def check(self, *cases):
        (self.here / "result.json").write_text(json.dumps(self.result))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = check.main(list(cases), self.here)
        return code, out.getvalue()

    def refused(self, words, *cases):
        code, out = self.check(*cases)
        self.assertEqual(code, 1, out)
        self.assertIn(words, out)

    def test_complete_is_taken(self):
        self.assertEqual(self.check("runner", "database")[0], 0)

    def test_a_measured_fail_is_complete(self):
        c = self.result["cases"]["runner"]
        c["runs"][1]["ok"], c["verdict"] = False, "fail"
        code, out = self.check("runner")
        self.assertEqual(code, 0, out)
        self.assertIn("runner fail", out)

    def test_stale_hash(self):
        for change in (lambda: (self.here / "guest" / "worker.py").write_text("three\n"),
                       lambda: (self.here / "new.py").write_text(""), lambda: (self.here / "run.sh").rename(self.here / "go.sh")):
            self.result["sha256"] = check.digest(self.here)
            change()
            self.refused("hash", "runner")

    def test_result_and_bytecode_are_not_in_the_hash(self):
        was = check.digest(self.here)
        (self.here / "result.json").write_text("{}")
        (self.here / "__pycache__").mkdir()
        (self.here / "__pycache__" / "x.pyc").write_text("x")
        self.assertEqual(was, check.digest(self.here))

    def test_missing_case(self):
        self.refused("servers: not measured", "runner", "servers")
        self.refused("no such case", "runer")

    def test_pass_with_a_failed_run(self):
        self.result["cases"]["runner"]["runs"][0]["ok"] = False
        self.refused("does not follow", "runner")

    def test_fail_without_a_failed_run(self):
        self.result["cases"]["runner"]["verdict"] = "fail"
        self.refused("does not follow", "runner")

    def test_no_runs_or_no_numbers(self):
        whole = copy.deepcopy(self.result)
        self.result["cases"]["database"] = {"verdict": "pass", "runs": [], "evidence": "x"}
        self.refused("0 runs", "database")
        self.result = copy.deepcopy(whole)
        self.result["cases"]["runner"]["runs"][0]["numbers"] = {}
        self.refused("no numbers", "runner")
        self.result = copy.deepcopy(whole)
        del self.result["cases"]["database"]["runs"][0]["numbers"]["postgres"]
        self.refused("postgres is missing", "database")

    def test_too_few_kills_and_too_short_idle(self):
        for r in self.result["cases"]["runner"]["runs"]:
            r["numbers"]["interrupted"] = 5
        self.refused("fewer than 20", "runner")
        self.result["cases"]["cost"] = case(run(shards=4, minutes=31), run(shards=512, minutes=12))
        self.refused("512 shards", "cost")

    def test_unreadable_or_absent_result(self):
        self.assertEqual(check.main([], self.here), 2)
        for text in (None, "{"):
            if text:
                (self.here / "result.json").write_text(text)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(["runner"], self.here), 1)


def load(name, path, **others):
    """A module of the trial by its file, with stand-ins for the modules this machine does not have."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    m = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, others), mock.patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(m)
    return m


def line(name, ok=True):
    return json.dumps({"run": name, "ok": ok, "numbers": {"lost": int(not ok)}, "evidence": "guest"})


class Machine:
    """In place of the real one: every command works, `recorded` is what the guest has written, `dies` the wait that gets no answer."""
    kvm, proc, recorded, dies = False, None, (), None

    def __init__(self, *_):
        self.waits = 0

    def start(self):
        pass

    put = end = lambda self, *_: None

    def ssh(self, command, limit=None, **_):
        return 0

    def wait(self, limit=900, other_boot=None):
        self.waits += 1
        if self.dies and self.waits >= self.dies:
            raise SystemExit("the machine does not answer")
        return f"boot{self.waits}"

    def read(self, command, limit=60):
        return "\n".join(self.recorded) if "jsonl" in command else ""


class Host(unittest.TestCase):
    """trial.py on a copy of its folder, so that the hash and result.json are the test's own."""
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.out, here = Path(d.name) / "out", Path(d.name) / "vm" / "temporal"
        shutil.copytree(HERE, here, ignore=shutil.ignore_patterns("__pycache__", "result.json"))
        self.trial = load("temporal_trial", HERE / "trial.py")
        self.trial.RESULT, self.sha = here / "result.json", check.digest(here)
        self.first = {"sha256": self.sha, "date": "2026-12-31", "releases": {"temporal": "1"}, "cases": {
            "runner": case(run(False, doubled=1)), "reboot": case(run(jobs=1))}}
        self.trial.RESULT.write_text(json.dumps(self.first))
        for p in (mock.patch.object(self.trial.check, "digest", lambda *_: self.sha), mock.patch.object(self.trial.time, "sleep"),
                  mock.patch.object(self.trial.signal, "signal"), mock.patch.dict(os.environ, VM_OUT=str(self.out))):
            p.start()
            self.addCleanup(p.stop)

    def go(self, *argv, image=lambda cache: ("img", ""), **machine):
        said = io.StringIO()
        with mock.patch.object(self.trial.host, "image", image), mock.patch.object(self.trial.host, "Machine", type("M", (Machine,), machine)), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = self.trial.main(list(argv))
        return code, said.getvalue(), json.loads(self.trial.RESULT.read_text())

    @staticmethod
    def names(result, name):
        return [(r["run"], r["ok"]) for r in result["cases"][name]["runs"]]

    def test_a_failed_start_keeps_the_measurements(self):
        def broken(cache):
            raise OSError("no network")
        for argv in ((), ("runner",)):
            code, said, result = self.go(*argv, image=broken)
            self.assertEqual((code, result), (1, self.first))
            self.assertIn("no network", said)
        self.sha = "0" * 64                                     # and the same when the files have changed since
        self.assertEqual(self.go(image=broken)[2], self.first)

    def test_a_result_of_other_files_is_put_aside(self):
        old, self.sha = self.sha, "0" * 64
        _, _, result = self.go("limit", recorded=[line("new")])
        self.assertEqual((list(result["cases"]), result["sha256"]), (["limit"], self.sha))
        self.assertEqual(json.loads((self.out / f"result-{old[:12]}.json").read_text()), self.first)

    def test_recorded_runs_survive_a_machine_that_dies(self):
        got = [line("reset 1"), line("reset 2", False), '{"run": "cut o']
        code, said, result = self.go("reboot", recorded=got, dies=4)
        self.assertEqual(code, 1, said)
        self.assertEqual(self.names(result, "reboot"), [("a run", True), ("reset 1", True), ("reset 2", False), ("a line that cannot be read", False),
                                                        ("the case itself", False)])
        self.assertEqual(result["cases"]["reboot"]["verdict"], "fail")

    def test_what_came_after_each_step_is_kept_when_the_end_is_silent(self):
        calls = []

        def read(m, command, limit=60):
            calls.append(command)
            if m.waits >= 4:
                raise subprocess.TimeoutExpired(command, limit)
            return line("reset 1") if "jsonl" in command else ""
        result = self.go("reboot", read=read, dies=4)[2]
        self.assertIn(("reset 1", True), self.names(result, "reboot"))

    def test_cases_after_a_dead_machine_are_not_written(self):
        def ssh(m, command, limit=None, **_):
            return 255 if "drive.py servers" in command else 0
        code, said, result = self.go(ssh=ssh, recorded=[line("x")], dies=2)
        self.assertEqual(code, 1)
        self.assertEqual(set(result["cases"]), {"runner", "reboot", "database", "servers"}, said)
        self.assertEqual(self.names(result, "reboot"), [("a run", True)])

    def test_a_rerun_keeps_the_earlier_failed_run(self):
        _, _, result = self.go("runner", recorded=[line("the second try")])
        self.assertEqual(self.names(result, "runner"), [("a run", False), ("the second try", True)])
        self.assertEqual(result["cases"]["runner"]["verdict"], "fail")
        self.assertEqual(self.names(result, "reboot"), [("a run", True)])


class Guest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp, self.got = Path(d.name), {}

    def record(self, case, what, ok, numbers, words):
        self.got[what] = (bool(ok), numbers)

    def drive(self):
        class Any(types.ModuleType):
            def __getattr__(self, name):
                return type(name, (Exception,), {})
        job = load("job", HERE / "guest" / "job.py")
        job.STARTS, job.ENDS, job.JOBS, job.boot = self.tmp / "starts", self.tmp / "ends", self.tmp, lambda: "new"
        names = ("", ".api", ".api.workflowservice", ".api.workflowservice.v1", ".client", ".common", ".exceptions", ".service")
        fakes = {f"temporalio{n}": Any(f"temporalio{n}") for n in names}
        with mock.patch.object(pwd, "getpwnam"):
            drive = load("drive", HERE / "guest" / "drive.py", job=job, spin=types.ModuleType("spin"), worker=Any("worker"), **fakes)
        return drive, job

    def reboot(self, ran_early):
        """What `reboot_after` says; `ran_early`: these were not waiting any more when the machine went down."""
        drive, job = self.drive()
        p = {k: [f"{k}{i}" for i in range(n)] for k, n in (("run", 10), ("limit", 5), ("wait", 5), ("late", 5))}
        for i in p["run"] + p["limit"]:
            limit = i in p["limit"]
            job.append(job.STARTS, "started", i, 1, 1.0, "old")
            if limit:
                job.append(job.ENDS, "ended", i, 1, 2.0, "limit")
            job.append(job.STARTS, "started", i, 2, 50.0, "old" if i in ran_early else "new")
            job.append(job.ENDS, "ended", i, 2, 60.0, "done")
        for i in p["wait"] + p["late"]:
            job.append(job.STARTS, "started", i, 1, 50.0, "old" if i in ran_early else "new")
            job.append(job.ENDS, "ended", i, 1, 60.0, "done")

        async def nothing(*_):
            return None

        async def settle(client, ids, limit, broken, quiet=15):
            return drive.judge(ids, broken)
        with mock.patch.multiple(drive, connect=nothing, healthy=nothing, settle=settle, plan=lambda name: p, first_login=lambda: 1e12, record=self.record), \
                mock.patch.object(drive, "Path", lambda f: types.SimpleNamespace(read_text=lambda: "10 10")):
            asyncio.run(drive.reboot_after(1))
        (ok, numbers), = self.got.values()
        return ok, numbers["waiting_at_the_reset"]

    def test_reboot_counts_who_waited(self):
        self.assertEqual(self.reboot(()), (True, 10))

    def test_reboot_fails_when_some_had_run_before(self):
        self.assertEqual(self.reboot(("limit1", "wait3")), (False, 8))

    def test_a_kill_with_no_job_running_is_no_pass(self):
        drive, job = self.drive()

        async def nothing(*_, **__):
            return None

        async def settle(*_):
            return True, {}, ""
        for busy in (False, True):
            self.got.clear()
            (self.tmp / "starts").write_text("".join(f"started srv{n}-{i} 1 1.0 new\n" for n in range(8) for i in range(5)) if busy else "")
            with mock.patch.multiple(drive, connect=nothing, healthy=nothing, submit=nothing, until=nothing, settle=settle, record=self.record, sh=lambda *_: "",
                                     pg_pid=lambda: 1, kill_runner=lambda i: (1, 1.0), times=lambda k: {}), \
                    mock.patch.object(drive.os, "kill"), mock.patch.object(drive.asyncio, "sleep", nothing), \
                    mock.patch.object(drive.time, "time", lambda: 1e12), mock.patch.object(drive, "create", lambda i, s: i):
                asyncio.run(drive.servers())
            self.assertEqual({(ok, n["running_at_the_kill"]) for ok, n in self.got.values()}, {(busy, 5 * busy)})

    def access(self, tls):
        """The line on the ports, with eight real ones that speak no TLS; `tls`: what the probe with TLS says, None: ask them."""
        async def nothing(*_):
            return None
        drive, job = types.ModuleType("drive"), types.ModuleType("job")
        drive.connect = drive.healthy = drive.submit = drive.running = nothing
        drive.create, drive.record = lambda i, s: i, self.record
        job.JOBS, job.read, job.locked = self.tmp, lambda p: {"pid": 1}, lambda p: True
        access = load("access", HERE / "guest" / "access.py", drive=drive, job=job)
        listening = []
        for _ in range(8):
            s = socket.socket()
            self.addCleanup(s.close)
            s.bind(("127.0.0.1", 0))
            s.listen(8)
            listening.append(s.getsockname()[1])
            threading.Thread(target=self.drop, args=(s,), daemon=True).start()

        def as_user(user, *argv):
            if argv[:2] != ("python3", "-c") or len(argv) < 5:
                return 1, "", "denied"
            if tls and argv[-1] == "tls":
                return 1, "", tls
            p = subprocess.run([sys.executable, "-I", *argv[1:]], capture_output=True, text=True, timeout=60)
            return p.returncode, p.stdout.strip(), p.stderr.strip()
        access.as_user = as_user
        access.ports = lambda: [{"proto": "tcp", "port": p, "for": "this machine only", "process": "temporal-server"} for p in listening]
        asyncio.run(access.main())
        return self.got["every port of Temporal, without a certificate"]

    @staticmethod
    def drop(s):
        """Takes anyone, asks for nothing, and hangs up at what is not its own protocol."""
        with contextlib.suppress(OSError):
            while True:
                c, _ = s.accept()
                with c:
                    c.recv(1000)

    def test_a_port_without_tls_fails_the_access_case(self):
        ok, numbers = self.access(None)
        self.assertEqual((ok, numbers["answered"], numbers["asked_for_no_certificate"]), (False, 0, 8))

    def test_ports_that_ask_for_a_certificate_pass(self):
        ok, numbers = self.access("ssl.SSLError: [SSL: TLSV13_ALERT_CERTIFICATE_REQUIRED] tlsv13 alert certificate required (_ssl.c:2648)")
        self.assertEqual((ok, numbers["asked_for_no_certificate"]), (True, 0))


def alone(case_class, name):
    """The review names its tests as FILE::NAME, without the class."""
    result = unittest.TestResult()
    case_class(name).run(result)
    assert result.testsRun == 1 and result.wasSuccessful(), "\n".join(t for _, t in result.errors + result.failures)


def test_a_failed_start_keeps_the_measurements():
    alone(Host, "test_a_failed_start_keeps_the_measurements")


def test_recorded_runs_survive_a_machine_that_dies():
    alone(Host, "test_recorded_runs_survive_a_machine_that_dies")


def test_a_rerun_keeps_the_earlier_failed_run():
    alone(Host, "test_a_rerun_keeps_the_earlier_failed_run")


def test_reboot_counts_who_waited():
    alone(Guest, "test_reboot_counts_who_waited")


def test_a_port_without_tls_fails_the_access_case():
    alone(Guest, "test_a_port_without_tls_fails_the_access_case")


if __name__ == "__main__":
    unittest.main()
