# -*- coding: utf-8 -*-
"""The Orchestrators page read top to bottom (P60 · T1), on the node harness of tests/test_web_logs_orch.py with the
real server's answers: the "show automatic notices" toggle (notices=1, kept in the address), day dividers in a thread
and dates on list rows not of today, notices as small grey "System:" lines (not italic), a reply line only when the
parent is not the message directly above, and the who-is-doing-what table collapsed to one summary line."""
import datetime
import json
import re
import unittest
from pathlib import Path

import pytest

from test_log_orch_api import msg, now_ts
from test_log_tab_ui import LOGS_JS, NODE, run_node
from test_web_logs_orch import WHO, home, serve  # noqa: F401  (fixture)

CSS = (Path(__file__).resolve().parent.parent / "ccbridge" / "web" / "logs.css").read_text()
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
DAYS = "Mon Tue Wed Thu Fri Sat Sun".split()


def mid(i):
    return f"m-20261210T000000-{i:06x}"


def day_ts(days, hour):
    """A UTC stamp `days` ago at hour:07 (run_node runs with TZ=UTC: the page's local time is UTC)."""
    t = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).replace(hour=hour, minute=7, second=0,
                                                                                        microsecond=0)
    return t.isoformat()


def utc(ts):
    return datetime.datetime.fromisoformat(ts).astimezone(datetime.timezone.utc)


def day_name(ts):
    t = utc(ts)
    return f"{DAYS[t.weekday()]} {t.day} {MONTHS[t.month - 1]}"


def drive(body, routes, hash_="#/logs/orch/all"):
    pre = """
      const L = require(%s);
      const D = %s;
      const mk = (hash) => {
        const doc = H.makeDoc();
        const win = H.makeWin(hash);
        const routes = {};
        for (const [k, v] of Object.entries(D.routes)) routes[k] = { status: 200, body: v };
        const srv = H.makeServer(routes);
        const timers = H.makeTimers();
        const lg = L.createLogs({ document: doc, window: win, fetch: srv.fetch, setTimeout: timers.setTimeout,
                                  clearTimeout: timers.clearTimeout });
        doc.body.append(lg.host);
        const paths = () => srv.log.map((x) => x.path);
        const rows = () => lg.host.byClass("lgth");
        const text = (cls) => lg.host.byClass(cls).map((e) => e.textContent);
        const btn = (t) => lg.host.findAll((e) => e.tagName === "BUTTON" && e.textContent === t)[0];
        return { doc, win, srv, lg, paths, rows, text, btn };
      };
    """ % (json.dumps(LOGS_JS), json.dumps({"routes": routes}))
    return run_node(pre + body.replace("HASH", json.dumps(hash_)))


@pytest.fixture
def notices(home, monkeypatch):
    lines = [msg(1, frm="ccbridge", to=["alpha/p1"], kind="system", text="heads-up: a and b both change x.py",
                 ts=now_ts(90)),
             msg(2, frm="ccbridge", to=["alpha/p1", "beta/p2"], kind="system", text="heads-up: y.py\nsecond line",
                 ts=now_ts(80)),
             msg(3, frm="alpha/p1", to=["beta/p2"], re=mid(2), text="I merge first.", ts=now_ts(70))]
    return serve(home, monkeypatch, lines, [("?notices=1", {"notices": True}), ("?thread=" + mid(2), {"thread": mid(2)})])


@unittest.skipIf(NODE is None, "node not installed")
def test_readable_ui_notice_toggle_hidden_by_default_kept_in_the_address(notices):
    out = drive("""
      const m = mk(HASH);
      m.lg.show("orch", "all"); await H.settle();
      const before = [m.rows().length, m.text("lgprev"), m.paths().slice(-1)[0]];
      m.btn("show automatic notices").click(); await H.settle();
      const after = [m.rows().length, m.text("lgmark"), m.paths().slice(-1)[0], m.win.location.hash,
                     !!m.btn("hide automatic notices")];
      const r = mk("#/logs/orch/all?notices=1");
      r.lg.show("orch", "all"); await H.settle();
      const reload = [r.paths().slice(-1)[0], r.rows().length];
      m.btn("hide automatic notices").click(); await H.settle();
      const off = [m.rows().length, m.win.location.hash];
      m.rows()[0].click(); await H.settle();
      const inside = [m.text("lgnotetext"), m.lg.host.byClass("lgnote").map((e) => e.className)];
      return { before, after, reload, off, inside };
    """, notices)
    assert out["before"] == [1, ["alpha · pane 1: I merge first."], "/api/term/logs/orch/all"]
    assert out["after"] == [2, ["notices only"], "/api/term/logs/orch/all?notices=1", "#/logs/orch/all?notices=1", True]
    assert out["reload"] == ["/api/term/logs/orch/all?notices=1", 2]
    assert out["off"] == [1, "#/logs/orch/all"]
    assert out["inside"] == [["System: heads-up: y.py second line"], ["lgrow lgo lgnote"]]   # one small grey line
    assert "italic" not in CSS
    assert re.search(r"\.lgrow\.lgnote\{[^}]*font-size:13px", CSS)


@unittest.skipIf(NODE is None, "node not installed")
def test_readable_ui_day_divider_in_a_thread_and_dates_on_old_rows(home, monkeypatch):
    old, new = day_ts(2, 21), now_ts(30)
    lines = [msg(4, frm="gamma/p1", to=["delta/p1"], text="stale", ts=day_ts(5, 9)),     # the store: oldest first
             msg(1, text="old one", ts=day_ts(3, 21)),
             msg(2, frm="beta/p2", to=["alpha/p1"], re=mid(1), ts=old),
             msg(3, frm="alpha/p1", re=mid(2), ts=new)]
    routes = serve(home, monkeypatch, lines, [("?thread=" + mid(1), {"thread": mid(1)})])
    out = drive("""
      const m = mk(HASH);
      m.lg.show("orch", "all"); await H.settle();
      const times = m.rows().map((r) => r.childNodes[0].textContent);
      m.rows()[0].click(); await H.settle();
      const box = m.lg.host.byClass("lgthread")[0];
      return { times, days: box.byClass("lgtday").map((e) => e.textContent),
               order: box.childNodes.map((e) => e.className.split(" ").slice(-1)[0]) };
    """, routes)
    t5 = utc(day_ts(5, 9))
    assert out["times"][0] == utc(new).strftime("%H:%M")       # today: the time alone
    assert out["times"][1] == f"{t5.day} {MONTHS[t5.month - 1]} 09:07"                       # not today: the date too
    assert out["days"] == [day_name(day_ts(3, 21)), day_name(old), day_name(new)]
    assert out["order"] == ["lgtday", "lgo", "lgtday", "lgo", "lgtday", "lgo"]


@unittest.skipIf(NODE is None, "node not installed")
def test_readable_ui_reply_line_only_when_not_directly_above(home, monkeypatch):
    lines = [msg(1, text="who merges first?", ts=now_ts(50)),
             msg(2, frm="beta/p2", to=["alpha/p1"], re=mid(1), text="me", ts=now_ts(40)),
             msg(3, frm="alpha/p1", to=["beta/p2"], re=mid(2), text="ok", ts=now_ts(30)),
             msg(4, frm="app:shop", to=["alpha/p1"], re=mid(1), text="me too", ts=now_ts(20))]
    routes = serve(home, monkeypatch, lines, [("?thread=" + mid(1), {"thread": mid(1)})])
    out = drive("""
      const m = mk(HASH);
      m.lg.show("orch", "all"); await H.settle();
      m.rows()[0].click(); await H.settle();
      const box = m.lg.host.byClass("lgthread")[0];
      const per = box.byClass("lgo").map((r) => [r.byClass("lgfrom")[0].tagName, r.byClass("lgfrom")[0].textContent,
                                                 r.byClass("lgre").map((e) => e.textContent)]);
      return { per, to: box.byClass("lgto").map((e) => e.textContent), prev: m.text("lgprev") };
    """, routes)
    assert out["per"] == [["B", "alpha · pane 1", []], ["B", "beta · pane 2", []], ["B", "alpha · pane 1", []],
                          ["B", "app chat · shop", ["reply to alpha · pane 1"]]]
    assert out["to"] == ["beta · pane 2", "alpha · pane 1", "beta · pane 2", "alpha · pane 1"]
    assert out["prev"] == ["app chat · shop: me too"]


@unittest.skipIf(NODE is None, "node not installed")
def test_readable_ui_who_collapsed_alive_only_then_the_rest(notices):
    out = drive("""
      const m = mk(HASH);
      m.lg.show("orch", "all"); await H.settle();
      const tabs = () => m.lg.host.byClass("lgwhotab").length;
      const names = () => m.lg.host.byClass("lgwhotab")[0].findAll((e) => e.tagName === "TD").filter((e) => e.hasClass("lgfrom")).map((e) => e.textContent);
      const closed = [tabs(), m.text("lgwhosum"), m.lg.host.byClass("lgwhosum")[0].getAttribute("aria-expanded")];
      m.lg.host.byClass("lgwhosum")[0].click();
      const opened = [tabs(), names(), m.text("lgwhoall")];
      m.btn("show the 1 not alive").click();
      const all = [names(), m.text("lgwhoall")];
      await m.lg.refresh(); await H.settle();
      const polled = [tabs(), names()];
      m.lg.host.byClass("lgwhosum")[0].click();
      return { closed, opened, all, polled, again: tabs() };
    """, notices)
    assert out["closed"] == [0, ["▸ Who is doing what · 1 alive"], "false"]
    assert out["opened"] == [1, [WHO[0]["name"]], ["show the 1 not alive"]]
    assert out["all"] == [[WHO[0]["name"], WHO[1]["name"]], ["hide the 1 not alive"]]
    assert out["polled"] == [1, [WHO[0]["name"], WHO[1]["name"]]]                 # a poll keeps it as it was
    assert out["again"] == 0
