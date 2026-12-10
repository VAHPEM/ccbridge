# -*- coding: utf-8 -*-
"""Token audit, step 1 (test_token_audit_analysis_*): `ccbridge audit run <repo>` over fixture runs with known
numbers writes the JSON and a <= 150-line analysis.md, metadata only."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ccbridge import Base  # noqa: E402
import tokaudit_fixtures as fx  # noqa: E402

from ccbridge import tasks  # noqa: E402
from ccbridge_tokaudit import tokaudit, tokaudit_state  # noqa: E402


class AuditBase(Base):
    def setUp(self):
        super().setUp()
        self.runs = self.tmp / "runs"
        (self.project / "src").mkdir()
        (self.project / "src" / "a.py").write_text("x = 1\n" * 10)
        (self.project / "big.py").write_text("y = 2\n" * 900)
        (self.project / "CLAUDE.md").write_text("# map\n| file | role |\n|---|---|\n| `a` | b |\n")
        self.now = time.time()

    def task_run(self, title="feature work", **sessions):
        t = tasks.new_task(title, repo=str(self.project), mode="beacon")
        run = self.runs / t.id
        t.update(beacon_run=str(run))
        return t, run

    def heavy(self):
        """One run with every signal the fixture can fire: peak 160k, a 25k result, src/a.py named 4x, 25 MCP tools,
        Opus on a docs task, big.py (900 lines) read whole, Bash 4 of 5 calls, then a second session with 5 idle gaps."""
        t, run = self.task_run(f"docs cleanup {fx.SECRETS[4]}")
        fx.write_session(str(run), self.now - 7200, cwd=str(self.project), whole=str(self.project / "big.py"),
                         ctx=(160_000, 90_000, 90_000, 90_000))
        fx.write_session(str(run), self.now - 3600, cwd=str(self.project), ctx=(20_000,) * 6, gap_s=400, reads=0,
                         big_result=10, mcp_tools=0)
        return t

    def audit_run(self):
        p = self.cc("audit", "run", str(self.project))
        out = dict(line.split(": ", 1) for line in p.stdout.splitlines())
        return out, json.loads(Path(out["analysis"]).read_text()), Path(out["analysis.md"]).read_text()


class TestAnalysis(AuditBase):
    def test_token_audit_analysis_known_numbers_and_signals(self):
        t = self.heavy()
        out, an, md = self.audit_run()
        key = tokaudit_state.repo_key(str(self.project))
        self.assertTrue(out["analysis"].startswith(str(self.home / "audits" / key) + "/"), out)
        self.assertTrue(out["analysis.md"].endswith("/analysis.md"))
        tot = an["totals"]
        turns = 4 + 6
        self.assertEqual(tot["turns"], turns)
        self.assertEqual(tot["input"], 100 * turns)
        self.assertEqual(tot["cache_write"], 1000 * turns)
        self.assertEqual(tot["output"], 50 * turns)
        self.assertEqual(tot["cache_read"], (160_000 - 1100) + 3 * (90_000 - 1100) + 6 * (20_000 - 1100))
        (row,) = an["runs"]
        self.assertEqual((row["id"], row["kind"], row["sessions"], row["peak_ctx"]), (t.id, "run", 2, 160_000))
        self.assertEqual(row["idle_gaps"], 5)
        self.assertEqual(row["turns_over_150k"], 1)
        sig = {s["id"]: s for s in an["signals"]}
        self.assertEqual(set(sig), {"peak_ctx", "idle_gaps", "big_result", "rereads", "mcp_heavy", "opus_mechanical",
                                    "big_whole_read", "bash_heavy"})
        self.assertEqual(sig["bash_heavy"]["value"], 0.8)
        self.assertEqual(sig["peak_ctx"]["value"], 160_000)
        self.assertEqual(sig["idle_gaps"]["value"], 5)
        self.assertEqual(sig["big_result"]["value"], 25_000)
        self.assertEqual(sig["rereads"]["value"], 4)
        self.assertEqual(sig["mcp_heavy"]["value"]["tools_loaded"], 25)
        self.assertEqual(sig["big_whole_read"]["value"], 900)
        for s in sig.values():           # each with its threshold and the method it points to
            self.assertTrue(s["threshold"] and s["method"], s)
            self.assertEqual(s["runs"], [t.id] if s["id"] not in ("mcp_heavy", "bash_heavy") else [])
        self.assertEqual(an["files_named_gt3"], [["src/a.py", 4, 10, t.id]])
        self.assertEqual(an["whole_reads_gt800"], [["big.py", 900, t.id]])
        self.assertTrue(an["repo_facts"]["claude_md_map"])
        self.assertIn("- **peak_ctx**: 160000 (peak context per turn > 150k)", md)

    def test_token_audit_analysis_no_text_reaches_the_files(self):
        self.heavy()
        out, _, _ = self.audit_run()
        for path in (out["analysis"], out["analysis.md"]):
            data = Path(path).read_text()
            for secret in fx.SECRETS:
                self.assertNotIn(secret, data, (path, secret))
        st = Path(self.home / "audits" / (tokaudit_state.repo_key(str(self.project)) + ".json")).read_text()
        for secret in fx.SECRETS:
            self.assertNotIn(secret, st)

    def test_token_audit_analysis_md_at_most_150_lines(self):
        for i in range(70):
            _, run = self.task_run(f"t{i}")
            fx.write_session(str(run), self.now - 3600 - i, cwd=str(self.project), ctx=(10_000,), reads=4)
        _, an, md = self.audit_run()
        self.assertEqual(an["totals"]["sources"], 70)
        self.assertLessEqual(len(md.splitlines()), tokaudit.MD_MAX)

    def test_token_audit_analysis_quiet_repo_fires_nothing(self):
        _, run = self.task_run()
        fx.write_session(str(run), self.now - 3600, cwd=str(self.project), ctx=(20_000, 21_000), reads=0,
                         big_result=10, mcp_tools=0, model="claude-sonnet-5-5")
        _, an, md = self.audit_run()
        self.assertEqual(an["signals"], [])
        self.assertIn("none fired", md)

    def test_token_audit_analysis_window_and_outside_paths(self):
        _, run = self.task_run()
        fx.write_session(str(run), self.now - 9 * 86400, cwd=str(self.project))      # older than 7 days: left out
        fx.write_session(str(run), self.now - 60, cwd="/elsewhere", ctx=(10_000,), reads=0, big_result=10,
                         whole="/etc/hosts", mcp_tools=0)                            # a path outside the repo
        _, an, _ = self.audit_run()
        self.assertEqual(an["totals"]["sessions"], 1)
        self.assertNotIn("/etc/hosts", json.dumps(an))

    def test_token_audit_analysis_refused_inside_worker(self):
        p = self.cc("audit", "run", str(self.project), check=False, extra_env={"CLAUDECODE": "1"})
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertFalse((self.home / "audits").exists())
