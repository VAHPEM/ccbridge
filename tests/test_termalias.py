# -*- coding: utf-8 -*-
"""The run board after `ccbridge repo rename` (`termalias`): runs, plans and goals recorded under the old path show under
the new name only, time-aware. Hermetic: a temporary CCBRIDGE_HOME; the renames are real (`termrename`)."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_webapi import WebBase  # noqa: E402

from ccbridge import orchestrator, termalias, termrename, termrepos, webterm  # noqa: E402


class AliasBase(WebBase):
    def setUp(self):
        super().setUp()
        self.work = Path(os.path.realpath(self.tmp)) / "w"
        self.work.mkdir()
        self.x = self.new()

    def new(self):
        return termrepos.create(str(self.work))["path"]

    def run_at(self, tid, repo, **d):
        """A finished task (a rename refuses open ones) created now."""
        return self.task(tid, **dict(dict(repo=repo, created_ts=time.time(), status="done"), **d))

    def rename(self, path, name):
        return termrepos.rename(path, name, detach=False)["path"]

    def board(self):
        """{project: {run ids}} of the runs, checked against the repo list."""
        doc, by = self.runs_json(), {}
        for r in doc["runs"]:
            by.setdefault(r["project"], set()).add(r["id"])
        self.assertEqual({r["project"]: r["runs"] for r in doc["repos"] if r["runs"]},    # registered repos: 0 runs
                         {p: len(ids) for p, ids in by.items()})
        return by

    def log(self, *lines):
        (self.home / "term" / "rename.log").write_text("\n".join(lines) + "\n")


class TestRenameBoardAlias(AliasBase):
    def test_rename_board_alias_list_links_and_plans(self):
        self.run_at("t-plan", self.x, mode="plan", finished="2099-01-01T00:00:00+0000", links={"P1": "t-a"})
        a = self.run_at("t-a", self.x)
        before = {p: p.read_bytes() for p in (self.home / "tasks").glob("*/task.json")}
        y = self.rename(self.x, "y")
        self.run_at("t-b", y)                              # its plan is inferred over the rename
        self.assertEqual(self.board(), {"y": {"t-plan", "t-a", "t-b"}})
        doc = self.runs_json()
        self.assertEqual(doc["repos"][0]["repo"], y)
        runs = {r["id"]: r for r in doc["runs"]}
        self.assertEqual({r["repo"] for r in runs.values()}, {y})
        self.assertEqual((runs["t-a"]["plan"], runs["t-b"]["inferred_plan"]), ("t-plan", "t-plan"))
        self.assertEqual((runs["t-a"]["graph"], runs["t-plan"]["graph"]), ("#/r/y/run/t-a", "#/r/y/plan/t-plan"))
        cfg = {"graph_port": 8765, "beacon_runs": str(self.runs)}
        self.assertTrue(orchestrator.board_url(cfg, SimpleNamespace(id="t-a", data=a)).endswith("#/r/y/run/t-a"))
        self.assertEqual([r["path"] for r in webterm.repos(str(self.runs))], [y])
        self.assertEqual({p: p.read_bytes() for p in before}, before)               # dossiers never rewritten

    def test_rename_board_alias_detached_helper(self):
        """The Terminal tab's way: the detached helper does the rename."""
        self.run_at("t-a", self.x)
        self.assertEqual(termrename.helper_main(0, self.x, "y", wait=0, grace=0), 0)
        self.assertEqual(self.board(), {"y": {"t-a"}})

    def test_rename_board_alias_other_spellings_and_nested(self):
        link = self.work / "link"
        os.symlink(self.x, link)
        self.run_at("t-link", str(link))
        self.run_at("t-slash", self.x + "/")
        self.run_at("t-sub", self.x + "/sub")
        self.run_at("t-prefix", self.x + "-other")          # not inside it
        y = self.rename(self.x, "y")
        got = {r["id"]: r["repo"] for r in self.runs_json()["runs"]}
        self.assertEqual(got, {"t-link": y, "t-slash": y, "t-sub": y + "/sub", "t-prefix": self.x + "-other"})

    def test_rename_board_alias_recorded_spelling(self):
        """A spelling `realpath` cannot derive (APFS ignores case) comes from the record's `aliases`."""
        upper = self.x.replace("new-repository", "New-Repository")
        if not os.path.exists(upper):
            self.skipTest("case-sensitive file system")
        self.run_at("t-a", upper)
        self.rename(self.x, "y")
        self.assertEqual(self.board(), {"y": {"t-a"}})

    def test_rename_board_alias_eureka(self):
        for kind, iid, name, more in (("goals", "G-1", "goal.json", {"title": "g", "state": "drafting"}),
                                      ("ideas", "I-1", "idea.json", {"text": "i", "state": "parked"})):
            d = self.home / "eureka" / kind / iid
            d.mkdir(parents=True)
            (d / name).write_text(json.dumps(dict(more, id=iid, repo=self.x, created=time.strftime("%Y-%m-%dT%H:%M:%S%z"))))
        self.rename(self.x, "y")
        doc = json.loads(self.req("/api/eureka.json")[2])
        self.assertEqual([r["project"] for r in doc["goals"] + doc["ideas"]], ["y", "y"])

    def test_rename_board_alias_failed_or_partial_maps_nothing(self):
        self.run_at("t-a", self.x)
        with mock.patch.object(termrename, "_set_sessions", side_effect=OSError("boom")):
            with self.assertRaises(ValueError):
                self.rename(self.x, "y")
            with mock.patch.object(termrename, "_undo_all", return_value=["stuck"]):
                with self.assertRaises(ValueError):
                    self.rename(self.x, "z")
        self.assertEqual(self.board(), {"new-repository": {"t-a"}})
        self.assertFalse(termalias.record_path().exists())

    def test_rename_board_alias_before_the_record(self):
        """Renames of older versions: rename.log's `ok` lines, until the record begins."""
        old = time.time() - 9000
        day = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(old))
        w = str(self.work)
        self.run_at("t-a", w + "/a b", created_ts=old - 60)
        self.run_at("t-k", w + "/k", created_ts=old - 60)
        self.run_at("t-f", w + "/f", created_ts=old - 60)
        self.run_at("t-later", w + "/k", created_ts=old + 60)
        self.log(f"{day} ok {w}/a b -> {w}/y", f"{day} ok {w}/k -> {w}/y (kept: {w}/q exists ({w}/p left as is))",
                 f"{day} FAILED {w}/f -> {w}/y: rename refused", f"{day} scheduled {w}/f -> {w}/y (detached helper pid 1)",
                 "Traceback ok /a -> /b", f"2026-99-99 00:00:00 ok {w}/f -> {w}/y")
        want = {"y": {"t-a", "t-k"}, "f": {"t-f"}, "k": {"t-later"}}
        self.assertEqual(self.board(), want)
        self.rename(self.x, "z")                            # the record begins: the older lines still count
        self.assertEqual(self.board(), want)
        self.assertEqual(len(termalias.renames()), 3)       # and the new rename's own log line does not count twice

    def test_rename_board_alias_log_same_path_twice(self):
        """The log alone, one path renamed twice (a new repo took it in between): its runs split by time."""
        t1, t2, w = time.time() - 9000, time.time() - 5000, str(self.work)
        d1, d2 = (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) for t in (t1, t2))
        self.run_at("t-1", w + "/n", created_ts=t1 - 60)
        self.run_at("t-2", w + "/n", created_ts=t1 + 60)
        self.run_at("t-3", w + "/n", created_ts=t2 + 60)
        self.log(f"{d1} ok {w}/n -> {w}/first", f"{d2} ok {w}/n -> {w}/second (kept: {w}/o/second-pane1.md exists ({w}/o/")
        self.assertEqual(self.board(), {"first": {"t-1"}, "second": {"t-2"}, "n": {"t-3"}})

    def test_rename_board_alias_broken_record(self):
        self.run_at("t-a", self.x)
        self.assertEqual(termalias.current("/x/\ud800", 1.0, [(("/a",), "/b", 2.0, 0.0)]), "/x/\ud800")
        p = termalias.record_path()
        for text in ("{", "[]", '{"renames": 3}', '{"renames": [1, {"old": 5, "new": "/a", "ts": 1}, {"old": "/a"}]}'):
            p.write_text(text)
            self.assertIn("t-a", self.board()["new-repository"], text)
        p.write_text("{")
        self.rename(self.x, "y")                            # kept aside, a new record begins
        self.assertEqual(self.board()["y"], {"t-a"})
        self.assertEqual([q.read_text() for q in p.parent.glob("renames.json.bad-*")], ["{"])
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)

    def test_rename_board_alias_unwritable_record_never_fails_the_rename(self):
        from ccbridge import ptyhost
        real = ptyhost.write_json

        def write(path, doc):
            if path.endswith("renames.json"):
                raise OSError("disk full")
            return real(path, doc)
        with mock.patch.object(ptyhost, "write_json", write):
            out = termrepos.rename(self.x, "y", detach=False)
        self.assertTrue(os.path.isdir(out["path"]))
        self.assertIn("rename not recorded", "; ".join(out["kept"]))


class TestRenameBoardReuse(AliasBase):
    def test_rename_board_reuse_same_path_again(self):
        self.run_at("t-1", self.x)
        self.rename(self.x, "y")
        self.assertEqual(self.new(), self.x)                # `repo new` takes the free name again
        self.run_at("t-2", self.x)
        self.assertEqual(self.board(), {"y": {"t-1"}, "new-repository": {"t-2"}})
        self.rename(self.x, "z")
        self.assertEqual(self.new(), self.x)
        self.run_at("t-3", self.x)
        self.assertEqual(self.board(), {"y": {"t-1"}, "z": {"t-2"}, "new-repository": {"t-3"}})

    def test_rename_board_reuse_chain(self):
        self.run_at("t-x", self.x)
        y = self.rename(self.x, "y")
        self.run_at("t-y", y)
        z = self.rename(y, "z")
        self.run_at("t-z", z)
        self.assertEqual(self.board(), {"z": {"t-x", "t-y", "t-z"}})
        os.mkdir(y)                                         # another repo at the middle name
        self.run_at("t-y2", y)
        self.assertEqual(self.board(), {"z": {"t-x", "t-y", "t-z"}, "y": {"t-y2"}})

    def test_rename_board_reuse_rename_back(self):
        self.run_at("t-x", self.x)
        y = self.rename(self.x, "y")
        self.run_at("t-y", y)
        self.assertEqual(self.rename(y, "new-repository"), self.x)
        self.run_at("t-x2", self.x)
        self.assertEqual(self.board(), {"new-repository": {"t-x", "t-y", "t-x2"}})
        self.rename(self.x, "y")
        self.assertEqual(self.board(), {"y": {"t-x", "t-y", "t-x2"}})

    def test_rename_board_reuse_unknown_time_stays(self):
        self.run_at("t-x", self.x, created_ts=None)
        self.rename(self.x, "y")
        self.assertEqual(self.board(), {"new-repository": {"t-x"}})


if __name__ == "__main__":
    unittest.main()
