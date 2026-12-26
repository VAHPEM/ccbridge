# -*- coding: utf-8 -*-
"""GET /api/runs-delta.json (ccbridge.webdelta) behind a real board server (test_webapi.WebBase)."""
import copy
import gzip
import json
import sys
import threading
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_webapi import WebBase  # noqa: E402

from ccbridge import webapi, webdelta, webruns  # noqa: E402


def apply(held, d):
    """What the page's `applyDelta` does: {version, doc} + an answer -> the new {version, doc}."""
    if "doc" in d:
        return {"version": d["version"], "doc": d["doc"]}
    assert held is not None and d["since"] == held["version"], (d["since"], held and held["version"])
    changed = {r["id"]: r for r in d["runs"]}
    was = {r["id"]: r for r in held["doc"]["runs"]}
    ids = d["order"] if "order" in d else [r["id"] for r in held["doc"]["runs"]]
    assert set(changed) <= set(ids)
    doc = {**held["doc"], **d["parts"], "runs": [changed.get(i, was.get(i)) for i in ids]}
    assert None not in doc["runs"]
    for k in d["gone"]:
        del doc[k]
    return {"version": d["version"], "doc": doc}


def run(i, **kw):
    return dict({"id": f"t{i}", "title": f"Việc số {i} " + "x" * 200, "status": "running"}, **kw)


class TestDeltaApi(WebBase):
    def setUp(self):
        super().setUp()
        self.forget()
        self.doc = {"schema": "ccbridge.runs/2", "repos": [{"project": "a"}], "runs": [run(i) for i in range(6)],
                    "terminal_waiting": 0}
        p = mock.patch.object(webruns, "runs_doc", lambda root, now=None, person=None: copy.deepcopy(self.doc))
        p.start()
        self.addCleanup(p.stop)

    def forget(self):
        """What a server restart forgets."""
        webdelta._known.clear()
        webapi._last.clear()
        webapi._runs.clear()

    def get(self, since=None, headers=None, method="GET"):
        return self.req("/api/runs-delta.json" + (f"?since={since}" if since is not None else ""),
                        method=method, headers=headers)

    def poll(self, held=None):
        st, h, body = self.get(held and held["version"])
        self.assertEqual(st, 200, body)
        d = json.loads(body)
        self.assertEqual(h["etag"], f'"{d["version"]}"')
        return d, apply(held, d)

    def versions(self):
        [v] = webdelta._known.values()
        return v

    def check(self, held):
        """A delta from `held` rebuilds exactly /api/runs.json -> (the answer, the new held)."""
        d, new = self.poll(held)
        self.assertEqual(new["doc"], self.runs_json())
        self.assertEqual([r["id"] for r in new["doc"]["runs"]], [r["id"] for r in self.doc["runs"]])
        return d, new

    def test_delta_api_full_without_or_with_unknown_since(self):
        d, held = self.check(None)
        self.assertIn("doc", d)
        for since in ("", "0" * 32, "nonsense", "%22%7D%7B", "a&since=b"):
            st, _, body = self.get(since)
            d = json.loads(body)
            self.assertEqual((st, sorted(d)), (200, ["doc", "version"]), since)
            self.assertEqual(d["doc"], held["doc"])

    def test_delta_api_added_removed_changed_reordered(self):
        _, held = self.check(None)
        def changed():
            self.doc["runs"][2]["title"] = "đổi tên"
        def added():
            self.doc["runs"].insert(0, run(9))
        def removed():
            del self.doc["runs"][3]
        def reordered():
            self.doc["runs"].reverse()
        def part():
            self.doc["terminal_waiting"] = 2
        def part_new_and_gone():
            self.doc["usage"] = {"total_7d": 1}
            del self.doc["repos"]
        expect = {changed: (1, False), added: (1, True), removed: (0, True), reordered: (0, True), part: (0, False),
                  part_new_and_gone: (0, False)}
        for step, (n_runs, ordered) in expect.items():
            step()
            d, held = self.check(held)
            self.assertNotIn("doc", d, step.__name__)
            self.assertEqual((len(d["runs"]), "order" in d), (n_runs, ordered), step.__name__)
        self.assertEqual(d["gone"], ["repos"])

    def test_delta_api_zero_runs_and_back(self):
        _, held = self.check(None)
        self.doc["runs"] = []
        _, held = self.check(held)
        self.assertEqual(held["doc"]["runs"], [])
        self.doc["runs"] = [run(1)]
        self.check(held)

    def test_delta_api_server_restart(self):
        _, held = self.check(None)
        self.forget()
        self.doc["runs"][0]["status"] = "done"
        d, _ = self.check(held)
        self.assertIn("doc", d)

    def test_delta_api_bounded_versions(self):
        """Versions given to no page in the last HOLD s are bounded by KEPT (here: HOLD 0)."""
        self.assertLessEqual(webdelta.KEPT, 8)
        p = mock.patch.object(webdelta, "HOLD", 0.0)
        p.start()
        self.addCleanup(p.stop)
        _, first = self.check(None)
        held = [first]
        for n in range(webdelta.KEPT + 3):
            self.doc["runs"][0]["title"] = f"t{n} " + "y" * 200
            held.append(self.check(held[-1])[1])
        kept = self.versions()._kept
        self.assertEqual(list(kept), [h["version"] for h in held[-webdelta.KEPT:]])
        for parts, runs in kept.values():                       # hashes only: no texts of old versions
            self.assertEqual({len(v) for v in [*parts.values(), *runs.values()]}, {16})
        self.assertIn("doc", self.poll(first)[0])               # too old
        d, new = self.poll(held[-webdelta.KEPT])                # the oldest kept one, several versions behind
        self.assertNotIn("doc", d)
        self.assertEqual(new["doc"], self.runs_json())
        for h in held:
            self.poll(h)
        self.assertLessEqual(len(self.versions()._made), webdelta.MADE)

    def test_delta_api_given_versions_stay_delta_bases(self):
        """A version a page was given stays a delta base within HOLD s, however many came since (review F1): a second,
        late tab still holds `first` while the polling tab moves on (G-6 A2 F1/F2: what the polling tab left is let go)."""
        _, first = self.check(None)
        self.check(None)                                        # the late tab is given `first` too
        held = first
        for n in range(webdelta.KEPT + 3):
            self.doc["runs"][0]["title"] = f"t{n} " + "y" * 200
            held = self.check(held)[1]
        d = self.poll(first)[0]
        self.assertEqual(d.get("since"), first["version"])

    def test_delta_api_versions_left_are_let_go(self):
        """A tab asks only from the last version it was given: the ones every tab left are no longer held, so `_held`
        and `_kept` stay bounded by the tabs, not by HOLD / pace (G-6 A2 review F2)."""
        tabs = [self.check(None)[1] for _ in range(4)]
        for n in range(40):
            self.doc["runs"][0]["title"] = f"t{n} " + "y" * 200
            tabs[n % 4] = self.check(tabs[n % 4])[1]
        v = self.versions()
        self.assertEqual(set(v._held), {t["version"] for t in tabs})
        self.assertLessEqual(len(v._kept), webdelta.KEPT + 4)
        for t in tabs:                                          # each tab still gets a delta from what it holds
            self.assertEqual(self.poll(t)[0].get("since"), t["version"])

    def test_delta_api_no_ids_or_no_gain_answers_everything(self):
        _, held = self.check(None)
        for rows in ([run(1), run(1)], [{"title": "no id"}], [run(1, id=5)]):
            self.doc["runs"] = rows
            st, _, body = self.get(held["version"])
            self.assertEqual((st, sorted(json.loads(body))), (200, ["doc", "version"]), rows)
            held = {"version": json.loads(body)["version"], "doc": json.loads(body)["doc"]}
            self.doc["terminal_waiting"] += 1                   # from a version without ids: everything too
            self.assertIn("doc", self.poll(held)[0])
        self.doc["runs"] = [run(1)]
        _, held = self.poll(None)
        self.doc["runs"] = [run(i) for i in range(20, 40)]      # all new: the delta would not be smaller
        d, _ = self.check(held)
        self.assertIn("doc", d)

    def test_delta_api_etag_304_gzip_head(self):
        d, held = self.check(None)
        tag = f'"{held["version"]}"'
        for since in (held["version"], None):
            st, h, body = self.get(since, headers={"If-None-Match": tag})
            self.assertEqual((st, body, h["etag"]), (304, b"", tag))
        st, h, body = self.get(None, headers={"Accept-Encoding": "gzip"})
        self.assertEqual((st, h["content-encoding"], h["etag"]), (200, "gzip", tag[:-1] + '-gz"'))
        self.assertEqual(json.loads(gzip.decompress(body)), d)
        st, _, _ = self.get(held["version"], headers={"If-None-Match": tag[:-1] + '-gz"'})
        self.assertEqual(st, 304)
        st, h, body = self.get(None, method="HEAD")
        self.assertEqual((st, body, h["cache-control"]), (200, b"", "no-cache"))
        st, _, body = self.get(held["version"])                 # unchanged, no If-None-Match: an empty delta
        self.assertEqual((st, json.loads(body)["runs"]), (200, []))
        self.assertLess(len(body), 200)
        self.doc["terminal_waiting"] = 1
        st, _, _ = self.get(held["version"], headers={"If-None-Match": tag})
        self.assertEqual(st, 200)

    def test_delta_api_runs_json_unchanged(self):
        before = self.req("/api/runs.json")[2]
        self.poll(None)
        self.assertEqual(self.req("/api/runs.json")[2], before)
        self.assertEqual(sorted(json.loads(before)), sorted([*self.doc, "generated"]))

    def test_delta_api_error_is_json_500(self):
        with mock.patch.object(webapi, "runs_body", side_effect=OSError("x")):
            st, _, body = self.get()
        self.assertEqual((st, json.loads(body)), (500, {"error": "runs-delta.json failed: OSError"}))

    def test_delta_api_several_tabs_at_once(self):
        _, start = self.check(None)
        bad = []
        def tab():
            held = start
            try:
                for _ in range(25):
                    held = self.poll(held)[1]
                    rows = held["doc"]["runs"]
                    # one version of the document, never a mix of two
                    assert len({r["status"] for r in rows}) == 1 and rows[0]["status"] == f's{held["doc"]["terminal_waiting"]}'
            except Exception as e:  # noqa: BLE001
                bad.append(repr(e))
        def doc(n):
            return dict(self.doc, terminal_waiting=n, runs=[run(i, status=f"s{n}") for i in range(6)])
        self.doc = doc(0)
        _, start = self.poll(start)
        tabs = [threading.Thread(target=tab) for _ in range(4)]
        for t in tabs:
            t.start()
        for n in range(1, 30):
            self.doc = doc(n)                                   # replaced whole: a build never sees half of it
            self.req("/api/runs-delta.json")
        for t in tabs:
            t.join(30)
        self.assertEqual(bad, [])


class TestDeltaApiRealBoard(WebBase):
    def test_delta_api_real_tasks(self):
        webdelta._known.clear()
        for i in range(4):
            self.task(f"t-{i}", status="done", finished="2026-11-27T10:00:00+0100", finished_ts=1_700_000_100)
        def answer(since):
            st, _, body = self.req("/api/runs-delta.json" + (f"?since={since}" if since else ""))
            self.assertEqual(st, 200, body)
            return json.loads(body)
        held = apply(None, answer(None))
        self.task("t-new", status="done", finished="2026-11-27T10:00:00+0100", finished_ts=1_700_000_200)
        d = answer(held["version"])
        self.assertNotIn("doc", d)
        self.assertIn("t-new", [r["id"] for r in d["runs"]])
        held = apply(held, d)
        full = self.runs_json()
        self.assertEqual({**held["doc"], "generated": 0}, {**full, "generated": 0})
