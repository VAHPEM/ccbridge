# -*- coding: utf-8 -*-
"""What the tests of `ccbridge store off` share: a made-up home whose state was taken into the store, work done there, and the way back."""
import json
import os

import pytest

import store_home
from ccbridge import config, orch_ident, repoid_rows, store, store_fates, store_import, store_off, tasks
from store_home import AT, P, T, put
from store_import_case import db, home, one, tree  # noqa: F401 - two are fixtures

KEY = b"k" * 32


def files(root):
    """{path: bytes} of the files whose fate is a table."""
    out = {}
    for p in root.rglob("*"):
        rel = str(p.relative_to(root))
        if p.is_file() and (store_fates.fate(rel) or ("",))[0] == "table":
            out[rel] = p.read_bytes()
    return out


@pytest.fixture
def on(home, db):  # noqa: F811
    """The whole home, in the store. `db.was`: its files before."""
    db.was = files(home)
    assert store_import.run(say=lambda s: None) == 0
    return db


def back(**kw):
    said = []
    assert store_off.run(say=said.append, **kw) == 0
    tasks._switch["sig"] = None
    return said


def again(**kw):
    said = []
    assert store_import.run(say=said.append, **kw) == 0
    return said


def refuses(match, **kw):
    with pytest.raises(store.StoreError, match=match) as e:
        store_off.run(say=lambda s: None, **kw)
    return str(e.value)


def spool(jid="j2", state="done", **more):
    """A signed end of a job in the spool, as its runner leaves it when the server is away. -> its name"""
    from ccbridge import store_spool
    return store_spool.Spool(jid, KEY).put(dict({"state": state, "ended": AT, "result": {"result": "late"}}, **more))


def give_key(db, jid="j2"):  # noqa: F811
    db.admin("UPDATE jobs SET spool_key = %(k)s WHERE id = %(i)s", {"k": KEY, "i": jid})


def replaced(home):  # noqa: F811
    return sorted(p.name for p in home.glob("replaced-*"))


def load(home, p):  # noqa: F811
    return json.loads((home / p).read_text())
