# -*- coding: utf-8 -*-
"""Sign-ins and administrator grants for the People page, from the one file config `people_events` names. The host writes it (docs/design/APP-ONLY.md, "The
People page": the format), because the system's journal of another person is closed to ccbridge. It is another program's output: only fields of
the right type and size are taken, control characters go, and a line that is broken hides no other. A file that somebody but root and the
board's own account could have written is refused whole: the page says so and shows nothing of it."""
import json
import math
import os
import stat
import time

from . import termnotify, webparts

KINDS = ("sign-in", "grant", "grant-end")
TAIL = 1 << 20                  # bytes read, from the end
LINE = 4096
TEXT = 200
SHOWN = 50                      # rows of one person, the newest
AHEAD = 300                     # s that the host's clock may be before this one


class Refused(Exception):
    """The file is not read; the text says why."""


def _safe(st, what):
    if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
        raise Refused(f"{what} could be written by others: nothing of it is shown")


def _tail(path):
    """The last `TAIL` bytes, whole lines. Refused / OSError."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with open(fd, "rb") as fh:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused("the file of config people_events is no plain file: nothing of it is shown")
        _safe(st, "the file of config people_events")
        _safe(os.stat(os.path.dirname(path)), "the folder of the file of config people_events")
        fh.seek(max(0, st.st_size - TAIL))
        data = fh.read(TAIL)
    return data.partition(b"\n")[2] if st.st_size > TAIL else data


def _at(v):
    if type(v) in (int, float):
        return float(v) if math.isfinite(v) else None
    return webparts.parse_ts(v) if isinstance(v, str) and len(v) <= 40 else None


def _word(v):
    """`v` as one line that hides nothing, "" for None; None: no text of the right size."""
    if v is None:
        return ""
    return termnotify._CTRL.sub(" ", v).strip() if isinstance(v, str) and len(v) <= TEXT else None


def names(people, own=None):
    """{name in the file: person} of `people`'s rows (`store_people.people`): the Linux accounts before the ids, because the host knows only accounts. So a
    name that is one person's account and another's id is the account's. `own`: (person, account) of the one whose home this is, where no row has it."""
    out = {p["id"]: p["id"] for p in people}
    if own:
        out[own[1]] = own[0]
    out.update({p["account"]: p["id"] for p in people if p["account"]})
    return out


def _event(line, who, now):
    if not line.strip():
        return None
    if len(line) > LINE:
        raise ValueError
    d = json.loads(line)
    if not isinstance(d, dict) or d.get("kind") not in KINDS or not isinstance(d.get("person"), str) or d["person"] not in who:
        raise ValueError
    at, what, src = _at(d.get("at")), _word(d.get("what")), _word(d.get("from"))
    if at is None or not 0 < at <= now + AHEAD or None in (what, src):
        raise ValueError
    return who[d["person"]], {"at": int(at), "kind": d["kind"], "what": what, "from": src}


def read(path, who, now=None, days=30):
    """({person: [event], the newest first, `SHOWN` at most}, lines that could not be read, why there is nothing at all or None). `who`:
    `names`; a line about a name that is not in it is counted with those that could not be read."""
    now = time.time() if now is None else now
    if not path:
        return {}, 0, "no file of sign-ins and grants is set (config people_events)"
    try:
        data = _tail(path)
    except Refused as e:
        return {}, 0, str(e)
    except OSError as e:
        return {}, 0, f"the file of config people_events cannot be read ({type(e).__name__})"
    out, bad = {}, 0
    for line in data.split(b"\n"):
        try:
            got = _event(line, who, now)
        except (ValueError, RecursionError, OverflowError):
            bad += 1
            continue
        if got and got[1]["at"] > now - days * 86400:
            out.setdefault(got[0], []).append(got[1])
    return {p: sorted(rows, key=lambda x: -x["at"])[:SHOWN] for p, rows in out.items()}, bad, None
