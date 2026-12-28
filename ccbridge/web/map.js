/* ccbridge board, Map page: window.MapPage = {mount(el), unmount()}. Who hands what to whom, how long it takes, what it
   costs. Everything it draws comes from GET /api/map.json?range=today|7d|plan&plan=ID: `map` is web/map.json (the parts,
   their texts and connections, places in a grid), `counts` the numbers of the range (mapfacts.map_counts). A new part is
   an edit of map.json: the lines find their way here (`route`), the words beside them their place (`place`).
   A number that is null is "not measured", never 0. Read every POLL_MS while mounted and visible. Every text goes in with
   textContent. Styles: map.css. Under node (`module` defined) `create(env)` and the pure helpers are exported for
   tests/test_web_map_page.py and tests/test_web_map_data.py. */
(function () {
  "use strict";
  const REDRAW = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const POLL_MS = 10000;
  const SVG = "http://www.w3.org/2000/svg";
  const NONE = "not measured";
  const RANGES = [["today", "Today"], ["7d", "7 days"], ["plan", "One plan"]];
  const LIST_EM = 63, SIDE_EM = 86;                // narrower than this: a list instead of the drawing / details below it
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const str = (v) => (typeof v === "string" ? v : "");
  const list = (v) => (Array.isArray(v) ? v : []);
  const obj = (v) => (v && typeof v === "object" ? v : {});
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  // ---- numbers and texts
  function duration(s) {
    if (s < 1) return s > 0 ? "under 1 s" : "0 s";
    if (s < 59.5) return Math.round(s) + " s";
    const m = Math.round(s / 60);
    if (m < 100) return m + " min";
    if (m < 2880) return Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
    return Math.round(m / 1440) + " days";
  }
  function big(n) {
    for (const [size, unit] of [[1e9, "B"], [1e6, "M"], [1e3, "k"]]) {
      if (n >= size * 0.9995) return (n / size >= 99.95 ? (n / size).toFixed(0) : (n / size).toFixed(1).replace(/\.0$/, "")) + unit;
    }
    return String(Math.round(n));
  }
  const money = (n) => (n > 0 && n < 0.01 ? "under $0.01" : "$" + n.toFixed(2));
  function written(field, v) {
    if (field === "usd" || field === "usd_each") return money(v);
    if (field === "tokens") return big(v);
    return field === "seconds" || field === "median" || field === "longest" ? duration(v) : String(Math.round(v));
  }
  /** "link.task.count" -> its row of the counts: links are a list with ids, everything else is counts[a][b]. */
  function rowOf(counts, base) {
    const [a, b] = str(base).split(".");
    const own = (o, k) => (Object.prototype.hasOwnProperty.call(obj(o), k) ? obj(o[k]) : null);
    if (a === "link") return list(obj(counts).links).find((x) => x && x.id === b) || null;
    return own(own(counts, a === "role" ? "roles" : a === "model" ? "models" : a), b);
  }
  /** {row, field, v} for a name; a short one ("count") belongs to `base`. v null: not measured. */
  function look(counts, base, name) {
    const at = name.lastIndexOf(".");
    const row = rowOf(counts, at < 0 ? base : name.slice(0, at)), field = name.slice(at + 1);
    return { row, field, v: row && isNum(row[field]) ? row[field] : null };
  }
  /** Nothing happened, so there is no time and no price either (that is not "not measured"). */
  const empty = (x) => x.v === null && !!x.row && x.row.count === 0 && !(x.row.used === true && (x.field === "usd" || x.field === "tokens"));
  const short = (x) => !!x.row && x.row.partial === true && (x.field === "usd" || x.field === "tokens" || (x.field === "count" && !isNum(x.row.tokens)));
  /** A known number as text; a lower bound is never written as "under" something. */
  const amount = (x) => (short(x) && x.field === "usd" ? "$" + x.v.toFixed(2) : written(x.field, x.v));
  /** A phrase with its numbers. `alone`: one number unknown makes the phrase "not measured", or "" when nothing happened. */
  function say(text, counts, base, alone) {
    let last = null, bad = "";
    const out = str(text).replace(/\{([a-z0-9_.]+)\}|\(([^()|]*)\|([^()|]*)\)/g, (all, name, one, many) => {
      if (name === undefined) return last === 1 ? one : many;
      const x = look(counts, base, name);
      last = x.v;
      if (x.v !== null) return (short(x) ? "at least " : "") + amount(x);
      if (empty(x)) bad = bad || "none"; else bad = "unknown";
      return empty(x) ? "nothing" : NONE;
    });
    return alone && bad ? (bad === "none" ? "" : NONE) : out;
  }
  /** One number for a model's small field: "4.9h", "$77", "at least" as a plus sign (its title says the whole). A model
      that worked has no "0" for what is unknown. */
  function tight(text, counts, base) {
    const x = look(counts, base, str(text).replace(/[{}]/g, ""));
    if (x.v === null) return empty(x) && x.row.used !== true ? "0" : "?";
    const t = x.field === "usd" ? (x.v >= 1 ? "$" + Math.round(x.v) : x.v > 0 ? (short(x) ? amount(x) : "<$1") : "$0") : x.field === "seconds" ? (x.v < 3600 * 99.95 ? (x.v / 3600).toFixed(1) : Math.round(x.v / 3600)) + "h" : written(x.field, x.v);
    return t + (short(x) ? "+" : "");
  }
  /** The phrases of one view: each once, "at least" once. */
  function phrases(texts, counts, base) {
    const out = [];
    for (const t of list(texts)) {
      let s = say(t, counts, base, true);
      if (out.some((x) => x.startsWith("at least "))) s = s.replace(/^at least /, "");
      if (s && !out.includes(s)) out.push(s);
    }
    return out;
  }
  function holds(when, counts) {
    if (!Array.isArray(when)) return true;
    const v = look(counts, "", str(when[0])).v;
    return v !== null && (when[1] === ">" ? v > when[2] : when[1] === "<" ? v < when[2] : false);
  }
  function advice(node, counts) {
    const x = list(node.next).find((n) => holds(n.when, counts));
    return x ? say(x.say, counts, node.counts) : "";
  }
  /** used / idle / planned: `used` of its numbers says it (mapfacts: any work in the range, not only what `count` counts),
      the count where there is no `used`, the file when neither knows. */
  function stateOf(x, counts) {
    const { row, v } = look(counts, x.counts, "count");
    const used = row && row.used !== undefined ? row.used : v === null ? null : v > 0;
    if (used === true) return "used";
    return x.state === "planned" || used !== false ? (x.state || "used") : "idle";
  }

  // ---- places: the grid in pixels, `em` the page's font size
  function layout(map, W, H, em) {
    const rows = Math.max(1, ...map.nodes.map((n) => n.at[1] + 1)), cols = Math.max(1, ...map.nodes.map((n) => n.at[0] + (n.span || 1)));
    const wide = (a, n) => Array.from({ length: n }, (_, i) => (isNum(list(a)[i]) && a[i] > 0 ? a[i] : 1));
    const axis = (weights, size, gap, edge) => {
      const unit = (size - 2 * edge - gap * (weights.length - 1)) / weights.reduce((a, b) => a + b, 0);
      let at = edge;
      return weights.map((w) => { const r = { a: at, b: at + w * unit }; at = r.b + gap; return r; });
    };
    const gx = clamp(W * 0.125, 6.8 * em, 14 * em), gy = clamp(H * 0.075, 3.4 * em, 9 * em), edge = 1.3 * em;
    const X = axis(wide(map.columns, cols), W, gx, edge), Y = axis(wide(map.rows, rows), H, gy, edge);
    const boxes = {};
    for (const n of map.nodes) {
      const [c, r] = n.at;
      boxes[n.id] = { x: X[c].a, y: Y[r].a, w: X[c + (n.span || 1) - 1].b - X[c].a, h: Y[r].b - Y[r].a };
    }
    return { W, H, em, X, Y, gx, gy, edge, cols, rows, boxes };
  }
  /** The middle and the room of coarse line i of an axis: odd = a column (row) of nodes, even = the lane between two. */
  function track(axis, i, edge, size) {
    if (i % 2) { const c = axis[(i - 1) / 2]; return { mid: (c.a + c.b) / 2, room: c.b - c.a }; }
    const a = i === 0 ? 0 : axis[i / 2 - 1].b, b = i === 2 * axis.length ? size : axis[i / 2].a;
    return { mid: (a + b) / 2, room: b - a };
  }

  const DIRS = [[1, 0], [0, 1], [-1, 0], [0, -1]];
  /** The cheapest way through the coarse grid for each connection: short, few corners, off the lines already there, never
      through a node. -> per connection its coarse cells, or null when no way is left. */
  function ways(map, cols, rows) {
    const NX = 2 * cols + 1, NY = 2 * rows + 1, block = {}, used = {};
    for (const n of map.nodes) for (let k = 0; k < 2 * (n.span || 1) - 1; k++) block[(2 * n.at[0] + 1 + k) + "," + (2 * n.at[1] + 1)] = n.id;
    const cells = (id) => Object.keys(block).filter((k) => block[k] === id).map((k) => k.split(",").map(Number));
    const dist = (c) => { const a = cells(c.from), b = cells(c.to); return Math.min(...a.map((p) => Math.min(...b.map((q) => Math.abs(p[0] - q[0]) + Math.abs(p[1] - q[1]))))); };
    const order = map.connections.map((c, i) => [dist(c), i]).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const out = map.connections.map(() => null);
    for (const [, i] of order) {
      const { from, to } = map.connections[i];
      const open = [], best = {}, push = (cost, x, y, d, prev) => {
        const k = x + "," + y + "," + d;
        if (best[k] !== undefined && best[k] <= cost) return;
        best[k] = cost;
        open.push({ cost, x, y, d, prev });
      };
      for (const [x, y] of cells(from)) push(0, x, y, -1, null);
      let end = null;
      while (open.length) {
        let m = 0;
        for (let k = 1; k < open.length; k++) if (open[k].cost < open[m].cost) m = k;
        const p = open.splice(m, 1)[0];
        if (block[p.x + "," + p.y] === to) { end = p; break; }
        DIRS.forEach(([dx, dy], d) => {
          const x = p.x + dx, y = p.y + dy, b = block[x + "," + y];
          if (x < 0 || y < 0 || x >= NX || y >= NY || (b && b !== to) || (p.d >= 0 && Math.abs(p.d - d) === 2)) return;
          const there = used[x + "," + y] || [0, 0], edge = x === 0 || y === 0 || x === NX - 1 || y === NY - 1;
          push(p.cost + 1 + (p.d >= 0 && p.d !== d ? 2 : 0) + (edge ? 2 : 0) + (b ? 0 : 1.2 * there[d % 2] + 2.5 * there[1 - d % 2]), x, y, d, p);
        });
      }
      if (!end) continue;
      const path = [];
      for (let p = end; p; p = p.prev) path.unshift([p.x, p.y]);
      for (let k = 1; k < path.length - 1; k++) {
        const u = used[path[k].join(",")] = used[path[k].join(",")] || [0, 0];
        if (path[k - 1][0] !== path[k][0] || path[k + 1][0] !== path[k][0]) u[0]++;
        if (path[k - 1][1] !== path[k][1] || path[k + 1][1] !== path[k][1]) u[1]++;
      }
      out[i] = path;
    }
    return out;
  }
  /** Each connection's corners in pixels. Lines that share a lane are put side by side. */
  function route(map, L) {
    const paths = ways(map, L.cols, L.rows), all = [], tracks = {};
    paths.forEach((path, i) => {
      if (!path) return;
      const segs = [];
      for (let k = 1; k < path.length; k++) {
        const v = path[k][0] === path[k - 1][0], last = segs[segs.length - 1];
        if (last && last.v === v) last.to = path[k]; else segs.push({ v, from: path[k - 1], to: path[k], i });
      }
      segs.forEach((s, k) => {
        const ax = s.v ? 1 : 0, dir = Math.sign(s.to[ax] - s.from[ax]);
        const a = s.from[ax] + (k === 0 ? 0.6 * dir : 0), b = s.to[ax] - (k === segs.length - 1 ? 0.6 * dir : 0);
        s.lo = Math.min(a, b); s.hi = Math.max(a, b);
        s.pref = (k > 0 ? Math.sign(segs[k - 1].from[1 - ax] - s.from[1 - ax]) : 0) + (k < segs.length - 1 ? Math.sign(segs[k + 1].to[1 - ax] - s.to[1 - ax]) : 0);
        const key = (s.v ? "v" : "h") + s.from[1 - ax];
        (tracks[key] = tracks[key] || []).push(s);
      });
      all[i] = segs;
    });
    for (const key of Object.keys(tracks)) {
      const t = track(key[0] === "v" ? L.X : L.Y, Number(key.slice(1)), L.edge, key[0] === "v" ? L.W : L.H);
      const rest = tracks[key].slice();
      while (rest.length) {                        // a cluster: the lines that lie side by side somewhere
        const group = [rest.shift()];
        for (let k = 0; k < rest.length; k++) if (group.some((g) => g.lo <= rest[k].hi && rest[k].lo <= g.hi)) { group.push(rest.splice(k, 1)[0]); k = -1; }
        group.sort((a, b) => a.pref - b.pref || a.i - b.i);
        let n = 0;
        group.forEach((s, k) => {
          const taken = group.slice(0, k).filter((g) => g.lo <= s.hi && s.lo <= g.hi).map((g) => g.lane);
          s.lane = taken.length ? Math.max(...taken) + 1 : 0;
          n = Math.max(n, s.lane + 1);
        });
        const step = Math.min(2.6 * L.em, t.room / (n + 1));
        for (const s of group) s.at = t.mid + (s.lane - (n - 1) / 2) * step;
      }
    }
    return map.connections.map((c, i) => {
      const segs = all[i];
      if (!segs) return null;
      const a = L.boxes[c.from], b = L.boxes[c.to], first = segs[0], last = segs[segs.length - 1], pts = [];
      const side = (s, box, out) => {              // where a line touches a node: the side it leaves or enters by
        const ax = s.v ? 1 : 0, forward = s.to[ax] > s.from[ax], far = out ? forward : !forward;
        return s.v ? [s.at, far ? box.y + box.h : box.y] : [far ? box.x + box.w : box.x, s.at];
      };
      pts.push(side(first, a, true));
      for (let k = 1; k < segs.length; k++) pts.push(segs[k].v ? [segs[k].at, segs[k - 1].at] : [segs[k - 1].at, segs[k].at]);
      pts.push(side(last, b, false));
      return pts;
    });
  }
  const segments = (pts) => pts.slice(1).map((p, i) => ({ a: pts[i], b: p, v: Math.abs(pts[i][0] - p[0]) < 0.01, len: Math.abs(pts[i][0] - p[0]) + Math.abs(pts[i][1] - p[1]) }));
  const cut = (a, b) => Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)) * Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
  /** A place for each label (sizes[i] = {w, h} or null) beside its own line: off the nodes, the other labels and lines. */
  function place(L, routes, sizes) {
    const lines = [], done = [], gap = 0.45 * L.em, out = routes.map(() => null);
    routes.forEach((pts, i) => pts && segments(pts).forEach((s) => lines.push({ i, x: Math.min(s.a[0], s.b[0]) - 3, y: Math.min(s.a[1], s.b[1]) - 3, w: Math.abs(s.a[0] - s.b[0]) + 6, h: Math.abs(s.a[1] - s.b[1]) + 6 })));
    const nodes = Object.keys(L.boxes).map((k) => L.boxes[k]);
    const len = (i) => Math.max(...segments(routes[i]).map((s) => s.len));
    const order = routes.map((_, i) => i).filter((i) => routes[i] && sizes[i]).sort((a, b) => len(a) - len(b) || a - b);
    for (const i of order) {
      const { w, h } = sizes[i], segs = segments(routes[i]), longest = len(i);
      let best = null;
      for (const s of segs) for (const t of [0.5, 0.35, 0.65, 0.2, 0.8]) for (const side of [-1, 1]) {
        const x = s.a[0] + (s.b[0] - s.a[0]) * t, y = s.a[1] + (s.b[1] - s.a[1]) * t;
        const box = s.v ? { x: side < 0 ? x - gap - w : x + gap, y: y - h / 2, w, h } : { x: x - w / 2, y: side < 0 ? y - gap - h : y + gap, w, h };
        let cost = Math.abs(t - 0.5) * 4 + (longest - s.len) / longest * 5;
        for (const n of nodes) if (cut(box, n)) cost += 60 + cut(box, n) / 40;
        for (const n of done) if (cut(box, n)) cost += 80 + cut(box, n) / 20;
        for (const n of lines) if (cut(box, n)) cost += 40;
        cost += 100 * (Math.max(0, -box.x) + Math.max(0, -box.y) + Math.max(0, box.x + w - L.W) + Math.max(0, box.y + h - L.H));
        if (!best || cost < best.cost - 1e-6) best = { cost, box, align: s.v ? (side < 0 ? "right" : "left") : "center" };
      }
      out[i] = { x: best.box.x, y: best.box.y, align: best.align };
      done.push(best.box);
    }
    return out;
  }
  /** SVG path with round corners, and the arrow's head at its end. */
  function pathOf(pts, r) {
    let d = "M" + pts[0].map((v) => v.toFixed(1)).join(" ");
    for (let i = 1; i < pts.length - 1; i++) {
      const p = pts[i], to = (q) => { const l = Math.hypot(q[0] - p[0], q[1] - p[1]) || 1, k = Math.min(r, l / 2) / l; return [(p[0] + (q[0] - p[0]) * k).toFixed(1), (p[1] + (q[1] - p[1]) * k).toFixed(1)].join(" "); };
      d += "L" + to(pts[i - 1]) + "Q" + p.map((v) => v.toFixed(1)).join(" ") + " " + to(pts[i + 1]);
    }
    return d + "L" + pts[pts.length - 1].map((v) => v.toFixed(1)).join(" ");
  }
  function headOf(pts, s) {
    const [x, y] = pts[pts.length - 1], q = pts[pts.length - 2], l = Math.hypot(x - q[0], y - q[1]) || 1, ux = (x - q[0]) / l, uy = (y - q[1]) / l;
    const p = (a, b) => (x - ux * a - uy * b).toFixed(1) + " " + (y - uy * a + ux * b).toFixed(1);
    return "M" + p(0, 0) + "L" + p(s, s * 0.6) + "L" + p(s, -s * 0.6) + "Z";
  }

  // ---- the page
  function create(env) {
    const document = env.document, hold = REDRAW.holdOf(env);
    const S = { host: null, root: null, els: {}, view: "", range: "today", plan: "", sel: "orchestrator", doc: null, text: "", err: "", timer: null, ctl: null, gen: 0, watch: null, size: "", list: false };

    function el(tag, cls, text) {
      const e = document.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function svg(tag, attrs) {
      const e = document.createElementNS(SVG, tag);
      for (const k of Object.keys(attrs)) e.setAttribute(k, String(attrs[k]));
      return e;
    }
    const nodes = () => list(obj(obj(S.doc).map).nodes);
    const links = () => list(obj(obj(S.doc).map).connections);
    const views = () => list(obj(obj(S.doc).map).views);
    const nameOf = (id) => { const n = nodes().find((x) => x.id === id); return n ? n.name : id; };
    const at = (t) => { const d = new Date(t * 1000), two = (n) => (n < 10 ? "0" : "") + n; return d.getDate() + " " + ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getMonth()] + ", " + two(d.getHours()) + ":" + two(d.getMinutes()); };

    function segmented(label, items, now, pick) {
      const g = el("div", "map-seg");
      g.setAttribute("role", "group");
      g.setAttribute("aria-label", label);
      for (const [id, text] of items) {
        const b = el("button", null, text);
        b.setAttribute("type", "button");
        b.setAttribute("data-k", label + ":" + id);
        b.setAttribute("aria-pressed", String(id === now));
        b.addEventListener("click", () => pick(id));
        g.append(b);
      }
      return g;
    }
    /** The heading. Its controls stay the same elements while they offer the same: a poll must not close an open list. */
    function head() {
      const E = S.els, c = obj(obj(S.doc).counts);
      let sub = "Who hands what to whom.";
      if (isNum(c.since)) {
        const a = at(c.since), b = at(Math.min(c.until, env.now()));
        sub += " Real numbers of " + a + " to " + (a.split(",")[0] === b.split(",")[0] ? b.split(", ")[1] : b) + ".";
      }
      if (!E.tools) {
        const text = el("div", "map-text");
        E.sub = el("p", "map-sub");
        E.tools = el("div", "map-tools");
        E.plan = el("select", "map-plan");
        E.plan.setAttribute("aria-label", "Plan");
        E.plan.setAttribute("data-k", "plan");
        E.plan.addEventListener("change", () => { S.plan = E.plan.value; load(); });
        text.append(el("h1", null, "Map"), E.sub);
        E.head.replaceChildren(text, E.tools);
      }
      if (E.sub.textContent !== sub) E.sub.textContent = sub;
      const key = JSON.stringify([views(), S.view, S.range]);
      if (key !== E.toolsKey) {
        E.toolsKey = key;
        E.tools.replaceChildren(
          segmented("What the map shows", views(), S.view, (id) => { S.view = id; draw(); }),
          segmented("Time range", RANGES, S.range, (id) => { S.range = id; draw(); load(); }),
          ...(S.range === "plan" ? [E.plan] : []));
      }
      const plans = list(obj(S.doc).plans), offer = plans.length ? plans : [{ id: "", title: "no plan yet" }], had = JSON.stringify(offer);
      if (had !== E.planKey) {
        E.planKey = had;
        E.plan.replaceChildren(...offer.map((p) => { const o = el("option", null, p.title); o.setAttribute("value", p.id); return o; }));
        E.plan.value = "";
      }
      const now = S.plan || obj(S.doc).plan || offer[0].id;
      if (E.plan.value !== now) E.plan.value = now;
      E.err.textContent = S.err;
      E.err.hidden = !S.err;
    }
    function slowest() {
      const c = obj(obj(S.doc).counts), i = links().findIndex((x) => c.slowest && x.counts === "link." + c.slowest);
      return i;
    }
    function slowText(i) {
      const l = links()[i], c = S.doc.counts;
      return "Slowest wait in this range: " + (l.slow ? say(l.slow, c, l.counts) : "from " + nameOf(l.from) + " to " + nameOf(l.to) + ", " + say("{median}, the longest {longest}", c, l.counts)) + ".";
    }
    const lineTexts = (l) => phrases(obj(l.shows)[S.view], S.doc.counts, l.counts);

    function nodeButton(n) {
      const c = S.doc.counts, st = stateOf(n, c), b = el("button", "map-node is-" + st + (n.id === S.sel ? " on" : ""));
      b.setAttribute("type", "button");
      b.setAttribute("data-k", "node:" + n.id);
      b.setAttribute("aria-pressed", String(n.id === S.sel));
      b.append(el("b", null, n.name));
      const first = obj(views()[0])[0], texts = list(obj(n.shows)[S.view]).length ? obj(n.shows)[S.view] : obj(n.shows)[first], own = phrases(texts, c, n.counts);
      if (!own.length) own.push(...phrases(obj(n.shows)[first], c, n.counts));      // no time or price yet: what it handed over
      const word = st === "idle" ? "not used" : st === "planned" ? "planned" : "";
      const face = el("span", "map-face"), says = !word ? own : n.counts ? [word] : [word + ": " + own.join(", ")];
      says.forEach((x, i) => { if (i) face.append(" "); face.append(el("span", null, x + (i < says.length - 1 ? "," : ""))); });
      b.append(face);
      if (list(n.parts).length) {
        const box = el("span", "map-parts");
        for (const p of n.parts) {
          const ps = stateOf(p, c), t = list(obj(n.part_shows)[S.view])[0];
          const chip = el("span", "map-part is-" + ps);
          chip.title = (p.long || p.name) + ": " + (ps === "idle" ? "not used in this range" : phrases([t], c, p.counts).join("") || NONE);
          chip.append(el("i", null, p.name), " ", el("span", null, ps === "idle" ? "0" : tight(t, c, p.counts)));
          box.append(chip);
        }
        b.append(box);
      }
      b.addEventListener("click", () => { S.sel = n.id; draw(); });
      return b;
    }

    function drawing(box) {
      const map = S.doc.map, em = parseFloat(env.styleOf(S.root).fontSize) || 15, W = box.clientWidth, H = Math.max(box.clientHeight, 46 * em);
      const L = layout(map, W, H, em), routes = route(map, L), slow = slowest(), labels = [];
      const lines = svg("svg", { class: "map-lines", width: W, height: H, viewBox: "0 0 " + W + " " + H });
      const all = [lines];
      map.connections.forEach((l, i) => {
        if (!routes[i]) return;
        const texts = lineTexts(l), st = stateOf(l, S.doc.counts);
        const g = svg("g", { class: "map-line is-" + st + (i === slow ? " slow" : ""), role: "img", "aria-label": "From " + nameOf(l.from) + " to " + nameOf(l.to) + (texts.length ? ": " + texts.join(", ") : "") + (i === slow ? ". The slowest connection" : "") });
        g.append(svg("path", { class: "map-way", d: pathOf(routes[i], 0.6 * em) }), svg("path", { class: "map-head", d: headOf(routes[i], 0.72 * em) }));
        lines.append(g);
        if (!texts.length && i !== slow) return;
        const segs = segments(routes[i]), main = segs.reduce((a, b) => (b.len > a.len ? b : a));
        const t = el("div", "map-label is-" + st + (i === slow ? " slow" : ""));
        t.setAttribute("aria-hidden", "true");
        if (i === slow) t.append(el("b", null, "slowest" + (S.view === "time" ? say(": {median}", S.doc.counts, l.counts) : "")));
        const body = i === slow && S.view === "time" ? [say("longest {longest}", S.doc.counts, l.counts)] : texts;
        for (const x of body) t.append(el("span", null, x));
        const beside = L.X.some((c) => main.a[0] > c.a && main.a[0] < c.b) || main.len > 12 * em ? 11 * em : L.gx / 2 - 0.7 * em;
        t.style.maxWidth = Math.round(main.v ? beside : Math.max(L.gx - 0.6 * em, main.len - 1.4 * em)) + "px";
        labels[i] = t;
        all.push(t);
      });
      for (const n of map.nodes) {
        const b = nodeButton(n), r = L.boxes[n.id];
        Object.assign(b.style, { left: r.x + "px", top: r.y + "px", width: r.w + "px", height: r.h + "px" });
        all.push(b);
      }
      box.replaceChildren(...all);
      const sizes = map.connections.map((_, i) => (labels[i] ? { w: labels[i].offsetWidth, h: labels[i].offsetHeight } : null));
      place(L, routes, sizes).forEach((p, i) => { if (p) Object.assign(labels[i].style, { left: p.x + "px", top: p.y + "px", textAlign: p.align }); });
    }
    /** On a narrow screen: the same parts as a list, each with what it hands on; the details open under the chosen one. */
    function listing(box) {
      const ul = el("ul", "map-list"), slow = slowest();
      for (const n of nodes()) {
        const li = el("li");
        li.append(nodeButton(n));
        const out = links().map((l, i) => [l, i]).filter(([l]) => l.from === n.id);
        if (out.length) {
          const to = el("ul", "map-to");
          for (const [l, i] of out) {
            const t = lineTexts(l), row = el("li", "is-" + stateOf(l, S.doc.counts) + (i === slow ? " slow" : ""));
            row.append(el("span", null, "to " + nameOf(l.to)), el("span", null, (i === slow ? "slowest: " : "") + (t.join(", ") || (i === slow ? say("{median}", S.doc.counts, l.counts) : "–"))));
            to.append(row);
          }
          li.append(to);
        }
        if (n.id === S.sel) li.append(S.els.side);
        ul.append(li);
      }
      box.replaceChildren(ul);
    }
    function details() {
      const n = nodes().find((x) => x.id === S.sel) || nodes()[0], s = S.els.side;
      if (!n) { s.replaceChildren(); return; }
      const c = S.doc.counts, st = stateOf(n, c), kids = [el("h2", null, n.name)];
      if (st !== "used") kids.push(el("p", "map-state is-" + st, st === "idle" ? "Built, not used in this range" : "Planned"));
      kids.push(el("p", "map-job", n.job));
      if (list(n.numbers).length) {
        const g = el("div", "map-nums");
        for (const [v, k] of n.numbers) {
          const x = look(c, n.counts, str(v).replace(/[{}]/g, "")), d = el("div"), text = x.v !== null ? amount(x) : empty(x) ? "–" : NONE;
          d.append(el("b", text === NONE ? "map-none" : null, text), el("span", null, str(k).replace(/\(([^()|]*)\|([^()|]*)\)/g, (_, one, many) => (x.v === 1 ? one : many)) + (x.v !== null && short(x) ? ", at least" : "")));
          g.append(d);
        }
        kids.push(g);
      }
      const part = (title, text, cls) => { if (!text) return; const d = el("div", cls); d.append(el("h3", null, title), el("p", null, text)); kids.push(d); };
      part("May", n.may);
      part("May not", n.may_not);
      part("Runs on", n.runs_on);
      const d = el("div", "map-files");
      d.append(el("h3", null, "Change it here"));
      for (const f of list(n.files)) {
        const code = el("code");
        str(f).split("/").forEach((x, i, all) => { code.append(x + (i < all.length - 1 ? "/" : "")); if (i < all.length - 1) code.append(el("wbr")); });
        d.append(code);
      }
      for (const f of list(n.elsewhere)) d.append(el("p", null, f));
      kids.push(d);
      part("What to improve next", advice(n, c), "map-next");
      s.replaceChildren(...kids);
    }
    function legend() {
      const l = S.els.legend, slow = slowest(), kids = [["used", "used"], ["idle", "built, not used in this range"], ["planned", "planned"]].map(([k, t]) => { const x = el("span", "map-key is-" + k); x.append(el("i"), el("span", null, t)); return x; });
      if (slow >= 0) { const x = el("span", "map-key slow"); x.append(el("i"), el("span", null, slowText(slow))); kids.unshift(x); }
      l.replaceChildren(...kids);
    }

    function draw() {
      if (!S.root || hold(S.root, draw)) return;
      const focus = document.activeElement && document.activeElement.getAttribute ? document.activeElement.getAttribute("data-k") : null;
      if (S.doc && !views().some((v) => v[0] === S.view)) S.view = views().length ? views()[0][0] : "";
      head();
      if (S.doc) {
        const em = parseFloat(env.styleOf(S.root).fontSize) || 15, w = S.root.clientWidth / em, top = S.sideTop;
        S.list = w < LIST_EM;
        S.root.className = "map" + (S.list ? " map-narrow" : w < SIDE_EM ? " map-below" : "");
        if (!S.list && S.els.side.parentNode !== S.els.main) S.els.main.append(S.els.side);
        details();
        legend();
        if (S.list) listing(S.els.canvas); else drawing(S.els.canvas);
        if (top !== S.sel) { S.els.side.scrollTop = 0; S.sideTop = S.sel; }
        S.size = S.root.clientWidth + "x" + S.els.canvas.clientHeight;
      }
      if (focus) { const e = Array.from(S.root.querySelectorAll("button,select")).find((x) => x.getAttribute("data-k") === focus); if (e) e.focus({ preventScroll: true }); }
    }

    function later() {
      if (S.timer !== null) env.clearTimeout(S.timer);
      S.timer = S.root ? env.setTimeout(() => { S.timer = null; if (document.visibilityState === "hidden") later(); else load(); }, POLL_MS) : null;
    }
    async function load() {
      const gen = ++S.gen, q = "?range=" + S.range + (S.range === "plan" && S.plan ? "&plan=" + encodeURIComponent(S.plan) : "");
      if (S.ctl) S.ctl.abort();
      const ctl = S.ctl = new env.AbortController();
      let text = "", err = "";
      try {
        const r = await env.fetch("/api/map.json" + q, { signal: ctl.signal, cache: "no-store" });
        text = await r.text();
        if (!r.ok) {
          let why = "";
          try { why = str(JSON.parse(text).error); } catch (e) { /* no JSON: the status is all there is */ }
          err = S.range === "plan" && r.status === 404 ? "There is no plan to show." : "The numbers could not be read (" + (why || r.status) + "). Trying again.";
        }
      } catch (e) { err = "The board does not answer. Trying again."; }
      if (gen !== S.gen || !S.root) return;
      S.ctl = null;
      let doc = null;
      if (!err && text !== S.text) {
        try { doc = JSON.parse(text); } catch (e) { doc = null; }
        if (!doc || !Array.isArray(obj(doc.map).nodes) || !Array.isArray(doc.map.connections) || !doc.counts) { err = "The numbers could not be read. Trying again."; doc = null; }
      }
      if (doc) { S.doc = doc; S.text = text; }
      if (doc || err !== S.err) { S.err = err; draw(); }
      later();
    }
    function onSize() {
      if (S.root && S.doc && S.root.clientWidth + "x" + S.els.canvas.clientHeight !== S.size) draw();
    }
    function onShow() { if (S.root && document.visibilityState !== "hidden") load(); }

    function mount(host) {
      if (S.root) unmount();
      S.host = host;
      S.root = el("div", "map");
      const E = S.els = { head: el("div", "map-top"), err: el("p", "map-err"), main: el("div", "map-main"), board: el("div", "map-board"), canvas: el("div", "map-canvas"), legend: el("div", "map-legend"), side: el("section", "map-side") };
      E.err.setAttribute("role", "status");
      E.err.hidden = true;
      E.side.setAttribute("aria-label", "Selected part");
      E.side.setAttribute("tabindex", "0");
      E.canvas.append(el("p", "map-wait", "Loading the map…"));
      E.board.append(E.canvas, E.legend);
      E.main.append(E.board, E.side);
      S.root.append(E.head, E.err, E.main);
      host.replaceChildren(S.root);
      S.size = "";
      S.sideTop = "";
      S.text = "";
      if (env.ResizeObserver) { S.watch = new env.ResizeObserver(onSize); S.watch.observe(S.root); S.watch.observe(E.canvas); }
      document.addEventListener("visibilitychange", onShow);
      draw();
      return load();
    }
    function unmount() {
      if (!S.root) return;
      document.removeEventListener("visibilitychange", onShow);
      if (S.watch) S.watch.disconnect();
      if (S.ctl) S.ctl.abort();
      if (S.timer !== null) env.clearTimeout(S.timer);
      if (S.root.parentNode) S.root.parentNode.removeChild(S.root);
      S.watch = S.ctl = S.timer = S.root = S.host = null;
      S.gen++;
    }
    return { mount, unmount };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { create, POLL_MS, duration, big, say, phrases, advice, stateOf, look, tight, layout, ways, route, place, segments, cut };
    return;
  }
  window.MapPage = create({ document, now: () => Date.now() / 1000, fetch: window.ccbTransport.request, AbortController: window.AbortController,
    ResizeObserver: window.ResizeObserver, styleOf: (e) => window.getComputedStyle(e),
    setTimeout: (f, ms) => window.setTimeout(f, ms), clearTimeout: (t) => window.clearTimeout(t) });
})();
