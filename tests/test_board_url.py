"""The run board's links (`orch_base.board_url`, `webruns.board_route`): `#/r/<project>/plan/<id>` for a plan,
`#/r/<project>/run/<id>` for a task, project and id exactly as runs.json names the run; `write_graph` runs
`beacon graph --run RUN --no-open` and answers the board link (what `task.json`'s `graph_url` keeps)."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_webapi import WebBase  # noqa: E402

from ccbridge import ledgerio, orch_base, orchestrator  # noqa: E402

FAKE_BEACON = ROOT / "tests" / "fake_beacon"


class BoardUrlBase(WebBase):
    def setUp(self):
        super().setUp()
        self.cfg = {"graph_port": 8765, "beacon_runs": str(self.runs), "beacon_home": str(FAKE_BEACON),
                    "beacon_python": sys.executable}

    def url(self, tid, d):
        return orchestrator.board_url(self.cfg, SimpleNamespace(id=tid, data=d))

    def listed(self):
        return {r["id"]: r for r in self.runs_json()["runs"]}


class TestBoardUrl(BoardUrlBase):
    def test_board_url_plan_and_task(self):
        p = self.task("t-plan", mode="plan", status="active", repo="/work/proj")
        t = self.task("t-a", status="queued", repo="/work/proj")
        self.assertEqual(self.url("t-plan", p), "http://127.0.0.1:8765/#/r/proj/plan/t-plan")
        self.assertEqual(self.url("t-a", t), "http://127.0.0.1:8765/#/r/proj/run/t-a")

    def test_board_url_review_is_a_run(self):
        d = self.task("t-r", title="Independent review of x", repo="/work/proj")
        self.assertEqual(self.url("t-r", d), "http://127.0.0.1:8765/#/r/proj/run/t-r")

    def test_board_url_by_task_id(self):
        self.task("t-a", repo="/work/proj")
        self.assertEqual(orchestrator.board_url(self.cfg, "t-a"), "http://127.0.0.1:8765/#/r/proj/run/t-a")

    def test_board_url_project_naming_matches_runs_json(self):
        """project: basename of repo (a trailing slash dropped), "other" without one, URL-quoted; id: the run's
        directory under beacon_runs, else the task id: the same names runs.json gives."""
        cases = {"t-a": dict(repo="/work/proj/"), "t-b": dict(repo=""), "t-c": dict(repo="/work/my proj#1"),
                 "t-d": dict(repo="/work/proj", beacon_run=str(self.runs / "adopted-run")),
                 "t-e": dict(repo="/work/proj", beacon_run=str(self.tmp / "elsewhere" / "run1"))}
        ds = {tid: self.task(tid, **kw) for tid, kw in cases.items()}
        (self.runs / "adopted-run").mkdir()
        listed = self.listed()
        want = {"t-a": "proj/run/t-a", "t-b": "other/run/t-b", "t-c": "my%20proj%231/run/t-c",
                "t-d": "proj/run/adopted-run", "t-e": "proj/run/t-e"}
        for tid, d in ds.items():
            url = self.url(tid, d)
            self.assertEqual(url, "http://127.0.0.1:8765/#/r/" + want[tid], tid)
            rid = url.rsplit("/", 1)[1]
            run = listed[rid]
            from urllib.parse import quote
            self.assertEqual(url.split("#", 1)[1], f"/r/{quote(run['project'], safe='')}/run/{run['id']}", tid)
            self.assertEqual(run["graph"], "#" + url.split("#", 1)[1], tid)     # runs.json's own link agrees

    def test_board_url_port_from_config(self):
        d = self.task("t-a", repo="/work/proj")
        self.cfg["graph_port"] = "9123"
        self.assertTrue(self.url("t-a", d).startswith("http://127.0.0.1:9123/#/r/"))


class TestBoardUrlGraphStep(BoardUrlBase):
    def init_run(self, run):
        ck = self.tmp / "ck.md"
        ck.write_text("- [ ] P1 first\n")
        subprocess.run([sys.executable, "-m", "beacon", "init", str(run), "--checklist", str(ck), "--workdir",
                        str(self.tmp), "--title", "x"], env=dict(os.environ, PYTHONPATH=str(FAKE_BEACON)),
                       check=True, capture_output=True)

    def test_board_url_write_graph_runs_beacon_graph_no_open(self):
        d = self.task("t-a", repo="/work/proj")
        os.rmdir(self.runs / "t-a")
        self.init_run(self.runs / "t-a")
        log = self.tmp / "beacon.log"
        with mock.patch.object(ledgerio, "ensure_server", return_value=("u", "started")) as ens, \
                mock.patch.dict(os.environ, {"FAKE_BEACON_LOG": str(log)}):
            url = orch_base.write_graph(self.cfg, SimpleNamespace(id="t-a", data=d))
        self.assertEqual(url, "http://127.0.0.1:8765/#/r/proj/run/t-a")
        ens.assert_called_once()
        self.assertIn(["graph", "--run", str(self.runs / "t-a"), "--no-open"],
                      [json.loads(x) for x in log.read_text().splitlines()])
        self.assertTrue((self.runs / "t-a" / "graph.json").is_file())
        self.assertFalse((self.runs / "t-a" / "graph.html").exists())

    def test_board_url_write_graph_without_run_is_none(self):
        d = self.task("t-a", repo="/work/proj")                       # a run dir without a ledger
        d2 = dict(d, beacon_run=str(self.tmp / "missing"))
        with mock.patch.object(ledgerio, "ensure_server") as ens:
            self.assertIsNone(orch_base.write_graph(self.cfg, SimpleNamespace(id="t-a", data=d)))
            self.assertIsNone(orch_base.write_graph(self.cfg, SimpleNamespace(id="t-a", data=d2)))
            self.assertIsNone(orch_base.write_graph(self.cfg, SimpleNamespace(id="t-a", data=dict(d, beacon_run=""))))
        ens.assert_not_called()


if __name__ == "__main__":
    unittest.main()
