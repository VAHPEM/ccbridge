# -*- coding: utf-8 -*-
"""What the tests of `ccbridge store import` share: a made-up home (`store_home`) with a database of its own, and how to run the import on it."""
import pytest

import store_cluster
import store_home
from ccbridge import orch_ident, store, store_import, store_quiet
from store_home import TOKEN


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "h"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    store_cluster.client()
    monkeypatch.setattr(store_quiet, "_watches", store_home.readable_watches(store_quiet._watches))
    orch_ident.forget()
    yield h
    store.close()
    orch_ident.forget()


@pytest.fixture
def db(home, tmp_path):
    d = store_cluster.Database(home)
    d.repos = store_home.whole(home, tmp_path)
    yield d
    store.close()
    d.drop()


def go(**kw):
    said = []
    assert store_import.run(say=said.append, **kw) == 0
    return said


def stops(match, **kw):
    with pytest.raises(store.StoreError, match=match) as e:
        store_import.run(say=lambda s: None, **kw)
    assert "\n" not in str(e.value) and TOKEN not in str(e.value)
    return str(e.value)


def tree(h):
    return {str(p.relative_to(h)): (p.lstat().st_mtime_ns, p.lstat().st_mode, p.read_bytes() if p.is_file() else None) for p in h.rglob("*")}


def one(db, sql):
    return db.admin(sql)[0]
