# -*- coding: utf-8 -*-
"""The runs writer (`ccbridge.webwriter`): one background thread keeps runs.json and the runs-delta answers warm, so a
poll builds nothing; it stops after `IDLE` s without a poll and restarts on the next one; a failing thread leaves the
requests to build themselves. A real board server (test_webapi.WebBase)."""
import gzip
import json
import sys
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_delta_api import apply  # noqa: E402
from test_webapi import WebBase  # noqa: E402

from ccbridge import webapi, webdelta, webruns, webwriter  # noqa: E402

WRITER = "runs-writer"


def wait_for(cond, timeout=10.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


class WriterBase(WebBase):
    EVERY, IDLE = 0.05, 60.0

    def setUp(self):
        super().setUp()
        for k, v in (("ENABLED", True), ("EVERY", self.EVERY), ("CALM", self.EVERY), ("IDLE", self.IDLE),
                     ("REST", 0.01)):
            p = mock.patch.object(webwriter, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(webwriter.stop_all)               # before the patches end (cleanups run last first)
        webdelta._known.clear()
        webapi._last.clear()
        webapi._runs.clear()
        self.hold_clock()                                  # before `counted`, which wraps the held build
        self.calls, real = [], webruns.runs_doc           # (thread name) of every runs_doc build
        self.now = time.time()                            # the builds' clock: an open run's duration steps each whole minute

        def counted(root, now=None, person=None):
            self.calls.append(threading.current_thread().name)
            return real(root, self.now if now is None else now, person=person)
        p = mock.patch.object(webruns, "runs_doc", counted)
        p.start()
        self.addCleanup(p.stop)
        self.task("t-1", title="one")

    def writer(self):
        [w] = webwriter._writers.values()
        return w

    def warm_up(self):
        self.runs_json()
        w = self.writer()
        self.assertTrue(wait_for(lambda: w.builds >= 2), "the writer never built")
        return w

    def ids(self, doc):
        return [r["id"] for r in doc["runs"]]

    def delta(self, since=None, headers=None):
        return self.req("/api/runs-delta.json" + (f"?since={since}" if since is not None else ""), headers=headers)


class TestWarm(WriterBase):
    def test_writer_warm_requests_build_nothing(self):
        w = self.warm_up()
        self.assertTrue(w.warm())
        built = len(self.calls)
        made = []
        real_delta = webdelta._delta
        with mock.patch.object(webdelta, "_delta", lambda *a: made.append(threading.current_thread().name)
                               or real_delta(*a)):
            held = None
            for i in range(12):                               # a page polls long after the thread's next build
                if i == 6:
                    self.task("t-mid", title="a change between polls")
                self.runs_json()
                st, _, body = self.delta(held and held["version"])
                self.assertEqual(st, 200)
                held = apply(held, json.loads(body))
                time.sleep(3 * self.EVERY)
        self.assertEqual(held["doc"]["runs"], self.runs_json()["runs"])
        self.assertTrue(set(self.calls[built:]) <= {WRITER}, self.calls[built:])
        self.assertNotEqual(self.calls[0], WRITER)                              # the first: built in its request
        self.assertTrue(set(made) <= {WRITER}, made)                            # deltas made by the thread

    def test_writer_content_equals_a_request_build(self):
        self.task("t-2", title="two", status="done")
        self.job("j-1", "done", ended_ts=time.time() - 30)
        self.task("t-3", title="three", jobs=["j-1"])
        real = self.tmp / "real-repo"                               # a listable repo: `term_key` (main e0bcdf2)
        real.mkdir()
        self.task("t-4", title="four", repo=str(real))
        self.warm_up()
        got = self.runs_json()
        rows = {r["project"]: r for r in got["repos"]}
        self.assertTrue(rows["real-repo"]["listable"] and rows["real-repo"]["term_key"], rows)
        self.assertEqual((rows["repo"]["listable"], rows["repo"]["unlisted"]), (False, "missing"))
        st, _, body = self.delta()
        whole = json.loads(body)
        webwriter.ENABLED = False                                   # the same server, building in the request
        webapi._last.clear()
        want = self.runs_json()
        for d in (got, whole["doc"], want):
            d.pop("generated")
        self.assertEqual(got, want)
        self.assertEqual(whole["doc"], want)

    def test_writer_change_visible_within_freshness_bound(self):
        with mock.patch.object(webwriter, "EVERY", 0.4), mock.patch.object(webwriter, "CALM", 1.2):   # shipped
            w, asked, wait = self.warm_up(), [], threading.Event.wait
            w._wake.wait = lambda s: asked.append(s) or wait(w._wake, s)
            for i in range(3):
                time.sleep(0.13 * i)
                self.task(f"n-{i}", title="new")
                n = w.builds                                        # one may be under way: the next one begins after the change
                self.assertTrue(wait_for(lambda: self.runs_json() and w.builds >= n + 2))
                self.assertIn(f"n-{i}", self.ids(self.runs_json()))
            self.assertTrue(w.warm())
            self.assertLessEqual(max(asked), 1.2)                   # so a change shows after CALM + one build, not 2.5 s

    def test_writer_delta_protocol_unknown_version_304_and_gzip(self):
        self.warm_up()
        st, h, body = self.delta()
        first = json.loads(body)
        self.assertIn("doc", first)
        for since in ("0" * 32, "nonsense", ""):
            st, _, body = self.delta(since)
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["doc"]["runs"], first["doc"]["runs"])   # unknown -> the whole document
        v = first["version"]
        st, h, body = self.delta(v, headers={"If-None-Match": f'"{v}"'})
        self.assertEqual((st, body), (304, b""))
        st, h, body = self.delta(headers={"Accept-Encoding": "gzip"})
        self.assertEqual(h.get("content-encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(body))["doc"]["runs"], first["doc"]["runs"])
        self.task("t-9", title="nine")                              # a change -> a delta from the held version
        self.assertTrue(wait_for(lambda: json.loads(self.delta(v)[2]).get("version") != v))
        st, _, body = self.delta(v)
        d = json.loads(body)
        self.assertNotIn("doc", d)
        self.assertEqual([r["id"] for r in d["runs"]], ["t-9"])
        self.assertEqual(apply({"version": v, "doc": first["doc"]}, d)["doc"]["runs"], self.runs_json()["runs"])

    def test_writer_delta_when_an_open_run_passes_a_whole_minute(self):
        """An open run's `duration_s` counts whole minutes: inside one no new version, the next one sends that run."""
        self.task("t-2", title="ended", status="done", finished="2026-11-27T11:00:00+0100")
        self.now = 1_700_000_010 + 86400 * 1000                     # t-1 (created_ts 1_700_000_010) is whole minutes old
        w = self.warm_up()
        first = json.loads(self.delta()[2])
        v = first["version"]
        self.now += 59
        n = w.builds
        self.assertTrue(wait_for(lambda: w.builds >= n + 2))        # the second one began after the clock moved
        self.assertEqual(self.delta(v, headers={"If-None-Match": f'"{v}"'})[0], 304)
        self.now += 1
        self.assertTrue(wait_for(lambda: json.loads(self.delta(v)[2]).get("version") != v))
        d = json.loads(self.delta(v)[2])
        self.assertEqual([r["id"] for r in d["runs"]], ["t-1"])
        [was] = [r for r in first["doc"]["runs"] if r["id"] == "t-1"]
        self.assertEqual(d["runs"][0], dict(was, duration_s=was["duration_s"] + 60))


class TestIdle(WriterBase):
    IDLE = 0.3

    def test_writer_idle_stop_and_restart(self):
        w = self.warm_up()
        th = w._thread
        self.assertTrue(wait_for(lambda: not th.is_alive(), timeout=60), "the writer did not stop")
        self.assertFalse(w.warm())
        n = len(self.calls)
        time.sleep(0.3)
        self.assertEqual(len(self.calls), n)                        # stopped: no build at all
        self.task("t-late", title="while stopped")
        self.assertIn("t-late", self.ids(self.runs_json()))         # the first poll after: right at once
        self.assertEqual(self.calls[n:], [self.calls[n]])
        self.assertNotEqual(self.calls[n], WRITER)                  # built in that request
        self.assertTrue(w._thread is not None and w._thread.is_alive())   # and the thread is back
        self.assertTrue(wait_for(lambda: WRITER in self.calls[n + 1:]))

    def test_writer_polls_keep_it_running(self):
        w = self.warm_up()
        th = w._thread
        for _ in range(8):                                          # 0.8 s of polls, IDLE 0.3 s
            self.delta()
            time.sleep(0.1)
        self.assertTrue(th.is_alive())
        self.assertIs(w._thread, th)


class TestFailure(WriterBase):
    def test_writer_failure_falls_back_to_request_builds_logged_once(self):
        w = self.warm_up()
        logged, real = [], webruns.runs_doc

        def broken(root, now=None, person=None):
            if threading.current_thread().name == WRITER:
                raise OSError("disk says no")
            return real(root, now, person=person)
        with mock.patch.object(webruns, "runs_doc", broken), mock.patch.object(webwriter, "_log", logged.append):
            self.assertTrue(wait_for(lambda: len(logged) == 1 and not w.warm()))
            time.sleep(0.3)                                         # several more failing builds
            self.task("t-new", title="seen anyway")
            self.assertIn("t-new", self.ids(self.runs_json()))     # requests build themselves
            st, _, body = self.delta()
            self.assertEqual(st, 200)
            self.assertIn("t-new", self.ids(json.loads(body)["doc"]))
        self.assertEqual(len(logged), 1, logged)
        self.assertIn("OSError", logged[0])
        self.assertTrue(wait_for(w.warm))                           # works again: warm again

    def test_writer_prepare_failure_falls_back(self):
        w = self.warm_up()
        with mock.patch.object(webdelta, "prepare", mock.Mock(side_effect=ValueError("bad"))), \
                mock.patch.object(webwriter, "_log", lambda m: None):
            self.assertTrue(wait_for(lambda: not w.warm()))
            st, _, body = self.delta()
            self.assertEqual(st, 200)
            self.assertIn("t-1", self.ids(json.loads(body)["doc"]))

    def test_writer_thread_that_cannot_start_leaves_requests_building(self):
        logged = []
        class NoThread(threading.Thread):
            def start(self):
                raise RuntimeError("can't start new thread")
        with mock.patch.object(webwriter.Writer, "Thread", NoThread), mock.patch.object(webwriter, "_log", logged.append):
            self.runs_json()
            w = self.writer()
            self.assertFalse(w.warm())
            self.task("t-2", title="two")
            self.assertIn("t-2", self.ids(self.runs_json()))       # not a stale snapshot
        self.assertTrue(logged)

    def test_writer_thread_that_cannot_start_is_logged_once(self):
        logged = []
        class NoThread(threading.Thread):
            def start(self):
                raise RuntimeError("can't start new thread")
        with mock.patch.object(webwriter.Writer, "Thread", NoThread), mock.patch.object(webwriter, "_log", logged.append):
            for _ in range(5):
                self.runs_json()
        self.assertEqual(len(logged), 1, logged)
        with mock.patch.object(webwriter, "_log", logged.append):   # a thread starts again: a later failure logs anew
            self.runs_json()
            self.assertTrue(self.writer().warm())
            self.writer().stop()
            with mock.patch.object(webwriter.Writer, "Thread", NoThread):
                self.runs_json()
        self.assertEqual(len(logged), 2, logged)

    def test_writer_dead_thread_restarts_on_next_request(self):
        w = self.warm_up()
        th = w._thread
        class Broken:                                               # the loop itself fails, outside a build
            def wait(self, timeout):
                raise RuntimeError("the writer's own bug")

            def set(self):
                pass
        with mock.patch.object(threading, "excepthook", lambda args: None):
            w._wake = Broken()
            th.join(5)
        w._wake = threading.Event()
        self.assertFalse(th.is_alive())
        self.assertFalse(w.warm())
        self.assertIn("t-1", self.ids(self.runs_json()))
        self.assertTrue(w._thread is not None and w._thread is not th and w._thread.is_alive())


class TestPrepare(WriterBase):
    def test_writer_request_on_the_previous_body_keeps_what_the_writer_readied(self):
        """A request still serving the body from before the writer's last build: neither parsed again nor made to
        throw away the deltas readied for the new body."""
        from ccbridge import webcache
        v = webdelta.Versions()
        docs = [{"schema": "x", "runs": [{"id": f"r{i}", "n": n * (i == 1), "pad": "p" * 300} for i in range(3)]}
                for n in range(2)]
        s1, s2 = (webcache.Encoded(json.dumps(d).encode()) for d in docs)
        v.answer(s1, "")                                            # a page holds s1
        v.prepare(s2)                                               # the writer built s2 and readied s1 -> s2
        reads, real = [], webdelta._read
        with mock.patch.object(webdelta, "_read", lambda raw: reads.append(raw) or real(raw)), \
                mock.patch.object(webdelta, "_delta", mock.Mock(side_effect=AssertionError("made in a request"))):
            self.assertIn(b'"doc"', v.answer(s1, "").raw)           # an old body still in flight
            d = json.loads(v.answer(s2, s1.tag).raw)                # the page's next poll: readied, nothing made
        self.assertEqual(reads, [])
        self.assertEqual(([r["id"] for r in d["runs"]], d["since"]), (["r1"], s1.tag))


def encoded_docs(n):
    from ccbridge import webcache
    return [webcache.Encoded(json.dumps({"schema": "x", "runs": [{"id": f"r{i}", "n": k * (i == 1), "pad": "p" * 300}
                                                                  for i in range(3)]}).encode()) for k in range(n)]


class TestRound2(WriterBase):
    def test_held_version_survives_many_writer_builds(self):
        """Review F1: a version a page was given stays a delta base however many writer builds came since."""
        v = webdelta.Versions()
        docs = encoded_docs(webdelta.KEPT * 3)
        v.answer(docs[0], "")                                       # a page holds docs[0]
        for d in docs[1:]:
            v.prepare(d)                                            # the writer's builds during a job
        ans = json.loads(v.answer(docs[-1], docs[0].tag).raw)
        self.assertEqual(ans.get("since"), docs[0].tag, "the held version was evicted: whole document")
        self.assertLessEqual(len(v._kept), webdelta.KEPT + 1)       # versions no page holds still go

    def test_held_version_expires_after_hold(self):
        v = webdelta.Versions()
        docs = encoded_docs(webdelta.KEPT + 3)
        v.answer(docs[0], "")
        with mock.patch.object(webdelta, "HOLD", 0.0):
            for d in docs[1:]:
                v.prepare(d)
        self.assertIn("doc", json.loads(v.answer(docs[-1], docs[0].tag).raw))

    def test_prepare_only_from_recently_given_versions(self):
        """Review F2: prepare makes no delta from a version given longer than PREP ago, nor again for the same body."""
        v = webdelta.Versions()
        a, b, c = encoded_docs(3)
        v.answer(a, "")
        made, real = [], webdelta._delta
        with mock.patch.object(webdelta, "_delta", lambda *x: made.append(x[2]) or real(*x)):
            v.prepare(b)
            v.prepare(b)                                            # the same body again: nothing made
            self.assertEqual(made, [a.tag])
            with mock.patch.object(webdelta, "PREP", 0.0):
                v.prepare(c)
            self.assertEqual(made, [a.tag])
        self.assertEqual(json.loads(v.answer(c, a.tag).raw)["since"], a.tag)   # still a delta, made when asked

    def test_writer_period_backs_off_while_nothing_changes(self):
        """Review F2: builds that give the same body stretch the period to CALM; a changed body sets it back."""
        a, b = encoded_docs(2)
        asked, flip = [], [0]                                       # the pauses the writer asks for, not how many fit in a second

        class Wake(threading.Event):
            def wait(self, timeout=None):
                asked.append(timeout)
                return super().wait(timeout)

        def changing():
            flip[0] += 1
            return (a, b)[flip[0] % 2]
        held = mock.Mock(wraps=time, monotonic=lambda: 1000.0)       # a build takes no time on the writer's clock
        with mock.patch.object(webwriter, "EVERY", 0.02), mock.patch.object(webwriter, "CALM", 0.16), \
                mock.patch.object(webwriter, "REST", 0.01), mock.patch.object(webwriter, "time", held):
            w = webwriter.Writer(lambda: a)
            self.addCleanup(w.stop)
            w._wake = Wake()
            w.body()
            self.assertTrue(wait_for(lambda: len(asked) >= 8))
            self.assertEqual(asked[:8], [0.02, 0.04, 0.08] + [0.16] * 5)
            w._build = changing
            self.assertTrue(wait_for(lambda: flip[0] >= 13))
            n = len(asked)                                          # a body that changes every build keeps the short period
            self.assertEqual(asked[n - 11:n], [0.02] * 11)
            w.stop()
