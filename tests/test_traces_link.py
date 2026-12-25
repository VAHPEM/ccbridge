# -*- coding: utf-8 -*-
"""The board and a job's trace: `-` for a running job's tokens, and the link to Langfuse only when something is behind it
(`tracetree.annotate`, `web/board_*.js`). The other source of a running job's tokens
(`otlp_usage`, `metrics_otlp_url`) is asked only while it is switched on."""
import hashlib
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from ccbridge import config, webruns  # noqa: E402
from test_web_board import NODE, app  # noqa: E402
from test_webapi import WebBase  # noqa: E402

PAGE = "http://10.43.0.203/project/factory"
TRACE = PAGE + "/traces/" + "0123456789abcdef" * 2


def trace_of(tid):
    return f"{PAGE}/traces/{hashlib.sha256(('task:' + tid).encode()).hexdigest()[:32]}"


class Link(WebBase):
    def cfg(self, page=PAGE):
        (self.home / "config.json").write_text(json.dumps({"traces_page_url": page}))

    def links(self):
        return {r["id"]: r.get("trace") for r in self.runs_json()["runs"]}

    def test_traces_link_only_when_langfuse_has_something(self):
        self.cfg()
        for tid, traced in (("t-yes", "yes"), ("t-no", "no"), ("t-old", None)):
            self.job("j-" + tid, "done", **({"traced": traced} if traced else {}))
            self.task(tid, jobs=["j-" + tid])
        self.task("t-new")
        self.task("t-review", jobs=["j-t-yes"], review_of="t-old")          # its trace is the reviewed task's
        self.assertEqual(self.links(), {"t-yes": trace_of("t-yes"), "t-no": None, "t-old": None, "t-new": None,
                                        "t-review": trace_of("t-old")})

    def test_traces_link_stays_when_a_later_job_has_not_started_or_lost_its_trace(self):
        self.cfg()
        self.job("j1", "done", traced="yes")
        self.job("j2", "failed", traced="no")
        self.job("j3", "starting")
        self.task("t-a", jobs=["j1", "j2", "j3"])
        self.assertEqual(self.links(), {"t-a": trace_of("t-a")})

    def stays_after_two_later_jobs_without_a_trace(self):
        self.cfg()
        self.job("j1", "done", traced="yes")
        for jid in ("j2", "j3", "j4"):          # refused before the runner started, or traces turned off since
            self.job(jid, "failed")
        self.task("t-a", jobs=["j1", "j2", "j3"])
        self.task("t-b", jobs=["j2", "j3", "j4"])
        self.assertEqual(self.links(), {"t-a": trace_of("t-a"), "t-b": None})

    def test_traces_link_without_an_address_there_is_none(self):
        self.cfg("")
        self.job("j1", "done", traced="yes")
        self.task("t-a", jobs=["j1"])
        self.assertNotIn("trace", self.runs_json()["runs"][0])
        code = (f"from ccbridge import webruns\nimport sys\nwebruns.runs_doc({str(self.runs)!r})\n"
                "print([m for m in sys.modules if m in ('ccbridge.otlp', 'ccbridge.tracetree')])")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual((r.stdout, r.stderr), ("[]\n", ""))

    def test_traces_link_the_second_live_source_is_off_unless_switched_on(self):
        """Both tasks joined: the metrics stay, off by default; off, nothing of them is loaded and no run has a live figure."""
        self.assertEqual((config.DEFAULTS["metrics_otlp_url"], config.DEFAULTS["traces_otlp_url"]), ("", ""))
        self.assertFalse(hasattr(webruns, "otlp_usage"))
        self.cfg()
        self.job("j1", "running", traced="yes", metrics_instance="i-1")
        self.task("t-a", jobs=["j1"])
        run = self.runs_json()["runs"][0]
        self.assertNotIn("live", run)
        self.assertEqual(run["trace"], trace_of("t-a"))
        code = (f"from ccbridge import webruns\nimport sys\nwebruns.runs_doc({str(self.runs)!r})\n"
                "print([m for m in sys.modules if m in ('ccbridge.otlp_usage', 'ccbridge.otlp_metrics', 'ccbridge.otlp_traces')])")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual((r.stdout, r.stderr), ("[]\n", ""))


@unittest.skipIf(NODE is None, "node not installed")
class Page(unittest.TestCase):
    """The token details of a run, from its row under a plan's board in the Terminal tab's plans dialog (the Plans page's
    own trace link: test_web_plans_page)."""
    PRE = f"const TRACE = {json.dumps(TRACE)};" + """
      const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
      const run = body.runs.find((r) => r.id === "t1127-090504-ccbridge-run-board-api");
      const plan = body.runs.find((r) => r.id === "t1127-085000-plan-run-board");
      delete plan.links.P1;                             // linked to no step: a row of its own
      const t = await H.boot({term: true, routes: {"/api/runs.json": {status: 200, body},
        ["/api/run/" + plan.id + ".json"]: {status: 200, body: H.fixture("plan_graph.json")}}});
      let d = await t.plansDlg("ccbridge", plan.id);
      const btn = (kind) => cls(d(), "tokb").find((b) => b.getAttribute("data-k") === "tk:" + (kind || "run") + ":" + run.id);
      const link = (root) => root.findAll((e) => e.tagName === "A" && (e.getAttribute("data-k") || "").startsWith("trace:"))
        .map((a) => ["href", "target", "rel"].map((k) => a.getAttribute(k)).concat(a.textContent));
    """

    def test_traces_link_a_running_job_shows_a_dash_and_the_link(self):
        out = app(self.PRE + """
          const res = {row: [btn().tagName, txt(btn())]};
          btn().click(); await t.settle();
          res.before = [link(t.doc.body), txt(cls(t.doc.body, "dlg")[0])];
          run.trace = TRACE;
          await t.timers.fire(); await t.timers.fire();
          res.open = link(t.doc.body);
          run.status = "done"; run.open = false; run.job = null;
          await t.timers.fire(); await t.timers.fire();
          res.after = [link(t.doc.body), cls(t.doc.body, "dbig").length];
          t.doc.dispatch("keydown", {key: "Escape", target: t.doc.activeElement}); await t.settle();
          d = await t.plansDlg("ccbridge", plan.id);
          res.done = txt(btn());
          return res;
        """)
        want = [TRACE, "_blank", "noopener noreferrer", "Trace in Langfuse"]
        self.assertEqual(out["row"], ["BUTTON", "-"])
        self.assertEqual(out["before"][0], [])                      # nothing behind it yet: no link
        self.assertIn("counted when the job ends", out["before"][1])
        self.assertEqual(out["open"], [want])
        self.assertEqual(out["after"], [[want], 1])
        self.assertRegex(out["done"], r"^[0-9.]+[kMB]$")

    def test_traces_link_a_running_job_with_metrics_shows_its_live_figure_and_the_link(self):
        out = app(self.PRE + """
          run.live = {total: 1200000, usd: 3.4, active_s: 30, refused: 0, models: {opus: 1200000}};
          run.trace = TRACE;
          await t.timers.fire(); await t.timers.fire();
          const live = btn("live"), said = txt(live);
          live.click(); await t.settle();
          return [said, link(t.doc.body), txt(cls(t.doc.body, "dlg")[0])];
        """)
        self.assertEqual(out[:2], ["live 1.2M · $3.40", [[TRACE, "_blank", "noopener noreferrer", "Trace in Langfuse"]]])
        self.assertIn("active 30 s", out[2])
        self.assertNotIn("Tokens: -", out[2])

    def test_traces_link_nothing_but_a_trace_address_becomes_one(self):
        bad = ["javascript:alert(1)//traces/" + "0" * 32, "http://x/traces/short", "//evil/traces/" + "0" * 32, TRACE + "?x=1",
               "http://a@b/traces/" + "0" * 32, TRACE + "\n", 5, None, "https://example.com/"]
        out = app(f"""
          const B = H.board;
          return [{json.dumps(bad)}.map(B.traceHref), B.traceHref({json.dumps(TRACE)}), B.safeHref({json.dumps(TRACE)}),
                  {json.dumps(bad)}.map(B.safeHref)];
        """)
        self.assertEqual(out, [[None] * len(bad), TRACE, True, [False] * len(bad)])


# asked for by these names, outside a class; `debug` runs setUp, the test and the cleanups
def test_traces_link_stays_after_two_later_jobs_without_a_trace():
    Link("stays_after_two_later_jobs_without_a_trace").debug()


if __name__ == "__main__":
    unittest.main()
