# -*- coding: utf-8 -*-
"""The Orchestrators stream is paged like the Claude and Mast streams: the server answers one page of conversations
(PAGE per page, "page" / "pages" / "total" / "per_page", pages 1..20, never every message), logs.js draws the same
pager ("‹ Previous 1 2 3 Next ›"), and the address keeps the page (`#/logs/orch/<key>?page=N`). The route keys
`#/logs/orch/all`, `#/logs/orch/app` and the per-repo keys keep working: tested through the real router
(board.js + board_model.js on the fake DOM of tests/fixtures/webboard/harness.js), not only logs.js alone."""
import json
import unittest

import pytest

from test_log_orch_api import msg, now_ts
from test_log_tab_ui import LOGS_JS, NODE, run_node
from test_web_logs_orch import serve

from ccbridge import logorch, logread


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    return h


def lines():
    out = [msg(i, frm=f"r{i % 3}/p1", to=["x/p1"], ts=now_ts(1000 - i)) for i in range(120)]
    out += [msg(1000 + i, frm=f"r{i % 3}/p1", to=["x/p1"], re=f"m-20261210T000000-{i:06x}", text="reply " * 50)
            for i in range(120)]
    out += [msg(5000, frm="app:shop", to=["r1/p1"], text="from an app")]
    return out


def test_orchlog_pager_server_pages_like_the_other_streams(home, monkeypatch):
    serve(home, monkeypatch, lines())
    p1, p3 = logread.query("orch", "all"), logread.query("orch", "all", number=3)
    assert (p1["page"], p1["pages"], p1["total"], p1["per_page"]) == (1, 3, 121, logread.PAGE)
    assert len(p1["lines"]) == logread.PAGE and len(p3["lines"]) == 21
    seen = [r["id"] for n in (1, 2, 3) for r in logread.query("orch", "all", number=n)["lines"]]
    assert len(seen) == len(set(seen)) == 121                         # every conversation once, none twice
    assert p1["older"] is None and logorch.ANCHOR_RE.fullmatch(p1["start"])   # page 1's anchor, sent for pages 2..N
    seen = [r["id"] for n in (1, 2, 3) for r in logread.query("orch", "all", p1["start"], number=n)["lines"]]
    assert len(seen) == len(set(seen)) == 121                         # anchored: the same pages
    for bad in ("messages@1|0|0", "orch:xyz", "orch:" + "0" * 17):
        with pytest.raises(logread.BadRequest, match="bad cursor"):
            logread.query("orch", "all", bad, number=2)
    for bad in (0, 21, "2"):
        with pytest.raises(logread.BadRequest, match="bad page"):
            logread.query("orch", "all", number=bad)
    assert logread.query("orch", "all", number=4)["lines"] == []


def test_orchlog_pager_stable_when_messages_arrive(home, monkeypatch):
    """Review F1: pages 2..N sent with page 1's "start" keep page 1's order: a new conversation and a reply to a
    page-2 conversation arriving between two page loads repeat or skip none."""
    old = [msg(i, ts=now_ts(1000 - i)) for i in range(2 * logread.PAGE)]
    serve(home, monkeypatch, old)
    p1 = logread.query("orch", "all")
    ids1 = [r["id"] for r in p1["lines"]]
    live2 = [r["id"] for r in logread.query("orch", "all", number=2)["lines"]]
    with open(home / "orch" / "messages.jsonl", "a") as f:
        f.write(msg(9000, ts=now_ts()) + "\n")                                      # a new conversation
        f.write(msg(9001, re=live2[5], ts=now_ts()) + "\n")                         # a reply lifts a page-2 one
    p2 = logread.query("orch", "all", p1["start"], number=2)
    ids2 = [r["id"] for r in p2["lines"]]
    assert ids2 == live2 and not set(ids1) & set(ids2)                  # none twice, none skipped
    assert len(set(ids1 + ids2)) == 2 * logread.PAGE and p2["start"] == p1["start"]
    assert next(r for r in p2["lines"] if r["id"] == live2[5])["count"] == 1      # as of the anchor
    assert [r["id"] for r in logread.query("orch", "all", number=2)["lines"]] == live2   # by number: last page 1's
    logorch._threads.pop("last")                                       # no page 1 answered since: the live order
    unanchored = [r["id"] for r in logread.query("orch", "all", number=2)["lines"]]
    assert unanchored != live2                                         # without the anchor the order moved (the bug)
    fresh = logread.query("orch", "all")
    assert fresh["start"] != p1["start"] and fresh["lines"][0]["id"] in (live2[5], msg_id(9000))


def msg_id(i):
    return f"m-20261210T000000-{i:06x}"


def test_orchlog_pager_page_never_holds_every_message(home, monkeypatch):
    serve(home, monkeypatch, lines())
    raw = json.dumps(logread.query("orch", "all"))
    assert '"messages"' not in raw and raw.count("reply reply") <= 50 * 60      # rows only: a preview's first line, cut
    assert all(len(r["preview"]["text"]) <= logorch.SUBJECT_MAX for r in json.loads(raw)["lines"] if r["preview"])
    assert len(raw) < 50 * 1024
    t = logread.query("orch", "all", thread="m-20261210T000000-000005")["thread"]
    assert [m["text"][:5] for m in t["messages"]] == ["hello", "reply"]        # one thread asked for: its messages
    with pytest.raises(logread.BadRequest):
        logread.query("orch", "all", cursor="messages@1|0|0")


@unittest.skipIf(NODE is None, "node not installed")
def test_orchlog_pager_route_keys_and_url_page_through_the_real_router(home, monkeypatch):
    routes = serve(home, monkeypatch, lines(), [("?page=2", {"number": 2}), ("?page=3", {"number": 3})])
    r1 = logorch.key_of("r1")
    routes["/api/term/logs/orch/app"] = logread.query("orch", "app")
    routes["/api/term/logs/orch/" + r1] = logread.query("orch", r1)
    out = run_node("""
      const L = require(%s);
      const D = %s;
      const t = await H.boot({ hash: "#/", logs: L });
      for (const [k, v] of Object.entries(D.routes)) t.routes[k] = { status: 200, body: v };
      t.doc.defaultView = t.win;                       // what a browser's document has
      const P = (h) => { const r = B.parseRoute(h); return [r.view, r.logStream, r.logKey]; };
      const parsed = ["#/logs/orch/all", "#/logs/orch/app", "#/logs/orch/" + D.r1, "#/logs/orch/all?page=3",
                      "#/logs/orch/app?page=2"].map(P);
      const last = () => t.srv.log.map((x) => x.path).filter((p) => p.startsWith("/api/term/logs/orch")).slice(-1)[0];
      const page = t.$("page");
      const rows = () => page.byClass("lgth").length;
      const btn = (s) => page.findAll((e) => e.tagName === "BUTTON" && e.textContent === s)[0];
      await t.go("#/logs/orch/all?page=2");            // a reload / a pasted link on page 2
      const deep = [last(), rows(), t.win.location.hash, page.byClass("lgpager").length];
      btn("Next ›").click(); await t.settle();
      const next = [last(), t.win.location.hash, rows()];
      btn("‹ Previous").click(); await t.settle();
      btn("‹ Previous").click(); await t.settle();
      const back = [last(), t.win.location.hash];
      await t.go("#/logs/orch/app");
      const app = [last(), t.win.location.hash, rows()];
      await t.go("#/logs/orch/" + D.r1);
      const repo = [last(), rows()];
      await t.go("#/logs/orch/all");
      const all = [last(), t.win.location.hash, rows()];
      return { parsed, deep, next, back, app, repo, all };
    """ % (json.dumps(LOGS_JS), json.dumps({"routes": routes, "r1": r1})))
    assert out["parsed"] == [["logs", "orch", "all"], ["logs", "orch", "app"], ["logs", "orch", r1],
                             ["logs", "orch", "all"], ["logs", "orch", "app"]]
    assert out["deep"] == ["/api/term/logs/orch/all?page=2", 50, "#/logs/orch/all?page=2", 1]
    assert out["next"] == ["/api/term/logs/orch/all?page=3", "#/logs/orch/all?page=3", 21]
    assert out["back"] == ["/api/term/logs/orch/all", "#/logs/orch/all"]
    assert out["app"] == ["/api/term/logs/orch/app", "#/logs/orch/app", 1]
    assert out["repo"] == ["/api/term/logs/orch/" + r1, 41]
    assert out["all"][1:] == ["#/logs/orch/all", 50]


@unittest.skipIf(NODE is None, "node not installed")
def test_orchlog_pager_same_pager_code_as_claude_and_mast(home, monkeypatch):
    routes = serve(home, monkeypatch, lines(), [("?page=2", {"number": 2})])
    out = run_node("""
      const L = require(%s);
      const D = %s;
      const doc = H.makeDoc();
      const routes = {};
      for (const [k, v] of Object.entries(D.routes)) routes[k] = { status: 200, body: v };
      const srv = H.makeServer(routes);
      const timers = H.makeTimers();
      const lg = L.createLogs({ document: doc, fetch: srv.fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
      doc.body.append(lg.host);
      lg.show("orch", "all"); await H.settle();
      const nav = lg.host.byClass("lgpager")[0];
      return { cls: nav.className, label: nav.getAttribute("aria-label"),
               items: L.pagerItems(1, 3), hp: [L.hashPage("#/logs/orch/all?page=7"), L.hashPage("#/logs/orch/all?page=99"),
               L.hashPage("#/logs/orch/all"), L.withPage("#/logs/orch/all?page=2", 1), L.withPage("#/logs/claude/x", 4)],
               urls: [L.pageUrl("orch", "all", null, { page: 2 }), L.pageUrl("orch", "all", null, { thread: "m-1&x" }),
                      L.pageUrl("claude", "all", null, { thread: "m-1" })] };
    """ % (json.dumps(LOGS_JS), json.dumps({"routes": routes})))
    assert (out["cls"], out["label"], out["items"]) == ("pager lgpager", "pages", [1, 2, 3])
    assert out["hp"] == [7, 1, 1, "#/logs/orch/all", "#/logs/claude/x?page=4"]
    assert out["urls"] == ["/api/term/logs/orch/all?page=2", "/api/term/logs/orch/all?thread=m-1%26x",
                           "/api/term/logs/claude/all"]
