# -*- coding: utf-8 -*-
"""G-6 fix A2: with the runs writer on, a changed runs-delta poll while a job runs is a delta, not the whole document.

The writer builds about six times per 2.5 s poll and every build is a new version (runs.json carries durations), so
`prepare` answers versions no page is given; once the versions pages hold filled `webdelta.KEPT`, each new build was
the only version a prune could drop, a page was then given it, and its next poll fell back to the whole document.
Here: a job-like change every poll, runs.json changing at every build, tabs polling as the board does
(`?since=` the version held), first in lockstep (deterministic), then with the real writer thread (time scaled
down 20x: builds every 0.02 s, polls every 0.125 s)."""
import hashlib
import json
import threading
import time
import unittest
from unittest import mock

from ccbridge import webcache, webdelta, webwriter

RUNS = 40


class Board:
    """runs.json as the server builds it: `RUNS` runs of ~1.7 KB, one of them the job's (changes when it writes), and
    a part that changes at every build (durations)."""

    def __init__(self):
        self.job = self.tick = 0
        self.lock = threading.Lock()

    def build(self):
        with self.lock:
            self.tick += 1
            runs = [{"id": f"t-{i}", "title": f"task {i}", "log": "x" * 1700,
                     "step": self.job if i == 7 else 0} for i in range(RUNS)]
            doc = {"runs": runs, "now": self.tick, "usage": {"cells": list(range(50))}}
        raw = json.dumps(doc).encode("utf-8")
        return webcache.Encoded(raw, hashlib.sha256(raw).hexdigest()[:32])


class Tab:
    """One board tab: holds (version), asks `?since=` it with `If-None-Match`, counts what the changed polls got."""

    def __init__(self):
        self.held, self.full, self.deltas, self.sizes = None, 0, 0, []

    def poll(self, root, current):
        if self.held is not None and current.tag == self.held:
            return                                           # 304
        body = webdelta.body(root, "ve", current, self.held or "")
        ans = json.loads(body.raw)
        if self.held is not None:                            # a changed poll (not the first load)
            if "doc" in ans:
                self.full += 1
            else:
                self.deltas += 1
                assert ans["since"] == self.held, ans["since"]
            self.sizes.append(len(body.raw))
        self.held = ans["version"]


class LockstepTest(unittest.TestCase):
    """The writer's work and the polls interleaved by hand: six builds (each prepared) per poll, a job change each
    poll."""

    def setUp(self):
        webdelta._known.clear()
        self.addCleanup(webdelta._known.clear)

    def run_tabs(self, n_tabs, polls=4 * webdelta.KEPT):
        root, board, tabs = f"/lockstep-{n_tabs}", Board(), [Tab() for _ in range(n_tabs)]
        snap = board.build()
        for _ in range(polls):
            board.job += 1
            for tab in tabs:                                 # tabs at other phases: builds come between them
                for _ in range(6 // n_tabs or 1):
                    snap = board.build()
                    webdelta.prepare(root, "ve", snap)
                tab.poll(root, snap)
        full = len(snap.raw)
        for i, tab in enumerate(tabs):
            self.assertEqual(tab.full, 0, f"tab {i}: {tab.full} of {tab.full + tab.deltas} changed polls got the "
                                          f"whole document")
            self.assertEqual(tab.deltas, polls - 1)
            self.assertLess(max(tab.sizes), full // 4)

    def test_writer_lockstep_one_tab_gets_deltas(self):
        self.run_tabs(1)

    def test_writer_lockstep_four_tabs_get_deltas(self):
        self.run_tabs(4)

    def test_writer_prepares_only_from_versions_tabs_hold(self):
        """`prepare` makes answers only from the version each tab holds now, not from every version given in the last
        `PREP` s: a tab never asks from one it has left (G-6 A2 review F1: 7665 made for 597 served at 1 s, 4 tabs)."""
        root, board, tabs = "/prep-held", Board(), [Tab() for _ in range(4)]
        most = 0
        for _ in range(3 * webdelta.KEPT):
            board.job += 1
            for tab in tabs:
                snap = board.build()
                webdelta.prepare(root, "ve", snap)
                most = max(most, len(webdelta.versions(root, "ve")._made))
                tab.poll(root, snap)
        self.assertLessEqual(most, 1 + len(tabs))            # the whole document + one delta per tab
        self.assertEqual(sum(t.full for t in tabs), 0)


class ThreadTest(unittest.TestCase):
    """The real writer thread (`webwriter.Writer`, wired as `webapi.runs_body` wires it) builds while tabs poll."""

    EVERY, GAP, POLLS = 0.02, 0.125, 3 * webdelta.KEPT

    def setUp(self):
        webdelta._known.clear()
        self.addCleanup(webdelta._known.clear)
        for k, v in (("ENABLED", True), ("EVERY", self.EVERY), ("CALM", self.EVERY), ("REST", 0.005)):
            p = mock.patch.object(webwriter, k, v)
            p.start()
            self.addCleanup(p.stop)

    def run_tabs(self, n_tabs):
        root, board = f"/thread-{n_tabs}", Board()
        w = webwriter.Writer(board.build, lambda body: webdelta.prepare(root, "ve", body))
        self.addCleanup(w.stop)
        tabs, errors = [Tab() for _ in range(n_tabs)], []
        stop = threading.Event()

        def job():                                           # the job writes once per poll gap
            while not stop.wait(self.GAP):
                with board.lock:
                    board.job += 1

        def tab(i):
            try:
                time.sleep(i * self.GAP / n_tabs)            # tabs at their own phases
                for _ in range(self.POLLS):
                    tabs[i].poll(root, w.body())
                    time.sleep(self.GAP)
            except Exception as e:  # noqa: BLE001 - reported below
                errors.append(e)
        threads = [threading.Thread(target=job, daemon=True)] + [threading.Thread(target=tab, args=(i,))
                                                                 for i in range(n_tabs)]
        for t in threads:
            t.start()
        for t in threads[1:]:
            t.join(60)
        stop.set()
        self.assertEqual(errors, [])
        self.assertGreater(w.builds, self.POLLS)             # the writer did build in between
        full = len(board.build().raw)
        for i, t in enumerate(tabs):
            self.assertGreater(t.deltas, self.POLLS // 2, f"tab {i}")
            self.assertEqual(t.full, 0, f"tab {i}: {t.full} of {t.full + t.deltas} changed polls got the whole "
                                        f"document")
            self.assertLess(max(t.sizes), full // 4)

    def test_writer_thread_one_tab_gets_deltas(self):
        self.run_tabs(1)

    def test_writer_thread_four_tabs_get_deltas(self):
        self.run_tabs(4)


class KeptTest(unittest.TestCase):
    def test_version_given_after_prepare_stays_a_delta_base(self):
        """A version `prepare` made first (not given) and a prune dropped is kept again when a page is given it."""
        webdelta._known.clear()
        self.addCleanup(webdelta._known.clear)
        board, v = Board(), webdelta.Versions()
        for _ in range(webdelta.KEPT):                       # KEPT held versions fill `_kept`
            v.answer(board.build(), None)
        snap = board.build()
        v.prepare(snap)                                      # made, not given
        v.prepare(board.build())                             # one later build: `snap` still has its texts
        given = json.loads(v.answer(snap, None).raw)["version"]
        nxt = board.build()
        ans = json.loads(v.answer(nxt, given).raw)
        self.assertNotIn("doc", ans)
        self.assertEqual(ans["since"], given)

    def test_version_asked_again_after_its_hold_ended_is_held_by_that_tab(self):
        """A tab asking from the version it holds (a 304 poll) after `HOLD` let it go holds it again: one page, never
        zero (a zero count would stay held with no page, or drop at the next tab's move)."""
        board, v = Board(), webdelta.Versions()
        snap = board.build()
        given = json.loads(v.answer(snap, None).raw)["version"]
        with mock.patch.object(webdelta, "HOLD", 0.0):
            v.answer(board.build(), None)                    # another tab's poll: the prune lets `given` go
        self.assertNotIn(given, v._held)
        v.answer(snap, given)                                # the first tab, still on `given`
        self.assertEqual(v._held[given][1], 1)
        nxt = board.build()
        self.assertEqual(json.loads(v.answer(nxt, given).raw).get("since"), given)
        self.assertNotIn(given, v._held)                     # it moved on: nobody holds `given`


if __name__ == "__main__":
    unittest.main()
