# -*- coding: utf-8 -*-
"""What the core's own steps ask and write in the store (`factory_core`, `factory_update`; docs/design/STORE.md 5.1). For the core's account and the
administrator's commands only: nothing here is a function of the door. Standard library only."""
from . import store


def set_accounts(tx, want, by):
    """{person: Linux account} into `people`. -> what changed, in words. Somebody new here gets a row, with no worker slot until the administrator gives
    some (`share`)."""
    out = []
    for pid, account in want.items():
        row = tx.one("SELECT account FROM people WHERE id = %(id)s FOR UPDATE", {"id": pid})
        if row is None:
            tx.run("INSERT INTO people (id, name, account, slots) VALUES (%(id)s, %(id)s, %(a)s, 0)", {"id": pid, "a": account})
        elif row["account"] != account:
            tx.run("UPDATE people SET account = %(a)s, version = version + 1 WHERE id = %(id)s", {"id": pid, "a": account})
        else:
            continue
        out.append(f"{pid} is the account {account}")
    if out:
        tx.event("decision", "orchestrator", "; ".join(out)[:500], person=by)
    return out


def others(tx, first):
    """[{"person", "n"}]: who besides the first person has tasks, hidden and ended ones too."""
    return tx.all("SELECT person, count(*) AS n FROM tasks WHERE person <> %(first)s GROUP BY person ORDER BY person", {"first": first})


def wal_position():
    """Where the server's log stands now: for Barman's `--target-lsn`."""
    with store.reader() as r:
        return r.one("SELECT pg_current_wal_lsn()::text AS at")["at"]


def look():
    """One read, with whatever version of ccbridge runs this."""
    with store.reader() as r:
        r.all("SELECT id FROM people")


def version():
    """The schema version of the store as it is, whatever this code knows."""
    c = store.open_connection("factory")
    try:
        return store.version_of(c)
    finally:
        c.close()


def may_hand(tx, key):
    """Does the store know the repository `key`, and may the core have a copy of it? One that is private to somebody it may not: every account can
    read the core's copies and the list of them."""
    row = tx.one("SELECT person FROM repos WHERE key = %(k)s", {"k": key})
    return row is not None and row["person"] is None


def private():
    """The ids of the repositories that are one person's alone."""
    with store.reader() as r:
        return {x["key"] for x in r.all("SELECT key FROM repos WHERE person IS NOT NULL")}


def holders(tx, name):
    """The persons whose jobs hold the resource `name`, or one of the group `name`."""
    return sorted({r["person"] for r in tx.all("SELECT j.person FROM holds h JOIN jobs j ON j.id = h.job_id LEFT JOIN resources r ON r.name = h.resource "
                                               "WHERE h.resource = %(n)s OR r.grp = %(n)s", {"n": name})})
