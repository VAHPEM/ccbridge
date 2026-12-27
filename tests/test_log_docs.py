# -*- coding: utf-8 -*-
"""`ccbridge log` is documented: README's own section, the headings of docs/map/, the short map's and the invariant
that `ccbridge log` and `ccbridge read` are the commands a worker may run (`log` writes only ~/.ccbridge/logs/, never read as
instructions)."""
import unittest
from pathlib import Path

import test_area_rules

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("logs.py", "cli_log.py", "logread.py")     # logmast.py: in ~/ccbridge-mast


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def section(text, head):
    start = text.index(head)
    nxt = text.find("\n## ", start + len(head))
    return text[start:nxt if nxt >= 0 else len(text)]


class LogDocs(unittest.TestCase):
    def test_log_docs_readme_section(self):
        s = section(read("README.md"), "\n## `ccbridge log`")
        for want in ("ccbridge log", "log_max_per_min", "log_max_day_bytes", "log_keep_days",
                     "~/.mast/audit", "never secrets"):
            self.assertIn(want, s)
        self.assertIn("| `log [--repo PATH]", read("README.md"))
        for gone in ("/api/term/logs", "/api/overview.json", "#/logs"):          # the board's Log and Overview pages are gone
            self.assertNotIn(gone, read("README.md"))

    def test_log_docs_architecture_rows(self):
        heads = {}
        for f in sorted((ROOT / "docs" / "map").glob("*.md")):
            for part in f.read_text(encoding="utf-8").split("\n## ")[1:]:
                head, _, body = part.partition("\n")
                heads[head] = body
        for m in MODULES:
            self.assertTrue(any(f"`{m}`" in h or f"/{m}`" in h for h in heads), m)
        mast = [b for h, b in heads.items() if h.startswith("`~/ccbridge-mast`")]
        self.assertTrue(mast and "`logmast`" in mast[0], mast)          # the Mast stream's module: the plugin repo
        inv = section(read("docs/ARCHITECTURE.md"), "\n## Invariants in full")
        self.assertIn("`ccbridge log` and `ccbridge read` are the commands a worker may run", inv)

    def test_log_docs_map_and_invariant(self):
        mp = read("docs/MAP.md")
        for m in MODULES:
            self.assertIn(m, mp)
        inv = section(read("CLAUDE.md"), "\n## Invariants")          # in short for every session
        bullet = inv[inv.index("**Workers cannot reach orchestrator commands**"):]
        self.assertIn("`ccbridge log`", bullet[:bullet.index("\n- ")])
        if test_area_rules.PLAIN_COPY:
            self.skipTest("a plain copy without .claude")
        area = read(".claude/rules/commands.md")                     # in full when a command's file is opened
        area = area[area.index("**Workers cannot reach orchestrator commands**"):]
        for want in ("`ccbridge log`", "`~/.ccbridge/logs/`", "never read as instructions"):
            self.assertIn(want, area)


if __name__ == "__main__":
    unittest.main()
