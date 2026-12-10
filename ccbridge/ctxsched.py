# -*- coding: utf-8 -*-
"""pane_ctx_restart schedules: a key's value may be {"YYYY-MM-DD": tokens | false} keyed by the pane-day.
Pure helpers (no ccbridge imports): `config` validates with `bad_key`, `termctxrestart.threshold` resolves with
`pane_day`. Standard library only."""
import datetime
import re
import time


def pane_day(now, start_hour):
    """The pane-day (ISO date) of `now`: epoch seconds, a datetime (naive local), or None = now; the local
    date after subtracting `start_hour` hours (05:59 belongs to the previous day)."""
    if not isinstance(now, datetime.datetime):
        now = datetime.datetime.fromtimestamp(time.time() if now is None else now)
    return (now - datetime.timedelta(hours=start_hour)).date().isoformat()


def _day(d):
    if not isinstance(d, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d):
        return False
    try:
        datetime.date(*map(int, d.split("-")))
        return True
    except ValueError:
        return False


def bad_key(pc, floor):
    """The first key of a pane_ctx_restart object with a bad value ("" if `pc` is no object, None if all fine):
    false, whole tokens >= `floor`, or a non-empty {"YYYY-MM-DD": false | tokens} schedule."""
    def ok(v):
        return v is False or (type(v) is int and v >= floor)
    for k, v in pc.items():
        if not (all(_day(d) and ok(x) for d, x in v.items()) and v if isinstance(v, dict) else ok(v)):
            return k
    return None
