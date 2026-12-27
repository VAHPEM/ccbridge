/* Home's pure logic: ranges, the machine tiles, the chart lanes, bars on the time axis, the words beside them, the
   search. Input: /api/home.json (ccbridge/boardfacts.py) and /api/machine.json, both read with care (a number that is
   none becomes a dash). Times are unix seconds. Tested by tests/test_web_home.py under node. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  if (node) for (const f of ["data", "model"]) require("./board_" + f + ".js");
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const { isObj, str, num, fmtTokens } = B;

  const RANGES = [["30m", "30 min"], ["2h", "2 hours"], ["today", "Today"], ["7d", "7 days"]];
  const GB = 1024 * 1024 * 1024;
  const DASH = "–";
  const STATE_WORD = { done: "done", merging: "merging", merge: "waiting to merge", review: "in review", working: "working",
    needs_you: "needs you", hold: "on hold", waiting: "waiting" };
  const PLAN_WORD = { running: "running", needs_you: "needs you", waiting: "waiting", paused: "paused" };
  const GPU_COLORS = ["c2", "c3", "c5", "c6"];
  const list = (x) => (Array.isArray(x) ? x.filter(isObj) : []);
  const two = (n) => (n < 10 ? "0" : "") + n;

  /** [from, to] of a range on the axis; "today" starts at local midnight (never less than 30 min). */
  function span(range, now) {
    if (range === "today") {
      const d = new Date(now * 1000);
      return [Math.min(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 1000, now - 1800), now];
    }
    return [now - ({ "30m": 1800, "7d": 7 * 86400 }[range] || 7200), now];
  }
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function hhmm(t) { const d = new Date(t * 1000); return two(d.getHours()) + ":" + two(d.getMinutes()); }
  function sameDay(a, b) { return new Date(a * 1000).toDateString() === new Date(b * 1000).toDateString(); }
  /** "22:30", with the day when it is another one: "Fri 01:00". */
  function clock(t, now) { return (sameDay(t, now) ? "" : DAYS[new Date(t * 1000).getDay()] + " ") + hhmm(t); }
  function today(now) { const d = new Date(now * 1000); return DAYS[d.getDay()] + " " + d.getDate() + " " + MONTHS[d.getMonth()] + ", " + hhmm(now); }
  /** "6 min", "2 h 10 min", "3 d 4 h". */
  function dur(s) {
    const m = Math.max(0, Math.floor(s / 60));
    if (m < 60) return m + " min";
    if (m < 1440) return Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
    return Math.floor(m / 1440) + " d" + (Math.floor((m % 1440) / 60) ? " " + Math.floor((m % 1440) / 60) + " h" : "");
  }
  /** The axis' labels: [{t, x (0..100), text}], on round local times, at most about 8. */
  function ticks(t0, t1) {
    const steps = [300, 600, 1200, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
    const step = steps.find((s) => (t1 - t0) / s <= 8) || 86400;
    const off = new Date(t1 * 1000).getTimezoneOffset() * 60;
    const out = [];
    for (let t = Math.ceil((t0 - off) / step) * step + off; t <= t1; t += step) {
      out.push({ t, x: pct(t, t0, t1), text: step >= 86400 ? DAYS[new Date(t * 1000).getDay()] + " " + new Date(t * 1000).getDate() : hhmm(t) });
    }
    return out;
  }
  function pct(t, t0, t1) { return Math.max(0, Math.min(100, (t - t0) / (t1 - t0) * 100)); }

  // ---- numbers
  function fix(v, d) { return v === null ? DASH : v.toFixed(d); }
  function gb(b) { return b === null ? DASH : (b / GB).toFixed(b / GB >= 100 ? 0 : 1); }
  function size(b) { return b === null ? DASH : b / GB >= 1000 ? (b / GB / 1024).toFixed(1) + " TB" : gb(b) + " GB"; }
  function share(a, b) { return a === null || !b ? 0 : Math.max(0, Math.min(100, a / b * 100)); }
  function gpuName(g, i) { return str(g && g.name).replace(/^NVIDIA\s+/, "").replace(/^GeForce\s+/, "").replace(/\s+Blackwell\b.*$/, "").slice(0, 40) || "card " + (i + 1); }
  const n_ = (n, one, many) => n + " " + (n === 1 ? one : many || one + "s");

  /** The machine document made safe: {ok, error (a sentence), now, series, step}. After a failed read the lines stay as
      they are (they end where they ended), the numbers do not: an old one must not look like now. */
  function machine(doc, failed) {
    const d = isObj(doc) ? doc : {};
    const ok = d.ok === true && isObj(d.now) && !failed;
    return { ok, error: ok ? "" : failed || str(d.error).slice(0, 200) || "The machine numbers are not available.", now: ok ? d.now : {},
      series: d.ok === true && isObj(d.series) ? d.series : {}, step: num(d.step) || 60, at: num(d.at) };
  }

  /** The figures the used part of `total` may need ("99.9"): its room is kept, so that the unit beside it stands still. */
  const wide = (total) => (total !== null && total < 10 * GB ? 3 : 4);
  /** The tiles on top: [{id, name, value, w (figures to keep room for), unit, fill (0..100), tone, note}]. */
  function tiles(m, home, now) {
    const x = m.now, out = [];
    const cap = (a, b, word) => (a !== null && b && a / b >= 0.9 ? "almost full, " : "") + word;
    const ram = num(x.ram_used), ramT = num(x.ram_total);
    out.push({ id: "ram", name: "RAM", value: gb(ram), w: wide(ramT), unit: ramT ? "of " + size(ramT) : "GB", fill: share(ram, ramT), tone: "c1",
      note: ram !== null && ramT ? cap(ram, ramT, size(ramT - ram) + " free") : "" });
    const gpus = list(x.gpus);
    gpus.forEach((g, i) => {
      const u = num(g.used), t = num(g.total), l = num(g.load);
      out.push({ id: "gpu" + i, name: "VRAM, " + gpuName(g, i), value: gb(u), w: wide(t), unit: t ? "of " + size(t) : "GB", fill: share(u, t), tone: GPU_COLORS[i % 4],
        note: u !== null && t ? cap(u, t, size(t - u) + " free") + (l !== null ? ", " + Math.round(l) + " % load" : "") : "" });
    });
    if (!gpus.length) out.push({ id: "gpu0", name: "VRAM", value: DASH, unit: "GB", fill: 0, tone: "c2", note: m.ok ? "no graphics card found" : "" });
    const cpu = num(x.cpu), temp = num(x.cpu_temp);
    out.push({ id: "cpu", name: "CPU", value: cpu === null ? DASH : String(Math.round(cpu)), w: 3, unit: "%", fill: share(cpu, 100), tone: "c4",
      note: temp !== null ? Math.round(temp) + " °C" : "" });
    const sum = (k) => gpus.map((g) => num(g[k])).filter((v) => v !== null).reduce((a, b) => (a === null ? b : a + b), null);
    const pw = sum("power"), pl = sum("power_limit");
    out.push({ id: "power", name: "GPU power", value: fix(pw, 0), w: pl !== null && pl >= 1000 ? 4 : 3, unit: pl ? "of " + Math.round(pl) + " W" : "W", fill: share(pw, pl), tone: "c4",
      note: gpus.map((g, i) => (num(g.temp) === null ? "" : gpuName(g, i).replace(/^RTX /, "") + " " + Math.round(num(g.temp)) + " °C")).filter(Boolean).join(", ") });
    const du = num(x.disk_used), dt = num(x.disk_total), bk = num(x.backup_at);
    const [dv, dun] = size(du).split(" ");
    out.push({ id: "disk", name: "Disk", value: dv, unit: (dun || "GB") + (dt ? " of " + size(dt) : ""), fill: share(du, dt), tone: "c4",
      note: du === null ? "" : cap(du, dt, bk ? "last backup " + clock(bk, now) : size(dt - du) + " free") });
    const sl = isObj(home && home.slots) ? home.slots : {}, run = num(sl.running), max = num(sl.max);
    const wait = home ? list(home.merges).length : 0;
    out.push({ id: "workers", name: "Workers", value: run === null ? DASH : String(run), unit: max ? "of " + max + " busy" : "busy", fill: share(run, max), tone: "run",
      note: home ? n_(num(home.open_tasks) || 0, "task") + " open" + (wait ? ", " + wait + " to merge" : "") : "" });
    const tk = isObj(home && home.tokens) ? home.tokens : {}, h = num(tk.hour), day = num(tk.day), api = isObj(tk.api) ? tk.api : {};
    const usd = num(api.today_usd);
    const tv = h === null ? [DASH, "", ""] : (h ? fmtTokens(h) : "0").match(/^([\d.]+)(.*)$/) || [0, fmtTokens(h), ""];
    out.push({ id: "tokens", name: "Tokens, last hour", value: h === null ? DASH : tv[1], unit: (tv[2] ? tv[2] + " " : "") + (day ? "of " + fmtTokens(day) + " in 24 h" : ""), fill: share(h, day), tone: "c7",
      note: h === null ? "" : usd ? "$" + usd.toFixed(2) + " of API spend today" : "plan use, no API spend" });
    return out;
  }

  // ---- the lanes
  function points(s) { return (Array.isArray(s) ? s : []).filter((p) => Array.isArray(p) && num(p[0]) !== null && num(p[1]) !== null).map((p) => [p[0], p[1]]); }
  function nice(v) { for (const s of [1, 2, 4, 8, 10, 16, 20, 24, 32, 40, 48, 64, 80, 96, 128, 160, 192, 256, 384, 512, 768, 1024]) if (v <= s) return s; return Math.ceil(v / 1024) * 1024; }
  /** RAM, VRAM and CPU: [{id, name, unit, max, digits, lines: [{label, tone, pts}]}]; values in the lane's unit. */
  function lanes(m, hold) {
    hold = hold || ((k, max) => max);
    const scaled = (k, div) => points(m.series[k]).map((p) => [p[0], p[1] / div]);
    const peak = (ls) => Math.max(0, ...ls.map((l) => l.pts.reduce((a, p) => Math.max(a, p[1]), 0)));
    const gpus = list(m.now.gpus);
    const ram = [{ label: "without cache", tone: "c1", pts: scaled("ram", GB) }];
    const vram = (gpus.length ? gpus : [{}]).map((g, i) => ({ label: gpus.length ? gpuName(g, i) + (num(g.total) ? ", " + size(num(g.total)) : "") : "every card",
      tone: GPU_COLORS[i % 4], pts: scaled("gpu" + i + "_mem", GB) }));
    const cpu = [{ label: "all threads", tone: "c4", pts: scaled("cpu", 1) }];
    const biggest = Math.max(0, ...gpus.map((g) => (num(g.total) || 0) / GB));
    return [{ id: "ram", name: "RAM in use", unit: "GB", digits: 1, max: hold("ram", nice(peak(ram) * 1.1)), lines: ram },
      { id: "vram", name: "VRAM", unit: "GB", digits: 1, max: nice(biggest || peak(vram)), lines: vram },
      { id: "cpu", name: "CPU", unit: "%", digits: 1, max: hold("cpu", Math.min(100, nice(Math.max(10, peak(cpu) * 1.1)))), lines: cpu }];
  }
  /** SVG paths in a 1000 x 100 box: {line, area}; a hole in the samples is a hole in the line. */
  function path(pts, t0, t1, max, step) {
    let line = "", area = "", from = null, last = null;
    const close = () => { if (last !== null) area += "L" + last + " 100L" + from + " 100Z"; };
    let prev = null;
    for (const [t, v] of pts) {
      if (t < t0 - step || t > t1 + step) continue;
      const x = Math.max(0, Math.min(1000, (t - t0) / (t1 - t0) * 1000)).toFixed(1), y = (100 - Math.max(0, Math.min(1, v / max)) * 100).toFixed(1);
      if (prev === null || t - prev > step * 3) { close(); line += "M" + x + " " + y; area += "M" + x + " " + y; from = x; }
      else { line += "L" + x + " " + y; area += "L" + x + " " + y; }
      last = x; prev = t;
    }
    close();
    return { line, area };
  }
  /** The value nearest to t, null when no sample is within two steps. */
  function at(pts, t, step) {
    let best = null;
    for (const p of pts) if (best === null || Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
    return best !== null && Math.abs(best[0] - t) <= step * 2 ? best[1] : null;
  }

  /** One task's row on the axis: {from, width (the thin line), bars: [{x, w, kind, tip}], merged (x or null)}. */
  function row(task, t0, t1) {
    const bars = (Array.isArray(task.bars) ? task.bars : []).filter((b) => Array.isArray(b) && num(b[0]) !== null);
    const end = (b) => (num(b[1]) === null ? t1 : b[1]);
    const seen = bars.filter((b) => end(b) >= t0 && b[0] <= t1);
    const start = bars.length ? Math.min(...bars.map((b) => b[0])) : num(task.started);
    const fin = task.state === "done" ? num(task.finished) : null;
    const stop = task.state === "done" ? (fin === null ? (bars.length ? Math.max(...bars.map(end)) : null) : fin) : t1;
    const a = start === null ? null : pct(start, t0, t1), z = stop === null ? null : pct(stop, t0, t1);
    return { from: a, width: a === null || z === null || stop < t0 ? 0 : Math.max(0, z - a),
      bars: seen.map((b) => ({ x: pct(b[0], t0, t1), w: pct(end(b), t0, t1) - pct(b[0], t0, t1), kind: b[2] === "review" ? "review" : "work",
        tip: (b[2] === "review" ? "reviewed " : "worked ") + dur(end(b) - b[0]) + ", from " + clock(b[0], t1) + (num(b[1]) === null ? ", still running" : "") })),
      merged: fin !== null && fin >= t0 && fin <= t1 ? pct(fin, t0, t1) : null };
  }

  // ---- words
  function planWhen(p, now) {
    if (p.state === "running" && num(p.eta) !== null) return "about " + clock(p.eta, now);
    const s = num(p.since);
    if (s === null) return "";
    if (p.state === "needs_you") return "asked " + dur(now - s) + " ago";
    return p.state === "running" ? "at it for " + dur(now - s) : "since " + clock(s, now);
  }
  /** A plan's state; one that goes on while questions of it wait says so. */
  function planWord(p) {
    const w = PLAN_WORD[p.state] || p.state, n = num(p.asks) || 0;
    return n && p.state !== "needs_you" ? w + ", " + n_(n, "question", "questions") : w;
  }
  /** "P3 · repo", and who leads it when that pane does not simply carry this plan's name (it leads others too, an Eureka does). */
  function planSub(p) {
    const own = str(p.owner_name).replace(/^✓ /, "");
    const both = own.split(" + "), rest = both.filter((x) => x !== p.short);
    const lead = !own || own.startsWith(p.short + ":") || !rest.length ? "" : rest.length < both.length ? "led with " + rest.join(" + ") : "led by " + own;
    return [p.short, p.repo, lead].filter(Boolean).join(" · ");
  }
  /** "3 done, 1 in review, 4 waiting": what the cells say, for a reader who does not see colours. */
  function cellWords(tasks) {
    return Object.keys(STATE_WORD).map((s) => [tasks.filter((t) => t.state === s).length, STATE_WORD[s]]).filter((x) => x[0]).map((x) => x[0] + " " + x[1]).join(", ");
  }
  function summary(home, now) {
    const ps = list(home.plans), run = ps.filter((p) => p.state === "running").length, need = ps.filter((p) => p.state === "needs_you").length;
    const fin = list(home.just_finished).filter((f) => num(f.at) !== null && sameDay(f.at, now)).length;
    const words = [n_(run, "plan runs", "plans run")];
    if (need || !list(home.needs_you).length) words.push(need ? n_(need, "needs you", "need you") : "nothing needs you");
    return words.concat(fin + " finished today").join(", ") + ".";
  }
  /** The plan whose tasks the lanes show: the chosen one while it is open, else the first with work in the range, else the first. */
  function lanePlan(plans, chosen, t0) {
    return plans.find((p) => p.id === chosen) || plans.find((p) => list(p.tasks).some((t) => (t.bars || []).some((b) => num(b[1]) === null || b[1] >= t0))) || plans[0] || null;
  }
  /** The tasks somebody started, then the others: each in the plan's order. */
  function startedFirst(tasks) { return tasks.filter((t) => num(t.started) !== null).concat(tasks.filter((t) => num(t.started) === null)); }
  /** What the search box finds: repositories, then plans, then tasks: [{kind, text, sub, href}], at most `max`. */
  function find(q, runs, repos, max) {
    if (!str(q).trim()) return [];
    const out = [];
    for (const r of repos) if (B.matchText([r.project], q)) out.push({ kind: "repository", text: r.project, sub: "", href: B.routeHash({ view: "repo", project: r.project }) });
    for (const kind of ["plan", "task"]) {
      const hit = runs.filter((r) => (kind === "plan") === (r.kind === "plan") && B.matchText([r.title, r.id, r.ref, r.project], q));
      for (const r of hit.filter((x) => x.open).concat(hit.filter((x) => !x.open))) {
        out.push({ kind: r.kind, text: (r.ref ? r.ref.replace(/\./g, " · ") + ": " : "") + r.title, sub: r.project, href: B.runRoute(r) });
      }
    }
    return out.slice(0, max || 9);
  }

  const M = { RANGES, DASH, STATE_WORD, PLAN_WORD, planWord, span, hhmm, clock, today, dur, ticks, pct, machine, tiles, lanes, path, at, row, planWhen, planSub, cellWords,
    summary, lanePlan, startedFirst, find, list, fix };
  if (node) module.exports = M; else window.ccbHomeModel = M;
})();
