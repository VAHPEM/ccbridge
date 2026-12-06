# -*- coding: utf-8 -*-
"""The Terminal tab's repo list (`webterm.repos`) never has a row for `/`, the home folder or a parent of it, even when
a task's `repo` / `workdir` or a registry row points there (by identity: another letter case too); nothing else
leaves the list. Hermetic: tests/test_termrepos.py's temporary HOME."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import termguard, termrepos, webterm  # noqa: E402
from test_termrepos import Base  # noqa: E402


class TestTermReposHome(Base):
    def setUp(self):
        super().setUp()
        self.runs = self.t / "runs"
        self.runs.mkdir()
        self.n = 0

    def repo(self, name):
        (self.work / name).mkdir()
        return str(self.work / name)

    def task(self, tid, repo, **kw):
        self.n += 1
        d = self.home / "tasks" / tid
        d.mkdir(parents=True, exist_ok=True)
        (d / "task.json").write_text(json.dumps(dict(
            {"id": tid, "title": tid, "status": "done", "jobs": [], "repo": repo,
             "created_ts": 1_700_000_000 + self.n}, **kw)))

    def paths(self):
        return [r["path"] for r in webterm.repos(str(self.runs))]

    def test_term_repos_home_and_parents_never_listed(self):
        home = str(self.t)                                     # the temporary HOME
        a = self.repo("a")
        self.task("t-home", home)
        self.task("t-root", "/")
        self.task("t-parent", os.path.dirname(home))
        self.task("t-wd", "", workdir=home)
        self.task("t-a", a)
        termrepos._write_registry([{"name": os.path.basename(home), "path": home},
                                   {"name": "root", "path": "/"}])
        inner = termrepos.create(str(self.work))["path"]       # inside the home folder: listed
        got = self.paths()
        self.assertIn(a, got)
        self.assertIn(inner, got)
        for p in got:
            self.assertNotIn(os.path.realpath(p),
                             (os.path.realpath(home), "/", os.path.realpath(os.path.dirname(home))))
            self.assertFalse(termguard.never_listed(p), p)

    def test_term_repos_home_other_case_never_listed(self):
        home = str(self.t)
        up = home.upper()
        if not os.path.isdir(up) or up == home:
            self.skipTest("case-sensitive file system")
        self.task("t-up", up)
        self.assertEqual(self.paths(), [])

    def test_term_repos_never_listed_helper(self):
        home = str(self.t)
        self.assertTrue(termguard.never_listed("/"))
        self.assertTrue(termguard.never_listed(home))
        self.assertTrue(termguard.never_listed(home + "/"))
        self.assertTrue(termguard.never_listed(os.path.dirname(home)))
        self.assertFalse(termguard.never_listed(self.repo("b")))
        self.assertFalse(termguard.never_listed(str(self.home)))          # ccbridge's home: a folder inside ~
        self.assertFalse(termguard.never_listed(""))
        self.assertFalse(termguard.never_listed(None))
