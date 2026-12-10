# -*- coding: utf-8 -*-
"""The Log tab, version 2 (Ve, 10 Dec 2026): stream dropdowns on top instead of the left column ("log_nav"), lean
Claude rows grouped by day, one line each, a click shows the whole ("log_rows"), 50-line numbered pages counted by the
server within bounded reads ("log_pages"), and old lines over 200 characters hidden by default, shown by a query
parameter, never touched on disk ("log_hidden"). Node tests use the fake DOM (tests/fixtures/webboard/harness.js) fed
with the real server's answers in a hermetic CCBRIDGE_HOME; the HTTP ones a real board server (term_helpers)."""
import datetime
import hashlib
import json
import os
import re
import unittest
from urllib.parse import quote

import pytest

from term_helpers import ServerBase
from log_mast_fixture import ev, mast_task
from test_web_board import NODE, ROOT, run_node

from ccbridge import logread, logs

LOGS_JS = os.path.join(ROOT, "ccbridge", "web", "logs.js")
LOGS_CSS = os.path.join(ROOT, "ccbridge", "web", "logs.css")
TASK_ID = "t1210-091749-log-tab-a-read-only-orch/20261210-101010-abc"
WHO = ["pane 2", "pane 7", TASK_ID, "shell"]
LONG = "L" * 250
needs_node = unittest.skipIf(NODE is None, "node not installed")


def line(at, msg, by="shell", level="info"):
    return json.dumps({"at": at, "repo": "r", "level": level, "source": "claude", "msg": msg, "by": by}) + "\n"


def fill(repo):
    """Day files of `repo`'s folder: yesterday 30 lines "y<i>" by shell; today 90 lines "t<i>" (by cycling WHO, warn
    at i % 10 == 3, error at i % 10 == 7) and 5 older long lines (250 characters) among them. -> (key, day files)."""
    logs.write("seed", repo=str(repo), by="shell")                            # the folder and its repo.json
    key = logs.repo_key(str(repo))
    d = logs.root() / key
    today = datetime.date.today()
    yday = today - datetime.timedelta(days=1)
    for f in d.glob("*.jsonl"):
        f.unlink()
    (d / f"{yday.isoformat()}.jsonl").write_text(
        "".join(line(f"{yday.isoformat()}T08:{i:02d}:00+07:00", f"y{i}") for i in range(30)))
    out = []
    for i in range(90):
        lv = "warn" if i % 10 == 3 else "error" if i % 10 == 7 else "info"
        out.append(line(f"{today.isoformat()}T09:{i % 60:02d}:{i // 60:02d}+07:00", f"t{i}", WHO[i % 4], lv))
        if i % 20 == 5:
            out.append(line(f"{today.isoformat()}T09:{i % 60:02d}:30+07:00", LONG + str(i), "shell"))
    (d / f"{today.isoformat()}.jsonl").write_text("".join(out))
    return key, sorted(d.glob("*.jsonl")), today, yday


def anchored(start, n):
    """The query of page `n` of the newest window as logs.js sends it: the window's own "start" cursor + the page."""
    return "?cursor=" + quote(start, safe="-_.!~*'()") + "&page=" + str(n)


def day_label(d):
    return f"{d:%a} {d.day} {d:%b}"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    return h


@pytest.fixture
def data(home, tmp_path):
    repo = tmp_path / "myrepo"
    repo.mkdir()
    key, files, today, yday = fill(repo)
    mrepo = tmp_path / "mastrepo"
    mrepo.mkdir()
    mast_task(home, "t1-a", mrepo, tmp_path / "run", {"S1": [
        ev(1), ev(3, event="result", content="C" * 1000, chars=1000)]})
    mkey = logs.repo_key(str(mrepo))
    base = f"/api/term/logs/claude/{key}"
    p1 = logread.query("claude", key)
    routes = {"/api/term/logs": logread.index(), base: p1,
              base + anchored(p1["start"], 2): logread.query("claude", key, p1["start"], number=2),
              base + anchored(p1["start"], 3): logread.query("claude", key, p1["start"], number=3),
              base + "?long=1": logread.query("claude", key, long=True),
              f"/api/term/logs/mast/{mkey}": logread.query("mast", mkey)}
    return {"key": key, "mkey": mkey, "routes": routes, "start": p1["start"], "today": day_label(today), "yday": day_label(yday)}


# The fixtures' stamps carry +07:00, the writer's local offset: the browser runs in that zone too (no DST there).
TZ_LOCAL = "Asia/Ho_Chi_Minh"


def node(body, data, tz=TZ_LOCAL):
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
        const btn = (t) => lg.host.findAll((e) => e.tagName === "BUTTON" && e.textContent === t)[0];
        const cls = (c, root) => (root || lg.host).byClass(c);
        return { doc, srv, timers, lg, paths, btn, cls };
      };
    """ % (json.dumps(LOGS_JS), json.dumps(data))
    return run_node(pre + body, tz=tz)


def css_rule(sel):
    css = open(LOGS_CSS, encoding="utf-8").read()
    m = re.search(r"(?:^|[}\s,])" + re.escape(sel) + r"\s*(?:,[^{]*)?\{([^}]*)\}", css)
    return m.group(1) if m else ""


# ---- log_nav: dropdowns on top ----------------------------------------------------------------------------------
@needs_node
def test_log_nav_dropdowns_hover_click_keyboard(data):
    out = node("""
      const m = mk();
      m.lg.show(null, null); await H.settle();
      const dds = m.cls("lgdd");
      const btns = m.cls("lgdbtn");
      const st = () => dds.map((d) => (d.hasClass("open") ? 1 : 0)).join("");
      const exp = () => btns.map((b) => b.getAttribute("aria-expanded")).join(",");
      const r = { side: m.cls("lgside").length + m.cls("side").length, names: btns.map((b) => b.textContent),
                  haspopup: btns.map((b) => b.getAttribute("aria-haspopup")), start: st() };
      dds[0].dispatch("mouseenter"); r.hover = [st(), exp()];
      dds[0].dispatch("mouseleave"); r.leave = st();
      btns[1].click(); r.click = st();
      m.doc.body.byClass("lglist")[0].click(); r.outside = st();
      btns[1].click(); btns[1].click(); r.toggle = st();
      btns[0].dispatch("keydown", { key: "Enter" }); r.enter = [st(), m.doc.activeElement && m.doc.activeElement.tagName];
      const box = m.cls("lgmenu", dds[0])[0];
      const links = box.findAll((e) => e.tagName === "A");
      r.links = links.map((a) => [a.textContent, a.getAttribute("href")]);
      r.focus0 = m.doc.activeElement === links[0];
      box.dispatch("keydown", { key: "Escape", target: links[0] }); r.esc = [st(), m.doc.activeElement === btns[0]];
      btns[0].click(); links[0].click(); r.chose = st();
      r.mast = m.cls("lgmenu", dds[1])[0].findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href"));
      r.orch = m.cls("lgmenu", dds[2])[0].findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href"));
      r.pick = m.cls("lgempty").map((e) => e.textContent);
      m.lg.show("claude", D.key); await H.settle();
      r.chosen = [btns[0].textContent, m.cls("bt")[0].textContent, dds[0].hasClass("on")];
      D.routes["/api/term/logs"] = { streams: [] };                // no repo anywhere: each menu says so
      const e = mk();
      e.lg.show(null, null); await H.settle();
      r.empty = e.cls("lgmenu").map((x) => x.textContent);
      return r;
    """, data)
    k, mk = data["key"], data["mkey"]
    assert out["side"] == 0                                                       # no left column
    assert out["names"] == ["Claude ▾", "Mast ▾", "Orchestrators ▾"] and out["haspopup"] == ["true"] * 3
    assert out["start"] == "000"
    assert out["hover"] == ["100", "true,false,false"] and out["leave"] == "000"
    assert out["click"] == "010" and out["outside"] == "000" and out["toggle"] == "000"
    assert out["enter"] == ["100", "A"] and out["focus0"] is True
    assert out["links"] == [["myrepo95", f"#/logs/claude/{k}"]]                   # today: 90 + 5 long lines
    assert out["esc"] == ["000", True] and out["chose"] == "000"
    assert out["mast"] == [f"#/logs/mast/{mk}"]
    assert out["orch"] == ["#/logs/orch/all"]                                     # the Orchestrators stream's "all"
    assert out["empty"] == ["no logs yet"] * 3
    assert out["pick"] == ["Choose a repository from a menu above."]
    assert out["chosen"] == ["Claude · myrepo ▾", "Claude · myrepo", True]


@needs_node
def test_log_nav_board_route_by_menu_link(data):
    out = node("""
      const t = await H.boot({ hash: "#/logs", logs: L });
      for (const [k, v] of Object.entries(D.routes)) t.routes[k] = { status: 200, body: v };
      await t.go("#/logs");
      const page = t.$("page");
      const a = page.byClass("lgmenu")[0].findAll((e) => e.tagName === "A")[0];
      await t.follow(a);
      return { hash: t.win.location.hash, rows: t.$("page").byClass("lgrow").length,
               title: t.$("page").byClass("lgdbtn")[0].textContent };
    """, data)
    assert out["hash"] == f"#/logs/claude/{data['key']}" and out["rows"] == 50
    assert out["title"] == "Claude · myrepo ▾"


def test_log_nav_headings_large_and_readable():
    rule = css_rule(".lgdbtn")
    size = re.search(r"(?:font-size:|font:[^;]*?)\s*(\d+)px", rule)
    assert size and int(size.group(1)) >= 15, rule
    assert "color:var(--fg)" in rule and "var(--mu)" not in rule
    assert "display:block" in css_rule(".lgdd.open .lgmenu") and "display:none" in css_rule(".lgmenu")
    js = open(LOGS_JS, encoding="utf-8").read()
    assert "lgside" not in js and "drawSide" not in js


# ---- log_rows: time + who + message, day headings, one line --------------------------------------------------------
@needs_node
def test_log_rows_lean_claude_rows_by_day(data):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      const rows = m.cls("lgrow");
      const parts = (r) => r.childNodes.map((c) => [c.className, c.textContent, c.getAttribute("title")]);
      const p1 = { rows: rows.map(parts).slice(0, 8), cls: rows.map((r) => r.className).slice(0, 8),
                   days: m.cls("lgday").map((e) => e.textContent), src: m.cls("lgsrc").length + m.cls("lglv").length };
      m.btn("2").click(); await H.settle();
      p1.days2 = m.cls("lgday").map((e) => e.textContent);
      p1.day2At = m.cls("lglist")[0].childNodes.findIndex((e) => e.hasClass("lgday") && e.textContent === D.yday);
      const r0 = m.cls("lgrow")[0];
      p1.fold = [r0.className];
      r0.click(); p1.fold.push(m.cls("lgrow")[0].className, m.cls("lgrow")[0].getAttribute("aria-expanded"));
      m.cls("lgrow")[0].click(); p1.fold.push(m.cls("lgrow")[0].className);
      m.cls("lgrow")[1].dispatch("keydown", { key: "Enter", target: m.cls("lgrow")[1] });
      p1.key = m.cls("lgrow")[1].className;
      // a poll that brings a newer line keeps the open row open, not the row now at its index
      const x = mk();
      x.lg.show("claude", D.key); await H.settle();
      x.cls("lgrow")[0].click();
      const pg = JSON.parse(JSON.stringify(D.routes["/api/term/logs/claude/" + D.key]));
      pg.lines.unshift(Object.assign({}, pg.lines[0], { at: pg.lines[0].at.replace("T09:", "T10:"), msg: "newer" }));
      x.srv.routes["/api/term/logs/claude/" + D.key] = { status: 200, body: pg };
      await x.timers.fire(); await H.settle();
      p1.poll = x.cls("lgrow").slice(0, 2).map((r) => [r.byClass("lgmsg")[0].textContent, r.hasClass("open")]);
      return p1;
    """, data)
    rows = out["rows"]
    # newest first: t89 (pane 7 -> Eureka), t88 (pane 2), t87 (shell, error), t86 (task id, no dossier -> its slug)
    assert [[c for c, _t, _ti in r] for r in rows[:3]] == [["lgt", "lgby", "lgmsg"], ["lgt", "lgby", "lgmsg"],
                                                            ["lgt", "lgby", "lgtag", "lgmsg"]]
    assert rows[0][0][1] == "09:29" and re.fullmatch(r"\d\d:\d\d", rows[0][0][1])  # HH:MM, the full time in the title
    assert rows[0][0][2].endswith("T09:29:01+07:00")
    assert [r[1][1] for r in rows[:4]] == ["Eureka", "Orchestrator pane 2", "Shell", "Worker · log tab a read only orch"]
    assert rows[3][1][2] == TASK_ID and rows[0][1][2] == "pane 7"
    assert rows[2][2][1] == "error" and rows[2][3][1] == "t87"
    tags = {r[3][1] if len(r) == 4 else r[2][1]: r[2][1] for r in rows if len(r) == 4}
    assert tags == {"t87": "error", "t83": "warn"}                                 # a tag on warn / error rows only
    assert "lv-error" in out["cls"][2] and "lv-warn" in out["cls"][6] and "lv-info" in out["cls"][0]
    assert out["src"] == 0                                                         # no source / level columns
    assert out["days"] == [data["today"]]
    assert out["days2"] == [data["today"], data["yday"]] and out["day2At"] > 0
    assert "one" in out["fold"][0].split() and "open" not in out["fold"][0].split()
    assert "open" in out["fold"][1].split() and out["fold"][2] == "true"
    assert "one" in out["fold"][3].split() and "open" in out["key"].split()
    assert out["poll"] == [["newer", False], ["t89", True]]


@needs_node
def test_log_rows_mast_one_line_click_expands_content_inside(data):
    out = node("""
      const m = mk();
      m.lg.show("mast", D.mkey); await H.settle();
      const cls = () => m.cls("lgrow").map((r) => r.className);
      const r = { start: cls() };
      m.cls("lgrow")[0].click(); r.open = cls();
      m.btn("expand").click(); r.content = [cls(), m.cls("lgcontent").map((e) => e.textContent.length)];
      return r;
    """, data)
    assert all("one" in c.split() for c in out["start"])
    assert "open" in out["open"][0].split()
    assert "open" in out["content"][0][0].split() and out["content"][1] == [1000]


@needs_node
def test_log_rows_utc_stamps_by_local_day(data):
    """Review F1: a Mast (UTC) stamp goes under its local day and local HH:MM; a stamp in the local offset stays as
    written; a stamp with no offset (or none at all) falls back to the string."""
    out = node("""
      const at = "2026-12-10T20:00:00.000+00:00";            // 03:00 on Fri 11 Dec in UTC+7
      return [L.dayOf(at), L.hhmm(at), L.shortTime(at), L.dayOf("2026-12-10T20:00:00Z"),
              L.dayOf("2026-12-10T23:30:00+07:00"), L.hhmm("2026-12-10T23:30:00+07:00"),
              L.dayOf("2026-12-10T20:00:00"), L.hhmm("2026-12-10T20:00:00"), L.dayOf("bad"), L.hhmm("x+00:00")];
    """, data)
    assert out == ["Fri 11 Dec", "03:00", "03:00:00", "Fri 11 Dec", "Thu 10 Dec", "23:30",
                   "Thu 10 Dec", "20:00", "", "x+00:00"]


def test_log_rows_one_line_css():
    one = css_rule(".lgrow.one .lgmsg")
    assert "white-space:nowrap" in one and "text-overflow:ellipsis" in one and "overflow:hidden" in one
    assert "var(--run)" in css_rule(".lv-warn .lgtag") and "var(--bad)" in css_rule(".lv-error .lgtag")


# ---- log_pages: 50 a page, numbered by the server, bounded --------------------------------------------------------
def test_log_pages_server_counts_and_pages(home, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    key, _f, _t, _y = fill(repo)
    p1 = logread.query("claude", key)
    assert logread.PAGE == 50 and len(p1["lines"]) == 50
    assert (p1["page"], p1["pages"], p1["total"], p1["per_page"], p1["older"]) == (1, 3, 120, 50, None)
    assert [r["msg"] for r in p1["lines"][:2]] == ["t89", "t88"]
    p3 = logread.query("claude", key, number=3)
    assert [r["msg"] for r in p3["lines"]] == [f"y{i}" for i in range(19, -1, -1)] and p3["pages"] == 3
    p9 = logread.query("claude", key, number=9)                                  # past the last page: a clean answer
    assert (p9["lines"], p9["pages"], p9["total"]) == ([], 3, 120)
    for bad in (0, 21, "2"):
        with pytest.raises(logread.BadRequest, match="bad page"):
            logread.query("claude", key, number=bad)
    w = logread.query("claude", key, level="warn")                               # filters before paging
    assert w["total"] == 9 and w["pages"] == 1 and all(r["level"] == "warn" for r in w["lines"])
    i3 = logread.query("claude", key, level="info", number=3)
    assert (i3["total"], i3["pages"], [r["msg"] for r in i3["lines"]]) == (102, 3, ["y1", "y0"])
    assert all(r["by"].startswith("pane") for r in logread.query("claude", key, by="pane")["lines"])


def test_log_pages_anchored_while_logging(home, tmp_path):
    """Review F2: page 1 gives its window's "start"; pages read from it stay put when a line is logged meanwhile."""
    repo = tmp_path / "r"
    repo.mkdir()
    key, files, today, _y = fill(repo)
    p1 = logread.query("claude", key)
    tf = [f for f in files if f.name.startswith(today.isoformat())][0]
    assert p1["start"].split("@")[0].endswith(f"|{tf.stat().st_size}|0")       # the newest file at its size now, @token
    with open(tf, "a") as h:                                                     # an agent logs a line meanwhile
        h.write(line(f"{today.isoformat()}T10:00:00+07:00", "new"))
    p2 = logread.query("claude", key, p1["start"], number=2)
    assert p2["lines"][0]["msg"] == "t39" and p1["lines"][-1]["msg"] == "t40"   # contiguous: no repeat, no gap
    assert (p2["total"], p2["pages"], p2["start"]) == (120, 3, p1["start"])
    assert logread.query("claude", key)["lines"][0]["msg"] == "new"            # page 1 (no cursor) sees it


def test_log_pages_bounded_window(home, tmp_path):
    repo = tmp_path / "big"
    repo.mkdir()
    logs.write("seed", repo=str(repo), by="shell")
    key = logs.repo_key(str(repo))
    d = logs.root() / key
    today = datetime.date.today().isoformat()
    for f in d.glob("*.jsonl"):
        f.unlink()
    (d / f"{today}.jsonl").write_text("".join(line(f"{today}T10:00:00+07:00", f"n{i} " + "x" * 150)
                                              for i in range(5000)))                 # ~ 1 MB
    p = logread.query("claude", key)
    assert p["read"] <= logread.READ_MAX and p["pages"] <= logread.WINDOW // logread.PAGE and p["older"]
    assert p["total"] <= logread.WINDOW
    nxt = logread.query("claude", key, p["older"], number=2)                     # the next window, numbered anew
    assert nxt["read"] <= logread.READ_MAX and nxt["lines"][0]["msg"].startswith(f"n{4999 - p['total'] - 50} ")


@needs_node
def test_log_pages_pager_ui(data):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      const pager = () => m.cls("lgpager")[0].childNodes.map((b) => [b.textContent, b.getAttribute("disabled") !== null,
                                                                      b.getAttribute("aria-current")]);
      const r = { p1: pager(), t1: m.timers.delays(), status: m.cls("lgstatus")[0].textContent };
      m.btn("Next ›").click(); await H.settle();
      r.p2 = [m.paths().slice(-1)[0], m.timers.delays(), m.cls("lgrow").length, pager()[2]];
      m.btn("3").click(); await H.settle();
      r.p3 = [m.paths().slice(-1)[0], m.cls("lgrow").length, pager().slice(-1)[0]];
      m.btn("‹ Previous").click(); await H.settle();
      r.back = m.paths().slice(-1)[0];
      m.btn("1").click(); await H.settle();
      r.newest = [m.paths().slice(-1)[0], m.timers.delays()];
      return r;
    """, data)
    k, a = data["key"], lambda n: anchored(data["start"], n)
    assert out["p1"] == [["‹ Previous", True, None], ["1", False, "page"], ["2", False, None], ["3", False, None],
                         ["Next ›", False, None]]
    assert out["t1"] == [15000] and "page 1 of 3" in out["status"]
    assert out["p2"] == [f"/api/term/logs/claude/{k}" + a(2), [], 50, ["2", False, "page"]]   # no poll off page 1
    assert out["p3"] == [f"/api/term/logs/claude/{k}" + a(3), 20, ["Next ›", True, None]]   # review F2: anchored
    assert out["back"] == f"/api/term/logs/claude/{k}" + a(2)
    assert out["newest"] == [f"/api/term/logs/claude/{k}", [15000]]


# ---- log_hidden: old long lines hidden by default --------------------------------------------------------------
def test_log_hidden_server_filter_and_files_untouched(home, tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    key, files, _t, _y = fill(repo)
    before = {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    p = logread.query("claude", key)
    assert p["hidden"] == 5 and p["total"] == 120
    assert all(len(r["msg"]) <= 200 for n in (1, 2, 3) for r in logread.query("claude", key, number=n)["lines"])
    a = logread.query("claude", key, long=True)
    assert a["hidden"] == 0 and a["total"] == 125
    assert sum(r["msg"].startswith(LONG) for r in a["lines"]) == 3                # those after t85, t65, t45: page 1
    assert logread.query("claude", key, q="LLLL")["hidden"] == 5                  # counted after the other filters
    assert logread.query("claude", key, level="warn")["hidden"] == 0
    assert {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in files} == before


@needs_node
def test_log_hidden_notice_and_toggle(data):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      const note = () => m.cls("lgnotice")[0].textContent;
      const r = { n: note() };
      m.btn("show them").click(); await H.settle();
      r.shown = [m.paths().slice(-1)[0], note(), m.cls("lgmsg").filter((e) => e.textContent.length > 200).length];
      m.btn("hide them").click(); await H.settle();
      r.hidden = [m.paths().slice(-1)[0], note()];
      return r;
    """, data)
    k = data["key"]
    assert out["n"] == "5 older long lines hiddenshow them"
    assert out["shown"] == [f"/api/term/logs/claude/{k}?long=1", "older long lines shownhide them", 3]
    assert out["hidden"] == [f"/api/term/logs/claude/{k}", "5 older long lines hiddenshow them"]


class TestLogV2Http(ServerBase):
    def setUp(self):
        super().setUp()
        self.lkey, self.files, _t, _y = fill(self.repo)
        self.page = f"/api/term/logs/claude/{self.lkey}"

    def get(self, q):
        return self.req(self.page + q, "GET", headers={"Cookie": self.cookie})

    def test_log_pages_http_page_param(self):
        st, _h, b = self.get("?page=3")
        doc = json.loads(b)
        self.assertEqual((st, len(doc["lines"]), doc["pages"], doc["page"]), (200, 20, 3, 3))
        st, _h, b = self.get("?page=7")
        self.assertEqual((st, json.loads(b)["lines"], json.loads(b)["pages"]), (200, [], 3))
        for bad in ("?page=0", "?page=x", "?page=100", "?page=21", "?page=-1"):
            st, _h, _b = self.get(bad)
            self.assertEqual(st, 400, bad)

    def test_log_hidden_http_long_param(self):
        before = {f: f.read_bytes() for f in self.files}
        st, _h, b = self.get("")
        self.assertEqual((st, json.loads(b)["hidden"]), (200, 5))
        st, _h, b = self.get("?long=1")
        self.assertEqual((st, json.loads(b)["hidden"], json.loads(b)["total"]), (200, 0, 125))
        for bad in ("?long=2", "?long=yes"):
            st, _h, _b = self.get(bad)
            self.assertEqual(st, 400, bad)
        self.assertEqual({f: f.read_bytes() for f in self.files}, before)
