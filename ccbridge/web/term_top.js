/* ccbridge Terminal tab, what stands around the panes: the marks of a repo row (five Claude slots, the terminal), how
   many panes are open against the limits, a pane's working / idle word, the phone's pane strip, the machine's figures
   (/api/machine.json, the Machine page's, and over it the last second's: machine_live.js; without both nothing is shown).
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { slotMarks, marksText, countText, machineFigures, stateWord, nameTip } = L;

  L.parts.push(function (A) {
    const { env, S, doc, el, button, mach } = A;
    const live = env.live || null, mark = live ? live.mark() : null, MACH_MS = 15000;

    /** A repo's marks: the poll's slots; the open repo's cards know better what started or stopped since. */
    function marksOf(key) {
      let s = S.slots.get(key) || {};
      if (key === S.open && S.ready) {
        const now = {};
        for (const p of S.panes) {
          const n = p.def.pane, run = p.state === "running", was = s[n];
          now[n] = !run ? "stopped" : n === 0 ? "open" : was && was !== "stopped" ? was : "running";
        }
        s = now;
      }
      return slotMarks(s, S.waiting.get(key));
    }
    /** {pane number: {name, plans}} of a repo's Claude panes; the open repo's cards carry their own. */
    function namesOf(key) {
      if (key !== S.open || !S.ready) return S.names.get(key) || {};
      const out = {};
      for (const p of S.panes) if (p.named) out[p.def.pane] = p.named;
      return out;
    }
    const markEl = (m) => el("i", "tsl" + (m.pane ? "" : " sh") + (m.word ? " s-" + (m.word === "needs you" ? "need" : m.word) : ""));
    /** Under a repo's name, one line per Claude pane it has: its mark, the plan it works on, its number (small). */
    function paneLines(marks, named) {
      return marks.filter((m) => m.pane && m.word && named[m.pane]).map((m) => {
        const x = named[m.pane], line = el("span", "tpane"), mark = markEl(m);
        mark.setAttribute("aria-hidden", "true");
        line.setAttribute("title", nameTip(x) + "\npane " + m.pane + ": " + m.word);
        line.append(mark, el("span", "tpln", x.name), el("small", "tno", String(m.pane)));
        return line;
      });
    }
    function marksEl(marks, named) {
      const box = el("span", "tslots"), text = marksText(marks, named);
      box.setAttribute("role", "img");
      box.setAttribute("aria-label", text);
      box.setAttribute("title", text);
      for (const m of marks) box.append(markEl(m));
      return box;
    }
    /** What a pane does, in one word: "needs you", "working" / "idle" (its hooks' record), else its state. */
    function actOf(p) {
      if (p.state !== "running") return stateWord(p);
      if ((S.waiting.get(p.key) || []).some((w) => w.pane === p.def.pane)) return "needs you";
      const w = (S.slots.get(p.key) || {})[p.def.pane];
      return w === "working" || w === "idle" ? w : "running";
    }
    function paintAct(p) {
      const act = actOf(p);
      p.card.setAttribute("data-act", act.split(" ")[0]);
      if (p.actEl) {
        const show = act === "working" || act === "idle";
        if (p.actEl.textContent !== (show ? act : "")) p.actEl.textContent = show ? act : "";
        p.actEl.className = "tact" + (show ? "" : " hidden");
      }
      if (!S.panes.includes(p)) return;
      paintStrip();
      A.marksChanged();
    }
    /** The strip a phone picks its pane in (term.css shows it there only, and one card at a time). */
    function paintStrip() {
      if (!S.strip) return;
      const order = S.panes.filter((p) => p.def.pane).concat(S.panes.filter((p) => !p.def.pane));
      const solo = S.max === null ? S.solo : S.max;
      const was = S.strip.solo, at = S.strip.scrollLeft;
      const sig = order.map((p) => p.def.pane + actOf(p) + p.def.title).join("|") + "#" + solo;
      if (S.strip.sig === sig) return;
      S.strip.sig = sig;
      const had = doc.activeElement && doc.activeElement.parentNode === S.strip ? doc.activeElement.getAttribute("data-k") : null;
      S.strip.replaceChildren(...order.map((p) => {
        const act = actOf(p), b = button("tpk", null, null, () => pick(p.def.pane));
        b.setAttribute("data-k", "tpk" + p.def.pane);
        b.setAttribute("data-act", act.split(" ")[0]);
        if (p.def.pane === solo) b.setAttribute("aria-current", "true");
        const dot = el("span", "tdot");
        dot.setAttribute("aria-hidden", "true");
        b.append(dot, el("span", "tpkn", p.def.title), el("small", null, act + (p.def.pane ? " · " + p.def.pane : "")));
        b.setAttribute("title", p.named ? nameTip(p.named) : p.def.title);
        if (had === "tpk" + p.def.pane) S.strip.focusTo = b;
        return b;
      }));
      S.strip.scrollLeft = at;
      const cur = S.strip.childNodes[order.findIndex((p) => p.def.pane === solo)];
      if (was !== solo && cur) S.strip.scrollLeft = cur.offsetLeft - S.strip.offsetLeft - 24;      // the picked one is seen
      S.strip.solo = solo;
      if (S.strip.focusTo) { S.strip.focusTo.focus(); S.strip.focusTo = null; }
    }
    function pick(n) {
      S.solo = n;
      if (S.max !== null) S.max = n;
      A.paintGrid();
    }
    /** After every layout change: the count, the phone's one card (at first the pane that waits for Ve, else the first
     *  Claude pane; then only a tap or that card's end changes it) and the strip. `shown`: the cards' pane numbers. */
    function paintTop(shown) {
      if (S.count) S.count.textContent = S.ready ? countText(shown) : "";
      if (S.ready && !shown.includes(S.solo)) {
        const w = (S.waiting.get(S.open) || []).find((x) => shown.includes(x.pane));
        const first = shown.find((n) => n > 0);
        S.solo = w ? w.pane : first === undefined ? (shown.length ? 0 : null) : first;
      }
      const solo = S.max === null ? S.solo : S.max;
      for (const p of S.panes) p.card.setAttribute("data-one", p.def.pane === solo ? "1" : "");
      paintStrip();
      A.marksChanged();
    }

    /** The machine line, read with the poll. No such endpoint (404): not asked again; no answer: nothing shown. */
    function readMachine() {
      if (S.machBusy || S.machGone || S.locked || doc.hidden) return;
      const t = Date.now();
      if (live && live.has() && S.machDoc && t - S.machAt < MACH_MS) return;      // the names and totals: the rest is live
      S.machAt = t;
      S.machBusy = true;
      env.fetch("/api/machine.json?range=30m", { cache: "no-store", credentials: "same-origin", redirect: "error" })
        .then(async (res) => {
          if (res.status === 404) S.machGone = true;
          return res.status === 200 ? JSON.parse(await res.text()) : null;
        }).catch(() => null).then((j) => { S.machBusy = false; S.machDoc = j; paintFigures(); });
    }
    function paintFigures() {
      const on = live && live.has();
      paintMachine(machineFigures(on ? Object.assign({}, live.merge(S.machDoc), { ok: true }) : S.machDoc));
      if (mark) mark.paint();
    }
    /** While the tab is shown: the last second's figures (machine_live.js). */
    function watchMachine(on) {
      if (S.machOff) { S.machOff(); S.machOff = null; }
      if (on && live) S.machOff = live.watch(paintFigures);
    }
    /** In place while the same figures are there: only their text and bar change. */
    function paintMachine(figs) {
      mach.className = "tmach" + (figs.length ? "" : " hidden");
      const sig = JSON.stringify(figs.map((f) => [f.name, f.tone, f.share !== null]));
      if (sig !== S.machSig) {
        S.machSig = sig;
        mach.replaceChildren(...(mark ? [mark.el] : []), ...figs.map((f) => {
          const box = el("span", "tmf " + f.tone);
          box.append(el("span", "tmk", f.name));
          if (f.share !== null) {
            const bar = el("progress", "tbar");
            bar.setAttribute("max", "100");
            bar.setAttribute("aria-hidden", "true");
            box.append(bar);
          }
          box.append(el("b"));
          return box;
        }));
      }
      const boxes = mach.childNodes, skip = mark ? 1 : 0;
      figs.forEach((f, i) => {
        const box = boxes[i + skip], b = box.childNodes[box.childNodes.length - 1];
        box.setAttribute("title", f.tip);
        if (f.share !== null) box.childNodes[1].setAttribute("value", String(f.share));
        if (b.textContent !== f.text) b.textContent = f.text;
      });
    }

    Object.assign(A, { marksOf, marksEl, namesOf, paneLines, paintAct, paintTop, readMachine, watchMachine });
  });
})();
