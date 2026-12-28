# -*- coding: utf-8 -*-
"""How the board server makes a page with config `store` on (docs/design/STORE.md row 4, 3.1). Off: every call here but `ahead` is `make()`, nothing else.

- **Lanes.** The server has a thread per request, and a new thread is a new connection that knows no row. So pages are made on one long-lived
  thread (`run`), which keeps its connection and the rows it read; the Terminal's lists have a second one, because they wait for `ps`, a click's
  short questions a third (`webclicks`), runs.json with the look for clicks a fourth, the Map a fifth: none of them stands behind the pages that are made by the clock.
  Requests for the same page that came while it was busy share the one build that begins after they came.
- **An outage** (`answer`): the last page this server gave for the same address, with its time and the store's sentence in the headers `STATE`
  and `AS_OF`; without one, 503 with the sentence. Never an empty list. A page that
  the store closed since (403, 404: hidden, made private) has none (`drop`). `web/transport.js` shows both in the red bar. The next request asks again.
- **Ahead** (`ahead`): eureka.json, home.json and plans.json are answered from the version that `webwriter` made for this poll, on no lane: a
  page that is being built holds nobody up. With the store off too.
- **Whose page.** Requests say for whom they are (`webpeople.viewing`, per thread): the lane reads for the same person, and what is shared or kept
  here has that person in its key.
- `STATE` says "ok" on every page made from the tables: the bar goes with the first one."""
import json
import queue
import threading
import time
import urllib.parse
from collections import OrderedDict

from . import boardrows, tasks, watch_round, webcache, webpeople, webwriter

STATE, AS_OF = "X-Ccbridge-Store", "X-Ccbridge-As-Of"     # "ok" or the sentence, percent-encoded; the kept page's time (epoch seconds)
AHEAD = 1.2                     # s from a request to the build for the next one: pages poll every 2.5 to 5 s, a build takes under 1 s
KEPT = 32                       # pages remembered (a map or a plan each its own)
_last, _values, _guard = OrderedDict(), {}, threading.Lock()           # address -> (its body, made at); `kept`


class _Call:
    def __init__(self, make, page, then=None):
        self.make, self.page, self.then, self.done = make, page, then, threading.Event()
        self.value = self.error = None
        self.who = webpeople.viewer()                          # the lane is another thread: it reads for the same person

    def go(self):
        try:
            with webpeople.viewing(self.who), boardrows.page() if self.page else watch_round.listing():
                self.value = self.make()
            if self.then is not None:
                self.then(self.value)
        except BaseException as e:  # noqa: BLE001 - raised again where it was asked for (SystemExit: a broken config)
            self.error = e
        finally:
            self.make = self.then = None
            self.done.set()


class Lane:
    def __init__(self, name):
        self.name, self._lock, self._waiting = name, threading.Lock(), {}
        self._calls, self._thread = queue.SimpleQueue(), None

    def run(self, make, key=None, page=True):
        if getattr(threading.current_thread(), "lane", None):  # a page that needs another one, whatever its lane: a part of this page, and no lane waits for another
            if not page:
                return make()
            with boardrows.page():
                return make()
        call = self.post(make, key, page)
        call.done.wait()
        if call.error is not None:
            raise call.error.with_traceback(None)
        return call.value

    def post(self, make, key=None, page=True, then=None):
        """Order it and do not wait: -> its call. `then(value)`: on the lane, once the page is whole (never when the store failed in it)."""
        key = None if key is None else (webpeople.viewer(), key)
        with self._lock:
            call = self._waiting.get(key) if key is not None else None
            if call is None:
                call = _Call(make, page, then)
                if key is not None:
                    self._waiting[key] = call
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._loop, name=f"board-{self.name}", daemon=True)
                    self._thread.start()
                self._calls.put((key, call))
        return call

    def _loop(self):
        threading.current_thread().lane = self
        while True:
            key, call = self._calls.get()
            if call is None:
                key.set()
                return
            with self._lock:                                   # who comes from now on may have seen a newer change: the next build
                if self._waiting.get(key) is call:
                    del self._waiting[key]
            call.go()

    def stop(self):
        """End the thread, its store connection first (tests)."""
        with self._lock:
            th, self._thread = self._thread, None
        if th is None or not th.is_alive():
            return

        def close():
            if tasks.on():
                from . import store
                store.close()
        end = threading.Event()
        self._calls.put((None, _Call(close, False)))
        self._calls.put((end, None))
        end.wait(10)


LANES = PAGES, PANES, CLICKS, LOOKS, MAP = tuple(Lane(n) for n in ("pages", "panes", "clicks", "looks", "map"))


def run(make, key=None, lane=PAGES, page=True):
    """`make()`; store on: on the lane's thread, as one page (`boardrows.page`: raises `store.StoreError` when the store did not answer).
    `page=False`: a list whose rows are live processes, the store only gives their names: it shows without them,
    after at most a page's limit (`watch_round.listing`)."""
    return lane.run(make, key, page) if tasks.on() else make()


def kept(key, make):
    """`make()`; while the store is away its last value (none yet: raises)."""
    if not tasks.on():
        return make()
    from . import store
    key = (webpeople.viewer(), key)
    try:
        with boardrows.page():
            value = make()
    except store.StoreError:
        with _guard:
            if key in _values:
                return _values[key][0]
        raise
    with _guard:
        _values[key] = (value, time.time())
    return value


def kept_last(key):
    """(the last value of `kept`, made at) or None."""
    with _guard:
        return _values.get((webpeople.viewer(), key))


def down(why, at=None):
    """The headers of an answer without the store."""
    text = urllib.parse.quote(" ".join(str(why).split()))
    return ((STATE, text), ("Cache-Control", "no-store")) + (((AS_OF, f"{at:.0f}"),) if at else ())


def answer(address, make, off=None):
    """-> (status, body, headers) of the page at `address`. `make()` -> (status, body), itself through `run` where it asks the store.
    `off()` -> (the body to give without the store, made at) or None: the caller keeps it; default: the last one of this address."""
    if not tasks.on():
        return (*make(), ())
    from . import store
    address = address and (webpeople.viewer(), address)
    try:
        st, body = make()
    except store.StoreError as e:
        with _guard:
            body, at = _last.get(address, (None, None))
        if off is not None:
            body, at = off() or (None, None)
        if body is None:
            return 503, json.dumps({"error": str(e), "store": "down"}, ensure_ascii=False).encode("utf-8"), down(e)
        return 200, body, down(e, at)
    if st == 200 and off is None:
        remember(address, body)
    elif st in (403, 404):
        drop(address)
    return st, body, ((STATE, "ok"),)


class Refused(Exception):
    """A build that ended with another status than 200: said to the request, never kept."""


def ahead(root, address, person, make):
    """(200, body) of a page that `webwriter` makes ahead of the next poll, for `person`; before that, and without the writer, made now.
    `make()` -> (status, body). Raises what `make` raises."""
    key = (str(root), address)
    if not webwriter.ENABLED:
        return run(make, key)
    flight = webcache.Flight()

    def build():                                               # on the writer's thread too: it reads for the same person
        with webpeople.viewing(person):
            st, body = run(make, key)
        if st != 200:
            raise Refused(st, body)
        return body if isinstance(body, webcache.Encoded) else webcache.Encoded(body)
    try:
        return 200, webwriter.writer(root, person, lambda: flight.get(build), page=address, lead=AHEAD).body()
    except Refused as e:
        return e.args


def remember(address, body):
    with _guard:
        _last.pop(address, None)
        _last[address] = (body, time.time())
        while len(_last) > KEPT:
            _last.popitem(last=False)


def drop(address):
    """The store answered that this page is closed to the reader, or gone: an outage does not open it again."""
    with _guard:
        _last.pop(address, None)


def last(address):
    """(body, made at) or None."""
    with _guard:
        return _last.get(address)


def forget():
    """Tests: another home."""
    from . import webclicks              # late: it imports this module
    webclicks.forget()
    with _guard:
        _last.clear()
        _values.clear()
    for lane in LANES:
        lane.stop()
