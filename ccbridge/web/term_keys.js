/* ccbridge Terminal tab, two things about a card's keys and text: the font's size for this screen (`fontSize`), and a held
   Backspace (`heldLimit`): a guard against a stalled pane. While a pane gives no output, most repeats of the
   key are dropped, so that it does not delete a long queue of them when it wakes up. A pane that gives output gets all.
   A part of the view (`L.parts`, before term_card.js, which calls `A.holdBack(p)` and `A.fontSize()`). */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const HELD_MAX = 8;             // this many Backspaces with no output since: the pane is stalled (or shows no echo)
  const HELD_SILENT_MS = 250;     // then one repeat goes out after this long: at most 16 in 2 s
  /** Which Backspaces go to the pane: every press, and every repeat (the key held) unless the pane is stalled. Any output
   *  answers all that were sent: Claude Code draws once for several, so outputs cannot be counted against keys. A program
   *  that is slower than the key repeat and draws for each key thus keeps its backlog. Times are in ms. */
  L.heldLimit = () => {
    let owed = 0, sent = -Infinity;
    return {
      answered(now) { owed = 0; },
      pass(now, repeat) {
        if (!repeat) owed = 0;
        else if (owed >= HELD_MAX && now - sent < HELD_SILENT_MS) return false;
        owed++;
        sent = now;
        return true;
      },
    };
  };

  L.parts.push(function (A) {
    const { win } = A;

    /** A held Backspace over the terminal: a repeat for a stalled pane never reaches xterm. term_conn.js calls
     *  `p.held.answered` for each output. Returns the function that ends it. */
    function holdBack(p) {
      const held = p.held = L.heldLimit();
      const onKey = (ev) => {
        if (ev.keyCode !== 8 || held.pass(Date.now(), !!ev.repeat)) return;
        ev.preventDefault();
        ev.stopPropagation();
      };
      p.body.addEventListener("keydown", onKey, true);
      return () => { p.body.removeEventListener("keydown", onKey, true); p.held = null; };
    }
    /** The terminal's font size: larger on a large screen, like the rest of the page. */
    function fontSize() {
      const is = (q) => !!win.matchMedia && win.matchMedia(q).matches;
      try { return is("(min-width: 3200px)") ? 20 : is("(min-width: 2200px)") ? 15 : 13; } catch (e) { return 13; }
    }
    Object.assign(A, { holdBack, fontSize });
  });
})();
