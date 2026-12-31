# -*- coding: utf-8 -*-
"""Every hand-out names its model and why (`ccbridge/model_table.py`): what is refused before anything exists, what the table
forbids, a continued job, `local` not ready, what is stored. A review's model: `tests/test_model_table_review.py`."""
import argparse
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store_both  # noqa: E402
from model_args import job_of  # noqa: E402
from test_allow_desktop import make_labhand, register  # noqa: E402
from test_ccbridge import DETACH  # noqa: E402
from test_g11c import ASK, AUTO_ON  # noqa: E402
from test_local_model import AWAY, LocalBase  # noqa: E402

from ccbridge import (ab_experiment, config, jobs, ledgerio, localmodel, model_table, orch_board, orch_plans, orch_tasks,  # noqa: E402
                      recover_jobs, resources, stopall_parts, tasks)

WHY = "a bug with a known cause"
CTX = "max_session_context_tokens="
CRASH = {"FAKE_BEACON_CRASH": "1"}                  # the job ends `failed`, its problem open: the task can go on
KALI = ("--hold", "kali", "--no-mast", "--why", "nothing real runs there")


class TableBase(LocalBase):
    def setUp(self):
        super().setUp()
        self.env["CLAUDE_CONFIG_DIR"] = str(self.tmp / "claude-config")
        register(self.tmp / "claude-config", make_labhand(self.tmp / "lab"))

    def raw(self, *args, extra_env=None):
        """The CLI as typed: no helper adds a model."""
        return subprocess.run([*DETACH, sys.executable, "-m", "ccbridge", *map(str, args)], capture_output=True, text=True,
                              env=dict(self.env, **(extra_env or {})), cwd=str(self.tmp), timeout=300)

    def new_args(self, *more):
        return ("task", "new", "--kind", "build", "--repo", self.repo, "--spec", self.spec, "--checklist", self.ck, "--no-window", *more)

    def made(self, *more, args=None, extra_env=None):
        before = {t.id for t in tasks.all_tasks()}
        p = self.raw(*(args or self.new_args()), *more, extra_env=extra_env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.settle_all()
        return self.only_new_task(before), p.stdout

    def state(self):
        """Everything a refusal must leave alone."""
        return [t.p("task.json").read_text() for t in tasks.all_tasks()], [j.id for j in jobs.all_jobs()], \
            {p.name: p.read_text() for p in self.home.glob("ab/*.json")}, sorted(p.name for p in (self.tmp / "wt").glob("*"))

    def refused(self, *args, says=()):
        before = self.state()
        p = self.raw(*args)
        self.assertEqual(p.returncode, 2, (args, p.stdout, p.stderr))
        for s in says:
            self.assertIn(s, p.stderr, args)
        self.assertEqual(self.state(), before, args)
        return p.stderr

    def init_sets(self, run):
        for ln in self.beacon_log.read_text().splitlines():
            argv = json.loads(ln)
            if argv[0] == "init" and argv[1] == run:
                return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--set"]
        return None

    def experiment(self, arms, only):
        """An A/B experiment that is on, its next draw `only`."""
        ab = dict(config.DEFAULTS["ab_experiment"], enabled=True, arms=arms, name="cost-" + "-".join(sorted(arms)))
        self.configure("ab_experiment=" + json.dumps(ab))
        (self.home / "ab").mkdir(exist_ok=True)
        store_both.put_doc(self.home / "ab" / f"{ab['name']}.json",
                           {"experiment": ab["name"], "arms": sorted(arms), "block_size": ab["block_size"], "remaining": [only]})
        return ab["name"]


class TestModelTableRefusal(TableBase):
    def bare(self, command):
        """`command` without a model or a reason."""
        return {"run": ("run", "--cwd", self.project, "--prompt", "go"),
                "beacon": ("beacon", "--cwd", self.project, "--checklist", self.ck, "--no-window"),
                "task": self.new_args()}[command]

    def neither(self, args):
        self.refused(*args, says=("--model and --model-why are missing", "nothing was started"))
        self.refused(*args, "--model-why", WHY, says=("--model is missing",))

    def test_model_table_run_without_model_is_refused(self):
        self.neither(self.bare("run"))

    def test_model_table_beacon_without_model_is_refused(self):
        self.neither(self.bare("beacon"))

    def test_model_table_task_new_without_model_is_refused(self):
        self.neither(self.bare("task"))

    def test_model_table_review_new_without_model_is_refused(self):
        t, _ = self.made("--model", "opus", "--model-why", WHY)
        self.neither(("review", "new", t.id))
        self.refused("review", "new", t.id, "--model", "opus", says=("--model-why is missing",))

    def test_model_table_missing_why_is_refused(self):
        for command in ("run", "beacon", "task"):
            self.refused(*self.bare(command), "--model", "opus", says=("--model-why is missing",))
        for why, says in (("short", "at least 8 characters"), ("two lines\nof reason", "one line"), ("         ", "--model-why is missing")):
            self.refused(*self.bare("task"), "--model", "opus", "--model-why", why, says=(says,))

    def test_model_table_refusal_prints_the_table(self):
        for command in ("run", "beacon", "task"):
            self.refused(*self.bare(command), says=(model_table.text(),))
        self.refused(*self.bare("task"), "--model", "opus", says=(model_table.text(),))

    def test_model_table_refusal_creates_nothing(self):
        for command in ("run", "beacon", "task"):
            self.refused(*self.bare(command))
        self.assertEqual((tasks.all_tasks(), jobs.all_jobs()), ([], []))
        self.assertFalse(self.beacon_log.exists() and self.beacon_log.read_text(), "beacon was called")

    def test_model_table_text_is_the_table(self):
        out = model_table.text().splitlines()
        for row in model_table.ROWS:
            self.assertTrue(any(all(c in ln for c in row) for ln in out), row)

    def test_model_table_small_needs_none(self):
        small = ("task", "new", "--small", "--repo", self.repo, "--title", "Fix it", "--do", "README.md must say hallo.",
                 "--verify", "grep -q hallo README.md", "--no-window")
        t, out = self.made(args=small)
        self.assertEqual((t.data["model"], t.data["model_why"]), ("local", t.data["small"]["model_why"]))
        self.assertIn(t.data["model_why"], out)
        t, _ = self.made("--model", "sonnet", args=small)
        self.assertEqual(t.data["model"], "sonnet")
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, args=small)
        self.assertEqual(t.data["model_why"], WHY)

    def test_model_table_ab_experiment_with_a_model_arm_needs_none(self):
        arms = {"control": {}, "sonnet": {"model": "sonnet"}}
        for arm, model in (("sonnet", "sonnet"), ("control", "")):
            name = self.experiment(arms, arm)
            t, _ = self.made()
            self.assertEqual((t.data["model"], t.data["model_why"]), (model, f"A/B experiment {name}: arm {arm}"))
        self.experiment(arms, "sonnet")
        self.refused(*self.new_args("--no-ab"), says=("are missing",))              # not eligible: no arm names one
        t, _ = self.made("--model", "opus", "--model-why", WHY)
        self.assertNotIn("ab", t.data)

    def test_model_table_ab_without_model_arms_needs_one_and_stays_eligible(self):
        name = self.experiment({"control": {}, "slow": {"sets": ["verify_timeout=900"]}}, "slow")
        self.refused(*self.new_args(), says=("are missing",))
        t, _ = self.made("--model", "opus", "--model-why", WHY)
        self.assertEqual((t.data["ab"]["experiment"], t.data["ab"]["arm"]), (name, "slow"))
        self.assertEqual((t.data["model"], t.data["model_why"]), ("opus", WHY))

    def test_model_table_ab_refusal_spends_no_draw(self):
        name = self.experiment({"control": {}, "cheap": {"model": "haiku"}}, "cheap")
        for more in (("--allow-desktop",), ("--no-ab",), ("--model", "opus"), ("--model-why", WHY)):
            self.refused(*self.new_args(*more), says=("missing",))      # `state` holds the draws
        t, _ = self.made()                                              # the draw that was left
        self.assertEqual((t.data["ab"]["experiment"], t.data["ab"]["arm"], t.data["model"]), (name, "cheap", "haiku"))


class TestModelTableForbidden(TableBase):
    def test_model_table_full_names_count_by_family(self):
        for name, fam in (("local", "local"), ("haiku", "haiku"), ("claude-haiku-5-5", "haiku"), ("claude-3-5-haiku-20241022", "haiku"),
                          ("sonnet", "sonnet"), ("claude-sonnet-5-6", "sonnet"), ("opus[1m]", "opus"), ("claude-fable-5-2", "fable"),
                          ("gpt-x", ""), ("", ""), (None, "")):
            self.assertEqual(model_table.family(name), fam, name)

    def test_model_table_restricted_sees_every_kind(self):
        for d in ({"untrusted": "logs"}, {"mast": {"policy": "p"}}, {"mast_wiring": {"a": 1}}, {"mast_auto": {"on": True}},
                  {"mast_auto": {"reasons": ["x"]}}, {"mast_auto": {"repo_test": "x"}}, {"mast_auto": "broken"},
                  {"allow_labhand": True}, {"allow_labhand": False, "had_labhand": True}, {"holds": ["kali"]}, {"allow_desktop": True},
                  {"want_chrome": True}, {"holds": [], "had_lab_hold": True}):
            self.assertTrue(model_table.restricted(d), d)
            for m in ("local", "haiku", "claude-haiku-5-5"):
                self.assertTrue(model_table.forbidden(m, d), (m, d))
            for m in ("sonnet", "opus", "gpt-x", ""):
                self.assertEqual(model_table.forbidden(m, d), "", (m, d))
        for d in ({"holds": ["something"], "mast_auto": {"on": False}}, {"want_chrome": None}, {"want_chrome": False}):
            self.assertEqual(model_table.restricted(d), "")

    def weak(self, *more, args=None):
        for m in ("local", "haiku", "claude-haiku-5-5"):
            self.refused(*(args or self.new_args()), "--model", m, "--model-why", WHY, *more,
                         says=("never for untrusted or lab work", "The model table:"))

    def test_model_table_untrusted_refuses_local_and_haiku(self):
        self.weak("--untrusted", "a page")

    def test_model_table_lab_hold_refuses_local_and_haiku(self):
        self.weak(*KALI)
        self.weak("--allow-labhand")

    def test_model_table_desktop_counts_as_lab(self):
        self.weak("--allow-desktop")

    def test_model_table_bare_beacon_job_is_checked_too(self):
        bare = ("beacon", "--cwd", self.project, "--checklist", self.ck, "--no-window", "--model-why", WHY)
        self.refused(*bare, "--allow-labhand", "--model", "haiku", says=("never for untrusted or lab work",))
        self.refused(*bare, "--model", "local", says=("not for a bare beacon job",))

    def test_model_table_continue_of_lab_work_refuses_haiku(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, *KALI)
        for m in ("haiku", "local"):
            self.refused("task", "continue", t.id, "--no-window", "--model", m, "--model-why", WHY, says=("never for untrusted or lab work",))

    def test_model_table_hold_of_the_lab_on_local_is_refused(self):
        for m in ("local", "haiku"):
            t, _ = self.made("--model", m, "--model-why", WHY)
            self.assertEqual(t.data["model"], m)
            self.refused("task", "hold", t.id, "kali", says=("another model first",))
            self.assertEqual(self.raw("task", "hold", t.id, "a-printer").returncode, 0)        # no lab hold

    def test_model_table_asked_chrome_refuses_haiku_and_local(self):
        self.weak("--chrome")
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, "--chrome")
        self.assertIs(t.data["want_chrome"], True)
        for m in ("haiku", "local"):
            self.refused("task", "continue", t.id, "--no-window", "--model", m, "--model-why", WHY, says=("--chrome",))
        self.assertEqual(model_table.instead(config.load(), {"model": "local", "want_chrome": True})[0], "local")      # its server answers
        self.away()
        self.assertEqual(model_table.instead(config.load(), {"model": "local", "want_chrome": True})[0], "sonnet")

    def test_model_table_chrome_not_asked_changes_nothing(self):
        self.configure("worker_chrome=true")
        for more, want in (((), None), (("--no-chrome",), False)):
            t, _ = self.made("--model", "haiku", "--model-why", WHY, *more)
            self.assertEqual((t.data["model"], t.data["want_chrome"]), ("haiku", want))
            self.assertEqual(model_table.restricted(t.data), "")

    def opted_out(self):
        """A task with an opt-out from Mast before it had any lab hold: a hold that comes later leaves no reason in `mast_auto`."""
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, "--no-mast", "--why", KALI[-1], extra_env=CRASH)
        self.assertEqual(model_table.restricted(t.data), "")
        return t

    def holds(self, t, *args):
        p = self.raw("task", "hold", t.id, *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return tasks.resolve(t.id).data

    def after_a_job_in_the_lab(self):
        t = self.opted_out()
        self.holds(t, "kali")
        p = self.raw("task", "continue", t.id, "--no-window", extra_env=CRASH)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.settle_all()
        self.assertEqual(tasks.resolve(t.id).last_job.meta["holds"], ["kali"])
        return t

    def test_model_table_cleared_lab_hold_stays_lab_work(self):
        t = self.after_a_job_in_the_lab()
        d = self.holds(t, "--clear")
        self.assertEqual((d["holds"], d["had_lab_hold"], d.get("had_labhand")), ([], True, None))
        for m in ("haiku", "local"):
            self.refused("task", "continue", t.id, "--no-window", "--model", m, "--model-why", WHY, says=("a lab hold it gave back",))
        self.holds(t, "a-printer")          # a later change of holds does not end it
        self.assertEqual(model_table.restricted(self.holds(t, "--clear")), "a lab hold it gave back")

    def test_model_table_lab_hold_exchanged_stays_lab_work(self):
        t = self.after_a_job_in_the_lab()
        self.assertEqual(model_table.restricted(self.holds(t, "a-printer")), "a lab hold it gave back")

    def test_model_table_lab_hold_no_job_ran_with_does_not_count(self):
        t = self.opted_out()                # its one job had no hold
        self.holds(t, "kali")
        d = self.holds(t, "--clear")
        self.assertEqual((d["holds"], d.get("had_lab_hold"), model_table.restricted(d)), ([], None, ""))
        t.update(holds=["kali"])
        with mock.patch.object(type(t), "jobs", []):                    # a job whose record is gone: in doubt it had the hold
            self.assertEqual(model_table.gave_back(t), {"had_lab_hold": True})

    def test_model_table_resume_is_checked_too(self):
        j = jobs.new_job("x", "claude", cwd=str(self.project), model="sonnet", model_why=WHY, session_id="s", untrusted="a page")
        j.end("done", {"session_id": "s"})
        self.refused("resume", j.id, "--prompt", "on", "--model", "haiku", "--model-why", WHY, says=("untrusted",))


class TestModelTableContinue(TableBase):
    def go(self, t, *more):
        p = self.raw("task", "continue", t.id, "--no-window", *more, extra_env=CRASH)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.settle_all()
        return p.stdout

    def pairs(self, t):
        return [(j.meta["model"], j.meta["model_why"]) for j in tasks.resolve(t.id).jobs]

    def test_model_table_continue_keeps_and_prints(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, extra_env=CRASH)
        self.assertIn(f"model sonnet ({WHY})", self.go(t))
        self.assertEqual(self.pairs(t), [("sonnet", WHY)] * 2)

    def test_model_table_resume_keeps_and_prints(self):
        j = jobs.new_job("x", "claude", cwd=str(self.project), model="opus", model_why=WHY, session_id="s")
        j.end("done", {"session_id": "s"})
        p = self.raw("resume", j.id, "--prompt", "on", "--no-window", extra_env={"CCBRIDGE_CLAUDE": str(self.fake)})
        self.assertIn(f"model opus ({WHY})", p.stdout, p.stderr)
        self.assertEqual([(x.meta["model"], x.meta["model_why"]) for x in jobs.all_jobs()], [("opus", WHY)] * 2)

    def test_model_table_change_without_why_is_refused(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, extra_env=CRASH)
        go = ("task", "continue", t.id, "--no-window")
        self.refused(*go, "--model", "opus", says=("--model-why is missing", "another model than sonnet"))
        self.refused(*go, "--model-why", WHY, says=("goes with --model",))
        j = jobs.new_job("x", "claude", cwd=str(self.project), model="opus", model_why=WHY, session_id="s")
        j.end("done", {"session_id": "s"})
        self.refused("resume", j.id, "--prompt", "on", "--model", "sonnet", says=("--model-why is missing",))

    def test_model_table_change_with_why_is_logged(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, extra_env=CRASH)
        new = "two rounds failed on it"
        self.assertIn(f"model opus ({new})", self.go(t, "--model", "opus", "--model-why", new))
        self.assertEqual(self.pairs(t), [("sonnet", WHY), ("opus", new)])
        log = tasks.resolve(t.id).read("decisions.md")
        self.assertIn("model=opus", log)
        self.assertIn(new, log)

    def test_model_table_old_task_and_job_say_no_reason_recorded(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, extra_env=CRASH)
        t.update(model_why=None)
        p = self.raw("task", "continue", t.id, "--no-window")
        self.assertIn("model sonnet (no reason recorded)", p.stdout, p.stderr)
        self.settle_all()
        j = jobs.new_job("x", "claude", cwd=str(self.project), model="opus", session_id="s")
        j.end("done", {"session_id": "s"})
        self.refused("resume", j.id, "--prompt", "on", "--model", "sonnet", says=("--model-why is missing",))
        p = self.raw("resume", j.id, "--prompt", "on", "--no-window", extra_env={"CCBRIDGE_CLAUDE": str(self.fake)})
        self.assertIn("model opus (no reason recorded)", p.stdout, p.stderr)

    def resumed_without_a_why(self, how):
        """`how` resumes a job through a Namespace that has no `model_why` (an older caller's)."""
        real, got, sid = argparse.Namespace, [], f"s{len(jobs.all_jobs())}"
        j = jobs.new_job("x", "claude", cwd=str(self.project), model="opus", model_why=WHY, session_id=sid)
        j.end("lost", {"session_id": sid})
        with mock.patch.dict(os.environ, self.env), \
                mock.patch("ccbridge.cli_jobs.launch", side_effect=lambda job, *a: got.append(job) or 0), \
                mock.patch.object(argparse, "Namespace", lambda **kw: real(**{k: v for k, v in kw.items() if k != "model_why"})):
            said = how(j)
        self.assertEqual([(x.meta["model"], x.meta["model_why"]) for x in got], [("opus", WHY)], said)
        got[0].end("done", {"session_id": sid})             # its working tree is free again

    def test_model_table_recover_and_stopall_resume_still_work(self):
        for how in (stopall_parts._resume_bare, lambda j: recover_jobs.resume_bare({"job": j}, config.load(), 1)):
            self.resumed_without_a_why(how)

    def test_model_table_two_failed_rounds_hint(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY)
        reject = {"op": "verify", "node": "P1", "verdict": "rejected"}
        graph = Path(t.data["beacon_run"]) / "graph.json"
        for events, reviews, hint in (([reject], {}, False), ([reject, reject], {}, True), ([], {"r": {"findings": {"F1": "P2"}}}, False),
                                      ([reject], {"r": {"findings": {"F1": "P2", "F2": "P3"}}}, True),
                                      ([], {"r": {"findings": {"F1": "skipped: no"}}, "q": {"findings": {}}}, False)):
            graph.write_text(json.dumps({"events": events}))
            t.update(reviews=reviews)
            self.assertEqual(bool(model_table.stronger(t)), hint, (events, reviews))
        t.update(reviews={r: {"findings": {"F1": "P2"}} for r in "ab"})
        self.assertIn("--model opus", model_table.stronger(t))
        t.update(model="opus")
        self.assertEqual(model_table.stronger(t), "")


class TestModelTableFallback(TableBase):
    def test_model_table_local_away_run_takes_haiku(self):
        self.away()
        p = self.raw("run", "--cwd", self.project, "--prompt", "go", "--model", "local", "--model-why", "reading the store docs",
                     "--no-window", extra_env={"CCBRIDGE_CLAUDE": str(self.fake)})
        self.assertEqual(p.returncode, 0, p.stderr)
        m = jobs.resolve().meta
        self.assertEqual((m["model"], m["model_why"]), ("haiku", f"reading the store docs; local not ready: {AWAY}"))
        self.assertIn(m["model_why"], p.stdout)

    def test_model_table_local_away_task_takes_sonnet(self):
        self.away()
        t, _ = self.made("--model", "local", "--model-why", WHY)
        self.assertEqual((t.data["model"], t.last_job.meta["model"]), ("sonnet", "sonnet"))

    def test_model_table_local_away_reason_is_recorded(self):
        self.away()
        t, out = self.made("--model", "local", "--model-why", WHY)
        both = f"{WHY}; local not ready: {AWAY}"
        self.assertEqual((t.data["model_why"], t.last_job.meta["model_why"]), (both, both))
        self.assertIn(both, out)
        self.assertIn("local not ready", t.read("decisions.md"))

    def test_model_table_queued_task_falls_back(self):
        with mock.patch.dict(os.environ, self.env):
            t, _ = orch_tasks.create_task(dict(config.load(), max_parallel=0), str(self.repo), "x", "# x", "- [ ] P1 x\n",
                                          model="local", model_why=WHY, window=False)
        self.assertEqual((t.data["model"], t.jobs), ("local", []))                 # queued: nothing is decided yet
        self.away()
        self.cc("tick", "--no-window")
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual([j.meta["model"] for j in t.jobs], ["sonnet"])
        self.assertEqual(t.data["model_why"], f"{WHY}; local not ready: {AWAY}")

    def test_model_table_auto_continue_falls_back(self):
        t, _ = self.made("--model", "local", "--model-why", WHY, extra_env=ASK)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec: Ve answered name = Ada", extra_env=ASK)
        self.cc("config", AUTO_ON, "auto_round_grace=0")
        self.away()
        self.assertIn("auto: continued", self.cc("tick", "--no-window", extra_env=ASK).stdout)
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual([j.meta["model"] for j in t.jobs], ["local", "sonnet"])
        self.assertIn(AWAY, t.data["model_why"])

    def test_model_table_lost_claim_keeps_local(self):
        """Store on: another start took the slot between the check and the claim. The task waits as it was; its next start decides."""
        with mock.patch.dict(os.environ, self.env):
            t, _ = orch_tasks.create_task(dict(config.load(), max_parallel=0), str(self.repo), "x", "# x", "- [ ] P1 x\n",
                                          model="local", model_why=WHY, window=False)
            self.away()
            asked = []

            def lost(*a, **meta):
                asked.append((meta["model"], meta["model_why"]))
                raise resources.NotNow("no worker slot is free")
            with mock.patch.object(jobs, "new_job", side_effect=lost):
                job, _ = orch_tasks.start_task(t, config.load(), window=False)
        both = f"{WHY}; local not ready: {AWAY}"
        t = tasks.resolve(t.id)
        self.assertEqual((job, t.status(), t.jobs, asked), (None, "queued", [], [("sonnet", both)]))
        self.assertEqual((t.data["model"], t.data["model_why"]), ("local", WHY))
        self.assertNotIn("local not ready", t.read("decisions.md"))
        self.cc("tick", "--no-window")
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual((t.data["model"], t.data["model_why"], [j.meta["model"] for j in t.jobs]), ("sonnet", both, ["sonnet"]))

    def queued_again(self):
        """A task on `local` that ran once and waits for a slot; the server is away now."""
        t, _ = self.made("--model", "local", "--model-why", WHY, extra_env=CRASH)
        orch_tasks.continue_task(t, dict(config.load(), max_parallel=0), window=False)
        self.away()
        t = tasks.resolve(t.id)
        self.assertEqual((t.status(), t.data["model"], len(jobs.all_jobs())), ("queued", "local", 1))
        return t

    def test_model_table_fallback_beacon_refuses_leaves_no_job(self):
        real = ledgerio.call

        def fails(py, home, run, op, **kw):
            if op == "set_config":
                raise ledgerio.LedgerOpError("ledger op 'set_config' timed out")
            return real(py, home, run, op, **kw)
        with mock.patch.dict(os.environ, self.env):
            t = self.queued_again()
            with mock.patch.object(ledgerio, "call", side_effect=fails):
                for _ in range(2):
                    self.assertIn("timed out", orch_board.tick(config.load(), window=False)[0])
                    t = tasks.resolve(t.id)
                    self.assertEqual((len(jobs.all_jobs()), len(t.jobs), t.status(), t.data["model"]), (1, 1, "queued", "local"))
            orch_board.tick(config.load(), window=False)         # beacon answers again
            self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual(([j.meta["model"] for j in t.jobs], len(jobs.all_jobs())), (["local", "sonnet"], 2))

    def test_model_table_lost_claim_puts_the_limit_back(self):
        real, sent = ledgerio.call, []

        def call(py, home, run, op, **kw):
            if op == "set_config":
                sent.extend(tuple(p) for p in kw["pairs"])
            return real(py, home, run, op, **kw)
        with mock.patch.dict(os.environ, self.env):
            t = self.queued_again()
            with mock.patch.object(ledgerio, "call", side_effect=call), \
                    mock.patch.object(jobs, "new_job", side_effect=resources.NotNow("no worker slot is free")):
                self.assertIsNone(orch_tasks.start_task(t, config.load(), window=False)[0])
        old, t = localmodel.context_of(config.load(), t.data), tasks.resolve(t.id)
        self.assertEqual(sent, [(localmodel.CTX_KEY, str(model_table.CONTEXT)), (localmodel.CTX_KEY, old)])
        self.assertEqual((t.status(), t.data["model"], len(t.jobs)), ("queued", "local", 1))

    def test_model_table_lost_claim_keeps_a_limit_set_by_hand(self):
        with mock.patch.dict(os.environ, self.env):
            t, cfg = self.queued_again(), config.load()
            orch_plans.run_config(cfg, t, [localmodel.CTX_KEY + "=60000"])
            during = []

            def lost(*a, **kw):
                during.append(int(orch_plans.run_config(cfg, t)[0][localmodel.CTX_KEY]))
                raise resources.NotNow("no worker slot is free")
            with mock.patch.object(jobs, "new_job", side_effect=lost):
                self.assertIsNone(orch_tasks.start_task(t, cfg, window=False)[0])
            t = tasks.resolve(t.id)
            self.assertEqual((t.status(), t.data["model"], len(t.jobs)), ("queued", "local", 1))
            self.assertEqual(during, [model_table.CONTEXT])     # the fallback's own limit was in the run meanwhile
            self.assertEqual(int(orch_plans.run_config(cfg, t)[0][localmodel.CTX_KEY]), 60000)

    def test_model_table_away_not_set_up_is_not_ready(self):
        self.setup_model(url="", name="")
        t, _ = self.made("--model", "local", "--model-why", WHY)
        self.assertEqual(t.data["model"], "sonnet")
        self.assertIn("local not ready: the model `local` is not set up", t.data["model_why"])

    def test_model_table_away_any_start_changes_the_model(self):
        t, _ = self.made("--model", "local", "--model-why", WHY)
        self.assertEqual(t.last_job.meta["model"], "local")
        self.away()
        with mock.patch.dict(os.environ, self.env):         # no CLI: the start every queued or recovered task goes through
            orch_tasks.start_task(t, config.load(), window=False)
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual([j.meta["model"] for j in t.jobs], ["local", "sonnet"])
        self.assertIn(AWAY, t.data["model_why"])

    def test_model_table_wrong_address_is_refused(self):
        self.setup_model(url="http://192.0.2.1:8000")
        both = (("run", "--cwd", self.project, "--prompt", "go"), self.new_args())
        for args in both:
            self.refused(*args, "--model", "local", "--model-why", WHY, says=("loopback",))
        self.setup_model()
        for args in both:
            self.refused(*args, "--model", "local", "--model-why", WHY, "--billing", "api", says=("exclude each other",))

    def test_model_table_haiku_gets_90000(self):
        for model, has in (("haiku", True), ("claude-haiku-5-5", True), ("opus", False)):
            t, _ = self.made("--model", model, "--model-why", WHY)
            self.assertEqual(CTX + "90000" in self.init_sets(t.data["beacon_run"]), has, model)
        p = self.raw("beacon", "--cwd", self.project, "--checklist", self.ck, "--no-window", "--model", "haiku", "--model-why", WHY)
        self.assertIn(CTX + "90000", self.init_sets(job_of(p).meta["beacon_run"]))
        self.settle_all()

    def test_model_table_set_outranks_the_mark(self):
        t, _ = self.made("--model", "haiku", "--model-why", WHY, "--set", CTX + "70000")
        got = [x for x in self.init_sets(t.data["beacon_run"]) if x.startswith(CTX)]
        self.assertEqual(got[-1], CTX + "70000")
        self.assertNotIn(CTX + "90000", got)

    def test_model_table_change_to_haiku_changes_the_mark(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, extra_env=CRASH)
        for model, mark in (("haiku", "90000"), ("opus", "150000")):
            p = self.raw("task", "continue", t.id, "--no-window", "--model", model, "--model-why", WHY, extra_env=CRASH)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.settle_all()
            self.assertIn(mark, self.cc("config", t.id).stdout)


class TestModelTableStored(TableBase):
    def test_model_table_stored_in_task_and_job(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY)
        for d in (t.data, t.last_job.meta):
            self.assertEqual((d["model"], d["model_why"]), ("sonnet", WHY))

    def test_model_table_shown_in_task_show(self):
        t, out = self.made("--model", "sonnet", "--model-why", WHY)
        self.assertIn(f"model sonnet ({WHY})", out)
        self.assertIn(f"model sonnet ({WHY})", self.raw("task", "show", t.id).stdout)
        self.assertIn(f"model sonnet ({WHY})", self.raw("board").stdout)
        self.assertIn(WHY, t.read("decisions.md"))

    def test_model_table_create_task_without_why_still_works(self):
        with mock.patch.dict(os.environ, self.env):
            cfg, args = config.load(), (str(self.repo), "x", "# x", "- [ ] P1 x\n")
            for c, more, model, why in ((cfg, {}, "", ""), (cfg, {"model": "opus"}, "opus", ""),
                                        (cfg, {"model": "opus", "extra": {"token_audit": "k"}}, "opus", "rule: the token audit"),
                                        (dict(cfg, worker_model="sonnet"), {}, "sonnet", "rule: the config's default")):
                t, _ = orch_tasks.create_task(c, *args, window=False, **more)
                self.settle_all()
                self.assertEqual((t.data["model"], t.data["model_why"]), (model, why), more)
        self.assertIsNone(jobs.new_job("bare", "claude", cwd=str(self.project)).meta.get("model_why"))

    def test_model_table_experiment_eligible_rule(self):
        ab = dict(config.DEFAULTS["ab_experiment"], enabled=True, arms={"control": {}, "slow": {"sets": ["verify_timeout=9"]}})
        self.assertTrue(ab_experiment.eligible({"ab_experiment": ab}, model="opus"))
        ab["arms"]["cheap"] = {"model": "sonnet"}
        self.assertFalse(ab_experiment.eligible({"ab_experiment": ab}, model="opus"))


class TestModelTableRoutes(store_both.StoreOn, TableBase):
    def test_model_table_routes_reason_is_the_text(self):
        t, _ = self.made("--model", "sonnet", "--model-why", WHY, extra_env=CRASH)
        new = "two rounds failed on it"
        p = self.raw("task", "continue", t.id, "--no-window", "--model", "opus", "--model-why", new, extra_env=CRASH)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.settle_all()
        rows = self.db.admin("SELECT chosen, chosen_by, reason FROM routes ORDER BY attempt")
        self.assertEqual([(r[0], r[2]) for r in rows], [("sonnet", WHY), ("opus", new)])
        self.assertTrue(all(r[1] in ("ve", "orchestrator") for r in rows), rows)        # somebody chose: no rule


if __name__ == "__main__":
    unittest.main()
