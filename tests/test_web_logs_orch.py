# -*- coding: utf-8 -*-
"""The Log tab's Orchestrators page (ccbridge/web/logs.js on the fake DOM / server / timers of
tests/fixtures/webboard/harness.js), fed with what the real server code answers (logorch via logread in a hermetic
CCBRIDGE_HOME): the "who is doing what" table on top, one row per conversation (heads-up / message, participants,
subject, count, "waiting for a reply from"), a click opens the whole thread oldest first and closes it again,
hostile text stays text, long text behind "expand", the pager, and no send control anywhere."""
import json
import unittest

import pytest

from test_log_orch_api import msg, now_ts
from test_log_tab_ui import LOGS_JS, NODE, _enc, run_node

from ccbridge import logorch, logread, logwho

XSS = '<img src=x onerror="alert(1)"><script>alert(2)</script><a href="javascript:alert(3)">x</a>'
LONG = "word " * 200


def mid(i):
    return f"m-20261210T000000-{i:06x}"


WHO = [{"name": "app:alpha", "identity": "app:alpha", "repo": "shop", "alive": True, "seen": "2m ago",
        "last_seen": 1.0, "status": XSS, "plans": ["t1211-000000-plan · the plan"],
        "waits": ["t1211-000001-x · x: waits for a job slot", "t1211-000002-y · y: 2 open questions"]},
       {"name": "shop/p2", "identity": "shop/p2", "repo": "shop", "alive": False, "seen": "", "last_seen": None,
        "status": "", "plans": [], "waits": []}]


def serve(home, monkeypatch, lines, extra=()):
    """Write the store; -> {url: the real answer} for the index, page 1 and each of `extra` ((url query, kwargs))."""
    d = home / "orch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "messages.jsonl").write_text("".join(x + "\n" for x in lines))
    logorch._index.clear()
    logorch._threads.clear()
    monkeypatch.setattr(logwho, "who_table", lambda now=None: WHO)
    routes = {"/api/term/logs": logread.index(), "/api/term/logs/orch/all": logread.query("orch", "all")}
    for qs, kw in extra:
        routes["/api/term/logs/orch/all" + qs] = logread.query("orch", "all", **kw)
    return routes


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    return h


@pytest.fixture
def data(home, monkeypatch):
    lines = [msg(1, text="please hold the mac-desktop resource\nuntil the merge queue ran", needs_reply=["beta/p2"],
                 ts=now_ts(50)),
             msg(2, frm="beta/p2", to=["alpha/p1", "repo:gamma"], re=mid(1), urgent=True, text=XSS, ts=now_ts(40)),
             "not json",
             msg(3, frm="ccbridge", to=["all"], kind="system", subject="<b>collide</b> on shop/a.py", text="heads-up",
                 ts=now_ts(30)),
             msg(4, frm="app:shop", to=["alpha/eureka"], text=LONG, ts=now_ts(20)),
             msg(5, frm="alpha/p1", to=["beta/p2"], re=mid(2), text="ok, after you", ts=now_ts(10))]
    return {"routes": serve(home, monkeypatch, lines, [("?level=urgent", {"level": "urgent"}),
                                                       ("?thread=" + mid(1), {"thread": mid(1)}),
                                                       ("?thread=" + mid(4), {"thread": mid(4)})])}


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
        const rows = () => lg.host.byClass("lgth");
        const text = (cls) => lg.host.byClass(cls).map((e) => e.textContent);
        const btn = (t) => lg.host.findAll((e) => e.tagName === "BUTTON" && e.textContent === t)[0];
        return { doc, srv, lg, paths, rows, text, btn };
      };
    """ % (json.dumps(LOGS_JS), json.dumps(data))
    return run_node(pre + body)


@unittest.skipIf(NODE is None, "node not installed")
def test_orchlog_ui_who_table_and_conversation_rows(data):
    out = node("""
      const m = mk();
      m.lg.show("orch", "all"); await H.settle();
      m.lg.host.byClass("lgwhosum")[0].click(); m.lg.host.byClass("lgwhoall")[0].click();   // collapsed by default
      const tab = m.lg.host.byClass("lgwhotab")[0];
      const cells = tab.findAll((e) => e.tagName === "TR").map((tr) => tr.childNodes.map((c) => c.textContent));
      const rows = m.rows().map((r) => [r.className, r.getAttribute("aria-expanded")]);
      return { cells, rows, subj: m.text("lgsubj"), people: m.text("lgfrom").slice(2), marks: m.text("lgmark"),
               count: m.text("lgcount"), wait: m.text("lgwait"), status: m.text("lgstatus"),
               title: tab.findAll((e) => e.tagName === "TD")[0].getAttribute("title") };
    """, data)
    assert out["cells"][0] == ["Orchestrator", "Repo", "Open plans", "Status", "Waits for", "Last seen", "Alive"]
    assert out["cells"][1] == ["app:alpha", "shop", "t1211-000000-plan · the plan", XSS,
                               "t1211-000001-x · x: waits for a job slot; t1211-000002-y · y: 2 open questions",
                               "2m ago", "alive"]
    assert out["cells"][2] == ["shop/p2", "shop", "-", "-", "-", "never", "not alive"] and out["title"] == "app:alpha"
    assert [c for c, _e in out["rows"]] == ["lgrow lgth lgurg", "lgrow lgth"]   # newest activity first; notices hidden
    assert {e for _c, e in out["rows"]} == {"false"}
    assert out["subj"] == ["please hold the mac-desktop resource", LONG.strip()[:119] + "…"]
    assert out["people"][:2] == ["alpha · pane 1, beta · pane 2, everyone on gamma", "app chat · shop, Eureka · alpha"]
    assert out["marks"] == ["URGENT"]
    assert out["count"] == [" · 3 messages", " · 1 message"]
    assert out["wait"] == []                                             # beta/p2 replied in the thread
    assert out["status"][0].startswith("2 conversations, 1 unreadable skipped")


@unittest.skipIf(NODE is None, "node not installed")
def test_orchlog_ui_open_a_thread_escaped_and_close(data):
    out = node("""
      const m = mk();
      m.lg.show("orch", "all"); await H.settle();
      m.rows()[0].click(); await H.settle();
      const box = m.lg.host.byClass("lgthread")[0];
      const inBox = (cls) => box.byClass(cls).map((e) => e.textContent);
      const opened = { path: m.paths().slice(-1)[0], box: m.lg.host.byClass("lgthread").length,
        from: inBox("lgfrom"), to: inBox("lgto"), re: inBox("lgre"), texts: inBox("lgtext"), exp: m.rows()[0].getAttribute("aria-expanded"),
        tags: m.doc.body.findAll((e) => ["IMG", "SCRIPT", "A", "IFRAME"].includes(e.tagName)
          && !m.lg.host.byClass("lgnav")[0].findAll((x) => x === e).length).map((e) => e.tagName) };
      await m.lg.refresh(); await H.settle();                            // a poll keeps it open (ETag: 304)
      const kept = m.lg.host.byClass("lgthread").length;
      m.rows()[0].click(); await H.settle();
      const closed = m.lg.host.byClass("lgthread").length;
      m.rows()[1].click(); await H.settle();
      const cut = m.text("lgtext").map((s) => s.length);
      m.btn("expand").click();
      const full = m.text("lgtext").map((s) => s.length);
      return { opened, kept, closed, cut, full };
    """, data)
    o = out["opened"]
    assert o["path"] == "/api/term/logs/orch/all?thread=" + _enc(mid(1)) and o["box"] == 1 and o["exp"] == "true"
    assert o["from"] == ["alpha · pane 1", "beta · pane 2", "alpha · pane 1"]                 # oldest first
    assert o["to"] == ["beta · pane 2", "alpha · pane 1, everyone on gamma", "beta · pane 2"]
    assert o["re"] == []                                                 # each answers the message directly above
    assert o["texts"] == ["please hold the mac-desktop resource\nuntil the merge queue ran", XSS, "ok, after you"]
    assert o["tags"] == []
    assert out["kept"] == 1 and out["closed"] == 0
    assert out["cut"] == [301] and out["full"] == [len(LONG)]


@unittest.skipIf(NODE is None, "node not installed")
def test_orchlog_ui_no_send_control_and_level_filter(data):
    out = node("""
      const m = mk();
      m.lg.show("orch", "all"); await H.settle();
      m.rows()[0].click(); await H.settle();
      const inputs = m.lg.host.findAll((e) => e.tagName === "INPUT").map((e) => [e.getAttribute("type"), e.placeholder]);
      const bad = m.lg.host.findAll((e) => ["TEXTAREA", "FORM"].includes(e.tagName)
        || (e.getAttribute("contenteditable") !== null && e.getAttribute("contenteditable") !== undefined)).length;
      const buttons = m.lg.host.findAll((e) => e.tagName === "BUTTON" && !e.hasClass("lgdbtn")).map((e) => e.textContent);
      const methods = m.srv.log.map((x) => (x.opts && x.opts.method) || "GET");
      const sel = m.lg.host.findAll((e) => e.tagName === "SELECT")[0];
      sel.value = "urgent"; sel.dispatch("change"); await H.settle();
      return { inputs, bad, buttons, methods: [...new Set(methods)], urgent: [m.paths().filter((p) => p.includes("level")), m.rows().length] };
    """, data)
    assert out["inputs"] == [["search", "from"], ["search", "search"]] and out["bad"] == 0
    assert sorted(out["buttons"]) == ["Refresh", "show automatic notices", "▸ Who is doing what · 1 alive"]
    assert out["methods"] == ["GET"]
    assert out["urgent"] == [["/api/term/logs/orch/all?level=urgent"], 1]


@unittest.skipIf(NODE is None, "node not installed")
def test_orchlog_ui_pager_pages_of_conversations(home, monkeypatch):
    lines = [msg(i, frm=f"r{i % 3}/p1", to=["x/p1"], ts=now_ts(1000 - i)) for i in range(120)]
    routes = serve(home, monkeypatch, lines)
    start = routes["/api/term/logs/orch/all"]["start"]                 # pages 2..N go by page 1's anchor (review F1)
    anchor = "?cursor=" + start.replace(":", "%3A") + "&page="
    for n in (2, 3):
        routes["/api/term/logs/orch/all" + anchor + str(n)] = logread.query("orch", "all", start, number=n)
    out = node("""
      const m = mk();
      m.lg.show("orch", "all"); await H.settle();
      const pg = () => m.lg.host.byClass("lgpager")[0].childNodes.map((b) => [b.textContent, b.getAttribute("aria-current")]);
      const first = [m.rows().length, pg()];
      m.btn("Next ›").click(); await H.settle();
      const second = [m.paths().slice(-1)[0], m.rows().length, m.text("lgsubj")[0]];
      m.btn("3").click(); await H.settle();
      const third = [m.paths().slice(-1)[0], m.rows().length, m.btn("Next ›").getAttribute("disabled")];
      return { first, second, third };
    """, {"routes": routes})
    assert out["first"][0] == 50
    assert out["first"][1] == [["‹ Previous", None], ["1", "page"], ["2", None], ["3", None], ["Next ›", None]]
    assert out["second"] == ["/api/term/logs/orch/all" + anchor + "2", 50, "hello 69"]
    assert out["third"] == ["/api/term/logs/orch/all" + anchor + "3", 20, ""]
