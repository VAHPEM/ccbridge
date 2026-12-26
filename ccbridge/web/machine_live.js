/* The machine's numbers of the last second, for Home, Machine and the Terminal's line: window.ccbLive = {watch(fn) -> off,
   merge(doc), mark() -> {el, paint()}, state(), has(), hold(key, max), returns() (how often the board answered again)}. Asks GET /api/machine-live.json once a second while
   somebody watches and the page can be seen, never otherwise; one question at a time, for all watchers. merge() lays the last
   reading over a machine.json document (the newer number wins) and the last minute's points over its lines: a minute old, a
   point gives way to Prometheus' line, so nothing jumps when that arrives. A number that stopped never looks alive: state()
   says so after LATE_MS without a reading, also when no answer comes at all. Under node `create(env)` is exported. */
(function () {
  "use strict";
  const URL_ = "/api/machine-live.json";
  const EVERY_MS = 1000, LATE_MS = 5000, GIVE_UP_MS = 3000, SOON_MS = 250, START_MS = 1500, OFF_MS = 30000;
  const KEEP_S = 120, SHOWN_S = 60, HOLE_S = 5, HOLD_MS = 120000, JOIN_S = 30;
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  const list = (v) => (Array.isArray(v) ? v : []);
  const two = (n) => (n < 10 ? "0" : "") + n;
  const hms = (ms) => { const d = new Date(ms); return two(d.getHours()) + ":" + two(d.getMinutes()) + ":" + two(d.getSeconds()); };
  const HOST = ["ram_used", "ram_total", "cpu", "cpu_temp", "net_in"], CARD = ["used", "total", "load", "power", "power_limit", "temp"];
  const LINES = ["ram", "cpu", "cpu_temp", "net_in"], CARD_LINES = ["mem", "load", "power"];

  /** Prometheus' points with the live ones of the last minute in their place (further back while Prometheus is behind). */
  function join(prom, live) {
    if (!live.length) return prom;
    const end = live[live.length - 1][0], lastP = prom.length ? prom[prom.length - 1][0] : -Infinity;
    const from = Math.min(end - SHOWN_S, lastP), mine = live.filter((p) => p[0] > from);
    return prom.filter((p) => p[0] < mine[0][0]).concat(mine, prom.filter((p) => p[0] > end));
  }
  /** The newest points without a hole: what was read before the reader paused is Prometheus' part. */
  function tail(points) {
    let i = points.length - 1;
    while (i > 0 && points[i].t - points[i - 1].t <= HOLE_S) i--;
    return points.slice(Math.max(0, i));
  }

  function create(env) {
    const doc = env.document, now = env.now || (() => Date.now());
    const watchers = new Set(), held = new Map();
    let timer = null, lateTimer = null, gen = 0, abort = null;
    let last = null, points = [], seen = null, since = null, off = false, lost = false, returns = 0;     // seen: when the last reading was made, by this clock

    const live = () => watchers.size > 0 && !doc.hidden;
    function tell() { for (const fn of [...watchers]) { try { fn(); } catch (e) { /* a page's drawing error never ends the reading */ } } }
    function clear() {
      gen++;
      if (timer !== null) env.clearTimeout(timer);
      timer = null;
      if (abort) abort.abort();
      abort = null;
    }
    /** Tells the watchers the moment the last reading is too old, whatever the question on its way does. */
    function watchAge() {
      if (lateTimer !== null) env.clearTimeout(lateTimer);
      lateTimer = null;
      if (!live() || off) return;
      const ms = Math.max(seen === null ? 0 : seen + LATE_MS, since + START_MS) - now();
      if (ms > 0) lateTimer = env.setTimeout(() => { lateTimer = null; tell(); }, ms + 20);
    }
    function rest() { clear(); watchAge(); }
    function got(j) {
      off = j.live !== true;
      if (off || !isNum(j.at) || !isObj(j.now)) return;
      if (last && j.at < last.at) points = [];                 // the machine's clock was set back
      const to = points.length ? points[points.length - 1].t : -Infinity;
      points = points.concat(list(j.points).filter((p) => isObj(p) && isNum(p.t) && p.t > to)).filter((p) => p.t > j.at - KEEP_S);
      last = j;
      seen = now() - 1000 * Math.max(0, isNum(j.age) ? j.age : 0);
      watchAge();
    }
    /** ms until the next question: just after the reader's next reading. */
    function pause(j) {
      if (off) return OFF_MS;
      if (!isNum(j.at)) return now() - since < START_MS ? SOON_MS : EVERY_MS;      // the reader has just begun
      return isNum(j.age) && j.age < 1 ? Math.max(SOON_MS, EVERY_MS - j.age * 1000 + 40) : EVERY_MS;
    }
    const liveUrl = () => URL_ + (last ? "?since=" + last.at : "");
    async function ask() {
      clear();
      if (!live()) return;
      const mine = gen, ab = env.AbortController ? new env.AbortController() : null;
      abort = ab;
      let wait = EVERY_MS;
      const ends = env.setTimeout(() => { if (ab) ab.abort(); }, GIVE_UP_MS);
      try {
        const res = await env.fetch(liveUrl(), { cache: "no-store", credentials: "same-origin", redirect: "error", signal: ab ? ab.signal : undefined });
        if (res.status === 404) { if (mine === gen) { off = true; wait = OFF_MS; } }
        else {
          if (res.status !== 200) throw new Error("HTTP " + res.status);
          const j = JSON.parse(await res.text());
          if (mine === gen) { if (lost) { lost = false; returns++; } got(isObj(j) ? j : {}); wait = pause(isObj(j) ? j : {}); }
        }
      } catch (e) { if (mine === gen) lost = true; }           // no answer: state() says so in time, and the next question comes
      env.clearTimeout(ends);
      if (mine !== gen) return;
      abort = null;
      timer = env.setTimeout(ask, wait);
      tell();
    }
    /** The page can be seen again (or not): at once a new reading, and until it is there the state tells the old one's age. */
    function back() {
      if (!live()) { rest(); return; }
      since = now();
      watchAge();
      ask();
      tell();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", back);
    if (env.window && env.window.addEventListener) {
      env.window.addEventListener("pageshow", () => { if (live()) back(); });
      env.window.addEventListener("focus", () => { if (live() && !fresh()) back(); });      // timers held back meanwhile
    }

    const fresh = () => seen !== null && now() - seen < LATE_MS;
    /** {mode: "off" | "start" | "live" | "part" | "late", text}. */
    function state() {
      if (off) return { mode: "off", text: "" };
      if (fresh()) {
        const c = last.cards_at, heard = isNum(c), from = heard ? c : last.cards_since;      // never heard: since when they are waited for
        if (isNum(from) && last.at - from >= LATE_MS / 1000)
          return { mode: "part", text: "live, graphics cards not" + (heard ? " since " + hms(seen - (last.at - c) * 1000) : "") };
        return { mode: "live", text: "live" };
      }
      if (since === null || now() - since < START_MS) return { mode: "start", text: seen === null ? "starting" : "last at " + hms(seen) };
      return { mode: "late", text: seen === null ? "no live numbers" : "not live since " + hms(seen) };
    }
    function watch(fn) {
      watchers.add(fn);
      if (watchers.size === 1) { since = now(); watchAge(); ask(); }
      return () => { if (watchers.delete(fn) && !watchers.size) rest(); };
    }

    /** `m` (machine.json's document or home_model's machine()) with the last reading; `fixed`: its start stays ("today"). */
    function merge(m, fixed) {
      m = isObj(m) ? m : {};
      if (!last || off) return m;
      const old = isObj(m.now) ? m.now : {}, out = Object.assign({}, old), n = last.now;
      const newer = !isNum(m.at) || last.at >= m.at - LATE_MS / 1000;          // a stopped reading gives way to Prometheus' numbers
      const cards = list(old.gpus).filter(isObj).map((g, i) => ({ id: isNum(g.card) ? g.card : i, g: Object.assign({}, g) }));
      if (newer) {
        for (const k of HOST) if (isNum(n[k])) out[k] = n[k];
        for (const c of list(n.gpus)) {
          let to = cards.find((x) => x.id === c.card);
          if (!to) { to = { id: c.card, g: { card: c.card, name: c.name, programs: [] } }; cards.push(to); }
          for (const k of CARD) if (isNum(c[k])) to.g[k] = c[k];
        }
      }
      out.gpus = cards.map((c) => c.g);
      const mine = tail(points), series = Object.assign({}, isObj(m.series) ? m.series : {});
      const put = (key, of) => { series[key] = join(list(series[key]), mine.map((p) => [p.t, of(p)]).filter((p) => isNum(p[1]))); };
      for (const k of LINES) put(k, (p) => p[k]);
      cards.forEach((c, i) => CARD_LINES.forEach((k, j) => put("gpu" + i + "_" + k, (p) => list(isObj(p.cards) ? p.cards[c.id] : null)[j])));
      const res = Object.assign({}, m, { now: out, series, step: Math.max(isNum(m.step) ? m.step : 0, JOIN_S) });
      if (isNum(m.end) && isNum(m.start) && last.at > m.end) {
        res.end = last.at;
        if (!fixed) res.start = m.start + last.at - m.end;
        for (const k of Object.keys(series)) series[k] = list(series[k]).filter((p) => p[0] >= res.start);
      }
      return res;
    }
    /** A scale that grows at once and shrinks only after two minutes: a short peak does not make the line jump twice. */
    function hold(key, max) {
      const h = held.get(key), t = now();
      if (!h || max >= h.max || t - h.t > HOLD_MS) { held.set(key, { max, t }); return max; }
      return h.max;
    }
    function mark() {
      const el = doc.createElement("span"), dot = doc.createElement("i"), text = doc.createElement("span");
      dot.setAttribute("aria-hidden", "true");
      el.setAttribute("role", "status");
      el.append(dot, text);
      const paint = () => {
        const s = state(), cls = "live l-" + s.mode;
        if (el.className !== cls) el.className = cls;
        if (text.textContent !== s.text) text.textContent = s.text;
      };
      paint();
      return { el, paint };
    }
    return { watch, merge, state, hold, mark, has: () => last !== null && !off, returns: () => returns };
  }

  if (typeof module !== "undefined" && module.exports) { module.exports = { create, join, tail }; return; }
  window.ccbLive = create({ document, window, fetch: window.ccbTransport.request, AbortController: window.AbortController,
    setTimeout: (f, ms) => window.setTimeout(f, ms), clearTimeout: (t) => window.clearTimeout(t) });
})();
