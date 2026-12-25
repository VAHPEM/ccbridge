# -*- coding: utf-8 -*-
"""The run board's decision badges (`webapi.plan_graph`, README "Decision markers"): `/api/run/<plan>.json` carries
`ccbridge_decisions` from `orch_decisions` (markers of every step, warnings of open steps, their count), cached by the
files' stats; a missing / broken decisions.json leaves graph.json unchanged; the page shows a badge and a warning per
wave step and the count in the plan's header, user text as text (fake DOM of tests/fixtures/webboard/harness.js)."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from term_helpers import rewrite  # noqa: E402
from test_web_board import NODE, PLAN  # noqa: E402
from test_web_terminal import run_node  # noqa: E402

from ccbridge import eureka_store as store, graphserver, orch_decisions, tasks, webapi  # noqa: E402

RID = "t1206-100000-plan-decisions"
XSS = "<img src=x onerror=alert(1)> is plain text, never markup"


def graph(statuses=None):
    st = statuses or {}
    steps = [("P1", "add the endpoint"), ("P2", "measure the cache size"), ("P3", "choose the writer"),
             ("P4", "decide which lock"), ("P5", "write the docs")]
    return {"schema": "beacon.graph/1", "title": "Dplan",
            "nodes": [{"id": i, "kind": "problem", "parent": None, "title": f"{i}: {t}", "status": st.get(i, "todo"),
                       "rationale": ""} for i, t in steps], "questions": [], "events": []}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home, self.root = base / "home", base / "runs"
        (self.home / "tasks" / RID).mkdir(parents=True)
        (self.root / RID).mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        webapi._dec_cache.clear()
        self.t = tasks.Task(self.home / "tasks" / RID)
        self.t.p("task.json").write_text(json.dumps({"mode": "plan", "title": "Dplan", "status": "active",
                                                     "beacon_run": str(self.root / RID)}))
        self.gpath = self.root / RID / "graph.json"
        self.write_graph(graph())

    def write_graph(self, g):
        rewrite(self.gpath, json.dumps(g, indent=1))

    def req(self, n, state="submitted", verdict=None, why=""):
        rid = f"REQ-{n}"
        hist = [{"to": state, "why": why}] if why else []
        with store.reqs_lock():
            store.create_req({"id": rid, "state": state, "repo": "/x", "history": hist, "verdict": verdict,
                              "kind": "discovery"})
        return rid

    def set_req(self, rid, **fields):
        p = store.req_dir(rid) / "req.json"
        d = json.loads(p.read_text())
        d.update(fields)
        rewrite(p, json.dumps(d))

    def mark(self, **marks):
        orch_decisions.write_markers(self.t, marks, "test")

    def body(self):
        b = webapi.plan_graph(RID, str(self.root), str(self.gpath))
        return None if b is None else json.loads(b.raw)

    def serve(self):
        srv = graphserver.make_server(0, str(self.root))
        srv.RequestHandlerClass.log_message = lambda *a: None
        srv.RequestHandlerClass.port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def get(self, port, etag=None, rid=RID):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h = {"Host": f"127.0.0.1:{port}"}
        if etag:
            h["If-None-Match"] = etag
        c.request("GET", f"/api/run/{rid}.json", headers=h)
        r = c.getresponse()
        b = r.read()
        c.close()
        return r.status, r.getheader("ETag"), b


class TestApi(Base):
    def test_api_markers_and_open_warnings(self):
        r12 = self.req(12, "done", verdict="adopt")
        r13 = self.req(13, "canceled", why="out of budget")
        self.mark(P1=("build", None, None), P2=("req", r12, None), P3=("no_req", None, XSS), P4=("req", r13, None))
        self.write_graph(graph({"P1": "done", "P2": "done"}))
        port = self.serve()
        st, _tag, raw = self.get(port)
        self.assertEqual(st, 200)
        d = json.loads(raw)
        f = d[webapi.DECISIONS]
        self.assertEqual(d["title"], "Dplan")                              # graph.json itself is all there
        self.assertEqual([n["id"] for n in d["nodes"]], ["P1", "P2", "P3", "P4", "P5"])
        self.assertEqual(f["steps"]["P1"], {"kind": "build", "req": None, "state": "", "verdict": "", "reason": ""})
        self.assertEqual(f["steps"]["P2"], {"kind": "req", "req": "REQ-12", "state": "done", "verdict": "adopt",
                                            "reason": ""})        # a done step keeps its marker
        self.assertEqual(f["steps"]["P3"]["reason"], XSS)
        self.assertEqual(f["steps"]["P4"]["state"], "canceled")
        self.assertEqual(sorted(f["warnings"]), ["P4"])           # P2 (measure) is marked; P5 has no decision words
        self.assertEqual(f["warnings"]["P4"][0]["code"], "req_canceled")
        self.assertIn("out of budget", f["warnings"]["P4"][0]["text"])
        self.assertEqual(f["count"], 1)

    def test_api_unmarked_only_on_open_steps(self):
        self.mark(P1=("build", None, None))
        self.write_graph(graph({"P2": "done"}))                   # P2 "measure" done: no warning (as tick)
        f = self.body()[webapi.DECISIONS]
        self.assertEqual(sorted(f["warnings"]), ["P3", "P4"])
        self.assertEqual({w["code"] for ws in f["warnings"].values() for w in ws}, {"unmarked"})
        self.assertIn("choose", f["warnings"]["P3"][0]["text"])
        self.assertEqual(f["count"], 2)

    def test_api_failed_req_and_not_a_plan(self):
        rid = self.req(14, "failed")
        self.mark(P2=("req", rid, None))
        self.assertEqual(self.body()[webapi.DECISIONS]["warnings"]["P2"][0]["code"], "req_failed")
        d = json.loads(self.t.p("task.json").read_text())
        rewrite(self.t.p("task.json"), json.dumps(dict(d, mode="task")))
        self.assertIsNone(self.body())                            # a task's graph.json is served as it is
        port = self.serve()
        self.assertEqual(self.get(port)[2], self.gpath.read_bytes())

    def test_long_note_cut_by_beacon_takes_the_checklist_note(self):
        note = "plain words " * 200 + "then choose the writer"   # the decision word past char 1500
        self.t.p("checklist.md").write_text("# Dplan\n- [ ] P1: write the docs\n  note: " + note
                                            + "\n- [ ] P2: update the README\n")
        g = graph()
        g["nodes"] = g["nodes"][:2]
        g["nodes"][0]["title"], g["nodes"][1]["title"] = "P1: write the docs", "P2: update the README"
        g["nodes"][0]["rationale"] = note[:webapi.GRAPH_CUT]     # as beacon writes graph.json
        self.mark(P2=("build", None, None))
        self.write_graph(g)
        f = self.body()[webapi.DECISIONS]
        self.assertEqual(sorted(f["warnings"]), ["P1"])
        self.assertEqual(f["warnings"]["P1"][0]["code"], "unmarked")
        self.assertIn("choose", f["warnings"]["P1"][0]["text"])

    def test_long_note_without_checklist_line_keeps_cut_text(self):
        note = "plain words " * 200 + "then choose the writer"
        g = graph()
        g["nodes"] = g["nodes"][:1]
        g["nodes"][0]["title"] = "P1: write the docs"
        g["nodes"][0]["rationale"] = note[:webapi.GRAPH_CUT]     # a `problem add` step: no checklist line
        self.write_graph(g)
        self.assertIsNone(self.body().get(webapi.DECISIONS))     # no warning, nothing breaks

    def test_cache_no_reread_until_a_file_changes(self):
        rid = self.req(12)
        self.mark(P2=("req", rid, None))
        first = webapi.plan_graph(RID, str(self.root), str(self.gpath))
        with mock.patch.object(orch_decisions, "read", wraps=orch_decisions.read) as rd, \
                mock.patch.object(store, "all_reqs", wraps=store.all_reqs) as lr:
            again = webapi.plan_graph(RID, str(self.root), str(self.gpath))
            self.assertIs(again, first)                           # the same Encoded: its ETag is not even rehashed
            self.assertEqual((rd.call_count, lr.call_count), (0, 0))
            self.set_req(rid, state="done", verdict="adopt")      # the REQ store changed
            f = self.body()[webapi.DECISIONS]
            self.assertEqual((f["steps"]["P2"]["state"], f["steps"]["P2"]["verdict"]), ("done", "adopt"))
            self.assertEqual(lr.call_count, 1)                    # the store read once per change
            n = rd.call_count
            self.body()
            self.assertEqual(rd.call_count, n)                    # unchanged again: nothing read
            self.mark(P2=("no_req", None, "decided by Ve in the upfront answers"))   # decisions.json changed
            self.assertEqual(self.body()[webapi.DECISIONS]["steps"]["P2"]["kind"], "no_req")
            self.write_graph(graph({"P3": "done"}))               # graph.json changed
            self.assertNotIn("P3", self.body()[webapi.DECISIONS]["warnings"])

    def test_unchanged_poll_is_304_and_small(self):
        rid = self.req(12, "done", verdict="adopt")
        self.mark(P2=("req", rid, None), P3=("no_req", None, XSS))
        port = self.serve()
        st, tag, raw = self.get(port)
        self.assertEqual(st, 200)
        self.assertIn(webapi.DECISIONS.encode(), raw)
        st2, tag2, raw2 = self.get(port, etag=tag)
        self.assertEqual((st2, tag2, raw2), (304, tag, b""))
        self.set_req(rid, verdict="reject")
        st3, tag3, _raw3 = self.get(port, etag=tag)
        self.assertEqual(st3, 200)
        self.assertNotEqual(tag3, tag)
        self.assertLessEqual(len(json.dumps(json.loads(raw)[webapi.DECISIONS])), 10 * 1024)


class TestMissing(Base):
    """What `tick` shows (orchestrator's answer #1): a missing or broken decisions.json is no markers, an open plan's
    not-done decision-looking steps still get `unmarked`; graph.json itself always comes through whole."""
    def tick_view(self):
        """The warnings `plan_warnings` (tick / watch) gives for the graph on disk: {step: [code]}."""
        rows = json.loads(self.gpath.read_text())["nodes"]
        out = {}
        for sig, _line in orch_decisions.plan_warnings(self.t, rows):
            out.setdefault(sig.split(":")[2], []).append(sig.split(":")[3])
        return out

    def check_served(self, port, want_warns):
        d = json.loads(webapi.plan_graph(RID, str(self.root), str(self.gpath)).raw)
        f = d.pop(webapi.DECISIONS)
        self.assertEqual(d, json.loads(self.gpath.read_text()))      # the plan renders: graph.json whole
        self.assertEqual(f["steps"], {})                              # no badges
        self.assertEqual({k: [w["code"] for w in v] for k, v in f["warnings"].items()}, want_warns)
        self.assertEqual(f["count"], sum(len(v) for v in want_warns.values()))
        st, _t, raw = self.get(port)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)[webapi.DECISIONS], f)

    def test_missing_decisions_json_shows_tick_warnings_only(self):
        self.assertFalse(self.t.p("decisions.json").exists())
        port = self.serve()
        want = self.tick_view()
        self.assertEqual(want, {"P2": ["unmarked"], "P3": ["unmarked"], "P4": ["unmarked"]})
        self.check_served(port, want)
        self.write_graph(graph({"P2": "done", "P3": "done", "P4": "done"}))     # nothing left to warn about
        self.assertNotIn(webapi.DECISIONS, self.body())
        self.assertEqual(self.get(port)[2], self.gpath.read_bytes())          # graph.json unchanged

    def test_missing_decisions_json_finished_plan_unchanged(self):
        d = json.loads(self.t.p("task.json").read_text())
        self.t.p("task.json").write_text(json.dumps(dict(d, status="done")))
        self.assertNotIn(webapi.DECISIONS, self.body())                        # tick looks at open plans only
        self.mark(P1=("build", None, None))
        f = self.body()[webapi.DECISIONS]
        self.assertEqual((sorted(f["steps"]), f["warnings"], f["count"]), (["P1"], {}, 0))   # markers stay

    def test_broken_decisions_json_is_treated_as_missing(self):
        port = self.serve()
        want = self.tick_view()
        for text in ("{not json", "[]", '{"v": 1, "steps": []}', '{"v": 1, "steps": {"P1": {"kind": "maybe"}}}',
                     '{"v": 1, "steps": {"P2": {"kind": "req", "req": 12}}}', ""):
            self.t.p("decisions.json").write_text(text)
            webapi._dec_cache.clear()
            self.assertEqual(self.tick_view(), want, text)
            self.check_served(port, want)

    def test_broken_store_reading_falls_back(self):
        self.mark(P1=("build", None, None))
        with mock.patch.object(orch_decisions, "plan_warnings", side_effect=RuntimeError("boom")):
            self.assertIsNone(webapi.plan_graph(RID, str(self.root), str(self.gpath)))
            port = self.serve()
            self.assertEqual(self.get(port)[2], self.gpath.read_bytes())

    def test_broken_graph_json_is_not_spliced(self):
        self.mark(P1=("build", None, None))
        self.gpath.write_text('{"nodes": [')
        self.assertIsNone(webapi.plan_graph(RID, str(self.root), str(self.gpath)))


# ---- the plans dialog's board (node + fake DOM) ---------------------------------------------------------------------------------
PAGE_JS = """
const txt = (e) => (e ? e.textContent : null);
const cls = (root, c) => root.byClass(c);
const runs = require(%s);
const g = require(%s);
if (DEC) g.ccbridge_decisions = DEC;
const t = await H.boot({hash: "#/terminal"});
await t.timers.fire();
t.srv.routes["/api/runs.json"] = {status: 200, body: runs};
t.srv.routes["/api/run/%s.json"] = {status: 200, body: g};
t.plansBtn("ccbridge").click(); await t.settle();
t.dlg().byClass("dplan")[0].click(); await t.settle(); await t.timers.fire();
const page = t.dlg().byClass("dboard")[0];          // the wave board: the plans dialog's
const jobs = cls(cls(page, "graph")[0], "job");
const box = (pid) => jobs.find((j) => (j.getAttribute("title") || "").startsWith(pid + " "));
const line = (pid) => { const b = box(pid); const m = b && cls(b, "jm")[0];
  return m ? m.childNodes.map((c) => [c.className, txt(c), c.getAttribute("title")]) : null; };
return {lines: ["P1", "P2", "P3", "P4", "P5", "P6", "P7"].map(line), sum: txt(cls(page, "sum")[0]),
        imgs: page.findAll((e) => e.tagName === "IMG").length, dsum: cls(page, "dsum").map((e) => e.getAttribute("title"))};
""" % (*(json.dumps(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "webboard", n))
           for n in ("runs.json", "plan_graph.json")), PLAN)

DEC = {"steps": {"P1": {"kind": "req", "req": "REQ-12", "state": "done", "verdict": "adopt", "reason": ""},
                 "P2": {"kind": "no_req", "req": None, "state": "", "verdict": "", "reason": XSS},
                 "P3": {"kind": "build", "req": None, "state": "", "verdict": "", "reason": ""},
                 "P4": {"kind": "req", "req": "REQ-13", "state": "canceled", "verdict": "", "reason": ""},
                 "P7": {"kind": "req", "req": "REQ-9", "state": "submitted", "verdict": "", "reason": ""},
                 "__proto__": {"kind": "build"}, "P8": "junk"},
       "warnings": {"P4": [{"code": "req_canceled", "text": "decision plan: P4 is marked REQ-13, now canceled"}],
                    "P5": [{"code": "unmarked", "text": "<b>looks like a decision</b> (choose)"}], "P6": "junk"},
       "count": 99}


@unittest.skipUnless(NODE, "node not installed")
class TestPage(unittest.TestCase):
    def page(self, dec):
        return run_node("const DEC = %s;\n%s" % (json.dumps(dec), PAGE_JS))

    def test_render_badges_and_warnings(self):
        out = self.page(DEC)
        p1, p2, p3, p4, p5, p6, p7 = out["lines"]
        self.assertEqual(p1, [["dm req", "REQ-12 · adopt", "decided by Eureka REQ-12: done, verdict adopt"]])
        self.assertEqual(p2[0][:2], ["dm noreq", "no-req"])
        self.assertEqual(p3, [["dm build", "build", "not a decision (build step)"]])
        self.assertEqual(p4[0][1], "REQ-13 · canceled")
        self.assertEqual(p4[1], ["dw", "⚠ REQ canceled", "decision plan: P4 is marked REQ-13, now canceled"])
        self.assertEqual(p5, [["dw", "⚠ no decision marker", "<b>looks like a decision</b> (choose)"]])
        self.assertIsNone(p6)                                     # junk entries are dropped
        self.assertEqual(p7, [["dm req", "REQ-9 · submitted", "decided by Eureka REQ-9: submitted"]])  # done step

    def test_escape_reason_renders_as_text(self):
        out = self.page(DEC)
        self.assertEqual(out["lines"][1][0][2], "decided without a REQ: " + XSS)   # the title attribute, verbatim
        self.assertEqual(out["imgs"], 0)                          # never parsed as markup
        src = "\n".join(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ccbridge", "web",
                                          n), encoding="utf-8").read() for n in ("board_plan.js", "board_model.js",
                                                                                   "board_data.js"))
        self.assertNotIn("innerHTML", src)
        self.assertNotIn("insertAdjacentHTML", src)

    def test_header_count(self):
        out = self.page(DEC)
        self.assertTrue(out["sum"].endswith("Decision warnings⚠ 2"), out["sum"])   # counted by the page, not `count`
        self.assertEqual(len(out["dsum"]), 1)
        quiet = self.page({"steps": DEC["steps"], "warnings": {}, "count": 0})
        self.assertTrue(quiet["sum"].endswith("Needs you2"), quiet["sum"])
        self.assertEqual(quiet["dsum"], [])

    def test_missing_or_broken_field_renders_plan_unchanged(self):
        plain = self.page(None)
        for dec in ("junk", [], {"steps": "x", "warnings": 5}):
            out = self.page(dec)
            self.assertEqual(out, plain, dec)
        self.assertEqual(plain["lines"], [None] * 7)
        self.assertTrue(plain["sum"].endswith("Needs you2"))


if __name__ == "__main__":
    unittest.main()
