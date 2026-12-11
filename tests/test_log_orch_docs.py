# -*- coding: utf-8 -*-
"""The Log tab's "Orchestrators" stream is documented: README's Log tab section names it, its store, that it is
read-only and its endpoint; docs/ARCHITECTURE.md has the `logorch.py` row; CLAUDE.md's map names the module."""
import unittest

from test_log_docs import read, section


class LogOrchDocs(unittest.TestCase):
    def test_log_orch_docs_readme_section(self):
        s = section(read("README.md"), "\n## Log tab")
        for want in ("three streams", "**Orchestrators**", "read-only", "no input box", "send button",
                     "~/.ccbridge/orch/messages.jsonl", "messages-<yyyymmdd>.jsonl", "`app:<name>`", "`repo:<name>`",
                     "URGENT", "skipped and counted", "/api/term/logs/<claude|mast|orch>/", "level=urgent"):
            self.assertIn(want, s)

    def test_log_orch_docs_architecture_and_claude_md(self):
        rows = [ln for ln in read("docs/ARCHITECTURE.md").splitlines() if ln.startswith("| `ccbridge/logorch.py` |")]
        self.assertEqual(len(rows), 1)
        for want in ("Orchestrators", "messages.jsonl", "skipped", "`all`", "`app`", "_group", "needs_reply"):
            self.assertIn(want, rows[0])
        mp = section(read("CLAUDE.md"), "\n## Map")
        row = next(ln for ln in mp.splitlines() if "`logread.py`" in ln)
        self.assertIn("`logorch.py`", row)


if __name__ == "__main__":
    unittest.main()
