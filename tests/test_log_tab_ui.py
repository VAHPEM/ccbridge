# -*- coding: utf-8 -*-
"""The board's Log tab (ccbridge/web/logs.js, its route and tab link in board.js): static sink / CSP checks, and
node-driven tests (fake DOM, fake server, fake timers: tests/fixtures/webboard/harness.js) fed with the JSON the real
server code answers (logs.write, logread.index / query, logmast.row in a hermetic CCBRIDGE_HOME): both streams with
their repos and today's counts, lines newest first rendered as text only, filters and paging, the Mast fields and
"expand", and the refresh rule (once on open and on visible, then one 15 s timer while shown and visible, nothing
while hidden or away, a Refresh button)."""
import functools
import json
import os
import re
import unittest
from pathlib import Path
from urllib.parse import quote

import pytest

from log_mast_fixture import ev, mast_task  # noqa: E402
from test_web_board import BOARD_JS, NODE, ROOT, code_only, read, run_node  # noqa: E402
from test_web_terminal import run_node as run_term_node  # noqa: E402

import plugin_checkouts  # noqa: E402
from ccbridge import logread, logs  # noqa: E402

logmast = plugin_checkouts.mast("logmast")

CFG = {"log_max_per_min": 100000, "log_max_day_bytes": 50_000_000, "log_keep_days": 14}
LOGS_JS = os.path.join(ROOT, "ccbridge", "web", "logs.js")
XSS = '<img src=x onerror="alert(1)"><script>alert(2)</script>'


@pytest.fixture
def data(tmp_path, monkeypatch):
    """Real server answers for one Claude repo (250 lines, one XSS, one warn) and one Mast repo (unknown key, long
    content): {"index", "key", "mkey", "routes": {url: body}}."""
    monkeypatch.setattr(logs, "resolve_repo", functools.lru_cache(maxsize=None)(logs.resolve_repo))  # git once a repo
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    repo = tmp_path / "myrepo"
    repo.mkdir()
    for i in range(250):
        msg = XSS if i == 240 else f"m{i}"
        logs.write(msg, repo=str(repo), level="warn" if i == 7 else "info", source="worker" if i == 9 else "claude",
                   cfg=CFG, by="shell")
    key = logs.repo_key(str(repo))
    mrepo = tmp_path / "mastrepo"
    mrepo.mkdir()
    mast_task(h, "t1-a", mrepo, tmp_path / "run", {"S1": [
        ev(1), ev(2, event="gate", gate={"action": "block", "reason": "injection"}, zz_unknown=1),
        ev(3, event="result", content="C" * 1000, chars=1000)]})
    mkey = logs.repo_key(str(mrepo))
    routes = {"/api/term/logs": logread.index()}
    first = logread.query("claude", key)
    routes[f"/api/term/logs/claude/{key}"] = first
    a2 = "?cursor=" + quote(first["start"], safe="-_.!~*'()") + "&page=2"                     # anchored (review F2)
    routes[f"/api/term/logs/claude/{key}" + a2] = logread.query("claude", key, first["start"], number=2)   # 50 a page
    routes[f"/api/term/logs/claude/{key}?level=warn"] = logread.query("claude", key, None, level="warn")
    routes[f"/api/term/logs/mast/{mkey}"] = logread.query("mast", mkey)
    return {"index": routes["/api/term/logs"], "key": key, "mkey": mkey, "routes": routes, "a2": a2}


def _enc(s):
    from urllib.parse import quote
    return quote(s, safe="-_.!~*'()")              # what encodeURIComponent leaves alone


def node(body, data):
    """Run `body` with L = logs.js, D = the data, mk(opts) = a createLogs on a fake doc / server / timers."""
    pre = """
      const L = require(%s);
      const D = %s;
      const mk = (o) => {
        o = o || {};
        const doc = H.makeDoc();
        const routes = {};
        for (const [k, v] of Object.entries(D.routes)) routes[k] = { status: 200, body: v };
        Object.assign(routes, o.routes || {});
        const srv = H.makeServer(routes);
        const timers = H.makeTimers();
        const lg = L.createLogs({ document: doc, fetch: srv.fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout });
        doc.body.append(lg.host);
        const paths = () => srv.log.map((x) => x.path);
        const rows = () => lg.host.byClass("lgrow").map((r) => r.textContent);
        const btn = (t) => lg.host.findAll((e) => e.tagName === "BUTTON" && e.textContent === t)[0];
        return { doc, srv, timers, lg, paths, rows, btn };
      };
    """ % (json.dumps(LOGS_JS), json.dumps(data))
    return run_node(pre + body)


@unittest.skipIf(NODE is None, "node not installed")
def test_log_tab_ui_static_csp_and_sinks():
    js = code_only(open(LOGS_JS, encoding="utf-8").read())
    for pat in (r"innerHTML", r"outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\s*\(",
                r"new\s+Function", r"setInterval", r"\.href\s*=", r"javascript:", r"<script"):
        assert re.search(pat, js) is None, pat
    names = set(re.findall(r'setAttribute\(\s*"([a-z-]+)"', js))
    assert names == {"type", "title", "value", "aria-label", "href", "role", "aria-haspopup", "aria-expanded",
                     "tabindex", "disabled", "aria-current"}           # the dropdowns, foldable rows and pager
    assert len(re.findall(r"setAttribute\(", js)) == len(re.findall(r'setAttribute\(\s*"', js))   # names fixed
    assert re.findall(r'setAttribute\("href",\s*(.+?)\);', js) == ["logsHash(id, r.key)"]
    assert re.findall(r"env\.fetch\(([^,)]*)", js) == ["url"]                # only getJson fetches
    assert sorted(set(re.findall(r"getJson\(([^)]*)\)", js))) == ['"/api/term/logs"', "turl", "url"]   # turl: a thread
    html = read("index.html")
    assert re.findall(r'<script src="([^"]+)" defer></script>', html) == ["/web/logs.js"] + ["/web/" + n for n in BOARD_JS]
    css = read("logs.css")
    assert re.search(r"@import|url\(|expression\(", css) is None


@unittest.skipIf(NODE is None, "node not installed")
def test_log_route_orch_keys(data):
    out = node("""
      const P = (h) => { const r = B.parseRoute(h); return [r.view, r.logStream, r.logKey, B.routeHash(r)]; };
      return ["#/logs/orch/all", "#/logs/orch/app", "#/logs/orch/other", "#/logs/orch/ALL"].map(P);
    """, data)
    assert out == [["logs", "orch", "all", "#/logs/orch/all"], ["logs", "orch", "app", "#/logs/orch/app"],
                   ["logs", "orch", None, "#/logs/orch"], ["logs", "orch", None, "#/logs/orch"]]


@unittest.skipIf(NODE is None, "node not installed")
def test_log_tab_ui_route_and_url_validation(data):
    out = node("""
      const P = (h) => { const r = B.parseRoute(h); return [r.view, r.logStream, r.logKey, B.routeHash(r)]; };
      return {
        routes: ["#/logs", "#/logs/claude", "#/logs/mast/" + D.key, "#/logs/mast/standalone", "#/logs/evil/" + D.key,
                 "#/logs/claude/..%2F..%2Fx", "#/logs/claude/ABCDEF012345", "#/logs/claude/" + D.key + "/x"].map(P),
        urls: [L.pageUrl("claude", D.key, null, {level: "warn", by: "a&b=c", q: "x y<"}),
               L.pageUrl("claude", "../etc", null, {}), L.pageUrl("x", D.key, null, {}),
               L.pageUrl("claude", D.key, null, {level: "nope"}), L.logsHash("claude", "../x")],
      };
    """, data)
    k = data["key"]
    assert out["routes"] == [
        ["logs", None, None, "#/logs"], ["logs", "claude", None, "#/logs/claude"],
        ["logs", "mast", k, "#/logs/mast/" + k], ["logs", "mast", "standalone", "#/logs/mast/standalone"],
        ["logs", None, None, "#/logs"], ["logs", "claude", None, "#/logs/claude"],
        ["logs", "claude", None, "#/logs/claude"], ["home", None, None, "#/"]]
    assert out["urls"] == [f"/api/term/logs/claude/{k}?level=warn&by=a%26b%3Dc&q=x%20y%3C", None, None,
                           f"/api/term/logs/claude/{k}", "#/logs/claude"]


@unittest.skipIf(NODE is None, "node not installed")
def test_log_tab_ui_board_tab_streams_and_text_only(data):
    out = node("""
      const t = await H.boot({ hash: "#/", logs: L });
      for (const [k, v] of Object.entries(D.routes)) t.routes[k] = { status: 200, body: v };
      const tabs = () => t.$("nav").childNodes.map((a) => [a.textContent, a.getAttribute("href"), a.className, a.getAttribute("aria-current")]);
      const home = tabs();
      await t.go("#/logs/claude/" + D.key);
      const page = t.$("page");
      const side = page.byClass("lgnav")[0].findAll((e) => e.tagName === "A").map((a) => [a.textContent, a.getAttribute("href")]);
      const heads = page.byClass("lgdbtn").map((e) => e.textContent);
      const rows = page.byClass("lgrow").map((r) => r.textContent);
      const xss = page.byClass("lgmsg").map((e) => e.textContent).filter((s) => s.includes("<img"));
      const bad = t.doc.body.findAll((e) => ["IMG", "SCRIPT", "IFRAME"].includes(e.tagName)).length;
      const onLogs = tabs();
      const logFetch = () => t.srv.log.filter((x) => x.path.startsWith("/api/term/logs")).length;
      await t.go("#/");                                   // away: the Log tab's timer is gone
      const n = logFetch();
      await t.timers.fire(); await t.timers.fire();
      const away = logFetch() - n;
      await t.go("#/r/ccbridge");
      const back = tabs()[4];                            // the tab link remembers the last log
      t.win.location.hash = back[1]; t.win.fire("hashchange"); await t.settle();   // no timer fired: the open's own reads
      const again = logFetch() - n;
      return {home, onLogs, side, heads, first: rows[0], last: rows[rows.length - 1], count: rows.length, xss, bad, away, back, again,
              filterCls: t.$("filter").className};
    """, data)
    k, mk = data["key"], data["mkey"]
    assert out["home"][3] == ["Eureka", "#/eureka", "", None]   # Repositories / Overview / Terminal / Eureka / Log
    assert out["home"][4] == ["Log", "#/logs", "", None]
    assert out["onLogs"][4] == ["Log", f"#/logs/claude/{k}", "on", "page"]
    assert out["onLogs"][0][2] == "" and out["onLogs"][0][3] is None
    assert out["heads"] == ["Claude · myrepo ▾", "Mast ▾", "Orchestrators ▾"]     # dropdowns on top (no left column)
    assert out["side"] == [["myrepo250", f"#/logs/claude/{k}"], ["mastrepo3", f"#/logs/mast/{mk}"],
                           ["all messages0", "#/logs/orch/all"]]
    assert out["count"] == 50 and out["first"].endswith("m249") and out["last"].endswith("m200")
    assert out["xss"] == [XSS] and out["bad"] == 0
    assert out["away"] == 0
    assert out["back"][1] == f"#/logs/claude/{k}" and out["again"] == 2
    assert "hidden" in out["filterCls"]


@unittest.skipIf(NODE is None, "node not installed")
def test_log_tab_ui_refresh_cadence_no_timer_while_hidden(data):
    out = node("""
      const m = mk();
      const n0 = m.srv.log.length;
      m.lg.show("claude", D.key); await H.settle();
      const open = [m.srv.log.length - n0, m.timers.delays()];
      m.lg.show("claude", D.key); await H.settle();       // the board re-renders: no extra request
      const rerender = m.srv.log.length - n0;
      await m.timers.fire();
      const tick = [m.srv.log.length - n0, m.timers.delays()];
      m.doc.hidden = true; m.doc.dispatch("visibilitychange");
      const hidden = m.timers.delays();
      await m.timers.fire(); await m.timers.fire();
      const whileHidden = m.srv.log.length - n0;
      m.doc.hidden = false; m.doc.dispatch("visibilitychange"); await H.settle();
      const visible = [m.srv.log.length - n0, m.timers.delays()];
      m.btn("Refresh").click(); await H.settle();
      const manual = [m.srv.log.length - n0, m.timers.delays()];
      m.btn("2").click(); await H.settle();               // page 2 (was "Older" with a cursor)
      const older = [m.paths().slice(-1)[0], m.timers.delays(), m.rows()[0]];
      await m.timers.fire();
      const olderStill = m.srv.log.length - n0;
      m.btn("1").click(); await H.settle();
      const newest = [m.paths().slice(-1)[0], m.timers.delays(), m.rows()[0]];
      m.lg.hide();
      const hid = m.timers.delays();
      const n1 = m.srv.log.length;
      await m.timers.fire();
      m.doc.hidden = true; m.doc.dispatch("visibilitychange"); m.doc.hidden = false; m.doc.dispatch("visibilitychange");
      await H.settle();
      return {open, rerender, tick, hidden, whileHidden, visible, manual, older, olderStill, newest, hid, afterHide: m.srv.log.length - n1};
    """, data)
    k = data["key"]
    assert out["open"] == [2, [15000]]
    assert out["rerender"] == 2
    assert out["tick"] == [4, [15000]]
    assert out["hidden"] == [] and out["whileHidden"] == 4
    assert out["visible"] == [6, [15000]]
    assert out["manual"] == [8, [15000]]
    assert out["older"][0] == f"/api/term/logs/claude/{k}" + data["a2"]
    assert out["older"][1] == [] and out["older"][2].endswith("m199")         # no poll on an older page
    assert out["olderStill"] == 10
    assert out["newest"] == [f"/api/term/logs/claude/{k}", [15000], out["newest"][2]] and out["newest"][2].endswith("m249")
    assert out["hid"] == [] and out["afterHide"] == 0


@unittest.skipIf(NODE is None, "node not installed")
def test_log_tab_ui_filters_mast_fields_and_errors(data):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      const sel = m.lg.host.findAll((e) => e.tagName === "SELECT")[0];
      sel.value = "warn"; sel.dispatch("change"); await H.settle();
      const warn = [m.paths().slice(-1)[0], m.rows()];
      const inputs = m.lg.host.findAll((e) => e.tagName === "INPUT");
      sel.value = ""; inputs[0].value = "a&b"; inputs[0].dispatch("change"); await H.settle();
      const byUrl = m.paths().slice(-1)[0];
      const byErr = m.lg.host.byClass("lgerr").map((e) => e.textContent);

      const x = mk();
      x.lg.show("mast", D.mkey); await H.settle();
      const mrows = x.rows();
      const content = () => x.lg.host.byClass("lgcontent").map((e) => e.textContent.length);
      const cut = content();
      x.btn("expand").click();
      const full = [content(), !!x.btn("collapse")];
      x.btn("collapse").click();

      const lock = mk({ routes: { "/api/term/logs": { status: 401, body: { error: "locked" } } } });
      lock.lg.show("claude", D.key); await H.settle();
      const down = mk(); down.srv.down = true;
      down.lg.show(null, null); await H.settle();
      return {warn, byUrl, byErr, mrows, cut, full, back: content(),
              locked: lock.lg.host.byClass("lgerr").map((e) => e.textContent),
              down: down.lg.host.byClass("lgerr").map((e) => e.textContent),
              pick: down.lg.host.byClass("lgempty").map((e) => e.textContent)};
    """, data)
    k = data["key"]
    assert out["warn"][0] == f"/api/term/logs/claude/{k}?level=warn"
    assert len(out["warn"][1]) == 1 and out["warn"][1][0].endswith("m7") and "warn" in out["warn"][1][0]
    assert out["byUrl"] == f"/api/term/logs/claude/{k}?by=a%26b"
    assert out["byErr"] == ["Could not read the log: no graph.json yet"]       # the fake server's unknown-route 404
    newest, gate, first = out["mrows"]
    assert "result" in newest and "where=labhand / run_cmd" in first and "session=S1" in first
    assert "decision=block: injection" in gate and "zz_unknown=1" in gate
    assert out["cut"] == [301] and out["full"] == [[1000], True] and out["back"] == [301]
    assert out["locked"] == ["Locked: log in on the Terminal tab first (ccbridge term open)."]
    assert out["down"] == ["Could not reach the board server."]
    assert out["pick"] == ["Choose a repository from a menu above."]


def test_log_tab_ui_data_shapes_match_the_page(data):
    """The fields logs.js reads exist in what the server answers (a renamed key would leave the tab blank)."""
    repo = data["index"]["streams"][0]["repos"][0]
    assert {"key", "name", "today", "more"} <= set(repo)
    page = data["routes"][f"/api/term/logs/claude/{data['key']}"]
    assert {"lines", "older", "name"} <= set(page)
    assert {"at", "level", "source", "by", "msg"} <= set(page["lines"][0])
    mrow = data["routes"][f"/api/term/logs/mast/{data['mkey']}"]["lines"][0]
    assert {"at", "event", "where", "decision", "sizes", "findings", "session", "fields", "extra", "content"} <= set(mrow)
    assert logmast.row(b"{}")["extra"] == [] and Path(LOGS_JS).stat().st_size < 64_000


@unittest.skipIf(NODE is None, "node not installed")
def test_log_tab_ui_poll_stops_on_the_terminal_tab():
    """Log -> Terminal (its view already loaded) stops the Log tab's poll, like Log -> Repositories; back reads again."""
    out = run_term_node("""
      const L = require(%s);
      let reads = 0;
      const fetch = async () => { reads++; return { status: 200, ok: true, headers: { get: () => null },
        json: async () => ({ streams: {} }), text: async () => "{}" }; };
      const t = await H.boot({ hash: "#/terminal/mast",
        logs: { createLogs: (e) => L.createLogs(Object.assign({}, e, { fetch })) } });
      await t.go("#/logs");
      const opened = reads;
      await t.timers.fire();
      const polled = reads - opened;
      await t.go("#/terminal/mast");
      const n = reads;
      await t.timers.fire(); await t.timers.fire();
      const onTerminal = reads - n;
      await t.go("#/logs");
      return { opened, polled, onTerminal, back: reads - n - onTerminal };
    """ % json.dumps(LOGS_JS))
    assert out == {"opened": 1, "polled": 1, "onTerminal": 0, "back": 1}


# ---- Log tab text sizes and contrast (ccbridge/web/logs.css, tokens in board.css) ----
LOGS_CSS = os.path.join(ROOT, "ccbridge", "web", "logs.css")
BOARD_CSS = os.path.join(ROOT, "ccbridge", "web", "board.css")


def _rule(css, sel):
    """Declarations of every rule whose selector list contains exactly `sel`, joined."""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        if sel in [x.strip() for x in m.group(1).split(",")]:
            out.append(m.group(2))
    assert out, sel
    return ";".join(out)


def _px(css, sel):
    d = _rule(css, sel)
    m = re.search(r"(?:^|;)\s*font:\s*(?:\w+\s+)?(\d+(?:\.\d+)?)px", d) or re.search(r"font-size:\s*(\d+(?:\.\d+)?)px", d)
    assert m, (sel, d)
    return float(m.group(1))


def test_log_font_sizes():
    css = Path(LOGS_CSS).read_text()
    assert _px(css, ".lglist") >= 15 and _px(css, ".lgday") >= 15
    assert re.search(r"\.lglist\{font:15px/1\.6", css)
    for sel in (".lgf", ".lgbtn", ".lgnotice", ".lgfoot", ".lgpager .pg", ".lgby"):
        assert _px(css, sel) >= 14, sel
    for sel in (".lgmenu a .n", ".lgtag"):
        assert _px(css, sel) >= 13, sel
    assert _px(css, ".lgdbtn") >= 16 and _px(css, ".lgmenu a") >= 15


def _lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def _ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _vars(text):
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})\b", text))


def test_log_text_contrast_7_to_1():
    board = Path(BOARD_CSS).read_text()
    css = Path(LOGS_CSS).read_text()
    light_at = board.index("prefers-color-scheme: light")
    llight = css.index("prefers-color-scheme: light")
    themes = {"dark": (_vars(board[:light_at]), _vars(css[:llight])),
              "light": (_vars(board[light_at:]), _vars(css[llight:]))}
    for name, (bv, lv) in themes.items():
        dark = name == "dark"
        v = {**_vars(board[:light_at]), **bv, **(_vars(css[:llight]) if dark else lv)} if not dark else {**bv, **lv}
        for tok in ("--logfg", "--lgt", "--lgmu", "--lgby", "--lgfrom", "--run", "--bad"):
            for bg in ("--bg", "--hover", "--sub"):
                r = _ratio(v[tok], v[bg])
                assert r >= 7, (name, tok, bg, round(r, 2))
