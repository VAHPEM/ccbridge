"""Worker jobs and Claude in Chrome: off by default, `--chrome` when asked (`task new --chrome` or config
`worker_chrome`), always `--no-chrome` otherwise (`task new --no-chrome`, lab / Mast work whatever was asked), decided at each job start, kept in
meta.json and shown by `task show`; three browser lines in what every worker is told. Hermetic: scratch
CCBRIDGE_HOME, no process is started."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from model_args import GIVEN, KIND  # noqa: E402
from ccbridge import cli_jobs, cli_parser, cli_tasks, config, contract, jobs, orch_tasks, runner, tasks  # noqa: E402

META = {"claude": "claude", "session_id": "00000000-0000-0000-0000-000000000000", "permission_mode": "auto",
        "cwd": "/nowhere", "beacon_python": "py", "beacon_home": "bh", "beacon_run": "/runs/x"}


def argvs(meta):
    """The two ways a worker's claude is started: a single job, and through `beacon watch --extra`."""
    single = runner.claude_command(meta, {}, "brief")
    watch = runner.beacon_command(meta, "APPENDED")
    return single, watch[watch.index("--extra") + 1:]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "ccb"
        self.home.mkdir()
        self.envp = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        self.envp.start()

    def tearDown(self):
        self.envp.stop()
        self.tmp.cleanup()

    def config(self, **kv):
        (self.home / "config.json").write_text(json.dumps(kv))

    def task(self, **data):
        data.setdefault("beacon_run", str(self.home / "runs" / "r"))
        return tasks.new_task("t", repo=self.tmp.name, mode="beacon", **data)

    def task_job(self, t):
        """The job a start of `t` writes, through the real `orch_tasks._new_task_job`."""
        d = t.data
        with mock.patch.object(jobs, "active_jobs", return_value=[]):
            job, why = orch_tasks._new_task_job(t, d, self.tmp.name, d["beacon_run"], "bh", "py", config.load())
        self.assertIsNone(why)
        return job

    def show(self, t):
        out = io.StringIO()
        args = cli_parser.build_parser().parse_args(["task", "show", t.id])
        with contextlib.redirect_stdout(out), mock.patch("ccbridge.orchestrator.questions_text", return_value=""), \
                mock.patch("ccbridge.orchestrator.task_view", return_value={}), \
                mock.patch("ccbridge.orchestrator.attention", return_value=""), \
                mock.patch("ccbridge.orchestrator.board_open", return_value="u"):
            cli_tasks.cmd_task_show(args)
        return [line for line in out.getvalue().splitlines() if line.startswith("browser ")]

    def assert_chrome(self, meta, on):
        want, never = ("--chrome", "--no-chrome") if on else ("--no-chrome", "--chrome")
        for argv in argvs(dict(META, **{k: v for k, v in meta.items() if k.startswith("chrome")})):
            self.assertEqual(argv.count(want), 1, argv)
            self.assertNotIn(never, argv)


class TestWorkerChromeFlag(Base):
    def test_worker_chrome_default_off(self):
        self.assertIs(config.DEFAULTS["worker_chrome"], False)
        t = self.task()
        meta = self.task_job(t).meta
        self.assertFalse(meta["chrome"])
        self.assertIn("task new --chrome", meta["chrome_off"])
        self.assert_chrome(meta, False)
        self.assertIn("task new --chrome", self.show(t)[0])
        with mock.patch.object(jobs, "active_job_in", return_value=None):
            self.assertFalse(cli_jobs._new_job("j", "claude", cwd=self.tmp.name).meta["chrome"])

    def test_worker_chrome_default_off_task_opts_in(self):
        t = self.task(want_chrome=True)
        meta = self.task_job(t).meta
        self.assertEqual((meta["chrome"], meta["chrome_off"]), (True, ""))
        self.assert_chrome(meta, True)
        self.assertEqual(self.show(t), ["browser on (--chrome)"])

    def test_worker_chrome_flag_no_chrome_task(self):
        self.config(worker_chrome=True)
        t = self.task(want_chrome=False)
        meta = self.task_job(t).meta
        self.assertEqual((meta["chrome"], meta["chrome_off"]), (False, "task new --no-chrome"))
        self.assert_chrome(meta, False)
        self.assertIn("--no-chrome", self.show(t)[0])

    def test_worker_chrome_flag_cli_passes_the_choice_to_the_task(self):
        for name in ("spec", "ck"):
            (self.home / name).write_text("x")
        for extra, want in (([], None), (["--chrome"], True), (["--no-chrome"], False)):
            ns = cli_parser.build_parser().parse_args(
                ["task", "new", *KIND, *GIVEN, "--repo", ".", "--spec", str(self.home / "spec"), "--checklist",
                 str(self.home / "ck"), *extra])
            ret = (mock.Mock(id="t", dir="d"), [])
            with mock.patch("ccbridge.orchestrator.create_task", return_value=ret) as made, \
                    mock.patch("ccbridge.orchestrator.board_open", return_value="u"), \
                    contextlib.redirect_stdout(io.StringIO()):
                cli_tasks.cmd_task_new(ns)
            self.assertIs(made.call_args.kwargs["chrome"], want, extra)

    def test_worker_chrome_flag_labhand_and_mast_force_it_off(self):
        self.config(worker_chrome=True)
        for data in ({"allow_labhand": True}, {"allow_labhand": True, "mast": {"policy": "p"}},
                     {"mast": {"policy": "p"}}, {"holds": ["utm"]}, {"holds": ["x", "windows-desktop"]},
                     {"holds": ["kali"]}):
            with self.subTest(data=data):
                t = self.task(beacon_run=str(self.home / "runs" / str(len(jobs.all_jobs()))), want_chrome=True, **data)
                meta = self.task_job(t).meta
                self.assertFalse(meta["chrome"])
                self.assertTrue(meta["chrome_lab"] and meta["chrome_off"])
                self.assert_chrome(meta, False)
                self.assertIn(meta["chrome_off"], self.show(t)[0])

    def test_worker_chrome_flag_mac_hold_is_not_lab_work(self):
        self.assertTrue(runner.chrome_fields(config.load(), {"holds": ["mac-desktop"], "want_chrome": True})["chrome"])

    def test_worker_chrome_flag_a_run_that_did_lab_work_stays_off(self):
        self.config(worker_chrome=True)
        run = str(self.home / "runs" / "shared")
        t = self.task(beacon_run=run, holds=["utm"])
        self.task_job(t)
        t.update(holds=[])                                  # `task hold --clear`: the ledger still has its output
        meta = self.task_job(t).meta
        self.assertFalse(meta["chrome"])
        self.assertIn("earlier job", meta["chrome_off"])
        # an older job's meta has only allow_labhand (written before this decision existed)
        old = str(self.home / "runs" / "old")
        jobs.new_job("old", "beacon", beacon_run=old, allow_labhand=True)
        self.assertFalse(runner.chrome_fields(config.load(), {"beacon_run": old})["chrome"])
        self.assertTrue(runner.chrome_fields(config.load(), {"beacon_run": str(self.home / "runs" / "new")})["chrome"])

    def test_worker_chrome_flag_config_on_and_bad_value(self):
        self.config(worker_chrome=True)
        meta = self.task_job(self.task()).meta
        self.assertEqual((meta["chrome"], meta["chrome_off"]), (True, ""))
        self.assert_chrome(meta, True)
        for bad in ("false", 0, None):
            self.config(worker_chrome=bad)
            with self.assertRaises(SystemExit) as e:
                config.load()
            self.assertIn("worker_chrome", str(e.exception))

    def test_worker_chrome_flag_single_jobs(self):
        self.config(worker_chrome=True)
        with mock.patch.object(jobs, "active_job_in", return_value=None):
            plain = cli_jobs._new_job("j", "claude", cwd=self.tmp.name)
            lab = cli_jobs._new_job("j", "beacon", cwd=self.tmp.name, allow_labhand=True, mast=None,
                                    beacon_run="")
        self.assertTrue(plain.meta["chrome"])
        self.assertFalse(lab.meta["chrome"])

    def test_worker_chrome_flag_contract_is_three_short_lines(self):
        lines = contract.BROWSER_RULES.rstrip("\n").splitlines()
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(all(len(line) <= 120 for line in lines), lines)
        text = " ".join(contract.BROWSER_RULES.split())
        for phrase in ("only to check this task's own work", "own tab", "close the tabs you opened",
                       "never type passwords, keys or secrets", "never act in Ve's accounts"):
            self.assertIn(phrase, text)
        self.assertNotIn("Terminal tab", text)          # no browser shows the board
        self.assertEqual(contract.CONTRACT.count(contract.BROWSER_RULES), 1)
        self.assertNotIn("{browser}", contract.CONTRACT)
        task = " ".join(contract.beacon_prompt("t1", "spec {braces}").split())
        for phrase in ("use it only to check this task's own page", "in your own tab", "close that tab",
                       "Never type secrets or act in Ve's accounts"):
            self.assertEqual(task.count(phrase), 1, phrase)


class TestWorkerNoChrome(Base):
    """Without Chrome the argv says `--no-chrome`: Ve's own "Enabled by default" must not turn it on."""

    def test_worker_no_chrome_is_said_on_every_browserless_argv(self):
        for fields in ({"want_chrome": False}, {}, {"want_chrome": True, "allow_labhand": True},
                       {"want_chrome": True, "mast": {"policy": "p"}}):
            with self.subTest(fields=fields):
                self.assert_chrome(runner.chrome_fields(config.load(), fields), False)

    def test_worker_no_chrome_when_the_meta_has_no_decision(self):
        for meta in (META, dict(META, chrome="yes"), dict(META, resume=True, allow_mac=True)):
            for argv in argvs(meta):
                self.assertIn("--no-chrome", argv)
                self.assertNotIn("--chrome", argv)


if __name__ == "__main__":
    unittest.main()
