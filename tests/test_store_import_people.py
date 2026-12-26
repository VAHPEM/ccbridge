# -*- coding: utf-8 -*-
"""`ccbridge store import` and config `people`, the authors of commits (docs/design/STORE.md 4): filled, the same, another, nobody; a dry run; a second
run; the way back."""
import json
import os
import pwd

import pytest

import store_cluster  # noqa: F401 - the suite's server
from ccbridge import commit_author, config, store, store_import
from store_home import put
from store_import_case import db, go, home, one, stops, tree  # noqa: F401 - two are fixtures

VE = {"name": "Ve Example", "email": "ve@example.com"}
ANA = {"name": "Ana Example", "email": "ana@example.com"}
BO = {"name": "Bo Example", "email": "bo@example.com"}
HEAD = "authors of commits, config people: "


def said_of(lines):
    assert not any("example.com" in x or "Example" in x for x in lines)
    return [x[len(HEAD):] for x in lines if x.startswith(HEAD)]


def row(db, pid, name=None, mail=None, state="active"):
    db.admin("INSERT INTO people (id, name, account, slots, state, git_name, git_mail) VALUES (%(i)s, %(i)s, 'x-' || %(i)s, 0, %(s)s, %(n)s, %(m)s) "
             "ON CONFLICT (id) DO UPDATE SET git_name = %(n)s, git_mail = %(m)s", {"i": pid, "n": name, "m": mail, "s": state})


def have(db):
    return {i: (n, m) for i, n, m in db.admin("SELECT id, git_name, git_mail FROM people")}


def test_store_import_people_all_four_ways(home, db):
    put(home, "config.json", {"people": {"ve": VE, "ana": ANA, "bo": BO, "cy": dict(BO, name="Cy Example")}})
    row(db, "ana", ANA["name"], ANA["email"])
    row(db, "bo", BO["name"], "older@example.com")
    dry = said_of(go(dry=True))
    assert have(db)["ve"] == (None, None)
    real = go()
    assert said_of(real) == dry and [x.split(";")[0] for x in dry] == [
        "taken over: ve", "the store has the same: ana", "NOT taken over: bo, the store has another name or address and keeps it",
        "NOT taken over: cy, no person of this store"]
    assert "`ccbridge person bo --name" in dry[2] and "`ccbridge person cy --name" in dry[3]
    assert have(db) == {"ve": tuple(VE.values()), "ana": tuple(ANA.values()), "bo": (BO["name"], "older@example.com")}
    assert store.enabled() and commit_author._all()["ve"] == VE         # what a commit gets from now on
    assert one(db, "SELECT count(*) FROM events WHERE text LIKE '%example.com%' OR text LIKE '%Example%'") == (0,)
    assert config.load()["people"]["cy"]["name"] == "Cy Example"        # the file stays as it was


@pytest.mark.parametrize("had, now", (((None, ""), True), ((VE["name"], None), True), ((None, VE["email"]), True), (("Other", None), False), ((None, "o@example.com"), False)))
def test_store_import_people_a_half_filled_row(home, db, had, now):
    """An empty column is filled beside one that agrees; never beside one that does not: that would be half of each."""
    put(home, "config.json", {"people": {"ve": VE}})
    row(db, "ve", *had)
    go()
    assert have(db)["ve"] == (tuple(VE.values()) if now else had)


def test_store_import_people_one_who_left_is_filled_too(home, db):
    put(home, "config.json", {"people": {"ana": ANA}})
    row(db, "ana", state="left")
    assert said_of(go()) == ["taken over: ana"] and have(db)["ana"] == tuple(ANA.values())


def test_store_import_people_a_dry_run_changes_nothing(home, db):
    put(home, "config.json", {"people": {"ve": VE}})
    was, rows = tree(home), db.admin("SELECT * FROM people")
    assert said_of(go(dry=True)) == ["taken over: ve"]
    assert tree(home) == was and db.admin("SELECT * FROM people") == rows and one(db, "SELECT count(*) FROM events") == (0,)


def test_store_import_people_a_dry_run_without_a_server_says_so(home, db, monkeypatch):
    put(home, "config.json", {"people": {"ve": VE}})

    def away(*a, **kw):
        raise store.Down("no server answers")
    monkeypatch.setattr(store, "reader", away)
    assert said_of(go(dry=True)) == ["ve: the store could not be asked who of them it knows; the import says it"]


def test_store_import_people_twice_gives_one_result(home, db, monkeypatch):
    """After a refusal nothing of it is there; the next import takes it over once; one more changes nothing."""
    put(home, "config.json", {"people": {"ve": VE}})
    real = store_import._at

    def late(step):
        if step == "look again":
            raise store.StoreError("stopped here")
        real(step)
    with monkeypatch.context() as m:
        m.setattr(store_import, "_at", late)
        stops("stopped here")
    assert have(db)["ve"] == (None, None)
    go()
    rows = db.admin("SELECT id, git_name, git_mail, version FROM people")
    assert rows[0][1:3] == tuple(VE.values())
    go()
    assert db.admin("SELECT id, git_name, git_mail, version FROM people") == rows
    assert one(db, "SELECT count(*) FROM events WHERE ref = 'import:people'") == (1,)


def exported(out):
    store_import.export(str(out), say=lambda s: None)
    p = out / "config.json"
    return json.loads(p.read_text())["people"] if p.exists() else None


def test_store_import_people_the_export_gives_the_key_back(home, db, tmp_path):
    had = {"ve": VE, "ana": ANA, "cy": BO}                      # cy has no row
    put(home, "config.json", {"people": had})
    row(db, "ana")
    go()
    assert exported(tmp_path / "out") == had
    assert (tmp_path / "out" / "config.json").stat().st_mode & 0o077 == 0
    db.admin("UPDATE people SET account = %(a)s WHERE id = 've'", {"a": pwd.getpwuid(os.getuid()).pw_name})
    commit_author.put("ve", "New Example", "new@example.com")   # the store is the truth now, also about somebody cleared
    commit_author.put("ana", None, None)
    assert exported(tmp_path / "later") == {"ve": {"name": "New Example", "email": "new@example.com"}, "cy": BO}


def test_store_import_people_nobody_named_nothing_said(home, db, tmp_path):
    assert said_of(go()) == [] and have(db) == {"ve": (None, None)} and exported(tmp_path / "out") is None
