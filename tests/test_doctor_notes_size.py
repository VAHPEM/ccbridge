"""`doctor` row "repo notes": warn for a notes file over termlaunch.OVERRIDE_MAX, ok otherwise, never crash."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import cli_admin, termlaunch  # noqa: E402


class NotesRow(unittest.TestCase):
    def rows(self, files):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": tmp}):
            if files is not None:
                d = Path(tmp) / "term" / "overrides"
                d.mkdir(parents=True)
                for name, text in files.items():
                    (d / name).write_text(text)
            got = []
            cli_admin.notes_rows(lambda *a: got.append(a))
            return got

    def test_over_cap_warns_without_text(self):
        got = self.rows({"big.md": "SECRET" * 4000, "small.md": "x"})
        self.assertEqual([g[0] for g in got], ["WARN"])
        self.assertIn("big.md", got[0][2])
        self.assertIn(str(termlaunch.OVERRIDE_MAX), got[0][2])
        self.assertIn("trim it", got[0][2])
        self.assertNotIn("SECRET", got[0][2])

    def test_at_cap_and_missing_folder_ok(self):
        self.assertEqual(self.rows({"a.md": "x" * termlaunch.OVERRIDE_MAX})[0][0], "OK")
        self.assertEqual(self.rows(None)[0][0], "OK")

    def test_unreadable_file_says_could_not_read(self):
        with mock.patch.object(Path, "read_text", side_effect=PermissionError):
            got = self.rows({"a.md": "x"})
        self.assertEqual(got[0][0], "WARN")
        self.assertIn("could not read", got[0][2])


if __name__ == "__main__":
    unittest.main()
