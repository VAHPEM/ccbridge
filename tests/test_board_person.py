# -*- coding: utf-8 -*-
"""Every request has a person, and what the board keeps between requests holds nobody else's answer (docs/design/APP-ONLY.md, "People",
"Kept answers")."""
import ast
import json
import re
import threading
import traceback
import unittest
from pathlib import Path
from unittest import mock

from two_people import TwoPeople

from ccbridge import (boardfacts, boardpeople, names, orch_ident, overview_feed, store_tasks, webapi, webdelta, webeureka, webpeople,
                      webplans, webwriter)

ROOT = Path(__file__).resolve().parent.parent
KEYED = ("webapi._last", "webapi._runs", "webdelta._known", "webwriter._writers", "boardfacts._docs", "webplans._docs",
         "webpeople._open", "webpeople._plan_views", "boardpeople._asked", "names._cache", "orch_ident._state")
WATCHED = re.compile(r"(web|usage_|board|map|names$|eureka_names|orch_ident|req_plan|repoid$|term(poll|idle|wait|repos)|machine_live)")


class Asked(TwoPeople):
    def setUp(self):
        super().setUp()
        self.plan("p-ve", "ve:repo/p1", "of ve")
        self.plan("p-ana", "ana:repo/p1", "of ana")

    def test_person_nothing_asks_the_process_who_it_is(self):
        """A request that would fall back on `orch_ident.person()` answers 500 here, or what it asked shows."""
        asked = []

        def nobody():
            asked.append("".join(traceback.format_stack(limit=8)))
            raise AssertionError("asked the serving process who it is")
        webeureka._texts.clear()
        with mock.patch.object(orch_ident, "person", nobody), mock.patch.object(boardpeople, "own", lambda: "ve"):
            for path in ("/api/runs.json", "/api/runs-delta.json?since=0", "/api/home.json", "/api/plans.json", "/api/plan/p-ana.json",
                         "/api/run/p-ve.json", "/api/task/t-a.json", "/api/eureka.json", "/api/map.json", "/api/term/repos",
                         "/api/term/panes?markers=1", f"/api/term/panes?repo={self.key}", "/api/term/eurekas"):
                self.assertEqual(self.ask("ve", path)[0], 200, path)
            for path in ("/api/runs.json", "/api/home.json", "/api/plans.json", "/api/plan/p-ana.json", "/api/task/t-a.json"):
                self.assertEqual(self.ask("ana", path)[0], 200, path)
        self.assertEqual(asked, [])

    def test_person_the_link_to_a_pane_is_the_callers_own(self):
        """The Answer button of a question leads to a pane only for the person whose pane it is."""
        for who in ("ve", "ana"):
            need = [n for n in self.ask(who, "/api/home.json")[1]["needs_you"] if n["kind"] == "decision"]
            self.assertEqual([(n["plan"], n["action"]) for n in need], [(f"p-{who}", "Answer")])
        self.assertIsNone(overview_feed.owner_pane("ana:repo/p1", "repo", self.key, "ve"))
        self.assertEqual(overview_feed.owner_pane("ana:repo/p1", "repo", self.key, "ana")["pane"], 1)

    def test_person_both_at_once_get_their_own(self):
        """Many requests of both on a cold board and from what it keeps: each answer is its caller's."""
        wrong = []

        def many(who):
            other = {"ve": "ana", "ana": "ve"}[who]
            for _ in range(8):
                for path in ("/api/runs.json", "/api/runs-delta.json?since=", "/api/home.json"):
                    st, doc = self.ask(who, path)
                    doc = doc.get("doc", doc)
                    text = json.dumps(doc["needs_you"] if "needs_you" in doc else [n for n in doc["needs"] if n["who"] == "ve"])
                    if st != 200 or f"p-{who}" not in text or f"p-{other}" in text:
                        wrong.append((who, path, text[:200]))
        ts = [threading.Thread(target=many, args=(who,)) for who in ("ve", "ana") * 3]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(wrong, [])

    def test_person_a_version_of_the_other_gives_the_whole_document(self):
        """`since` is a version that a page holds; the other's is unknown to one's own `webdelta.Versions`."""
        mine = self.ask("ve", "/api/runs-delta.json?since=")[1]["version"]
        self.assertNotIn("doc", self.ask("ve", f"/api/runs-delta.json?since={mine}")[1])
        self.assertEqual(self.ask("ana", f"/api/runs-delta.json?since={mine}")[1]["doc"]["me"]["id"], "ana")

    def test_person_caches_keep_both_apart(self):
        for who in ("ve", "ana"):
            for path in ("/api/runs.json", "/api/runs-delta.json", "/api/home.json", "/api/plans.json"):
                self.assertEqual(self.ask(who, path)[0], 200)
        for cache in (webapi._runs, webdelta._known, boardfacts._docs, webplans._docs, webpeople._plan_views,
                      *([webwriter._writers] if webwriter.ENABLED else [])):
            self.assertEqual({p for key in cache for p in key if p in ("ve", "ana")}, {"ve", "ana"}, list(cache))
        self.assertLessEqual({("runs", "ve"), ("runs", "ana"), ("home", "ve"), ("home", "ana")}, set(webapi._last))


class Kept(unittest.TestCase):
    def test_kept_names_index_is_per_person_with_the_store(self):
        """`store_names.read` leaves out another person's private repository, so the index made of it is that person's."""
        read = []
        with mock.patch.object(webpeople.tasks, "on", return_value=True), mock.patch.object(names.names_store, "stamp", return_value=1), \
                mock.patch.object(names.names_store, "read", lambda: read.append(store_tasks._now.who) or {"items": {}}), \
                mock.patch.object(names, "_build", lambda doc: {"info": {}, "for": read[-1]}), \
                mock.patch.object(names.repoid, "table", return_value=()), mock.patch.dict(names._cache, key=None, ix=None):
            for who in ("ve", "ana", "ana", "ve"):
                with webpeople.viewing(who):
                    self.assertEqual(names.index()["for"], who)
        self.assertEqual(read, ["ve", "ana", "ve"])

    def test_kept_viewing_ends_with_the_request(self):
        with mock.patch.object(webpeople.tasks, "on", return_value=True), webpeople.viewing("ana"):
            with webpeople.viewing("ve"):
                self.assertEqual(store_tasks._now.who, "ve")
            self.assertEqual(store_tasks._now.who, "ana")
        self.assertIsNone(store_tasks._now.who)

    def test_kept_every_cache_is_decided_in_the_document(self):
        """A new module-level store in the board's modules needs a row in APP-ONLY.md: per person, or the same for all."""
        text = (ROOT / "docs/design/APP-ONLY.md").read_text(encoding="utf-8")
        rows = re.findall(r"^\| `(\w+)\.py:\d+` \| ([^|]+) \| (per person|same for all)", text, re.M)
        said = {f"{mod}.{name}": way for mod, got, way in rows for name in re.findall(r"`(\w+)`", got)}
        found = set()
        for p in sorted((ROOT / "ccbridge").glob("*.py")):
            if not WATCHED.match(p.stem):
                continue
            for node in ast.parse(p.read_text(encoding="utf-8")).body:
                if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                    continue
                ts, vs = (t.elts if isinstance(t, ast.Tuple) else [t] for t in (node.targets[0], node.value))
                for t, v in zip(ts, vs):
                    name = getattr(t, "id", "")
                    empty = (isinstance(v, (ast.Dict, ast.List)) or isinstance(v, ast.Call) and getattr(v.func, "id", "") == "set") and not getattr(v, "keys", getattr(v, "elts", None))
                    if name.startswith("_") and (empty or name in ("_cache", "_own", "_state", "_best")):
                        found.add(f"{p.stem}.{name}")
        self.assertGreater(len(found), 20)
        self.assertEqual(sorted(found - set(said)), [], "not in the table")
        self.assertEqual({k for k in KEYED if said.get(k) != "per person"}, set())


if __name__ == "__main__":
    unittest.main()
