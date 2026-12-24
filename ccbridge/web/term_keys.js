/* ccbridge Terminal tab, the phone key bar (G-16): under each card's terminal a row of keys a phone keyboard lacks (Esc,
   Tab, Shift-Tab, arrows, Enter, Ctrl-C, 1 2 3 y n: how Ve answers Claude Code's prompts) and a text box with Send (the
   text, then Enter); the keys hide behind one toggle on the text line, closed by default. Shown only on narrow or touch screens (mobile.css: `.tkeys` is hidden elsewhere). Every key goes
   through the very input path xterm's own typing uses (`send(p, {type: "input", data})`, term_conn.js): no other route,
   no change to who may type (only Ve's logged-in page; ccbridge never types into a pane). iOS: the keyboard shrinks the
   visual viewport, not the layout one: the focused card's key bar is scrolled back into view (visualViewport resize).
   Its labels never name the pane (a pane's name changes with the poll, term_card.paintName).
   A part of the view (`L.parts`, before term_card.js, which calls `A.keyBar(p)` and `A.fontSize()`). */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { isStr } = L;
  // [label, bytes sent, aria-label]: the escape sequences a VT100 / xterm keyboard sends
  const KEYS = [["Esc", "\x1b", "Escape"], ["Tab", "\t", "Tab"], ["⇧Tab", "\x1b[Z", "Shift-Tab"],
    ["↑", "\x1b[A", "arrow up"], ["↓", "\x1b[B", "arrow down"], ["←", "\x1b[D", "arrow left"], ["→", "\x1b[C", "arrow right"],
    ["⏎", "\r", "Enter"], ["^C", "\x03", "Control-C"], ["1", "1", "1"], ["2", "2", "2"], ["3", "3", "3"], ["y", "y", "y"], ["n", "n", "n"]];
  const ENTER_MS = 80;            // Send: Enter goes apart from the text, or Claude Code takes "text\r" as a paste
  const NARROW = "(max-width: 600px)";
  L.KEYS = KEYS;
  L.SEND_ENTER_MS = ENTER_MS;

  L.parts.push(function (A) {
    const { env, el, button, send, setMsg, doc, win } = A;

    /** One key or text into the pane; a closed connection says so instead of dropping it silently. A Send's Enter
     *  still waiting goes first, so keys never overtake it. */
    function put(p, data) {
      flushEnter(p);
      return raw(p, data);
    }
    function raw(p, data) {
      if (send(p, { type: "input", data })) return true;
      if (A.alive(p)) setMsg(p, "Not connected: nothing was sent.");
      return false;
    }
    function flushEnter(p) {
      if (!p.enterTimer) return;
      env.clearTimeout(p.enterTimer);
      p.enterTimer = null;
      raw(p, "\r");
    }
    function sendText(p, box) {
      const text = isStr(box.value) ? box.value : "";
      if (!text) { put(p, "\r"); return; }
      if (!put(p, text)) return;                 // the text stays in the box when nothing was sent
      box.value = "";
      p.enterTimer = env.setTimeout(() => { p.enterTimer = null; if (A.alive(p)) raw(p, "\r"); }, ENTER_MS);
    }
    /** The card's key bar: keys (hidden until its toggle opens them), then the toggle, the text box and Send. A tap keeps the focus where it was (mousedown). */
    function keyBar(p) {
      const bar = el("div", "tkeys");
      bar.setAttribute("role", "group");
      bar.setAttribute("aria-label", "phone keys");
      const keep = (b) => { b.addEventListener("mousedown", (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); }); return b; };
      const row = el("div", "tkrow");
      for (const [label, data, name] of KEYS) row.append(keep(button("tk", label, name, () => { put(p, data); })));
      const box = el("input", "tktext");
      box.setAttribute("type", "text");
      box.setAttribute("aria-label", "text to send (Send types it, then Enter)");
      box.setAttribute("placeholder", "Type, then Send");
      box.setAttribute("autocomplete", "off");
      box.setAttribute("autocapitalize", "off");
      box.setAttribute("spellcheck", "false");
      box.setAttribute("enterkeyhint", "send");
      box.addEventListener("keydown", (ev) => {
        if (ev && ev.key === "Enter" && !ev.isComposing) { if (ev.preventDefault) ev.preventDefault(); sendText(p, box); }
      });
      const go = keep(button("tb tksend", "Send", "send the text, then Enter", () => sendText(p, box)));
      // the special keys stay out of the way (Ve: "superfluous"): one toggle on the text line shows / hides this
      // card's row of keys, closed by default; a tap keeps the focus where it was, like every key
      const more = keep(button("tkmore", "\u2328", "special keys (Esc, Tab, arrows, Enter, ^C, 1 2 3 y n)", () => {
        const open = row.className !== "tkrow open";
        row.className = open ? "tkrow open" : "tkrow";
        more.setAttribute("aria-expanded", open ? "true" : "false");
      }));
      more.setAttribute("aria-expanded", "false");
      const line = el("div", "tkline");
      line.append(more, box, go);
      bar.append(row, line);
      p.keys = bar;
      p.keyBox = box;
      withKeys.add(p);
      return bar;
    }
    /** The terminal's font size: smaller on a phone, so ~50 columns fit 390 px (the fit addon does the rest); larger on
     *  a large screen, like the rest of the page. */
    function fontSize() {
      const is = (q) => !!win.matchMedia && win.matchMedia(q).matches;
      try { return is(NARROW) ? 12 : is("(min-width: 3200px)") ? 20 : is("(min-width: 2200px)") ? 15 : 13; } catch (e) { return 13; }
    }
    // ---- iOS keyboard: it covers the bottom of the layout viewport (the visual one shrinks): the key bar of the card
    // being typed into (its text box or its terminal has the focus) is scrolled back into the visible part
    const vv = win && win.visualViewport;
    // the panes keyBar built in this view (the Overview / Eureka tabs keep theirs outside S.panes); dead ones dropped
    const withKeys = new Set();
    function contains(root, n) { for (; n; n = n.parentNode) if (n === root) return true; return false; }
    function onViewport() {
      const a = doc.activeElement;
      if (!a) return;
      for (const p of Array.from(withKeys)) {             // every card with a key bar: Terminal, Overview and Eureka ones
        if (!A.alive(p)) { withKeys.delete(p); continue; }   // disposed or an older render
        if (p.keys && contains(p.card, a)) { try { p.keys.scrollIntoView({ block: "end" }); } catch (e) { /* detached */ } }
      }
    }
    if (vv && vv.addEventListener) vv.addEventListener("resize", onViewport);   // not "scroll": that would fight Ve's own

    Object.assign(A, { keyBar, fontSize, onViewport });
  });
})();
