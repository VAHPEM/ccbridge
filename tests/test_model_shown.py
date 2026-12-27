# -*- coding: utf-8 -*-
"""Each task's model and reason are shown: the board's rows and task page, `plan show --models`, `rules show models`."""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from test_web_board import NODE, run_node  # noqa: E402
from test_web_plans_page import PlansBase, PlansPage  # noqa: E402

from ccbridge import cli, model_table  # noqa: E402

WHY = "a bug of <b>known</b> cause"


def out_of(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cli.main(list(argv))
    return buf.getvalue()


class ShownBase(PlansBase):
    def setUp(self):
        super().setUp()
        self.task("t-a", title="The first task", status="active", plan="t-plan", jobs=["j1"], model="sonnet", model_why=WHY)
        self.task("t-r", title="Review t-a", status="done", review_of="t-a", plan="t-plan", model="opus",
                  model_why="a risk file\x1b[31m\nwas changed", finished="2026-11-27T10:40:00+0000")
        self.task("t-x", title="Another task", status="done", plan="t-plan", node="small", model="local",
                  small={"model_why": "the local model answered"}, finished="2026-11-27T11:00:00+0000")


class Shown(ShownBase):
    def test_model_shown_in_the_row(self):
        runs = {r["id"]: r for r in self.get("/api/runs.json")["runs"]}
        self.assertEqual((runs["t-a"]["model"], runs["t-a"]["model_why"]), ("sonnet", WHY))
        self.assertEqual((runs["t-x"]["model"], runs["t-x"]["model_why"]), ("local", "the local model answered"))
        self.assertNotIn("model", runs["t-plan"])
        self.assertEqual(runs["t-x"]["labels"].count("small"), 1)
        self.assertFalse([x for x in runs["t-x"]["labels"] if x.startswith("model")])
        rows = {t["id"]: t for t in self.get("/api/plan/t-plan.json")["tasks"]}
        self.assertEqual((rows["t-a"]["model"], rows["t-a"]["model_why"]), ("sonnet", WHY))
        self.assertEqual(self.get("/api/task/t-a.json")["row"]["model"], "sonnet")

    def test_model_shown_old_task_says_so(self):
        runs = {r["id"]: r for r in self.get("/api/runs.json")["runs"]}
        self.assertEqual(runs["t-alone"]["model_why"], model_table.NO_WHY)
        self.task("t-old", title="An old one", plan="t-plan")
        self.assertIn(f" · default · {model_table.NO_WHY}", out_of("plan", "show", "t-plan", "--models"))

    def test_model_shown_plan_command_lists_all(self):
        lines = out_of("plan", "show", "t-plan", "--models").splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(lines[0].endswith(f" · sonnet · {WHY}"), lines)
        self.assertTrue(lines[2].endswith(" · local · the local model answered"), lines)     # ended, the small path

    def test_model_shown_reviews_are_listed(self):
        lines = out_of("plan", "show", "t-plan", "--models").splitlines()
        self.assertEqual([x for x in lines if " · opus · a risk file" in x], lines[1:2], lines)

    def test_model_shown_table_by_rules_show_models(self):
        self.assertEqual(out_of("rules", "show", "models"), model_table.text() + "\n")


class ShownText(ShownBase):
    def test_model_shown_reason_is_escaped(self):
        """A reason is one clean line in the terminal; the page sets it as text (`ShownPage`)."""
        line = out_of("plan", "show", "t-plan", "--models").splitlines()[1]
        self.assertTrue(line.endswith(" · opus · a risk file [31m was changed"), line)
        self.assertNotIn("\x1b", line)


@unittest.skipUnless(NODE, "node is not installed")
class ShownPage(ShownBase):
    routes, page = PlansPage.routes, PlansPage.page

    def test_model_shown_is_found_by_the_filter(self):
        runs = self.get("/api/runs.json")["runs"]
        out = run_node("""
          const runs = %s;
          return ["local", "opus", "typo-free"].map((q) => runs.filter((r) => B.runMatches(r, q)).map((r) => r.id));
        """ % json.dumps(runs))
        self.assertEqual(out, [["t-x"], ["t-r"], []])

    def test_model_shown_on_the_task_page_and_rows_as_text(self):
        out = self.page("""
          const o = {task: w.panel("Selected task"), tasks: w.panel("Tasks")};
          o.tips = w.all((e) => e.tagName === "SMALL" && e.textContent === "sonnet").map((e) => e.getAttribute("title"));
          o.bold = w.all((e) => e.tagName === "B" && e.textContent === "known").length;
          return o;""", "#/r/$P/plan/t-plan")
        self.assertIn("Model: sonnet · " + WHY, out["task"])
        self.assertIn("sonnet", out["tasks"])
        self.assertEqual(out["tips"], [WHY])
        self.assertEqual(out["bold"], 0)


if __name__ == "__main__":
    unittest.main()
