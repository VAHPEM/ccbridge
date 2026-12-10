# -*- coding: utf-8 -*-
"""The Log tab page for Ve (logs.js / logs.css, fake DOM fed with the real server's answers): the who cell shows the
server's readable `who` with the raw `by` as its title (whoName's older rule without `who`), the header's
"Show all" / "Important only" toggle (all=1, Claude stream only), the "N progress lines hidden · Show all" line, kind
tags on non-progress rows, their contrast (>= 7:1, both themes) and sizes."""
import json
import re
from pathlib import Path

from test_log_tab_ui import BOARD_CSS, LOGS_CSS, _ratio, _vars
from test_log_tab_v2 import css_rule, home, needs_node, node  # noqa: F401  (fixtures)

from ccbridge import logread, logs

import pytest

TASK = "t1210-170641-w2-t3-merge-queue-surviv"


@pytest.fixture
def pdata(home, tmp_path):
    d = home / "tasks" / TASK
    d.mkdir(parents=True)
    (d / "task.json").write_text(json.dumps({"title": "Merge queue survives a restart"}))
    repo = tmp_path / "myrepo"
    repo.mkdir()
    rows = [("old line", None, "info", "pane 2"), ("chatter", "progress", "info", "shell"),
            ("merged the fix", "merge", "info", TASK + "/j1"), ("chose B", "decision", "info", "pane 7"),
            ("it broke", "problem", "warn", "shell"), ("done stage", "milestone", "info", "pane 1"),
            ("Ve please answer", "needs-ve", "info", "shell"), ("more chatter", "progress", "info", "shell")]
    for msg, kind, level, by in rows:
        logs.write(msg, repo=str(repo), by=by, kind=kind, level=level)
    key = logs.repo_key(str(repo))
    base = f"/api/term/logs/claude/{key}"
    routes = {"/api/term/logs": logread.index(), base: logread.query("claude", key),
              base + "?all=1": logread.query("claude", key, all_rows=True)}
    p = routes[base]
    old = json.loads(json.dumps(p))
    for r in old["lines"]:
        r.pop("who", None)
    return {"key": key, "routes": routes, "old": old}


@needs_node
def test_log_who_page_cell_and_hover(pdata):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      const who = m.cls("lgby").map((e) => [e.textContent, e.getAttribute("title")]);
      const x = mk();
      x.srv.routes["/api/term/logs/claude/" + D.key] = { status: 200, body: D.old };
      x.lg.show("claude", D.key); await H.settle();
      return { who, old: x.cls("lgby").map((e) => e.textContent) };
    """, pdata)
    assert out["who"] == [["Shell", "shell"], ["Orchestrator pane 1", "pane 1"], ["Shell", "shell"],
                          ["Eureka", "pane 7"], ["Worker · Merge queue survives a restart", TASK + "/j1"],
                          ["Orchestrator pane 2", "pane 2"]]
    assert out["old"] == ["shell", "pane 1", "shell", "Eureka", "w2-t3-merge-queue-surviv", "pane 2"]   # no `who`


@needs_node
def test_log_important_toggle_header_and_hidden_line(pdata):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      const r = { rows: m.cls("lgmsg").map((e) => e.textContent), notice: m.cls("lgnotice")[0].textContent,
                  head: m.cls("lghead")[0].findAll((e) => e.tagName === "BUTTON").map((b) => b.textContent) };
      m.cls("lgnotice")[0].findAll((e) => e.tagName === "BUTTON")[0].click(); await H.settle();
      r.all = m.cls("lgmsg").map((e) => e.textContent);
      r.allPath = m.paths().slice(-1)[0];
      r.allHead = m.cls("lghead")[0].findAll((e) => e.tagName === "BUTTON").map((b) => b.textContent);
      r.allNotice = m.cls("lgnotice")[0].textContent;
      m.btn("Important only").click(); await H.settle();
      r.back = m.cls("lgmsg").length;
      r.backPath = m.paths().slice(-1)[0];
      m.lg.show("mast", D.key); await H.settle();
      r.mastHead = m.cls("lghead")[0].findAll((e) => e.tagName === "BUTTON").map((b) => b.textContent);
      return r;
    """, pdata)
    assert out["rows"] == ["Ve please answer", "done stage", "it broke", "chose B", "merged the fix", "old line"]
    assert out["notice"] == "2 progress lines hiddenShow all"
    assert out["head"] == ["Show all", "Refresh"]
    assert len(out["all"]) == 8 and out["allPath"].endswith("?all=1")
    assert out["allHead"] == ["Important only", "Refresh"] and out["allNotice"] == ""
    assert out["back"] == 6 and "all=" not in out["backPath"]
    assert out["mastHead"] == ["Refresh"]


@needs_node
def test_log_kind_tag_rows(pdata):
    out = node("""
      const m = mk();
      m.lg.show("claude", D.key); await H.settle();
      m.btn("Show all").click(); await H.settle();
      return m.cls("lgrow").map((r) => [r.byClass("lgmsg")[0].textContent, r.className.split(" ").filter((c) => /^t[12]$/.test(c)).join(""),
        r.byClass("lgtag").map((t) => [t.textContent, t.className])]);
    """, pdata)
    tags = {msg: (t, tg) for msg, t, tg in out}
    assert tags["chatter"] == ("", []) and tags["old line"] == ("", [])
    assert tags["merged the fix"] == ("t1", [["merge", "lgtag lgkind k-merge"]])
    assert tags["chose B"] == ("t1", [["decision", "lgtag lgkind k-decision"]])
    assert tags["done stage"] == ("t1", [["milestone", "lgtag lgkind k-milestone"]])
    assert tags["Ve please answer"] == ("t1", [["needs Ve", "lgtag lgkind k-needs-ve"]])
    assert tags["it broke"] == ("t2", [["warn", "lgtag"], ["problem", "lgtag lgkind k-problem"]])


def test_log_kind_tag_contrast_and_size():
    board, css = Path(BOARD_CSS).read_text(), Path(LOGS_CSS).read_text()
    bl, ll = board.index("prefers-color-scheme: light"), css.index("prefers-color-scheme: light")
    themes = {"dark": {**_vars(board[:bl]), **_vars(css[:ll])},
              "light": {**_vars(board[:bl]), **_vars(board[bl:]), **_vars(css[:ll]), **_vars(css[ll:])}}
    for name, v in themes.items():
        for kind in ("merge", "milestone", "decision", "problem", "needs-ve"):
            tok = re.search(r"\.k-" + re.escape(kind) + r"\b[^{]*\{color:var\((--[\w-]+)\)", css).group(1)
            for bg in ("--bg", "--hover", "--sub"):
                assert _ratio(v[tok], v[bg]) >= 7, (name, kind, tok, bg)
    assert "font-size:13px" in css_rule(".lgtag") and "text-transform:uppercase" in css_rule(".lgtag")
