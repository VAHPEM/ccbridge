# -*- coding: utf-8 -*-
"""What `board` / `tick` print by default: only what the reader can act on (`--all`: the old full output).

- NEEDS YOU drops `merge_done` items (nothing to do; `merge status` and the watch event keep them);
- items of a task or plan whose owner (`orch_owner.effective_owner`) is ANOTHER known orchestrator that is alive (a
  pane identity whose PTY host lives, an app seen within `orphan_app_silence_min`) collapse into one line
  `N item(s) of other orchestrators: ccbridge board --all` (rules: never act on another orchestrator's tasks).
  Kept in full: the caller's own, no or unknown owner, orphans, system items (token audit, goals, REQs, recover,
  panes). The caller unknown, or any lookup failing: the item is shown (fail open, never hidden by an error);
- finished task rows: only those finished in the last `DONE_RECENT_MIN` minutes, at most `DONE_MAX`.
Only the text changes: the items (watch's events, tick's wake-up) stay whole. The CLI sets the view (`view`); every
other caller (watch, tests, the library) gets the old full text."""
import contextlib
import time

from . import config, orch_comm, orch_ident, orch_owner, tasks

DONE_RECENT_MIN = 30
DONE_MAX = 3
OTHERS_LINE = "  {n} item(s) of other orchestrators: ccbridge board --all"
TASK_KINDS = (None, "merge")    # item kinds of a task (its id is the task id); every other kind is a system item
_VIEW = [(False, True)]         # (quiet, rows) of the board text being built: a stack, the last one counts


@contextlib.contextmanager
def view(quiet=False, rows=True):
    """Within: `orch_board` builds its text quiet (only what the reader acts on) and with / without task rows."""
    _VIEW.append((bool(quiet), bool(rows)))
    try:
        yield
    finally:
        _VIEW.pop()


def current():
    """-> (quiet, rows) for the board text being built."""
    return _VIEW[-1]


def done_rows(final, include_done):
    """The finished tasks (`final`: every one, creation order) the board lists: none without rows; quiet: by finish
    time (`recent_done`); else the last `--done` created, as before."""
    quiet, rows = current()
    if not rows or not include_done:
        return []
    return recent_done(final, include_done) if quiet else final[-include_done:]


def recent_done(done, include_done=DONE_MAX, now=None):
    """Of every finished task: those finished in the last DONE_RECENT_MIN minutes, the newest by finish time (at most
    DONE_MAX and `--done`), oldest first. Chosen by finish time, never by creation order (review F2)."""
    now = time.time() if now is None else now
    keep = [(orch_owner.epoch(t.data.get("finished") or "") or 0, i, t) for i, t in enumerate(done)]
    keep = sorted(k for k in keep if now - k[0] <= DONE_RECENT_MIN * 60)
    n = min(int(include_done or 0), DONE_MAX)
    return [t for _, _, t in keep[-n:]] if n > 0 else []


def is_merge_done(item):
    """The merge is all the item says: one that also carries e.g. "main is red outside the box" (`mergeq_outside.add_items`) is shown."""
    signals = item.get("signals") or ()
    return item.get("kind") == "merge" and bool(signals) and all(str(s).startswith("merge:done:") for s in signals)


class Owners:
    """Who owns an item's task, and is that another live orchestrator? Lazy: pane hosts / statuses read once."""

    def __init__(self, me, cfg):
        self.me, self.cfg, self._hosts, self._seen = me, cfg, None, None

    def other(self, item):
        if item.get("kind") not in TASK_KINDS:
            return False
        try:
            return self.whose(tasks.resolve(item["id"])) == "other"
        except Exception:  # noqa: BLE001 - an owner we cannot read: show the item
            return False

    def whose(self, t):
        """Task `t`'s owner as the caller sees it: "mine", "other" (another person's, or another live orchestrator's)
        or "free" (unknown, none, not known alive, `/eureka`). Raises what it cannot read."""
        o = orch_owner.effective_owner(t)
        if orch_ident.person_of(o) != orch_ident.person_of(self.me):
            return "other"
        if str(o).endswith("/eureka"):  # review F1: a --req task's item that reached NEEDS YOU is the reader's
            return "free"               # (orch_board already gated it by its REQ), never "another orchestrator"
        if o == self.me:
            return "mine"
        return "other" if o and orch_ident.valid(o) and self._alive(o) else "free"

    def _alive(self, o):
        if orch_ident.is_app(o):
            if self._seen is None:
                self._seen = orch_comm.statuses()
            last = orch_owner.last_seen(o, None, self._seen)
            return last is not None and time.time() - last <= float(self.cfg.get("orphan_app_silence_min", 60)) * 60
        if self._hosts is None:
            self._hosts = orch_owner.pane_hosts()
        return self._hosts.get(o) is True             # gone or "could not look": not known alive, shown


def acted_on(items, cfg):
    """The items whose line the quiet text shows (`needs_you`), for the caller."""
    me = orch_ident.identity()
    owners = Owners(me, cfg) if orch_ident.valid(me) else None
    return [i for i in items if not is_merge_done(i) and not (owners and owners.other(i))]


def needs_you(pairs, cfg=None, me=None):
    """[(line, item)] of NEEDS YOU -> the lines the reader can act on (+ the collapsed line of other owners)."""
    if me is None:
        try:
            me = orch_ident.identity()
        except Exception:  # noqa: BLE001 - who we are unknown: fail open
            me = orch_ident.UNKNOWN
    owners = Owners(me, cfg if cfg is not None else config.load()) if orch_ident.valid(me) else None
    out, others = [], 0
    for line, item in pairs:
        if is_merge_done(item):
            continue
        if owners is not None and owners.other(item):
            others += 1
            continue
        out.append(line)
    if others:
        out.append(OTHERS_LINE.format(n=others))
    return out
