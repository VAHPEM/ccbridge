# -*- coding: utf-8 -*-
"""The token audit's follow-up runs the repo's own docs tests (test_token_audit_followup_docs_tests_*) and states the
CLAUDE.md size limit they enforce (test_token_audit_followup_size_limit_*)."""
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_token_audit_followup import AUDIT_MD, FollowupBase  # noqa: E402

from ccbridge import tasks  # noqa: E402
from ccbridge_tokaudit import tokaudit_docs, tokaudit_tick, tokaudit_worker  # noqa: E402

SIZE_TEST = '''import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT = 2 * 1024


class T(unittest.TestCase):
    def test_size(self):
        with open(os.path.join(ROOT, "CLAUDE.md"), "rb") as f:
            self.assertLessEqual(len(f.read()), LIMIT)
'''
FIXTURE_ONLY = '''import tempfile
from pathlib import Path


def test_x():
    repo = Path(tempfile.mkdtemp())
    (repo / "CLAUDE.md").write_text("x")
    assert (repo / "CLAUDE.md").read_text() == "x"
'''
VERIFY = "python3 -m unittest tests/test_claude_md.py"


class DocsBase(FollowupBase):
    def put(self, rel, text):
        p = Path(self.repo) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def followup(self):
        self.written()
        (line,) = self.tick()
        return line, self.calls[0]


class TestDocsTests(DocsBase):
    def test_token_audit_followup_docs_tests_problem_runs_exactly_the_readers(self):
        self.put("tests/test_claude_md.py", SIZE_TEST)
        self.put("tests/test_fixture.py", FIXTURE_ONLY)
        self.put("CLAUDE.md", "small\n")
        line, c = self.followup()
        self.assertNotIn("no docs test", line)
        self.assertIn(f"- [ ] P3: the repo's docs tests pass (check after every other change)\n  verify: {VERIFY}\n",
                      c["checklist"])
        self.assertIn(VERIFY, c["spec"])
        self.assertEqual(c["extra"]["docs_tests"], 1)
        self.assertEqual(c["sets"], ["verify_timeout=600"])
        argv = [sys.executable] + shlex.split(VERIFY)[1:]
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        run = lambda: subprocess.run(argv, cwd=self.repo, env=env, capture_output=True).returncode  # noqa: E731
        self.assertEqual(run(), 0)
        self.put("CLAUDE.md", "x" * 3000)                 # the 2 Dec case: the change breaks the limit
        self.assertNotEqual(run(), 0)

    def test_token_audit_followup_docs_tests_none_found_is_said(self):
        self.put("tests/test_fixture.py", FIXTURE_ONLY)
        line, c = self.followup()
        self.assertIn("no docs test found", line)
        self.assertNotIn("docs tests", c["checklist"])
        self.assertEqual((c["extra"]["docs_tests"], c["sets"]), (0, []))
        held = SimpleNamespace(id="t1", data={"token_audit": self.key, "repo": self.repo, "docs_tests": 0})
        (item,) = tokaudit_tick.followup_items([held], {"t1": tasks.HELD})
        self.assertIn("no docs test found for t1", item["attention"])
        held.data["docs_tests"] = 2
        (item,) = tokaudit_tick.followup_items([held], {"t1": tasks.HELD})
        self.assertNotIn("no docs test", item["attention"])

    def test_token_audit_followup_docs_tests_runner_and_touched_files(self):
        self.put("test/test_readme.py", "from pathlib import Path\nHERE = Path(__file__).parent\n"
                 "DOCS = HERE.parent / 'docs'\n\ndef test_a():\n    assert list(DOCS.glob('*.md'))\n"
                 "    assert (HERE.parent / 'README.md').exists()\n")
        self.put("tests/test_claude_md.py", SIZE_TEST)
        self.put("tests/test_bad name.py", SIZE_TEST)       # never put into a shell command
        found = tokaudit_docs.find(self.repo, ["README.md"])
        self.assertEqual(found["command"], "python3 -m pytest -q -p no:cacheprovider test/test_readme.py")
        self.assertEqual(tokaudit_docs.find(self.repo, ["docs/x.md"])["tests"], ["test/test_readme.py"])
        self.assertEqual(tokaudit_docs.find(self.repo, ["./CLAUDE.md"])["command"], VERIFY)
        self.put("conftest.py", "")                          # a pytest repo
        self.assertTrue(tokaudit_docs.find(self.repo, ["CLAUDE.md"])["command"].startswith("python3 -m pytest "))

    def test_token_audit_followup_docs_tests_only_committed_files(self):
        def git(*a):
            subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                           capture_output=True)
        self.put("tests/test_claude_md.py", SIZE_TEST)
        git("init", "-q")
        git("add", "tests/test_claude_md.py")
        git("commit", "-qm", "x")
        self.put("tests/test_untracked.py", SIZE_TEST)       # not in the follow-up's worktree
        self.assertEqual(tokaudit_docs.find(self.repo, ["CLAUDE.md"])["tests"], ["tests/test_claude_md.py"])


class TestSizeLimit(DocsBase):
    def test_token_audit_followup_size_limit_in_brief_and_spec(self):
        self.put("tests/test_claude_md.py", SIZE_TEST)
        said = "limit CLAUDE.md to 2048 bytes (`LIMIT` in tests/test_claude_md.py)"
        md = Path(self.repo) / "analysis.md"
        md.write_text("analysis\n")
        self.assertIn(said, tokaudit_worker.brief(self.repo, str(md), "/x/audit.md"))
        rep = tokaudit_worker.parse(AUDIT_MD.replace("File: CLAUDE.md", "File: notes.md"))
        spec, _ = tokaudit_worker.followup_docs(self.repo, rep["safe"])
        self.assertIn(said, spec)                            # even when no change names CLAUDE.md

    def test_token_audit_followup_size_limit_units_and_none(self):
        self.assertEqual(tokaudit_docs.find(self.repo, [])["limit"], "")
        self.put("tests/test_docs.py", SIZE_TEST.replace("LIMIT = 2 * 1024", "MAX_LINES: int = 200  # map")
                 .replace("LIMIT)", "MAX_LINES)"))
        self.assertIn("200 lines (`MAX_LINES`", tokaudit_docs.find(self.repo, [])["limit"])
        self.put("tests/test_docs.py", SIZE_TEST.replace("LIMIT = 2 * 1024", "LIMIT = 2 * 1024\nMAX_UNUSED = 5"))
        limit = tokaudit_docs.find(self.repo, [])["limit"]
        self.assertNotIn("MAX_UNUSED", limit)                # a constant nothing compares with is no limit
        self.put("tests/test_claude_md.py", SIZE_TEST.replace("2 * 1024", "12_288"))
        limit = tokaudit_docs.find(self.repo, [])["limit"]
        self.assertIn("12288 bytes", limit)
        self.assertNotIn("test_docs.py", limit)              # the test named for CLAUDE.md wins
        self.assertEqual(tokaudit_docs.find(str(Path(__file__).resolve().parents[3]), [])["limit"].count("12288"), 1)


if __name__ == "__main__":
    unittest.main()
