/* ccbridge: the repo delete / "Remove from list" dialog, shared by the Terminal tab (term_repos.js) and the
   Plans page's repo rows (plans.js). A classic script, window.ccbRepoDialog; nothing here starts a pane or opens the
   Terminal tab. `open` previews first (POST /api/term/repos/delete {repo} or /api/term/repos/forget {path}: nothing
   changes), then shows an in-page dialog (never window.confirm): the focus starts on Cancel, one click on the red
   button sends the confirm (the repo's name; the server checks it). `makeApi` is the board page's own way to the same
   endpoints: the Terminal login cookie plus X-CCB-Token (GET /api/term/token), kept in memory only. */
(function () {
  "use strict";
  const isStr = (v) => typeof v === "string";
  const str = (v) => (isStr(v) ? v : "");
  const OPEN_CMD = "ccbridge term open";

  /** The endpoints' calls for a page without the Terminal tab: api(method, path, body) -> json; a 401 throws an error
   *  with status 401 (no / old login cookie), another status its server text. */
  function makeApi(fetchFn) {
    let token = null;
    const locked = () => { const e = new Error("locked"); e.status = 401; return e; };
    async function getToken() {
      if (token) return token;
      const res = await fetchFn("/api/term/token", { cache: "no-store", credentials: "same-origin", redirect: "error" });
      if (res.status === 401) throw locked();
      if (res.status !== 200) throw new Error("token refused (HTTP " + res.status + ")");
      const j = JSON.parse(await res.text());
      if (!j || !isStr(j.token) || !j.token || j.token.length > 200) throw new Error("bad token answer");
      token = j.token;
      return token;
    }
    async function api(method, path, body, retried) {
      if (!isStr(path) || !path.startsWith("/api/term/")) throw new Error("refused path");
      const tok = await getToken();
      const opts = { method, headers: { "X-CCB-Token": tok }, cache: "no-store", credentials: "same-origin", redirect: "error" };
      if (body) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
      const res = await fetchFn(path, opts);
      if (res.status === 401) { token = null; throw locked(); }
      if (res.status === 403 && !retried) { if (token === tok) token = null; return api(method, path, body, true); }
      const text = await res.text();
      let j = null;
      try { j = JSON.parse(text); } catch (e) { j = null; }
      if (res.status !== 200) {
        const err = new Error(j && isStr(j.error) ? j.error.slice(0, 200) : "HTTP " + res.status);
        err.status = res.status;
        throw err;
      }
      return j || {};
    }
    return api;
  }

  /** "Its N runs' history goes to the Trash too." (null: no history to say) */
  function historyLine(h, forget) {
    const n = h && Number.isInteger(h.tasks) ? h.tasks : 0;
    if (n <= 0) return null;
    const runs = n + (n === 1 ? " run" : " runs");
    return forget ? runs + "' history moves to the Trash (you can put it back from there)."
      : "Its " + runs + "' history goes to the Trash too.";
  }

  /** opts: doc, host (the element the dialog is appended to), mode "delete" | "forget", repo {name, path, key},
   *  api, opener (focus returns to it), onDone(answer) after a confirmed success, onLocked() (the Terminal tab shows
   *  its own locked view; without it the dialog says so), beforeShow() / onShow(d) / onClose(d).
   *  Returns the dialog {box, done, cancel}, or null when none was shown. */
  async function open(opts) {
    const { doc, host, mode, repo, api, opener } = opts;
    const forget = mode === "forget";
    const url = forget ? "/api/term/repos/forget" : "/api/term/repos/delete";
    const body = forget ? { path: repo.path } : { repo: repo.key };
    const el = (tag, cls, text) => {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    };
    const btns = [];
    const button = (cls, text, fn) => {
      const b = el("button", cls, text);
      btns.push(b);
      b.setAttribute("type", "button");
      b.addEventListener("click", (ev) => { if (ev && ev.stopPropagation) ev.stopPropagation(); if (!b.disabled) fn(); });
      return b;
    };
    let pre = null, err = "", locked = false;
    try { pre = await api("POST", url, body); } catch (e) {
      if (e && e.status === 401) { if (opts.onLocked) { opts.onLocked(); return null; } locked = true; }
      else err = String(e && e.message || e).slice(0, 300);
    }
    const name = pre && isStr(pre.name) && pre.name ? pre.name : repo.name;
    const box = el("div", "tconfirm tdeldlg" + (opts.cls ? " " + opts.cls : ""));
    box.setAttribute("role", "alertdialog");
    box.setAttribute("aria-label", (forget ? "Remove " + name + " from the list" : "Move " + name + " to the Trash"));
    const d = { box, mode };
    d.done = () => {
      if (opts.onClose) opts.onClose(d);
      if (box.parentNode) box.parentNode.removeChild(box);
    };
    d.cancel = () => {
      d.done();
      try { if (opener && opener.isConnected !== false && opener.focus) opener.focus(); } catch (e) { /* no focus */ }
    };
    d.key = (e) => {                                          // Escape cancels, Tab / Shift+Tab stay inside the dialog
      if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); d.cancel(); return; }
      if (e.key !== "Tab") return;
      const f = btns.filter((b) => !b.disabled);
      const i = f.indexOf(doc.activeElement);
      if (e.preventDefault && (!f.length || i < 0 || (e.shiftKey ? i === 0 : i === f.length - 1))) e.preventDefault();
      if (f.length && (i < 0 || (e.shiftKey && i === 0) || (!e.shiftKey && i === f.length - 1))) {
        const to = e.shiftKey ? f[f.length - 1] : f[0];
        try { to.focus(); } catch (x) { /* no focus */ }
      }
    };
    const msg = el("p", "tderr hidden", "");
    const row = el("div", "trow");
    const usable = pre && !pre.refusal && !err && !locked;
    const no = button("tb", usable ? "Cancel" : "Close", d.cancel);
    box.append(el("p", "tdt", (forget ? "Remove “" : "Delete “") + name + (forget ? "” from the list?" : "”?")));
    if (locked) {
      box.append(el("p", "tderr", "The Terminal login is needed first: in a terminal on this computer run"));
      box.append(el("p", null, OPEN_CMD));
      box.append(el("p", null, "and open the link it prints, then try again."));
      row.append(no);
    } else if (!usable) {
      box.append(el("p", "tderr", (forget ? "It cannot be removed: " : "It cannot be deleted: ") +
        (err || str(pre && pre.refusal).slice(0, 600))));
      row.append(no);
    } else {
      const hist = historyLine(pre.history, forget);
      if (forget) {
        box.append(el("p", null, "The folder " + str(pre.path || repo.path) + " is " +
          (pre.unlisted === "home" ? "the home folder, not a repo." : "gone.") +
          " The repo leaves the list" + (hist ? "; " + hist : ".")));
      } else {
        box.append(el("p", null, "The folder " + str(pre.path || repo.path) + " goes to the Trash (you can put it back from " +
          "there); its panes stop."));
        if (pre.dirty === true) box.append(el("p", "twarn", "It has uncommitted changes: they go to the Trash with it."));
        if (hist) box.append(el("p", null, hist));
      }
      const ok = button("tb tok", forget ? "Remove from list" : "Move to Trash", async () => {
        ok.disabled = true;
        let ans = null;
        try {
          ans = await api("POST", url, Object.assign({}, body, { confirm: name }));
        } catch (e) {
          msg.textContent = (forget ? "Remove failed: " : "Delete failed: ") + String(e && e.message || e).slice(0, 600);
          msg.className = "tderr";
          ok.disabled = false;
          try { if (no.focus) no.focus(); } catch (x) { /* no focus */ }          // the disabled button lost the focus
          return;
        }
        if (!forget && ans && isStr(ans.history_error) && ans.history_error) {    // the folder moved, its history did not
          msg.textContent = "The folder went to the Trash, but its history could not: " + ans.history_error.slice(0, 400);
          msg.className = "tderr";
          row.replaceChildren(no);
          no.textContent = "Close";
          if (opts.onDone) opts.onDone(ans);
          return;
        }
        d.done();
        if (opts.onDone) opts.onDone(ans);
      });
      row.append(ok, no);
    }
    box.append(msg, row);
    if (opts.beforeShow) opts.beforeShow();                    // one dialog: another one open during the preview closes
    if (opts.onShow) opts.onShow(d);
    host.append(box);
    try { if (no.focus) no.focus(); } catch (e) { /* no focus in this DOM */ }
    return d;
  }

  const api = { open, makeApi, historyLine, OPEN_CMD };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else window.ccbRepoDialog = api;
})();
