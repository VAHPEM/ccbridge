# -*- coding: utf-8 -*-
"""The Eureka tab's server half (G-13 design "Eureka tab"): `GET /api/term/eurekas[?repo=K]` rows (shared, owners, a
waiting owner with its reason; every repo without `repo`), its auth (like /api/term/panes), no side effect, and the
WebSocket accepting a live `e:<owner>` Eureka only while the Terminal endpoints keep refusing `e:` pids. A board
server on a thread, temp home; "live" Eurekas are pane dirs with role.json + state.json (no host, never claude).
Its page half (ccbridge/web/eureka_tab.js, `EurekaTabUI`): the tab and route, cards, collapse, Restart, the poll; node
with the Terminal tab's fake DOM / server / WebSocket / xterm (tests/fixtures/webterm/harness.js), the board's loader
for the tab injected here and /api/term/eurekas + /api/term/eureka answered by a fake of their own."""
import json
import os
import re
import time
import types
import unittest
from unittest import mock

from term_helpers import ServerBase

from ccbridge import bootinfo, eureka_ids, eureka_pane, tasks, termsess, webterm, webterm_eurekas
from test_web_board import NODE
from test_web_terminal import run_node


class EurekaTab(ServerBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(bootinfo, "memory_ok", lambda cfg: (True, "swap free 9000 MB, memory free 40%"))
        p.start()
        self.addCleanup(p.stop)
        self.real = os.path.realpath(self.repo)
        self.n = 0

    def live(self, owner, repo=None, key=None, state="exited", turn=None):
        """A listed Eureka pane dir of `owner` (None = shared) under (key, repo): role.json + state.json."""
        pid, real = eureka_ids.of_owner(owner), os.path.realpath(repo or self.repo)
        d = termsess.pane_path(key or self.key, pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "role.json").write_text(json.dumps(dict({"role": "eureka", "repo": real}, **eureka_ids.owner_field(pid))))
        (d / "state.json").write_text(json.dumps({"state": state, "exit_code": 0, "started": 1_700_000_100}))
        if turn:
            (d / "activity.json").write_text(json.dumps({"state": "idle", "turn": turn}))
        return pid

    def write_req(self, owner, state="submitted", repo=None, question="q" * 80):
        """An open (or closed) REQ of `owner` in `repo`, written straight into the fake home's tree."""
        self.n += 1
        rid = f"REQ-{self.n}"
        d = self.home / "eureka" / "reqs" / rid
        d.mkdir(parents=True)
        doc = {"id": rid, "kind": "experiment", "repo": str(repo or self.repo), "question": question, "state": state,
               "created": f"2026-12-11T10:0{self.n}:00+0100", "created_ts": 1_700_000_000 + self.n}
        if owner is not None:
            doc["owner"] = owner
        (d / "req.json").write_text(json.dumps(doc))
        return rid

    def get(self, query="", **headers):
        st, _, b = self.req("/api/term/eurekas" + query, headers=self.auth(**headers))
        return st, json.loads(b) if b else None

    # ------------------------------------------------------------------ rows
    def sleep_req(self, owner, until_ts, state="working"):
        rid = self.write_req(owner, state)
        f = self.home / "eureka" / "reqs" / rid / "req.json"
        d = json.loads(f.read_text())
        d["sleep"] = {"at": "x", "ts": time.time() - 60, "until": "x", "until_ts": until_ts, "why": "ci", "handoff": "handoffs/1.md",
                      "by": "req sleep", "seen": [], "seen_ts": None, "woke": None, "resumed": None}
        f.write_text(json.dumps(d))
        return rid

    def test_asleep_label_row_field_only_when_every_open_req_sleeps(self):
        self.sleep_req("app:a", time.time() + 3600)
        self.sleep_req("app:b", time.time() + 3600)
        self.write_req("app:b", "working")                           # one awake REQ: a plain wait
        self.sleep_req("app:c", time.time() + 3600)
        self.sleep_req("app:d", time.time() - 5)                     # awake again by time, file unchanged
        self.write_req("app:e")                                      # never slept
        sched = types.SimpleNamespace(why=lambda cfg, rp, owner: "limit 6/6")
        with mock.patch.object(webterm_eurekas, "eureka_sched", sched):
            st, doc = self.get(f"?repo={self.key}")
        rows = {r["owner"]: r for r in doc["eurekas"]}
        self.assertEqual({o: r["asleep"] for o, r in rows.items() if o != None},
                         {"app:a": True, "app:b": False, "app:c": True, "app:d": False, "app:e": False})
        self.assertTrue(all(r["state"] == "waiting" for r in rows.values()))
        self.assertIn("asleep since", rows["app:a"]["waiting"])
        self.assertEqual(rows["app:d"]["waiting"], "limit 6/6")

    def fake_task(self, rid, status, tid="T-1"):
        """A task dir listed by the REQ's req.json `tasks` (the only place `req_live` looks); its status: `want`."""
        from ccbridge import config
        d = config.tasks_dir() / tid
        d.mkdir(parents=True, exist_ok=True)
        (d / "task.json").write_text(json.dumps({"id": tid, "req": rid, "want": status, "repo": self.real}))
        f = self.home / "eureka" / "reqs" / rid / "req.json"
        if f.exists():
            doc = json.loads(f.read_text())
            doc["tasks"] = sorted(set(doc.get("tasks") or []) | {tid})
            f.write_text(json.dumps(doc))
        return tid

    def patch_status(self):
        p = mock.patch.object(tasks.Task, "status", lambda t: t.data["want"])
        p.start()
        self.addCleanup(p.stop)

    def test_live_work_marks_all_four_the_mixed_owner_and_a_job_that_ends(self):
        a = self.sleep_req("app:a", time.time() + 3600)                  # its worker runs
        b = self.sleep_req("app:b", time.time() + 3600)                  # only a queued job
        self.sleep_req("app:c", time.time() + 3600)                      # nothing runs
        self.write_req("app:d")                                          # never slept: waits for its pane
        e1 = self.sleep_req("app:e", time.time() + 3600)                 # mixed: one runs, one awake
        self.write_req("app:e", "working")
        self.sleep_req("app:f", time.time() + 3600)                      # mixed: asleep + awake -> waiting
        self.write_req("app:f", "working")
        self.patch_status()
        ts = [self.fake_task(a, "running", "t-a"), self.fake_task(b, "queued", "t-b"),
              self.fake_task(e1, "running", "t-e"), self.fake_task("REQ-99", "running", "t-x")]
        sched = types.SimpleNamespace(why=lambda cfg, rp, owner: "limit 6/6")
        with mock.patch.object(webterm_eurekas, "eureka_sched", sched):
            st, doc = self.get(f"?repo={self.key}")
            self.fake_task(a, "done", "t-a")                             # a's job ends between two polls
            st2, doc2 = self.get(f"?repo={self.key}")
        rows = {r["owner"]: r for r in doc["eurekas"]}
        self.assertEqual({o: r["mark"] for o, r in rows.items()},
                         {"app:a": "working", "app:b": "queued", "app:c": "asleep", "app:d": "waiting",
                          "app:e": "working", "app:f": "waiting"})
        self.assertEqual(rows["app:a"]["running"], [f"{a} · t-a"])
        self.assertEqual(rows["app:b"]["running"], [f"{b} · t-b"])        # a queued card names what is queued
        self.assertEqual(rows["app:c"]["running"], [])
        self.assertTrue(all(r["state"] == "waiting" for r in rows.values()))       # the state code reads stays
        self.assertEqual({r["owner"]: r["mark"] for r in doc2["eurekas"]}["app:a"], "asleep")
        self.assertNotEqual(doc["v"], doc2["v"])

    def test_live_work_queued_row_names_the_task(self):
        rid = self.sleep_req("app:a", time.time() + 3600)
        self.patch_status()
        self.fake_task(rid, "queued", "t-q")
        sched = types.SimpleNamespace(why=lambda cfg, rp, owner: None)
        with mock.patch.object(webterm_eurekas, "eureka_sched", sched):
            st, doc = self.get(f"?repo={self.key}")
        self.assertEqual((doc["eurekas"][0]["mark"], doc["eurekas"][0]["running"]), ("queued", [f"{rid} · t-q"]))

    def test_live_work_could_not_look_is_never_asleep(self):
        rid = self.sleep_req("app:a", time.time() + 3600)
        self.fake_task(rid, "running", "t-1")
        sched = types.SimpleNamespace(why=lambda cfg, rp, owner: None)
        with mock.patch.object(webterm_eurekas, "eureka_sched", sched), mock.patch.object(
                tasks.Task, "status", side_effect=OSError("no")):
            st, doc = self.get(f"?repo={self.key}")
        self.assertEqual([r["mark"] for r in doc["eurekas"]], ["waiting"])

    def test_rows_shared_two_owners_and_a_waiting_owner_with_reason(self):
        self.live(None, turn=1_700_000_500)
        self.live("repo/p2")
        self.live("app:bob")
        r1 = self.write_req(None, "working", question="shared question")
        r2 = self.write_req("repo/p2")
        r3 = self.write_req("repo/p2", "input_required")
        r4 = self.write_req("app:carol")
        self.write_req("app:bob", "completed")                       # closed: not listed
        seen = []

        def why(cfg, rp, owner):
            seen.append((rp, owner))
            return "limit 6/6" if owner == "app:carol" else None
        sched = types.SimpleNamespace(why=why)
        with mock.patch.object(webterm_eurekas, "eureka_sched", sched):
            st, doc = self.get(f"?repo={self.key}")
        self.assertEqual(st, 200, doc)
        self.assertEqual((doc["repo"], doc["max"]), (self.key, 6))
        self.assertEqual(doc["memory"], {"ok": True, "why": "swap free 9000 MB, memory free 40%"})
        self.assertRegex(doc["v"], r"^[0-9a-f]{16}$")
        rows = {r["pid"]: r for r in doc["eurekas"]}
        self.assertEqual(list(rows), [7, "e:app:bob", "e:repo/p2", "e:app:carol"])
        sh = rows[7]
        self.assertEqual((sh["owner"], sh["label"], sh["state"], sh["waiting"], sh["current"], sh["turn"]),
                         (None, "shared", "exited", None, r1, 1_700_000_500))
        self.assertEqual(sh["launched"], 1_700_000_100)
        self.assertEqual(sh["reqs"], [{"id": r1, "state": "working", "question": "shared question",
                                       "title": "shared question", "created": "2026-12-11T10:01:00+0100", "plan": None, "asleep_until": None}])
        p2 = rows["e:repo/p2"]
        self.assertEqual((p2["owner"], p2["label"], p2["current"]), ("repo/p2", "pane 2", r3))
        self.assertEqual([q["id"] for q in p2["reqs"]], [r2, r3])            # oldest first
        self.assertEqual(len(p2["reqs"][0]["question"]), 60)
        self.assertEqual((rows["e:app:bob"]["label"], rows["e:app:bob"]["reqs"]), ("app: bob", []))
        w = rows["e:app:carol"]
        self.assertEqual((w["state"], w["waiting"], w["label"], w["launched"], w["turn"], w["current"]),
                         ("waiting", "limit 6/6", "app: carol", None, None, None))
        self.assertEqual([q["id"] for q in w["reqs"]], [r4])
        self.assertIn((self.real, "app:carol"), seen)
        self.assertEqual(self.get(f"?repo={self.key}")[1]["v"] != doc["v"], True)   # reason gone: rows changed

    def test_waiting_without_scheduler_is_null_and_shared_waits_too(self):
        self.write_req(None)
        with mock.patch.object(webterm_eurekas, "eureka_sched", None):
            st, doc = self.get(f"?repo={self.key}")
        self.assertEqual(st, 200)
        self.assertEqual([(r["pid"], r["state"], r["waiting"]) for r in doc["eurekas"]], [(7, "waiting", None)])

    def test_no_repo_lists_every_repo_and_an_app_eureka_outside_the_terminal_list(self):
        other = self.tmp / "other"
        other.mkdir()
        okey = webterm.repo_key(os.path.realpath(other))
        self.live(None)
        self.live("app:ve-chat", repo=other, key=okey)
        self.write_req("app:zed", repo=other)
        st, doc = self.get()
        self.assertEqual(st, 200, doc)
        self.assertIsNone(doc["repo"])
        got = [(r["repo"], r["pid"], r["state"]) for r in doc["eurekas"]]
        self.assertEqual(got, [(self.key, 7, "exited"), (okey, "e:app:ve-chat", "exited"),
                               (okey, "e:app:zed", "waiting")])
        self.assertEqual(self.get("?repo=nope")[0], 404)

    # ------------------------------------------------------------------ auth and read-only
    def test_get_auth_refusals(self):
        path = f"/api/term/eurekas?repo={self.key}"
        st, _, _ = self.req(path, headers={"X-CCB-Token": self.token, "Origin": self.origin})
        self.assertEqual(st, 401)                                            # no cookie
        self.assertEqual(self.get(f"?repo={self.key}", Origin="http://evil.example")[0], 403)
        self.assertEqual(self.get(f"?repo={self.key}", **{"Sec-Fetch-Site": "cross-site"})[0], 403)
        st, _, _ = self.req(path, headers={"Origin": self.origin, "Cookie": self.cookie})
        self.assertEqual(st, 403)                                            # no token
        self.assertEqual(self.get(f"?repo={self.key}", **{"X-CCB-Token": "0" * 64})[0], 403)
        for host in ("evil.example", f"rebind.example:{self.port}"):
            self.assertEqual(self.req(path, host=host, headers=self.auth())[0], 403, host)
        self.assertEqual(self.req(path, "POST", headers=self.auth(), body={})[0], 405)
        self.assertEqual(self.get(f"?repo={self.key}")[0], 200)

    def test_get_has_no_side_effect(self):
        self.write_req("app:carol")
        self.write_req(None)
        boom = mock.Mock(side_effect=AssertionError("a GET opened / closed a pane"))
        bootinfo.clock_shift()      # Linux: the first `ps` of a boot records its btime in boot.json, whoever asks
        before = sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))
        with mock.patch.object(eureka_pane, "server_open", boom), \
                mock.patch.object(eureka_pane, "server_close", boom), \
                mock.patch.object(eureka_pane, "server_restart", boom), \
                mock.patch.object(termsess, "start", boom), mock.patch.object(termsess, "pane_dir", boom):
            self.assertEqual(self.get(f"?repo={self.key}")[0], 200)
            self.assertEqual(self.get()[0], 200)
        after = sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))
        self.assertEqual([p for p in after if p not in before], [])         # no dir, no file (pane or REQ)
        self.assertFalse(termsess.pane_path(self.key, "e:app:carol").exists())
        boom.assert_not_called()

    # ------------------------------------------------------------------ WebSocket and the Terminal endpoints
    def test_ws_accepts_a_live_owner_eureka_only(self):
        pid = self.live("app:bob")
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane={pid}")
        self.assertEqual(ws.status, 101)
        ws.close_sock()
        other = self.tmp / "other"
        other.mkdir()
        self.live("app:dan", repo=other, key=webterm.repo_key(os.path.realpath(other)))
        for bad in ("e:app:zed", "e:BAD", "e:app:dan", "e:", "e:app:bob/../x"):   # not live / invalid / other repo
            ws = self.ws(f"/api/term/ws?repo={self.key}&pane={bad}")
            self.assertEqual(ws.status, 400, bad)
            ws.close_sock()
        self.assertFalse(termsess.pane_path(self.key, "e:app:zed").exists())

    def test_terminal_endpoints_still_refuse_owner_pids(self):
        pid = self.live("app:bob")
        self.assertIsNone(webterm.pane_of(pid))
        for path in ("start", "stop", "close", "prefs"):
            st, doc = self.post(f"/api/term/{path}", {"repo": self.key, "pane": pid, "model": None, "effort": None})
            self.assertEqual(st, 400, (path, doc))
        st, _, b = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 200)
        self.assertFalse([p for p in json.loads(b)["panes"] if isinstance(p.get("pane"), str)], b)


# ---------------------------------------------------------------------------------------------- the page (node)
EJS = """
  const E = require(%s);
  if (!B.createApp.eureka) {                      // the board's loader for the tab (index.html's boot gives it)
    const made = B.createApp;
    B.createApp = (env) => made(Object.assign({}, env, {loadEureka: async () => E}));
    B.createApp.eureka = true;
  }
  const row = (o) => Object.assign({repo: "mast", pid: 7, owner: null, label: "shared", state: "running", waiting: null,
    launched: 1765447200, turn: null, reqs: [], current: null}, o);
  const q = (id, state, question, created) => ({id, state, question: question || "q " + id, created: created || "2026-12-11T10:00:00+0100"});
  const ROWS = {
    shared: row({reqs: [q("REQ-1", "working", "is B faster than A?")], current: "REQ-1", turn: 1765447500}),
    p2: row({pid: "e:mast/p2", owner: "mast/p2", label: "pane 2", reqs: [q("REQ-2", "submitted"), q("REQ-3", "input_required")], current: "REQ-3"}),
    bob: row({pid: "e:app:bob", owner: "app:bob", label: "app: bob", state: "exited"}),
    carol: row({pid: "e:app:carol", owner: "app:carol", label: "app: carol", state: "waiting", waiting: "memory low: swap free 900 MB < 2048 MB",
      launched: null, reqs: [q("REQ-4", "submitted")]}),
  };
  /** The Terminal harness's board, plus /api/term/eurekas (t.eu.rows, version t.eu.v) and the restart POST. */
  async function boot(rows, opts) {
    const t = await H.boot(Object.assign({hash: "#/plans"}, opts || {}));
    t.eu = {rows, v: "0000000000000001", memory: {ok: true, why: "swap free 9000 MB"}};
    const inner = t.ts.handle;
    t.ts.handle = async (p, o) => {
      const u = new URL("http://x" + p);
      if (u.pathname !== "/api/term/eurekas" && u.pathname !== "/api/term/eureka") return inner(p, o);
      const method = (o && o.method) || "GET", headers = (o && o.headers) || {}, body = o && o.body ? JSON.parse(o.body) : null;
      t.ts.log.push({method, path: p, token: headers["X-CCB-Token"] || null, body});
      const answer = (status, b) => ({status, headers: {get: () => null}, text: async () => JSON.stringify(b)});
      if (!t.ts.cookie) return answer(401, {error: "locked"});
      if (headers["X-CCB-Token"] !== t.ts.token) return answer(403, {error: "bad token"});
      if (u.pathname === "/api/term/eurekas") {
        const key = u.searchParams.get("repo");
        return answer(200, {repo: key, max: 6, memory: t.eu.memory, v: t.eu.v,
          eurekas: t.eu.rows.filter((r) => !key || r.repo === key)});
      }
      const r = t.eu.rows.find((x) => x.repo === body.repo && x.owner === (body.owner === undefined ? null : body.owner));
      if (method !== "POST" || body.op !== "restart" || !r) return answer(409, {error: "not open"});
      if (t.eu.fail) return answer(409, {error: t.eu.fail});
      return answer(200, {pane: r.pid, state: "running"});
    };
    t.ecards = () => t.page().byClass("ecard");
    t.ecard = (label) => t.ecards().find((c) => txt(c.byClass("tt")[0]) === label);
    t.gets = () => t.ts.log.filter((l) => l.path.startsWith("/api/term/eurekas")).length;
    t.posts = () => t.ts.log.filter((l) => l.method === "POST").map((l) => [l.path, l.body, l.token]);
    t.socks = (pid) => t.WS.live().filter((w) => w.url.endsWith("pane=" + encodeURIComponent(String(pid))));
    t.tabs = () => t.$("nav").childNodes.map((a) => [txt(a), a.getAttribute("href"), a.className, a.getAttribute("aria-current")]);
    return t;
  }
""" % json.dumps(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ccbridge", "web", "eureka_tab.js"))


class EurekaTabStatic(unittest.TestCase):
    def test_sinks_none_in_eureka_tab_js(self):
        from test_web_board import code_only, read
        js = code_only(read("eureka_tab.js"))
        for pat in [r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\s*\.\s*write", r"\beval\s*\(",
                    r"\bnew\s+Function\b", r"\bsetInterval\b", r"\.style\s*[.=\[]", r"\bimport\s*\(", r"\bon[a-z]+\s*=\s*",
                    r"\bhttps?://", r"\b(alert|confirm|prompt)\s*\(", r"\bfetch\s*\(", r"\blocalStorage\b", r"\bdocument\.cookie\b"]:
            self.assertIsNone(re.search(pat, js), "forbidden in eureka_tab.js: " + pat)
        for arg in re.findall(r"setAttribute\(\s*([^,]+),", js):
            self.assertRegex(arg.strip(), r'^"(data-k|aria-label|value|title)"$')
        self.assertEqual(sorted(set(re.findall(r'api\("(GET|POST)", "([^"?]+)', js))),
                         [("GET", "/api/term/eurekas"), ("GET", "/api/term/repos")])   # the restart POST: term_conn's


@unittest.skipIf(NODE is None, "node not installed")
class EurekaTabUI(unittest.TestCase):
    def test_eureka_tab_next_to_terminal_route_and_badge(self):
        out = run_node(EJS + """
          const t = await boot([ROWS.shared, ROWS.p2, ROWS.bob, ROWS.carol]);
          const home = t.tabs();
          await t.go("#/eureka");
          const on = t.tabs();
          await t.go("#/eureka/mast");
          const picked = [t.tabs()[3], t.page().byClass("esel")[0].value];
          await t.go("#/r/ccbridge");
          const back = t.tabs()[3];
          const routes = ["#/eureka", "#/eureka/mast", "#/eureka/a/b"].map((h) => { const r = B.parseRoute(h); return [r.view, r.eureka, B.routeHash(r)]; });
          return {home, on, picked, back, routes, gets: t.gets()};
        """)
        self.assertEqual(out["home"], [["Home", "#/", "rl", None], ["Plans2", "#/plans", "rl on", "page"], ["Terminal", "#/terminal", "rl", None],
                                ["Eureka", "#/eureka", "rl", None], ["Map", "#/map", "rl", None], ["Machine", "#/machine", "rl", None]])
        self.assertEqual(out["on"][3], ["Eureka3", "#/eureka", "rl on", "page"])      # 3 live: carol waits for her open
        self.assertEqual(out["on"][0][2:], ["rl", None])
        self.assertEqual(out["picked"], [["Eureka3", "#/eureka/mast", "rl on", "page"], "mast"])
        self.assertEqual(out["back"], ["Eureka3", "#/eureka/mast", "rl", None])       # the tab keeps the last repo
        self.assertEqual(out["routes"], [["eureka", None, "#/eureka"], ["eureka", "mast", "#/eureka/mast"], ["home", None, "#/"]])

    def test_asleep_label_card_says_asleep_only_by_the_flag(self):
        out = run_node(EJS + """
          const a = row({pid: "e:app:a", owner: "app:a", label: "app: a", state: "waiting", launched: null,
            waiting: "REQ-4 asleep since x, wakes on ci", asleep: true, reqs: [q("REQ-4", "working")]});
          const b = row({pid: "e:app:b", owner: "app:b", label: "app: b", state: "waiting", launched: null,
            waiting: "asleep since looks like it but no flag", reqs: [q("REQ-5", "working")]});
          const t = await boot([a, b, ROWS.carol]);
          await t.go("#/eureka/mast");
          return t.ecards().map((c) => c.byClass("ewait").map(txt));
        """)
        self.assertEqual(out, [["asleep: REQ-4 asleep since x, wakes on ci"],
                               ["waiting: asleep since looks like it but no flag"],
                               ["waiting: memory low: swap free 900 MB < 2048 MB"]])

    def test_live_work_page_marks_counts_and_lines(self):
        out = run_node(EJS + """
          const w = row({pid: "e:app:w", owner: "app:w", label: "app: w", state: "waiting", launched: null, mark: "working",
            running: ["REQ-57 · T2"], waiting: "REQ-57 asleep since x", asleep: true, reqs: [q("REQ-57", "working")]});
          const u = row({pid: "e:app:u", owner: "app:u", label: "app: u", state: "waiting", launched: null, mark: "asleep",
            waiting: "REQ-30 asleep since y", asleep: true, reqs: [q("REQ-30", "working")]});
          const bad = row({pid: "e:app:x", owner: "app:x", label: "app: x", state: "waiting", launched: null, mark: "bogus",
            waiting: "slot", reqs: [q("REQ-5", "working")]});
          const t = await boot([w, u, bad, ROWS.shared]);
          await t.go("#/eureka/mast");
          return {head: txt(t.page().byClass("elive")[0]), chips: t.ecards().map((c) => txt(c.byClass("echip")[0])),
            dots: t.ecards().map((c) => c.byClass("tdot")[0].className), waits: t.ecards().map((c) => c.byClass("ewait").map(txt))};
        """)
        self.assertEqual(out["head"], "1/6 live · 1 working · 1 asleep · memory ok")
        self.assertEqual(out["chips"], ["working", "asleep", "waiting", "running"])
        self.assertEqual(out["dots"], ["tdot s-working", "tdot s-asleep", "tdot s-waiting", "tdot s-running"])
        self.assertEqual(out["waits"][0], ["working: REQ-57 · T2 (Eureka asleep, wakes when it ends)"])
        self.assertEqual(out["waits"][1], ["asleep: REQ-30 asleep since y"])
        self.assertEqual(out["waits"][2], ["waiting: slot"])

    def test_cards_show_owner_reqs_state_and_wait_reason(self):
        out = run_node(EJS + """
          const t = await boot([ROWS.shared, ROWS.p2, ROWS.bob, ROWS.carol]);
          await t.go("#/eureka/mast");
          const card = (c) => ({title: txt(c.byClass("tt")[0]), chip: txt(c.byClass("echip")[0]),
            wait: c.byClass("ewait").map(txt), cur: txt(c.byClass("ecur")[0]), queue: c.byClass("equeue").map((o) => o.childNodes.map(txt)),
            when: c.byClass("ewhen").map(txt), restart: t.btn(c, "Restart").disabled,
            toggle: c.byClass("etoggle")[0].className, buttons: c.findAll((e) => e.tagName === "BUTTON" && !/\\btk/.test(e.className)).map(txt)});
          return {head: txt(t.page().byClass("elive")[0]), cards: t.ecards().map(card), ws: t.WS.all.length};
        """)
        self.assertEqual(out["head"], "3/6 live · memory ok")
        c = {x["title"]: x for x in out["cards"]}
        self.assertEqual(list(c), ["shared", "pane 2", "app: bob", "app: carol"])
        self.assertEqual([x["chip"] for x in out["cards"]], ["running", "running", "exited", "waiting"])
        self.assertEqual(c["app: carol"]["wait"], ["waiting: memory low: swap free 900 MB < 2048 MB"])
        self.assertEqual([c[k]["wait"] for k in ("shared", "pane 2", "app: bob")], [[], [], []])
        self.assertEqual(c["shared"]["cur"], "Current: REQ-1 · working · is B faster than A?")
        self.assertEqual(c["shared"]["when"], ["launched 2025-12-11 10:00 · last turn 2025-12-11 10:05"])
        self.assertEqual(c["pane 2"]["cur"], "Current: REQ-3 · input_required · q REQ-3")
        self.assertEqual(c["pane 2"]["queue"], [["REQ-2 · submitted · q REQ-2"]])
        self.assertEqual(c["app: carol"]["queue"], [["REQ-4 · submitted · q REQ-4"]])
        self.assertEqual(c["app: carol"]["when"], [])
        self.assertEqual([c[k]["restart"] for k in c], [False, False, False, True])   # never while waiting
        self.assertIn("hidden", c["app: carol"]["toggle"])                           # no pane yet: no terminal
        self.assertEqual(c["shared"]["buttons"], ["Restart", "Show terminal"])       # no Start / Stop / close / model
        self.assertEqual(out["ws"], 0)                                               # 4 cards: all collapsed

    def test_owner_with_space_or_accent_kept(self):
        # the server's owner rule (eureka_ids.OWNER_RE) allows any repo name without "/", "#" or control characters
        out = run_node(EJS + """
          const sp = row({pid: "e:My App/p1", owner: "My App/p1", label: "My App <b>pane 1</b>"});
          const vi = row({pid: "e:d\u1ef1-\u00e1n/p2", owner: "d\u1ef1-\u00e1n/p2", label: "d\u1ef1-\u00e1n pane 2"});
          const bad = [row({pid: "e:a#b/p1", owner: "a#b/p1", label: "hash"}), row({pid: "e:x/p7", owner: "x/p7", label: "p7"}),
            row({pid: "e: lead/p1", owner: " lead/p1", label: "lead space"})];
          const t = await boot([ROWS.shared, sp, vi].concat(bad));
          await t.go("#/eureka/mast");
          const c = t.ecard("My App <b>pane 1</b>");
          return {head: txt(t.page().byClass("elive")[0]), titles: t.ecards().map((c) => txt(c.byClass("tt")[0])),
            tags: c.byClass("tt")[0].findAll((e) => e.tagName === "B").length};
        """)
        self.assertEqual(out["titles"], ["shared", "My App <b>pane 1</b>", "d\u1ef1-\u00e1n pane 2"])
        self.assertEqual(out["tags"], 0)                                             # rendered as text
        self.assertEqual(out["head"], "3/6 live · memory ok")

    def test_collapse_over_two_cards_one_socket_per_expanded_card(self):
        out = run_node(EJS + """
          const r = {};
          const t = await boot([ROWS.shared, ROWS.p2]);
          await t.go("#/eureka"); await t.openAll();
          r.two = [t.socks(7).length, t.socks("e:mast/p2").length, t.page().byClass("tbody").map((b) => b.className)];
          t.eu.rows = [ROWS.shared, ROWS.p2, ROWS.bob]; t.eu.v = "0000000000000002";
          await t.timers.fire(); await t.openAll();
          r.three = [t.WS.live().length, t.page().byClass("tbody").map((b) => b.className)];
          t.btn(t.ecard("app: bob"), "Show terminal").click(); await t.settle(); await t.openAll();
          r.shown = [t.WS.live().map((w) => w.url.split("pane=")[1]), txt(t.ecard("app: bob").byClass("etoggle")[0])];
          const bob = t.WS.live()[0];
          t.btn(t.ecard("app: bob"), "Hide terminal").click(); await t.settle();
          r.hidden = [bob.closedByClient, t.WS.live().length];
          t.btn(t.ecard("shared"), "Show terminal").click(); await t.settle(); await t.openAll();
          const live = t.WS.live().slice();
          await t.go("#/terminal");
          r.left = [live.length, live.every((w) => w.closedByClient), t.page().byClass("ecard").length];
          return r;
        """)
        self.assertEqual(out["two"], [1, 1, ["tbody", "tbody"]])                   # 2 cards: both open, one socket each
        self.assertEqual(out["three"], [0, ["tbody hidden"] * 3])                   # a third: collapsed, sockets closed
        self.assertEqual(out["shown"], [["e%3Aapp%3Abob"], "Hide terminal"])        # the exited one's last screen
        self.assertEqual(out["hidden"], [True, 0])
        self.assertEqual(out["left"], [1, True, 0])                                  # leaving the tab closes it

    def test_restart_sends_one_post_with_token_and_a_new_socket(self):
        out = run_node(EJS + """
          const r = {};
          const t = await boot([ROWS.shared, ROWS.p2]);
          await t.go("#/eureka"); await t.openAll();
          const ask = () => (t.dialog() ? txt(t.dialog().findAll((e) => e.tagName === "P")[0]) : null);
          t.btn(t.ecard("pane 2"), "Restart").click(); await t.settle();
          r.q = ask();
          await t.answerDialog(false);
          r.cancel = t.posts().length;
          const old = t.socks("e:mast/p2")[0];
          t.btn(t.ecard("pane 2"), "Restart").click(); t.btn(t.ecard("pane 2"), "Restart").click(); await t.settle();
          await t.answerDialog(true); await t.openAll();
          r.posts = t.posts();
          r.sock = [old.closedByClient, t.socks("e:mast/p2").length, t.socks(7).length];
          t.btn(t.ecard("shared"), "Restart").click(); await t.settle(); await t.answerDialog(true);
          r.shared = t.posts().slice(1);
          t.eu.fail = "the checkout holds task t-1's wiring";
          t.btn(t.ecard("shared"), "Restart").click(); await t.settle(); await t.answerDialog(true);
          r.refused = txt(t.ecard("shared").byClass("tmsg")[0]);
          r.alerts = [typeof t.win.alert, t.confirms.length];
          return r;
        """)
        self.assertEqual(out["q"], "Restart pane 2 now? ccbridge sees: working on REQ-3 (input_required). The restart cuts "
                                   "that off; the conversation continues.")
        self.assertEqual(out["cancel"], 0)
        self.assertEqual(out["posts"], [["/api/term/eureka", {"repo": "mast", "op": "restart", "owner": "mast/p2"},
                                         "ab" * 32]])
        self.assertEqual(out["sock"], [True, 1, 1])
        self.assertEqual(out["shared"], [["/api/term/eureka", {"repo": "mast", "op": "restart"}, "ab" * 32]])
        self.assertEqual(out["refused"], "Restart failed: the checkout holds task t-1's wiring")
        self.assertEqual(out["alerts"], ["undefined", 0])                            # in-page question, no JS dialog

    def test_restart_exited_eureka_and_never_while_waiting(self):
        out = run_node(EJS + """
          const t = await boot([ROWS.bob, ROWS.carol]);
          await t.go("#/eureka"); await t.openAll();
          t.btn(t.ecard("app: carol"), "Restart").click(); await t.settle();
          const waiting = [!!t.dialog(), t.posts().length];
          t.btn(t.ecard("app: bob"), "Restart").click(); await t.settle();
          const said = txt(t.dialog().findAll((e) => e.tagName === "P")[0]);
          await t.answerDialog(true); await t.openAll();
          return {waiting, q: said, posts: t.posts().map((x) => x[1]), state: txt(t.ecard("app: bob").byClass("echip")[0]),
                  live: t.socks("e:app:bob").length};
        """)
        self.assertEqual(out["waiting"], [False, 0])
        self.assertEqual(out["q"], "Restart app: bob now? It has exited: it starts again with the same conversation.")
        self.assertEqual(out["posts"], [{"repo": "mast", "op": "restart", "owner": "app:bob"}])
        self.assertEqual((out["state"], out["live"]), ("running", 1))

    def test_poll_every_3s_stops_when_hidden_and_on_leave(self):
        out = run_node(EJS + """
          const r = {};
          const t = await boot([ROWS.shared]);
          await t.go("#/eureka");
          r.first = [t.gets(), t.timers.delays().includes(3000)];
          await t.timers.fire();
          r.again = t.gets();
          t.doc.hidden = true; t.doc.dispatch("visibilitychange"); await t.settle();
          r.hiddenTimer = t.timers.delays().includes(3000);
          await t.timers.fire(); await t.timers.fire();
          r.hidden = t.gets();
          t.doc.hidden = false; t.doc.dispatch("visibilitychange"); await t.settle();
          r.back = t.gets();
          await t.go("#/logs");
          const n = t.gets();
          await t.timers.fire(); await t.timers.fire();
          r.left = [t.gets() - n, t.timers.delays().includes(3000)];
          return r;
        """)
        self.assertEqual(out["first"], [1, True])
        self.assertEqual(out["again"], 2)
        self.assertFalse(out["hiddenTimer"])
        self.assertEqual(out["hidden"], 2)                                           # nothing read while hidden
        self.assertEqual(out["back"], 3)
        self.assertEqual(out["left"], [0, False])

    def test_no_rerender_when_v_unchanged(self):
        out = run_node(EJS + """
          const t = await boot([ROWS.shared, ROWS.p2]);
          await t.go("#/eureka"); await t.openAll();
          const info = t.ecard("pane 2").byClass("einfo")[0].childNodes.slice();
          const m0 = t.doc.mutations;
          t.eu.rows = [ROWS.shared, Object.assign({}, ROWS.p2, {current: "REQ-2"})];   // changed rows, same version
          await t.timers.fire();
          const same = [t.doc.mutations === m0, t.ecard("pane 2").byClass("einfo")[0].childNodes.every((n, i) => n === info[i]),
                        txt(t.ecard("pane 2").byClass("ecur")[0])];
          t.eu.v = "00000000000000ff";
          await t.timers.fire();
          return {same, after: txt(t.ecard("pane 2").byClass("ecur")[0]), gets: t.gets()};
        """)
        self.assertEqual(out["same"], [True, True, "Current: REQ-3 · input_required · q REQ-3"])
        self.assertEqual(out["after"], "Current: REQ-2 · submitted · q REQ-2")
        self.assertEqual(out["gets"], 3)

    def test_no_runs_json_read_and_terminal_tab_has_no_eureka_card(self):
        out = run_node(EJS + """
          const t = await boot([ROWS.shared, ROWS.p2], {panes: {mast: [null, {state: "running"}, null, null, null, null, null, {state: "running"}]}});
          await t.go("#/logs"); const logs = t.app.shownNow().length;
          await t.go("#/eureka"); const eur = t.app.shownNow().length;
          await t.go("#/terminal/mast"); await t.openAll(); await t.timers.fire();
          return {logs, eur, term: [t.page().byClass("teureka").length, t.page().byClass("ecard").length,
                  t.WS.all.filter((w) => /pane=(7|e%3A)/.test(w.url) && w.readyState !== 3).length]};
        """)
        self.assertEqual(out["logs"], out["eur"])                                   # the same early return as the Log tab
        self.assertEqual(out["term"], [0, 0, 0])


if __name__ == "__main__":
    unittest.main()
