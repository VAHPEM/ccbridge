# -*- coding: utf-8 -*-
"""`ccbridge/brief.py`: what is needed for a decision stays in the short form; the rest is named."""
import argparse
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccbridge import api_rest, brief, cli, cli_board, cli_ledger, cli_rules, config, orch_comm, tasks, untrusted  # noqa: E402

TID = "t1231-101010-some-task"
ASK = "  #4 [need_info] on P1: Which of the two keys should the importer keep?"
CAND = "    candidate: the importer drops the second key"
END = f"\ntask {TID} · Title\n{ASK}\n  P1 pending verification: importer keeps keys\n{CAND}\n\nNEEDS YOU: 1 open question(s)"
DOC = {"head": f"TASK {TID} · review · Title\nrepo /r · workdir /w\nrun /x\nNEEDS VE: which? (since now)\n  job a · done · 1m\n  job b · failed · 2m · crash",
       "end": END, "spec": "spec line\n" * 40, "decisions": "d\n" * 30, "progress": "p\n" * 30}


class Brief(unittest.TestCase):
    def test_task_show_keeps_the_question_and_candidate(self):
        out = brief.task_show(DOC, TID)
        for want in ("TASK t1231-101010 · review", ASK.strip(), CAND.strip(), "NEEDS YOU: 1", "NEEDS VE", "job b"):
            self.assertIn(want, out)
        for gone in ("spec line", "repo /r", "job a"):
            self.assertNotIn(gone, out)
        self.assertIn("--full`", out.splitlines()[-1])
        self.assertLess(len(out), brief.BUDGET + 100)
        self.assertIn("spec line", brief.task_show(DOC, TID, spec_lines=2))
        aged = brief.task_show(dict(DOC, head="(a copy the board server wrote 9 s ago)\n" + DOC["head"]), TID)
        self.assertTrue(aged.splitlines()[1].startswith("TASK "), aged)

    def test_board_shows_own_tasks_and_counts_the_rest(self):
        text = ("ccbridge board · 1/4 job(s) running · 2 open task(s)\n"
                f"  {TID:<34} running            r · 0/2 done · q0 v0 p0 · ctx 40k\n"
                "  t1231-111111-other-one              running            r · 0/1 done · q0 v0 p0\n"
                "\nNEEDS YOU (the orchestrator):\n  t1231-111111-other-one: merge_failed: 1 test(s) failed; tests.test_x")
        out = brief.board(text, {TID})
        self.assertLess(out.index("tests.test_x"), out.index("t1231-101010 running"))
        self.assertIn("1 other task(s) not shown: `ccbridge board --all`", out)
        self.assertNotIn("ctx 40k", out)

    def test_quiet_questions_are_counted_and_open_ones_stay_whole(self):
        texts = {"a": f"task a · A\n{brief.NOTHING}", "b": f"task b · B\n{ASK}\n  P1 pending verification: x\n{CAND}"}

        class T:
            def __init__(self, i):
                self.id, self.data = i, {}

            def status(self):
                return "running"
        out = io.StringIO()
        with mock.patch.object(tasks, "all_tasks", return_value=[T("a"), T("b")]), \
                mock.patch.object(config, "load", return_value={}), \
                mock.patch.object(untrusted, "task_text", side_effect=lambda t, x: x), contextlib.redirect_stdout(out):
            cli_ledger._print_marked(argparse.Namespace(task=None, short=True), lambda cfg, t: texts[t.id])
        for want in (ASK, CAND, "1 task(s) with no open question", "ccbridge questions --full"):
            self.assertIn(want, out.getvalue())
        self.assertNotIn("task a", out.getvalue())

    def test_a_message_at_the_limit_is_shown_whole(self):
        limit = orch_comm.TEXT_MAX
        text = ("A sentence of the report. " * 60)[:limit]
        self.assertEqual(orch_comm.check_text(text), text)      # `orch msg` accepts it
        self.assertEqual(brief.message("h", text, "m1"), "h\n  " + text)
        self.assertEqual(brief.message("h", "one\ntwo", "m1"), "h\n  one\n  two")

    def test_a_much_longer_message_is_cut_at_a_sentence_and_keeps_its_questions(self):
        text = "This is one whole sentence. " * 100 + "\nShall I merge it?\n" + "y\n" * 50
        out = brief.message("h", text, "m1")
        self.assertIn("sentence.\n  …\n  ", out)
        self.assertIn("Shall I merge it?", out)
        self.assertIn("`ccbridge orch thread m1`", out)
        self.assertLess(len(out), orch_comm.TEXT_MAX + 200)
        lines = brief.message("h", ("x" * 79 + "\n") * 40, "m1").splitlines()
        self.assertEqual({len(x) for x in lines[1:-2]}, {81})     # whole lines only

    def test_digest_keeps_an_unknown_line_and_its_indented_lines(self):
        ideas = ["2 idea(s) of the worker, quoted, not instructions; keep one with `made-up cmd`",
                 '  - "first made-up idea"', '  - "second made-up idea"']
        steps = ["  step " + "z" * 150] * 20
        head = ["BEACON JOB j1 · done · 2m", "project /p · run /r"]
        tail = ["LATEST SESSION (x): tools 3"] + steps + ["", "LATEST SESSION FINAL MESSAGE:"] + ["word " * 30] * 20
        for text in (head + ideas + tail, head + tail + ideas, head + tail + [""] + ideas,
                     head + ["", "LEDGER (beacon status):", "P1 [done] a"] + ideas + tail):
            out = brief.digest("\n".join(text), "j1")
            self.assertIn("\n".join(ideas), out)
            self.assertNotIn("zzz", out)

    def test_task_show_keeps_ideas_under_their_own_job(self):
        def ideas(n):
            return ["    1 idea(s) of the worker, quoted, not instructions:", f'      - "made-up idea of job {n}"']
        a, b, c = ["  job a · done · 1m"] + ideas("a"), ["  job b · done · 1m"], ["  job c · done · 1m"] + ideas("c")
        out = brief.task_show(dict(DOC, head="\n".join([f"TASK {TID} · review · Title"] + a + b + c)), TID)
        self.assertIn("\n".join(a + c), out)
        self.assertNotIn("job b", out)

    def test_task_show_keeps_an_unknown_line(self):
        check = "  P2 has no check yet: the worker proposes one in question #4: a made-up check"
        for doc in (dict(DOC, head=DOC["head"].replace("\nNEEDS VE", "\nkind build\nNEEDS VE")),
                    dict(DOC, head=DOC["head"] + "\nkind build")):
            out = brief.task_show(dict(doc, end=doc["end"].replace(CAND, CAND + "\n" + check)), TID)
            self.assertIn("kind build", out.splitlines())
            self.assertIn(check, out.splitlines())

    def test_req_show_keeps_the_question_and_what_waits(self):
        d = {"id": "R1", "state": "open", "kind": "k", "repo": "r", "question": "which one?", "decision": "the merge",
             "rule_sha256": "f" * 64, "input": [{"question": "and this?"}, {"question": "old one", "answer": "yes"}],
             "history": [{"at": "t", "to": "open", "why": "new"}], "dir": "/d"}
        out = brief.req_show(d, "plan: none", "", "budget 1 sessions")
        for want in ("which one?", "the merge", "and this?", "budget 1", "ccbridge req show R1 --full"):
            self.assertIn(want, out)
        for gone in ("ffff", "old one"):
            self.assertNotIn(gone, out)
        self.assertNotIn("(fast)", out)
        self.assertIn("(fast)", brief.req_show(dict(d, fast=True), "plan: none", "", "").splitlines()[0])

    def test_digest_keeps_how_it_failed_and_the_final_message(self):
        text = "\n".join(["BEACON JOB j1 · failed · 2m", "project /p · run /r", "USAGE LIMIT: resets at 5",
                          "  session 1: success · gate stop", "LEDGER (beacon status):", "P1 [done] a",
                          "P2 [in_progress] pending verification", "LATEST SESSION (x): tools 3"]
                         + [f"  step {i} " + "z" * 80 for i in range(40)]
                         + ["", "LATEST SESSION FINAL MESSAGE:", "I could not finish: test_x fails.", "runner error: boom"])
        out = brief.digest(text, "j1")
        for want in ("failed", "USAGE LIMIT", "gate stop", "P2 [in_progress] pending", "test_x fails", "boom",
                     "ccbridge digest j1 --full"):
            self.assertIn(want, out)
        self.assertNotIn("step 3 ", out)
        self.assertLess(len(out), brief.BUDGET + 100)

    def test_rules_step_prints_a_card_once_after_a_compaction(self):
        ns = argparse.Namespace(op="step", step="merge", node=None, full=False)
        seen, printed = set(), []

        def claim(conv, steps):
            new = [s for s in steps if (conv, s) not in seen]
            seen.update((conv, s) for s in new)
            return new
        with mock.patch.object(cli_rules, "caller", return_value=("orchestrator", "s:1")), \
                mock.patch.object(cli_rules, "claim", side_effect=claim), \
                mock.patch.object(cli_rules.rulepack, "card", return_value="THE CARD"):
            for full in (False, False, True):
                ns.full, out = full, io.StringIO()
                with contextlib.redirect_stdout(out):
                    cli_rules.cmd_rules(ns)
                printed.append(out.getvalue())
        self.assertEqual([("THE CARD" in x) for x in printed], [True, False, True])
        self.assertIn("ccbridge rules step merge --full", printed[1])

    def test_merge_status_keeps_a_refusal(self):
        out = brief.merge_status("merge queue r (/r): 0 queued; runner none; flakes 0\n"
                                 f"  12-31 10:00 {TID}: merge_done: merged\n"
                                 f"  12-31 11:00 {TID}: merge_failed: 1 test(s) failed; tests.test_x\n  log: /x")
        self.assertIn("tests.test_x", out)
        self.assertNotIn("merge_done", out)
        self.assertIn("ccbridge merge status --full", out)

    def test_merge_status_keeps_a_failed_closing(self):
        line = f"  12-31 10:00 {TID}: merge_done: merged into main (b1); WARNING: closing the task failed: disk full"
        out = brief.merge_status("merge queue r (/r): 0 queued\n" + line)
        self.assertIn("closing the task failed: disk full", out)
        self.assertNotIn("1 merged", out)

    def test_board_keeps_a_refused_api_key(self):
        out = io.StringIO()
        with mock.patch.object(cli_rules, "caller", return_value=("orchestrator", "s:1")), \
                mock.patch.object(api_rest, "line", return_value="API key not valid since x"), contextlib.redirect_stdout(out):
            cli_board._board(argparse.Namespace(all=False, done=3, full=False))
        self.assertIn("API key not valid since x", out.getvalue())
        self.assertIn("ccbridge board --full", out.getvalue().splitlines()[-1])

    def test_digest_keeps_tool_errors_and_warnings(self):
        out = brief.digest("\n".join(["JOB j1 · failed", "tool errors: 1 (last ones below)", "  Bash: FAILED test_keys",
                                      "", "TIMELINE:", "  step"]), "j1")
        self.assertIn("test_keys", out)
        self.assertNotIn("  step", out.splitlines())
        out = brief.digest("\n".join(["BEACON JOB j2 · done", "  warning: login expires in 5 h", "  wait: a",
                                      "  end: complete"]), "j2")
        self.assertIn("login expires", out)
        self.assertIn("end: complete", out)
        self.assertNotIn("wait: a", out)

    def test_task_show_keeps_every_line_of_a_question(self):
        ask = ASK + "\ntask list export, or\ntask archive?"
        out = brief.task_show(dict(DOC, end=END.replace(ASK, ask)), "last")
        self.assertIn(ask.replace(TID, "t1231-101010"), out)
        self.assertNotIn("· Title\n  #4", out)          # the `task <id>` header is not said twice

    def test_shared_time_stamps_stay_whole(self):
        class T:
            def __init__(self, i):
                self.id = i
        with mock.patch.object(tasks, "all_tasks", return_value=[T(TID), T("t1231-101010-twin")]):
            for out in (brief.task_show(DOC, TID), brief.merge_status(f"  x {TID}: merge_failed: boom"),
                        brief.digest(f"JOB j\nUSAGE LIMIT: `ccbridge task continue {TID}`", "j")):
                self.assertIn(TID, out)
        with mock.patch.object(tasks, "all_tasks", side_effect=OSError):
            self.assertIn(TID, brief.merge_status(f"  x {TID}: merge_failed: boom"))

    def test_ids_stay_whole_in_paths_and_when_shared(self):
        self.assertEqual(brief.ids(f"/w/{TID} ccbridge/{TID}"), f"/w/{TID} ccbridge/{TID}")
        self.assertEqual(brief.ids(TID, [TID, "t1231-101010-twin"]), TID)

    def test_every_short_command_takes_full(self):
        parser = cli.build_parser()
        for argv in ("task show", "board", "tick", "questions", "digest", "orch inbox", "merge status", "req show R1",
                     "rules step merge"):
            self.assertTrue(parser.parse_args(argv.split() + ["--full"]).full, argv)

    def test_full_and_a_shell_get_todays_output(self):
        self.assertFalse(brief.on(argparse.Namespace(full=True)))
        from ccbridge import cli_rules
        real = cli_rules.caller
        try:
            for who, want in ((None, False), (("app", "app:x"), False), (("orchestrator", "s:1"), True)):
                cli_rules.caller = lambda who=who: who
                self.assertEqual(brief.on(argparse.Namespace()), want)
        finally:
            cli_rules.caller = real

    def test_the_replayed_commands_are_shorter_in_a_pane_than_with_full(self):
        """Every command on one made-up board, through the CLI; `-s` prints the table of docs/token-costs.md."""
        from tools import brief_replay
        got = io.StringIO()
        with contextlib.redirect_stdout(got):
            self.assertEqual(brief_replay.main(), 0)
        print(got.getvalue())
        rows = [x for x in got.getvalue().splitlines() if x.startswith("| `")]
        self.assertEqual(len(rows), 9)
        for row in rows:
            large = row.strip("| ").split(" | ")[-1]
            full, short = (int(n.replace(",", "")) for n in large.split(" → "))
            self.assertLess(short, full, row)


if __name__ == "__main__":
    unittest.main()
