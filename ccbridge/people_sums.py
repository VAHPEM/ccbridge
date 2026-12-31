# -*- coding: utf-8 -*-
"""What a person's own program (`person_runner`) counts in its home for the People page and its alerts, once the core has an account of its own and cannot look
there (docs/design/STORE.md 3.2, "Sums"). Only while the core is on, and only while more than one person is known.

- Every `EVERY` s `now`: which of this person's running jobs are near their plan's limit, how full the home's disk is. Every `USE_EVERY` s `use`: tokens and
  list price by day, repository and model for each window of the page, tokens by hour (the spike's base), price and questions of each change. The counts are
  `people_tokens`' and `people_card`'s, so they are the ones the board makes where it can read the home. Never a text, a path or a session's name.
- They go through the door (`store_sums.hand_in`), which replaces what was there: a restart, or the same count twice, adds nothing.
- The core has no screen: what its alerts say is shown and sent on from here, once each (`run/people-told.json` has the last number)."""
import os
import re
import sys
import threading
import time
import hashlib

from . import boardpeople, boardrows, boardsock, config, corehome, jobs, orch_ident, people_alerts, people_card, people_tokens, store_sums, termnotify, usage_people, webpeople

EVERY, USE_EVERY = 60.0, 300.0
OLDEST = 86400.0                        # s: a notice older than that is not shown any more


def _name(s):
    """A repository's or a model's name as it may leave the home: never a path (a local model may be called by its file)."""
    s = re.split(r"[/\\]", str(s or "").rstrip("/\\"))[-1]
    return "".join(c if c.isprintable() else "-" for c in s)[:80]


def _rows(into, me, now, days):
    """[[day, repository's id, name, model, input, cache write, cache read, output, usd or None]] of `me`."""
    by = {}
    for pid, rid, name, model, day, c, usd in people_tokens.parts(into, now, days):
        if pid == me:
            rid, name = ("?" if rid.startswith("?") else rid), _name(name)
            row = by.setdefault((day, rid, name, _name(model), usd is None), [0, 0, 0, 0, None if usd is None else 0.0])
            row[:4] = [a + int(b) for a, b in zip(row, c)]
            row[4] = None if usd is None else row[4] + usd
    if len(by) > store_sums.ROWS:                       # more than the door takes: the repositories become one, the sums stay
        less = {}
        for (day, _, _, model, bare), v in by.items():
            row = less.setdefault((day, "", "other", model, bare), [0, 0, 0, 0, None if bare else 0.0])
            row[:] = [None if a is None else a + b for a, b in zip(row, v)]
        by = less
    return [[*k[:4], *v[:4], None if v[4] is None else round(v[4], 6)] for k, v in sorted(by.items())]


def use(me, now):
    """The document `use` of `me`, counted now."""
    from . import people_doc
    with webpeople.viewing(me):
        into, recs, root = people_tokens.gather(now, max(people_doc.DAYS), me)
        whose = usage_people._Whose(recs)
        return {"at": now, "rows": {str(d): _rows(into, me, now, d) for d in people_doc.DAYS},
                "hours": {str(n): int(v) for n, v in people_tokens.hours(into, now, people_alerts.BASE + 1 / 24).get(me, {}).items() if v and n < store_sums.HOURS},
                "changes": dict(sorted(people_card.figures(recs, root, whose.of, now, me).items())[-store_sums.CHANGES:])}


def now_(me, now):
    """The document `now` of `me`."""
    runs, waits, _ = people_alerts._live(now)
    limits = {(acc, True, None, int(until or 0)) for pid, acc, until in waits if pid == me}
    for acc, used, reset in people_alerts.near([(acc, run) for pid, acc, run in runs if pid == me], now):
        limits.add((acc, False, used, reset))
    st = os.statvfs(config.home())
    used, there = st.f_blocks - st.f_bfree, st.f_blocks - st.f_bfree + st.f_bavail
    return {"at": now, "limits": [[_mark(acc), *rest] for acc, *rest in sorted(limits, key=str)][:store_sums.LIMITS],
            "disk": [os.stat(config.home()).st_dev, min(100, used * 100 // there) if there else 0]}


def _mark(account):
    """Which plan it is, without its name."""
    return hashlib.sha256(account.encode("utf-8", "replace")).hexdigest()[:12] if account else ""


def _file():
    return boardsock.run_dir() / "people-told.json"


def show(post=None, now=None):
    """What the core's alerts said since the last look: written down before the first one is shown, so a crash repeats none. -> the texts."""
    d, now = jobs.read_json(_file(), {}), time.time() if now is None else now
    had = d.get("n") if isinstance(d, dict) and type(d.get("n")) is int and d["n"] >= 0 else 0
    newest, got = store_sums.notices(had)
    if newest < had:                                    # another store: its numbers begin anew
        newest, got = store_sums.notices(0)
    if newest != had:
        jobs.write_json(_file(), {"n": newest})
    texts = [text for _, at, text in got if now - at < OLDEST] if termnotify.enabled() else []
    for text in texts:
        (post or termnotify.post)(termnotify.osascript, text, "#/people")
    return texts


class Round:
    def __init__(self):
        self.use_at, self.said = None, set()

    def _try(self, name, make):
        """One part that fails keeps the others going; one line per failing streak."""
        try:
            out = make()
            self.said.discard(name)
            return out
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the thread goes on
            if name not in self.said:
                print(f"people_sums: {name}: {type(e).__name__}: {' '.join(str(e).split())[:300]}", file=sys.stderr, flush=True)
            self.said.add(name)
            return None

    def round(self, now=None):
        now = time.time() if now is None else now
        if not corehome.is_person():
            return
        me = boardpeople.own()
        if me == orch_ident.UNKNOWN or not boardpeople.several(me):
            return
        taken = self._try("limits", lambda: store_sums.hand_in("now", now_(me, now)))
        self._try("notices", show)
        if taken and (self.use_at is None or not 0 <= now - self.use_at < USE_EVERY):
            self.use_at = now
            self._try("tokens", lambda: store_sums.hand_in("use", boardrows.whole(use)(me, now)))


def start(done, every=EVERY):
    """The thread of `person_runner`; it ends when `done` is set."""
    r = Round()

    def loop():
        while not done.wait(every):
            r._try("round", r.round)
    threading.Thread(target=loop, name="people-sums", daemon=True).start()
