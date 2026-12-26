# -*- coding: utf-8 -*-
"""CLAUDE.md holds only what every session needs: at most 3,800 characters without beacon's worker-rules block. Every
module is in the file map (docs/MAP.md) and in docs/ARCHITECTURE.md, and every repo path CLAUDE.md or the map names
exists. The area rules (.claude/rules/): tests/test_area_rules.py."""
import glob
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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

    def test_claude_md_every_module_in_architecture(self):
        have = map_names(read("docs/ARCHITECTURE.md")) | map_names(read("docs/macos/ARCHITECTURE.md"))
        missing = [m for m in modules() if m not in have]
        self.assertEqual(missing, [], "modules missing from docs/ARCHITECTURE.md's map (macos/: docs/macos/ARCHITECTURE.md's)")

    def test_claude_md_a_file_of_the_subfolder_needs_its_own_row(self):
        self.assertIn("macos/windows.py", modules())
        self.assertEqual(map_names("| `ccbridge/a.py` `windows.py` `macos/b.py` `ccbridge/macos/c.py` | x |"),
                         {"a.py", "windows.py", "macos/b.py", "macos/c.py"})

    def test_claude_md_names_the_docs(self):
        for doc in ("docs/MAP.md", "docs/ARCHITECTURE.md", "docs/LESSONS.md"):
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


if __name__ == "__main__":
    unittest.main()
