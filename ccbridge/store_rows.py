# -*- coding: utf-8 -*-
"""Rows a loader made (`store_load.Load`), in and out of the tables (docs/design/STORE.md 4): what an import, the way back and the import after it share. Every
function works in the transaction of its caller, who took `alone` first."""
import json

from . import store_load, store_load_more
from .store_load import KEYS, TABLES, Stop

HOME = "home"                   # `imports.source` of this home's own files; else the folder of `--from`
LOCK = "ccbridge store import"  # an advisory lock from the first row to the COMMIT
CHUNK = 500                     # rows per INSERT
BY_PATH = ("tasks", "jobs", "goals", "reqs", "ideas", "texts", "notes", "kv", "counters")        # their keys come from names of files, not out of them
ONE = ("tasks",)                # its rows name each other: one statement


def alone(tx):
    tx.run("SET LOCAL lock_timeout = '60s'")
    tx.run("SET LOCAL idle_in_transaction_session_timeout = 0")         # the proofs take their time between two questions
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended(%(k)s, 0))", {"k": LOCK})


def _where(table, rows):
    """The rows of the store that have the keys of `rows`."""
    cols = KEYS[table]
    on = " AND ".join(f"t.{c} = k.{c}" for c in cols)
    return (f"FROM {table} t JOIN unnest({', '.join(f'%({c})s::text[]' for c in cols)}) AS k({', '.join(cols)}) ON {on}",
            {c: [r[c] for r in rows] for c in cols})


def _row(table, r):
    """How a text names a row: by its key where that is a file's or folder's name, else only by its table."""
    return f"{table} {' '.join(str(r[c]) for c in KEYS[table])}" if table in BY_PATH else f"a row of {table}"


def clashes(tx, l):
    """What the store has already under a key of the import: nothing is written over. A repository both know is one: its row stays."""
    out = []
    for t in TABLES:
        if not l.rows[t] or t in ("texts", "notes", "decisions", "findings"):       # they hang on an id that is looked at itself
            continue
        sql, args = _where(t, l.rows[t])
        had = tx.all(f"SELECT {', '.join('t.' + c for c in KEYS[t])} {sql}", args)
        if t == "repos":
            keys = {r["key"] for r in had}
            l.rows[t] = [r for r in l.rows[t] if r["key"] not in keys]
        else:
            out += [_row(t, r) for r in had]
    return out


def insert(tx, l):
    """All rows, table after table in the order the foreign keys need."""
    now = tx.one("SELECT pg_current_xact_id()::text AS x")["x"]
    for t in TABLES:
        rows = l.rows[t]
        if not rows:
            continue
        if t == "cursors":
            refs = [r["last_id"] for r in rows if r["last_id"]]
            ids = {r["ref"]: r["id"] for r in tx.all("SELECT ref, id FROM events WHERE ref = ANY(%(r)s)", {"r": refs})}
            for r in rows:
                if r["last_tx"] == store_load_more.IMPORT:
                    r["last_tx"], r["last_id"] = now, ids[r["last_id"]]
        cols = list(rows[0])
        if any(set(r) != set(cols) for r in rows):
            raise RuntimeError(f"rows of {t} with different columns")
        size = len(rows) if t in ONE else CHUNK
        for i in range(0, len(rows), size):
            with store_load.quietly(t):
                tx.run(f"INSERT INTO {t} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM json_populate_recordset(NULL::{t}, %(rows)s::json)",
                       {"rows": json.dumps(rows[i:i + size], default=lambda v: v.isoformat(), ensure_ascii=False)})


def read_back(tx, l):
    """The rows as the store has them, in the order of `l.rows`. Stop: a value is not what was written."""
    out = {}
    for t in TABLES:
        rows, out[t] = l.rows[t], []
        for i in range(0, len(rows), CHUNK):
            part = rows[i:i + CHUNK]
            sql, args = _where(t, part)
            got = {}
            for r in tx.all(f"SELECT {', '.join('t.' + c for c in part[0])} {sql}", args):
                k = tuple(r[c] for c in KEYS[t])
                if k in got:
                    raise Stop(f"nothing was imported: two rows of {t} have one key")
                got[k] = r
            for r in part:
                k = tuple(r[c] for c in KEYS[t])
                if got.get(k) != r:
                    bad = [c for c in r if (got.get(k) or {}).get(c) != r[c]]
                    raise Stop(f"nothing was imported: {_row(t, r)} came back from the store with another {', '.join(bad)}")
                out[t].append(got[k])
    return out


def note(tx, rows, source=HOME):
    for i in range(0, len(rows), CHUNK):
        tx.run("INSERT INTO imports (source, path, rev, sha256, bytes, rows, target, at) SELECT %(s)s, path, rev, sha256, bytes, rows, target, now() "
               "FROM json_populate_recordset(NULL::imports, %(rows)s::json)", {"s": source, "rows": json.dumps(rows[i:i + CHUNK])})
