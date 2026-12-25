# -*- coding: utf-8 -*-
"""Decision markers on plan steps (`orch_decisions`): the checklist's `decision:` lines (stored in decisions.json,
stripped from beacon's copy), `plan decide`, `plan decisions [--md]`, the heuristic and its warnings in `plan new`,
`problem add`, `req cancel`, `tick`, `watch` and `board`. In-process `cli.main` on the fake beacon, scratch home."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eureka_tasks import EurekaBase  # noqa: E402

from ccbridge import cli_watch, config, eureka_role, eureka_store as store, jobs, orch_decisions, tasks  # noqa: E402
from ccbridge import orch_board  # noqa: E402

PLAIN = "# Plan\n- [ ] P1 add the endpoint\n  verify: true\n- [ ] P2 pick the cache size\n  note: some note\n"


class DecisionsBase(EurekaBase):
    def req(self, n, state="submitted"):
        rid = f"REQ-{n}"
        with store.reqs_lock():
            store.create_req({"id": rid, "state": state, "repo": os.path.realpath(self.repo), "history": [],
                              "verdict": None, "kind": "discovery"})
        return rid

    def plan(self, text, check=True):
        ck = self.files / f"ck{len(list(self.files.iterdir()))}.md"
        ck.write_text(text)
        before = {t.id for t in tasks.all_tasks()}
        code, out, err = self.run_cli("plan", "new", "--title", "Dplan", "--checklist", ck, "--workdir", self.repo)
        if check:
            self.assertEqual(code, 0, f"{out}\n{err}")
        made = [t for t in tasks.all_tasks() if t.id not in before]
        return (made[0] if made else None), code, out, err

    def store_of(self, t):
        return {"v": 1, "steps": orch_decisions.read(t)} if tasks.on() else json.loads(t.p("decisions.json").read_text())

    def set_status(self, t, pid, status):
        run = t.data["beacon_run"]
        path = os.path.join(run, "ledger.db")
        d = json.loads(Path(path).read_text())
        for p in d["problems"]:
            if p["id"] == pid:
                p["status"] = status
        Path(path).write_text(json.dumps(d))


class TestChecklist(DecisionsBase):
    def test_checklist_lines_stored_and_beacon_copy_unaffected(self):
        rid = self.req(12)
        text = ("# Plan\n- [ ] P1 add the endpoint\n  decision: build\n  verify: true\n"
                f"- [ ] P2 measure the cache\n  decision: {rid.lower()}\n"
                "- [ ] P3 choose the writer\n  decision: no-req: Ve chose it in the upfront answers already\n")
        t, _c, out, _e = self.plan(text)
        steps = self.store_of(t)["steps"]
        self.assertEqual(self.store_of(t)["v"], 1)
        self.assertEqual((steps["P1"]["kind"], steps["P1"]["req"]), ("build", None))
        self.assertEqual((steps["P2"]["kind"], steps["P2"]["req"]), ("req", "REQ-12"))
        self.assertEqual(steps["P3"]["kind"], "no_req")
        self.assertIn("upfront answers", steps["P3"]["reason"])
        self.assertEqual(steps["P3"]["by"], "orchestrator")
        self.assertNotIn("looks like a decision", out)       # every step marked
        without = "\n".join(ln for ln in text.splitlines() if "decision:" not in ln) + "\n"
        self.assertEqual(t.read("checklist.md"), without)      # what beacon reads
        self.assertIn("plan decide", t.read("decisions.md"))

    def test_checklist_beacon_split_matches_beacon_parser(self):
        """The real beacon parser's numbering and notes (`beacon/cli.py`), copied: items under `- `, notes kept."""
        text = ("# T\nintro\n- [ ] one\n  decision: build\n  note: n1\n* two\n  - sub line\n- [x] three\n"
                "  decision: no-req: the reason is long enough to count\n")
        clean, steps = orch_decisions.split_checklist(text)
        self.assertNotIn("decision", clean)
        self.assertEqual([s["id"] for s in steps], ["P1", "P2", "P3"])
        self.assertEqual(steps[0]["note"], "n1")
        self.assertEqual(steps[1]["note"], "sub line")
        self.assertEqual(steps[1]["marker"], None)
        self.assertEqual(steps[2]["marker"][0], "no_req")
        self.assertEqual(orch_decisions.split_checklist(PLAIN)[0], PLAIN)

    def test_checklist_unknown_req_two_lines_short_reason_refused(self):
        for bad, why in (("- [ ] a step\n  decision: REQ-99\n", "REQ-99"),
                         ("- [ ] a step\n  decision: build\n  decision: build\n", "two"),
                         ("- [ ] a step\n  decision: no-req: short\n", "characters"),
                         ("- [ ] a step\n  decision: maybe\n", "expected")):
            n = len(tasks.all_tasks())
            t, code, _o, err = self.plan(bad, check=False)
            self.assertEqual(code, 2, err)
            self.assertIn(why, err)
            self.assertEqual(len(tasks.all_tasks()), n)       # nothing was created

    def test_decide_sets_replaces_and_logs(self):
        t, *_ = self.plan(PLAIN)
        rid = self.req(3)
        out = self.ok("plan", "decide", t.id, "P2", "--req", "3", "--why", "Eureka measures it")
        self.assertIn("P2 -> REQ-3", out)
        out = self.ok("plan", "decide", t.id, "P2", "--no-req", "Ve picked 64 MB in the upfront answers",
                      "--why", "Ve decided")
        self.assertIn(f"(was {rid})", out)
        e = self.store_of(t)["steps"]["P2"]
        self.assertEqual((e["kind"], e["req"], e["why"], e["by"]), ("no_req", None, "Ve decided", "orchestrator"))
        self.ok("plan", "decide", t.id, "P1", "--build", "--why", "plain build step")
        self.assertEqual(self.store_of(t)["steps"]["P1"]["kind"], "build")
        dec = t.read("decisions.md")
        self.assertIn(f"plan decide {t.id} P2", dec)
        self.assertIn("Why: Ve decided", dec)

    def test_decide_unknown_step_req_short_reason_refused(self):
        t, *_ = self.plan(PLAIN)
        for argv, why in ((["P9", "--build"], "no step P9"), (["P1", "--req", "REQ-7"], "REQ-7"),
                          (["P1", "--no-req", "short"], "characters"), (["X1", "--build"], "not a plan step")):
            code, _o, err = self.run_cli("plan", "decide", t.id, *argv, "--why", "w")
            self.assertEqual(code, 2, err)
            self.assertIn(why, err)
        self.assertFalse(t.p("decisions.json").exists())
        with self.assertRaises(SystemExit) as cm:                                  # --why is required
            self.run_cli("plan", "decide", t.id, "P1", "--build")
        self.assertEqual(cm.exception.code, 2)

    def test_decide_refused_inside_worker_and_for_eureka(self):
        t, *_ = self.plan(PLAIN)
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            code, _o, err = self.run_cli("plan", "decide", t.id, "P1", "--build", "--why", "w")
        self.assertEqual(code, 2)
        self.assertIn("refused", err)
        with mock.patch.object(eureka_role, "_role", lambda: ("eureka", os.path.realpath(self.repo), False)):
            code, _o, err = self.run_cli("plan", "decide", t.id, "P1", "--build", "--why", "w")
            self.assertEqual(code, 2)
            self.assertIn("not for the Eureka", err)
            self.ok("plan", "decisions", t.id)                   # read-only: allowed
        self.assertFalse(t.p("decisions.json").exists())


class TestWarnings(DecisionsBase):
    def test_heuristic_words_whole_case_insensitive(self):
        w = orch_decisions.decision_words
        self.assertEqual(w("Measure the P95 latency under A/B"), ["measure", "latency", "p95", "A/B"])
        self.assertEqual(w("caches unlocked gateway msg"), [])
        self.assertEqual(w("200 ms, 4 KB", "a trade-off"), ["trade-off", "ms", "KB"])
        self.assertEqual(len(orch_decisions.DECISION_WORDS), 27)

    def test_glued_units_match_after_a_digit_only(self):
        w = orch_decisions.decision_words
        self.assertEqual(w("under 50ms"), ["ms"])
        self.assertEqual(w("64KB and 512MB", "200kb"), ["KB", "MB"])
        self.assertEqual(w("xms akb amb"), [])                   # a letter before the unit: no match
        self.assertEqual(w("50mss 3cache 2lock"), [])            # other words and trailing letters stay whole

    def test_heuristic_ignores_verify_command(self):
        _clean, steps = orch_decisions.split_checklist("- [ ] add a field\n  verify: pytest -k cache\n")
        self.assertEqual(steps[0]["note"], "")
        t, _c, out, _e = self.plan("- [ ] add a field\n  verify: pytest -k cache\n")
        self.assertNotIn("looks like a decision", out)

    def test_warn_unmarked_in_plan_new_and_problem_add(self):
        t, code, out, _e = self.plan(PLAIN)
        self.assertEqual(code, 0)
        self.assertIn(f"decision {t.id}: P2 looks like a decision (cache) and has no marker", out)
        self.assertNotIn(": P1 looks", out)
        out = self.ok("problem", "add", t.id, "P3: compare the writer throughput",
                      "--rationale", "a review round found the writer is slow under load", "--why", "review")
        self.assertIn("P3 looks like a decision (compare, throughput, writer)", out)

    def test_warn_req_canceled_and_failed(self):
        r1, r2 = self.req(1), self.req(2)
        t, *_ = self.plan(f"- [ ] P1 measure a\n  decision: {r1}\n- [ ] P2 measure b\n  decision: {r2}\n")
        store.transition(r2, "failed", "eureka", "the bench machine broke down")
        probs = [{"id": "P1", "title": "measure a", "status": "todo"}, {"id": "P2", "title": "b", "status": "todo"}]
        got = dict(orch_decisions.plan_warnings(t, probs))
        self.assertEqual(list(got), [f"decision:{t.id}:P2:req_failed"])
        self.assertIn("now failed (the bench machine broke down)", got[f"decision:{t.id}:P2:req_failed"])

    def test_cancel_prints_marked_steps_exit_unchanged(self):
        rid = self.req(5)
        t, *_ = self.plan(f"- [ ] P1 choose the lock\n  decision: {rid}\n")
        code, out, err = self.run_cli("req", "cancel", rid, "--why", "no time for an experiment today")
        self.assertEqual(code, 0, err)
        self.assertIn(f"{rid} canceled", out)
        self.assertIn(f"decision {t.id}: P1 is marked {rid}, now canceled (no time for an experiment today)", out)
        t.update(status="done")                    # a finished plan: no warning
        rid2 = self.req(6)
        code, out, _e = self.run_cli("req", "cancel", rid2, "--why", "a second cancel reason")
        self.assertEqual(code, 0)
        self.assertNotIn("decision ", out)


class TestAlerts(DecisionsBase):
    def test_tick_board_watch_once_per_key_open_steps_only(self):
        t, *_ = self.plan("- [ ] P1 decide the threshold\n- [ ] P2 pick the cache\n- [ ] P3 add docs\n")
        self.set_status(t, "P2", "done")
        out = self.tick_out()
        self.assertIn(f"{orch_board.named(t.id)}: 1 decision warning(s): `ccbridge plan decisions {t.id}`", out)
        self.assertIn(f"decision {t.id}: P1 looks like a decision (decide, threshold)", out)
        self.assertNotIn(": P2 looks", out)
        board = self.ok("board")
        self.assertIn("NEEDS YOU", board)
        self.assertIn(f"{orch_board.named(t.id)}: 1 decision warning(s)", board)
        lines = []
        cli_watch.watch(config.load(), rounds=2, window=False, out=lines.append, sleep=lambda s: None)
        mine = [ln for ln in lines if ln.startswith("decision ")]
        self.assertEqual(len(mine), 1, lines)          # once, though two rounds saw it
        self.assertIn(f"plan decide {t.id} P1 --no-req", mine[0])
        self.ok("plan", "decide", t.id, "P1", "--build", "--why", "a fixed value from the spec")
        self.assertNotIn("decision warning", self.ok("board"))

    def test_wrong_shape_store_never_breaks_board_tick_watch(self):
        good, *_ = self.plan("- [ ] P1 decide the threshold\n")
        for doc in ({"steps": ["P1"]}, {"steps": "P1"}, [1, 2],
                    {"v": 1, "steps": {"P1": {"kind": "req", "req": ["REQ-1"]}}},
                    {"v": 1, "steps": {"P1": {"kind": "no_req", "reason": {"x": 1}}}}):
            with self.subTest(doc=doc):
                bad, *_ = self.plan("- [ ] P1 choose the cache\n")
                bad.p("decisions.json").write_text(json.dumps(doc))
                self.assertEqual(orch_decisions.read(bad), {})
                out = self.tick_out()
                self.assertIn(f"decision {good.id}: P1 looks like a decision", out)
                self.assertIn(f"decision {bad.id}: P1 looks like a decision", out)   # read as unmarked
                self.assertIn("NEEDS YOU", self.ok("board"))
                lines = []
                cli_watch.watch(config.load(), rounds=1, window=False, out=lines.append, sleep=lambda s: None)
                self.assertFalse([ln for ln in lines if "error" in ln], lines)
        bad.p("decisions.json").write_text(json.dumps({"v": 1, "steps": {"P1": {"kind": "req"}}}))
        self.assertIn("| S1 |", self.ok("plan", "decisions", bad.id, "--md"))   # a req entry without its id
        self.ok("plan", "decide", bad.id, "P1", "--build", "--why", "replaces a req entry without its id")
        real = orch_decisions.read

        def boom(t):
            if t.id == bad.id:
                raise TypeError("boom")
            return real(t)
        with mock.patch.object(orch_decisions, "read", side_effect=boom):       # any error: that plan only
            board = self.ok("board")
            self.assertIn(f"{orch_board.named(good.id)}: 1 decision warning(s)", board)
            self.assertNotIn(f"{orch_board.named(bad.id)}: 1 decision warning(s)", board)

    def test_tick_no_subprocess_per_plan(self):
        """The warnings read decisions.json and the REQ store only: no ledger call of their own."""
        t, *_ = self.plan(PLAIN)
        calls = []
        real = orch_decisions.plan_warnings
        with mock.patch.object(orch_decisions, "ledger_state", side_effect=AssertionError("ledger read")), \
                mock.patch.object(orch_decisions, "plan_warnings",
                                  side_effect=lambda *a, **k: calls.append(a[0].id) or real(*a, **k)):
            self.tick_out()
        self.assertEqual(calls, [t.id, t.id])       # once per board tick builds: its baseline, then its round


class TestTable(DecisionsBase):
    def test_table_and_markdown(self):
        r1 = self.req(8)
        t, *_ = self.plan(f"- [ ] P1 measure the p99 | tail\n  decision: {r1}\n- [ ] P2 choose a writer\n"
                          "- [ ] P3 add docs\n  decision: build\n")
        store.transition(r1, "completed", "eureka", "done", verdict="adopt")
        self.set_status(t, "P3", "done")
        out = self.ok("plan", "decisions", t.id)
        self.assertIn(f"plan {t.id} · 3 step(s) · 1 with warnings", out)
        self.assertIn("REQ-8", out)
        self.assertIn("completed", out)
        self.assertIn("adopt", out)
        self.assertIn("unmarked (choose, writer)", out)
        md = self.ok("plan", "decisions", t.id, "--md").splitlines()
        self.assertEqual(md[0], "| step | title | status | marker | REQ state | verdict | reason | warnings |")
        self.assertEqual(len(md), 2 + 3)
        self.assertIn("p99 \\| tail", md[2])
        self.assertTrue(md[4].startswith("| S3 |") and "| build |" in md[4])     # done steps listed too (S<n>)


if __name__ == "__main__":
    unittest.main()
