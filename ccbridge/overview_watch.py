# -*- coding: utf-8 -*-
"""The Overview pane's wake (`ccbridge overview watch`, for Monitor) and the desktop notification of the Overview feed
(docs/overview.md "Contract: feed").

Watch (`--once`: exits 0 right after its first line): each round `overview_feed.build()`; events of a wake kind whose
id is not in the cursor's `seen` are pending. Nothing pending: 0 lines (no wake, no tokens). A WAKE_NOW one (needs Ve,
an incident) pending: one line at once. Only WAKE_BATCH ones (stages completed): one line when `overview_batch_min`
minutes passed since the last line, else they wait. Every other kind never wakes and never holds a line back (it
stays in `ccbridge overview`). A printed line marks every pending event seen and keeps them as the cursor's `last`
(`ccbridge overview --new` prints them: `covered`). The cursor `~/.ccbridge/overview/watch.json` (single writer: the
watch, one per machine by the flock on `watch.lock`) is written atomically before the line is printed; the first start
(no cursor) takes every current event as seen. Config `store` "on": the cursors are rows of `cursors` (`<person>/overview-watch`,
`<person>/overview-notified`); the watch's moves after its line was printed, so a kill in between tells it once more (`watch.lock` stays a
file).

Notification: `notify_round` (the board server's `termnotify` loop, so it works without the pane) posts one
`Overview: <text>` per event of a NOTIFY kind not in `notified.json` (single writer: that thread); its first run takes
the current ones as notified. Off when `overview_notify` or `term_notify` is false (events of that time are marked,
never posted later). Standard library only."""
import fcntl
import os
import sys
import time

from . import config, jobs, overview_feed, store, termnotify, watch_round

LINE_MAX = 240
ERROR_MAX = 10                  # failing rounds in a row before the watch gives up (exit 1), like `ccbridge watch`
SEEN_MAX = 500                  # ids kept in a cursor
MIN_KEYS = ("overview_batch_min", "overview_event_hours", "overview_events_max", "overview_relay_max_age_min")


class AlreadyRuns(Exception):
    pass


def check_config(cfg):
    """config.validate: the `overview_*` numbers whole and >= 1, `overview_notify` true / false, a model name."""
    for key in MIN_KEYS:
        v = cfg.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise SystemExit(f"ccbridge: {key} must be a whole number >= 1")
    if not isinstance(cfg.get("overview_notify"), bool):
        raise SystemExit("ccbridge: overview_notify must be true or false")
    if not isinstance(cfg.get("overview_model"), str) or not cfg["overview_model"].strip():
        raise SystemExit("ccbridge: overview_model must be a model name")


def _get(cfg, key):
    v = (cfg or {}).get(key, config.DEFAULTS.get(key))
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else config.DEFAULTS[key]


def odir():
    """~/.ccbridge/overview (created 0700; never under the suite's real home)."""
    d = config.refuse_forbidden_home("Overview state") / "overview"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def _rows():
    """Store on: the module `store_kv`; off: None."""
    from . import tasks
    if tasks.on():
        from . import store_kv
        return store_kv


def _read(path, name=None):
    """The cursor in the file `path`, or in the store's row `name`; None: none yet."""
    d = _rows().cursor(_rows().mine(name))["doc"] if name else jobs.read_json(path, None)
    return d if isinstance(d, dict) and d.get("v") == 1 and isinstance(d.get("ids", d.get("seen")), list) else None


def _ids(events):
    return [e["id"] for e in events]


def _keep(ids):
    return list(dict.fromkeys(ids))[-SEEN_MAX:]


# --- one watch per machine ------------------------------------------------------------------------------------------------
def lock():
    """The exclusive flock on watch.lock (held while the returned file stays open; the kernel drops it at exit).
    AlreadyRuns(pid) when another watch holds it."""
    p = odir() / "watch.lock"
    fh = open(p, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.seek(0)
        pid = fh.read().strip()[:20]
        fh.close()
        raise AlreadyRuns(pid or "?")
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


# --- the watch ------------------------------------------------------------------------------------------------------
GROUPS = (("needs Ve", ("needs_ve",)), ("incident", overview_feed.SEVERE),
          ("stage done", overview_feed.WAKE_BATCH))
NEW_CMD = "ccbridge overview --new"
WATCH, NOTIFIED = "overview-watch", "overview-notified"         # store on: the readers' names


def ordered(events):
    """Needs Ve first, then incidents, then completed stages; newest first inside each."""
    rank = {k: i for i, (_w, kinds) in enumerate(GROUPS) for k in kinds}
    return sorted(events, key=lambda e: (rank.get(e["kind"], len(GROUPS)), -e["ts"], e["id"]))


def line_of(pending):
    """`overview: <a> needs Ve, <b> incident, <c> stage done: <first text>; read: ccbridge overview --new`,
    <= LINE_MAX; the first text is the newest of the most urgent group."""
    counts = [sum(e["kind"] in kinds for e in pending) for _w, kinds in GROUPS]
    first = ordered(pending)[0]
    head = "overview: " + ", ".join(f"{n} {w}" for n, (w, _k) in zip(counts, GROUPS)) + ": "
    tail = f"; read: {NEW_CMD}"
    room = LINE_MAX - len(head) - len(tail)
    t = " ".join(str(first["text"]).split())
    return head + (t if len(t) <= room else t[:room - 3] + "...") + tail


def covered(path=None):
    """The events the last printed line covered (the cursor's `last`, most urgent first); None: no line yet."""
    cur = _read(path or (odir() / "watch.json"), None if path or not _rows() else WATCH)
    last = cur.get("last") if cur else None
    return [e for e in last if isinstance(e, dict)] if isinstance(last, list) else None


class Watch:
    """The wake rule over a cursor file. `build(now)` -> the feed dict (tests: a fake)."""

    def __init__(self, cfg=None, build=None, path=None):
        self.cfg = cfg if cfg is not None else config.load()
        self.build = build or (lambda now: overview_feed.build())
        self.path = path or (odir() / "watch.json")
        self.row = WATCH if path is None and _rows() else None
        self.cur, self.owed = _read(self.path, self.row), False     # owed: printed, the row not moved yet
        self.pending = {}               # id -> event of a wake kind: seen in a build, not yet in a line

    def save(self):
        if self.row:
            self.owed = True
        else:
            jobs.write_json(self.path, self.cur)

    def printed(self):
        """Store on: the last line is out, so the cursor moves. One that could not be moved is tried again each round."""
        if self.owed:
            _rows().move(_rows().mine(self.row), lambda cur: dict(cur, doc=self.cur))
            self.owed = False

    def round(self, now):
        """-> the line to print (then call `printed`), or None (nothing new to wake for, or completed stages waiting for the batch)."""
        self.printed()
        events = self.build(now).get("events") or []
        if self.cur is None:            # first start: the backlog counts as seen
            self.cur = {"v": 1, "last_wake": 0, "seen": _keep(_ids(events)), "started": now}
            self.save()
            self.printed()
            return None
        seen = set(self.cur["seen"])
        wake = overview_feed.WAKE_NOW + overview_feed.WAKE_BATCH
        for e in events:
            if e["id"] not in seen and e.get("kind") in wake:
                self.pending.setdefault(e["id"], e)
        if not self.pending:
            return None
        pend = list(self.pending.values())
        last = float(self.cur.get("last_wake") or 0)
        now_kind = any(e["kind"] in overview_feed.WAKE_NOW for e in pend)
        if not now_kind and now - last < _get(self.cfg, "overview_batch_min") * 60:
            return None
        line = line_of(pend)
        self.cur = dict(self.cur, last_wake=now, seen=_keep(self.cur["seen"] + _ids(pend)),
                        last=ordered(pend)[:SEEN_MAX], last_line=line)
        self.save()
        self.pending = {}
        return line


def watch(cfg, *, interval=30.0, rounds=None, out=None, sleep=time.sleep, clock=time.time, build=None,
          once=False, starter=None):
    """The loop (lock already held). -> exit code: 0 when the rounds ran out or `starter` (`watch_round.Starter`; None:
    not looked at) is gone, before the next round moves the cursor (`once`: right after the first event line;
    the cursor already marks it seen), 1 after ERROR_MAX failing rounds. A store that is down is said once and ends nothing."""
    out = out or (lambda line: (print(line), sys.stdout.flush()))
    w, errors, n, down = None, 0, 0, False
    while True:
        n += 1
        if starter is not None and starter.ends(out, "overview watch"):     # before this round moves the cursor
            return 0
        line = None
        try:
            with watch_round.one():
                w = w or Watch(cfg, build=build)
                line = w.round(clock())
            errors = 0
            if line:
                out(line)
                w.printed()
            down = False
        except store.Down as e:
            if not down:
                out(" ".join(f"watch: {e}".split())[:LINE_MAX])
            down = True
        except Exception as e:  # noqa: BLE001 - a transient read error must not silence the Monitor
            errors += 1
            out(" ".join(f"watch: error: {type(e).__name__}: {e}".split())[:LINE_MAX])
            if errors >= ERROR_MAX:
                out(f"watch: {ERROR_MAX} failing rounds in a row, giving up")
                return 1
        if once and line:
            return 0
        if rounds is not None and n >= rounds:
            return 0
        sleep(interval)


# --- desktop notification -------------------------------------------------------------------------------------------
def _mark(path, row, doc):
    if row:
        _rows().move(_rows().mine(row), lambda cur: dict(cur, doc=doc))
    else:
        jobs.write_json(path, doc)


def notify_round(cfg, now, run=None, build=None, path=None):
    """One `termnotify.post` per new event of a NOTIFY kind; the first run marks the current ones notified, and so
    does a round with notifications off (off = not notified, never deferred to when they come back on).
    -> the texts posted."""
    off = (cfg or {}).get("overview_notify", True) is False or (cfg or {}).get("term_notify", True) is False
    events = [e for e in (build or (lambda t: overview_feed.build()))(now).get("events") or ()
              if e.get("kind") in overview_feed.NOTIFY]
    row = NOTIFIED if path is None and _rows() else None
    path = path or (odir() / "notified.json")
    st = _read(path, row)
    if st is None:
        _mark(path, row, {"v": 1, "ids": _keep(_ids(events)), "started": now})
        return []
    done = set(st["ids"])
    new = [e for e in sorted(events, key=lambda e: e["ts"]) if e["id"] not in done]
    if not new:
        return []
    _mark(path, row, dict(st, ids=_keep(st["ids"] + _ids(new))))     # first: a crash never repeats a post
    if off:
        return []
    sent = []
    for e in new:
        msg = termnotify._CTRL.sub("", f"Overview: {e['text']}")[:overview_feed.TEXT_MAX + 10]
        termnotify.post(run or termnotify.send, msg)
        sent.append(msg)
    return sent


class Round:
    """`termnotify.start_loop`'s round object for the Overview notification: a build at most every EVERY s (the
    loop ticks every 5 s; the watch's own pace is 30 s)."""
    EVERY = 30.0

    def __init__(self, clock=time.monotonic):
        self.clock, self.last = clock, None

    def round(self):
        now = self.clock()
        if self.last is not None and now - self.last < self.EVERY:
            return
        self.last = now
        try:
            cfg = config.load()
        except SystemExit:              # a broken config.json: no Overview notification this round (the loop lives)
            return
        notify_round(cfg, time.time())
