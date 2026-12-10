# -*- coding: utf-8 -*-
"""docs/LESSONS.md holds this run's lessons (orchestrator comms and arbiter run)."""
import unittest
from pathlib import Path

LESSONS = Path(__file__).resolve().parent.parent / "docs" / "LESSONS.md"
HEADINGS = (
    "## Orchestrator comms and arbiter run (10-11 Dec): ancestry tests pass only inside a job",
    "## Orchestrator comms: finding a job by environment or path string",
    "## Orchestrator comms: a new board route needs a round-trip test",
    "## Orchestrator comms: a store contract shared by two parallel tasks",
    "## Parallel tasks adding to capped files and shared registries",
    "## A Mac restart in the middle of a merge batch",
    "## A change on a path every orchestrator command runs through",
    "## A failed merge batch",
    "## Eureka chain REQ-33 -> REQ-37 -> REQ-38",
)


class TestLessons(unittest.TestCase):
    def test_headings_and_rules(self):
        text = LESSONS.read_text()
        for h in HEADINGS:
            self.assertIn("\n" + h + "\n", text)
        for key in ("tests/detach.py", "/bin/ps", "st_dev", "LOG_KEY_RE", "routeHash", "messages-<date>-N.jsonl",
                    "--no-commit --no-ff main", "task continue", "subprocess", "next_arms"):
            self.assertIn(key, text)


if __name__ == "__main__":
    unittest.main()
