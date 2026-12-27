/* ccbridge Terminal tab, two things about a card's keys and text: the font's size for this screen (`fontSize`), and a held
   Backspace (`heldLimit`): a guard against a stalled pane. While a pane gives no output, most repeats of the
   key are dropped, so that it does not delete a long queue of them when it wakes up. A pane that gives output gets all.
   Another key pressed meanwhile ends the hold, as on every keyboard.
   A part of the view (`L.parts`, before term_card.js, which calls `A.holdBack(p)` and `A.fontSize()`). */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const HELD_MAX = 8;             // this many Backspaces with no output since: the pane is stalled (or shows no echo)
  const HELD_SILENT_MS = 250;     // then one repeat goes out after this long: at most 16 in 2 s
  const SAME_HOLD_MS = 1500;      // repeats come closer than this; later it is a new press whose release was lost (another window)
  const MODIFIERS = [16, 17, 18, 20, 91, 92, 93, 225];      // these repeat nothing and leave the held key's repeat alone
  /** Which Backspaces go to the pane: every press, and every repeat (the key held) unless the pane is stalled. Any output
   *  answers all that were sent: Claude Code draws once for several, so outputs cannot be counted against keys. A program
   *  that is slower than the key repeat and draws for each key thus keeps its backlog. `typed`: another key came, no repeat
   *  passes until the release or the next press. Times are in ms. */
  L.heldLimit = () => {
    let owed = 0, sent = -Infinity, seen = -Infinity, over = false;
    return {
      answered(now) { owed = 0; },
      typed() { over = true; },
      released() { over = false; },
      pass(now, repeat) {
        if (!repeat || now - seen > SAME_HOLD_MS) over = false;
        seen = now;
        if (over) return false;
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
     *  `p.held.answered` for each output. GTK repeats Backspace on after the next key when an input method on Wayland took
     *  that key: those would delete what it typed. Call it before the adapter's `create`: `imeInput` listens on the same
     *  element, and a dropped repeat must not reach it (it would end the word being typed). Returns the function that ends it. */
    function holdBack(p) {
      const held = p.held = L.heldLimit();
      let taken = false;                                     // the last key: a Backspace the input method took (it edits its word)
      let down = false;                                      // only a key pressed during a hold ends it
      const isBack = (ev) => ev.keyCode === 8 || ev.code === "Backspace" || ev.key === "Backspace";
      const onKey = (ev) => {
        const back = isBack(ev);
        taken = back && ev.keyCode === 229;
        if (back) down = true;
        else if (down && !MODIFIERS.includes(ev.keyCode)) held.typed();
        if (ev.keyCode !== 8 || held.pass(Date.now(), !!ev.repeat)) return;
        ev.preventDefault();
        ev.stopImmediatePropagation();
      };
      const onUp = (ev) => { if (isBack(ev)) { down = false; held.released(); } };
      const onText = (ev) => { if (ev.data && down && !taken) held.typed(); };          // Chrome on Wayland has no keydown for it
      p.body.addEventListener("keydown", onKey, true);
      p.body.addEventListener("keyup", onUp, true);
      p.body.addEventListener("beforeinput", onText, true);
      return () => {
        p.body.removeEventListener("keydown", onKey, true);
        p.body.removeEventListener("keyup", onUp, true);
        p.body.removeEventListener("beforeinput", onText, true);
        p.held = null;
      };
    }
    /** The terminal's font size: larger on a large screen, like the rest of the page. */
    function fontSize() {
      const is = (q) => !!win.matchMedia && win.matchMedia(q).matches;
      try { return is("(min-width: 3200px)") ? 20 : is("(min-width: 2200px)") ? 15 : 13; } catch (e) { return 13; }
    }
    Object.assign(A, { holdBack, fontSize });
  });
})();
