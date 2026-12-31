# -*- coding: utf-8 -*-
"""The rows of `people_sums` (docs/design/STORE.md 3.2, "Sums"): what each person's own program counted in its home (`people_sums`), for a core that
cannot look into it.

- `hand_in` writes the caller's own row, through the door: whose it is says the kernel, there is no argument for it. It replaces the row, so the same
  count twice is the same count. `clean` takes numbers and short names in one exact form and refuses all else, whole: no text, no path, no huge value.
- `read` is the core's: the rows as one reader may see them. A repository that is somebody else's alone is left out; the name of one that the store does
  not know is not shown to others.
- `tell` keeps what the core's alerts said, `notices` hands each caller theirs: the first person all, another one those about themselves."""
import json
import math
import re
import time

from . import config, orch_ident, store, store_door_client, store_door_rights, store_people, store_tasks
from .store_schema_sums import VERSION

DAYS = ("1", "7", "30")                 # the windows of the page (`people_doc.DAYS`)
ROWS, CHANGES, HOURS, LIMITS = 4000, 5000, 193, 100
MOST, USD = 10 ** 13, 1e7               # one number: tokens; dollars
SKEW = 600.0                            # s that a count may lie before or after its arrival: it is one machine
KEEP = 100                              # notices about one person (or the machine) kept for a program that is away
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ID = re.compile(r"[A-Za-z0-9._-]{0,64}|\?")             # a repository's; "?": folders of one name that cannot be told apart
NAME = re.compile(r"[^/\\\x00-\x1f\x7f]{0,80}")          # a repository's or a model's: never a path
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,149}")
MARK = re.compile(r"[0-9a-f]{12}|")
OLD = "the sums of people need version {} of the store and it has {}: `ccbridge store migrate`"


class Old(store.StoreError):
    """The store is older than the table."""


def _is(ok, what):
    if not ok:
        raise ValueError(what)


def _count(v, most=MOST):
    return type(v) is int and 0 <= v <= most


def _usd(v):
    return v is None or type(v) in (int, float) and math.isfinite(v) and 0 <= v <= USD


def _text(v, form):
    return isinstance(v, str) and form.fullmatch(v) is not None and v.isprintable()


def _keys(d, names):
    _is(isinstance(d, dict) and set(d) == set(names), "its parts")


def clean(kind, doc, now):
    """ValueError unless `doc` is exactly what `people_sums` makes."""
    _is(kind in ("use", "now"), "its kind")
    _keys(doc, ("at", "rows", "hours", "changes") if kind == "use" else ("at", "limits", "disk"))
    _is(type(doc["at"]) in (int, float) and math.isfinite(doc["at"]) and abs(now - doc["at"]) <= SKEW, "its time")
    if kind == "now":
        _is(isinstance(doc["limits"], list) and len(doc["limits"]) <= LIMITS, "limits")
        for x in doc["limits"]:
            _is(isinstance(x, list) and len(x) == 4 and _text(x[0], MARK) and type(x[1]) is bool, "a limit")
            _is((x[2] is None or type(x[2]) in (int, float) and 0 <= x[2] <= 1.5) and _count(x[3], 10 ** 11), "a limit's numbers")
        d = doc["disk"]
        _is(isinstance(d, list) and len(d) == 2 and _count(d[0], 2 ** 64) and _count(d[1], 100), "the disk")
        return
    _keys(doc["rows"], DAYS)
    for rows in doc["rows"].values():
        _is(isinstance(rows, list) and len(rows) <= ROWS, "too many rows")
        for r in rows:
            _is(isinstance(r, list) and len(r) == 9, "a row")
            _is(_text(r[0], DAY) and _text(r[1], ID) and _text(r[2], NAME) and _text(r[3], NAME), "a row's names")
            _is(all(_count(n) for n in r[4:8]) and _usd(r[8]), "a row's numbers")
    h, c = doc["hours"], doc["changes"]
    _is(isinstance(h, dict) and len(h) <= HOURS and all(re.fullmatch(r"[0-9]{1,3}", k) and int(k) < HOURS and _count(v) for k, v in h.items()), "the hours")
    _is(isinstance(c, dict) and len(c) <= CHANGES, "too many changes")
    for k, v in c.items():
        _is(_text(k, TASK) and isinstance(v, list) and len(v) == 2 and _usd(v[0]) and _count(v[1], 10000), "a change")


def _need(tx):
    have = tx.one("SELECT max(version) AS v FROM migrations")["v"] or 0
    if have < VERSION:
        raise Old(OLD.format(VERSION, have))


PUT = ("INSERT INTO people_sums (person, kind, at, doc) VALUES (%(p)s, %(k)s, now(), %(d)s::jsonb) "
       "ON CONFLICT (person, kind) DO UPDATE SET at = excluded.at, doc = excluded.doc")


def hand_in(kind, doc):
    """The caller's own sums replace the ones before. -> False: the page is off here, nothing is kept. StoreError: refused."""
    if not config.load()["people_page"]:
        return False
    try:
        clean(kind, doc, time.time())
    except ValueError as e:
        raise store.StoreError(f"refused: those are no sums ({e}); nothing was changed") from None
    with store_tasks.transaction() as tx:
        with store_door_rights.core(tx):                    # which version this is, a caller's role may not ask
            _need(tx)
        tx.run(PUT, {"p": store_door_rights.acting() or store_people.me(tx), "k": kind, "d": json.dumps(doc, allow_nan=False)})
    return True


def _told(tx, lock=""):
    r = tx.one("SELECT doc FROM people_sums WHERE person = %(p)s AND kind = 'told'" + lock, {"p": orch_ident.FIRST})
    return r["doc"] if r else {"told": {}, "n": 0, "notices": []}


def notices(after):
    """(number of the newest notice, [[number, unix time, text]] of the caller's own after number `after`)."""
    with store.reader() as r:
        _need(r)
        me, d = store_door_rights.acting() or store_people.me(r), _told(r)
    if type(after) is not int or after < 0:
        raise store.StoreError("refused: that is no number of a notice")
    return d["n"], [[n, at, text] for n, at, who, text in d["notices"] if n > after and (me == orch_ident.FIRST or who == me)]


# --- the core's own ------------------------------------------------------------------------------------------------------
def read(kind, viewer=None):
    """{person: {"at": when it came, "age": s, "doc"}}; for `viewer`, a person, with others' rows as that one may see them. {}: the store is older."""
    with store.reader() as r:
        try:
            _need(r)
        except Old:
            return {}
        rows = r.all("SELECT person, doc, extract(epoch FROM at)::float8 AS at, greatest(0, extract(epoch FROM now() - at))::float8 AS age "
                     "FROM people_sums WHERE kind = %(k)s", {"k": kind})
        repos = {x["key"]: x["person"] for x in r.all("SELECT key, person FROM repos")} if viewer and kind == "use" else {}
    out = {x["person"]: {"at": x["at"], "age": x["age"], "doc": x["doc"]} for x in rows}
    for pid, x in out.items():
        if viewer and kind == "use" and pid != viewer:
            x["doc"] = dict(x["doc"], rows={w: _seen(rs, repos, viewer) for w, rs in x["doc"]["rows"].items()})
    return out


def _seen(rows, repos, viewer):
    out = []
    for r in rows:
        if r[1] not in repos:
            out.append([r[0], "", "other", *r[3:]])
        elif repos[r[1]] in (None, viewer):
            out.append(r)
    return out


def _newest(told):
    """The last `KEEP` notices about each person: many about one push out none about another."""
    n, out = {}, []
    for x in reversed(told):
        n[x[2]] = n.get(x[2], 0) + 1
        if n[x[2]] <= KEEP:
            out.append(x)
    return out[::-1]


def tell(found, now):
    """What the core's alerts found: `found({key: last held at})` -> ([(person or "", text)] that begin now, the next {key: ..}). Kept in one
    transaction with what was told, so nothing is said twice or lost. -> the texts."""
    with store.writer("ccbridge").transaction() as tx:
        _need(tx)
        tx.run("INSERT INTO people_sums (person, kind, doc) VALUES (%(p)s, 'told', %(d)s::jsonb) ON CONFLICT DO NOTHING",
               {"p": orch_ident.FIRST, "d": json.dumps(_told(tx))})
        d = _told(tx, " FOR UPDATE")
        new, told = found(d["told"])
        if new or told != d["told"]:
            n = d["n"]
            d = {"told": told, "n": n + len(new), "notices": _newest(d["notices"] + [[n + i, now, who, text[:500]] for i, (who, text) in enumerate(new, 1)])}
            tx.run(PUT, {"p": orch_ident.FIRST, "k": "told", "d": json.dumps(d)})
    return [text for _, text in new]


store_door_client.wrap(globals())
