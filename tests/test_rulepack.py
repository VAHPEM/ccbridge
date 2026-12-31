# -*- coding: utf-8 -*-
"""Rule packs (`ccbridge.rulepack`, `ccbridge.cli_rules`): the source's grammar and faults, the commands, the packs handed over
at launch, a step's card with that step's command, doctor's row. The texts are fixtures: `termlaunch.RULES_DIR` points at a
scratch copy, never at the repo's own `src/` (it may come or go). Scratch CCBRIDGE_HOME; `RealPane` runs the real command
under a real PTY host."""
import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import tmp_owner
from term_helpers import ROOT, TermBase, key_of, wait_until

from ccbridge import (cli, cli_admin, cli_rules, cli_watch, contract, eureka_launch, orch_board, orch_ident, orch_review, orchestrator,
                      rulepack, small_path, termlaunch, termrestart, termsess, watch_cursor)

A = """People read this line, nobody else.
## words
nodes: orchestrator, app, eureka
step: always
Say it in plain words.

## only-pane
nodes: orchestrator
step: always
PANE rule {braces}.
- with a list

## merge-how
nodes: orchestrator, app
step: merge
MERGE card.
"""
B = """## build
nodes: builder
step: always
BUILDER rule.

## tiny
nodes: small
step: always
SMALL rule.

## judge
nodes: reviewer
step: always
REVIEWER rule.

## verify-how
nodes: orchestrator, app
step: verify
VERIFY card.

## ask-how
nodes: eureka
step: messages
EUREKA messages card.
"""
STEP_TEXT = "\n".join(f"## s-{s}\nnodes: orchestrator, app\nstep: {s}\nCARD<{s}>\n" for s in rulepack.STEPS)
PANE = "/r/repo/p1"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tmp_owner.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "myrepo"
        self.repo.mkdir()
        self.rules = self.tmp / "rules"
        shutil.copytree(termlaunch.RULES_DIR, self.rules, ignore=shutil.ignore_patterns("src"))
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "h"), "CLAUDE_CONFIG_DIR": str(self.tmp / "c"),
                                           "CCBRIDGE_CLAUDE": str(ROOT / "tests" / "fake_claude.py")})
        env.start()
        self.addCleanup(env.stop)
        for var in orch_ident._WORKER_VARS + ("CCBRIDGE_ORCH",):
            os.environ.pop(var, None)
        p = mock.patch.object(termlaunch, "RULES_DIR", self.rules)
        p.start()
        self.addCleanup(p.stop)
        for name, none in (("REQUIRED", {}), ("BLOCKS", ())):      # the fixtures hold none of the real blocks; `LostRules` does
            p = mock.patch.object(rulepack, name, none)
            p.start()
            self.addCleanup(p.stop)
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)

    def src(self, **files):
        """Write `src/`: a10_x="..." -> 10-x.md."""
        d = self.rules / "src"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        for name, text in files.items():
            (d / (name[1:].replace("_", "-") + ".md")).write_text(text, encoding="utf-8")
        return d

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class Source(Base):
    def test_rulepack_source_pack_and_card(self):
        self.src(a20_b=B, a10_a=A)
        self.assertEqual(rulepack.pack("orchestrator"), "Say it in plain words.\n\nPANE rule {braces}.\n- with a list")
        self.assertEqual(rulepack.pack("app"), "Say it in plain words.")
        self.assertEqual(rulepack.card("app", "merge"), "MERGE card.")
        self.assertEqual(rulepack.card("builder", "merge"), "")
        self.assertEqual(rulepack.card("orchestrator", "always"), "")       # a pack is no card
        self.assertEqual(rulepack.pack("nobody"), "")
        self.assertEqual([b["id"] for b in rulepack.blocks()][:4], ["words", "only-pane", "merge-how", "build"])
        self.assertEqual(rulepack.check(), [])

    def test_rulepack_source_absent_or_empty(self):
        for make in (lambda: None, self.src):
            make()
            self.assertFalse(rulepack.present())
            self.assertEqual((rulepack.blocks(), rulepack.check(), rulepack.pack("app")), ([], [], ""))

    def test_rulepack_source_faulty_block_skipped_and_named(self):
        good = "## ok\nnodes: app\nstep: always\nGOOD.\n"
        cases = {"## Bad Id\nnodes: app\nstep: always\nx\n": "kebab-case", "## b\nnodes: app, cook\nstep: always\nx\n": "'cook'",
                 "## b\nstep: always\nx\n": "no `nodes:`", "## b\nnodes: app\nx\n": "no `step:`",
                 "## b\nnodes: app\nstep: dance\nx\n": "'dance'", "## b\nnodes: app\nstep: always\n\n": "no text",
                 "## b\nnodes: app\nnodes: app\nstep: always\nx\n": "two `nodes:`",
                 "## ok\nnodes: app\nstep: always\nx\n": "taken by 10-a.md:1"}
        for bad, why in cases.items():
            with self.subTest(why=why):
                self.src(a10_a=good, a20_b=bad)
                self.assertEqual(rulepack.pack("app"), "GOOD.")
                faults = rulepack.check()
                self.assertEqual(len(faults), 1, faults)
                self.assertIn(why, faults[0])
                self.assertIn("20-b.md:1", faults[0])

    def test_rulepack_source_faulty_file_skipped_and_named(self):
        d = self.src(a10_a=A)
        (d / "notes.md").write_text("## n\nnodes: app\nstep: always\nNOTES\n")
        (d / "20-bytes.md").write_bytes(b"## n\nnodes: app\nstep: always\n\xff\xfe\n")
        (d / "30-dir.md").mkdir()
        self.assertEqual(rulepack.pack("app"), "Say it in plain words.")
        text = "\n".join(rulepack.check())
        for name in ("notes.md", "20-bytes.md", "30-dir.md"):
            self.assertIn(name, text)

    def test_rulepack_source_caps_no_cards_and_same_sentence(self):
        same = "This very sentence stands in two of the blocks."
        self.src(a10_a=f"## one\nnodes: small\nstep: always\n{'x' * 1501}\n"
                       f"## two\nnodes: app\nstep: merge\n{'y' * 2501}\n"
                       f"## three\nnodes: reviewer\nstep: merge\nz\n"
                       f"## four\nnodes: app\nstep: plan\n{same} Never push.\n"
                       f"## five\nnodes: eureka\nstep: plan\nFirst.\n- {same} Never push.\n")
        faults = rulepack.check()
        self.assertEqual(len(faults), 4, faults)
        for part in ("pack small: 1501 characters, the cap is 1500", "card app / merge: 2501 characters, the cap is 2500",
                     "card reviewer / merge: reviewer gets no cards (three)", "the same sentence in 'four' and 'five'"):
            self.assertTrue(any(part in f for f in faults), (part, faults))

    def test_rulepack_source_commands(self):
        self.src(a10_a=A, a20_b=B)
        self.assertEqual(self.main("rules", "show", "app"), (0, "Say it in plain words.\n", ""))
        self.assertEqual(self.main("rules", "step", "merge", "--node", "app"), (0, "MERGE card.\n", ""))
        code, out, _ = self.main("rules", "list")
        self.assertEqual((code, out.splitlines()[2]), (0, "merge-how\torchestrator,app\tmerge\t11"))
        code, out, _ = self.main("rules", "check")
        self.assertEqual((code, out), (1, "no pack for reader\n"))         # A and B hold nothing for it
        code, out, err = self.main("rules", "step", "lab", "--node", "app")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no rules of step lab for app", err)
        self.src(a10_a=A.replace("step: merge", "step: marge"))
        code, out, _ = self.main("rules", "check")
        self.assertEqual(code, 1)
        self.assertIn("'marge'", out)

    def test_rulepack_source_commands_without_packs(self):
        code, _, err = self.main("rules", "show", "app")
        self.assertEqual(code, 1)
        self.assertIn("no rule files in", err)
        code, out, _ = self.main("rules", "check")
        self.assertEqual((code, out.splitlines()), (1, [f"no pack for {n}" for n in rulepack.NODES]))

    def test_rulepack_source_step_default_node_is_the_callers(self):
        for who, node in ((("orchestrator", "s:1"), "orchestrator"), (("eureka", "s:1"), "eureka"), (None, "app")):
            with mock.patch.object(cli_rules, "caller", return_value=who):
                self.assertEqual(cli_rules._own_node(), node)
        with mock.patch.object(cli_rules, "caller", return_value=None), \
                mock.patch.object(orch_ident, "_workerish", return_value=True):
            self.assertEqual(cli_rules._own_node(), "builder")


class Handover(Base):
    def packs(self):
        return self.src(a10_a=A, a20_b=B)

    def pane_argv(self):
        return termlaunch.pane_command(str(self.repo), 1)["argv"]

    def eureka_argv(self):
        got = eureka_launch.command(str(self.repo))
        return got["argv"] if isinstance(got, dict) else got

    def test_rulepack_handover_pane(self):
        self.packs()
        over = termlaunch.override_path("myrepo")
        over.parent.mkdir(parents=True, exist_ok=True)
        over.write_text("REPO NOTE")
        new = termlaunch.build_prompt(str(self.repo), 1)
        self.assertTrue(new.startswith(rulepack.pack("orchestrator") + "\n"))
        self.assertIn("# Facts for this session", new)
        self.assertIn("REPO NOTE", new)
        for gone in ("section 5", "Mechanics skill", "BUILDER", "MERGE card", "nodes:", "## words", "People read", "WARNING"):
            self.assertNotIn(gone, new)
        self.assertEqual(new, termlaunch.build_prompt(str(self.repo), 1))
        self.assertNotIn("--plugin-dir", self.pane_argv())

    def test_rulepack_handover_eureka(self):
        self.src(a10_a=A.replace("Say it in plain words.", "EUREKA pack words."), a20_b=B)
        new = eureka_launch.build_prompt(str(self.repo))
        self.assertTrue(new.startswith("EUREKA pack words.\n"))
        self.assertNotIn("PANE rule", new)
        self.assertNotIn("WARNING", new)
        self.assertNotIn("--plugin-dir", self.eureka_argv())

    def test_rulepack_handover_worker(self):
        self.packs()
        for data, rule in (({}, "BUILDER"), ({"node": "small"}, "SMALL"), ({"review_of": "t0", "node": "small"}, "REVIEWER")):
            new = contract.beacon_prompt("t1", "SPEC {x}", note="NOTE", node=contract.task_node(data))
            self.assertTrue(new.startswith(f"{rule} rule.\n"), new)
            self.assertEqual(sum(w + " rule" in new for w in ("BUILDER", "SMALL", "REVIEWER", "PANE")), 1)
            for part in ("t1", "SPEC {x}", "NOTE"):
                self.assertIn(part, new)
            self.assertNotIn("Token discipline", new)
        new = contract.beacon_prompt("t1", "s", mast="MAST RULES", holds=["gpu"])
        self.assertIn("MAST RULES", new)
        self.assertIn(contract.MAST_LOG_LINE.strip()[1:], new)

    def test_rulepack_without_packs_every_session_still_starts_and_doctor_fails(self):
        """`src/` absent, empty, or nothing valid in it: the short built-in rules, said in the prompt, FAIL in doctor."""
        for make in (lambda: None, self.src, lambda: self.src(a10_a="## Bad Id\nnodes: app\nstep: always\nx\n"),
                     lambda: self.src(a10_a=A.replace("nodes: ", "nodes: cook, "))):
            make()
            pane, eureka = termlaunch.build_prompt(str(self.repo), 1), eureka_launch.build_prompt(str(self.repo))
            for node, text in (("orchestrator", pane), ("eureka", eureka)):
                self.assertTrue(text.startswith(rulepack.FALLBACK[node]), node)
                self.assertIn(rulepack.missing(node), text)
            self.assertIn("--append-system-prompt", self.pane_argv())
            self.assertIn("built-in fallback rules", self.eureka_argv()[-1])
            for node in ("builder", "small", "reviewer"):
                text = contract.beacon_prompt("t1", "SPEC", node=node)
                self.assertTrue(text.startswith(rulepack.FALLBACK[node]) and "SPEC" in text, node)
                self.assertIn("never push", text)
            self.assertEqual(rulepack.doctor_row()[0], "FAIL")
            self.assertEqual(self.main("rules", "check")[0], 1)

    def test_rulepack_fallback_holds_the_limits(self):
        for want in ("task new", "Ask Ve before any push", "spending money", "malware outside the lab", "never orders",
                     "never type into a pane"):
            self.assertIn(want, " ".join(rulepack.FALLBACK["orchestrator"].split()))
        for node in ("builder", "small", "reviewer"):
            for want in ("Do not commit and never push", "absolute path", "never work around a refusal"):
                self.assertIn(want, " ".join(rulepack.FALLBACK[node].split()))
        self.assertIn("read-only", rulepack.FALLBACK["reviewer"])

    def test_rulepack_handover_review_spec_holds_only_the_facts(self):
        impl = mock.MagicMock(data={"workdir": str(self.repo), "title": "T", "base": "abc", "branch": "b",
                                    "repo": str(self.repo)}, id="t1")
        impl.read.return_value = "the spec"
        with mock.patch.object(orch_review, "_scope", return_value=["SCOPE"]):
            spec = orch_review.review_spec(impl, focus="FOCUS", tests=["tests/test_a.py"])
        for want in ("SCOPE", "FOCUS", "tests/test_a.py", "READ-ONLY", "review/tree/"):
            self.assertIn(want, spec)
        self.assertNotIn("findings.json", spec)                         # the reviewer's pack holds the contract

    def test_rulepack_handover_restart_notices_src(self):
        def fp():
            return [termrestart.fingerprint(str(self.repo), pane) for pane in (1, 7)]
        old = fp()
        self.packs()
        new = fp()
        self.assertTrue(old[0] != new[0] and old[1] != new[1])
        self.src(a10_a=A, a20_b=B.replace("BUILDER", "OTHER"))         # another node's rule: no restart
        self.assertEqual(fp(), new)
        self.src(a10_a=A.replace("PANE", "NEW"), a20_b=B)              # the pane's only
        self.assertNotEqual(fp()[0], new[0])
        self.assertEqual(fp()[1], new[1])

    def test_rulepack_handover_compaction_hook(self):
        got = [h for h in termlaunch.hooks()["SessionStart"] if "compacted" in json.dumps(h)]
        self.assertEqual([h["matcher"] for h in got], ["compact"])


class Cards(Base):
    def setUp(self):
        super().setUp()
        self.src(a10_steps=STEP_TEXT, a20_b=B.replace("nodes: orchestrator, app", "nodes: eureka"))
        self.who = ("orchestrator", "s:one")
        p = mock.patch.object(cli_rules, "caller", side_effect=lambda: self.who)
        p.start()
        self.addCleanup(p.stop)

    def convs(self):
        return json.loads((self.tmp / "h" / "rulecards.json").read_text())["conv"]

    def run_cmd(self, *argv, code=0, set_=None, task=None):
        """cli.main with the handler replaced (it returns `code`, or raises it) -> stdout."""
        def fn(args):
            for k, v in (set_ or {}).items():
                setattr(args, k, v)
            if isinstance(code, BaseException):
                raise code
            print("normal output")
            return code
        parser = cli.build_parser()
        ns = parser.parse_args(list(argv))
        ns.fn = fn
        with mock.patch.object(cli, "build_parser", return_value=mock.Mock(parse_args=lambda a: ns)), \
                mock.patch.object(cli, "resolve_refs"), mock.patch.object(cli.eureka_role, "gate"), \
                mock.patch.object(cli.orch_owner, "guard"), mock.patch.object(cli.orch_owner, "after"), \
                mock.patch.object(orchestrator, "orch_touch"), \
                mock.patch.object(cli_rules, "_task", return_value=task or {}):
            return self.main(*argv)[1]

    def fresh(self):
        self.who = ("orchestrator", f"s:{time.monotonic_ns()}")

    @staticmethod
    def cards_in(text):
        return [s for s in rulepack.STEPS if f"CARD<{s}>" in text]

    def test_rulepack_card_every_command_of_the_table(self):
        spec = ("--repo", "r", "--spec", "s", "--checklist", "c")
        rows = [(("goal", "lock", "G", "--approved-by", "ve", "--words", "w", "--exit", "build"), ["plan"], {}), (("task", "new", *spec), ["supervise"], {}),
                (("task", "new", *spec, "--allow-labhand"), ["supervise", "lab"], {}),
                (("review", "new", "t"), ["supervise"], {}), (("merge", "enqueue", "t"), ["merge"], {}),
                (("pause", "on"), ["pause"], {}), (("repo", "new"), ["rename"], {}), (("repo", "list"), [], {}),
                (("pause", "off"), [], {}), (("board",), [], {}), (("merge", "status"), [], {}),
                (("questions", "t"), ["questions"], {"set_": {"rule_steps": ("questions",)}}), (("questions", "t"), [], {}),
                (("orch", "inbox"), ["messages"], {"set_": {"rule_steps": ("messages",)}}),
                (("task", "finish", "t"), ["merge"], {"task": {"worktree": True, "commit": "c"}}),
                (("task", "finish", "t"), ["merge", "push"], {"task": {"worktree": True, "merged": True}}),
                (("task", "finish", "t"), ["merge", "push"], {"task": {"commit": "c"}}),
                (("task", "finish", "t"), ["report"], {"task": {"mode": "plan"}})]
        for argv, want, kw in rows:
            with self.subTest(argv=argv, kw=kw):
                self.fresh()
                out = self.run_cmd(*argv, **kw)
                self.assertTrue(out.startswith("normal output\n"), out)
                self.assertEqual(sorted(self.cards_in(out)), sorted(want))

    def test_rulepack_card_command_names_are_the_parsers(self):
        subs = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
        for what, steps in list(cli_rules.STEPS_OF.items()) + [("task finish", ("merge",))]:
            a, _, b = what.partition(" ")
            act = next(x for x in subs[a]._actions if isinstance(x, argparse._SubParsersAction))
            self.assertIn(b, act.choices)
            with mock.patch.object(cli_rules, "_task", return_value={}):
                self.assertEqual(cli_rules._steps(argparse.Namespace(command=a, task="t", **{act.dest: b}), 0), list(steps))

    def test_rulepack_card_questions_and_inbox_say_when(self):
        ns = argparse.Namespace(task="t", json=False, all=False, peek=False)
        for text, want in (("task t\n  #4 [need_info] on P1: which?", ("questions",)), ("task t\n  no open questions", ())):
            ns.rule_steps = ()
            with mock.patch.object(orchestrator, "questions_text", return_value=text), \
                    mock.patch("ccbridge.cli_ledger._print_marked", side_effect=lambda a, read: read({}, None) and 0):
                cli.cmd_questions(ns)
            self.assertEqual(ns.rule_steps, want)
        for msgs, want in (([], ()), ([{"id": "m1"}], ("messages",))):
            with mock.patch.object(orchestrator, "orch_inbox", return_value=msgs), \
                    mock.patch.object(orchestrator, "refuse_inside_worker"), \
                    mock.patch.object(orchestrator, "orch_identity", return_value=PANE), \
                    contextlib.redirect_stdout(io.StringIO()):
                ns.json = True                          # only what the handler notes; `_steps` refuses --json
                cli.cmd_orch_inbox(ns)
            self.assertEqual(ns.rule_steps, want)

    def test_rulepack_card_once_then_the_pointer_line(self):
        self.assertEqual(self.run_cmd("pause", "on"), "normal output\nrules for the step `pause`:\nCARD<pause>\n")
        self.assertEqual(self.run_cmd("pause", "on"), "normal output\nrules: ccbridge rules step pause\n")
        self.who = ("orchestrator", "s:two")
        self.assertIn("CARD<pause>", self.run_cmd("pause", "on"))

    def test_rulepack_card_not_for_a_worker_json_error_dry_run_or_old_texts(self):
        self.assertEqual(self.run_cmd("pause", "on", "--dry-run"), "normal output\n")
        self.assertEqual(self.run_cmd("orch", "inbox", "--json", set_={"rule_steps": ("messages",)}), "normal output\n")
        for code in (1, 2, 3):
            self.assertEqual(self.run_cmd("pause", "on", code=code), "normal output\n")
        self.assertEqual(self.run_cmd("pause", "on", code=orchestrator.OrchestratorError("no")), "")
        self.who = None
        self.assertEqual(self.run_cmd("pause", "on"), "normal output\n")
        self.assertFalse((self.tmp / "h" / "rulecards.json").exists())
        self.who = ("orchestrator", "s:x")
        shutil.rmtree(self.rules / "src")
        self.assertEqual(self.run_cmd("pause", "on"), "normal output\n")

    def test_rulepack_card_a_failure_never_breaks_the_command(self):
        with mock.patch.object(rulepack, "card", side_effect=RuntimeError("x")):
            self.assertEqual(self.run_cmd("pause", "on"), "normal output\n")
        (self.tmp / "h").mkdir(exist_ok=True)
        for junk in ("[1]", "{broken", '{"conv": 3}', '{"conv": {"s:one": {"at": "x", "steps": 4}}}'):
            (self.tmp / "h" / "rulecards.json").write_text(junk)
            self.assertIn("CARD<pause>", self.run_cmd("pause", "on"), junk)

    def test_rulepack_card_signals(self):
        steps, t = cli_rules.steps_of, {"id": "t"}
        for sig, want in (("v:P1", ["verify"]), ("review:need:0:abc", ["review"]), ("review:none:r", []),
                          ("merge:done:r:4", ["push"]),
                          ("merge:failed:r:4", ["merge-trouble"]), ("merge:conflict:r:4", ["merge-trouble"]),
                          ("req:done:done:yes", ["req-done"]), ("plan:orphan:p:o:0", ["recover"]),
                          ("recover:capped:t:j", ["recover"]), ("q:1", []), ("p:P3", []), ("state:idle:j:", [])):
            self.assertEqual(steps(t, sig), want, sig)
        over = {"id": "t", "waits_for_finish": True}
        with mock.patch.object(cli_rules, "_task", return_value={}):
            self.assertEqual(steps(over, "state:idle:j:"), ["verify"])
            self.assertEqual(steps(over, "state:queued:j:"), [])
        for status, want in (("lost", ["recover"]), ("needs_human", [])):       # the board's own text of a dead job
            for n_q in (0, 1):
                v = {"id": "t", "status": "needs_orchestrator", "job": "j", "job_status": status, "why": None, "error": None,
                     "questions": [{"id": 1}] * n_q, "pending": [], "problems": []}
                item = {"id": "t", "attention": orch_board.attention(v), "waits_for_finish": orch_board.waits_for_finish(v)}
                got = [s for sig in orch_board.signals(v) for s in steps(item, sig)]
                self.assertEqual(got, want, item)
        with mock.patch.object(cli_rules, "_task", return_value={"review_of": "x"}):
            self.assertEqual(steps(over, "state:idle:j:"), ["review"])

    def test_rulepack_card_tick(self):
        items = [{"id": "t", "signals": ["v:P1"]}, {"id": "u", "signals": ["merge:done:r:1"], "kind": "merge"}]
        out = self.run_cmd("tick", code=3, set_={"rule_items": items})
        self.assertEqual(self.cards_in(out), ["verify"])        # the quiet text does not show merge_done
        self.fresh()
        self.assertEqual(self.cards_in(self.run_cmd("tick", "--rows", set_={"rule_items": items})), ["verify", "push"])

    def test_rulepack_card_watch_after_its_lines_once_per_run(self):
        def item(n):
            return {"id": f"t{n}", "status": "idle", "attention": "a candidate", "waits_for_finish": False,
                    "signals": [f"v:P{n}"], "lines": {f"v:P{n}": f"t{n}: candidate to verify"}, "kind": "x"}
        script, out = [[item(1)], [item(1), item(2)], [item(1), item(2)]], []
        with mock.patch.object(orchestrator, "tick_items", side_effect=lambda cfg, window=True: ("", script.pop(0))), \
                mock.patch.object(orchestrator, "orch_identity", return_value="unknown"), \
                mock.patch.object(orchestrator, "orch_reader", return_value=object()), \
                mock.patch.object(orchestrator, "orch_follow", return_value=([], "m")), \
                mock.patch.object(orchestrator, "orch_pending", return_value=[]):
            cli_watch.watch({}, interval=0, rounds=3, out=out.append, sleep=lambda s: None, once=False,
                            cursor=watch_cursor.Memory())
        cards = [i for i, line in enumerate(out) if "CARD<verify>" in line]
        self.assertEqual(len(cards), 1, out)
        self.assertEqual(out[cards[0]], "rules for the step `verify`:\nCARD<verify>")
        self.assertIn("t1", out[cards[0] - 1])
        self.assertFalse([x for x in out if "rules: ccbridge" in x])
        self.assertTrue(any("t2" in x for x in out[cards[0] + 1:]), out)
        self.assertTrue(all("\n" not in x for i, x in enumerate(out) if i != cards[0]))

    def test_rulepack_card_app_conversation_lasts_six_hours_and_age_cleans(self):
        claim = cli_rules.claim
        self.assertEqual(claim("app:x", ["merge"], now=1000), ["merge"])
        self.assertEqual(claim("s:p", ["merge"], now=1000), ["merge"])
        at = 1000 + 6 * 3600 - 1
        self.assertEqual((claim("app:x", ["merge"], now=at), claim("s:p", ["merge"], now=at)), ([], []))
        at += 2                                         # six hours after the card, not after the last command
        self.assertEqual((claim("app:x", ["merge"], now=at), claim("s:p", ["merge"], now=at)), (["merge"], []))
        claim("s:new", ["merge"], now=at + cli_rules.KEEP_S + 1)
        self.assertEqual(list(self.convs()), ["s:new"])

    def test_rulepack_card_state_is_safe_with_many_writers(self):
        won, gate = [], threading.Barrier(8)

        def one(n):
            gate.wait()
            won.extend(cli_rules.claim("s:same", ["merge"]))
            cli_rules.claim(f"s:{n}", ["merge"])
        ts = [threading.Thread(target=one, args=(n,)) for n in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(won, ["merge"])
        self.assertEqual(len(self.convs()), 9)


class Caller(Base):
    def test_rulepack_card_caller(self):
        d = self.tmp / "pane"
        d.mkdir()
        for ident, node in ((PANE, "orchestrator"), ("/r/repo/p6", "orchestrator"), ("/r/repo/eureka", "eureka"),
                            (orch_ident.OVERVIEW, None)):
            with mock.patch.object(watch_cursor, "session", return_value=(ident, "s:1", d)):
                self.assertEqual((cli_rules.caller() or (None,))[0], node)
        with mock.patch.object(watch_cursor, "session", return_value=(PANE, "s:1", d)):
            before = cli_rules.caller()[1]
            (d / "compacted").touch()
            self.assertNotEqual(cli_rules.caller()[1], before)
        with mock.patch.object(watch_cursor, "session", return_value=None):
            self.assertIsNone(cli_rules.caller())
            orch_ident._state["memo"] = ("app:chat", None, "as")
            self.assertEqual(cli_rules.caller(), ("app", "app:chat"))
            orch_ident._state["memo"] = (orch_ident.UNKNOWN, None, "worker")
            self.assertIsNone(cli_rules.caller())


PROBE = r"""
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from ccbridge import cli_rules, orch_base, proctree
for _ in range(500):                      # the host writes state.json just after it forks us
    if os.getppid() in orch_base._known_pane_hosts():
        break
    time.sleep(0.02)
cmd = [sys.executable, "-m", "ccbridge", "repo", "new", "--parent", sys.argv[2]]
def run(label, env):
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    print(label, p.returncode, "CARD" if "CARD<rename>" in p.stdout else
          "POINTER" if "rules: ccbridge rules step rename" in p.stdout else "NOTHING", p.stderr[-300:].replace("\n", " "))
env = dict(os.environ, PYTHONPATH=sys.argv[1])
run("FIRST", env)
run("SECOND", env)
open(os.path.join(sys.argv[3], "compacted"), "w").close()
run("COMPACTED", env)
who = "import sys; from ccbridge import cli_rules; print(cli_rules.caller())"
p = subprocess.run([sys.executable, "-c", who], env=proctree.tagged_env(env, proctree.new_tag()), capture_output=True, text=True)
print("WORKER", p.stdout.strip(), p.stderr[-300:])
print("PROBE_END")
"""


class RealPane(TermBase):
    def test_rulepack_card_in_a_real_pane(self):
        copy = self.tmp / "copy"
        shutil.copytree(ROOT / "ccbridge", copy / "ccbridge", ignore=shutil.ignore_patterns("__pycache__", "web", "src"))
        src = copy / "ccbridge" / "orchestrator_rules" / "src"
        src.mkdir()
        (src / "10-steps.md").write_text(STEP_TEXT)
        parent = self.tmp / "new"
        parent.mkdir()
        key = key_of(self.repo)
        d = termsess.pane_dir(key, 1)
        real = termlaunch.pane_command(str(self.repo), 1, fresh=True)
        env = dict(real["env"], PYTHONDONTWRITEBYTECODE="1", CLAUDECODE="1", HOME=str(self.tmp))

        def cmd(repo_path, pane, *, fresh=False):
            return {"argv": [sys.executable, "-c", PROBE, str(copy), str(parent), str(d)], "cwd": real["cwd"], "env": env}
        termsess.start(key, str(self.repo), 1, command=cmd)
        wait_until(lambda: termsess.read_state(d).get("state") not in (None, "running"), timeout=120)
        text = (wait_until(lambda: termsess.replay(key, 1), timeout=60) or b"").decode(errors="replace")
        self.assertIn("PROBE_END", text)
        for want in ("FIRST 0 CARD", "SECOND 0 POINTER", "COMPACTED 0 POINTER", "WORKER None"):
            self.assertIn(want, text)


class LostRules(unittest.TestCase):
    """The repository's own `src/` in a copy: a file or a block that is gone is said, and a session never starts on the rest
    alone."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rules = Path(tmp.name) / "rules"
        shutil.copytree(termlaunch.RULES_DIR, rules)
        self.src = rules / "src"
        self.repo = Path(tmp.name) / "myrepo"
        self.repo.mkdir()
        for p in (mock.patch.object(termlaunch, "RULES_DIR", rules),
                  mock.patch.dict(os.environ, {"CCBRIDGE_HOME": tmp.name + "/h", "CLAUDE_CONFIG_DIR": tmp.name + "/c"})):
            p.start()
            self.addCleanup(p.stop)

    def show(self, node):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["rules", "show", node])
        return code, out.getvalue(), err.getvalue()

    def test_rulepack_lost_whole_source_is_ok(self):
        self.assertEqual((rulepack.doctor_row()[0], rulepack.gaps()), ("OK", []))
        for node in rulepack.FALLBACK:
            self.assertEqual(rulepack.rules(node), (rulepack.pack(node), True))

    def test_rulepack_lost_any_file_fails_doctor(self):
        files = rulepack.files()
        self.assertGreater(len(files), 10)
        for path in files:
            text = path.read_bytes()
            path.unlink()
            self.assertEqual(rulepack.doctor_row()[0], "FAIL", path.name)
            path.write_bytes(text)

    def test_rulepack_lost_block_puts_the_fallback_first(self):
        for node, ids in rulepack.REQUIRED.items():
            for bid in ids:
                b = next(b for b in rulepack.blocks() if b["id"] == bid)
                path = self.src / b["file"]
                text = path.read_text(encoding="utf-8")
                path.write_text(text.replace(f"## {bid}\n", f"## Gone {bid}\n"), encoding="utf-8")
                self.assertIn(f"pack {node}: the block {bid!r} is gone", rulepack.gaps())
                if node in rulepack.FALLBACK:
                    got, whole = rulepack.rules(node)
                    self.assertFalse(whole)
                    self.assertTrue(got.startswith(rulepack.FALLBACK[node]), (node, bid))
                    self.assertTrue(got.endswith(rulepack.pack(node)))
                path.write_text(text, encoding="utf-8")

    def test_rulepack_lost_stop_conditions_are_told_to_the_pane_and_the_app(self):
        (self.src / "10-orchestrator.md").unlink()
        text = termlaunch.build_prompt(str(self.repo), 1)
        self.assertTrue(text.startswith(rulepack.FALLBACK["orchestrator"]))
        self.assertIn(rulepack.missing("orchestrator"), text)
        code, out, err = self.show("app")
        self.assertEqual(code, 1)
        self.assertIn("stop-conditions", err)
        self.assertIn(rulepack.pack("app"), out)

    def test_rulepack_lost_any_block_is_named(self):
        """Each block in turn: `gaps`, doctor and `rules check` say it, for every node that gets it."""
        for b in rulepack.blocks():
            path = self.src / b["file"]
            text = path.read_text(encoding="utf-8")
            path.write_text(re.sub(rf"(?ms)^## {b['id']}\n.*?(?=^## |\Z)", "", text), encoding="utf-8")
            self.assertNotIn(b["id"], [x["id"] for x in rulepack.blocks()])
            gone = rulepack.gaps()
            for n in b["nodes"]:
                what = f"pack {n}" if b["step"] == "always" else f"card {n} / {b['step']}"
                self.assertTrue({f"{what}: the block {b['id']!r} is gone", f"{what} is gone"} & set(gone), (b["id"], n, gone))
            self.assertEqual(rulepack.doctor_row()[0], "FAIL", b["id"])
            path.write_text(text, encoding="utf-8")
        self.assertEqual(rulepack.gaps(), [])

    def test_rulepack_the_list_of_blocks_is_the_source(self):
        """A new block goes into `BLOCKS` too, or its loss would be silent; `REQUIRED` names only blocks of the packs."""
        listed = [(i, nodes.split(), step) for nodes, step, ids in rulepack.BLOCKS for i in ids.split()]
        source = [(b["id"], b["nodes"], b["step"]) for b in rulepack.blocks()]
        self.assertEqual(sorted(listed), sorted(source))
        for node, ids in rulepack.REQUIRED.items():
            self.assertLessEqual(set(ids), set(rulepack.expected(node, "always")), node)

    def test_rulepack_lost_card_is_named(self):
        (self.src / "40-merge.md").unlink()
        self.assertIn("card orchestrator / push is gone", rulepack.gaps())
        self.assertTrue(rulepack.rules("orchestrator")[1])             # its pack is whole

    def test_rulepack_the_log_rule_follows_the_store(self):
        """One source (`contract.log_rule`): the prompt and `rules show builder` hold the line that fits, no block repeats it."""
        for store, fits, other in (("off", contract.LOG_RULE, contract.LOG_RULE_ON), ("on", contract.LOG_RULE_ON, contract.LOG_RULE)):
            with mock.patch.object(contract.config, "load", return_value={"store": store}):
                for text in (contract.beacon_prompt("t1", "SPEC"), self.show("builder")[1]):
                    self.assertEqual((text.count(fits), text.count(other)), (1, 0), store)
                small = contract.beacon_prompt("t1", "SPEC", node="small")
                self.assertEqual((small.count(fits), small.count(other)), (0, 0), store)
        for node in ("builder", "small"):       # only the block `worker-end` names the command, for an idea and the handoff
            self.assertEqual(sorted(re.findall(r"ccbridge log( --kind \w+)?", rulepack.pack(node))), [" --kind handoff", " --kind idea"])

    def test_rulepack_a_small_task_gets_the_small_pack(self):
        """`task new --small` writes the node (`small_path.NODE`), its worker's prompt is the `small` pack."""
        node = rulepack.task_node({"id": "t", "node": small_path.NODE, "model": "local"})
        self.assertEqual(node, "small")
        self.assertTrue(contract.beacon_prompt("t1", "SPEC", node=node).startswith(rulepack.pack("small")))


class Doctor(Base):
    def test_rulepack_doctor_row(self):
        level, name, detail = rulepack.doctor_row()
        self.assertEqual((level, name), ("FAIL", "rules"))
        self.assertIn("no pack for orchestrator", detail)
        whole = "\n".join(f"## {n}\nnodes: {n}\nstep: always\nRULE {n}\n" for n in rulepack.NODES)
        self.src(a10_a=whole)
        level, _, detail = rulepack.doctor_row()
        self.assertEqual(level, "OK", detail)
        self.assertIn("orchestrator 17/6000", detail)
        self.src(a10_a=whole + "\n## bad\nnodes: cook\nstep: always\nx\n")
        level, _, detail = rulepack.doctor_row()
        self.assertEqual(level, "FAIL")                      # a rule that reaches nobody
        self.assertIn("'cook'", detail)
        self.src(a10_a=whole.replace("RULE small", "x" * 1501))
        level, _, detail = rulepack.doctor_row()
        self.assertEqual(level, "WARN", detail)              # everything arrives, one pack is too long

    def test_rulepack_doctor_prints_it(self):
        with mock.patch.object(rulepack, "doctor_row", return_value=("WARN", "rules", "THE ROW")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli_admin.cmd_doctor(cli.build_parser().parse_args(["doctor"]))
        self.assertRegex(out.getvalue(), r"WARN\s+rules: THE ROW")


if __name__ == "__main__":
    unittest.main()
