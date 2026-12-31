# -*- coding: utf-8 -*-
"""The A/B experiment on new tasks (docs/ab-experiment.md): off by default, permuted-block assignment applied to the
task and its run and recorded in task.json `ab`, ineligible tasks untouched, `ab on|off|status`, `task show`."""
import contextlib
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import detach  # noqa: E402
import store_both  # noqa: E402
from model_args import KIND, named  # noqa: E402
from test_eureka_tasks import EurekaBase  # noqa: E402
from test_tasks import ROOT  # noqa: E402

from ccbridge import ab_experiment, cli, config, tasks  # noqa: E402

ROT = "max_session_context_tokens=100000"
DEFAULT_ROT = "max_session_context_tokens=150000"
# draws in a process of its own; the sleep between a draw's read and its write makes an unlocked draw lose updates.
# 5 draws, not a whole block of 6: unlocked processes in lockstep would each draw a balanced block of their own
DRAWER = """
import json, time
from ccbridge import ab_experiment, config, jobs
write = jobs.write_json
jobs.write_json = lambda *a: (time.sleep(0.02), write(*a))
print(json.dumps([ab_experiment.draw(config.DEFAULTS["ab_experiment"]) for _ in range(5)]))
"""


# `ab off` in a process of its own (pane B), which says when it is about to ask for the lock
AB_OFF = """
import sys
from ccbridge import cli, jobs
locked = jobs.locked
jobs.locked = lambda p: (print("asks", p.name, flush=True), locked(p))[1]
sys.exit(cli.main(["ab", "off"]))
"""


class TestAb(EurekaBase):
    def fill(self, argv):
        """As typed while an experiment that is on sets the model of this task; else with a model like every other test."""
        sets = [a for a in argv if a.startswith("max_session_context_tokens=")]
        on = [x for x in ab_experiment.experiments(config.load()) if x.get("enabled") and ab_experiment.sets_model(x)]
        if on and not sets and not {"--no-ab", "--req", "--after", "--model"} & set(argv):
            return [*argv[:2], *KIND, *argv[2:]] if argv[:2] == ["task", "new"] and "--kind" not in argv else argv
        return named(argv)

    def only(self, arm):
        """Switch the experiment on with `arm` as its next draw (a block state whose only draw left is `arm`)."""
        self.ok("ab", "on")
        ab = config.DEFAULTS["ab_experiment"]
        (self.home / "ab").mkdir(exist_ok=True)
        store_both.put_doc(self.state_file(), {"experiment": ab["name"], "arms": sorted(ab["arms"]),
                                               "block_size": ab["block_size"], "remaining": [arm]})

    def state_file(self):
        return self.home / "ab" / "g4-1.json"

    def state(self):
        return store_both.doc(self.state_file())

    def made(self, *more):
        """`task new`, its job ended -> (task, output, the --set items its run was created with)."""
        _c, out, _e = self.new(*more)
        t = self.newest()
        self.wait_ended(t)
        return t, out, self.init_sets(t.data["beacon_run"])

    def ran(self, t, **fields):
        """Give a task.json-only task a beacon run with one session."""
        run = self.home / "fake-runs" / t.id
        (run / "sessions").mkdir(parents=True)
        (run / "sessions" / "1.jsonl").write_text("{}\n")
        t.update(beacon_run=str(run), **fields)

    def rows(self):
        """`ab status` -> {arm: (assigned, finished, never ran)}"""
        return {m[0]: tuple(map(int, m[1:])) for m in re.findall(
            r"^  (\S+) +assigned +(\d+) · finished +(\d+) · never ran +(\d+)", self.ok("ab", "status"), re.M)}

    def watch_argv(self):
        return [json.loads(x) for x in self.beacon_log.read_text().splitlines() if x.startswith('["watch"')][-1]

    # --- off ---------------------------------------------------------------------------------------------------------
    def test_ab_off_is_the_default_and_changes_nothing(self):
        self.assertEqual(config.DEFAULTS["ab_experiment"], {
            "enabled": False, "name": "g4-1", "block_size": 6,
            "arms": {"control": {}, "sonnet": {"model": "sonnet"}, "rot100k": {"sets": [ROT]}}})
        t, out, sets = self.made("--set", "verify_timeout=77")
        self.assertNotIn("ab", t.data)
        self.assertEqual((t.data["model"], t.data["sets"]), ("opus", ["verify_timeout=77"]))
        self.assertIn(DEFAULT_ROT, sets)
        self.assertNotIn("A/B", out + self.ok("task", "show", t.id))
        self.assertFalse((self.home / "ab").exists())

    # --- assignment --------------------------------------------------------------------------------------------------
    def assign(self, arm, *more):
        self.only(arm)
        t, out, sets = self.made(*more)
        ab = t.data["ab"]
        self.assertEqual(set(ab), {"experiment", "arm", "assigned", "applied"})
        self.assertEqual((ab["experiment"], ab["arm"]), ("g4-1", arm))
        self.assertRegex(ab["assigned"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(len([ln for ln in out.splitlines() if f"arm {arm}" in ln and not ln.startswith("  model ")]), 1, out)
        self.assertIn(f"(A/B experiment g4-1: arm {arm})", out)
        return t, sets

    def test_ab_assign_control_keeps_todays_behaviour(self):
        t, sets = self.assign("control")
        self.assertEqual((t.data["model"], t.data["sets"], t.data["ab"]["applied"]), ("", [], {}))
        self.assertIn(DEFAULT_ROT, sets)
        self.assertNotIn("--model", self.watch_argv())

    def test_ab_assign_sonnet_sets_the_model_of_the_task_and_its_job(self):
        self.ok("config", "worker_model=claude-haiku-5-5")          # a configured default is not an explicit --model
        t, sets = self.assign("sonnet")
        self.assertEqual((t.data["model"], t.data["sets"], t.data["ab"]["applied"]), ("sonnet", [], {"model": "sonnet"}))
        self.assertEqual(t.last_job.meta["model"], "sonnet")
        argv = self.watch_argv()
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertIn(DEFAULT_ROT, sets)

    def test_ab_assign_rot100k_reaches_the_runs_beacon_config(self):
        t, sets = self.assign("rot100k", "--set", "verify_timeout=77")
        self.assertEqual((t.data["model"], t.data["sets"]), ("", ["verify_timeout=77", ROT]))
        self.assertEqual(t.data["ab"]["applied"], {"sets": [ROT]})
        self.assertEqual([s for s in sets if s.startswith("max_session_context_tokens=")], [ROT])

    def test_ab_assign_a_refused_task_uses_up_no_draw(self):
        self.only("sonnet")
        before = self.state()
        self.ck.write_text("\n")
        code, _out, err = self.new(check=False)
        self.assertEqual(code, 2, err)
        self.assertEqual(self.state(), before)

    def test_ab_hint_task_new_and_status_say_what_takes_no_ab(self):
        self.only("control")
        kinds = ("independent reviews", "security reviews", "research", "docs", "REQ work", "task new --no-ab")
        _t, out, _sets = self.made()
        for text in (out, self.ok("ab", "status")):
            self.assertEqual(len([ln for ln in text.splitlines() if all(k in ln for k in kinds)]), 1, text)
        _t, out, _sets = self.made("--no-ab")                       # no arm drawn: nothing to say
        self.assertNotIn("--no-ab", out)
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()) as buf:
            cli.build_parser().parse_args(["task", "new", "--help"])
        self.assertRegex(re.sub(r"\s+", " ", buf.getvalue()), r"--no-ab keep it out of the A/B experiment")

    # --- blocks ------------------------------------------------------------------------------------------------------
    def test_ab_balance_twelve_draws_of_block_six(self):
        ab = config.DEFAULTS["ab_experiment"]
        for _ in range(5):
            got = [ab_experiment.draw(ab) for _ in range(12)]
            self.assertEqual(Counter(got), {"control": 4, "sonnet": 4, "rot100k": 4})
            self.assertEqual(Counter(got[:6]), {"control": 2, "sonnet": 2, "rot100k": 2})      # each block by itself
        blocks = {tuple(ab_experiment.draw(ab) for _ in range(6)) for _ in range(20)}
        self.assertGreater(len(blocks), 1)                          # shuffled, not a fixed order

    def test_ab_balance_parallel_draws_never_exceed_a_block(self):
        procs = [subprocess.Popen([sys.executable, "-c", DRAWER], env=self.env, cwd=str(ROOT), text=True,
                                  stdout=subprocess.PIPE) for _ in range(6)]
        got = [a for p in procs for a in json.loads(p.communicate(timeout=120)[0])]
        self.assertEqual(Counter(got), {"control": 10, "sonnet": 10, "rot100k": 10})
        self.assertEqual(self.state()["remaining"], [])

    def test_ab_balance_changed_arms_or_a_broken_state_start_a_new_block_ab_review_f04(self):
        ab = config.DEFAULTS["ab_experiment"]
        size3, size12 = dict(ab, block_size=3), dict(ab, block_size=12)
        more = dict(size12, arms=dict(ab["arms"], opus={"model": "opus"}))
        # (the partly used block, what changed): every name left in the old block is still a valid arm
        for old, new in ((ab, size3), (size3, ab), (size12, more)):
            if tasks.on() or self.state_file().exists():
                store_both.put_doc(self.state_file(), None)
            ab_experiment.draw(old)
            n = new["block_size"]
            self.assertEqual(Counter(ab_experiment.draw(new) for _ in range(n)),
                             dict.fromkeys(new["arms"], n // len(new["arms"])))
            self.assertEqual(self.state()["remaining"], [])
        store_both.put_doc(self.state_file(), None)
        ab_experiment.draw(ab)
        two = dict(ab, arms={"control": {}, "opus": {"model": "opus"}})
        want = {"control": 3, "opus": 3}
        self.assertEqual(Counter(ab_experiment.draw(two) for _ in range(6)), want)
        for broken in ("{", "[]", json.dumps(dict(self.state(), remaining=[["x"]])),
                       json.dumps(dict(self.state(), remaining=5))):
            if tasks.on() and broken == "{":
                continue                                            # no row can say that
            store_both.put_doc(self.state_file(), json.loads(broken)) if tasks.on() else self.state_file().write_text(broken)
            self.assertEqual(Counter(ab_experiment.draw(two) for _ in range(6)), want, broken)

    # --- eligibility -------------------------------------------------------------------------------------------------
    def test_ab_ineligible_tasks_get_no_arm(self):
        self.only("sonnet")
        before = self.state()
        own = "max_session_context_tokens=90000"
        for more, model, sets in ((("--model", "claude-opus-5-5"), "claude-opus-5-5", []), (("--set", own), "opus", [own]),
                                  (("--no-ab",), "opus", [])):
            with self.subTest(more=more):
                t, out, _sets = self.made(*more)
                self.assertNotIn("ab", t.data)
                self.assertEqual((t.data["model"], t.data["sets"]), (model, sets))
                self.assertNotIn("A/B", out)
        self.assertEqual(self.state(), before)

    def test_ab_ineligible_req_and_after_tasks(self):
        self.only("sonnet")
        before, rid = self.state(), self.experiment()
        for flag in ("--req", "--after"):
            self.new(flag, rid)
            t = self.newest()
            self.wait_ended(t)
            self.assertNotIn("ab", t.data, flag)
            self.assertEqual(t.data["model"], "opus", flag)
        self.assertEqual(self.state(), before)

    def test_ab_ineligible_unit_rules(self):
        ab = dict(config.DEFAULTS["ab_experiment"], enabled=True)
        cfg = {"ab_experiment": ab}
        self.assertTrue(ab_experiment.eligible(cfg))
        self.assertTrue(ab_experiment.eligible(cfg, sets=["verify_timeout=5"]))
        self.assertFalse(ab_experiment.eligible(cfg, extra={"token_audit": "k"}))
        ab["arms"] = {"control": {}, "slow": {"sets": ["verify_timeout=900"]}}
        self.assertFalse(ab_experiment.eligible(cfg, sets=["verify_timeout=5"]))     # a key one of the arms sets

    # --- commands ----------------------------------------------------------------------------------------------------
    def test_ab_cli_on_off_status(self):
        cfg_file = self.home / "config.json"
        cfg_file.write_text(json.dumps({"max_parallel": 2, "git_name": "Tester"}))
        self.assertIn("g4-1: OFF", self.ok("ab", "status"))
        out = self.ok("ab", "on")
        self.assertIn("Ve's approval", out)
        self.assertIn("g4-1: ON", out)
        self.assertEqual(json.loads(cfg_file.read_text()),                          # only the switch is written
                         {"max_parallel": 2, "git_name": "Tester", "ab_experiment": {"enabled": True}})
        self.assertEqual(config.load()["ab_experiment"], dict(config.DEFAULTS["ab_experiment"], enabled=True))
        for i, (arm, st) in enumerate((("control", "done"), ("sonnet", "abandoned"), ("sonnet", "queued"),
                                       ("gone", "done"))):
            self.ran(tasks.new_task(f"t{i}", ab={"experiment": "g4-1", "arm": arm, "applied": {}}), status=st)
        tasks.new_task("other", ab={"experiment": "g5", "arm": "control"})
        tasks.new_task("none")
        self.assertEqual(self.rows(), {"control": (1, 1, 0), "sonnet": (2, 1, 0), "rot100k": (0, 0, 0),
                                       "gone": (1, 1, 0)})
        out = self.ok("ab", "off")
        self.assertIn("g4-1: OFF", out)
        self.assertNotIn("approval", out)
        self.assertIs(config.load()["ab_experiment"]["enabled"], False)
        self.assertIs(config.DEFAULTS["ab_experiment"]["enabled"], False)

    def test_ab_cli_refused_inside_a_worker(self):
        p = self.cc("ab", "on", check=False, extra_env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIs(config.load()["ab_experiment"]["enabled"], False)

    def test_ab_review_f01_config_writes_are_refused_inside_a_worker(self):
        for argv in (['ab_experiment={"enabled": true}'], ["max_parallel=9"], ["--init"]):
            p = self.cc("config", *argv, check=False, extra_env={"CLAUDECODE": "1"})
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("refused", p.stderr)
        self.assertIs(config.load()["ab_experiment"]["enabled"], False)
        self.cc("config", extra_env={"CLAUDECODE": "1"})            # reading stays allowed
        self.ok("config", 'ab_experiment={"enabled": true}')        # and so does a write outside a worker
        self.assertIs(config.load()["ab_experiment"]["enabled"], True)

    def test_ab_review_f02_a_task_that_never_ran_is_not_finished(self):
        self.only("sonnet")
        with mock.patch.dict(os.environ, FAKE_BEACON_SETUP_FAIL="1"):
            code, _out, err = self.new(check=False)
        self.assertEqual(code, 1, err)
        t = self.newest()
        self.assertEqual(t.data["ab"]["arm"], "sonnet")
        self.ok("task", "abandon", t.id, "--why", "its start failed")
        self.assertEqual(self.rows()["sonnet"], (1, 0, 1))
        self.only("sonnet")
        t, _out, _sets = self.made()                                # one that ran and is abandoned is finished
        self.assertEqual(self.rows()["sonnet"], (2, 0, 1))
        self.ok("task", "abandon", t.id, "--why", "not wanted")
        self.assertEqual(self.rows()["sonnet"], (2, 1, 1))

    def test_ab_review_f03_ab_off_survives_a_config_write_that_read_before_it(self):
        self.ok("ab", "on")
        real, other = config._file, []

        def paused():                                               # pane A has read the file, not yet written it
            cfg = real()
            # only the read that `save` writes back: the look for a freeze reads the config too, before the lock
            if not other and sys._getframe(1).f_code is config.save.__code__:
                with open(self.home / "config.lock") as fh, self.assertRaises(BlockingIOError):    # it is made under the lock
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                p = subprocess.Popen([*detach.PREFIX, sys.executable, "-c", AB_OFF], env=self.env, cwd=str(ROOT), text=True,
                                     stdout=subprocess.PIPE)
                other.append(p)
                self.assertEqual(p.stdout.readline(), "asks config.lock\n")
                with self.assertRaises(subprocess.TimeoutExpired):  # pane B waits for A
                    p.wait(timeout=1)
            return cfg
        with mock.patch.object(config, "_file", paused):
            config.save({"max_parallel": 5})
        out, _ = other[0].communicate(timeout=60)
        self.assertEqual(other[0].returncode, 0, out)
        self.assertIn("g4-1: OFF", out)
        cfg = json.loads((self.home / "config.json").read_text())   # the file: the environment sets max_parallel
        self.assertEqual((cfg["ab_experiment"]["enabled"], cfg["max_parallel"]), (False, 5))
        self.assertEqual([p.name for p in self.home.glob("config.json?*")], [])     # no temp file left

    def test_ab_cli_config_merges_and_refuses_bad_values(self):
        self.ok("config", 'ab_experiment={"name": "g4-2"}')
        self.assertEqual(config.load()["ab_experiment"], dict(config.DEFAULTS["ab_experiment"], name="g4-2"))
        good = (self.home / "config.json").read_text()
        for bad in ("5", '{"enabled": "yes"}', '{"name": "../x"}', '{"nope": 1}', '{"block_size": 7}',
                    '{"block_size": 0}', '{"block_size": true}', '{"arms": {}}', '{"arms": {"a": {"model": "-x"}}}',
                    '{"arms": {"a": {"sets": ["k"]}}}', '{"arms": {"a": {"mode": "x"}}}'):
            with self.assertRaisesRegex(SystemExit, "ab_experiment", msg=bad):
                self.run_cli("config", f"ab_experiment={bad}")
        self.assertEqual((self.home / "config.json").read_text(), good)

    def test_ab_show_prints_the_arm(self):
        for arm, applied, text in (("rot100k", {"sets": [ROT]}, ROT), ("control", {}, "nothing changed")):
            t = tasks.new_task(arm, ab={"experiment": "g4-1", "arm": arm, "assigned": "x", "applied": applied})
            self.assertIn(f"A/B g4-1: arm {arm} ({text})", self.ok("task", "show", t.id))



P1 = {"enabled": True, "name": "g9-1", "block_size": 2,
      "arms": {"control": {}, "p1": {"features": ["logfilter", "handoff"]}}}


class TestAbMulti(TestAb):
    """Several experiments at once (`ab_experiments`), `repos`, arm `features`, task.json `ab_all` / `features`."""
    # TestAb's own tests are not run twice
    locals().update({k: None for k in dir(TestAb) if k.startswith("test_")})

    def cfg_file(self):
        return self.home / "config.json"

    def write_cfg(self, **keys):
        self.cfg_file().write_text(json.dumps(keys))

    def force(self, name, arms, arm, block_size):
        """The next draw of experiment `name` is `arm`."""
        (self.home / "ab").mkdir(exist_ok=True)
        store_both.put_doc(self.home / "ab" / f"{name}.json",
                           {"experiment": name, "arms": sorted(arms), "block_size": block_size, "remaining": [arm]})

    def check(self, old=None, more=()):
        config.check_abs({"ab_experiment": dict(config.DEFAULTS["ab_experiment"], **(old or {})),
                          "ab_experiments": list(more)})

    # --- config ------------------------------------------------------------------------------------------------------
    def test_ab_multi_config_old_alone_is_unchanged(self):
        self.assertEqual(config.DEFAULTS["ab_experiments"], [])
        cfg = config.load()
        self.assertEqual((cfg["ab_experiments"], cfg["ab_experiment"]), ([], config.DEFAULTS["ab_experiment"]))
        self.assertEqual(ab_experiment.experiments(cfg), [config.DEFAULTS["ab_experiment"]])
        self.write_cfg(ab_experiment={"enabled": True, "name": "g5-1"})
        cfg = config.load()
        self.assertEqual([x["name"] for x in ab_experiment.eligible(cfg)], ["g5-1"])

    def test_ab_multi_config_accepts_repos_and_features(self):
        self.write_cfg(ab_experiments=[dict(P1, repos=["ccbridge", "agent-usage-coach"]),
                                       dict(P1, name="g9-2", enabled=False, repos=[],
                                            arms={"a": {"features": ["advice"]}, "b": {"model": "sonnet"}})])
        cfg = config.load()
        self.assertEqual([x["name"] for x in ab_experiment.experiments(cfg)], ["g4-1", "g9-1", "g9-2"])
        self.assertEqual(config.AB_FEATURES, ("logfilter", "handoff", "advice"))

    def test_ab_multi_config_refuses_bad_experiments(self):
        bad = {
            "unknown key": [dict(P1, colour="red")],
            "unknown arm key": [dict(P1, arms={"a": {"mode": "x"}})],
            "unknown feature": [dict(P1, arms={"a": {"features": ["logfilter", "turbo"]}})],
            "features not a list": [dict(P1, arms={"a": {"features": "advice"}})],
            "repos not a list": [dict(P1, repos="ccbridge")],
            "repos a path": [dict(P1, repos=["a/b"])],
            "missing key": [{k: v for k, v in P1.items() if k != "block_size"}],
            "block size": [dict(P1, block_size=3)],
            "duplicate in the list": [P1, dict(P1, enabled=False)],
            "duplicate of ab_experiment": [dict(P1, name="g4-1", enabled=False)],
        }
        for what, more in bad.items():
            with self.subTest(what), self.assertRaises(ValueError):
                self.check(more=more)
        with self.assertRaisesRegex(ValueError, "must be a list"):
            config.check_abs({"ab_experiment": config.DEFAULTS["ab_experiment"], "ab_experiments": {}})
        with self.assertRaises(ValueError):                         # repos is for ab_experiments items only
            self.check(old={"repos": ["x"]})
        with self.assertRaisesRegex(ValueError, "used twice: g9-1"):
            self.check(more=[P1, dict(P1, enabled=False)])

    def test_ab_multi_config_refuses_two_enabled_experiments_setting_the_same_thing(self):
        on = {"enabled": True}
        clash = {
            "model": ({"arms": {"c": {}, "s": {"model": "sonnet"}}}, {"x": {"model": "opus"}}),
            "set verify_timeout": ({"arms": {"c": {}, "v": {"sets": ["verify_timeout=9"]}}},
                                   {"y": {"sets": ["verify_timeout=900"]}}),
            "feature handoff": ({"arms": {"c": {}, "h": {"features": ["handoff"]}}}, {"z": {"features": ["handoff"]}}),
        }
        for what, (old, arms) in clash.items():
            item = dict(P1, arms=dict(arms, control={}))
            with self.subTest(what):
                with self.assertRaisesRegex(ValueError, f"g4-1 and g9-1 both set {what}"):
                    self.check(dict(old, **on), [item])
                self.check(old, [item])                             # one of them off: fine
                self.check(dict(old, **on), [dict(item, enabled=False)])
                with self.assertRaisesRegex(ValueError, f"g9-1 and g9-2 both set {what}"):
                    self.check(old, [item, dict(item, name="g9-2")])
        self.check(on, [P1])                                        # g4-1's model / sets beside g9-1's features
        self.write_cfg(ab_experiment=on, ab_experiments=[dict(P1, arms={"o": {"model": "opus"}, "c": {}})])
        with self.assertRaisesRegex(SystemExit, "ab_experiments: enabled experiments g4-1 and g9-1 both set model"):
            config.load()

    def test_ab_multi_config_command_refuses_and_writes_nothing(self):
        self.write_cfg(max_parallel=2)
        good = self.cfg_file().read_text()
        for bad in ('[{"name": "x"}]', json.dumps([dict(P1, arms={"a": {"features": ["turbo"]}})]), "5"):
            with self.assertRaisesRegex(SystemExit, "ab_experiments", msg=bad):
                self.run_cli("config", f"ab_experiments={bad}")
        self.assertEqual(self.cfg_file().read_text(), good)

    # --- assignment --------------------------------------------------------------------------------------------------
    def both_on(self, first="control", second="p1", more=()):
        self.write_cfg(ab_experiment={"enabled": True}, ab_experiments=[P1] + list(more))
        ab = config.DEFAULTS["ab_experiment"]
        self.force("g4-1", ab["arms"], first, ab["block_size"])
        self.force("g9-1", P1["arms"], second, 2)

    def test_ab_multi_assign_one_arm_per_experiment(self):
        self.both_on("sonnet", "p1")
        t, out, sets = self.made("--set", "verify_timeout=77")
        d = t.data
        self.assertEqual(set(d["ab"]), {"experiment", "arm", "assigned", "applied"})      # `ab` exactly as before
        self.assertEqual((d["ab"]["experiment"], d["ab"]["arm"], d["ab"]["applied"]), ("g4-1", "sonnet",
                                                                                       {"model": "sonnet"}))
        self.assertEqual([set(a) for a in d["ab_all"]], [{"experiment", "arm", "assigned", "applied", "features"}] * 2)
        self.assertEqual([(a["experiment"], a["arm"], a["applied"], a["features"]) for a in d["ab_all"]],
                         [("g4-1", "sonnet", {"model": "sonnet"}, []), ("g9-1", "p1", {}, ["handoff", "logfilter"])])
        self.assertEqual({k: v for k, v in d["ab_all"][0].items() if k != "features"}, d["ab"])
        self.assertEqual(d["features"], ["handoff", "logfilter"])
        self.assertEqual((d["model"], d["sets"]), ("sonnet", ["verify_timeout=77"]))
        self.assertIn("A/B g4-1: arm sonnet (model sonnet)", out)
        self.assertIn("A/B g9-1: arm p1 (features handoff, logfilter)", out)
        self.assertEqual(out.count(ab_experiment.HINT), 1, out)
        self.assertIn(DEFAULT_ROT, sets)

    def test_ab_multi_assign_no_experiment_and_only_a_listed_one(self):
        t, _out, _sets = self.made()                                # nothing on
        self.assertNotIn("ab", t.data)
        self.assertEqual((t.data["ab_all"], t.data["features"]), ([], []))
        self.write_cfg(ab_experiments=[P1])                         # g4-1 off, g9-1 on
        self.force("g9-1", P1["arms"], "control", 2)
        t, out, _sets = self.made()
        self.assertEqual((t.data["ab"]["experiment"], t.data["ab"]["arm"], t.data["features"]), ("g9-1", "control", []))
        self.assertEqual([a["experiment"] for a in t.data["ab_all"]], ["g9-1"])
        self.assertIn("A/B g9-1: arm control (nothing changed)", out)
        t, _out, _sets = self.made("--no-ab")
        self.assertEqual(("ab" in t.data, t.data["ab_all"], t.data["features"]), (False, [], []))

    def test_ab_multi_assign_repos_filter(self):
        self.write_cfg(ab_experiments=[dict(P1, repos=["elsewhere"])])
        self.force("g9-1", P1["arms"], "p1", 2)
        before = store_both.doc(self.home / "ab" / "g9-1.json")
        t, out, _sets = self.made()
        self.assertEqual(("ab" in t.data, t.data["ab_all"], t.data["features"]), (False, [], []))
        self.assertNotIn("A/B", out)
        self.assertEqual(store_both.doc(self.home / "ab" / "g9-1.json"), before)     # no draw used up
        self.write_cfg(ab_experiments=[dict(P1, repos=["elsewhere", self.repo.name])])
        t, _out, _sets = self.made()
        self.assertEqual((t.data["ab"]["arm"], t.data["features"]), ("p1", ["handoff", "logfilter"]))
        self.assertTrue(ab_experiment.in_repos({"repos": []}, "/x/y"))
        self.assertTrue(ab_experiment.in_repos({"repos": ["y"]}, "/x/y/"))
        self.assertFalse(ab_experiment.in_repos({"repos": ["x"]}, "/x/y"))

    def test_ab_multi_assign_eligibility_is_per_experiment(self):
        slow = {"enabled": True, "name": "g9-3", "block_size": 2,
                "arms": {"control": {}, "slow": {"sets": ["verify_timeout=900"]}}}
        self.both_on("control", "p1", more=[slow])
        self.force("g9-3", slow["arms"], "slow", 2)
        t, _out, _sets = self.made("--set", "verify_timeout=5")    # the orchestrator chose what g9-3's arms set
        self.assertEqual([a["experiment"] for a in t.data["ab_all"]], ["g4-1", "g9-1"])
        self.assertEqual(t.data["sets"], ["verify_timeout=5"])
        t, _out, _sets = self.made("--model", "opus")              # a chosen model: out of the one whose arm sets it only
        self.assertEqual([a["experiment"] for a in t.data["ab_all"]], ["g9-1", "g9-3"])

    def test_ab_multi_assign_draws_are_independent(self):
        a, b = dict(P1, name="exp-a", block_size=6), dict(P1, name="exp-b", block_size=4)
        seq = [ab_experiment.draw(a) for _ in range(3)]
        state_a = store_both.doc(self.home / "ab" / "exp-a.json")
        rest = state_a["remaining"]
        for _ in range(9):                                          # drawing in b leaves a's sequence alone
            ab_experiment.draw(b)
        self.assertEqual(store_both.doc(self.home / "ab" / "exp-a.json"), state_a)
        seq += [ab_experiment.draw(a) for _ in range(3)]
        self.assertEqual(seq[3:], rest)
        self.assertEqual(Counter(seq), {"control": 3, "p1": 3})
        self.assertEqual(len(store_both.doc(self.home / "ab" / "exp-b.json")["remaining"]), 3)
        model, sets, got = ab_experiment.assign([a, b], "", ["k=v"])
        self.assertEqual([g["experiment"] for g in got], ["exp-a", "exp-b"])
        self.assertEqual((model, sets), ("", ["k=v"]))

    # --- commands ----------------------------------------------------------------------------------------------------
    def test_ab_multi_cli_define_on_off_status(self):
        self.write_cfg(max_parallel=2)
        out = self.ok("ab", "define", "g9-1", "--arm", "control", "--arm", "p1:features=logfilter,handoff",
                      "--repos", f"{self.repo.name},agent-usage-coach")
        self.assertIn("A/B experiment g9-1: OFF (blocks of 4; repos: repo, agent-usage-coach;", out)
        g91 = {"enabled": False, "name": "g9-1", "block_size": 4, "repos": [self.repo.name, "agent-usage-coach"],
               "arms": {"control": {}, "p1": {"features": ["logfilter", "handoff"]}}}
        self.assertEqual(json.loads(self.cfg_file().read_text()), {"max_parallel": 2, "ab_experiments": [g91]})
        self.ok("ab", "define", "g9-2", "--arm", "c", "--arm", "s:model=sonnet:sets=verify_timeout=9", "--block-size",
                "6")
        g92 = {"enabled": False, "name": "g9-2", "block_size": 6,
               "arms": {"c": {}, "s": {"model": "sonnet", "sets": ["verify_timeout=9"]}}}
        self.assertEqual(config.load()["ab_experiments"], [g91, g92])
        out = self.ok("ab", "on", "--name", "g9-1")
        self.assertIn("A/B experiment g9-1: ON", out)
        self.assertIn("Ve's approval", out)
        self.assertEqual(json.loads(self.cfg_file().read_text()),
                         {"max_parallel": 2, "ab_experiments": [dict(g91, enabled=True), g92]})
        tasks.new_task("t", ab={"experiment": "g4-1", "arm": "control"},
                       ab_all=[{"experiment": "g4-1", "arm": "control"}, {"experiment": "g9-1", "arm": "p1"}])
        tasks.new_task("old", ab={"experiment": "g9-1", "arm": "control"})          # made before ab_all
        status = self.ok("ab", "status")
        heads = re.findall(r"^A/B experiment (\S+): (ON|OFF) \(blocks of (\d+); repos: ([^;]+);", status, re.M)
        self.assertEqual(heads, [("g4-1", "OFF", "6", "every repo"), ("g9-1", "ON", "4", "repo, agent-usage-coach"),
                                 ("g9-2", "OFF", "6", "every repo")])
        self.assertRegex(status, r"(?m)^  p1 +assigned +1 · finished +0 · never ran +0 · "
                                 r"features logfilter, handoff$")
        self.assertRegex(status, r"(?m)^  control +assigned +1 .* nothing changed$")
        self.assertRegex(status, r"(?m)^  s +assigned +0 .* model sonnet, verify_timeout=9$")
        self.assertEqual(status.count(ab_experiment.HINT), 1)
        self.assertIn("g9-1: OFF", self.ok("ab", "off", "--name", "g9-1"))
        self.assertIs(config.load()["ab_experiments"][0]["enabled"], False)
        self.assertIn("g4-1: ON", self.ok("ab", "on"))                  # no name: the old experiment, as before
        self.assertEqual(json.loads(self.cfg_file().read_text())["ab_experiment"], {"enabled": True})
        self.assertIn("g4-1: OFF", self.ok("ab", "off", "--name", "g4-1"))

    def test_ab_multi_cli_refusals_write_nothing(self):
        self.write_cfg(max_parallel=2, ab_experiment={"enabled": True},
                       ab_experiments=[dict(P1, enabled=False, arms={"c": {}, "s": {"model": "sonnet"}})])
        good = self.cfg_file().read_text()
        for argv in (("define", "g4-1", "--arm", "c"), ("define", "g9-1", "--arm", "c"),          # names taken
                     ("define", "n", "--arm", "c:features=turbo"), ("define", "n", "--arm", "c:mode=x"),
                     ("define", "n", "--arm", "c", "--arm", "c"),
                     ("define", "n", "--arm", "c", "--arm", "d", "--block-size", "3"),
                     ("define", "n", "--arm", ":model=x"), ("define", "../n", "--arm", "c"),
                     ("define", "n", "--arm", "c", "--repos", "a/b"),
                     ("on", "--name", "nope"), ("on", "--name", "g9-1")):         # g9-1 and g4-1 both set the model
            with self.subTest(argv):
                code, _out, err = self.run_cli("ab", *argv)
                self.assertEqual(code, 2, err)
                self.assertEqual(self.cfg_file().read_text(), good)
        self.assertIn("both set model", self.run_cli("ab", "on", "--name", "g9-1")[2])
        self.write_cfg(max_parallel=2, ab_experiments=[dict(P1, arms={"c": {}, "s": {"model": "sonnet"}})])
        good = self.cfg_file().read_text()                          # the old experiment's `ab on` checks it too
        code, _out, err = self.run_cli("ab", "on")
        self.assertEqual((code, self.cfg_file().read_text()), (2, good), err)
        self.assertIn("g4-1 and g9-1 both set model", err)
        for argv in (("define", "x", "--arm", "c"), ("on", "--name", "g9-1"), ("off", "--name", "g9-1")):
            p = self.cc("ab", *argv, check=False, extra_env={"CLAUDECODE": "1"})
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.cfg_file().read_text(), good)

    def test_ab_multi_cli_task_show_one_line_per_experiment(self):
        t = tasks.new_task("t", ab={"experiment": "g4-1", "arm": "sonnet", "applied": {"model": "sonnet"}},
                           ab_all=[{"experiment": "g4-1", "arm": "sonnet", "applied": {"model": "sonnet"},
                                    "features": []},
                                   {"experiment": "g9-1", "arm": "p1", "applied": {},
                                    "features": ["handoff", "logfilter"]}], features=["handoff", "logfilter"])
        shown = [ln for ln in self.ok("task", "show", t.id).splitlines() if ln.startswith("A/B ")]
        self.assertEqual(shown, ["A/B g4-1: arm sonnet (model sonnet)",
                                 "A/B g9-1: arm p1 (features handoff, logfilter)"])
        t = tasks.new_task("none", ab_all=[], features=[])
        self.assertNotIn("A/B", self.ok("task", "show", t.id))


if __name__ == "__main__":
    unittest.main()
