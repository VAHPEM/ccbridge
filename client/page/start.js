/* The page before the board: which machine, what goes on, what went wrong. It asks the program four times a second. All texts are
   shown as text, never as markup: some are ssh's own. */
(function () {
  "use strict";
  const el = (id) => document.getElementById(id);
  const token = el("token").content; // shows the program that this page asks, not the board's
  let shown = "", asking = false;

  function show(s) {
    const now = JSON.stringify(s);
    if (now === shown) return;
    shown = now;
    const ask = s.phase === "ask" || asking;
    el("head").textContent = s.phase === "failed" ? "No connection" : s.phase === "silent" ? "No answer from the board of " + s.host : s.phase === "ask" ? "ccbridge" : "Connecting to " + s.host + "…";
    el("text").textContent = s.text;
    el("detail").textContent = s.detail;
    el("form").hidden = !ask;
    el("more").hidden = ask || s.phase === "up";
    el("again").hidden = s.phase === "connecting";
    if (ask && !el("host").value) el("host").value = s.host;
    if (ask && document.activeElement !== el("host")) { el("host").focus(); el("host").select(); }
    if ((s.phase === "failed" || s.phase === "silent") && !ask) el("again").focus();
  }
  async function send(path, body) {
    const r = await fetch(path, { method: "POST", body, headers: { "X-Start-Token": token } });
    show(await r.json());
  }
  async function look() {
    try { show(await (await fetch("/state")).json()); } catch (e) { /* the program ends */ }
    setTimeout(look, 250);
  }
  el("form").addEventListener("submit", (e) => { e.preventDefault(); asking = false; send("/go", el("host").value); });
  el("again").addEventListener("click", () => send("/again", ""));
  el("other").addEventListener("click", () => { asking = true; shown = ""; send("/other", ""); });
  look();
})();
