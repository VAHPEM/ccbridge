/* ccbridge Terminal tab, selecting with the mouse and the copy key. `termSelect(t, elem)` is called by the adapter's
   `create()` (term_base.js) for each terminal; it uses xterm's public API, one internal (`disable`, pinned by a test) and
   the page's own events, and needs no other part.
   - A program that tracks the mouse (Claude Code) would get a plain left drag, and copies its own selection at the release.
     Here the press is handed to xterm with the modifier that forces the page's selection (Shift, on a Mac Option), so
     xterm highlights and the program gets nothing. A press and release in place is a click: it is played again, unforced,
     at the release. Of a double or triple click the program gets the first click only.
   - `held`: the text highlighted at the release. The copy event takes that text, whatever the program printed since.
     The user ends a highlight (a click, a key, the wheel), or the program's change to its other screen. xterm also drops
     it for a hover report and when it is scrolled away: then it is put back.
   - A program may set its mouse modes again at any time (Claude Code does); xterm's `disable` then drops the highlight and
     ends a drag under way. Here it does not: the drag goes on as xterm's own, so its start moves with a scroll.
   - Nothing highlighted: nothing is copied. xterm leaves an earlier selection in its hidden textarea, where the browser's
     own copy command would find it.
   Nothing here writes the clipboard but the browser's `copy` event, which only the user's copy key (or menu) causes. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const SLOP = 3;                 // px a hand may move in a click

  /** -> a function that ends it. */
  function termSelect(t, elem) {
    const box = t.element, area = t.textarea, win = elem.ownerDocument && elem.ownerDocument.defaultView;
    if (!box || !area || !win) return () => {};
    const mac = /^Mac/.test(win.navigator.platform);           // as xterm asks it: there Option forces, not Shift
    let press = null;             // the left button is down: where, `plain` = forced by us, was anything selected
    let held = null;              // {text, x, y, len}: what was highlighted at the release, and where
    let own = false;              // an event of ours is on its way
    let keep = false;             // a selection that goes now is not ended by the user
    const tracking = () => t.modes.mouseTrackingMode !== "none";

    /** The press selects on the page, as with the forcing modifier held. */
    function force(e) {
      if (!mac) { Object.defineProperty(e, "shiftKey", { value: true }); return; }
      Object.defineProperty(e, "altKey", { value: true });
      if (t.options.macOptionClickForcesSelection) return;
      t.options.macOptionClickForcesSelection = true;          // for this event only: Option+drag stays the program's
      win.setTimeout(() => { t.options.macOptionClickForcesSelection = false; }, 0);
    }
    function fire(type, x, y, detail) {
      const e = new win.MouseEvent(type, { bubbles: true, cancelable: true, view: win, detail, button: 0,
        buttons: type === "mouseup" ? 0 : 1, clientX: x, clientY: y });
      own = true;
      try { box.dispatchEvent(e); } finally { own = false; }   // on `box`: a link under it (a child's listener) opens once
    }

    function place() {
      const at = t.hasSelection() ? t.getSelectionPosition() : null;
      return at && { x: at.start.x, y: at.start.y, len: (at.end.y - at.start.y) * t.cols + at.end.x - at.start.x };
    }
    function hold() {
      held = place();
      if (held) held.text = t.getSelection();
    }
    function putBack() {
      if (!held || t.hasSelection()) return;
      const was = keep;
      keep = true;
      try { t.select(held.x, Math.min(held.y, t.buffer.active.length - 1), held.len); } finally { keep = was; }
    }
    /** The program goes to its other screen: what was highlighted is gone, a drag has lost its start. */
    function switched() {
      held = null;
      if (press) press.some = true;                            // its release is still no click
    }

    function down(e) {
      if (own || e.button !== 0) return;
      forget();
      if (e.target.closest && e.target.closest(".scrollbar")) return;
      held = null;
      press = { x: e.clientX, y: e.clientY, detail: e.detail, far: false, some: false,
        plain: tracking() && e.detail > 0 && !(e.shiftKey || e.ctrlKey || e.altKey || e.metaKey) };
      win.addEventListener("mousemove", move, true);
      win.addEventListener("mouseup", up);                     // after xterm's own, on the document
      if (press.plain) force(e);
    }
    function move(e) {
      if (own || !press) return;
      if (!(e.buttons & 1)) { forget(); return; }              // released where the page could not see it
      press.some = press.some || t.hasSelection();
      press.far = press.far || Math.hypot(e.clientX - press.x, e.clientY - press.y) > SLOP;
    }
    /** The press was no click, but selected something (or went away and back). */
    const selected = () => press.detail > 1 || (press.far && (press.some || t.hasSelection()));
    /** The release of a drag goes round xterm's link listener (below `box`): selecting a link's text does not open it. */
    function release(e) {
      if (own || !press || !press.plain || e.button !== 0 || !selected()) return;
      e.stopPropagation();
      fire("mouseup", e.clientX, e.clientY, e.detail);
      up(e);
    }
    function up(e) {
      if (own || !press || e.button !== 0) return;
      const p = press, drag = selected();
      forget();
      if (!p.plain || drag) { hold(); return; }
      if (t.hasSelection()) t.clearSelection();                // a click over the middle of a cell highlights one
      if (!tracking()) return;
      fire("mousedown", p.x, p.y, 1);
      fire("mouseup", p.x, p.y, 1);
    }
    function forget() {
      press = null;
      win.removeEventListener("mousemove", move, true);
      win.removeEventListener("mouseup", up);
    }

    // a hover report counts as the user's input in xterm, which ends a selection
    const hover = (e) => { if (!own && !e.buttons && held) { keep = true; Object.assign(held, place()); } };
    const hovered = () => { if (keep) { keep = false; putBack(); } };

    function copy(e) {
      const text = held ? held.text : t.getSelection();
      e.stopImmediatePropagation();
      if (text && e.clipboardData) {
        e.clipboardData.setData("text/plain", text);
        e.preventDefault();
      } else if (area.selectionStart !== area.selectionEnd) {
        area.setSelectionRange(area.selectionEnd, area.selectionEnd);     // an earlier selection: the browser copies nothing then
      }
    }

    // what xterm calls at every mouse mode the program sets, also one it has: clearSelection(), then _enabled = false
    const service = t._core._selectionService, disable = service.disable;
    service.disable = function () {
      if (press || held) this._enabled = false; else disable.call(this);
    };

    const on = [["mousedown", down, true], ["mouseup", release, true], ["mousemove", hover, true], ["mousemove", hovered, false], ["copy", copy, true]];
    for (const [n, fn, capture] of on) elem.addEventListener(n, fn, capture);
    const subs = [
      t.onSelectionChange(() => { if (keep || press) return; if (t.hasSelection()) hold(); else held = null; }),
      t.onWriteParsed(putBack),                                // the program scrolled the highlighted lines away
      t.buffer.onBufferChange(switched),
    ];
    return () => {
      forget();
      held = null;
      service.disable = disable;
      for (const [n, fn, capture] of on) elem.removeEventListener(n, fn, capture);
      for (const s of subs) s.dispose();
    };
  }

  L.termSelect = termSelect;
  L.parts.push((A) => { Object.assign(A, { termSelect }); });          // one of term.js's parts; the adapter calls it
})();
