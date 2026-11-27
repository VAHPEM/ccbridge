# -*- coding: utf-8 -*-
"""`ccbridge refresh-graphs [--all]`: graph.json for runs that have none, built by beacon's graph command from a
COPY of the run's ledger (+ -wal / -shm) in a temp dir; the real ledger stays byte-identical with its mtime;
`dir` is rewritten to the real run dir; skip / fail per run with a summary; refused inside a worker. Temp dirs and
the fake beacon only, never ~/beacon-runs."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402

LEDGER = "ledger" + ".db"


class TestRefreshGraphs(Base):
    def setUp(self):
        super().setUp()
        self.runs = self.tmp / "runs"
        self.runs.mkdir()
        self.assertNotIn("beacon-runs", str(self.runs))

    def make_run(self, name, titles=("first", "second"), graph=None, side=False, raw=None):
        run = self.runs / name
        run.mkdir()
        doc = {"workdir": None, "questions": [], "events": [], "nodes": [], "config": {},
               "problems": [{"id": f"P{i}", "title": t, "status": "todo", "updated_ts": 1.0}
                            for i, t in enumerate(titles, 1)]}
        (run / LEDGER).write_text(raw if raw is not None else json.dumps(doc))
        old = 1_600_000_000
        os.utime(run / LEDGER, (old, old))
        if side:
            (run / (LEDGER + "-wal")).write_text("wal bytes")
            (run / (LEDGER + "-shm")).write_text("shm bytes")
        if graph is not None:
            (run / "graph.json").write_text(graph)
        return run

    def snapshot(self, run):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(run.iterdir())}

    def refresh(self, *more, check=False, extra_env=None):
        return self.cc("refresh-graphs", *more, check=check, extra_env=extra_env)

    def test_refresh_graphs_makes_graph_from_a_copy(self):
        run = self.make_run("old-run", side=True)
        before = self.snapshot(run)
        ls = self.tmp / "graph-ls.jsonl"
        p = self.refresh(extra_env={"FAKE_BEACON_GRAPH_LS": str(ls)})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("made 1, skipped 0, failed 0", p.stdout)
        g = json.loads((run / "graph.json").read_text())
        self.assertEqual(g["dir"], os.path.realpath(run))                       # rewritten from the temp dir
        self.assertEqual([n["title"] for n in g["nodes"]], ["first", "second"])
        after = self.snapshot(run)
        self.assertEqual(set(after) - set(before), {"graph.json"})              # nothing else added
        for name, (data, mtime) in before.items():                             # byte-identical, mtime unchanged
            self.assertEqual(after[name], (data, mtime), name)
        # beacon ran on a temp dir, never on the real run, with --no-open
        calls = [json.loads(ln) for ln in self.beacon_log.read_text().splitlines()]
        graph_calls = [c for c in calls if c[0] == "graph"]
        self.assertEqual(len(graph_calls), 1)
        tmp_run = graph_calls[0][graph_calls[0].index("--run") + 1]
        self.assertIn("--no-open", graph_calls[0])
        self.assertNotEqual(os.path.realpath(tmp_run), os.path.realpath(run))
        self.assertFalse(os.path.realpath(tmp_run).startswith(os.path.realpath(self.runs)))
        self.assertFalse(os.path.exists(tmp_run))                               # temp dir removed
        seen = json.loads(ls.read_text().splitlines()[0])
        for f in (LEDGER, LEDGER + "-wal", LEDGER + "-shm"):                    # the copies, side files included
            self.assertIn(f, seen)

    def test_refresh_graphs_skips_existing_and_all_rewrites(self):
        has = self.make_run("has-graph", graph='{"keep": true}')
        (self.runs / "not-a-run").mkdir()
        new = self.make_run("no-graph")
        p = self.refresh("-v")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("made 1, skipped 2, failed 0", p.stdout)
        self.assertIn("has graph.json", p.stdout)
        self.assertIn("no ledger", p.stdout)
        self.assertEqual(json.loads((has / "graph.json").read_text()), {"keep": True})
        self.assertTrue((new / "graph.json").exists())
        self.assertFalse((self.runs / "not-a-run" / "graph.json").exists())
        p = self.refresh("--all")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("made 2, skipped 1, failed 0", p.stdout)
        self.assertEqual(json.loads((has / "graph.json").read_text())["dir"], os.path.realpath(has))

    def test_refresh_graphs_failure_is_per_run(self):
        bad = self.make_run("a-broken", raw="not json at all")
        before = self.snapshot(bad)
        good = self.make_run("b-good")
        p = self.refresh()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("made 1, skipped 0, failed 1", p.stdout)
        self.assertIn("failed", p.stdout)
        self.assertIn("a-broken", p.stdout)
        self.assertEqual(self.snapshot(bad), before)                            # nothing written into it
        self.assertTrue((good / "graph.json").exists())                        # the next run still made

    def test_refresh_graphs_refused_inside_worker(self):
        run = self.make_run("old-run")
        for var in ("CLAUDECODE", "BEACON_WATCHDOG"):
            p = self.refresh(extra_env={var: "1"})
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("refused", p.stderr + p.stdout)
        self.assertFalse((run / "graph.json").exists())
        self.assertFalse(self.beacon_log.exists() and "graph" in self.beacon_log.read_text())

    def test_refresh_graphs_takes_no_task_lock(self):
        from ccbridge import orch_graphs
        src = Path(orch_graphs.__file__).read_text()
        self.assertNotIn("resources", src)
        self.assertNotIn("locked(", src)


if __name__ == "__main__":
    unittest.main()
