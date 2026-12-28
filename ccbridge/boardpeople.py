# -*- coding: utf-8 -*-
"""The people of a run board (docs/design/APP-ONLY.md, "People"): whose this home is, who is the administrator, and in which
socket each one's terminal server listens. `boardsock.person(uid)` asks `own()`; nothing else decides who calls.

One account: one row, the person of this home, whose terminal server is `<home>/run/term.sock`. When the core has an account of its own
(`corehome`), `terminals()` and `of_account` answer from `people`; this process is then nobody's (`own()`: `unknown`).
An address never comes from a request: the board looks the caller's person up here. Standard library only."""
import contextlib
import json
import os
import pwd
import threading
import time

from . import boardsock, corehome, jobs, orch_ident, tasks, watch_round

RETRY = 5.0                     # s before a store that did not answer is asked again whose home this is
ASK = 1.0                       # s that a terminal server has for its waiting panes
KEEP = 2.0                      # s that its answer is good for
NONE = {"waiting": {}, "quiet": 0}
_lock = threading.Lock()
_asked = {}                                          # a terminal server's socket -> (good until, its last answer): the person's own
_rows = {"until": 0.0, "rows": None, "home": None}   # the core's: {person: account}, asked at most every `KEEP` s
_own = {"at": None, "id": None, "home": None}        # the last answer that failed to be renewed; when it was tried


def _kept_file():
    return boardsock.run_dir() / "person.json"


def _kept():
    d = jobs.read_json(_kept_file(), {})
    pid = d.get("id") if isinstance(d, dict) else None
    return pid if orch_ident.valid_person(pid) else None


def _brief():
    """Around a look at the store that a request waits for on its own thread: no longer than a page does (`store_limit`)."""
    return watch_round.listing() if tasks.on() else contextlib.nullcontext()


def own():
    """The id of the person this home works for (`orch_ident.person`). While the store is away: the last known one, kept in
    `run/person.json` too, so that the board and the Terminal go on; never known: `unknown`, who owns nothing, and
    never the first person."""
    if corehome.is_core():
        return orch_ident.UNKNOWN
    home = str(boardsock.run_dir())
    with _lock:
        if _own["home"] == home and _own["at"] is not None and time.monotonic() - _own["at"] < RETRY:
            return _own["id"]
    try:
        with _brief():
            pid = orch_ident.person()
    except (Exception, SystemExit):  # noqa: BLE001 - the store is away, or config.json is broken
        pid = _kept() or orch_ident.UNKNOWN
        with _lock:
            _own.update(at=time.monotonic(), id=pid, home=home)
        return pid
    with _lock:
        known = _own["home"] == home and _own["at"] is None and _own["id"] == pid
        _own.update(at=None, id=pid, home=home)
    if not known and _kept() != pid:
        try:
            jobs.write_json(_kept_file(), {"id": pid})
        except OSError:                                # a full disk: it is only for when the store is away
            pass
    return pid


def several(person):
    """Is there more than one person, `person` among them? A look that fails: no, as the pages were before there were people."""
    try:
        with _brief():
            return len(terminals()) > 1 or orch_ident.several(person)
    except (Exception, SystemExit):  # noqa: BLE001 - a view
        return False


def admin(person):
    """May `person` stop, pause and restart the factory? The first person; whoever is alone, too. When the look fails: the first
    person only, because this is a permission and no view (`several`)."""
    if person == orch_ident.FIRST:
        return True
    try:
        with _brief():
            return len(terminals()) == 1 and not orch_ident.several(person)
    except (Exception, SystemExit):  # noqa: BLE001 - the store is away: who knows whether they are alone
        return False


def paused(person):
    """Has the administrator shut `person` out ("pause this person", `store_paused`)? Never the administrator, who is not asked about."""
    if person == orch_ident.FIRST or not tasks.on():
        return False
    from . import store_paused
    return person in store_paused.now()


def controls(person):
    """Has `person`, who is not the administrator, a terminal server of their own that answers for their Stop all and Pause?"""
    at = terminal(person)
    return at is not None and not is_own(at)


def me(person):
    """What a page has to know of its reader, None while there is one person (the pages are then as they were). Who may not act on
    the factory is told so also while the store is away."""
    may = admin(person)
    own = {} if may or not controls(person) else {"controls": True}
    return {"id": person, "admin": may, **own} if not may or several(person) else None


def accounts():
    """{person: their Linux account} of everybody who has not left, for the core. While the store is away: as last known, kept in
    `run/people.json` for a core that starts meanwhile; never known: nobody, so nobody is let in."""
    home, now = str(boardsock.run_dir()), time.monotonic()
    with _lock:
        if _rows["home"] == home and now < _rows["until"]:
            return _rows["rows"]
        known = _rows["rows"] if _rows["home"] == home else None
    kept = boardsock.run_dir() / "people.json"
    try:
        from . import store, store_people
        with _brief(), store.reader() as r:
            rows = {p["id"]: p["account"] for p in store_people.people(r) if p["state"] != "left" and p["account"]}
        keep = KEEP
    except (Exception, SystemExit):  # noqa: BLE001 - the store is away
        d = known if known is not None else jobs.read_json(kept, {})
        rows = {k: v for k, v in d.items() if orch_ident.valid_person(k) and isinstance(v, str)} if isinstance(d, dict) else {}
        keep = RETRY
    else:
        if rows != known:
            with contextlib.suppress(OSError):
                jobs.write_json(kept, rows)
    with _lock:
        _rows.update(until=time.monotonic() + keep, rows=rows, home=home)
    return rows


def of_account(uid):
    """The person whose Linux account the user `uid` is, for the core; None: refused."""
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        return None
    return next((p for p, account in accounts().items() if account == name), None)


def terminals():
    """{person: the socket of their terminal server}."""
    if corehome.is_core():
        return {p: corehome.terminal(a) for p, a in accounts().items() if corehome.ACCOUNT.match(a)}
    return {own(): boardsock.path("term")}


def terminal(person):
    """The socket of `person`'s terminal server, or None."""
    return terminals().get(person)


def ask(person, path, timeout=ASK):
    """A document of `person`'s terminal server that only the board may ask for, or None."""
    at = terminal(person)
    if at is None:
        return None
    try:
        st, _, body = boardsock.request("GET", path, headers={boardsock.PERSON: person}, timeout=timeout,
                                        connect=lambda: boardsock.connect(timeout, at))
        doc = json.loads(body) if st == 200 else None
    except (OSError, ValueError, boardsock.NotOwn):
        return None
    return doc if isinstance(doc, dict) else None


def is_own(at):
    """Is `at` the socket of this home's own terminal server?"""
    return os.path.realpath(at) == os.path.realpath(boardsock.path("term"))


def is_here(person):
    """Are `person`'s panes in this home, so that the board can read their files itself? All of them are, up to the day the core
    has an account of its own."""
    at = terminal(person)
    return at is not None and is_own(at)


def here():
    """What the terminal server of this home tells the board (`_theirs`)."""
    from . import termidle, termwait
    return {"waiting": termwait.all_waiting(names=True), "quiet": termidle.quiet_count()}


def waiting(person, names=False):
    """`termwait.all_waiting` of `person`'s panes: from this home's files, else from their terminal server ({}: it is away)."""
    from . import termwait
    if not is_here(person):
        return _theirs(person)["waiting"]
    return termwait.all_waiting(names=True) if names else termwait.all_waiting(ps=False)


def quiet(person):
    """`termidle.quiet_count` of `person`'s panes. The process whose loop looks knows it, their terminal server; while that is
    away: this process's own answer, 0 in a board."""
    from . import termidle
    doc = _theirs(person)
    return termidle.quiet_count() if doc is NONE and is_here(person) else doc["quiet"]


def _theirs(person):
    """`here()` of `person`'s terminal server, asked at most every `KEEP` s; one that does not answer is left alone for `RETRY` s, so
    that it never slows the pages down."""
    at, now = terminal(person), time.monotonic()
    key = str(at)
    with _lock:
        hit = _asked.get(key)
        if hit and now < hit[0]:
            return hit[1]
        _asked[key] = (now + RETRY, hit[1] if hit else NONE)       # who comes meanwhile does not wait for it too
    d = ask(person, "/api/term/waiting")
    doc = NONE if d is None else {k: d[k] if isinstance(d.get(k), type(v)) else v for k, v in NONE.items()}
    with _lock:
        _asked[key] = (time.monotonic() + (RETRY if d is None else KEEP), doc)
    return doc
