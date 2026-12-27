# -*- coding: utf-8 -*-
"""Panes start with `--autocompact` (config `pane_autocompact`, `ccbridge.autocompact`): which command lines get it, a
program that does not know it, and the values the config takes. Hermetic; the program is a script, never Claude Code."""
import json
import os
import subprocess
import threading
import time
import unittest
from unittest import mock

from test_termlaunch import TermBase
from ccbridge import autocompact, config, runner

KNOWS = "  --autocompact <auto|tokens>  Auto-compact window size (auto, or at least 100k tokens)"
EUREKAS = (7, "e:myrepo/p3")


class AutocompactBase(TermBase):
    def setUp(self):
        super().setUp()
        for kept in (autocompact._KNOWS, autocompact._FAILED):
            self.addCleanup(kept.clear)
            kept.clear()
        self.calls = self.home.parent / "calls"
        self.program = self.home.parent / "program"
        self.install(KNOWS)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_CLAUDE": str(self.program)})
        p.start()
        self.addCleanup(p.stop)

    def install(self, help_text, code=0, before=""):
        """A new program file (as an update makes one) that notes each call."""
        new = self.program.with_name("program.new")
        new.write_text(f"#!/bin/sh\necho \"$@ key=$ANTHROPIC_API_KEY\" >> '{self.calls}'\n{before}\n"
                       f"cat <<'END'\n{help_text}\nEND\nexit {code}\n")
        new.chmod(0o755)
        os.replace(new, self.program)

    def asked(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def set(self, value):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps({"pane_autocompact": value}))

    def value(self, pane, **kw):
        argv = self.argv(pane, **kw)
        self.assertLessEqual(argv.count("--autocompact"), 1)
        return self.opt(argv, "--autocompact") if "--autocompact" in argv else None


class TestPanes(AutocompactBase):
    def check_new(self, pane):
        argv = self.argv(pane)
        self.assertIn("--session-id", argv, pane)
        self.assertEqual(self.opt(argv, "--autocompact"), "183k", pane)
        self.assertTrue(argv[argv.index("--autocompact") + 2].startswith("--"), pane)
        return self.opt(argv, "--session-id")

    def check_resumed(self, pane):
        self.store_conversation(self.check_new(pane))
        argv = self.argv(pane, restart={"mode": "resume", "message": "go on"})
        self.assertIn("--resume", argv, pane)
        self.assertEqual(self.opt(argv, "--autocompact"), "183k", pane)
        self.assertEqual(argv[-1], "go on", pane)

    def test_autocompact_new_pane_has_it(self):
        for pane in (1, 6):
            self.check_new(pane)
        self.assertEqual(self.value(1, restart={"mode": "summary", "handoff": "so far"}), "183k")

    def test_autocompact_resumed_pane_has_it(self):
        for pane in (1, 6):
            self.check_resumed(pane)
        self.assertIn("--resume", self.argv(1))             # opened again, no restart
        self.assertEqual(self.value(1), "183k")

    def test_autocompact_eureka_pane_has_it(self):
        for pane in EUREKAS:
            self.check_resumed(pane)                        # new, then resumed

    def test_autocompact_shell_has_none(self):
        self.assertIsNone(self.value(0))
        self.assertEqual(self.asked(), [])

    def test_autocompact_worker_has_none(self):
        meta = {"claude": str(self.program), "session_id": "00000000-0000-0000-0000-000000000000", "cwd": str(self.repo),
                "permission_mode": "auto", "beacon_python": "p", "beacon_home": "h", "beacon_run": "r"}
        for cmd in (runner.claude_command(meta, config.load(), "brief"), runner.beacon_command(meta, "rules", config.load())):
            self.assertNotIn("--autocompact", " ".join(cmd))

    def test_autocompact_value_of_the_config(self):
        for given in (200000, "250k"):
            self.set(given)
            for pane in (1, 7):
                self.assertEqual(self.value(pane), str(given), pane)

    def test_autocompact_auto_leaves_it_out(self):
        self.set("auto")
        for pane in (1, *EUREKAS):
            self.assertIsNone(self.value(pane), pane)
        self.assertEqual(self.asked(), [])                  # nothing to ask

    def test_autocompact_old_claude_leaves_it_out(self):
        for text in ("  --model <model>", "  --autocompact-window <tokens>", "  --no-autocompact"):
            self.install(text)
            for pane in (1, 7):
                self.assertIsNone(self.value(pane), (text, pane))


class TestAsking(AutocompactBase):
    def test_autocompact_asks_once_per_program_file(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test-not-real"}):
            for pane in (1, 2, 7):
                self.assertEqual(self.value(pane), "183k")
        self.assertEqual(self.asked(), ["--help key="])     # once, and without the key
        self.install("  --model <model>")                   # another version in its place: asked again
        self.assertEqual([self.value(1), self.value(2)], [None, None])
        self.assertEqual(len(self.asked()), 2)

    def test_autocompact_no_answer_leaves_it_out_and_is_not_remembered(self):
        self.install(KNOWS, code=1)
        self.assertIsNone(self.value(1))
        self.assertEqual(autocompact._KNOWS, {})
        self.install(KNOWS, before="sleep 30")
        with mock.patch.object(autocompact, "HELP_TIMEOUT", 0.3):
            self.assertIsNone(self.value(1))
        with mock.patch.object(autocompact.subprocess, "Popen", side_effect=subprocess.SubprocessError):
            self.assertFalse(autocompact.known(str(self.program)))
        self.install(KNOWS)
        self.assertEqual(self.value(1), "183k")
        self.program.unlink()
        self.assertIsNone(self.value(1))

    def test_autocompact_later_pane_asks_the_same_file_again(self):
        with mock.patch.object(autocompact, "_asked", side_effect=[None, True]) as ask:
            self.assertEqual([autocompact.known(str(self.program)) for _ in range(3)], [False, True, True])
        self.assertEqual(ask.call_count, 2)


def test_autocompact_hanging_help_is_asked_once_for_panes_that_start_together(tmp_path, monkeypatch):
    calls, program = tmp_path / "calls", tmp_path / "program"
    program.write_text(f"#!/bin/sh\necho asked >> '{calls}'\nsleep 30\n")
    program.chmod(0o755)
    monkeypatch.setattr(autocompact, "_KNOWS", {})
    monkeypatch.setattr(autocompact, "_FAILED", {})
    monkeypatch.setattr(autocompact, "HELP_TIMEOUT", 1)
    asked, answers = autocompact._asked, []
    asking, release = threading.Event(), threading.Event()

    def slow(p):
        asking.set()
        release.wait(20)                                    # until every other pane waits for this question
        return asked(p)

    monkeypatch.setattr(autocompact, "_asked", slow)
    threads = [threading.Thread(target=lambda: answers.append(autocompact.known(str(program))), daemon=True)
               for _ in range(4)]
    threads[0].start()
    assert asking.wait(20)
    for t in threads[1:]:
        t.start()
    time.sleep(0.3)                                         # they are inside known() now
    release.set()
    for t in threads:
        t.join(20)
    assert answers == [False] * 4
    assert calls.read_text().splitlines() == ["asked"]
    assert not autocompact.known(str(program))
    assert len(calls.read_text().splitlines()) == 2         # a later pane asks again


class TestConfig(AutocompactBase):
    def test_autocompact_default_is_183k(self):
        self.assertEqual(config.DEFAULTS["pane_autocompact"], "183k")
        self.assertEqual(config.load()["pane_autocompact"], "183k")

    def test_autocompact_good_values(self):
        for v in ("auto", "100k", "183k", "100000", 100000, 183000):
            self.set(v)
            self.assertEqual(config.load()["pane_autocompact"], v)

    def test_autocompact_bad_value_is_refused(self):
        for v in ("", "99k", 99999, "99999", "183K", "183 k", "183k\n", "-183k", "1.5k", 183000.0, 150000.5, True, False, None,
                  [], {}, "AUTO", "off", "٣٠٠k", "9" * 5000):
            self.set(v)
            with self.assertRaisesRegex(SystemExit, "pane_autocompact", msg=repr(v)[:40]):
                config.load()


if __name__ == "__main__":
    unittest.main()
