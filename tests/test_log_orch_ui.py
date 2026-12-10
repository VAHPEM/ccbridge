# -*- coding: utf-8 -*-
"""The Log tab's "Orchestrators" stream (ccbridge/web/logs.js, fake DOM / server / timers of
tests/fixtures/webboard/harness.js) fed with what the real server code answers (logorch via logread in a hermetic
CCBRIDGE_HOME): the stream and its keys on the left, a message row = time, urgent mark, from -> to, a thread mark
with the parent's first words, system messages styled apart, text only (hostile text stays text), long text clamped
behind "expand", the level choice "urgent", the skipped count, and no input or send control anywhere."""
import json
import re
import unittest

import pytest

from test_log_orch_api import msg
from test_log_tab_ui import LOGS_JS, NODE, _enc, run_node
from test_web_board import code_only

from ccbridge import logorch, logread

XSS = '<img src=x onerror="alert(1)"><script>alert(2)</script><a href="javascript:alert(3)">x</a>'
LONG = "word " * 200


@pytest.fixture
def data(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    (h / "orch").mkdir(parents=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    logorch._index.clear()
    lines = [msg(1, text="please hold the mac-desktop resource until the merge queue ran"),
             msg(2, frm="beta/p2", to=["alpha/p1", "repo:gamma"], re="m-20261210T000000-000001", urgent=True,
                 text=XSS),
             "not json",
             msg(3, frm="ccbridge", to=["all"], kind="system", text="lock mac-desktop granted to alpha/p1"),
             msg(4, frm="app:shop", to=["alpha/eureka"], text=LONG)]
    (h / "orch" / "messages.jsonl").write_text("".join(x + "\n" for x in lines))
    routes = {"/api/term/logs": logread.index(),
              "/api/term/logs/orch/all": logread.query("orch", "all"),
              "/api/term/logs/orch/all?level=urgent": logread.query("orch", "all", level="urgent"),
              "/api/term/logs/orch/all?by=" + _enc("app:"): logread.query("orch", "all", by="app:")}
    return {"routes": routes}


def node(body, data):
    pre = """
      const L = require(%s);
      const D = %s;
      const mk = () => {
        const doc = H.makeDoc();
        const routes = {};
        for (const [k, v] of Object.entries(D.routes)) routes[k] = { status: 200, body: v };
        const srv = H.makeServer(routes);
        const timers = H.makeTimers();
        const lg = L.createLogs({ document: doc, fetch: srv.fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
        doc.body.append(lg.host);
        const paths = () => srv.log.map((x) => x.path);
        const rows = () => lg.host.byClass("lgrow");
        const btn = (t) => lg.host.findAll((e) => e.tagName === "BUTTON" && e.textContent === t)[0];
        return { doc, srv, lg, paths, rows, btn };
      };
    """ % (json.dumps(LOGS_JS), json.dumps(data))
    return run_node(pre + body)


def test_log_orch_ui_static_no_send_path():
    js = code_only(open(LOGS_JS, encoding="utf-8").read())
    for pat in (r"textarea", r'"form"', r"POST", r"method\s*:", r"\bbody\s*:", r"[Ss]end\b", r"contenteditable",
                r"innerHTML", r"insertAdjacent"):
        assert re.search(pat, js) is None, pat
    assert re.findall(r'el\("input"', js) == ['el("input"', 'el("input"']          # the two search filters only
    fn = js[js.index("function orchRow"):js.index("function drawList")]
    assert "setAttribute(\"href\"" not in fn and "textContent" not in fn            # all through el(): textContent


@unittest.skipIf(NODE is None, "node not installed")
def test_log_orch_ui_rows_thread_urgent_system_text_only(data):
    out = node("""
      const m = mk();
      m.lg.show("orch", "all"); await H.settle();
      const side = m.lg.host.byClass("lgnav")[0];                 // the stream dropdowns on top (was the left column)
      const heads = m.lg.host.byClass("lgdbtn").map((e) => e.textContent);
      const links = side.findAll((e) => e.tagName === "A").map((a) => [a.textContent, a.getAttribute("href")]);
      const rows = m.rows().map((r) => [r.className, r.textContent]);
      const text = (cls) => m.lg.host.byClass(cls).map((e) => e.textContent);
      const first = {from: text("lgfrom"), to: text("lgto"), re: text("lgre"), marks: text("lgmark"),
                     xss: text("lgtext").filter((s) => s.includes("<img")), status: text("lgstatus")};
      const tags = m.doc.body.findAll((e) => ["IMG", "SCRIPT", "A", "IFRAME", "TEXTAREA", "FORM"].includes(e.tagName)
        && !side.findAll((x) => x === e).length).map((e) => e.tagName);
      const inputs = m.lg.host.findAll((e) => e.tagName === "INPUT").map((e) => [e.getAttribute("type"), e.placeholder]);
      const buttons = m.lg.host.findAll((e) => e.tagName === "BUTTON" && !e.hasClass("lgdbtn")).map((e) => e.textContent);
      const editable = m.lg.host.findAll((e) => e.getAttribute("contenteditable") !== null && e.getAttribute("contenteditable") !== undefined).length;
      const cut = text("lgtext").map((s) => s.length);
      m.btn("expand").click();
      const full = text("lgtext").map((s) => s.length);
      const sel = m.lg.host.findAll((e) => e.tagName === "SELECT")[0];
      const levels = sel.childNodes.map((o) => [o.getAttribute("value"), o.textContent]);
      sel.value = "urgent"; sel.dispatch("change"); await H.settle();
      const urgent = [m.paths().slice(-1)[0], m.rows().map((r) => r.textContent)];
      sel.value = ""; m.lg.host.findAll((e) => e.tagName === "INPUT")[0].value = "app:";
      m.lg.host.findAll((e) => e.tagName === "INPUT")[0].dispatch("change"); await H.settle();
      const byApp = [m.paths().slice(-1)[0], m.rows().length];
      m.lg.show("claude", "0123456789ab");
      const claudeLevels = sel.childNodes.map((o) => o.getAttribute("value"));
      return Object.assign(first, {heads, links, rows, tags, inputs, buttons, editable, cut, full, levels, urgent,
                                   byApp, claudeLevels});
    """, data)
    assert out["heads"] == ["Claude ▾", "Mast ▾", "Orchestrators · all messages ▾"]
    links = dict(out["links"])
    assert links["all messages4"] == "#/logs/orch/all" and links["apps1"] == "#/logs/orch/app"
    assert {n for n in links if n.startswith(("alpha", "beta", "gamma"))} == {"alpha3", "beta2", "gamma1"}
    classes = [c for c, _t in out["rows"]]
    assert classes == ["lgrow lgo", "lgrow lgo lgsys", "lgrow lgo lgurg", "lgrow lgo"]
    assert out["from"] == ["app:shop", "ccbridge", "beta/p2", "alpha/p1"]
    assert out["to"] == ["alpha/eureka", "all", "alpha/p1, repo:gamma", "beta/p2"]
    assert out["marks"] == ["system", "URGENT"]
    assert out["re"] == ["↳ re alpha/p1: please hold the mac-desktop resource until the merge queue…"]
    assert all(" → " in t for _c, t in out["rows"])
    assert out["xss"] == [XSS] and out["tags"] == []
    assert out["inputs"] == [["search", "from"], ["search", "search"]]
    assert sorted(out["buttons"]) == ["Refresh", "expand"] and out["editable"] == 0
    assert out["cut"][0] == 301 and out["full"][0] == len(LONG)
    assert out["levels"] == [["", "all messages"], ["urgent", "urgent"]]
    assert out["urgent"][0] == "/api/term/logs/orch/all?level=urgent"
    assert len(out["urgent"][1]) == 1 and "URGENT" in out["urgent"][1][0]
    assert out["byApp"] == ["/api/term/logs/orch/all?by=app%3A", 1]
    assert out["claudeLevels"] == ["", "info", "warn", "error"]
    assert out["status"][0].startswith("4 lines, 1 unreadable skipped")


def test_log_orch_ui_data_shapes_match_the_page(data):
    page = data["routes"]["/api/term/logs/orch/all"]
    assert {"lines", "older", "name", "skipped"} <= set(page) and page["skipped"] == 1
    reply = next(r for r in page["lines"] if r.get("re"))
    assert {"id", "at", "from", "to", "more_to", "re", "re_from", "re_text", "urgent", "kind", "text"} <= set(reply)
    assert not any(k.startswith("_") for r in page["lines"] for k in r)
