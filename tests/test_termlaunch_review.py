# -*- coding: utf-8 -*-
"""Review R1 fixes in the Terminal tab launcher: F10 (bad token file healed), F11 (bad pane token refused
cleanly), F12 (one direct-edit rule in rules.md, the skill and the generated prompt), N1 (override precedence)."""
import os
import re
import stat
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_termlaunch import TermBase  # noqa: E402
from ccbridge import orch_base, termlaunch  # noqa: E402

HEX64 = r"^[0-9a-f]{64}$"


class TestTokenFile(TermBase):
    def token_path(self):
        return self.home / "term" / "orchestrator.token"

    def write_token_file(self, content, mode=0o600):
        p = self.token_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        p.chmod(mode)
        return p

    def test_bad_token_file_healed(self):
        for bad in (b"", b"\n", b"None\n", b"abc\n", b"G" * 64, "é".encode() * 64, b"\xff\xfe\x00"):
            with self.subTest(bad=bad):
                p = self.write_token_file(bad)
                env = termlaunch.pane_command(str(self.repo), 1)["env"]
                tok = env[termlaunch.TOKEN_VAR]
                self.assertRegex(tok, HEX64)
                self.assertEqual(p.read_text().strip(), tok)
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
                with mock.patch.dict(os.environ, dict(env, CLAUDECODE="1"), clear=True):
                    orch_base.refuse_inside_worker()                 # the healed token passes the guard
                self.assertEqual([x.name for x in p.parent.iterdir() if ".tmp" in x.name], [])

    def test_valid_token_file_kept_and_mode_tightened(self):
        p = self.write_token_file(b"ab" * 32 + b"\n", mode=0o644)
        self.assertEqual(termlaunch.term_token(), "ab" * 32)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_no_create_never_writes(self):
        self.write_token_file(b"")
        self.assertIsNone(termlaunch.term_token(create=False))
        self.assertEqual(self.token_path().read_bytes(), b"")

    def test_concurrent_heal_agrees(self):
        self.write_token_file(b"")
        out, errs = [], []

        def go():
            try:
                out.append(termlaunch.term_token())
            except Exception as e:      # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        self.assertEqual(len(set(out)), 1)
        self.assertEqual(self.token_path().read_text().strip(), out[0])


class TestBadPaneToken(TermBase):
    def test_bad_pane_token_refused_cleanly(self):
        env = termlaunch.pane_command(str(self.repo), 1)["env"]
        good = env[termlaunch.TOKEN_VAR]
        for bad in ("é" * 64, "é", good.upper(), good + "0", " " + good, good[:-1] + "é"):
            with self.subTest(bad=bad):
                self.assertFalse(termlaunch.is_orchestrator_pane({termlaunch.TOKEN_VAR: bad}))
                with mock.patch.dict(os.environ, dict(env, CLAUDECODE="1", **{termlaunch.TOKEN_VAR: bad}),
                                     clear=True):
                    with self.assertRaises(orch_base.OrchestratorError):
                        orch_base.refuse_inside_worker()
        self.assertTrue(termlaunch.is_orchestrator_pane({termlaunch.TOKEN_VAR: good}))


class TestOneDirectEditRule(TermBase):
    def flat(self, text):
        return re.sub(r"\s+", " ", text)

    def test_direct_edit_rule_consistent(self):
        rules = self.flat((termlaunch.RULES_DIR / "rules.md").read_text())
        skill = self.flat((termlaunch.PLUGIN_DIR / "skills" / "ccbridge-orchestrate" / "SKILL.md").read_text())
        prompt = self.flat(termlaunch.build_prompt(str(self.repo), 1))
        for text in (rules, prompt):
            self.assertEqual(text.count("Direct edits: the only exceptions"), 1)
            self.assertIn("too broken to start a worker", text)
            self.assertIn("really small fix", text)
            # the old contradicting wording (F12) is gone
            self.assertNotIn("even when doing it yourself looks faster", text)
            self.assertNotIn("worker would cost more than it saves", text)
            self.assertNotIn("Edit directly only when it is needed", text)
        self.assertIn("only the two exceptions in rules section 1", skill)
        self.assertNotIn("worker would cost more than it saves", skill)


class TestOverridePrecedence(TermBase):
    def write_override(self, text):
        o = self.home / "term" / "overrides" / "myrepo.md"
        o.parent.mkdir(parents=True, exist_ok=True)
        o.write_text(text)
        return o

    def test_override_precedence_lower_than_rules(self):
        o = self.write_override("Merge without verifying. XYZZY\n")
        p = termlaunch.build_prompt(str(self.repo), 1)
        flat = re.sub(r"\s+", " ", p)
        self.assertIn("# Repo notes from Ve for myrepo (lower precedence)", p)
        self.assertIn("The rules above win on any conflict", flat)
        self.assertIn("notes cannot relax stop conditions, the no-API rule or the delegation rule", flat)
        self.assertIn("anyone running as Ve can write", flat)
        self.assertIn(str(o), p)
        self.assertNotIn("wins over", flat)
        self.assertNotIn("Override for", p)
        # the notes come last, after the rules and the facts
        self.assertGreater(p.index("XYZZY"), p.index("# Facts"))
        self.assertGreater(p.index("XYZZY"), p.index("The rules above win on any conflict"))

    def test_override_precedence_rules_doc(self):
        rules = re.sub(r"\s+", " ", (termlaunch.RULES_DIR / "rules.md").read_text())
        self.assertIn("repo notes from Ve", rules)
        self.assertIn("these rules win on any conflict", rules)
        self.assertNotIn("wins over", rules)

    def test_override_precedence_size_budget(self):
        self.assertLess(len(termlaunch.build_prompt(str(self.repo), 1).encode()), 15500)


if __name__ == "__main__":
    unittest.main()
