# -*- coding: utf-8 -*-
"""runs.json kept warm by one background thread per runs root (`webapi.runs_body`): while a board tab polls, a request
serves the thread's last body and builds nothing.

- **Warm.** The thread builds every `EVERY` s (start to start; `REST` after the end when a build takes longer) and then
  readies what the next polls will ask (`prepare`: the deltas from the versions tabs hold, the gzip form). A build
  that gives the same body as the one before doubles the period, up to `CALM` s; one that differs sets it back to
  `EVERY`. A change on disk reaches the snapshot within `CALM` s plus one build, and a tab at its next poll; a board
  where nothing changes costs about two builds per 2.5 s poll, not six.
- **A wake** (store on: `store_live` heard a signal) ends the wait early, never below `EVERY` s from start to start and `REST` between builds.
- **Idle stop.** With no request for `IDLE` s the thread forgets its body and ends: no tab, no work. The next request
  builds in place (once), serves that and starts the thread again.
- **Failure.** A build or prepare that raises in the thread drops the snapshot: requests build themselves (as without
  the writer; their own failure answers 500 as before) until a thread build succeeds again. The error goes once to the
  server's stderr (its log) per failing streak; so does a thread that cannot start (until one starts again). A thread that dies of anything else leaves no snapshot either, and the
  next request starts a new one.
- **A page made ahead** (`lead`: eureka.json, home.json, plans.json, `boardpages.ahead`): these pages cost more than a look at the disk, so nothing
  is built by the clock. The first request after a build began orders the next one, `lead` s later, but not before the kept version comes to its
  end (`limit`, less what the last build took and `SPARE`): so at most one build per round of polls, fewer when the pages poll faster than
  `limit`, and none without a request. A version whose build began more than `limit` s ago is not served: that request waits for the build under way or builds. A wake does nothing here; a failed build ends the thread
  (the next request builds, and starts it again once that works).
- `ENABLED` False (the test suite's default, `tests/conftest.py`): no thread, every request builds.
Builds never overlap: the writer's and a request's go through the same `webcache.Flight`. Standard library only."""
import sys
import threading
import time

from . import config

ENABLED = True
EVERY = 0.4           # s: freshness p95 <= 2.5 s with 2.5 s polls needs a period well under one poll gap
CALM = 1.2            # s: the longest period, reached while builds give the same body (<= 3 builds per 2.5 s poll)
REST = 0.05           # s: the least pause between two builds, so requests get the GIL
SPARE = 0.1           # s a page made ahead is ready before the version it replaces ends
IDLE = 60.0           # s without a request -> the thread stops


class Writer:
    Thread = threading.Thread                  # tests: a thread that cannot start

    def __init__(self, build, prepare=None, name="runs-writer", lead=None, limit=3.0):
        """`build()` -> a body; `prepare(body)` readies what requests will ask of it. `lead`, `limit`: a page made ahead."""
        self._build, self._prepare, self._name = build, prepare, name
        self._lock = threading.Lock()          # guards starting and stopping the thread
        self._wake = threading.Event()
        self._snap = self._thread = None
        self._polled = time.monotonic()
        self._failing = False                  # this failing streak is logged
        self._no_start = False                 # a thread that could not start is logged
        self.builds = 0                        # thread builds that succeeded (tests)
        self._lead, self._limit = lead, limit
        self._since = self._took = 0.0         # when the build of `_snap` began, and how long it took
        self._asked = None                     # the first request since the last build began; None: nobody asked yet
        self._running = None                   # the thread's build under way: an Event, set at its end

    def warm(self):
        return self._snap is not None and self._thread is not None

    def body(self):
        """The body for one request: the thread's last one while it is warm, else one built now."""
        self._polled = began = time.monotonic()
        snap = self._snap if self._lead is None else self._young(began)
        if snap is not None and self._thread is not None:
            return snap
        body = self._build()                   # cold, stopped or failing: as without the writer (raises -> 500)
        if ENABLED:
            with self._lock:
                if self._lead is not None and (self._thread is None or began > self._since):
                    self._since, self._asked, self._took = began, began, time.monotonic() - began
                    self._snap = body if self._thread is not None else None
                    self._wake.set()
                if self._thread is None:
                    th = self.Thread(target=self._loop if self._lead is None else self._loop_ahead, name=self._name, daemon=True)
                    self._snap, self._thread = body, th
                    try:
                        th.start()
                    except RuntimeError as e:      # no thread to be had: requests go on building
                        self._snap = self._thread = None
                        if not self._no_start:
                            self._no_start = True
                            _log(f"{self._name}: could not start ({e}); requests build themselves")
                    else:
                        self._no_start = False
        return body

    def _loop(self):
        me, delay = threading.current_thread(), EVERY      # the request that started it has just built
        period, began, last = EVERY, time.monotonic(), getattr(self._snap, "tag", None)    # the body that request built
        try:
            while True:
                if self._wake.wait(delay):
                    if self._thread is me:             # else stopped: no pause
                        time.sleep(max(REST, EVERY - (time.monotonic() - began)))
                    self._wake.clear()                 # after the pause: what was said during it is in this build
                began = time.monotonic()
                with self._lock:
                    if self._thread is not me:             # stopped
                        return
                    if began - self._polled >= IDLE:
                        self._snap = self._thread = None
                        return
                try:
                    body = self._build()
                    if self._prepare is not None:
                        self._prepare(body)
                except Exception as e:  # noqa: BLE001 - the board goes on: requests build themselves
                    with self._lock:
                        if self._thread is me:
                            self._snap = None
                    self._failed(e)
                else:
                    with self._lock:
                        if self._thread is me:
                            self._snap = body
                    self._failing = False
                    self.builds += 1
                    tag = getattr(body, "tag", body)
                    period = min(CALM, period * 2) if last is not None and tag == last else EVERY
                    last = tag
                delay = max(REST, period - (time.monotonic() - began))
        finally:
            with self._lock:
                if self._thread is me:
                    self._snap = self._thread = None

    def _failed(self, e):
        if not self._failing:
            self._failing = True
            _log(f"{self._name}: build failed ({type(e).__name__}: {str(e)[:200]}); "
                 "requests build themselves until it works again")

    # --- a page made ahead (`lead`)
    def _young(self, at):
        """The kept version for a request that came at `at`, None when it has to build. Orders the next build."""
        with self._lock:
            if self._thread is None:
                return None
            if self._asked is None:
                self._asked = at
                self._wake.set()
            if at - self._since <= self._limit:
                return self._snap
            running = self._running
        if running is not None:
            running.wait()
            with self._lock:
                if at - self._since <= self._limit:
                    return self._snap
        return None

    def _due(self):
        """Wait until the build that was asked for is due -> True; False: stopped, or nobody asked for `IDLE` s."""
        while True:
            with self._lock:
                if self._thread is not threading.current_thread():
                    return False
                at = time.monotonic()
                if self._asked is not None:
                    left = max(self._asked + self._lead, self._since + self._limit - self._took - SPARE) - at
                    if left <= 0:
                        self._asked, self._running = None, threading.Event()
                        return True
                else:
                    left = self._polled + IDLE - at
                    if left <= 0:
                        self._snap = self._thread = None
                        return False
                self._wake.clear()
            self._wake.wait(left)

    def _loop_ahead(self):
        me = threading.current_thread()
        try:
            while self._due():
                began = time.monotonic()
                try:
                    body = self._build()
                    if self._prepare is not None:
                        self._prepare(body)
                except Exception as e:  # noqa: BLE001 - the board goes on: the next request builds
                    self._failed(e)
                    return
                with self._lock:
                    if self._thread is me and began > self._since:
                        self._snap, self._since, self._took = body, began, time.monotonic() - began
                    running, self._running = self._running, None
                self._failing = False
                self.builds += 1
                running.set()
        finally:
            with self._lock:
                if self._thread is me:
                    self._snap = self._thread = None
                running, self._running = self._running, None
            if running is not None:
                running.set()

    def wake(self):
        """Something changed: the next build begins as soon as `EVERY` s have passed since the last one began, not at the end of a longer
        period (`store_live`); more wakes until then are the same build."""
        if self._lead is None:
            self._wake.set()

    def stop(self, timeout=5.0):
        """End the thread now (tests, a server that closes); the next request builds and starts it again."""
        with self._lock:
            th, self._thread, self._snap = self._thread, None, None
        self._wake.set()
        if th is not None and th is not threading.current_thread():
            th.join(timeout)


def _log(msg):
    try:
        sys.stderr.write(msg.replace("\n", " ") + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):      # a closed stderr never breaks the board
        pass


_writers, _guard = {}, threading.Lock()


def writer(root, person, build, prepare=None, page="runs", lead=None):
    """The one Writer of a page of a runs root for one person and this ccbridge home (tests change the home)."""
    key = (str(root), person, str(config.home()), page)
    with _guard:
        w = _writers.get(key)
        if w is None:
            w = _writers[key] = Writer(build, prepare, f"{page}-writer", lead)
        return w


def wake_all():
    with _guard:
        ws = list(_writers.values())
    for w in ws:
        w.wake()


def stop_all():
    with _guard:
        ws = list(_writers.values())
        _writers.clear()
    for w in ws:
        w.stop()
