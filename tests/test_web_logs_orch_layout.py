# -*- coding: utf-8 -*-
"""The Log tab's who-is-doing-what table: column classes, no-wrap short columns, clamped long cells, CSS rules."""
import re
import unittest
from pathlib import Path

from test_web_logs_orch import data, home, node  # noqa: F401  (fixtures + driver)

CSS = (Path(__file__).resolve().parent.parent / "ccbridge" / "web" / "logs.css").read_text()
LONGC = ["Open plans", "Status", "Waits for"]


def rule(sel):
    m = re.search(r"(?:^|[},\n])" + re.escape(sel) + r"\{([^}]*)\}", CSS)
    assert m, sel
    return m.group(1)


def table(data):
    return node("""
      const m = mk();
      m.lg.show("orch", "all"); await H.settle();
      m.lg.host.byClass("lgwhosum")[0].click(); m.lg.host.byClass("lgwhoall")[0].click();   // collapsed by default
      const tab = m.lg.host.byClass("lgwhotab")[0];
      const trs = tab.findAll((e) => e.tagName === "TR");
      const cls = (tr) => tr.childNodes.map((c) => c.className);
      return { head: cls(trs[0]), row: cls(trs[1]), cols: tab.findAll((e) => e.tagName === "COL").map((c) => c.className),
               clamps: trs[1].findAll((e) => e.hasClass("lgwho-clamp")).map((e) => [e.textContent, e.getAttribute("title")]),
               empty: trs[2].findAll((e) => e.hasClass("lgwho-clamp")).map((e) => [e.textContent, e.getAttribute("title")]),
               wrap: tab.parentNode && tab.parentNode.className };
    """, data)


def test_orchlog_layout_short_cells_nowrap(data):
    o = table(data)
    for i in (0, 1, 5, 6):
        assert "lgwho-s" in o["row"][i] and "lgwho-s" in o["head"][i]


def test_orchlog_layout_short_colgroup(data):
    o = table(data)
    assert o["cols"] == ["lgwho-cs", "lgwho-cs", "lgwho-cl", "lgwho-cl", "lgwho-cl", "lgwho-cs", "lgwho-cs"]


def test_orchlog_layout_short_css_nowrap_no_break_all():
    assert "white-space:nowrap" in rule(".lgwhotab .lgwho-s")
    assert "break-all" not in CSS and "anywhere" not in CSS.split(".lgwhotab")[1].split("\n")[0]
    assert "word-break:normal" in rule(".lgwhotab th,.lgwhotab td") or "word-break:normal" in CSS


def test_orchlog_layout_short_narrow_scrolls():
    assert "overflow-x:auto" in rule(".lgwhowrap")
    assert re.search(r"min-width:\d+px", rule(".lgwhotab"))


def test_orchlog_layout_long_cells_clamped(data):
    o = table(data)
    for i in (2, 3, 4):
        assert "lgwho-l" in o["row"][i] and "lgwho-l" in o["head"][i]
    assert len(o["clamps"]) == 3


def test_orchlog_layout_long_title_has_full_text(data):
    o = table(data)
    for text, title in o["clamps"]:
        assert title == text
    assert o["clamps"][2][1].startswith("t1211-000001-x") and "2 open questions" in o["clamps"][2][1]
    assert o["empty"] == [["-", None]] * 3


def test_orchlog_layout_long_css_clamp_and_max_width():
    c = rule(".lgwhotab .lgwho-clamp")
    assert "-webkit-line-clamp:3" in c and "word-break:normal" in c and "overflow-wrap:break-word" in c
    w = rule(".lgwhotab .lgwho-l")
    assert re.search(r"max-width:(40|3\d)%", w)
