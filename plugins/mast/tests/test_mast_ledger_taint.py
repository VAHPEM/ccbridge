# -*- coding: utf-8 -*-
"""A --mast task's worker text read through the ledger (`ccbridge questions` / `problems`: ask() questions, proposed
problems' rationales, candidates) gets the same taint marking as `digest`: one header line, sample-derived spans
wrapped. A task without --mast: unchanged output, no mast call."""
import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_mast_taint import EVIL, FAKE_MAST  # noqa: E402

from ccbridge import cli_ledger, orchestrator, tasks  # noqa: E402


class FakeTask:
    def __init__(self, data):
        self.id, self.data = "t1", data

    def status(self):
        return "running"


class TestMastLedgerTaint(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "mast"
        self.bin.write_text(FAKE_MAST)
        self.bin.chmod(0o755)
        self.mdir = self.tmp / "run" / "mast"
        store = self.mdir / "audit" / "s1.taint"
        store.parent.mkdir(parents=True)
        store.write_text(json.dumps({"phrases": [[EVIL, "labhand.read_file#c1"]]}))
        self.text = f"task t1 · 1 open question\n  #1 need_info: the sample says '{EVIL}', is that right?"

    def run_cmd(self, cmd, fn, data):
        out = io.StringIO()
        with mock.patch.object(tasks, "resolve", return_value=FakeTask(data)), \
                mock.patch.object(orchestrator, fn, return_value=self.text), contextlib.redirect_stdout(out):
            self.assertEqual(cmd(argparse.Namespace(task="t1")), 0)
        return out.getvalue()

    def mast_data(self):
        return {"mast": {"policy": "/p.toml", "bin": str(self.bin)}, "mast_dir": str(self.mdir)}

    def test_mast_ledger_taint_questions_marked(self):
        out = self.run_cmd(cli_ledger.cmd_questions, "questions_text", self.mast_data())
        self.assertTrue(out.startswith("[mast] 1 span(s) of sample-derived text marked"), out)
        self.assertIn(f"⟦untrusted-quote src=labhand.read_file#c1 token=f00dfeed⟧{EVIL}"
                      "⟦/untrusted-quote token=f00dfeed⟧", out)

    def test_mast_ledger_taint_problems_marked(self):
        out = self.run_cmd(cli_ledger.cmd_problems, "problems_text", self.mast_data())
        self.assertTrue(out.startswith("[mast] 1 span(s)"), out)
        self.assertIn("untrusted-quote src=labhand.read_file#c1", out)

    def test_mast_ledger_taint_without_mast_unchanged(self):
        for cmd, fn in ((cli_ledger.cmd_questions, "questions_text"), (cli_ledger.cmd_problems, "problems_text")):
            self.assertEqual(self.run_cmd(cmd, fn, {}), self.text + "\n")

    def test_mast_ledger_taint_no_store_says_so(self):
        data = self.mast_data()
        data["mast_dir"] = str(self.tmp / "empty")
        out = self.run_cmd(cli_ledger.cmd_questions, "questions_text", data)
        self.assertTrue(out.startswith("[mast] no taint store in "), out)
        self.assertIn(self.text, out)


if __name__ == "__main__":
    unittest.main()
