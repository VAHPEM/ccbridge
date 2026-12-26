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
IDLE = 60.0           # s without a request -> the thread stops


class Writer:
    Thread = threading.Thread                  # tests: a thread that cannot start

    def __init__(self, build, prepare=None, name="runs-writer"):
        """`build()` -> a body; `prepare(body)` readies what requests will ask of it."""
        self._build, self._prepare, self._name = build, prepare, name
        self._lock = threading.Lock()          # guards starting and stopping the thread
        self._wake = threading.Event()
        self._snap = self._thread = None
        self._polled = time.monotonic()
        self._failing = False                  # this failing streak is logged
        self._no_start = False                 # a thread that could not start is logged
        self.builds = 0                        # thread builds that succeeded (tests)

    def warm(self):
        return self._snap is not None and self._thread is not None

    def body(self):
        """The body for one request: the thread's last one while it is warm, else one built now."""
        self._polled = time.monotonic()
        snap = self._snap
        if snap is not None and self._thread is not None:
            return snap
        body = self._build()                   # cold, stopped or failing: as without the writer (raises -> 500)
        if ENABLED:
            with self._lock:
                if self._thread is None:
                    th = self.Thread(target=self._loop, name=self._name, daemon=True)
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
                    if not self._failing:
                        self._failing = True
                        _log(f"{self._name}: build failed ({type(e).__name__}: {str(e)[:200]}); "
                             "requests build themselves until it works again")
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

    def wake(self):
        """Something changed: the next build begins as soon as `EVERY` s have passed since the last one began, not at the end of a longer
        period (`store_live`); more wakes until then are the same build."""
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


def writer(root, person, build, prepare=None):
    """The one Writer of a runs root for one person and this ccbridge home (tests change the home)."""
    key = (str(root), person, str(config.home()))
    with _guard:
        w = _writers.get(key)
        if w is None:
            w = _writers[key] = Writer(build, prepare)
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
