# -*- coding: utf-8 -*-
"""runs.json `repos[]` rows carry `listable` / `unlisted` / `term_key` (the Terminal tab's rule), no row hidden."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ccbridge import termguard, webruns, webterm  # noqa: E402


class TestRunsRepoFields(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rrf", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = Path(self.tmp) / "h"
        self.tasks = self.home / "tasks"
        self.tasks.mkdir(parents=True)
        self.runs = Path(self.tmp) / "runs"
        self.runs.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home), "HOME": self.tmp})
        p.start()
        self.addCleanup(p.stop)
        self.n = 0

    def task(self, tid, repo, tokens=None):
        self.n += 1
        d = self.tasks / tid
        d.mkdir()
        (d / "task.json").write_text(json.dumps({"id": tid, "title": tid, "status": "done", "jobs": [],
                                                 "repo": repo, "created_ts": 1_700_000_000 + self.n}))

    def rows(self):
        doc = webruns.runs_doc(str(self.runs))
        return {r["repo"]: r for r in doc["repos"]}, doc

    def test_repo_fields_each_kind(self):
        real = Path(self.tmp) / "real"
        real.mkdir()
        gone = str(Path(self.tmp) / "gone")
        for i, r in enumerate([str(real), gone, self.tmp, os.sep]):
            self.task(f"t-{i}", r)
        rows, _ = self.rows()
        self.assertEqual(len(rows), 4)                           # no row hidden
        r = rows[str(real)]
        self.assertTrue(r["listable"])
        self.assertEqual(r["term_key"], webterm.repo_key(str(real)))
        self.assertNotIn("unlisted", r)
        self.assertEqual((rows[gone]["listable"], rows[gone]["unlisted"]), (False, "missing"))
        self.assertNotIn("term_key", rows[gone])
        self.assertEqual((rows[self.tmp]["listable"], rows[self.tmp]["unlisted"]), (False, "home"))   # HOME
        self.assertEqual((rows[os.sep]["listable"], rows[os.sep]["unlisted"]), (False, "home"))
        self.assertNotIn("term_key", rows[os.sep])

    def test_repo_fields_match_webterm_rule_and_totals_unchanged(self):
        real = Path(self.tmp) / "real"
        real.mkdir()
        self.task("t-1", str(real))
        _, doc = self.rows()
        before = json.dumps(doc["usage"], sort_keys=True) if "usage" in doc else None
        with mock.patch.object(termguard, "listable", return_value=False):
            _, doc2 = self.rows()
        self.assertEqual(json.dumps(doc2["usage"], sort_keys=True) if "usage" in doc2 else None, before)
        self.assertEqual(len(doc2["repos"]), 1)
        self.assertEqual(webterm.repo_key(str(real)), termguard.repo_key(str(real)))
        self.assertEqual([r["path"] for r in webterm.repos(str(self.runs))], [str(real)])

    def test_repo_fields_one_stat_no_subprocess(self):
        real = Path(self.tmp) / "real"
        real.mkdir()
        for i in range(5):
            self.task(f"t-{i}", str(real))
        calls = []
        orig = termguard.listable
        with mock.patch.object(termguard, "listable", lambda p: calls.append(p) or orig(p)), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("subprocess")):
            self.rows()
        self.assertEqual(calls, [str(real)])

    def test_repo_fields_cost_one_os_stat_per_project(self):
        """F4: listable + repo_key of a listable project: one os.stat; and a home / missing row too. The two files
        that say which repository it is (`repoid.table`: config.json, repos.json) are looked at once more each."""
        real = Path(self.tmp) / "real"
        real.mkdir()
        gone = str(Path(self.tmp) / "gone")
        for path in (str(real), gone, self.tmp):
            termguard.listable(path)                              # warm the home identities once per build
            n = []
            orig = os.stat
            with mock.patch("os.stat", lambda *a, **k: n.append(a) or orig(*a, **k)):
                ok = termguard.listable(path)
                termguard.repo_key(path) if ok else termguard.unlisted_why(path, ok)
            ours = [a for a in n if os.path.basename(str(a[0])) in ("config.json", "repos.json")]
            self.assertLessEqual(len(n) - len(ours), 1, (path, n))
            self.assertLessEqual(len(ours), 2, (path, n))
        self.assertEqual(termguard.repo_key(str(real)), webterm.repo_key(str(real)))
        self.assertFalse(termguard.listable(self.tmp))           # the fake home: still "home"
        self.assertEqual(termguard.unlisted_why(self.tmp, False), "home")


if __name__ == "__main__":
    unittest.main()
