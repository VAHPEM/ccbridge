# -*- coding: utf-8 -*-
"""Typing through an input method, and a held Backspace. The event sequences are the ones recorded from ibus-unikey (Telex)
in Chrome, on Wayland (compositions only) and X11 (a keydown 229 before each), and in the app's WebKitGTK, and the rewrite of a word already put in
that other input methods do. The vendored xterm.js through the tab's own adapter in Chrome: each case is what the program
gets, played onto a line. The held key goes through a card (fake DOM) to programs that answer each key, answer several with
one output (as Claude Code does), or are stalled."""
import json
import os
import unittest

from chrome_page import CHROME, WEB, live, measure
from eureka_page_js import PJS
from test_web_board import NODE
from test_web_terminal import run_node

HEAD = """<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="%(web)s/vendor/xterm/xterm.css"><body>
<div id="t" style="width:600px;height:300px"></div><pre id="out">pending</pre>
<script>window.requestAnimationFrame = (f) => setTimeout(() => f(performance.now()), 16);</script>
<script src="%(web)s/vendor/xterm/xterm.js"></script><script src="%(web)s/vendor/xterm/addon-fit.js"></script><script src="%(web)s/term_base.js"></script><script src="%(web)s/term_keys.js"></script><script>
(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms)), res = {};
  const SELECTED = "OUTPUT LINE 1 of the program\\nOUTPUT LINE 2, which nobody typed";
  let t, a, out, guard;
  const view = () => document.querySelector(".composition-view");
  const key = (key, keyCode, o) => a.dispatchEvent(new KeyboardEvent("keydown", { key, keyCode, bubbles: true, cancelable: true, ...o }));
  const press = (c) => a.dispatchEvent(new KeyboardEvent("keypress", { key: c, charCode: c.charCodeAt(0), keyCode: c.charCodeAt(0), bubbles: true, cancelable: true }));
  const put = (data, inputType, isComposing, from) => {            // the browser's own edit: `data` in place of the selection
    const o = { data, inputType, isComposing, bubbles: true, cancelable: true, composed: true };
    a.dispatchEvent(new InputEvent("beforeinput", o));
    a.setRangeText(data || "", from === undefined ? a.selectionStart : from, a.selectionEnd, "end");
    a.dispatchEvent(new InputEvent("input", o));
  };
  const comp = (type, data) => a.dispatchEvent(new CompositionEvent(type, { data, bubbles: true }));
  /** One word composed as ibus-unikey does; `x11`: with its keydowns. `end` false: still open. */
  const compose = async (steps, { x11 = false, end = true, gap = 2, afterFirst = () => {} } = {}) => {
    let from = -1;
    for (const s of steps) {
      if (x11) key("Process", 229);
      if (from < 0) { comp("compositionstart", ""); from = a.selectionStart; }
      comp("compositionupdate", s); put(s, "insertCompositionText", true, from);
      if (s === steps[0]) afterFirst();
      if (gap) await wait(gap);
    }
    if (end) comp("compositionend", steps[steps.length - 1]);
  };
  const nbsp = () => { const e = a.selectionEnd; a.value = a.value.replace(/\\u00a0/g, " ").replace(/ $/, "\\u00a0"); a.setSelectionRange(e, e); };
  /** An edit as WebKitGTK does it: a space at the end of the textarea is U+00A0 until text follows. */
  const wkPut = (data, inputType, from) => {
    const o = { data, inputType, isComposing: true, bubbles: true, cancelable: true, composed: true };
    a.dispatchEvent(new InputEvent("beforeinput", o));
    a.setRangeText(data || "", from, a.selectionEnd, "end"); nbsp();
    a.dispatchEvent(new InputEvent("input", o));
  };
  /** One word in WebKitGTK, recorded: keydown 229 each; at the end the word is deleted and put in again, with what ended it. */
  const wk = async (steps, last, afterFirst = () => {}) => {
    const from = wkFrom();
    steps.forEach((s, i) => { key("Unidentified", 229); if (!i) comp("compositionstart", ""); comp("compositionupdate", s); wkPut(s, "insertCompositionText", from); if (!i) afterFirst(); });
    key("Unidentified", 229);
    if (steps.length) wkPut(null, "deleteCompositionText", from);
    wkPut(last, "insertFromComposition", from); comp("compositionend", last); await wait(5);
  };
  /** Recorded in WebKitGTK: where trailing spaces collapse (xterm's `nowrap`), one that a script wrote goes when text is put after it. */
  const wkFrom = () => { const at = a.selectionStart; return at - (/^(normal|nowrap)$/.test(getComputedStyle(a).whiteSpace) && a.value.slice(0, at).endsWith(" ")); };
  const up = () => a.dispatchEvent(new KeyboardEvent("keyup", { key: "Backspace", keyCode: 8, code: "Backspace", bubbles: true, cancelable: true }));
  const repeat = () => key("Backspace", 8, { code: "Backspace", repeat: true });
  /** `n` Backspaces of one hold; the key stays down until `up`. */
  const hold = (n) => { for (let i = 0; i < n; i++) key("Backspace", 8, { code: "Backspace", repeat: i > 0 }); };
  const plain = (c) => { press(c); put(c, "insertText", false); };         // a key the input method lets through, on Wayland
  const rewrite = (value) => { key("Process", 229); a.value = value; };    // the word replaced in the textarea
  const select = () => { a.value = SELECTED; a.select(); };                // xterm: the mouse selection, on Linux
  const line = () => { let l = []; for (const c of Array.from(out.join(""))) { if (c === "\\x7f") l.pop(); else l.push(c); } return l.join(""); };
  const run = async (name, fn) => {
    const box = document.getElementById("t"); box.replaceChildren();
    const A = { win: window }, p = { body: box }; for (const part of window.ccbTermParts.parts) part(A);
    guard = A.holdBack(p);                                                 // the card's guard first, as `mount` in term_card.js does
    out = []; t = window.ccbTermParts.makeAdapter(window).create(box, {}, "monospace", 13);
    t.onData((d) => { out.push(d); p.held.answered(Date.now()); }); t.focus(); a = document.querySelector(".xterm-helper-textarea");
    const r = await fn(); await wait(20);
    res[name] = r === undefined ? line() : r; t.dispose(); guard();
  };
  const TIENG = ["t", "ti", "tie", "tiê", "tiế", "tiến", "tiếng"], VIET = ["v", "vi", "vie", "viê", "viêt", "việt"];
"""

CASES = """
  await run("rewrite", async () => { rewrite("tiêng"); await wait(5); rewrite("tiếng"); });
  await run("rewrite_comma", async () => { rewrite("xin tiêng"); await wait(5); rewrite("xin tiếng,"); });
  await run("rewrite_shorter", async () => { rewrite("xin thuowr"); await wait(5); rewrite("xin thuở"); });
  await run("rewrite_fast", async () => { for (const v of ["a", "aa", "â", "ân", "ấn", "ấn."]) rewrite(v); });
  await run("rewrite_decomposed", async () => { rewrite("tie\\u0302ng"); await wait(5); rewrite("tie\\u0302\\u0301ng"); await wait(5); return out; });
  await run("rewrite_emoji", async () => { rewrite("a\\ud83d\\ude00"); await wait(5); rewrite("ab"); await wait(5); return out; });
  await run("append", async () => { rewrite("tiếng"); await wait(5); rewrite("tiếng."); await wait(5); return out; });
  for (const x11 of [false, true]) {
    const n = x11 ? "_x11" : "_wayland";
    await run("compose" + n, async () => { await compose([...TIENG, "tiếng "], { x11 }); await compose([...VIET, "việt,"], { x11 }); plain(" "); await wait(5); return out; });
    await run("select_then_word" + n, async () => { await compose([...TIENG, "tiếng "], { x11 }); select(); await compose([...VIET, "việt,"], { x11 }); });
    await run("select_in_word" + n, async () => { await compose(VIET.slice(0, 5), { x11, end: false }); select(); await wait(5); await compose(["việt", "việt,"], { x11 }); plain(" "); });
    await run("select_in_word_dot" + n, async () => { await compose(TIENG, { x11, end: false }); select(); await wait(5); if (x11) key("Process", 229); put("tiếng.", "insertText", false); await wait(5); plain(" "); });
  }
  await run("webkit_sentence", async () => { await wk(TIENG, "tiếng "); await wk([], ","); await wk([], " "); await wk(VIET, "việt."); await wk([], " "); return out; });
  await run("webkit_select", async () => { await wk(TIENG, "tiếng "); select(); await wk([], ","); await wk([], " "); await wk(VIET, "việt "); return out; });
  await run("webkit_backspace", async () => { await wk(TIENG, "tiếng "); await wk(VIET, "việt "); for (let i = 0; i < 2; i++) key("Backspace", 8, { repeat: i > 0 }); await wk(["n"], "n, "); return out; });
  await run("webkit_nbsp", async () => { await wk(["10"], "10\\u00a0km "); await wk([], ","); await wk([], "\\u00a0"); await wk([], "a"); await wk([], " "); await wk(["b"], "b"); return out; });
  await run("nbsp", async () => { await compose(["10\\u00a0km"]); key("Process", 229); put("\\u00a0", "insertText", false); await compose(["a b\\u00a0"]); return out; });
  await run("nbsp_rewrite", async () => { await compose(["10\\u00a0km"]); key("Process", 229); put("10 km", "insertReplacementText", false, 0); await wait(5); return out; });
  await run("busy_page", async () => { await compose(["rất", "rất "], { gap: 0 }); plain(","); await compose(["hay", "hay "], { gap: 0 }); });
  await run("preedit", async () => { await new Promise((r) => t.write("abc", r)); await wait(50); await compose(TIENG, { end: false }); const v = view(), r = [out.slice(), v.textContent, getComputedStyle(v).display, parseFloat(v.style.left) > 0 && v.style.left === a.style.left];
    comp("compositionend", "tiếng"); await wait(5); return [...r, out, getComputedStyle(v).display]; });
  await run("enter_in_word", async () => { await compose(TIENG, { end: false }); key("Enter", 13); comp("compositionend", "tiếng"); await wait(5); return out; });
  await run("blur_in_word", async () => { await compose(TIENG, { end: false }); a.blur(); await wait(5); t.focus(); await compose(["a", "a "]); });
  await run("backspace", async () => { await compose([...TIENG, "tiếng "]); key("Backspace", 8); await compose(["s", "s "]); await wait(5); return out; });
  await run("backspace_held", async () => { await compose([...TIENG, "tiếng "]); for (let i = 0; i < 40; i++) key("Backspace", 8, { repeat: i > 0 }); return [out.length, line()]; });
  await run("backspace_229", async () => { rewrite("tiếng"); await wait(5); for (let i = 0; i < 4; i++) { key("Backspace", 229); if (a.value) put("", "deleteContentBackward", false, a.value.length - 1); } });
  await run("backspace_229_empty", async () => { for (let i = 0; i < 3; i++) key("Backspace", 229); await wait(5); return out; });
  await run("english", async () => { for (const c of "hello,") key(c, c === "," ? 188 : c.toUpperCase().charCodeAt(0)); key(" ", 32); plain(" "); key("w", 87); key("A", 65, { shiftKey: true }); plain("A"); });
  await run("dead_key", async () => { key("Dead", 222); key("ê", 69); plain("ê"); await wait(5); return out; });
  await run("keys", async () => { rewrite("tiếng"); await wait(5); out.splice(0); key("Tab", 9, { shiftKey: true }); key("c", 67, { ctrlKey: true }); key("Enter", 13); return out; });
  await run("paste", async () => { rewrite("ab"); await wait(5); const d = new DataTransfer(); d.setData("text/plain", "dán, vào");
    a.dispatchEvent(new ClipboardEvent("paste", { clipboardData: d, bubbles: true, cancelable: true }));
    put("dán, vào", "insertFromPaste", false); await wait(5); rewrite(a.value + "c"); });             // the browser's own default action
"""

TAIL = """
  document.getElementById("out").textContent = JSON.stringify(res);
})().catch((e) => { document.getElementById("out").textContent = JSON.stringify({ error: String(e && e.stack || e) }); });
</script></body>"""

# Recorded in the app's window with ibus-unikey, "tiếng một nam " typed and Backspace held: a hold that ends right after a space;
# and Space down while Backspace still is: the input method takes the Space, so GTK goes on repeating Backspace.
HELD_THEN = """
  const N = ["n", "na", "nam"], M = ["m", "mô", "môt", "một"], typed = async () => { await wk(TIENG, "tiếng "); await wk(M, "một "); await wk(N, "nam "); out.splice(0); };
  const V = () => wk(VIET, "việt ");
  await run("word", async () => { await typed(); hold(4); up(); await V(); return out; });
  await run("space", async () => { await typed(); hold(4); up(); await wk([], " "); await V(); return out; });
  await run("space_after_word", async () => { await typed(); hold(5); up(); await wk([], " "); await V(); return out; });
  await run("space_while_down", async () => { await typed(); hold(5); await wk([], " "); repeat(); repeat(); up(); await V(); return out; });
  await run("space_while_down_chrome", async () => { await typed(); hold(5); put(" ", "insertText", false); repeat(); up(); await compose([...VIET, "việt "]); return out; });
  await run("word_while_down", async () => { await typed(); hold(4); await wk(VIET, "việt ", () => { repeat(); repeat(); up(); }); return out; });
  await run("word_while_down_chrome", async () => { await typed(); hold(4); await compose(VIET, { afterFirst() { repeat(); up(); } }); return out; });
  await run("next_press", async () => { await typed(); hold(5); await wk([], " "); repeat(); up(); hold(2); return out; });
  await run("next_press_release_lost", async () => { await typed(); hold(5); await wk([], " "); repeat(); hold(2); return out; });
  await run("shift_while_down", async () => { await typed(); hold(2); key("Shift", 16); repeat(); return out; });
  await run("hold_from_open_word", async () => { await typed(); key("Backspace", 229, { code: "Backspace" }); put("x", "insertCompositionText", true); out.splice(0); repeat(); return out; });
  // Recorded in Chrome on Wayland: the input method takes the first Backspaces of the hold, no keydown: the first one here is a repeat
  await run("hold_from_open_word_after_a_tap", async () => { await typed(); hold(1); up(); await compose(["n", "na", "nam", "na", "n", ""]); out.splice(0); repeat(); repeat(); repeat(); return out; });
"""
WANT_HELD = {
    "word": ["\x7f"] * 4 + ["việt "], "space": ["\x7f"] * 4 + [" ", "việt "], "space_after_word": ["\x7f"] * 5 + [" ", "việt "],
    "space_while_down": ["\x7f"] * 5 + [" ", "việt "], "space_while_down_chrome": ["\x7f"] * 5 + [" ", "việt "],
    "word_while_down": ["\x7f"] * 4 + ["việt "], "word_while_down_chrome": ["\x7f"] * 4 + ["việt"],
    "next_press": ["\x7f"] * 5 + [" ", "\x7f", "\x7f"], "next_press_release_lost": ["\x7f"] * 5 + [" ", "\x7f", "\x7f"],
    "shift_while_down": ["\x7f"] * 3, "hold_from_open_word": ["\x7f"], "hold_from_open_word_after_a_tap": ["\x7f"] * 3,
}

WANT = {
    "rewrite": "tiếng", "rewrite_comma": "xin tiếng,", "rewrite_shorter": "xin thuở", "rewrite_fast": "ấn.",
    "rewrite_decomposed": ["tie\u0302ng", "\x7f\x7f\x7fe\u0302\u0301ng"],        # one DEL per character, accents with it
    "rewrite_emoji": ["a\U0001f600", "\x7fb"], "append": ["tiếng", "."],
    "compose_wayland": ["tiếng ", "việt,", " "], "compose_x11": ["tiếng ", "việt,", " "],
    "select_then_word_wayland": "tiếng việt,", "select_then_word_x11": "tiếng việt,",
    "select_in_word_wayland": "việt, ", "select_in_word_x11": "việt, ",
    "select_in_word_dot_wayland": "tiếng. ", "select_in_word_dot_x11": "tiếng. ",
    "webkit_sentence": ["tiếng ", ",", " ", "việt.", " "], "webkit_select": ["tiếng ", ",", " ", "việt "],
    "webkit_backspace": ["tiếng ", "việt ", "\x7f", "\x7f", "n, "],
    "webkit_nbsp": ["10\u00a0km ", ",", "\u00a0", "a", " ", "b"], "nbsp": ["10\u00a0km", "\u00a0", "a b\u00a0"],
    "nbsp_rewrite": ["10\u00a0km", "\x7f\x7f\x7f km"],
    "busy_page": "rất ,hay ", "preedit": [[], "tiếng", "block", True, ["tiếng"], "none"],
    "enter_in_word": ["tiếng", "\r"], "blur_in_word": "tiếnga ",
    "backspace": ["tiếng ", "\x7f", "s "], "backspace_held": [41, ""], "backspace_229": "t", "backspace_229_empty": ["\x7f"] * 3,
    "english": "hello, wA", "dead_key": ["ê"], "keys": ["\x1b[Z", "\x03", "\r"], "paste": "abdán, vàoc",
}

# Backspace held for 2 s (a repeat every 30 ms after 500 ms) over a card; the program takes `ms` for each one it
# gets, or with `all` for all that wait (one output for them, as Claude Code draws)
HELD = """
  const run = async (ms, echo, all) => {
    const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, {state: "running", exit_code: null}]}});
    await t.openAll();
    const x = t.liveX()[0], ws = t.WS.live()[0], body = x.el, real = Date.now;
    let now = 1e6, busy = 0, taken = 0, got = 0, done = 0, up = 0, last = 0;
    Date.now = () => now;
    try {
      const before = ws.sent.length;
      for (; now < 1e6 + 20000; now++) {
        const at = now - 1e6;
        if (at === 0 || (at >= 500 && at <= 2000 && (at - 500) %% 30 === 0)) {
          const ev = { key: "Backspace", keyCode: 8, repeat: at > 0, stopped: false, preventDefault() {}, stopImmediatePropagation() { this.stopped = true; } };
          for (const fn of (body.listeners.keydown || []).slice()) if (!ev.stopped) fn(ev);
          if (!ev.stopped) x.type("\\x7f");
          up = now;
        }
        got = ws.sent.slice(before).filter((m) => m.type === "input" && m.data === "\\x7f").length;
        if (!busy && done < got) { busy = now + ms; taken = all ? got : done + 1; }
        if (busy && now >= busy) { busy = 0; done = taken; last = now; if (echo) ws.bin("x"); }
      }
    } finally { Date.now = real; }
    return { sent: got, done, after: last - up };
  };
  return [await run(5, true), await run(65, true, true), await run(95, true, true), await run(50, true), await run(5, false)];
"""


class TermIme(unittest.TestCase):
    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def test_term_ime_what_is_shown_reaches_the_program(self):
        out = measure((HEAD + CASES + TAIL) % {"web": WEB.as_uri()})
        self.assertNotIn("error", out)
        for name, want in WANT.items():
            with self.subTest(name):
                self.assertEqual(out.get(name), want)
        self.assertEqual(sorted(out), sorted(WANT))

    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def test_term_ime_text_after_a_held_backspace(self):
        out = measure((HEAD + HELD_THEN + TAIL) % {"web": WEB.as_uri()})
        self.assertNotIn("error", out)
        for name, want in WANT_HELD.items():
            with self.subTest(name):
                self.assertEqual(out.get(name), want)
        self.assertEqual(sorted(out), sorted(WANT_HELD))


REAL = """<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="%(web)s/vendor/xterm/xterm.css">
<textarea id="src"></textarea><div id="t" style="width:600px;height:300px"></div>
<script src="%(web)s/vendor/xterm/xterm.js"></script><script src="%(web)s/vendor/xterm/addon-fit.js"></script><script src="%(web)s/term_base.js"></script><script>
const out = [], t = window.ccbTermParts.makeAdapter(window).create(document.getElementById("t"), {}, "monospace", 13);
t.onData((d) => out.push(d)); const ready = new Promise((r) => t.write("prompt> \\x1b[?2004h", r));</script>"""


class TermRealPaste(unittest.TestCase):
    """Chrome's own paste: it puts the text into the textarea after xterm sent it, which no synthetic event does."""

    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def test_term_ime_real_paste_arrives_once(self):
        pasted = "\x1b[200~một\rhai\r\x1b[201~"
        with live(REAL % {"web": WEB.as_uri()}) as (call, js):
            def key(name, code, modifiers, command):
                for kind in ("rawKeyDown", "keyUp"):
                    call("Input.dispatchKeyEvent", type=kind, key=name, windowsVirtualKeyCode=code, modifiers=modifiers,
                         commands=[command] if kind == "rawKeyDown" else [])

            def compose(text, end=True):
                call("Input.imeSetComposition", text=text, selectionStart=len(text), selectionEnd=len(text))
                if end:
                    call("Input.insertText", text=text)

            def paste():
                key("V", 86, 10, "paste")                              # Ctrl+Shift+V

            def sent():
                return js("new Promise((r) => setTimeout(() => r(out.splice(0)), 100))")

            js("ready.then(() => 1)")
            js('src.value = "một\\nhai\\n"; src.focus(); src.select()')
            key("c", 67, 2, "copy")
            js("t.focus()")
            paste()
            self.assertEqual(sent(), [pasted])
            compose("tiếng")
            paste()
            paste()
            compose("việt")
            self.assertEqual(sent(), ["tiếng", pasted, pasted, "việt"])
            compose("tiếng", end=False)                                # a paste in an open word: the word first
            paste()
            self.assertEqual(sent(), ["tiếng", pasted])

    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def test_term_ime_real_paste_with_other_descriptors_open(self):
        for n in range(8):                                             # the helper must not mind which numbers it gets
            with self.subTest(n):
                extra = [os.dup(1) for _ in range(n)]
                try:
                    with live("<!doctype html>") as (_, js):
                        self.assertEqual(js("1 + 1"), 2)
                finally:
                    for fd in extra:
                        os.close(fd)

    @unittest.skipIf(CHROME is None, "Chrome not installed")
    def test_term_ime_real_drop_arrives_once(self):
        dropped = "\x1b[200~một\rhai\r\x1b[201~"
        with live(REAL % {"web": WEB.as_uri()}) as (call, js):
            def compose(text, end=True):
                call("Input.imeSetComposition", text=text, selectionStart=len(text), selectionEnd=len(text))
                if end:
                    call("Input.insertText", text=text)

            def drop(mime="text/plain", data="một\nhai\n"):
                for kind in ("dragEnter", "dragOver", "drop"):
                    call("Input.dispatchDragEvent", type=kind, x=300, y=150,
                         data={"items": [{"mimeType": mime, "data": data}], "dragOperationsMask": 1})

            def sent():
                return js("new Promise((r) => setTimeout(() => r(out.splice(0)), 100))")

            js("ready.then(() => 1)")
            js("src.focus()")
            drop()                                                     # the terminal has no focus yet: it gets it
            self.assertEqual((sent(), js("document.activeElement.className")), ([dropped], "xterm-helper-textarea"))
            compose("tiếng")
            drop()
            drop()
            compose("việt")
            self.assertEqual(sent(), ["tiếng", dropped, dropped, "việt"])
            compose("tiếng", end=False)                                # a drop in an open word: the word first
            drop()
            compose("việt")
            self.assertEqual(sent(), ["tiếng", dropped, "việt"])
            for kind in ("mousePressed", "mouseReleased"):             # xterm puts its textarea under the mouse
                call("Input.dispatchMouseEvent", type=kind, x=300, y=150, button="middle", clickCount=1)
            self.assertEqual(js("document.elementFromPoint(300, 150).className"), "xterm-helper-textarea")
            sent()
            drop()
            compose("nam")
            self.assertEqual(sent(), [dropped, "nam"])
            drop("text/html", "<b>x</b>")                              # no plain text: at most once, and no DEL after it
            compose("ai")
            self.assertNotIn("\x7f", "".join(sent()))


class TermHeldBackspace(unittest.TestCase):
    @unittest.skipIf(NODE is None, "node not installed")
    def test_term_ime_next_press_after_a_held_backspace(self):
        self.assertEqual(run_node("""
          require(%s);
          const h = require(%s).heldLimit(), out = [h.pass(0, false), h.pass(500, true)];
          h.typed();
          out.push(h.pass(530, true), h.pass(560, true), h.pass(600, false), h.pass(1100, true));
          h.typed();                                           // its release went to another window: the next press looks like a repeat
          out.push(h.pass(1130, true), h.pass(4000, true));
          h.typed(); h.released();                             // a hold whose press the input method took starts with a repeat
          out.push(h.pass(4030, true));
          return out;
        """ % (json.dumps(str(WEB / "term_keys.js")), json.dumps(str(WEB / "term_base.js")))),
            [True, True, False, False, True, True, False, True, True])

    @unittest.skipIf(NODE is None, "node not installed")
    def test_term_ime_guard_is_first_on_the_card_after_a_held_backspace(self):
        """`imeInput` listens on the same element: put on first, it would take a dropped repeat for the end of the word."""
        self.assertEqual(run_node("""
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [null, {state: "running", exit_code: null}]}});
          await t.openAll();
          return t.liveX().map((x) => x.keysBefore);
        """), [1])

    @unittest.skipIf(NODE is None, "node not installed")
    def test_term_ime_failed_start_leaves_no_guard_after_a_held_backspace(self):
        """An Eureka card keeps its element and tries again. A guard left on it hears no output and drops most repeats."""
        self.assertEqual(run_node(PJS + """
          const t = await boot([ROWS.shared]), T = t.win.Terminal, open = T.prototype.open, seen = [];
          const click = async (l) => { t.btn(t.card("shared"), l).click(); await H.settle(); await t.openAll(); };
          await click("Hide terminal");
          T.prototype.open = (e) => { seen.push(e); throw new Error("no canvas"); };
          for (let i = 0; i < 2; i++) { await click("Show terminal"); await click("Hide terminal"); }
          T.prototype.open = open;
          await click("Show terminal");
          const x = t.liveX().pop(), on = x.keysBefore, body = x.el;
          await click("Hide terminal");
          const count = (k) => (body.listeners[k] || []).length;
          return [seen.length > 1 && seen.every((e) => e === body), on, count("keyup"), count("beforeinput")];
        """), [True, 1, 0, 0])

    @unittest.skipIf(NODE is None, "node not installed")
    def test_term_ime_held_backspace_only_a_stalled_pane_is_guarded(self):
        fast, two, three, slow, stalled = run_node(HELD.replace("%%", "%"))
        for name, r in (("each", fast), ("one output for 2-3", two), ("one output for 3-4", three)):
            with self.subTest(name):
                self.assertEqual((r["sent"], r["done"]), (52, 52))      # the press and all 51 repeats
                self.assertLessEqual(r["after"], 2 * 95)                # ... and it stops with the key
        self.assertEqual((slow["sent"], slow["done"]), (52, 52))        # 50 ms for each key: all, so a backlog stays (docs)
        self.assertLessEqual(stalled["sent"], 1 + 16)                   # no output at all: few pile up
        self.assertGreaterEqual(stalled["sent"], 8)                     # ... but it goes on (a password prompt shows no echo)

    @unittest.skipIf(NODE is None, "node not installed")
    def test_term_ime_held_limit(self):
        self.assertEqual(run_node("""
          require(%s);
          const L = require(%s), out = {};
          let h = L.heldLimit();
          out.presses = Array.from({length: 20}, (_, i) => h.pass(1000 + i, false)).every(Boolean);     // no answer to any
          for (const every of [1, 2, 3]) {                     // one output for `every` repeats, 100 ms late
            h = L.heldLimit(); let n = 0; const due = [];
            for (let t = 0; t < 2000; t++) {
              if (due[0] === t) { due.shift(); h.answered(t); }
              if (t %% 30 === 0 && h.pass(t, t > 0) && ++n %% every === 0) due.push(t + 100);
            }
            out["every" + every] = n;
          }
          for (const rate of [10, 30, 33]) {                   // a pane that wakes up after 2 s
            h = L.heldLimit(); let n = 0;
            for (let t = 0; t <= 2000; t += rate) if (h.pass(t, true)) n++;
            h.answered(2001);
            out["stalled" + rate] = [n <= 16, h.pass(2002, true), h.pass(2003, true)];
          }
          return out;
        """ % (json.dumps(str(WEB / "term_keys.js")), json.dumps(str(WEB / "term_base.js")))),
            {"presses": True, "every1": 67, "every2": 67, "every3": 67, **{"stalled%d" % r: [True] * 3 for r in (10, 30, 33)}})


if __name__ == "__main__":
    unittest.main()
