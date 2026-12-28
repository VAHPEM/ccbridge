/* ccbridge board, Machine page: window.MachinePage = {mount(el), unmount()}. Reads GET /api/machine.json?range=... every
   POLL_MS while it is mounted and the page is visible, at no other time. The numbers of the last second and the right
   end of the lines come from machine_live.js (env.live), laid over it. The DOM is built once and then updated in place,
   so a reading never takes the focus, the crosshair or a selection away. Charts are SVG drawn here; the crosshair follows
   the mouse, a finger or the arrow keys. Every text from the server goes in with textContent.
   "Put to sleep" / "Wake up" (POST /api/term/machine {op}) uses board_repo_dialog.js's makeApi and is there only when the answer says the model server offers it. Styles: machine.css. Under node
   (`module` defined) `create(env)` and the pure helpers are exported for tests/test_web_machine.py. */
(function () {
  "use strict";
  const REDRAW = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const ACCOUNTS_MS = 30000, POLL_MS = 5000, SLOW_MS = 15000;           // SLOW_MS: with live numbers, as often as Prometheus reads
  const SVG = "http://www.w3.org/2000/svg";
  const W = 580, H = 100;                          // the charts' own units; the SVG stretches to its box
  const GB = 1073741824;
  const RANGES = [["30m", "30 min", "Last 30 minutes", "for 30 minutes"], ["2h", "2 hours", "Last 2 hours", "for 2 hours"],
    ["today", "Today", "Today", "all day"], ["7d", "7 days", "Last 7 days", "for 7 days"]];
  const STATES = { ok: "running", asleep: "asleep", busy: "busy", warn: "look at it", down: "down", unknown: "unknown" };
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const str = (v) => (typeof v === "string" ? v.slice(0, 400) : "");
  const list = (v) => (Array.isArray(v) ? v : []);
  const two = (n) => (n < 10 ? "0" : "") + n;

  // ---- pure helpers
  /** 12.34 -> "12.3", 123.4 -> "123": one decimal below 100. */
  const short = (v) => (Math.abs(v) >= 99.95 ? v.toFixed(0) : v.toFixed(1));
  const trim = (v) => short(v).replace(/\.0$/, "");
  function bytes(v) {
    if (!isNum(v)) return "–";
    return v >= 1024 * GB ? short(v / GB / 1024) + " TB" : short(v / GB) + " GB";
  }
  const unit = (u, digits) => (v) => (isNum(v) ? v.toFixed(digits || 0) + " " + u : "–");
  const percent = unit("%"), celsius = unit("°C"), watt = unit("W");
  const mbit = (v) => (isNum(v) ? short(v * 8 / 1e6) + " Mbit/s" : "–");
  /** The next round scale at or above v: 1, 1.2, 1.6, 2, 3, 4, 5, 6, 8 times a power of ten. */
  function niceMax(v) {
    if (!(v > 0)) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 1.2, 1.6, 2, 3, 4, 5, 6, 8, 10]) if (v <= m * p * 1.0000001) return m * p;
    return 10 * p;
  }
  /** Seconds -> "42 min", "2 h 42 min", "3 days". */
  function duration(s) {
    const m = Math.max(0, Math.floor(s / 60));
    if (m < 60) return m + " min";
    if (m < 2880) return Math.floor(m / 60) + " h " + (m % 60) + " min";
    return Math.floor(m / 1440) + " days";
  }
  /** "21:12", over several days "Dec 24 21:12". */
  function clock(t, days) {
    const d = new Date(t * 1000), hm = two(d.getHours()) + ":" + two(d.getMinutes());
    return days ? ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getMonth()] + " " + d.getDate() + " " + hm : hm;
  }
  function every(step) {
    if (!isNum(step) || step <= 0) return "";
    return step < 120 ? step + " seconds" : Math.round(step / 60) + " minutes";
  }
  const pointsOf = (a) => list(a).filter((p) => Array.isArray(p) && isNum(p[0]) && isNum(p[1]));
  function highest(pts) {
    let best = null;
    for (const p of pts) if (!best || p[1] > best[1]) best = p;
    return best;
  }
  /** The line through `pts` between start and end; a hole of more than 2.5 steps breaks it, a lone point is a dot. */
  function linePath(pts, start, end, step, max) {
    const span = Math.max(1, end - start);
    let d = "", last = null;
    pts.forEach((p, i) => {
      const x = ((p[0] - start) / span * W).toFixed(1), y = (H - Math.max(0, Math.min(p[1] / max, 1)) * H).toFixed(1);
      const joined = last !== null && p[0] - last <= step * 2.5;
      d += (joined ? "L" : "M") + x + " " + y;
      if (!joined && !(pts[i + 1] && pts[i + 1][0] - p[0] <= step * 2.5)) d += "h0.1";
      last = p[0];
    });
    return d;
  }
  /** The index of the point nearest to time t. */
  function nearest(pts, t) {
    let best = -1;
    pts.forEach((p, i) => { if (best < 0 || Math.abs(p[0] - t) < Math.abs(pts[best][0] - t)) best = i; });
    return best;
  }
  /** A card's memory by owner: at most two programs, the rest as one part, then what is free. */
  function gpuParts(g) {
    if (!isNum(g.used) || !isNum(g.total) || g.total <= 0) return [];
    const progs = list(g.programs).filter((p) => p && isNum(p.ram) && p.ram > 0);
    const parts = progs.slice(0, 1).map((p) => ({ label: str(p.name), v: Math.min(p.ram, g.used), cls: "mach-c0" }));
    const rest = g.used - parts.reduce((a, p) => a + p.v, 0);
    if (rest > 0) {
      const names = progs.slice(1, 3).map((p) => str(p.name)).join(", ");
      parts.push({ label: progs.length ? (names ? names + " and other" : "other") : "driver and other", v: rest, cls: parts.length ? "mach-c1" : "mach-c0" });
    }
    parts.push({ label: "free", v: Math.max(0, g.total - g.used), cls: "mach-free" });
    return parts;
  }
  function gpuRole(g) {
    const p = list(g.programs)[0];
    if (p) return "runs " + (str(p.name) === "Support model" ? "the support model" : str(p.name));
    return isNum(g.used) && isNum(g.total) && g.used < g.total * 0.05 ? "free" : "";
  }
  /** The three tables: [{title, unit, rows: [{name, value, share 0..1, over}]}]; a row without its number is left out. */
  function tables(doc) {
    const n = doc.now, a = doc.alerts || {};
    const programs = list(n.programs).filter((p) => p && isNum(p.ram)).slice(0, 5);
    const top = programs.length ? programs[0].ram : 1;
    const disks = [], close = [];
    const add = (to, name, value, share) => to.push({ name, value, share: Math.max(0, Math.min(1, share)), over: to === close && share > 1 });
    if (isNum(n.disk_used) && isNum(n.disk_total)) add(disks, "System and work", bytes(n.disk_used) + " of " + bytes(n.disk_total), n.disk_used / n.disk_total);
    if (isNum(n.backup_disk_used) && isNum(n.backup_disk_total)) add(disks, "Backup disk", bytes(n.backup_disk_used) + " of " + bytes(n.backup_disk_total), n.backup_disk_used / n.backup_disk_total);
    if (isNum(n.nvme_temp)) add(disks, "NVMe temperature", celsius(n.nvme_temp) + (isNum(n.nvme_temp_max) ? " of " + n.nvme_temp_max : ""), n.nvme_temp / (n.nvme_temp_max || 85));
    const age = isNum(n.backup_at) ? Math.max(0, doc.at - n.backup_at) : null;
    if (age !== null) add(disks, "Last backup", duration(age) + " ago", age / (a.backup_age || 129600));
    if (isNum(n.cpu_temp) && a.cpu_temp) add(close, "CPU, alert above " + a.cpu_temp + " °C", celsius(n.cpu_temp), n.cpu_temp / a.cpu_temp);
    const temps = list(n.gpus).map((g) => g.temp).filter(isNum);
    if (temps.length && a.gpu_temp) add(close, "GPU, alert above " + a.gpu_temp + " °C", celsius(Math.max(...temps)), Math.max(...temps) / a.gpu_temp);
    if (isNum(n.ram_used) && isNum(n.ram_total) && a.ram_free) {
      add(close, "RAM, alert below " + Math.round(a.ram_free / 1e9) + " GB free", bytes(n.ram_total - n.ram_used) + " free", n.ram_used / Math.max(1, n.ram_total - a.ram_free));
    }
    if (isNum(n.disk_avail) && n.disk_total > 0 && a.disk) {
      const full = 100 * (1 - n.disk_avail / n.disk_total);
      add(close, "Disk, alert above " + a.disk + " %", percent(full), full / a.disk);
    }
    if (age !== null && a.backup_age) add(close, "Backup, alert after " + Math.round(a.backup_age / 3600) + " hours", duration(age), age / a.backup_age);
    return [{ title: "Memory by program", unit: "RAM", rows: programs.map((p) => ({ name: str(p.name), value: bytes(p.ram), share: p.ram / top, over: false })) },
      { title: "Disks and backup", unit: "used", rows: disks },
      { title: "How close to an alert", unit: "sends a message to your phone", rows: close }];
  }

  // ---- the page
  function create(env) {
    const doc = env.document, hold = REDRAW.holdOf(env);
    // range: the pressed one; of: the one `last` was asked for, which is what is drawn
    const S = { host: null, range: "2h", timer: null, accTimer: null, seq: 0, abort: null, last: null, of: "2h", shown: null, off: null, api: null, acting: "" };
    let R = null;                                  // the mounted page's parts
    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = text;
      return e;
    }
    function svg(tag, attrs) {
      const e = doc.createElementNS(SVG, tag);
      for (const k of Object.keys(attrs)) e.setAttribute(k, attrs[k]);
      return e;
    }
    const setText = (e, t) => { if (e.textContent !== t) e.textContent = t; };
    /** Keeps `box`'s children in step with `items`: one element per key, reused, in order. make(item) -> {el, update}. */
    function keyed(box, make) {
      let have = new Map();
      return (items, keyOf) => {
        const next = new Map();
        items.forEach((it, i) => { const k = keyOf(it, i); next.set(k, have.get(k) || make(it, i)); });
        const same = next.size === have.size && [...next.keys()].every((k, i) => k === [...have.keys()][i]);
        if (!same) box.replaceChildren(...[...next.values()].map((v) => v.el));
        have = next;
        items.forEach((it, i) => next.get(keyOf(it, i)).update(it, i));
      };
    }

    /** One chart: title, value, plot with crosshair, note. update({value, pts, start, end, step, max, fmt, note, limit}). */
    function chart(title, cls, tag) {
      const box = el("div", "mach-chart " + cls), head = el("div", "mach-ct"), value = el("b");
      head.append(el(tag || "span", null, title), value);
      const plot = el("div", "mach-plot");
      plot.setAttribute("tabindex", "0");
      plot.setAttribute("role", "group");
      const pic = svg("svg", { viewBox: "0 0 " + W + " " + H, preserveAspectRatio: "none", "aria-hidden": "true" });
      const limit = svg("path", { class: "mach-limit", d: "" }), line = svg("path", { class: "mach-line", d: "" });
      pic.append(svg("path", { class: "mach-grid", d: "M0 0H580M0 50H580M0 100H580" }), limit, line);
      const limText = el("span", "mach-limtext"), none = el("span", "mach-none", "no readings");
      const hair = el("span", "mach-hair"), dot = el("span", "mach-dot"), tip = el("span", "mach-tip");
      tip.setAttribute("aria-live", "polite");
      plot.append(pic, limText, none, hair, dot, tip);
      const note = el("div", "mach-note");
      box.append(head, plot, note);
      let D = null, at = null;                     // the last update; the time under the crosshair
      const show = (on) => { hair.hidden = dot.hidden = tip.hidden = !on; };
      function cross() {
        const i = at === null || !D ? -1 : nearest(D.pts, at);
        show(i >= 0);
        if (i < 0) return;
        const p = D.pts[i], x = (p[0] - D.start) / Math.max(1, D.end - D.start) * 100;
        hair.style.left = dot.style.left = x + "%";
        dot.style.top = (100 - Math.max(0, Math.min(p[1] / D.max, 1)) * 100) + "%";
        tip.style.left = Math.max(12, Math.min(88, x)) + "%";
        setText(tip, clock(p[0], D.end - D.start > 86400) + "  " + D.fmt(p[1]));
      }
      const move = (ev) => {
        const r = plot.getBoundingClientRect();
        if (!D || !(r.width > 0)) return;
        at = D.start + (ev.clientX - r.left) / r.width * (D.end - D.start);
        cross();
      };
      const leave = () => { at = null; cross(); };
      plot.addEventListener("pointermove", move);
      plot.addEventListener("pointerdown", move);
      plot.addEventListener("pointerleave", leave);
      plot.addEventListener("blur", leave);
      plot.addEventListener("keydown", (ev) => {
        if (!D || !D.pts.length) return;
        const n = D.pts.length, i = at === null ? n - 1 : nearest(D.pts, at);
        const to = { ArrowLeft: at === null ? i : i - 1, ArrowRight: at === null ? i : i + 1, Home: 0, End: n - 1 }[ev.key];
        if (ev.key === "Escape") { leave(); return; }
        if (to === undefined) return;
        ev.preventDefault();
        at = D.pts[Math.max(0, Math.min(n - 1, to))][0];
        cross();
      });
      show(false);
      return { el: box, update(d) {
        D = d;
        setText(value, d.value);
        setText(note, d.note);
        none.hidden = d.pts.length > 0;
        line.setAttribute("d", linePath(d.pts, d.start, d.end, d.step, d.max));
        const lim = d.limit && d.limit.v <= d.max ? d.limit : null, y = lim ? 100 - lim.v / d.max * 100 : 0;
        limit.setAttribute("d", lim ? "M0 " + y + "H" + W : "");
        limText.hidden = !lim;
        if (lim) { limText.style.top = y + "%"; setText(limText, lim.text); }
        plot.setAttribute("aria-label", title + ", now " + d.value + ", " + d.note + (lim ? ", " + lim.text : "") + ". Arrow keys read single values.");
        cross();
      } };
    }

    function gpuCard(g, i) {
      const box = el("section", "mach-card mach-g" + (i % 2)), title = el("div", "mach-title"), role = el("span", "mach-mu");
      const name = el("h2");
      title.append(name, role);
      const big = el("div", "mach-big"), used = el("b"), cap = el("span");
      big.append(used, cap);
      const bar = el("div", "mach-parts"), keys = el("div", "mach-keys");
      bar.setAttribute("role", "img");
      const three = el("div", "mach-three"), k = "mach-k-gpu" + (i % 2);
      const mem = chart("Memory", k), load = chart("Load", k), power = chart("Power", k);
      three.append(mem.el, load.el, power.el);
      box.append(title, big, bar, keys, three);
      let sig = "";
      return { el: box, update(card, n) {
        const d = S.shown, of = (s) => pointsOf(d.series["gpu" + n + "_" + s]);
        const base = { start: d.start, end: d.end, step: d.step }, long = d.end - d.start > 86400;
        setText(name, str(card.name));
        setText(role, gpuRole(card));
        used.style.minWidth = isNum(card.total) && card.total < 10 * GB ? "3ch" : "4ch";      // "of" stands still
        setText(used, isNum(card.used) ? short(card.used / GB) : "–");
        setText(cap, (isNum(card.total) ? "of " + short(card.total / GB) + " GB" : "GB") + " memory in use");
        const parts = gpuParts(card), text = parts.map((p) => p.label + " " + bytes(p.v)), now = JSON.stringify([text, parts.map((p) => p.cls)]);
        if (now !== sig) {
          sig = now;
          bar.setAttribute("aria-label", text.join(", "));
          bar.replaceChildren(...parts.map((p) => { const s = el("span", p.cls); s.style.width = (100 * p.v / card.total).toFixed(2) + "%"; return s; }));
          keys.replaceChildren(...parts.map((p, j) => { const s = el("span"); s.append(el("i", p.cls), el("span", null, text[j])); return s; }));
        }
        const words = RANGES.find((r) => r[0] === S.of)[3], when = (p) => " at " + clock(p[0], long);
        const m = of("mem"), mh = highest(m), low = m.length ? Math.min(...m.map((p) => p[1])) : 0;
        const total = isNum(card.total) && card.total > 0 ? card.total : niceMax(mh ? mh[1] : GB);
        mem.update(Object.assign({ value: bytes(card.used), pts: m, max: total, fmt: bytes, note: !mh ? "" : mh[1] < total * 0.02 ? "nothing loaded"
          : mh[1] - low < total * 0.03 ? "steady " + words : "highest " + bytes(mh[1]) + when(mh) }, base));
        const l = of("load"), lh = highest(l);
        load.update(Object.assign({ value: percent(card.load), pts: l, max: 100, fmt: percent,
          note: !lh ? "" : lh[1] < 1 ? "idle" : "highest " + percent(lh[1]) + when(lh) }, base));
        const p = of("power"), ph = highest(p), cap2 = isNum(card.power_limit) && card.power_limit > 0 ? card.power_limit : null;
        power.update(Object.assign({ value: watt(card.power), pts: p, max: cap2 || niceMax(ph ? ph[1] * 1.1 : 100), fmt: watt,
          note: [cap2 ? "limit " + watt(cap2) : "", isNum(card.temp) ? "now " + celsius(card.temp) : ""].filter(Boolean).join(", ") }, base));
      } };
    }

    function hostCharts(box) {
      const c = [["RAM", "mach-k-ram"], ["CPU", ""], ["CPU temperature", ""], ["Network in", ""]].map(([t, k]) => {
        const card = el("section", "mach-card"), ch = chart(t, k, "h2");
        ch.el.style.flex = "1 0 auto";
        card.append(ch.el);
        box.append(card);
        return { card, ch };
      });
      const hold = (key, max) => (env.live ? env.live.hold("machine" + S.of + key, max) : max);
      return (d) => {
        const n = d.now, base = { start: d.start, end: d.end, step: d.step }, long = d.end - d.start > 86400;
        const put = (i, key, value, fmt, max, extra, limit, known) => {
          const pts = pointsOf(d.series[key]), h = highest(pts), top = hold(key, max(h ? h[1] : 0));
          const note = !h ? "" : (extra ? "scale to " + extra(top) + ", " : "") + "highest " + fmt(h[1]) + " at " + clock(h[0], long);
          c[i].card.hidden = !known && !pts.length && d.ok;      // a sensor this machine does not have
          c[i].ch.update(Object.assign({ value, pts, max: top, fmt, note, limit }, base));
        };
        const gb = (v) => trim(v / GB) + " GB";
        put(0, "ram", isNum(n.ram_used) ? short(n.ram_used / GB) + " of " + bytes(n.ram_total) : "of " + bytes(n.ram_total), bytes,
          (h) => Math.min(niceMax(h * 1.1 / GB) * GB, isNum(n.ram_total) ? n.ram_total : Infinity), gb,
          isNum(n.ram_total) && d.alerts && d.alerts.ram_free ? { v: n.ram_total - d.alerts.ram_free, text: "alert below " + Math.round(d.alerts.ram_free / 1e9) + " GB free" } : null, isNum(n.ram_total));
        put(1, "cpu", percent(n.cpu), percent, (h) => Math.min(100, Math.max(10, niceMax(h * 1.1))), percent, null, isNum(n.cpu));
        put(2, "cpu_temp", celsius(n.cpu_temp), celsius, (h) => Math.max(100, h), null,
          d.alerts && d.alerts.cpu_temp ? { v: d.alerts.cpu_temp, text: "alert " + d.alerts.cpu_temp + " °C" } : null, isNum(n.cpu_temp));
        put(3, "net_in", mbit(n.net_in), mbit, (h) => niceMax(Math.max(1, h * 1.1 * 8 / 1e6)) * 1e6 / 8, (v) => trim(v * 8 / 1e6) + " Mbit/s", null, isNum(n.net_in));
      };
    }

    function table() {
      const box = el("section", "mach-card"), head = el("div", "mach-th"), title = el("h2"), unitEl = el("span"), rows = el("div");
      head.append(title, unitEl);
      box.append(head, rows);
      const sync = keyed(rows, () => {
        const row = el("div", "mach-row"), name = el("span"), track = el("span", "mach-track"), fill = el("i"), val = el("span", "mach-val");
        track.append(fill);
        row.append(name, track, val);
        return { el: row, update(r) {
          setText(name, r.name);
          setText(val, r.value + (r.over ? ", over the limit" : ""));
          fill.style.width = Math.max(1, 100 * r.share).toFixed(1) + "%";
          row.className = "mach-row" + (r.over ? " mach-over" : "");
        } };
      });
      return { el: box, update(t) {
        setText(title, t.title);
        setText(unitEl, t.unit);
        box.hidden = !t.rows.length;
        sync(t.rows, (r, i) => i);
      } };
    }

    function service() {
      const row = el("div", "mach-s"), name = el("b"), state = el("span", "mach-mu"), note = el("span", "mach-mu mach-snote"), act = el("div", "mach-act");
      const msg = el("span", "mach-msg"), code = el("code"), btn = el("button");
      msg.setAttribute("role", "status");
      btn.type = "button";
      act.append(msg, code, btn);
      row.append(el("i"), name, state, note, act);
      let cur = null;
      btn.addEventListener("click", () => {
        if (!cur) return;
        if (cur.sleep) change(cur.sleep === "asleep" ? "wake" : "sleep", msg);
        else if (cur.command) copy(cur.command, code, msg);
      });
      return { el: row, update(v) {
        cur = v;
        const st = Object.prototype.hasOwnProperty.call(STATES, v.state) ? v.state : "unknown";
        row.setAttribute("data-state", st);
        setText(name, str(v.name));
        setText(state, st === "ok" && v.name === "Backup" ? "up to date" : STATES[st]);
        setText(note, str(v.note));
        const label = str(v.command_label) || "Command", sleeps = v.sleep === "awake" || v.sleep === "asleep";
        code.hidden = sleeps || !v.command;
        btn.hidden = !sleeps && !v.command;
        setText(code, sleeps ? "" : str(v.command));
        setText(btn, !sleeps ? "Copy command" : S.acting ? (S.acting === "sleep" ? "Going to sleep…" : "Waking up…") : v.sleep === "asleep" ? "Wake up" : "Put to sleep");
        btn.disabled = sleeps && !!S.acting;
        btn.title = sleeps ? (v.sleep === "asleep" ? "loads the model onto the card again" : "moves the model from the card to RAM") : "";
        if (sleeps) btn.removeAttribute("aria-label"); else btn.setAttribute("aria-label", label + ": copy the command");
      } };
    }
    async function copy(text, code, msg) {
      try {
        await env.clipboard().writeText(text);
        setText(msg, "Copied.");
      } catch (e) {
        try { const s = doc.getSelection(); s.selectAllChildren(code); } catch (e2) { /* no selection either */ }
        setText(msg, "Select the command to copy it.");
      }
    }
    async function change(op, msg) {
      if (S.acting) return;
      S.acting = op;
      setText(msg, "");
      render();
      let said = "";
      try {
        S.api = S.api || env.makeApi();
        await S.api("POST", "/api/term/machine", { op });
      } catch (e) {
        said = e && e.status === 401 ? "The Terminal login is over. Press F5 to log in again. If that does not help, close the window and open it again." : "Not done: " + str(String(e && e.message || e));
      }
      S.acting = "";
      setText(msg, said);
      render();
      load();
    }

    function render() {
      if (!R || !S.last || hold(R.root, render)) return;
      const d = S.shown = env.live ? env.live.merge(S.last, S.of === "today") : S.last, r = RANGES.find((x) => x[0] === S.of);
      if (R.mark) R.mark.paint();
      setText(R.sub, r[2] + ", one reading every " + every(S.last.step) + ".");
      R.gpus.hidden = !list(d.now.gpus).length;
      R.syncGpus(list(d.now.gpus), (g, i) => i);
      R.host(d);
      R.syncTables(tables(d), (t) => t.title);
      R.syncServices(list(d.now.services).filter((v) => v && v.name), (v) => v.name);
      R.body.hidden = false;
    }
    function complain(text) {
      R.err.hidden = !text;
      setText(R.err, text || "");
    }
    const shown = () => S.host !== null && !doc.hidden;
    function stop() {
      if (S.timer !== null) { env.clearTimeout(S.timer); S.timer = null; }
      S.seq++;                                     // an answer still under way is dropped
      if (S.abort) { S.abort.abort(); S.abort = null; }
    }
    async function load() {
      stop();
      if (!shown()) return;
      const mine = S.seq, range = S.range, ab = env.AbortController ? new env.AbortController() : null;
      S.abort = ab;
      let err = "";
      try {
        const res = await env.fetch("/api/machine.json?range=" + range, { cache: "no-cache", credentials: "same-origin", signal: ab ? ab.signal : undefined });
        const j = await res.json();
        if (mine !== S.seq) return;
        if (!res.ok || !j || typeof j.now !== "object" || !j.now || typeof j.series !== "object" || !j.series) throw new Error(str(j && j.error) || "HTTP " + res.status);
        S.last = j;
        S.of = range;
        err = str(j.error);
        render();
      } catch (e) {
        if (mine !== S.seq) return;
        err = "The board does not answer" + (S.last ? "; these are the readings from " + clock(S.last.at, false) + "." : ". Trying again.");
      }
      S.abort = null;
      complain(err);
      S.timer = env.setTimeout(() => { S.timer = null; load(); }, env.live && env.live.has() && !err ? SLOW_MS : POLL_MS);
    }
    /** The Claude accounts, every ACCOUNTS_MS beside the readings. The answer has the email: it is kept in the page's rows alone. */
    async function loadAccounts() {
      if (S.accTimer !== null) { env.clearTimeout(S.accTimer); S.accTimer = null; }
      const at = R;
      if (!at || !at.acc || doc.hidden) return;
      let j = null, err = "";
      try { j = await env.accountsApi("GET", env.accounts.PATH); } catch (e) { err = e && e.status === 401 ? env.accounts.LOCKED : "The accounts could not be read. Trying again."; }
      if (R !== at) return;                        // another visit has its own
      if (j) at.acc.update(j); else at.acc.fail(err);
      if (S.accTimer !== null) env.clearTimeout(S.accTimer);
      S.accTimer = doc.hidden ? null : env.setTimeout(() => { S.accTimer = null; loadAccounts(); }, ACCOUNTS_MS);
    }
    const onVisible = () => { if (doc.hidden) stop(); else load(); loadAccounts(); };

    function mount(host) {
      unmount();
      const root = el("div", "mach"), head = el("header", "mach-head"), sub = el("span", "mach-sub", "Reading…");
      const ranges = el("div", "mach-ranges");
      ranges.setAttribute("role", "group");
      ranges.setAttribute("aria-label", "time range");
      const btns = RANGES.map(([id, label]) => {
        const b = el("button", null, label);
        b.type = "button";
        b.setAttribute("aria-pressed", String(id === S.range));
        b.addEventListener("click", () => {
          S.range = id;
          btns.forEach((x, i) => x.setAttribute("aria-pressed", String(RANGES[i][0] === id)));
          load();
        });
        return b;
      });
      ranges.append(...btns);
      const mark = env.live ? env.live.mark() : null;
      head.append(...[el("h1", null, "Machine"), sub, mark && mark.el, ranges].filter(Boolean));
      const err = el("div", "mach-err");
      err.setAttribute("role", "status");
      err.hidden = true;
      const body = el("div"), gpus = el("div", "mach-gpus"), hostBox = el("div", "mach-host"), tabs = el("div", "mach-tables");
      body.style.display = "contents";
      const svc = el("section", "mach-card mach-svc"), rows = el("div");
      svc.append(el("h2", null, "Services"), rows);
      const acc = env.accounts ? env.accounts.table({ document: doc, hold, now: () => Date.now() / 1000, copy }) : null;
      body.append(...[gpus, hostBox, tabs, svc].concat(acc ? [acc.el] : []));
      body.hidden = true;
      root.append(head, err, body);
      host.append(root);
      S.host = host;
      S.last = null;
      R = { root, sub, mark, err, body, gpus, acc, host: hostCharts(hostBox), syncGpus: keyed(gpus, gpuCard), syncTables: keyed(tabs, table), syncServices: keyed(rows, service) };
      doc.addEventListener("visibilitychange", onVisible);
      if (env.live) S.off = env.live.watch(() => { if (S.last) render(); else mark.paint(); });
      load(); loadAccounts();
    }
    function unmount() {
      if (S.host === null) return;
      stop();
      if (S.accTimer !== null) { env.clearTimeout(S.accTimer); S.accTimer = null; }
      if (S.off) { S.off(); S.off = null; }
      doc.removeEventListener("visibilitychange", onVisible);
      R.root.remove();
      R = null;
      S.host = S.last = S.shown = null;
    }
    return { mount, unmount };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { create, POLL_MS, niceMax, bytes, duration, linePath, nearest, gpuParts, tables, every };
    return;
  }
  window.MachinePage = create({ document, live: window.ccbLive, accounts: window.ccbAccounts, accountsApi: window.ccbRepoDialog.makeApi(window.ccbTransport.request),
    fetch: window.ccbTransport.request, AbortController: window.AbortController,
    setTimeout: (f, ms) => window.setTimeout(f, ms), clearTimeout: (t) => window.clearTimeout(t),
    clipboard: () => window.navigator.clipboard, makeApi: () => window.ccbRepoDialog.makeApi(window.ccbTransport.request) });
})();
