# -*- coding: utf-8 -*-
"""`ccbridge log` is documented: README's own section, docs/ARCHITECTURE.md rows, CLAUDE.md's map and its invariant
that `ccbridge log` is the one command a worker may run (it writes only ~/.ccbridge/logs/, never read as
instructions)."""
import unittest
from pathlib import Path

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
        rows = [ln for ln in read("docs/ARCHITECTURE.md").splitlines() if ln.startswith("| `ccbridge/")]
        for m in MODULES:
            self.assertTrue(any(f"`{m}`" in r.split(" | ")[0] or f"/{m}`" in r.split(" | ")[0] for r in rows), m)
        mast = [ln for ln in read("docs/ARCHITECTURE.md").splitlines() if ln.startswith("| `~/ccbridge-mast`")]
        self.assertTrue(mast and "`logmast`" in mast[0], mast)          # the Mast stream's module: the plugin repo
        inv = section(read("docs/ARCHITECTURE.md"), "\n## Invariants in full")
        self.assertIn("`ccbridge log` is the one command a worker may run", inv)

    def test_log_docs_claude_md_map_and_invariant(self):
        text = read("CLAUDE.md")
        mp = section(text, "\n## Map")
        for m in MODULES:
            self.assertIn(m, mp)
        inv = section(text, "\n## Invariants")
        bullet = inv[inv.index("**Workers cannot reach orchestrator commands**"):]
        bullet = bullet[:bullet.index("\n- ")]
        for want in ("`ccbridge log`", "`~/.ccbridge/logs/`", "never read as instructions"):
            self.assertIn(want, bullet)


if __name__ == "__main__":
    unittest.main()
