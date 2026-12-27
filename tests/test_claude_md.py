# -*- coding: utf-8 -*-
"""CLAUDE.md holds only what every session needs: at most 3,800 characters without beacon's worker-rules block. Every
module is in the file map (docs/MAP.md) and has one heading in docs/map/<area>.md (those of macos/: a row in
docs/macos/ARCHITECTURE.md), no line there is over 200 characters, and every repo path CLAUDE.md or the map names
exists. The area rules (.claude/rules/): tests/test_area_rules.py."""
import collections
import glob
import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "tools"))

import filemap_split  # noqa: E402

LIMIT = 3800
BEGIN = "<!-- beacon:worker-rules:begin -->"
END = "<!-- beacon:worker-rules:end -->"


def strip_beacon(text):
    """CLAUDE.md without the block beacon appends while a task runs (removed at finish)."""
    while BEGIN in text:
        a = text.index(BEGIN)
        b = text.find(END, a)
        text = text[:a] + (text[b + len(END):] if b >= 0 else "")
    return text


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def map_names(text):
    """Files in a markdown table's first column, by their path in ccbridge/ (`ccbridge/a.py` / `b.py` / `macos/c.py` ->
    a.py, b.py, macos/c.py: a file of the subfolder is not the one of the same name above it)."""
    names = set()
    for line in text.splitlines():
        if line.startswith("| `"):
            first = line.split("|")[1]
            for n in re.findall(r"`([^`]+\.py)`", first):
                n = n[len("ccbridge/"):] if n.startswith("ccbridge/") else n
                names.add(n if n.startswith("macos/") else os.path.basename(n))
    return names


def modules():
    """Every module by its path in ccbridge/, those of `macos/` too."""
    code = os.path.join(ROOT, "ccbridge")
    return sorted(os.path.relpath(p, code).replace(os.sep, "/") for d in ("", "macos")
                  for p in glob.glob(os.path.join(code, d, "*.py")))


def heading_names(line):
    """The modules a `## ` line of docs/map names, as `map_names` gives them."""
    return map_names(f"| {line[3:]} |")


def file_map_problems(root, mods):
    """What is wrong with docs/map/ and the old table of the tree at `root`, whose modules are `mods` -> lines."""
    bad, count = [], collections.Counter()
    for area, text in filemap_split.area_files(root).items():
        for n, line in enumerate(text.split("\n"), 1):
            words = re.sub(r"^(## |- | +)", "", line).split()
            if len(line) > filemap_split.WIDTH and len(words) > 1:
                bad.append(f"docs/map/{area}.md:{n} is {len(line)} characters (limit {filemap_split.WIDTH})")
        for head, _, lines in filemap_split.sections(text):
            names = set().union(*(heading_names(ln) for ln in lines if ln.startswith("## ")))
            count.update(names)
            for name in sorted(names):
                if name not in mods and not any(os.path.basename(m) == name for m in mods) \
                        and not os.path.exists(os.path.join(root, name)):
                    bad.append(f"docs/map/{area}.md has a heading for {name}, which is gone")
    for m in mods:
        if not m.startswith("macos/") and count[os.path.basename(m)] != 1:
            bad.append(f"{m} has {count[os.path.basename(m)]} headings in docs/map/ (exactly one)")
    with open(os.path.join(root, filemap_split.ARCH), encoding="utf-8") as f:
        if filemap_split.rows(f.read()):
            bad.append("docs/ARCHITECTURE.md has a row in the old file map table: move it to docs/map/ "
                       "(`python3 tests/tools/filemap_split.py --carry main`, after `git merge main`)")
    return bad


# a repo path: starts with one of the repo's top-level dirs, or a root-level *.md / *.py file
PATH_RE = re.compile(r"^(?:(?:ccbridge|tests|docs)/[\w./-]*|[\w.-]+\.(?:md|py))$")
# files of a task's dossier under ~/.ccbridge (tasks.py), named by CLAUDE.md but not repo paths
DOSSIER = {"decisions.md", "spec.md", "checklist.md", "progress.md"}


class ClaudeMd(unittest.TestCase):
    def setUp(self):
        self.text = strip_beacon(read("CLAUDE.md"))

    def test_claude_md_size_without_beacon_block(self):
        size = len(self.text)
        self.assertLessEqual(size, LIMIT, f"CLAUDE.md is {size} characters without beacon's block (limit {LIMIT})")

    def test_claude_md_strips_beacon_block(self):
        self.assertEqual(strip_beacon(f"a\n{BEGIN}\nrules\n{END}\nb"), "a\n\nb")
        self.assertNotIn(BEGIN, self.text)

    def test_claude_md_every_module_in_file_map(self):
        missing = [m for m in modules() if m not in map_names(read("docs/MAP.md"))]
        self.assertEqual(missing, [], "modules missing from docs/MAP.md")

    def test_filemap_every_module_has_one_heading_and_no_line_is_too_long(self):
        self.assertEqual(file_map_problems(ROOT, modules()), [])

    def test_filemap_lines_are_short(self):
        """At most 200 characters; only a single word longer than that stays whole."""
        texts = filemap_split.area_files(ROOT)
        self.assertTrue(texts, "docs/map/ is empty")
        long = [f"{area}: {ln[:80]}" for area, text in texts.items() for ln in text.split("\n")
                if len(ln) > 200 and len(re.sub(r"^(## |- | +)", "", ln).split()) > 1]
        self.assertEqual(long, [])

    def test_filemap_every_macos_module_in_its_table(self):
        have = map_names(read("docs/macos/ARCHITECTURE.md"))
        missing = [m for m in modules() if m.startswith("macos/") and m not in have]
        self.assertEqual(missing, [], "modules missing from docs/macos/ARCHITECTURE.md's map")

    def test_claude_md_a_file_of_the_subfolder_needs_its_own_row(self):
        self.assertIn("macos/windows.py", modules())
        self.assertEqual(map_names("| `ccbridge/a.py` `windows.py` `macos/b.py` `ccbridge/macos/c.py` | x |"),
                         {"a.py", "windows.py", "macos/b.py", "macos/c.py"})

    def test_claude_md_names_the_docs(self):
        for doc in ("docs/MAP.md", "docs/map/", "docs/ARCHITECTURE.md", "docs/LESSONS.md"):
            self.assertIn(f"`{doc}`", self.text.replace("rg -n NAME ", ""))

    def test_claude_md_named_paths_exist(self):
        """Every backticked repo path; a bare `x.py` in the map is looked up in ccbridge/ (rows name `a.py` / `b.py`)."""
        missing = []
        for token in re.findall(r"`([^`\s]+)`", self.text + read("docs/MAP.md")):
            if not PATH_RE.match(token) or token in DOSSIER:
                continue
            cands = [token] if "/" in token else [token, os.path.join("ccbridge", token)]
            if not any(os.path.exists(os.path.join(ROOT, c)) for c in cands):
                missing.append(token)
        self.assertEqual(missing, [], "paths CLAUDE.md or docs/MAP.md names that do not exist")

    def test_claude_md_named_commands_exist(self):
        """The test commands it gives point at files that exist."""
        for rel in re.findall(r"python3 (tests/[\w./]+\.py)", self.text):
            self.assertTrue(os.path.exists(os.path.join(ROOT, rel)), rel)
        self.assertIn("`tests/run_suite.sh`", self.text)


class MadeUpFileMap(unittest.TestCase):
    """`file_map_problems` on a tree of its own: it must fail for what the real one must never have."""

    def problems(self, area, mods, arch="## File map (full)\nsee docs/map/\n"):
        root = tempfile.mkdtemp(prefix="ccb-map-")
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "docs", "map"))
        for rel, text in ((filemap_split.ARCH, arch), ("docs/map/jobs.md", "# jobs\n\nJobs.\n\n" + area)):
            with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
                f.write(text)
        return file_map_problems(root, mods)

    def test_filemap_made_up_tree_right(self):
        area = "## `ccbridge/a.py` / `b.py`\n\ntext\n\n" + "x" * 300 + "\n- " + "y" * 300 + "\n"
        self.assertEqual(self.problems(area, ["a.py", "b.py", "macos/c.py"]), [])

    def test_filemap_missing_module_is_named(self):
        self.assertEqual(self.problems("## `ccbridge/a.py`\n\ntext `b.py`\n", ["a.py", "b.py"]),
                         ["b.py has 0 headings in docs/map/ (exactly one)"])

    def test_filemap_double_module_is_named(self):
        self.assertEqual(self.problems("## `ccbridge/a.py`\n\nx\n\n## `a.py`\n\ny\n", ["a.py"]),
                         ["a.py has 2 headings in docs/map/ (exactly one)"])

    def test_filemap_long_line_is_named(self):
        self.assertEqual(self.problems("## `ccbridge/a.py`\n\n" + "word " * 41 + "\n", ["a.py"]),
                         ["docs/map/jobs.md:7 is 205 characters (limit 200)"])

    def test_filemap_made_up_tree_module_gone(self):
        self.assertEqual(self.problems("## `ccbridge/a.py` `old.py`\n\nx\n", ["a.py"]),
                         ["docs/map/jobs.md has a heading for old.py, which is gone"])

    def test_filemap_made_up_tree_row_in_the_old_table(self):
        arch = "## File map (full)\n| file | role |\n|---|---|\n| `ccbridge/a.py` | x |\n"
        got = self.problems("## `ccbridge/a.py`\n\nx\n", ["a.py"], arch)
        self.assertEqual(len(got), 1, got)
        self.assertIn("filemap_split.py --carry main", got[0])


if __name__ == "__main__":
    unittest.main()
