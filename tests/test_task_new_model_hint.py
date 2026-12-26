"""`task new` without --model prints one model hint line; not with --model, nor for a --req task."""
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
from ccbridge import cli_parser, cli_tasks  # noqa: E402


class ModelHint(unittest.TestCase):
    def run_new(self, *extra):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": tmp}):
            for name in ("spec", "ck"):
                (Path(tmp) / name).write_text("x")
            ns = cli_parser.build_parser().parse_args(
                ["task", "new", "--repo", ".", "--spec", f"{tmp}/spec", "--checklist", f"{tmp}/ck", *extra])
            out = io.StringIO()
            with mock.patch("ccbridge.orchestrator.create_task", return_value=(mock.Mock(id="t", dir="d"), [])), \
                    mock.patch("ccbridge.orchestrator.board_open", return_value="u"), \
                    mock.patch("ccbridge.orchestrator.verify_lint", return_value=[]), \
                    contextlib.redirect_stdout(out):
                cli_tasks.cmd_task_new(ns)
            return out.getvalue()

    def test_hint_once_without_model(self):
        out = self.run_new()
        self.assertEqual(out.count(cli_tasks.MODEL_HINT), 1)
        self.assertIn("--model sonnet", cli_tasks.MODEL_HINT)

    def test_no_hint_with_model(self):
        self.assertNotIn("model:", self.run_new("--model", "sonnet"))

    def test_no_hint_for_req_task(self):
        self.assertNotIn(cli_tasks.MODEL_HINT, self.run_new("--req", "REQ-1"))


if __name__ == "__main__":
    unittest.main()
