"""`task new` says the model and the reason it stored; without them it is refused, also for a --req task (`model_table`)."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import cli_parser, cli_tasks, orch_base  # noqa: E402


class ModelHint(unittest.TestCase):
    def run_new(self, *extra):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": tmp}):
            for name in ("spec", "ck"):
                (Path(tmp) / name).write_text("x")
            ns = cli_parser.build_parser().parse_args(
                ["task", "new", "--kind", "build", "--repo", ".", "--spec", f"{tmp}/spec", "--checklist", f"{tmp}/ck", *extra])
            out = io.StringIO()
            with mock.patch("ccbridge.orchestrator.create_task", side_effect=lambda *a, **kw: (mock.Mock(id="t", dir="d", data=kw), [])), \
                    mock.patch("ccbridge.orchestrator.board_open", return_value="u"), \
                    mock.patch("ccbridge.orchestrator.verify_lint", return_value=[]), \
                    contextlib.redirect_stdout(out):
                cli_tasks.cmd_task_new(ns)
            return out.getvalue()

    def test_model_and_reason_are_said_once(self):
        out = self.run_new("--model", "sonnet", "--model-why", "docs of one command")
        self.assertEqual(out.count("model sonnet (docs of one command)"), 1, out)

    def test_refused_without_them_also_for_a_req_task(self):
        for more in ((), ("--req", "REQ-1"), ("--model", "sonnet")):
            with self.assertRaisesRegex(orch_base.OrchestratorError, "--model-why (is|are) missing"):
                self.run_new(*more)


if __name__ == "__main__":
    unittest.main()
