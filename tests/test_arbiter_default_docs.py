# -*- coding: utf-8 -*-
"""The docs name the arbiter's default (`priority`: level + aging, then FIFO, no round-robin), the opt-in
`priority_rr` (round-robin across owners inside a level) and the evidence (Eureka REQ-38)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def section(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i + len(start))]


class ArbiterDocsTest(unittest.TestCase):
    def check(self, txt):
        flat = re.sub(r"\s+", " ", txt)
        self.assertIn("arbiter=priority`", flat)
        self.assertIn("arbiter=priority_rr`", flat)
        self.assertIn("REQ-38", flat)
        self.assertRegex(flat, r"FIFO inside a level|first served inside a level")
        # round-robin is named only as the opt-in, never as the default's behaviour
        self.assertNotRegex(flat, r"equal levels\s+round-robin across owners, then first come")

    def test_architecture_arbiter_section(self):
        txt = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        self.check(section(txt, "One pure function orders every waiter", "## Merge queue"))

    def test_readme_plan_priority_paragraph(self):
        txt = (ROOT / "README.md").read_text(encoding="utf-8")
        self.check(section(txt, "- **Priority (arbiter).**", "`board` shows each task"))
        self.assertIn("`priority_rr`: round-robin across owners inside a level", txt)   # the config table


if __name__ == "__main__":
    unittest.main()
