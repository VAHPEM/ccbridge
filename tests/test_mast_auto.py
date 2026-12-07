# -*- coding: utf-8 -*-
"""Mast turns on by itself for untrusted work (`mast_auto`): `task new` and the bare `beacon` job get `--mast` for
`--allow-labhand`, a lab hold or `--untrusted`; `--no-mast --why` turns it off, recorded; fail closed when Mast is
required but cannot be set up. Every refusal changes nothing."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mast_wiring import MastTaskBase  # noqa: E402

from ccbridge import config, jobs, orch_mast, tasks  # noqa: E402

WHY = "the test checks the direct lab wiring"
try:
    import tomllib  # noqa: F401
    TOMLLIB = True
except ImportError:     # macOS /usr/bin/python3 (3.9): the fake mast CLI has no Python either, so no wiring here
    TOMLLIB = False
WIRES = unittest.skipUnless(TOMLLIB, "the --mast wiring checks its policy copy with tomllib (Python 3.11+)")


class AutoBase(MastTaskBase):
    def setUp(self):
        super().setUp()
        self.cc("config", f"mast_policy={self.policy}")     # never the real ~/mast policy

    def beacon_job(self, *more, env=None, check=True):
        d = self.tmp / f"bj{len(jobs.all_jobs())}"
        d.mkdir(exist_ok=True)
        return d, self.cc("beacon", "--cwd", str(d), "--checklist", str(self.ck), "--no-window", *more,
                          extra_env=env, check=check)

    def state(self):
        """What a refused start must leave unchanged: tasks, jobs, races, worktrees, beacon runs. Read under the CLI's
        env (`self.env`): this process's own lacks its worktrees / runs overrides and would list the real folders."""
        with mock.patch.dict(os.environ, self.env, clear=True):
            out = {"tasks": sorted(t.id for t in tasks.all_tasks()), "jobs": sorted(j.id for j in jobs.all_jobs())}
            cfg = config.load()
            for key in ("worktrees_dir", "beacon_runs"):
                p = config.expand(cfg[key])
                out[key] = sorted(os.listdir(p)) if os.path.isdir(p) else []
            races = config.tasks_dir().parent / "races"
            out["races"] = sorted(os.listdir(races)) if races.is_dir() else []
        return out

    def decisions(self, t):
        p = t.p("decisions.md")
        return p.read_text() if p.exists() else ""


class TestAutoBaseState(AutoBase):
    def test_state_is_hermetic(self):
        """state() reads where the CLI writes (`self.env`), never the `~` defaults of the machine running the tests."""
        home = self.tmp / "realhome"                                     # stands in for the real HOME
        keys = ("worktrees_dir", "beacon_runs")
        for key in keys:
            (home / config.DEFAULTS[key][2:] / "planted").mkdir(parents=True)
        (self.repo / "dirty.txt").write_text("x\n")                      # a dirty checkout: the task gets a worktree
        t, _ = self.new_task()
        self.wait_job(t)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            got = self.state()
        self.assertIn(t.id, got["tasks"])
        self.assertIn(t.id, got["worktrees_dir"])
        for key in keys:
            self.assertTrue(got[key], key)
            self.assertNotIn("planted", got[key], key)


class TestMastAutoPolicy(AutoBase):
    @WIRES
    def test_mast_auto_policy_allow_labhand_turns_mast_on(self):
        t, p = self.task("--allow-labhand")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Mast on: --allow-labhand", p.stdout)
        self.assertIn("lab tools through Mast", p.stdout)
        t = tasks.resolve(t.id)
        self.assertEqual(t.data["mast"]["policy"], str(self.policy))
        self.assertEqual(t.data["mast_auto"], {"on": True, "auto": True, "opt_out": None,
                                               "reasons": ["--allow-labhand (lab tools on hostile samples)"]})
        [argv] = self.setups()
        self.assertNotIn("--allow-labhand", argv)           # the direct labhand tools are not pre-approved
        mcp, st = self.files(t.data["workdir"])
        self.assertIn("mast", mcp["mcpServers"])
        self.assertIn("mcp__labhand", st["permissions"]["deny"])
        self.assertIn("Mast on (automatic): --allow-labhand", self.decisions(t))
        show = self.cc("task", "show", t.id).stdout
        self.assertIn("mast on: --allow-labhand (lab tools on hostile samples) (automatic)", show)
        self.assertIn(" · mast", self.cc("board").stdout)
        self.wait_job(t)

    @WIRES
    def test_mast_auto_policy_untrusted_and_lab_hold_reasons(self):
        t, p = self.task("--allow-labhand", "--hold", "kali", "--untrusted", "files from a USB drive")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        want = ["--allow-labhand (lab tools on hostile samples)", "lab hold kali", "--untrusted: files from a USB drive"]
        self.assertIn("Mast on: " + "; ".join(want), p.stdout)
        t = tasks.resolve(t.id)
        self.assertEqual(t.data["mast_auto"]["reasons"], want)
        self.assertTrue(t.data["mast"])
        self.assertIn("--untrusted: files from a USB drive", self.cc("task", "show", t.id).stdout)
        self.wait_job(t)

    @WIRES
    def test_mast_auto_policy_explicit_mast_records_reasons(self):
        t, p = self.task("--allow-labhand", "--mast", str(self.policy))
        self.assertIn("Mast on: --allow-labhand", p.stdout)
        t = tasks.resolve(t.id)
        self.assertEqual((t.data["mast_auto"]["on"], t.data["mast_auto"]["auto"]), (True, False))
        self.assertIn("mast on: --allow-labhand (lab tools on hostile samples)\n", self.cc("task", "show", t.id).stdout)
        self.wait_job(t)

    def test_mast_auto_policy_trusted_task_stays_without_mast(self):
        t, p = self.task()
        self.assertNotIn("Mast", p.stdout)
        t = tasks.resolve(t.id)
        self.assertIsNone(t.data.get("mast"))
        self.assertIsNone(t.data.get("mast_auto"))
        self.assertNotIn("mast", self.cc("task", "show", t.id).stdout.lower().replace("mast_", ""))
        self.wait_job(t)

    @WIRES
    def test_mast_auto_policy_bare_beacon_job(self):
        d, p = self.beacon_job("--allow-labhand", "--untrusted", "a downloaded archive")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Mast on: --allow-labhand (lab tools on hostile samples); --untrusted: a downloaded archive",
                      p.stdout)
        j = jobs.resolve()
        self.assertEqual(j.meta["mast"]["policy"], str(self.policy))
        self.assertEqual(j.meta["mast_auto"]["auto"], True)
        [argv] = self.setups()
        self.assertNotIn("--allow-labhand", argv)
        self.assertIn("mast", self.files(d)[0]["mcpServers"])

    def test_mast_auto_policy_reasons_unit(self):
        self.assertEqual(orch_mast.auto_reasons(False, ["mac-desktop", "x"], None), [])
        for hold in ("kali", "windows-desktop", "utm"):
            self.assertEqual(orch_mast.auto_reasons(False, ["x", hold], None), [f"lab hold {hold}"])
        self.assertEqual(orch_mast.auto_reasons(False, (), " web pages "), ["--untrusted: web pages"])


class TestMastOptOut(AutoBase):
    def test_mast_opt_out_with_reason_is_recorded(self):
        t, p = self.task("--allow-labhand", "--hold", "utm", "--no-mast", "--why", WHY)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"Mast off: --no-mast ({WHY})", p.stdout)
        t = tasks.resolve(t.id)
        self.assertIsNone(t.data.get("mast"))
        self.assertEqual(t.data["mast_auto"], {"on": False, "auto": True, "opt_out": WHY, "reasons": [
            "--allow-labhand (lab tools on hostile samples)", "lab hold utm"]})
        [argv] = self.setups()
        self.assertIn("--allow-labhand", argv)               # the direct lab wiring, as asked
        dec = self.decisions(t)
        self.assertIn("--no-mast: Mast off for untrusted work", dec)
        self.assertIn(f"Why: {WHY}", dec)
        self.assertIn(f"mast off: --no-mast, why: {WHY}", self.cc("task", "show", t.id).stdout)
        self.wait_job(t)

    def test_mast_opt_out_bare_beacon_job(self):
        d, p = self.beacon_job("--allow-labhand", "--no-mast", "--why", WHY)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        j = jobs.resolve()
        self.assertIsNone(j.meta.get("mast"))
        self.assertEqual(j.meta["mast_auto"]["opt_out"], WHY)
        self.assertIn("--allow-labhand", self.setups()[-1])

    def test_mast_opt_out_refusals_change_nothing(self):
        before = self.state()
        for more, why in ((("--allow-labhand", "--no-mast"), "--no-mast needs --why"),
                          (("--allow-labhand", "--no-mast", "--why", "short"), "at least 8 characters"),
                          (("--allow-labhand", "--no-mast", "--why", "        x       "), "at least 8 characters"),
                          (("--allow-labhand", "--no-mast", "--why", WHY, "--mast"), "--no-mast with --mast"),
                          (("--allow-labhand", "--no-mast", "--why", WHY, "--mast", str(self.policy)),
                           "--no-mast with --mast"),
                          (("--allow-labhand", "--why", WHY), "--why goes with --no-mast"),
                          (("--allow-labhand", "--untrusted", "  "), "--untrusted needs")):
            _, p = self.task(*more, check=False)
            self.assertEqual(p.returncode, 2, (more, p.stdout, p.stderr))
            self.assertIn(why, p.stderr, more)
            self.assertEqual(self.state(), before, more)
            _, p = self.beacon_job(*more, check=False)
            self.assertEqual(p.returncode, 2, (more, p.stdout, p.stderr))
            self.assertIn(why, p.stderr, more)
            self.assertEqual(self.state(), before, more)
        self.assertEqual(self.setups(), [])

    def test_mast_opt_out_refused_race_creates_no_race(self):
        repo = self.tmp / "gitrepo"
        repo.mkdir()
        os.system(f"cd '{repo}' && git init -q && git commit -q --allow-empty -m init")
        before = self.state()
        p = self.cc("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--race", "2", "--allow-labhand", "--no-mast", check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("--no-mast needs --why", p.stderr)
        self.assertEqual(self.state(), before)


class TestMastAutoFailClosed(AutoBase):
    def refused(self, more, env=None, beacon=True):
        before = self.state()
        _, p = self.task(*more, env=env, check=False)
        self.assertEqual(p.returncode, 2, (more, p.stdout, p.stderr))
        self.assertIn("Mast is required", p.stderr)
        self.assertIn("--no-mast --why", p.stderr)          # names the opt-out
        self.assertEqual(self.state(), before, more)
        if beacon:
            _, q = self.beacon_job(*more, env=env, check=False)
            self.assertEqual(q.returncode, 2, (more, q.stdout, q.stderr))
            self.assertIn("Mast is required", q.stderr)
            self.assertEqual(self.state(), before, more)
        self.assertEqual(self.setups(), [])
        return p.stderr

    def test_mast_auto_fail_closed_mast_not_installed(self):
        err = self.refused(("--allow-labhand",), env={"CCBRIDGE_MAST_BIN": str(self.tmp / "no-mast")})
        self.assertIn("cannot be set up", err)
        self.assertIn("is not an executable file", err)

    def test_mast_auto_fail_closed_policy_missing(self):
        self.cc("config", f"mast_policy={self.tmp / 'gone.toml'}")
        err = self.refused(("--allow-labhand",))
        self.assertIn("no policy file", err)

    def test_mast_auto_fail_closed_without_lab_tools(self):
        err = self.refused(("--hold", "kali"), beacon=False)
        self.assertIn("lab hold kali", err)
        self.assertIn("only in front of the lab tools", err)
        err = self.refused(("--untrusted", "malware samples"))
        self.assertIn("--untrusted: malware samples", err)

    def test_mast_auto_fail_closed_with_chrome(self):
        err = self.refused(("--allow-labhand", "--chrome"), beacon=False)
        self.assertIn("--chrome is never given with it", err)

    def test_mast_auto_fail_closed_no_tomllib(self):
        from unittest import mock
        from ccbridge import mast_policy
        cfg = dict(config.load(), mast_policy=str(self.policy), mast_bin=self.mast_bin)
        with mock.patch.object(mast_policy, "_interpreters", lambda b: ["/usr/bin/false", str(self.tmp / "none")]):
            with self.assertRaises(orch_mast.MastRefused) as cm:
                orch_mast.auto_decide(cfg, allow_labhand=True)
        self.assertIn("no Python with tomllib", str(cm.exception))
        self.assertIn("--no-mast --why", str(cm.exception))
        with mock.patch.object(mast_policy, "_interpreters", lambda b: [sys.executable]):
            if TOMLLIB:
                self.assertEqual(orch_mast.auto_decide(cfg, allow_labhand=True)[0], "")

    def test_mast_auto_fail_closed_opt_out_still_starts(self):
        env = {"CCBRIDGE_MAST_BIN": str(self.tmp / "no-mast")}
        t, p = self.task("--allow-labhand", "--no-mast", "--why", WHY, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIsNone(tasks.resolve(t.id).data.get("mast"))
        self.wait_job(t)


class TestMastHoldAddedLater(AutoBase):
    """Review F01: `task hold TASK kali` on a task without Mast is the configuration `task new --hold kali` refuses."""

    def snap(self, t):
        t = tasks.resolve(t.id)
        return json.dumps(t.data, sort_keys=True), self.decisions(t)

    def test_mast_hold_added_later_refused_without_opt_out(self):
        t, p = self.task()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t)
        before = self.snap(t)
        for more, why in (((), "Mast is required (lab hold kali)"),
                          (("--no-mast",), "--no-mast needs --why"),
                          (("--no-mast", "--why", "short"), "at least 8 characters")):
            q = self.cc("task", "hold", t.id, "kali", *more, check=False)
            self.assertEqual(q.returncode, 2, (more, q.stdout, q.stderr))
            self.assertIn(why, q.stderr, more)
            self.assertEqual(self.snap(t), before, more)            # a refusal changes nothing
        q = self.cc("task", "hold", t.id, "utm", "kali", check=False)
        self.assertIn("--no-mast --why", q.stderr)                  # names the opt-out
        self.assertIn("lab hold kali, utm", q.stderr)
        self.assertEqual(self.snap(t), before)
        self.assertEqual(self.cc("task", "hold", t.id, "--clear").returncode, 0)   # nothing lab-added: no question

    def test_mast_hold_added_later_with_reason_is_recorded(self):
        t, _ = self.task()
        self.wait_job(t)
        out = self.cc("task", "hold", t.id, "kali", "--no-mast", "--why", WHY).stdout
        self.assertIn(f"Mast off: --no-mast ({WHY}); untrusted: lab hold kali", out)
        d = tasks.resolve(t.id).data
        self.assertEqual(d["holds"], ["kali"])
        self.assertIsNone(d.get("mast"))
        self.assertEqual(d["mast_auto"], {"on": False, "auto": True, "reasons": ["lab hold kali"], "opt_out": WHY})
        dec = self.decisions(t)
        self.assertIn("--no-mast: Mast off for untrusted work (lab hold kali)", dec)
        self.assertIn(f"Why: {WHY}", dec)
        self.assertIn(f"mast off: --no-mast, why: {WHY}", self.cc("task", "show", t.id).stdout)
        # the recorded opt-out covers a later lab hold; --no-mast with nothing lab-added is refused
        self.assertIn("under the recorded opt-out", self.cc("task", "hold", t.id, "kali", "utm").stdout)
        q = self.cc("task", "hold", t.id, "--clear", "--no-mast", "--why", WHY, check=False)
        self.assertEqual(q.returncode, 2, q.stdout + q.stderr)

    @WIRES
    def test_mast_hold_added_later_task_with_mast_needs_nothing(self):
        t, p = self.task("--allow-labhand")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.wait_job(t)
        self.assertEqual(self.cc("task", "hold", t.id, "kali").returncode, 0)
        q = self.cc("task", "hold", t.id, "kali", "utm", "--no-mast", "--why", WHY, check=False)
        self.assertEqual(q.returncode, 2, q.stdout + q.stderr)
        self.assertIn("runs with Mast", q.stderr)
        self.assertEqual(tasks.resolve(t.id).data["holds"], ["kali"])


if __name__ == "__main__":
    unittest.main()
