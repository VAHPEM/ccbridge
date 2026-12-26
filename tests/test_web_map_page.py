# -*- coding: utf-8 -*-
"""The Map page (ccbridge/web/map.js, map.css) with the real web/map.json: run under node on the board harness's fake DOM,
with small additions here (SVG elements, sizes); its numbers in the shape `mapfacts.map_counts` gives. The pictures at
four sizes were looked at by hand; what they showed (clipped texts, labels on each other) is measured there, not here."""
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from test_web_board import NODE, WEB, code_only, read, run_node

from ccbridge import mapfacts, tasks

MAP_JS = os.path.join(WEB, "map.js")
PAGE = """
const M = require(%s), server = { doc: %s, status: 200, asked: [] }, doc = H.makeDoc(), host = doc.getElementById("page");
class Node extends H.El {
  constructor(tag, d) { super(tag, d); this.style = {}; this.clientWidth = size[0]; this.clientHeight = size[1]; this.offsetWidth = 90; this.offsetHeight = 20; }
  setAttribute(k, v) { this.attrs[k] = String(v); this._m(); }
  append(...ns) { super.append(...ns.map((n) => (typeof n === "string" ? new H.Text(n, this.doc) : n))); }
  replaceChildren(...ns) { super.replaceChildren(); this.append(...ns); }
  querySelectorAll(sel) { const t = sel.toUpperCase().split(","); return this.findAll((e) => t.includes(e.tagName)); }
}
var size = [1300, 900];
doc.createElement = (t) => new Node(t, doc);
doc.createElementNS = (ns, t) => new Node(t, doc);
doc.removeEventListener = (t, f) => { doc.listeners[t] = (doc.listeners[t] || []).filter((x) => x !== f); };
const timers = new Map(); let timer = 0;
const P = M.create({ document: doc, now: () => 1e12, AbortController, styleOf: () => ({ fontSize: "15px" }),
  setTimeout: (f, ms) => { timers.set(++timer, [f, ms]); return timer; }, clearTimeout: (t) => timers.delete(t),
  fetch: async (u) => { server.asked.push(u); if (server.status === 0) throw new Error("down");
    return { ok: server.status === 200, status: server.status, text: async () => server.status === 200 ? JSON.stringify(server.doc) : '{"error": "no such plan"}' }; } });
const wait = () => new Promise((r) => setImmediate(r));
const texts = (c) => host.byClass(c).map((e) => e.textContent);
const key = (k) => host.findAll((e) => e.getAttribute("data-k") === k)[0];
const node = (id) => key("node:" + id);
const lines = () => host.byClass("map-line").map((e) => e.getAttribute("aria-label"));
const side = () => host.byClass("map-side")[0].textContent;
"""


def counts(rows=None, slowest=None, unknown=("link.message", "link.route", "link.choice", "role.ve", "role.decider")):
    """An evening without any work; `rows`: {"link.task": {"count": 3}, ...} on top of it."""
    rows = rows or {}

    def row(name):
        x = dict.fromkeys(mapfacts.FIELDS)
        x.update(count=None if name in unknown else 0, partial=False)
        for f in mapfacts.ROLES.get(name.split(".")[1], ()) if name.startswith("role.") else ():
            x[f] = 0
        x.update(rows.get(name, {}))
        own = [v for k, v in x.items() if k not in ("partial", "open", "used")]
        x.setdefault("used", True if any(own) else None if x["count"] is None else False)
        return x
    return {"since": 1766534400.0, "until": 1766620800.0, "plan": None, "slowest": slowest,
            "links": [dict(row("link." + x[0]), **{"id": x[0], "from": x[1], "to": x[2]}) for x in mapfacts.LINKS],
            "roles": {r: row("role." + r) for r in mapfacts.ROLES}, "models": {m: row("model." + m) for m in mapfacts.MODELS},
            "builder": {m: row("builder." + m) for m in mapfacts.MODELS},
            "total": {"count": 0, "running": 0, "tokens": 0, "usd": 0, "partial": False}}


BUSY = {
    "link.task": {"count": 53, "seconds": 19000, "median": 330, "longest": 1722, "tokens": 96100000, "usd": 77.05, "usd_each": 2.08, "partial": True},
    "link.question": {"count": 1, "seconds": 720, "median": 720, "longest": 1396},
    "link.ready": {"count": 8, "median": 714, "longest": 7760},
    "role.builder": {"count": 53, "tasks": 28, "seconds": 19320, "tokens": 96100000, "usd": 77.05, "usd_each": 2.08, "partial": True},
    "role.orchestrator": {"count": 29, "handovers": 69, "median": 144, "longest": 1396},
    "builder.opus": {"count": 46, "seconds": 18000, "usd": 74.2, "partial": True}}


def page(body, m=None, c=None):
    doc = {"range": "today", "plan": None, "plans": [{"id": "p1", "title": "Plan <b>1</b>"}, {"id": "p2", "title": "Two"}],
           "map": m or json.loads(read("map.json")), "counts": c or counts()}
    return run_node(PAGE % (json.dumps(MAP_JS), json.dumps(doc)) + body)


class MapPageFiles(unittest.TestCase):
    def test_web_map_page_has_no_html_sink_and_no_outside_address(self):
        js, css = code_only(read("map.js")), read("map.css")
        for bad in (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\(", r"new Function", r"\.cssText"):
            self.assertIsNone(re.search(bad, js), bad)
        self.assertEqual(re.findall(r"https?://[^\"']+", js), ["http://www.w3.org/2000/svg"])
        self.assertNotRegex(css, r"url\(|@import|https?:")
        for rule in re.findall(r"([^{}]+)\{", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
            for sel in rule.split(","):
                if sel.strip() and not sel.strip().startswith("@"):
                    self.assertRegex(sel.strip(), r"^\.(map|is-|slow)", "a rule outside the page")
        self.assertIn("window.MapPage = create(", js)


@unittest.skipUnless(NODE, "node is not installed")
class MapPage(unittest.TestCase):
    def test_web_map_page_three_views(self):
        got = page("""await P.mount(host);
const out = [];
for (const v of ["handovers", "time", "cost"]) { key("What the map shows:" + v).click(); out.push([node("builder").childNodes[1].textContent, texts("map-label"), key("What the map shows:" + v).getAttribute("aria-pressed")]); }
return out;""", c=counts(BUSY, "ready"))
        hand, took, cost = got
        self.assertEqual([x[0] for x in got], ["28 tasks, 53 turns", "5 h 22 min of work", "at least $77.05, 96.1M tokens"])
        self.assertEqual({x[2] for x in got}, {"true"})
        for want in ("53 hand-overs", "1 question", "slowest8 finished tasks", "not measured", "0 lab calls"):
            self.assertIn(want, hand[1])
        self.assertIn("6 min per turn", took[1])
        self.assertIn("slowest: 12 minlongest 2 h 9 min", took[1])
        self.assertIn("$2.08 per turn", cost[1])

    def test_web_map_page_unknown_is_not_measured_and_unused_is_idle(self):
        got = page("""await P.mount(host);
const cls = (id) => node(id).className, out = { ve: cls("ve"), eureka: cls("eureka"), lab: cls("lab"), builder: cls("builder"), face: node("eureka").textContent, lines: lines() };
node("ve").click(); out.ve_side = side(); node("reviewer").click(); out.rev = side();
key("What the map shows:cost").click(); out.orch = node("orchestrator").textContent;
return out;""", c=counts({"role.orchestrator": {"count": 2, "handovers": 3}}))
        self.assertIn("is-used", got["ve"])                     # no count for it: what the file says
        self.assertIn("is-idle", got["eureka"])
        self.assertIn("is-idle", got["builder"])
        self.assertIn("is-planned", got["lab"])
        self.assertIn("not used", got["face"])
        self.assertIn("From Ve to Orchestrator: not measured", got["lines"])
        self.assertIn("From Builder to Mast: 0 lab calls", got["lines"])
        self.assertIn("not measuredmessages", got["ve_side"])
        self.assertIn("–each review", got["rev"])               # none happened: no time, and not a 0 either
        self.assertEqual(got["orch"], "Orchestratornot measured")

    def test_web_map_page_a_part_that_worked_is_not_idle(self):
        """`count` 0 beside other work (hand-overs, a run over midnight, red results) is a used part."""
        got = page("""await P.mount(host);
const ids = ["orchestrator", "builder", "merge_queue", "reviewer", "gate", "eureka"], out = [ids.map((i) => node(i).className.match(/is-(\\w+)/)[1])];
out.push(node("merge_queue").textContent); node("builder").click(); out.push(side());
key("What the map shows:time").click(); out.push(node("orchestrator").textContent);
key("What the map shows:cost").click(); out.push(node("orchestrator").textContent);
const old = JSON.parse(JSON.stringify(server.doc.counts)); for (const k of Object.keys(old.roles)) delete old.roles[k].used;
out.push(M.stateOf({ counts: "role.gate" }, old), M.stateOf({ counts: "role.gate", state: "planned" }, old));
return out;""", c=counts({"role.orchestrator": {"handovers": 1}, "role.builder": {"seconds": 9000, "usd": 2.0},
                         "role.merge_queue": {"red": 1}, "role.reviewer": {"used": True}, "role.gate": {"used": None}}))
        self.assertEqual(got[0], ["used", "used", "used", "used", "used", "idle"])     # the gate: not known, so not "not used"
        self.assertEqual(got[1], "Merge queue0 green runs, 1 red")
        self.assertNotIn("not used", got[2])
        self.assertEqual(got[3], "Orchestrator1 hand-over, 0 answers")     # no answer, so no time: its hand-overs
        self.assertEqual(got[4], "Orchestratornot measured")
        self.assertEqual(got[5:], ["idle", "planned"])           # numbers without `used`: the count says it

    def test_web_map_page_a_poll_keeps_the_plan_list(self):
        got = page("""await P.mount(host); key("Time range:plan").click(); await wait(); await wait();
const tick = async () => { const [id, [f]] = [...timers.entries()][0]; timers.delete(id); f(); await wait(); await wait(); await wait(); };
const s = key("plan"), o = s.childNodes[0], sub = texts("map-sub")[0]; s.focus();
server.doc.counts.since -= 86400; await tick();
const out = [key("plan") === s, s.childNodes[0] === o, s.isConnected !== false, texts("map-sub")[0] !== sub, doc.activeElement === s];
s.value = "p2"; s.dispatch("change"); await wait(); await wait();
server.doc.plans.unshift({ id: "p3", title: "New" }); await tick();
out.push(key("plan") === s, s.childNodes.map((x) => x.textContent), s.value);
key("Time range:today").click(); await wait(); out.push(key("plan") === undefined);
key("Time range:plan").click(); await wait(); await wait(); out.push(key("plan").value); return out;""")
        self.assertEqual(got, [True] * 6 + [["New", "Plan <b>1</b>", "Two"], "p2", True, "p2"])

    def test_web_map_page_marks_the_slowest_with_its_numbers(self):
        body = "await P.mount(host); return [texts('slow'), lines().filter((x) => /slowest/i.test(x)), texts('map-legend')[0]];"
        slow, label, legend = page(body, c=counts(BUSY, "question"))
        self.assertEqual(label, ["From Builder to Orchestrator: 1 question. The slowest connection"])
        self.assertIn("Slowest wait in this range: a worker's question waits 12 min for its answer, the longest 23 min.", legend)
        self.assertEqual(page(body)[:2], [[], []])              # nothing waited: nothing is marked

    def test_web_map_page_details_of_a_part(self):
        got = page("""await P.mount(host);
node("builder").click();
return [side(), node("builder").getAttribute("aria-pressed"), node("orchestrator").getAttribute("aria-pressed"), host.findAll((e) => e.tagName === "CODE").map((e) => e.textContent)];""", c=counts(BUSY))
        for want in ("Builder", "Writes code and tests", "5 h 22 minof work", "$77.05plan value, at least", "May not", "Merge, push",
                     "Runs on", "Change it here", "What to improve next", "A turn cost $2.08 on average"):
            self.assertIn(want, got[0])
        self.assertEqual(got[1:], ["true", "false", ["ccbridge/contract.py", "ccbridge/orchestrator_rules/src/60-worker.md"]])

    def test_web_map_page_advice_follows_the_numbers(self):
        def advice(median, longest, n=3):
            return page("return M.advice(server.doc.map.nodes.find((n) => n.id === 'orchestrator'), server.doc.counts);", c=counts({
                "link.question": {"count": n, "median": median, "longest": longest}, "role.orchestrator": {"count": n, "handovers": 9}}))
        self.assertIn("waited 12 min for an answer, once 23 min", advice(720, 1396))
        self.assertIn("one worker waited 23 min", advice(60, 1396))
        self.assertIn("Answers came after 1 min", advice(60, 100))
        self.assertIn("No question was answered", advice(None, None, 0))

    def test_web_map_page_ranges_and_one_plan(self):
        got = page("""await P.mount(host);
key("Time range:7d").click(); await wait(); await wait();
key("Time range:plan").click(); await wait(); await wait();
const s = key("plan"), titles = s.childNodes.map((o) => o.textContent);
s.value = "p2"; s.dispatch("change"); await wait(); await wait();
return [server.asked, titles, [...timers.values()].map((t) => t[1])];""")
        self.assertEqual(got[0], ["/api/map.json?range=today", "/api/map.json?range=7d", "/api/map.json?range=plan", "/api/map.json?range=plan&plan=p2"])
        self.assertEqual(got[1], ["Plan <b>1</b>", "Two"])      # text, never markup
        self.assertEqual(got[2], [10000])                       # one timer, whatever was clicked

    def test_web_map_page_keeps_focus_and_still_nodes_between_polls(self):
        got = page("""await P.mount(host);
const tick = async () => { const [id, [f]] = [...timers.entries()][0]; timers.delete(id); f(); await wait(); await wait(); await wait(); };
node("gate").focus(); const same = node("gate"); doc.mutations = 0; await tick();
const still = [doc.mutations, node("gate") === same];
Object.assign(server.doc.counts.roles.gate, { count: 4, passed: 4, used: true }); await tick();
return [still, doc.activeElement === node("gate"), node("gate").textContent];""")
        self.assertEqual(got[0], [0, True])
        self.assertEqual(got[1:], [True, "Gate4 passed, 0 failed"])

    def test_web_map_page_failure_keeps_the_numbers_and_unmount_ends_everything(self):
        got = page("""await P.mount(host);
const tick = async () => { const [id, [f]] = [...timers.entries()][0]; timers.delete(id); f(); await wait(); await wait(); await wait(); };
server.status = 0; await tick(); const err = host.byClass("map-err")[0], a = [err.textContent, err.hidden, host.byClass("map-node").length];
server.status = 200; await tick(); a.push(host.byClass("map-err")[0].hidden);
P.unmount(); a.push(timers.size, host.childNodes.length, (doc.listeners.visibilitychange || []).length);
await P.mount(host); a.push(host.byClass("map-node").length); return a;""")
        self.assertEqual(got, ["The board does not answer. Trying again.", False, 13, True, 0, 0, 0, 13])

    def test_web_map_page_is_a_list_on_a_phone(self):
        got = page("""size = [366, 700]; await P.mount(host); node("gate").click();
const li = node("gate").parentNode;
return [host.byClass("map-line").length, host.byClass("map-node").length, li.textContent];""", c=counts(BUSY))
        self.assertEqual(got[:2], [0, 13])
        self.assertIn("to Builder0 sent back", got[2])
        self.assertIn("What to improve next", got[2])           # the details open under the chosen part

    def test_web_map_page_texts(self):
        got = page("""return [[0, 0.3, 42, 90, 5940, 7760, 86400 * 3].map(M.duration), [0, 950, 1500, 61600000, 999999].map(M.big),
  M.say("{link.back.count} result(|s) (was|were) wrong", server.doc.counts), M.phrases(["<img src=x>"], server.doc.counts),
  ["opus", "sonnet", "fable"].map((m) => M.tight("{usd}", server.doc.counts, "builder." + m))];""",
                   c=counts({"link.back": {"count": 1}, "builder.opus": {"usd": 74.2}, "builder.sonnet": {"usd": 0.3}, "builder.fable": {"count": 1, "usd": 0}}))
        self.assertEqual(got, [["0 s", "under 1 s", "42 s", "2 min", "99 min", "2 h 9 min", "3 days"],
                               ["0", "950", "1.5k", "61.6M", "1M"], "1 result was wrong", ["<img src=x>"],
                               ["$74", "<$1", "$0"]])

    def test_web_map_page_a_working_model_has_no_zero_time(self):
        got = page("""return ["opus", "sonnet"].map((m) => ["seconds", "usd", "tokens"].map((f) => M.tight("{" + f + "}", server.doc.counts, "builder." + m)));""",
                   c=counts({"builder.opus": {"count": 0, "used": True}, "builder.sonnet": {"count": 0, "used": False}}))
        self.assertEqual(got, [["?", "?", "?"], ["0", "0", "0"]])

    def test_web_map_page_a_lower_bound_is_not_under_a_dollar(self):
        got = page("""return ["opus", "sonnet", "fable"].map((m) => [M.tight("{usd}", server.doc.counts, "builder." + m), M.say("{usd}", server.doc.counts, "builder." + m)]);""",
                   c=counts({"builder.opus": {"count": 2, "usd": 0.3, "partial": True}, "builder.sonnet": {"count": 2, "usd": 0.004, "partial": True},
                             "builder.fable": {"count": 2, "usd": 0.3}}))
        self.assertEqual(got, [["$0.30+", "at least $0.30"], ["$0.00+", "at least $0.00"], ["<$1", "$0.30"]])

    def test_web_map_page_map_built_two_nodes_in_both_settings(self):
        body = """await P.mount(host);
return ["postgresql", "langfuse"].map((i) => { node(i).click(); return [node(i).className.match(/is-(\\w+)/)[1], node(i).textContent, side()]; });"""
        for cfg, states in (({}, ["idle", "idle"]), ({"store": "on"}, ["used", "idle"]),
                            ({"traces_otlp_url": "http://127.0.0.1:47318"}, ["idle", "used"])):
            with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": d}), \
                    mock.patch.object(tasks, "on", return_value=False):         # no server here: counted from the files
                with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as fh:
                    json.dump(cfg, fh)
                real = mapfacts.map_counts(0, 1, d)
            got = page(body, c=real)
            self.assertEqual([x[0] for x in got], states, cfg)
            for state, face, detail in got:
                self.assertEqual("not used" in face, state == "idle", face)
                self.assertEqual("Built, not used in this range" in detail, state == "idle", detail)
                for bad in ("planned", "47318"):
                    self.assertNotIn(bad, (face + detail).lower())

    def test_web_map_page_counts_have_the_real_shape(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("CCBRIDGE_HOME")
            os.environ["CCBRIDGE_HOME"] = d
            try:
                real = mapfacts.map_counts(0, 1, d)
            finally:
                if old is None:
                    del os.environ["CCBRIDGE_HOME"]
                else:
                    os.environ["CCBRIDGE_HOME"] = old
        fake = counts()
        self.assertEqual(set(real), set(fake))
        for part in ("roles", "models", "builder"):
            self.assertEqual({k: set(v) for k, v in real[part].items()}, {k: set(v) for k, v in fake[part].items()})
        for name in mapfacts.NAMES:                             # every promised count is delivered
            a, b, *f = name.split(".")
            row = real["total"] if a == "total" else next(x for x in real["links"] if x["id"] == b) if a == "link" else \
                real[{"role": "roles", "model": "models"}.get(a, a)][b]
            self.assertIn(f[0] if f else b, row, name)


if __name__ == "__main__":
    unittest.main()
