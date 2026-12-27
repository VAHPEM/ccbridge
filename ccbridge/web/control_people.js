/* "Pause this person" in the dialogs of the board's header (control.js): the administrator's rows, from GET /api/term/control's `people`, which is
   there only while there are others. One row each; pausing asks once more, on the same button. Under node (`module` defined) it is exported for
   tests/test_web_control.py; in the page it is window.ccbControlPeople. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const RD = node ? require("./board_repo_dialog.js") : window.ccbRepoDialog;
  const isStr = (v) => typeof v === "string";
  const cut = (v, n) => (isStr(v) ? v.slice(0, n) : "");

  /** The rows for `people` at the end of the dialog `d`, in place of those it has; `c`: control.js's el, button, api, errOf, url and open() (is `d` still shown?). */
  function rows(d, people, c) {
    const them = (Array.isArray(people) ? people : []).filter((p) => p && typeof p === "object" && isStr(p.id) && p.id);
    const old = d.people;
    const box = them.length ? c.el("div", "ctlpeople") : null;
    if (box) box.append(c.el("p", null, "One person (a lost laptop): pausing ends their terminals and lets them do nothing; their running jobs end by themselves."));
    for (const p of them) {
      const name = cut(p.name, 60) || cut(p.id, 60), paused = p.paused === true;
      const line = c.el("p", "ctlmu", name + (paused ? " is paused " : " "));
      let sure = paused;
      const b = c.button("tb", paused ? "Let " + name + " in again" : "Pause " + name, async () => {
        if (!sure) { sure = true; b.textContent = "Really pause " + name + "?"; return; }
        b.disabled = true;
        let r = null, err = "";
        try { r = await c.api("POST", c.url, { action: paused ? "person-continue" : "person-pause", person: p.id }); } catch (e) {
          err = c.errOf(e) === "locked" ? "the Terminal login is over. " + RD.LOCKED : c.errOf(e);
        }
        if (!c.open()) return;
        if (err) { b.disabled = false; line.append(c.el("span", "ctlerr", " " + err)); return; }
        rows(d, r && r.people, c);
      });
      line.append(b);
      box.append(line);
    }
    if (old && old.parentNode) old.parentNode.removeChild(old);
    d.people = box;
    if (box) d.body.append(box);
  }

  const mod = { rows };
  if (node) module.exports = mod; else window.ccbControlPeople = mod;
})();
