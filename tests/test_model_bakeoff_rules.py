"""The model bake-off's rules without a model: what a task's record says, the decider's cost, the choice of a builder."""
import json
import pathlib
import socket
import sys
import tempfile
import types
import unittest
from unittest import mock

TOOLS = pathlib.Path(__file__).resolve().parent / "tools" / "model_bakeoff"
sys.path.insert(0, str(TOOLS))
import bakeoff  # noqa: E402
import decider  # noqa: E402
import streams  # noqa: E402
sys.path.remove(str(TOOLS))


def runs(model, easy, hard, minutes, end="success"):
    return [dict(model=model, difficulty=d, solved=s, minutes=minutes, end=end, output_tokens=10)
            for d, part in (("easy", easy), ("hard", hard)) for s in part]


class Rules(unittest.TestCase):
    def test_model_bakeoff_template_takes_an_effort_the_model_does_not_know(self):
        with tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-") as top:
            folder = pathlib.Path(top) / "hub" / "models--a--b" / "snapshots" / "1"
            folder.mkdir(parents=True)
            (folder / "chat_template.jinja").write_text("THE REST")
            got = bakeoff.template_with({"high": "xhigh"}, "a/b", top)
            with self.assertRaises(RuntimeError):
                bakeoff.template_with({"high": "xhigh"}, "a/c", top)
        self.assertTrue(got.endswith("THE REST"))
        self.assertIn("reasoning_effort == 'high' %}{%- set reasoning_effort = 'xhigh'", got)

    def test_model_bakeoff_tokens_of_runs_cut_off_by_time_are_not_counted_as_zero(self):
        rows = runs("m", [True, False], [], 5) + [dict(runs("m", [True], [], 5, "time")[0], output_tokens=0)]
        self.assertEqual(bakeoff.builder_table(rows)[0]["median_output_tokens"], "10 (2 runs)")
        self.assertIsNone(bakeoff.builder_table(rows[2:])[0]["median_output_tokens"])

    def test_model_bakeoff_streams_count_answers_that_only_thought(self):
        def think(*n):
            return [{"type": "system", "subtype": "thinking_tokens", "estimated_tokens": x} for x in n]

        def says(i, *kinds):
            return [{"type": "assistant", "message": {"id": i, "content": [{"type": k}]}} for k in kinds]
        lines = [*think(5, 900), *says("a", "thinking"), *think(3, 700), *says("b", "thinking", "tool_use"), *think(40)]
        with tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-") as top:
            room = pathlib.Path(top) / "runs" / "m" / "e1" / "1"
            room.mkdir(parents=True)
            (room / "session1.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines) + '{"cut "assistant"')
            self.assertEqual(streams.summary(top), [
                {"model": "m", "runs": 1, "median_answers": 2, "median_thinking": 1640, "capped": 1,
                 "runs_with_capped": 1, "longest_thinking": 900}])

    def test_model_bakeoff_needed_model_from_the_record(self):
        for models, rework, want in ((["sonnet"], 0, "sonnet"), (["sonnet"], 2, "sonnet"), (["sonnet"], 3, "opus"),
                                     (["opus", "sonnet"], 0, "opus"), (["opus"], 3, "opus"), (["opus"], 2, "unknown")):
            self.assertEqual(decider.needed(models, rework), want, (models, rework))

    def test_model_bakeoff_collect_reads_each_folder_with_its_own_jobs(self):
        with tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-") as top:
            top = pathlib.Path(top)
            for home, model in (("a", "sonnet"), ("b", "opus")):
                task, job = top / home / "tasks" / f"t1-{home}", top / home / "jobs" / "j1"
                task.mkdir(parents=True)
                job.mkdir(parents=True)
                (task / "task.json").write_text(json.dumps({"mode": "beacon", "status": "done", "merged": True,
                                                            "jobs": ["j1"], "repo": "/x/calc"}))
                (task / "spec.md").write_text("word " * 50 + "\nUse --model opus here\n")
                (task / "decisions.md").write_text("## 10:00 · reopen P1 \n" * 3 if home == "b" else "")
                (job / "meta.json").write_text(json.dumps({"model": model}))
                (job / "result.json").write_text(json.dumps({"cost_usd": 2.0}))
            out = top / "items.json"
            decider.collect(types.SimpleNamespace(tasks=[str(top / h / "tasks") for h in "ab"], out=str(out), max=30))
            data = json.loads(out.read_text())
        self.assertEqual({i["id"]: (i["needed"], i["today"]) for i in data["items"]},
                         {"t1-a": ("sonnet", "sonnet"), "t1-b": ("opus", "opus")})
        self.assertNotIn("--model", data["items"][0]["spec"])       # a line that gives the answer away is left out

    def test_model_bakeoff_cost_of_a_choice(self):
        costs = {"sonnet": 1.0, "opus": 5.0}
        self.assertEqual([decider.cost(c, n, costs) for c, n in (("sonnet", "sonnet"), ("opus", "sonnet"),
                                                                 ("sonnet", "opus"), ("opus", "opus"))], [0.0, 4.0, 1.0, 0.0])

    def test_model_bakeoff_score_range_changes_and_missing_cards(self):
        items = [dict(id="s", needed="sonnet", today="sonnet"), dict(id="o", needed="opus", today="opus"),
                 dict(id="u", needed="unknown", today="opus")]
        rows = [dict(model="m", id=i, n=n, choice=c, seconds=1) for i, cs in
                (("s", ("sonnet",) * 3), ("o", ("opus", "opus", None)), ("u", ("sonnet", "opus", "opus")))
                for n, c in enumerate(cs)]
        got = {r["who"]: r for r in decider.score({"costs_usd": {"sonnet": 1, "opus": 5}, "items": items}, rows)}
        self.assertEqual((got["always opus"]["cost_low"], got["always opus"]["cost_high"]), (1.333, 2.667))
        self.assertEqual((got["today's rule"]["cost_low"], got["today's rule"]["cost_known_only"]), (0.0, 0.0))
        items[0]["weight"] = 4.0                                    # this kind of task is four times as common
        got = {r["who"]: r for r in decider.score({"costs_usd": {}, "items": items}, rows, 5)}
        self.assertEqual(got["always opus"]["cost_low"], 2.667)
        self.assertEqual((got["m"]["changed"], got["m"]["no_card"], got["m"]["cost_known_only"]), (0.333, 1, 0.0))

    def test_model_bakeoff_a_card_is_checked_not_trusted(self):
        self.assertEqual(decider.parsed('```json\n{"model": "opus", "kind": "bug"}\n```')["model"], "opus")
        for bad in (None, "", "opus", '{"model": "gpt"}', '{"model": ', '["opus"]'):
            self.assertIsNone(decider.parsed(bad))

    def test_model_bakeoff_builder_rule(self):
        fast, best = runs("fast", [1, 1, 1, 1, 1], [1, 1, 1, 0, 0], 3), runs("best", [1] * 5, [1, 1, 1, 1, 0], 9)
        self.assertEqual(bakeoff.pick_builder(fast + best)[0], "fast")              # one in ten apart: the faster one
        self.assertEqual(bakeoff.pick_builder(runs("fast", [1] * 5, [0] * 5, 3) + best)[0], "best")
        self.assertIsNone(bakeoff.pick_builder(runs("weak", [1, 1, 0, 0, 0], [1] * 5, 1))[0])
        self.assertIsNone(bakeoff.pick_builder(runs("gone", [1] * 5, [1] * 5, 1, end="server"))[0])

    def test_model_bakeoff_times_of_two_cards_are_not_compared(self):
        rows = [dict(r, card=c) for m, c in (("a", "big"), ("b", "small")) for r in runs(m, [1] * 5, [1, 1, 1], 3)]
        self.assertIsNone(bakeoff.pick_builder(rows)[0])
        self.assertEqual(bakeoff.pick_builder([dict(r, card="big") for r in rows])[0], "a")

    def test_model_bakeoff_time_limit_follows_the_measured_speed(self):
        with tempfile.TemporaryDirectory() as t:
            out = pathlib.Path(t)
            (out / "speed.jsonl").write_text("".join(json.dumps({"model": m, "tok_s_four_each": v}) + "\n" for m, v in
                                                     (("fast", 40), ("half", 20), ("crawls", 4))))
            got = bakeoff.limits(out, ["fast", "half", "crawls", "unmeasured"])
            self.assertEqual([got.get(k) for k in ("fast", "half", "crawls", "unmeasured")], [20, 40, 45, None])
            with (out / "speed.jsonl").open("a") as f:
                f.write(json.dumps({"model": "later", "tok_s_four_each": 80}) + "\n")
            again = bakeoff.limits(out, ["later"])                  # what was fixed before the first run stays
            self.assertEqual([again[k] for k in ("fast", "half", "later")], [20, 40, 20])

    def test_model_bakeoff_one_lane_failing_does_not_stop_the_other(self):
        models = {"x": {"gpu": "big", "container": bakeoff.EVERYDAY}, "y": {"gpu": "small"}}
        with tempfile.TemporaryDirectory() as t:
            stand_in = pathlib.Path(t) / "lane"
            stand_in.write_text("#!/bin/sh\ncase \"$*\" in *big*) exit 1;; esac\nsleep 2\necho done > " + t + "/small\n")
            stand_in.chmod(0o755)
            with mock.patch.object(bakeoff.sys, "executable", str(stand_in)), \
                    mock.patch.object(bakeoff, "restore", return_value=True) as back, mock.patch.object(bakeoff, "say"):
                self.assertEqual(bakeoff.lanes(models, ["x", "y"], ["builder"], pathlib.Path(t), None, 2, {}), 1)
            self.assertTrue((pathlib.Path(t) / "small").exists())
            self.assertEqual(back.call_count, 1)

    def test_model_bakeoff_a_failed_restore_does_not_stop_the_other_lane(self):
        models = {"x": {"gpu": "big", "container": bakeoff.EVERYDAY}, "y": {"gpu": "small"}}

        def lanes(top, restore):
            stand_in = pathlib.Path(top) / "lane"
            stand_in.write_text("#!/bin/sh\ncase \"$*\" in *big*) exit 0;; esac\nsleep 3\necho done > " + top + "/small\n")
            stand_in.chmod(0o755)
            with mock.patch.object(bakeoff.sys, "executable", str(stand_in)), mock.patch.object(bakeoff, "say"), \
                    mock.patch.object(bakeoff, "restore", side_effect=restore):
                return bakeoff.lanes(models, ["x", "y"], ["builder"], pathlib.Path(top), None, 2, {})
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(lanes(t, RuntimeError("ended while loading")), 1)      # counted, and the other one finished
            self.assertTrue((pathlib.Path(t) / "small").exists())
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(SystemExit):                                     # a stop signal still stops all
                lanes(t, SystemExit("ended by signal 15"))
            self.assertFalse((pathlib.Path(t) / "small").exists())

    def test_model_bakeoff_limits_are_not_fixed_without_a_speed(self):
        def measured(out, **speeds):
            (out / "speed.jsonl").write_text("".join(json.dumps({"model": m, "tok_s_four_each": v}) + "\n"
                                                     for m, v in speeds.items()))
        with tempfile.TemporaryDirectory() as t, mock.patch.object(bakeoff, "say") as say:
            out = pathlib.Path(t)
            self.assertEqual(bakeoff.limits(out, ["fast", "slow"]), {})             # nothing measured, nothing fixed
            measured(out, slow=20)
            got = bakeoff.limits(out, ["fast", "slow"])                             # the slow lane may go on
            self.assertEqual((got["slow"], "fastest_tok_s" in got), (20, False))
            measured(out, slow=20, fast=40)
            want = {"fastest_tok_s": 40, "fast": 20, "slow": 40}
            self.assertEqual(bakeoff.limits(out, ["fast", "slow"]), want)
            measured(out, slow=10, fast=80)
            self.assertEqual(bakeoff.limits(out, ["fast", "slow"]), want)           # now it is fixed
            (out / "limits.json").write_text(json.dumps({"slow": 20}))              # it ran before the fast one had a speed
            (out / "builder.jsonl").write_text(json.dumps(runs("slow", [1], [], 5)[0]) + "\n")
            measured(out, slow=20, fast=40)
            say.reset_mock()
            self.assertEqual(bakeoff.limits(out, ["fast", "slow"])["slow"], 20)
            self.assertIn("should be 40", say.call_args[0][0])

    def test_model_bakeoff_a_retry_of_one_model_does_not_fix_the_others_limit(self):
        def measured(out, **speeds):
            (out / "speed.jsonl").write_text("".join(json.dumps({"model": m, "tok_s_four_each": v}) + "\n"
                                                     for m, v in speeds.items()))
        both, want = ["fast", "slow"], {"fastest_tok_s": 40, "fast": 20, "slow": 40}
        for ran in (False, True):
            for retry in (["fast"], ["slow"], ["slow", "fast"]):        # one start each, before the next one with both
                with self.subTest(ran=ran, retry=retry), tempfile.TemporaryDirectory() as t, \
                        mock.patch.object(bakeoff, "say") as say:
                    out = pathlib.Path(t)
                    measured(out, slow=20)
                    self.assertEqual(bakeoff.limits(out, both), {"slow": 20})           # the fast one's test failed
                    if ran:
                        (out / "builder.jsonl").write_text(json.dumps(runs("slow", [1], [], 5)[0]) + "\n")
                    for label in retry:
                        if label == "fast":
                            measured(out, slow=20, fast=40)
                        self.assertNotIn("fastest_tok_s", bakeoff.limits(out, [label]))
                    measured(out, slow=20, fast=40)
                    say.reset_mock()
                    self.assertEqual(bakeoff.limits(out, both), {**want, "slow": 20} if ran else want)
                    self.assertEqual(ran, "should be 40" in str(say.call_args_list))
                    self.assertEqual(json.loads((out / "limits.json").read_text()), {**want, "slow": 20} if ran else want)

    def test_model_bakeoff_a_declined_proposal_is_no_rework(self):
        def rework(*ops):
            with tempfile.TemporaryDirectory(prefix="ccbridge-test-bakeoff-") as top:
                d = pathlib.Path(top) / "tasks" / "t1"
                d.mkdir(parents=True)
                (d / "task.json").write_text(json.dumps({"mode": "beacon", "status": "done", "merged": True,
                                                         "model": "sonnet", "repo": "/x/calc"}))
                (d / "spec.md").write_text("word " * 50)
                (d / "decisions.md").write_text("".join(f"\n## 2026-12-24T20:04:00+0700 \u00b7 {op} P4\npane=-\n" for op in ops))
                r = decider.record(d, pathlib.Path(top) / "jobs")
                return r["rework"], r["needed"]
        self.assertEqual(rework(*["reject problem"] * 3), (0, "sonnet"))
        self.assertEqual(rework("reject", "reopen", "problem add", "accept problem", "verify"), (3, "opus"))

    def test_model_bakeoff_a_slow_card_is_no_card_on_old_pythons(self):
        class Old(OSError):
            """socket.timeout as it was up to Python 3.9: no TimeoutError"""
        item = {"spec": "x", "checklist": "y"}
        for error in (Old, TimeoutError):
            with mock.patch.object(socket, "timeout", Old), \
                    mock.patch.object(decider.urllib.request, "urlopen", side_effect=error("timed out")):
                self.assertIsNone(decider.card("http://127.0.0.1:9", "m", item, 5.0)[0])
        with mock.patch.object(decider.urllib.request, "urlopen", side_effect=ConnectionRefusedError()), \
                self.assertRaises(ConnectionRefusedError):                          # a server that is gone is no slow card
            decider.card("http://127.0.0.1:9", "m", item, 5.0)


if __name__ == "__main__":
    unittest.main()
