# -*- coding: utf-8 -*-
"""The Map is data: ccbridge/web/map.json. Every file, count and part it names exists, every line finds a way that crosses
no node, and a part added to the file alone is drawn (`problems` is the check, also run on broken copies here)."""
import copy
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from test_web_board import NODE, ROOT, WEB, read, run_node

from ccbridge import mapfacts, tasks

MAP_JS = os.path.join(WEB, "map.js")
NAME = re.compile(r"\{([^{}]*)\}")
STATES = ("used", "idle", "planned")


def load():
    return json.loads(read("map.json"))


def problems(m):
    """What is wrong with a map, as sentences; [] when nothing is."""
    out, places = [], {}
    views, ids = [v[0] for v in m["views"]], [n["id"] for n in m["nodes"]]

    def names(where, texts, base):
        for t in texts:
            for name in NAME.findall(t):
                full = name if "." in name else f"{base}.{name}"
                if full not in mapfacts.NAMES:
                    out.append(f"{where}: no count {full}")

    def base_of(where, x):
        b = x.get("counts")
        if b is not None and b + ".count" not in mapfacts.NAMES:
            out.append(f"{where}: no counts {b}")
        return b

    def shows(where, s, base):
        for v, texts in s.items():
            if v not in views:
                out.append(f"{where}: no view {v}")
            names(where, texts, base)

    for n in m["nodes"]:
        w, base = n["id"], base_of(n["id"], n)
        if ids.count(w) > 1:
            out.append(f"{w}: twice")
        if n["state"] not in STATES:
            out.append(f"{w}: no state {n['state']}")
        for k in ("name", "job", "may", "may_not", "runs_on"):
            if not n.get(k):
                out.append(f"{w}: no {k}")
        for c in range(n["at"][0], n["at"][0] + n.get("span", 1)):
            if places.setdefault((c, n["at"][1]), w) != w:
                out.append(f"{w}: on the place of {places[(c, n['at'][1])]}")
        for f in n["files"]:
            if f.startswith("/") or ".." in f or not os.path.exists(os.path.join(ROOT, f)):
                out.append(f"{w}: no file {f}")
        shows(w, n["shows"], base)
        names(w, [v for v, _ in n["numbers"]], base)
        for p in n.get("parts", ()):
            shows(f"{w}/{p['name']}", n["part_shows"], base_of(f"{w}/{p['name']}", p))
        names(w, [x["say"] for x in n["next"]], base)
        for x in n["next"]:
            if "when" in x and (x["when"][0] not in mapfacts.NAMES or x["when"][1] not in "<>"):
                out.append(f"{w}: no condition {x['when']}")
        if not n["next"] or "when" in n["next"][-1]:
            out.append(f"{w}: next has no last line without a when")
    for c in m["connections"]:
        w = f"{c['from']} -> {c['to']}"
        for end in (c["from"], c["to"]):
            if end not in ids:
                out.append(f"{w}: no part {end}")
        if not c.get("counts") and c.get("state") != "planned":     # nothing counts a planned line yet
            out.append(f"{w}: names no count")
        if c.get("state", "used") not in STATES:
            out.append(f"{w}: no state {c['state']}")
        base = base_of(w, c)
        shows(w, c["shows"], base)
        names(w, [c.get("slow", "")], base)
    return out


GEOMETRY = """
const M = require(%s), map = %s;
const sizes = [[940, 700, 15], [1780, 1250, 17], [2700, 1900, 23], [860, 660, 15]];
return sizes.map(([W, H, em]) => {
  const L = M.layout(map, W, H, em), routes = M.route(map, L), hit = [], same = [], all = [];
  routes.forEach((pts, i) => {
    const c = map.connections[i], name = c.from + " -> " + c.to;
    if (!pts) { hit.push(name + ": no way"); return; }
    M.segments(pts).forEach((s) => {
      if (Math.abs(s.a[0] - s.b[0]) > 0.01 && Math.abs(s.a[1] - s.b[1]) > 0.01) hit.push(name + ": slanted");
      const box = { x: Math.min(s.a[0], s.b[0]) - 0.5, y: Math.min(s.a[1], s.b[1]) - 0.5, w: Math.abs(s.a[0] - s.b[0]) + 1, h: Math.abs(s.a[1] - s.b[1]) + 1 };
      for (const id of Object.keys(L.boxes)) {
        const n = L.boxes[id], inner = { x: n.x + 1, y: n.y + 1, w: n.w - 2, h: n.h - 2 };
        if (M.cut(box, inner) > 0) hit.push(name + ": crosses " + id);
      }
      if (box.x < 0 || box.y < 0 || box.x + box.w > W || box.y + box.h > H) hit.push(name + ": outside");
      for (const o of all) if (o.i !== i && o.v === s.v && M.cut(o.box, box) > 3) same.push(name + " on " + o.name);
      all.push({ i, name, v: s.v, box });
    });
    const at = (p, b) => p[0] >= b.x - 0.1 && p[0] <= b.x + b.w + 0.1 && p[1] >= b.y - 0.1 && p[1] <= b.y + b.h + 0.1;
    if (!at(pts[0], L.boxes[c.from]) || !at(pts[pts.length - 1], L.boxes[c.to])) hit.push(name + ": does not touch its ends");
  });
  return hit.concat(same);
});
"""


def geometry(m):
    return run_node(GEOMETRY % (json.dumps(MAP_JS), json.dumps(m)))


ADDRESS = "http://127.0.0.1:47318"                   # no default port: found in the page's document only if it leaked
SETTINGS = (({}, False, False), ({"store": "on"}, True, False), ({"traces_otlp_url": ADDRESS}, False, True),
            ({"store": "off", "traces_otlp_url": ""}, False, False), ({"store": "on", "traces_otlp_url": ADDRESS}, True, True))


def served(cfg):
    """-> (the bytes of GET /api/map.json in a home whose config.json is `cfg`). It has no server: the counts come from its files, whatever `cfg` says
    (from the tables: test_store_pages_same_rows)."""
    with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"CCBRIDGE_HOME": d}), mock.patch.object(tasks, "on", return_value=False):
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        status, out = mapfacts.body("range=today", root=d)
    assert status == 200, out
    return out


class MapData(unittest.TestCase):
    def test_web_map_data_names_only_what_exists(self):
        self.assertEqual(problems(load()), [])

    def test_web_map_data_has_the_factorys_parts(self):
        m = load()
        self.assertLessEqual({              # more may come: a new part is no edit here
            "ve", "orchestrator", "eureka", "decider", "builder", "gate", "reviewer", "merge_queue", "github", "mast",
            "lab", "postgresql", "langfuse"}, {n["id"] for n in m["nodes"]})
        self.assertEqual([p["name"] for n in m["nodes"] if n["id"] == "builder" for p in n["parts"]],
                         ["30B", "Sonnet", "Opus", "Fable"])
        counted = [c for c in m["connections"] if c.get("counts")]
        self.assertEqual({c["counts"] for c in counted}, {f"link.{x[0]}" for x in mapfacts.LINKS})
        for c in counted:                             # the line drawn is the hand-over counted
            link = next(x for x in mapfacts.LINKS if f"link.{x[0]}" == c["counts"])
            self.assertEqual((c["from"], c["to"]), link[1:3])

    def test_web_map_data_map_built_nodes_are_used_as_the_settings_say(self):
        for cfg, store, traces in SETTINGS:
            doc = json.loads(served(cfg))
            nodes = {n["id"]: n for n in doc["map"]["nodes"]}
            for nid, on in (("postgresql", store), ("langfuse", traces)):
                self.assertEqual((nodes[nid]["state"], nodes[nid].get("counts")), ("idle", f"role.{nid}"), nid)
                row = doc["counts"]["roles"][nid]
                self.assertIs(row["used"], on, (nid, cfg))
                self.assertIsNone(row["count"], nid)          # nothing is counted there: only used or not

    def test_web_map_data_map_built_no_address_reaches_the_page(self):
        out = served({"store": "on", "traces_otlp_url": ADDRESS, "traces_page_url": "http://127.0.0.1:47319/project/p1"})
        roles = json.loads(out)["counts"]["roles"]    # the settings were read, so there was something to leak
        self.assertEqual([roles[i]["used"] for i in ("postgresql", "langfuse")], [True, True])
        for bad in (b"47318", b"47319", b"127.0.0.1"):
            self.assertNotIn(bad, out)

    def test_web_map_data_wrong_names_are_found(self):
        def broken(change):
            m = load()
            change(m, {n["id"]: n for n in m["nodes"]})
            return problems(m)
        cases = {
            "gate: no file ccbridge/gone.py": lambda m, n: n["gate"]["files"].append("ccbridge/gone.py"),
            "gate: no file /etc/passwd": lambda m, n: n["gate"]["files"].append("/etc/passwd"),
            "gate: no count role.gate.speed": lambda m, n: n["gate"]["shows"].update(time=["{speed}"]),
            "gate: no counts role.gates": lambda m, n: n["gate"].update(counts="role.gates"),
            "gate: no state busy": lambda m, n: n["gate"].update(state="busy"),
            "gate: twice": lambda m, n: m["nodes"].append(copy.deepcopy(n["gate"])),
            "gate: on the place of builder": lambda m, n: n["gate"].update(at=[2, 1]),
            "langfuse: no count role.lang.count": lambda m, n: n["langfuse"]["next"].insert(0, {"say": "{role.lang.count}"}),
            "ve -> orchestrator: no counts link.chat": lambda m, n: m["connections"][0].update(counts="link.chat"),
            "ve -> nobody: no part nobody": lambda m, n: m["connections"][0].update(to="nobody"),
            "ve -> orchestrator: names no count": lambda m, n: m["connections"][0].pop("counts"),
        }
        for want, change in cases.items():
            self.assertTrue(any(want in p for p in broken(change)), want)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_web_map_data_lines_cross_no_part(self):
        self.assertEqual(geometry(load()), [[], [], [], []])

    @unittest.skipUnless(NODE, "node is not installed")
    def test_web_map_data_a_part_is_added_in_the_file_alone(self):
        m = load()
        new = dict(copy.deepcopy(m["nodes"][0]), id="researcher", name="Researcher", at=[0, 0], state="planned", shows={}, numbers=[], next=[{"say": "Build it."}])
        del new["counts"]
        m["nodes"].append(new)
        for a, b in (("orchestrator", "researcher"), ("researcher", "orchestrator"), ("researcher", "eureka"), ("lab", "researcher")):
            m["connections"].append({"from": a, "to": b, "state": "planned", "shows": {"handovers": ["a source"]}})
        self.assertEqual(problems(m), [])
        self.assertEqual(geometry(m), [[], [], [], []])
        from test_web_map_page import page
        got = page("""await P.mount(host);
return [host.byClass("map-node").map((b) => b.childNodes[0].textContent), host.byClass("map-line").length, host.byClass("map-label").map((b) => b.textContent)];""", m)
        self.assertEqual(got[2].count("a source"), 4)
        self.assertIn("Researcher", got[0])
        self.assertEqual(got[1], len(m["connections"]))


if __name__ == "__main__":
    unittest.main()
