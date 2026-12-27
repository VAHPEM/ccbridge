# -*- coding: utf-8 -*-
"""`tests/tools/filemap_split.py` (the move of the file map's table to docs/map/<area>.md) on small temp repos, and what
`tests/premerge.py` says to a branch that still writes into the old table."""
import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import filemap_split as fm  # noqa: E402
import test_premerge as pm  # noqa: E402

LONG = "one `a; (b. C` two. Three " + "word " * 60 + "- not a list mark; `x\\|y` and | a bare pipe; " + "z" * 230
ROWS = (("`ccbridge/jobs.py`", LONG), ("`ccbridge/store.py` / `store_kv.py`", "the store"),
        ("`ccbridge/web/x.js`", "a page"))
FREE = "**Group modules.** Free text."


def arch(rows, free=FREE):
    table = "".join(f"| {n} | {t} |\n" for n, t in rows)
    return f"# a\n\n## File map (full)\n| file | role |\n|---|---|\n{table}\n{free}\n\n## Next\nmore\n"


class Split(unittest.TestCase):
    def setUp(self):
        pm.Premerge.setUp(self)
        self.write({"docs/ARCHITECTURE.md": arch(ROWS), "CLAUDE.md": "# rules\n"}, commit=True)
        pm.git("branch", "-f", "main", "work", cwd=self.repo)

    write = pm.Premerge.write
    shortlist = pm.Premerge.shortlist
    run_it = pm.Premerge.run_it

    def tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = fm.main(list(args), root=str(self.repo))
        return code, out.getvalue()

    def text(self, rel):
        return (self.repo / rel).read_text()

    def commit(self):
        pm.git("add", "-A", cwd=self.repo)
        pm.git("commit", "-q", "-m", "x", cwd=self.repo)

    def moved_main(self):
        """main has moved the map; `work` is left where the table still is."""
        pm.git("checkout", "-q", "main", cwd=self.repo)
        self.assertEqual(self.tool()[0], 0)
        self.commit()
        pm.git("checkout", "-q", "work", cwd=self.repo)

    def test_filemap_split_moves_every_word_and_keeps_the_free_text(self):
        code, out = self.tool()
        self.assertEqual(code, 0, out)
        jobs = self.text("docs/map/jobs.md")
        self.assertIn("# jobs\n\n", jobs)
        self.assertIn("## `ccbridge/jobs.py`\n\n- one `a; (b. C` two.\n- Three word", jobs)
        self.assertIn("`x|y` and | a bare pipe;", jobs)
        self.assertIn("- " + "z" * 230, jobs.split("\n"))
        for line in jobs.split("\n"):
            self.assertTrue(len(line) <= 200 or len(line[2:].split()) == 1, line)
            self.assertFalse(line.startswith("  - "), line)
        self.assertIn("## `ccbridge/store.py` / `store_kv.py`\n\nthe store\n", self.text("docs/map/store.md"))
        now = self.text("docs/ARCHITECTURE.md")
        self.assertEqual(now, f"# a\n\n## File map (full)\n{fm.STUB[0]}\n{fm.STUB[1]}\n\n{FREE}\n\n## Next\nmore\n")
        self.assertEqual(self.tool("--check", "HEAD")[0], 0)

    def test_filemap_check_finds_a_lost_word(self):
        self.tool()
        p = self.repo / "docs/map/store.md"
        p.write_text(p.read_text().replace("the store", "store"))       # one word lost
        code, out = self.tool("--check", "HEAD")
        self.assertEqual(code, 1, out)
        self.assertIn("word 1 differs", out)
        self.assertIn("table: the store", out)
        p.unlink()
        self.assertIn("no heading", self.tool("--check", "HEAD")[1])

    def test_filemap_row_without_area_stops_the_script(self):
        self.write({"docs/ARCHITECTURE.md": arch(ROWS + (("`ccbridge/zebra.py`", "x"),))})
        code, out = self.tool()
        self.assertEqual(code, 1, out)
        self.assertIn("`ccbridge/zebra.py`", out)
        self.assertFalse((self.repo / "docs/map").exists())

    def test_filemap_names_too_long_for_one_heading(self):
        names = " / ".join(f"`store_{i}.py`" for i in range(30))
        self.write({"docs/ARCHITECTURE.md": arch(((names, "text"),))}, commit=True)
        code, out = self.tool()
        self.assertEqual(code, 0, out)
        self.assertTrue(all(len(ln) <= 200 for ln in self.text("docs/map/store.md").split("\n")))
        self.assertEqual(self.tool("--check", "HEAD")[0], 0)

    def test_filemap_run_again_from_a_revision_with_a_newer_table(self):
        self.tool()
        pm.git("checkout", "-q", "-b", "newer", "HEAD", cwd=self.repo)
        pm.git("checkout", "-q", "--", ".", cwd=self.repo)
        self.write({"docs/ARCHITECTURE.md": arch(ROWS[:2] + (("`ccbridge/jobkill.py`", "kills"),))})
        pm.git("add", "docs/ARCHITECTURE.md", cwd=self.repo)
        pm.git("commit", "-q", "-m", "newer", cwd=self.repo)
        code, out = self.tool("--from", "newer")
        self.assertEqual(code, 0, out)
        self.assertIn("kills", self.text("docs/map/jobs.md"))
        self.assertFalse((self.repo / "docs/map/board.md").exists())      # its only row is gone
        self.assertEqual(self.tool("--check", "newer")[0], 0)

    def test_filemap_old_row_in_a_branch_is_explained(self):
        self.moved_main()
        self.write({"docs/ARCHITECTURE.md": arch(ROWS + (("`ccbridge/jobkill.py`", "kills"),))})   # uncommitted
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("docs/map/<area>.md", out)
        self.assertIn("python3 tests/tools/filemap_split.py --carry main", out)

    def test_filemap_premerge_says_nothing_for_an_untouched_old_table(self):
        self.moved_main()
        self.write({"a.txt": "a\n"}, commit=True)
        self.assertNotIn("filemap_split", self.run_it()[1])

    def test_filemap_carry_moves_the_rows_a_branch_wrote(self):
        self.moved_main()
        mine = (ROWS[0], ("`ccbridge/store.py` / `store_kv.py`", "the store, changed"),
                ("`ccbridge/jobkill.py`", "kills"))                        # changed, added, web/x.js removed
        self.write({"docs/ARCHITECTURE.md": arch(mine)}, commit=True)
        with self.assertRaises(subprocess.CalledProcessError):             # the conflict the branch then has
            pm.git("merge", "--no-commit", "--no-ff", "main", cwd=self.repo)
        code, out = self.tool("--carry", "main")
        self.assertEqual(code, 0, out)
        self.assertIn("the store, changed", self.text("docs/map/store.md"))
        self.assertIn("## `ccbridge/jobkill.py`\n\nkills\n", self.text("docs/map/jobs.md"))
        self.assertNotIn("x.js", self.text("docs/map/board.md"))
        self.assertNotIn("\n\n\n", self.text("docs/map/board.md"))
        self.assertEqual(self.text("docs/ARCHITECTURE.md"), pm.git("show", "main:docs/ARCHITECTURE.md", cwd=self.repo).strip() + "\n")
        again = self.text("docs/map/jobs.md")
        self.assertEqual(self.tool("--carry", "main")[0], 0)
        self.assertEqual(self.text("docs/map/jobs.md"), again)

    def carry_after_a_committed_merge(self):               # run by the test function below
        self.moved_main()
        mine = arch(ROWS + (("`ccbridge/jobkill.py`", "kills"),), FREE + " More from the branch.")
        self.write({"docs/ARCHITECTURE.md": mine}, commit=True)
        with self.assertRaises(subprocess.CalledProcessError):
            pm.git("merge", "--no-commit", "--no-ff", "main", cwd=self.repo)
        pm.git("checkout", "--ours", "docs/ARCHITECTURE.md", cwd=self.repo)   # the merge committed with its own table
        self.commit()
        code, out = self.tool("--carry", "main")
        self.assertEqual(code, 1, out)
        self.assertIn("changed the text", out)
        self.assertIn("More from the branch.", self.text("docs/ARCHITECTURE.md"))
        self.assertNotIn("jobkill", self.text("docs/map/jobs.md"))

    def test_filemap_carry_stops_when_main_changed_the_same_row(self):
        self.moved_main()
        pm.git("checkout", "-q", "main", cwd=self.repo)
        p = self.repo / "docs/map/store.md"
        p.write_text(p.read_text().replace("the store", "main's store"))
        self.commit()
        pm.git("checkout", "-q", "work", cwd=self.repo)
        self.write({"docs/ARCHITECTURE.md": arch((ROWS[0], (ROWS[1][0], "my store"), ROWS[2]))}, commit=True)
        with self.assertRaises(subprocess.CalledProcessError):
            pm.git("merge", "--no-commit", "--no-ff", "main", cwd=self.repo)
        code, out = self.tool("--carry", "main")
        self.assertEqual(code, 1, out)
        self.assertIn("changed on both sides", out)


def test_filemap_code_span_stays_on_one_line():
    cmd = "`python -m ccbridge.termrename --helper <caller pid> <path> <name>`"
    double = "``a ` b - c d``"
    for span in (cmd, double):
        for before in range(2, 60):
            lines = fm.render("`ccbridge/termrename.py`", "word " * before + span + " renames")
            assert any(span in ln for ln in lines), (before, lines)
    long = "`" + "arg " * 80 + "end`"                          # longer than a line: cut, the next span is not
    lines = fm.render("`ccbridge/termrename.py`", long + " then " + "w " * 70 + cmd)
    assert all(len(ln) <= 200 for ln in lines), lines
    assert any(cmd in ln for ln in lines), lines


def test_filemap_carry_after_a_committed_merge_keeps_the_free_text():
    result = unittest.TestResult()
    Split("carry_after_a_committed_merge").run(result)
    assert result.testsRun == 1 and result.wasSuccessful(), result.errors + result.failures


if __name__ == "__main__":
    unittest.main()
