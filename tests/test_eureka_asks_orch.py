# -*- coding: utf-8 -*-
"""Eureka talks only to its orchestrator (Ve, 15 Dec 2026): its pane has no AskUserQuestion tool, its Stop hook sends
a turn that asks in plain text back once to `ccbridge req ask`, its questions never notify Ve (Claude Code's own
prompts still do), and eureka.md, its fallback, rules.md and the orchestrate skill say so. Hermetic: temp home, no
real CLI, no real osascript / ntfy."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
import test_term_waiting
import test_termidle
from term_helpers import TermBase

from ccbridge import config, eureka_ids, eureka_launch, overview_pane, termhook, termidle, termlaunch, termnotify, termpoll, termwait

HOOK = str(Path(termhook.__file__).resolve())
RULES = termlaunch.RULES_DIR
OWNER = "my-repo/p3"
QUESTION = "Both arms tie on cost.\n\nShould I run ten more sessions, or stop here?"
CAN_VE = "REQ-55 is paused.\n\nCan Ve run launchctl for the guard?"
WAITS = "The pipeline is ready.\n\nWaiting for Ve:\n- approve launchctl in this pane"
STATUS = "REQ-55: asked my orchestrator whether to add an arm; the default is to stop after look 2."


def flat(text):
    return re.sub(r"\s+", " ", text)


class TestNoQuestionTool(TermBase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "my-repo"
        self.repo.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_CLAUDE": "/bin/echo", "CLAUDE_CONFIG_DIR": str(self.tmp / "cc")})
        p.start()
        self.addCleanup(p.stop)

    def check(self, argv):
        self.assertEqual(argv.count("--disallowedTools"), 1)
        i = argv.index("--disallowedTools")
        self.assertEqual(argv[i + 1], "AskUserQuestion")
        self.assertTrue(argv[i + 2].startswith("--"), "the flag takes a list: it must not eat the first message")

    def test_shared_and_owner_first_start_and_restart(self):
        for owner in (None, OWNER):
            for stored in (False, True):
                with mock.patch.object(termlaunch, "conversation_exists", lambda *a, **k: stored):
                    for kw in ({}, {"resume": True, "first": "M"}, {"first": "handoff"}):
                        with self.subTest(owner=owner, stored=stored, kw=kw):
                            argv = eureka_launch.command(str(self.repo), config.load(), owner=owner, **kw)
                            self.check(argv)
                            self.assertEqual("--resume" in argv, bool(stored and kw.get("resume")))

    def test_what_the_pane_really_runs_and_panes_1_to_6_keep_the_tool(self):
        for pane in (7, eureka_ids.of_owner(OWNER)):
            self.check(termlaunch.pane_command(str(self.repo), pane, fresh=True)["argv"])
        for pane in range(1, 7):
            self.assertNotIn("--disallowedTools", termlaunch.pane_command(str(self.repo), pane, fresh=True)["argv"])

    def test_constant_shared_with_the_overview(self):
        self.assertIs(overview_pane.NO_TOOLS, termlaunch.NO_TOOLS)
        with mock.patch.object(termlaunch, "NO_TOOLS", "X"):
            argv = eureka_launch.command(str(self.repo), config.load())
        self.assertEqual(argv[argv.index("--disallowedTools") + 1], "X")


class TestStopHook(TermBase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "pane"
        self.d.mkdir()
        (self.d / "role.json").write_text(json.dumps({"role": "eureka"}))
        (self.d / "started.json").write_text(json.dumps({"pane": 7}))

    def hook(self, event, payload):
        """As the pane's settings run it: a script, `-I`."""
        p = subprocess.run([sys.executable, "-I", HOOK, event, str(self.d)], input=json.dumps(payload).encode(),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        return json.loads(p.stdout) if p.stdout else None

    def stop(self, text, active=False, **kw):
        return self.hook("stop", dict({"hook_event_name": "Stop", "last_assistant_message": text,
                                       "stop_hook_active": active}, **kw))

    def act(self):
        doc = json.loads((self.d / "activity.json").read_text())
        return doc["state"], doc["ask"]

    def test_refused_once_then_a_status_line_ends_it(self):
        for pane in (7, "e:" + OWNER):
            (self.d / "started.json").write_text(json.dumps({"pane": pane}))
            for text in (QUESTION, CAN_VE, WAITS):
                with self.subTest(pane=pane, text=text):
                    self.hook("prompt", {})
                    self.assertEqual(self.stop(text), {"decision": "block", "reason": termhook.EUREKA_REASON})
                    self.assertEqual(self.act(), ("busy", None))
                    self.assertIsNone(self.stop(STATUS, active=True))
                    self.assertEqual(self.act(), ("idle", None), "nothing is open: no marker")

    def test_never_twice_in_a_row_but_again_in_the_next_turn(self):
        self.assertTrue(self.stop(QUESTION))
        for _ in range(3):
            self.assertIsNone(self.stop(QUESTION, active=True))
        self.assertEqual(self.act(), ("idle", "asked"))
        self.hook("prompt", {})
        self.assertTrue(self.stop(QUESTION))

    def test_reason(self):
        r = termhook.EUREKA_REASON
        for want in ("`ccbridge req ask REQ --question \"...\"`", "never ask Ve", "orchestrator", "decides and answers",
                     "if not asked yet", "recommendation", "default", "one plain status line that asks nobody anything"):
            self.assertIn(want, r)
        for bad in ("AskUserQuestion", termhook.NO_QUESTION):
            self.assertNotIn(bad, r)

    def test_not_for_reports_nor_stop_failure(self):
        self.assertIsNone(self.stop(STATUS))
        self.assertEqual(self.act(), ("idle", None))
        self.assertIsNone(self.stop(QUESTION, hook_event_name="StopFailure"))

    def test_refused_even_after_a_dialog_of_a_pane_started_before(self):
        self.hook("askq", {})
        self.hook("askdone", {})
        self.assertEqual(self.stop(QUESTION)["reason"], termhook.EUREKA_REASON)

    def test_other_panes_as_before(self):
        (self.d / "role.json").unlink()
        (self.d / "started.json").write_text(json.dumps({"pane": 1}))
        self.assertEqual(self.stop(QUESTION)["reason"], termhook.REASON)
        self.stop(STATUS, active=True)
        self.assertEqual(self.act(), ("idle", "asked"))             # a repo pane: whatever its text says
        (self.d / "started.json").write_text(json.dumps({"pane": "ov"}))
        self.hook("prompt", {})
        self.assertIsNone(self.stop(QUESTION))
        self.assertEqual(self.act(), ("idle", None))

    def test_never_raises(self):
        for name, raw in (("started.json", "[1]"), ("started.json", "{"), ("activity.json", "nope"), ("role.json", "")):
            (self.d / name).write_text(raw)
            self.assertEqual(self.stop(QUESTION)["reason"], termhook.EUREKA_REASON, name)
        with mock.patch.object(termhook, "_eureka", side_effect=OSError("x")):
            self.assertFalse(termhook.blocks(str(self.d), {"hook_event_name": "Stop", "last_assistant_message": QUESTION}))


class TestNeverNotifiesVe(test_term_waiting.WaitBase):
    def setUp(self):
        super().setUp()
        self.mac, self.phone = [], []
        for p in (mock.patch.object(termnotify.ntfy, "notify", lambda msg, key=None: self.phone.append(msg)),
                  mock.patch.object(termnotify, "enabled", lambda *k: True)):
            p.start()
            self.addCleanup(p.stop)

    def notifier(self):
        n = termnotify.Notifier(run=self.mac.append)
        self.assertEqual(n.round(), [])                             # what waits already counts as seen
        return n

    def test_question_and_asked_post_nothing_prompts_still_do(self):
        eureka, n = self.pane(pane=7), self.notifier()
        for event, payload in (("askq", {}), ("stop", {"last_assistant_message": QUESTION})):
            self.hook(eureka, event, payload)
            self.assertIsNotNone(termwait.pane_ask(str(eureka))[0])  # recorded (the board shows it) ...
            self.assertEqual((n.round(), self.mac, self.phone), ([], [], []), event)      # ... never sent
        for i, event in enumerate(("perm", "elicit"), 1):
            self.hook(eureka, "prompt")
            self.hook(eureka, event)
            n.last = {}                                             # one per repo a minute: not what is tested
            self.assertEqual(len(n.round()), 1, event)
            self.assertEqual((len(self.mac), len(self.phone)), (i, i))

    def test_a_eureka_question_never_holds_back_another_panes(self):
        eureka, other, n = self.pane(pane=7), self.pane(pane=2), self.notifier()
        self.hook(eureka, "stop", {"last_assistant_message": QUESTION})
        self.assertEqual(n.round(), [])
        self.hook(other, "stop", {"last_assistant_message": QUESTION})
        self.assertEqual(n.round(), ["my-repo: pane 2 is waiting for you (question)"])

    def test_for_ve(self):
        for pane in (7, eureka_ids.of_owner(OWNER)):
            self.assertEqual([termwait.for_ve(pane, k) for k in ("question", "asked", "permission", "elicitation", None)],
                             [False, False, True, True, True])
        self.assertTrue(all(termwait.for_ve(p, k) for p in range(1, 7) for k in termwait.ANSWERS))


@pytest.fixture
def waits():
    """A `WaitBase` (temp home, fake pane dirs) for the plain test functions the review's checks name."""
    case = test_term_waiting.WaitBase()
    case.setUp()
    try:
        yield case
    finally:
        case.tearDown()
        case.doCleanups()


def markers():
    return termpoll.markers_answer([])[1]["waiting"]


@pytest.mark.parametrize("pane", [7, eureka_ids.of_owner(OWNER)])
def test_a_eureka_question_is_not_in_the_title_count(waits, pane):
    eureka = waits.pane(pane=pane)
    with mock.patch.object(termidle, "_states", {"k1": {"kind": "done", "since": 1, "open_tasks": 0}}):
        for event, payload in (("askq", {}), ("stop", {"last_assistant_message": QUESTION})):
            waits.hook(eureka, event, payload)
            assert termwait.pane_ask(str(eureka))[0]                # recorded, but it waits for its orchestrator
            assert (termwait.repo_count(), markers(), termidle.quiet_count()) == (0, {}, 1), event
        waits.hook(eureka, "prompt")
        waits.hook(eureka, "perm")                                  # only Ve can answer it
        assert (termwait.repo_count(), termidle.quiet_count()) == (1, 0)
        assert [(w["pane"], w["kind"]) for w in markers()["k1"]] == [(pane, "permission")]
        waits.hook(eureka, "stop", {"last_assistant_message": QUESTION})
        waits.hook(waits.pane(pane=2), "stop", {"last_assistant_message": QUESTION})
        assert [w["pane"] for w in markers()["k1"]] == [2]          # a repo pane's question counts as before


def test_owner_pane_permission_prompt_notifies(waits):
    mac, phone, pid = [], [], eureka_ids.of_owner(OWNER)
    with mock.patch.object(termnotify.ntfy, "notify", lambda msg, key=None: phone.append(msg)), \
            mock.patch.object(termnotify, "enabled", lambda *k: True):
        n = termnotify.Notifier(run=mac.append)
        owner, shared = waits.pane(pane=pid), waits.pane(pane=7)
        assert n.round() == []
        waits.hook(owner, "stop", {"last_assistant_message": QUESTION})
        assert n.round() == []
        for event, kind in (("perm", "permission"), ("elicit", "question")):
            waits.hook(owner, "prompt")
            waits.hook(owner, event)
            n.last = {}                                             # one per repo a minute: not what is tested
            assert n.round() == [f"my-repo: Eureka of {OWNER} is waiting for you ({kind})"]
            assert n.round() == []
        assert (len(mac), len(phone)) == (2, 2)
        waits.hook(owner, "prompt")
        for d in (owner, shared):                                   # both kinds of pane id in one round: they sort
            waits.hook(d, "perm")
        assert [w["pane"] for w in termwait.all_waiting()["k1"]] == [7, pid]
        n.last = {}
        assert n.round() == ["my-repo: pane 7 is waiting for you (permission)"]
    assert sorted(str(rec["pane"]) for _, rec in termidle.running_panes()) == ["7", pid]


def test_an_invalid_pane_id_is_no_pane(waits):
    d = waits.pane()
    for pane in ("e:../x", "ov", "7", True, None, ["e:" + OWNER]):
        (d / "started.json").write_text(json.dumps({"key": "k1", "pane": pane, "repo": "/x/my-repo"}))
        waits.hook(d, "perm")
        assert (termwait.all_waiting(), termidle.running_panes()) == ({}, []), pane


class TestQuietRepo(test_termidle.IdleBase):
    def test_a_per_owner_eureka_counts_like_the_shared_one(self):
        waiting = ["my-repo: waiting for you (a question is open, nothing running)"]
        repo_pane, eureka = self.open(1), self.open(eureka_ids.of_owner(OWNER))
        self.step()
        self.turn(repo_pane, STATUS)
        self.hook(eureka, "prompt")
        self.assertEqual(self.wait(), [])                           # its turn runs: the repo is not done
        self.hook(eureka, "perm")
        self.assertEqual(self.wait(), waiting)
        self.turn(eureka, QUESTION)
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])

    def test_a_quiet_repo_never_says_a_eureka_question_waits_for_ve(self):
        eureka = self.open(7)
        self.step()
        self.turn(eureka, QUESTION)
        self.assertEqual(termwait.open_ask(str(eureka))[0], "asked")
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])

    def test_a_eureka_permission_prompt_and_another_panes_question_still_do(self):
        waiting = ["my-repo: waiting for you (a question is open, nothing running)"]
        eureka, other = self.open(7), self.open(1)
        self.step()
        self.turn(eureka, QUESTION)
        self.turn(other, QUESTION)
        self.assertEqual(self.wait(), waiting)
        self.turn(other, STATUS)
        self.hook(eureka, "prompt")
        self.step()
        self.hook(eureka, "perm")
        self.assertEqual(self.wait(), waiting)


def test_eureka_md():
    t = flat((RULES / "eureka.md").read_text(encoding="utf-8"))
    for want in ("**You talk only to your orchestrator** (the Factory pane that owns the REQ): it decides and answers",
                 "Never ask Ve, never wait for him, never write \"Can Ve ...\"", "If Ve himself types here, answer him",
                 "a step auto mode refuses", "(need, options, your recommendation, default)",
                 "`req ask` your orchestrator; it shows Ve, returns his words", "Only the arm differs.",
                 "**Goal or budget change** -> your orchestrator", "`ccbridge req bg start", "`api_billing`", "Ve's Mac"):
        assert want in t
    for bad in ("ask Ve only", "Factory or Ve", "show them to Ve", "change** -> Ve", "Reply in Vietnamese to Ve",
                "needs-ve"):
        assert bad not in t


class TestTexts(TermBase):
    def read(self, rel):
        return flat((RULES / rel).read_text(encoding="utf-8"))

    def test_fallback(self):
        t = flat(eureka_launch.FALLBACK)
        for want in ("Never ask Ve, never wait for him", "decides and answers", "`ccbridge req ask REQ --question",
                     "auto mode refuses", "Only if Ve himself types in this pane, answer him"):
            self.assertIn(want, t)
        self.assertNotIn("ask Ve only", t)

    def test_orchestrator_side(self):
        rules = self.read("rules.md").split("## 12.", 1)[1]
        self.assertIn("Eureka talks only to you: you decide its `req_input` (`req reply`); ask Ve only at a stop "
                      "condition (8).", rules)
        skill = self.read("plugin/skills/ccbridge-orchestrate/SKILL.md").split("## 14.", 1)[1]
        self.assertIn("you decide: `ccbridge req reply REQ --answer \"...\"`; ask Ve yourself, only at a stop condition; "
                      "never send Ve to its pane or leave a `req_input` for Ve.", skill)
        self.assertNotIn("goes to Ve first", skill)
