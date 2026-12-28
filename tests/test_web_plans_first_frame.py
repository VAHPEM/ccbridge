# -*- coding: utf-8 -*-
"""The plan list's first frame paints the panel's upper part alone, the next one all of it; the dimmed ground, which
paints the whole window again, comes after them. Nothing moves meanwhile, and a click beside the panel means the same."""
import json
import unittest

import chrome_page
import pytest
from test_web_terminal import NODE, plans_at_once

FRAMES = """
  const frames = [], ends = [];
  t.win.requestAnimationFrame = (fn) => { frames.push(fn); return frames.length; };
  t.doc.removeEventListener = (type, fn) => { t.doc.listeners[type] = (t.doc.listeners[type] || []).filter((x) => x !== fn); };
  const frame = () => { for (const fn of frames.splice(0)) fn(0); };
  const ground = () => { const d = t.dlg(); return d ? d.parentNode.className : null; };
  const held = () => ["pointerdown", "mousedown", "wheel"].map((k) => (t.doc.listeners[k] || []).length);
  const El = Object.getPrototypeOf(t.doc.body), played = [];
  El.getAnimations = function () { const a = { of: this.className, currentTime: 0 }; played.push(a); return [a]; };
  El.getBoundingClientRect = () => ({ left: 100, right: 500, top: 50, bottom: 900 });
  const beside = (type, target, clientX = 20, clientY = 400) => { const ev = t.doc.dispatch(type, { type, target, clientX, clientY, stopped: 0, stopPropagation() { this.stopped++; } });
    return [ev.stopped, !!ev.defaultPrevented]; };
  await t.key("Escape");
"""


def run(body):
    return plans_at_once(FRAMES + body)


@unittest.skipIf(NODE is None, "node not installed")
def test_plans_first_frame_is_the_panel_and_the_ground_follows():
    out = run("""
      const before = held(), r = {};
      t.plansBtn("ccbridge").click();
      r.first = [ground(), rows().length, t.doc.activeElement === rows()[0], lists(), held().map((n, i) => n - before[i])];
      r.played = played.map((a) => [a.of, a.currentTime]);
      const was = rows();
      frame(); r.painting = ground();
      frame(); r.whole = ground();
      await after(50); r.next = [ground(), same(was), t.doc.activeElement === was[0], held().map((n, i) => n - before[i])];
      await t.settle(); r.left = frames.length; r.playedOnce = played.length;
      return r;
    """)
    assert out["first"] == ["dlgbk first cut", 4, True, 2, [1, 1, 1]]
    assert out["played"] == [["dlg dplans", 40]]            # the fade has something to read in the first frame
    assert out["painting"] == "dlgbk first cut"                 # this callback runs before the first frame is painted
    assert out["whole"] == "dlgbk first"
    assert out["next"] == ["dlgbk", True, True, [0, 0, 0]]
    assert (out["left"], out["playedOnce"]) == (0, 1)


@unittest.skipIf(NODE is None, "node not installed")
def test_plans_first_frame_a_click_beside_never_reaches_the_page():
    out = run("""
      const r = {}, btn = t.plansBtn("ccbridge");
      btn.click();
      r.inside = beside("mousedown", rows()[1]);
      r.down = beside("mousedown", t.page()); r.wheel = beside("wheel", t.page()); r.open = !!t.dlg();
      r.lower = [...beside("click", t.page(), 200, 800), !!t.dlg()];        // where the panel's lower part will be
      r.click = beside("click", t.page()); r.closed = !t.dlg(); r.focus = t.doc.activeElement === btn;
      r.after = beside("mousedown", t.page());
      btn.click(); const second = t.dlg().parentNode;        // opened again before the first one's frames ran
      frame(); frame(); await after(50); r.again = [ground(), t.dlg().parentNode === second];
      await t.key("Escape"); r.free = beside("mousedown", t.page()); r.end = !t.dlg();
      return r;
    """)
    assert out["inside"] == [0, False]
    assert out["down"] == out["wheel"] == out["click"] == [1, True]
    assert out["lower"] == [1, True, True]
    assert out["open"] and out["closed"] and out["focus"]
    assert out["after"] == out["free"] == [0, False]
    assert out["again"] == ["dlgbk", True] and out["end"]


@unittest.skipIf(NODE is None, "node not installed")
def test_plans_first_frame_the_ground_comes_between_press_and_release():
    """The browser gives such a click to the body, the nearest parent of both places: neither the page nor the ground.
    A layer that opens over the dialog later keeps its own clicks (Enter on a row is a click at 0,0)."""
    out = run("""
      const before = held(), btn = t.plansBtn("ccbridge"), r = {};
      btn.click(); beside("pointerdown", t.page());
      frame(); frame(); await after(50); r.ground = [ground(), !!t.dlg()];
      const layer = t.doc.createElement("div"), row = t.doc.createElement("a");       // the finder, opened over the list
      layer.append(row); t.doc.body.append(layer);
      r.layer = [...["mousedown", "click", "wheel"].map((k) => beside(k, row)), beside("click", row, 0, 0), !!t.dlg()];
      t.doc.body.removeChild(layer);
      beside("click", t.doc.body);
      r.end = [!t.dlg(), t.doc.activeElement === btn, held().map((n, i) => n - before[i])];
      btn.click(); beside("pointerdown", t.page()); frame(); frame(); await after(50);
      t.doc.body.append(layer);                             // the finder closes at a press beside it: the body may get that click
      r.next = [beside("pointerdown", layer), held().map((n, i) => n - before[i])];
      t.doc.body.removeChild(layer);
      r.later = [beside("click", t.doc.body), !!t.dlg()];
      return r;
    """)
    assert out["ground"] == ["dlgbk", True]
    assert out["layer"] == [[0, False]] * 4 + [True]
    assert out["end"] == [True, True, [0, 0, 0]]
    assert out["next"] == [[0, False], [0, 0, 0]] and out["later"] == [[0, False], True]


@unittest.skipIf(NODE is None, "node not installed")
def test_plans_first_frame_steps_end_without_frames_and_with_the_dialog():
    out = run("""
      const before = held(), more = () => held().map((n, i) => n - before[i]), r = {}, btn = t.plansBtn("ccbridge");
      const clocks = (ms) => [...t.timers.pending].filter(([, x]) => x.delay === ms);
      btn.click(); r.hidden = [ground(), clocks(1000).length];      // a window that draws nothing: no frame is ever run
      for (const [id, x] of clocks(1000)) { t.timers.pending.delete(id); x.fn(); }
      r.late = [ground(), more()];
      frame(); frame(); r.shown = ground();                         // drawn again later: it does not go back
      await t.key("Escape"); btn.click();
      await t.key("Tab"); r.tab = t.dlg().contains(t.doc.activeElement);
      await t.key("Escape");
      r.escape = [ground(), more(), clocks(1000).length, t.doc.activeElement === btn];
      frame(); frame(); r.after = [ground(), more(), clocks(50).length];
      t.doc.hidden = true; btn.click(); r.away = [ground(), more(), clocks(1000).length];
      return r;
    """)
    assert out["hidden"] == ["dlgbk first cut", 1]
    assert out["late"] == ["dlgbk", [0, 0, 0]] and out["shown"] == "dlgbk"
    assert out["tab"]
    assert out["escape"] == [None, [0, 0, 0], 0, True]
    assert out["after"] == [None, [0, 0, 0], 0]
    assert out["away"] == ["dlgbk", [0, 0, 0], 0]


@pytest.mark.skipif(chrome_page.CHROME is None, reason="no Chrome")
@pytest.mark.parametrize("many", [3, 40])
def test_plans_first_frame_nothing_moves_when_the_ground_comes(many):
    rows = "".join('<button class="dplan"><span class="ico i-run"></span><span class="dpt"><span class="dpn">P%d</span>'
                   '<span class="dpl">Name</span></span><span class="dps">1 of 2 steps</span></button>' % i for i in range(many))
    css = "".join('<link rel="stylesheet" href="%s">' % (chrome_page.WEB / f).as_uri() for f in ("board.css", "shell.css"))
    got = chrome_page.measure("""<!doctype html><meta charset="utf-8">%s<body><div class="dlgbk first cut"><div class="dlg dplans">
      <div class="dpsec">%s</div></div></div><pre id="out">pending</pre><script>
      const q = (s) => document.querySelector(s), bk = q(".dlgbk"), out = [];
      const box = (e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; };
      const edge = () => { const s = getComputedStyle(bk, "::after"); if (s.content === "none") return null;
        return {end: parseFloat(s.top) + parseFloat(s.height), line: s.borderBottomWidth + " " + s.borderBottomColor, round: s.borderBottomLeftRadius,
          panel: getComputedStyle(q(".dplans")).borderBottomWidth + " " + getComputedStyle(q(".dplans")).borderBottomColor}; };
      const look = () => ({panel: box(q(".dplans")), last: box(q(".dplan:last-child")), ground: box(bk),
        back: getComputedStyle(bk).backgroundColor, shadow: getComputedStyle(q(".dplans")).boxShadow, all: [innerWidth, innerHeight],
        round: getComputedStyle(bk).borderBottomLeftRadius, own: getComputedStyle(q(".dplans")).borderBottomLeftRadius, edge: edge()});
      const cut = look(); bk.className = "dlgbk first"; const first = look(); bk.className = "dlgbk"; const then = look();
      q("#out").textContent = JSON.stringify({cut, first, then});</script>""" % (css, rows))
    cut, first, then = got["cut"], got["first"], got["then"]
    assert cut["panel"] == then["panel"] and cut["last"] == then["last"], json.dumps(got)
    assert cut["ground"][:3] == then["panel"][:3] and cut["ground"][3] <= min(then["panel"][3], cut["all"][1] / 1.3)
    edge = cut["edge"]                                      # the cut panel ends like the whole one: its border and its corners
    assert edge and edge["line"] == edge["panel"] and edge["round"] == cut["round"] == cut["own"] != "0px", json.dumps(got)
    if many == 40:
        assert abs(edge["end"] - cut["ground"][3]) < 0.1, json.dumps(got)
    assert first["edge"] is None and then["edge"] is None
    assert first["panel"] == then["panel"] and first["last"] == then["last"], json.dumps(got)
    assert first["ground"] == first["panel"]                # so only these pixels are painted
    assert then["ground"] == [0, 0] + then["all"]
    assert first["back"] == "rgba(0, 0, 0, 0)" and first["shadow"] == "none"
    assert then["back"] != first["back"] and then["shadow"] != "none"
