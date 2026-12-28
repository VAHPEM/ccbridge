# -*- coding: utf-8 -*-
"""The board server's thread beside the store (docs/design/STORE.md 2.2 "live board", 3.1; config `store` on only):

- **Each second** it takes in the spool (`store_spool.take`; nothing waits: one listing).
- **`LISTEN events`** on a connection of its own. A signal says only that something changed (its text is the event's kind, no row and no
  name). Then the runs writer builds at once and `public/*.json` is written, at most once in `GAP` s: a burst is one round. Of the tasks' files
  only those of a task that changed (`store_board.revisions`); a job's line of what it does now (`now`) is in none of them.
- **A lost signal costs at most `EVERY` s**: then the lists are read again anyway, and the file of every open task and of each that changed is written, an
  ended one's too. So they are after each connect; at the first the files say themselves from which state of the rows they are (`store_public.behind`).
- **No server**: one try a second, no more; the pages say it themselves (`boardpages`). Each failure is one line in the server's log per outage."""
import select
import sys
import threading
import time

from . import boardrows, store, store_public, store_spool, webwriter

EVERY = 30.0                    # s between two readings without a signal
TICK = 1.0                      # s: the spool; a try to connect
GAP = 1.0                       # s between two rounds of `public/`


class Live:
    def __init__(self, changed=None):
        """`changed(everything)`: after a signal (False), after a connect and every `EVERY` s (True)."""
        self.changed, self._revs = changed or self._changed, None          # None: what the files show is asked of them (`behind`)
        self._conn, self._due, self._ran, self._whole, self._stop, self._said = None, True, 0.0, -EVERY, threading.Event(), set()
        self.rounds = 0                         # `changed` calls that succeeded (tests)

    # --- one second
    def step(self, tick=None):
        """Wait up to `tick` for a signal, then do what is due."""
        tick = TICK if tick is None else tick
        if self._conn is None and not self._open():
            self._stop.wait(tick)
        elif self._heard(tick):
            self._due = True
        self._try("the spool", self._spool)
        now = time.monotonic()
        every = now - self._whole >= EVERY
        if self._conn is not None and (self._due or every) and now - self._ran >= GAP:
            self._due, self._ran = False, now           # before the reading: a signal during it counts for the next one
            if self._try("public/*.json", lambda: self.changed(every)):
                self.rounds += 1
                self._whole = now if every else self._whole
            else:
                self._due = True

    def _open(self):
        def connect():
            c = store.open_connection("factory_read", wait=0)
            try:
                store.check_version(store.version_of(c))
                c.set_session(readonly=True, autocommit=True)
                c.cursor().execute("LISTEN events")
            except BaseException:
                c.close()
                raise
            self._conn, self._due, self._whole = c, True, -EVERY         # what was said meanwhile nobody heard: read the lists again
        return self._try("the live connection", connect)

    def _heard(self, tick):
        c, pg = self._conn, store.client()
        try:
            c.poll()                            # what came while this thread was busy lies in no socket any more
            if not c.notifies:
                until = time.monotonic() + (min(tick, max(0.0, self._ran + GAP - time.monotonic())) if self._due else tick)
                while not c.notifies and (left := until - time.monotonic()) > 0 and not self._stop.is_set():
                    if select.select([c], [], [], left)[0]:
                        c.poll()
            kinds, c.notifies[:] = {n.payload for n in c.notifies}, []
            if kinds:
                webwriter.wake_all()
            return bool(kinds - {"now"})
        except (pg.Error, OSError, ValueError) as e:
            self._say("the live connection", e)
            self._close()
            return False

    @staticmethod
    def _spool():
        later = store_spool.take()["later"]
        if later:
            raise store.StoreError(later)

    def _try(self, what, do):
        try:
            do()
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the thread goes on: it tries again in a second
            self._say(what, e)
            return False
        self._said.discard(what)
        return True

    def _say(self, what, e):
        if what not in self._said:
            self._said.add(what)
            try:
                sys.stderr.write(f"store: {what}: {type(e).__name__}: {' '.join(str(e).split())[:300]}\n")
                sys.stderr.flush()
            except (OSError, ValueError):
                pass

    def _close(self):
        c, self._conn = self._conn, None
        if c is not None:
            try:
                c.close()
            except store.client().Error:
                pass

    def _changed(self, everything):
        from . import corehome, store_board
        if corehome.is_core():              # no worker runs in this home: each person's program writes the files of theirs (`store_public.keep`)
            return
        with boardrows.page():              # a server that goes away in the middle: no half list
            revs = store_board.revisions()
            new = {i for i, v in revs.items() if self._revs.get(i) != v} if self._revs is not None else store_public.behind(revs)
            store_public.write(None if everything else new, new, revs)
        self._revs = revs                   # only now: what a failed round did not write is new for the next one

    # --- the thread
    def run(self):
        try:
            while not self._stop.is_set():
                began = time.monotonic()
                self.step()
                if self._conn is None:          # never faster than a try a second, whatever fails
                    self._stop.wait(max(0.0, TICK - (time.monotonic() - began)))
        finally:
            self._close()
            store.close()

    def stop(self):
        self._stop.set()


_live = None


def start():
    """The one thread of the board server. -> Live"""
    global _live
    if _live is None:
        _live = Live()
        threading.Thread(target=_live.run, name="store-live", daemon=True).start()
    return _live
