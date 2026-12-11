# -*- coding: utf-8 -*-
"""The Eureka tab's server half (G-13 design "Eureka tab"): `GET /api/term/eurekas[?repo=K]` rows (shared, owners, a
waiting owner with its reason; every repo without `repo`), its auth (like /api/term/panes), no side effect, and the
WebSocket accepting a live `e:<owner>` Eureka only while the Terminal endpoints keep refusing `e:` pids. A board
server on a thread, temp home; "live" Eurekas are pane dirs with role.json + state.json (no host, never claude)."""
import json
import os
import types
import unittest
from unittest import mock

from term_helpers import ServerBase

from ccbridge import bootinfo, eureka_ids, eureka_pane, termsess, webterm, webterm_eurekas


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
                                       "created": "2026-12-11T10:01:00+0100"}])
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


if __name__ == "__main__":
    unittest.main()
