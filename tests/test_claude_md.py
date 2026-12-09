# -*- coding: utf-8 -*-
"""CLAUDE.md stays a small map: <= 12 KB without beacon's worker-rules block, every module in its file map and in
docs/ARCHITECTURE.md, and every repo path it names exists (moved detail lives in docs/ARCHITECTURE.md)."""
import glob
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT = 12 * 1024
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
    """File names in a markdown table's first column (`ccbridge/a.py` / `b.py` -> a.py, b.py)."""
    names = set()
    for line in text.splitlines():
        if line.startswith("| `"):
            first = line.split("|")[1]
            names.update(os.path.basename(n) for n in re.findall(r"`([^`]+\.py)`", first))
    return names


def modules():
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "ccbridge", "*.py")))


# a repo path: starts with one of the repo's top-level dirs, or a root-level *.md / *.py file
PATH_RE = re.compile(r"^(?:(?:ccbridge|tests|docs)/[\w./-]*|[\w.-]+\.(?:md|py))$")
# files of a task's dossier under ~/.ccbridge (tasks.py), named by CLAUDE.md but not repo paths
DOSSIER = {"decisions.md", "spec.md", "checklist.md", "progress.md"}


class ClaudeMd(unittest.TestCase):
    def setUp(self):
        self.text = strip_beacon(read("CLAUDE.md"))

    def test_claude_md_size_without_beacon_block(self):
        size = len(self.text.encode("utf-8"))
        self.assertLessEqual(size, LIMIT, f"CLAUDE.md is {size} bytes without beacon's block (limit {LIMIT})")

    def test_claude_md_strips_beacon_block(self):
        self.assertEqual(strip_beacon(f"a\n{BEGIN}\nrules\n{END}\nb"), "a\n\nb")
        self.assertNotIn(BEGIN, self.text)

    def test_claude_md_every_module_in_file_map(self):
        missing = [m for m in modules() if m not in map_names(self.text)]
        self.assertEqual(missing, [], "modules missing from CLAUDE.md's map")

    def test_claude_md_every_module_in_architecture(self):
        missing = [m for m in modules() if m not in map_names(read("docs/ARCHITECTURE.md"))]
        self.assertEqual(missing, [], "modules missing from docs/ARCHITECTURE.md's map")

    def test_claude_md_names_architecture(self):
        self.assertIn("docs/ARCHITECTURE.md", self.text)

    def test_claude_md_named_paths_exist(self):
        """Every backticked repo path; a bare `x.py` in the map is looked up in ccbridge/ (rows name `a.py` / `b.py`)."""
        missing = []
        for token in re.findall(r"`([^`\s]+)`", self.text):
            if not PATH_RE.match(token) or token in DOSSIER:
                continue
            cands = [token] if "/" in token else [token, os.path.join("ccbridge", token)]
            if not any(os.path.exists(os.path.join(ROOT, c)) for c in cands):
                missing.append(token)
        self.assertEqual(missing, [], "paths CLAUDE.md names that do not exist")

    def test_claude_md_named_commands_exist(self):
        """The test commands it gives point at files that exist."""
        for rel in re.findall(r"python3 (tests/[\w./]+\.py)", self.text):
            self.assertTrue(os.path.exists(os.path.join(ROOT, rel)), rel)
        self.assertIn("python3 -m pytest tests plugins -q", self.text)


if __name__ == "__main__":
    unittest.main()
