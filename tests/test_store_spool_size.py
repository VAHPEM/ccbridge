# -*- coding: utf-8 -*-
"""The largest change of a job (docs/design/STORE.md 3.1): what the store's door cannot carry is refused when it is written, the largest that is accepted
arrives through a real door, both ways (the runner's own line, a file that is handed in), and a larger file from before blocks nothing."""
import json

import pytest

from ccbridge import config, store, store_door_client, store_door_wire, store_jobrun, store_spool, store_spoolhand
from test_store_door import door                                                # noqa: F401
from test_store_door_runner_end import files, quick                             # noqa: F401
from test_store_door_runner_rights import clean, job, runs                      # noqa: F401

ASK = store_door_wire.ASK
SAID = [{"kind": "state", "from_role": "ccbridge", "text": "x"}]


def started():
    """The person's program has just started: it knows of no file yet."""
    for x in ("_said", "_large", "_told"):
        getattr(store_spoolhand, x, set()).clear()


@pytest.fixture(autouse=True)
def anew():
    started()


def change(text):
    return {"state": "done", "ended": store_spool._now().isoformat(), "result": {"t": text}}


def as_person():
    """From here on this process is a person's program, no runner."""
    store_door_client._runner.clear()
    store_door_client.drop()


def most(spool, char, each):
    """The largest number of `char` that is accepted, but for 16 bytes; `each`: the bytes of one in the door's message."""
    f = config.home() / "spool" / spool.put(change(""), SAID)
    n = (ASK - store_spool.at_door(f.read_text())) // each
    f.unlink()
    with pytest.raises(ValueError, match=str(ASK)):
        spool.put(change(char * (n + 16)), SAID)
    assert files() == []
    return n - 16                                       # the time in a record may be some characters longer or shorter


def old(own, size):
    """A file of an earlier version: signed, and larger than the door takes."""
    n, text = own.spool.record({"doc": {"big": "x" * size}}, SAID)
    name = f"{own.job.id}-{n}.json"
    store_spool._put(name, json.dumps({"job": own.job.id, "n": n, "sig": store_spool.sign(own.spool.key, text), "body": text}).encode())
    return name


def told(db):
    return db.admin("SELECT to_role, level, person, text FROM events WHERE kind = 'problem'")


@pytest.mark.parametrize("text", ["x" * (ASK + 1), "x" * (ASK - 100), '"' * (ASK // 7)], ids=["plain", "with-the-rest", "its-form-at-the-door"])
def test_store_spool_size_too_large_is_refused_when_it_is_written(tmp_path, monkeypatch, text):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    s = store_spool.Spool("j1", b"k" * 32)
    for way in (s.put, s.save, lambda *a: s.write(s.record(*a)), lambda *a: s.store(s.record(*a))):
        with pytest.raises(ValueError, match=f"too large to be delivered: .* the limit is {ASK}"):
            way(change(text), SAID)
    assert files() == []


@pytest.mark.parametrize("way", ["handed-in", "runner"])
@pytest.mark.parametrize("char,each", [("x", 1), ('"', 8)], ids=["plain", "quotes"])
def test_store_spool_size_the_largest_arrives_through_the_door(door, tmp_path, way, char, each):       # noqa: F811
    j = job(tmp_path)
    own = runs(j)
    n = most(own.spool, char, each)
    print(f"{way}: {n} characters")
    if way == "runner":
        assert own.spool.save(change(char * n), SAID, own.writer) is True
    else:
        own.spool.put(change(char * n), SAID)
        as_person()
        assert store_spoolhand.send() == 1
    assert files() == []
    assert door.admin("SELECT state, length(result ->> 't') FROM jobs WHERE id = %s", (j.id,)) == [("done", n)]


@pytest.mark.parametrize("size", [5 << 20, (16 << 20) + 1], ids=["over-the-door", "over-the-spool"])
def test_store_spool_size_an_old_file_blocks_nothing_and_is_named_once(door, tmp_path, size):          # noqa: F811
    j = job(tmp_path)
    own = runs(j)
    name = old(own, size)
    own.spool.put(change("ok"), SAID)
    as_person()
    assert store_spoolhand.send() == 1 and files() == [name]
    assert door.admin("SELECT state FROM jobs WHERE id = %s", (j.id,)) == [("done",)]
    assert store_spoolhand.send() == 0
    started()
    assert store_spoolhand.send() == 0 and files() == [name]
    (row,) = told(door)
    assert row[:3] == ("orchestrator", "warn", "ve") and name in row[3] and str(ASK) in row[3]


def test_store_spool_size_an_old_file_does_not_hold_up_its_runner(door, tmp_path):                     # noqa: F811
    j = job(tmp_path)
    own = runs(j)
    name = old(own, 5 << 20)
    assert own.spool.save(change("ok"), SAID, own.writer) is True
    assert files() == [name] and door.admin("SELECT state FROM jobs WHERE id = %s", (j.id,)) == [("done",)]


def test_store_spool_size_nobody_names_a_file_of_no_job(door, tmp_path):                               # noqa: F811
    as_person()
    with pytest.raises(store.StoreError, match="none of this caller's"):
        store_spoolhand.too_large("nojob", 1, ASK + 1)
    assert told(door) == []


def test_store_spool_size_an_end_is_made_to_fit(door, tmp_path, quick):                                # noqa: F811
    j = job(tmp_path)
    runs(j)
    part = "x" * (store_jobrun.MOST - 2)
    j.end("done", dict({f"p{i}": part for i in range(5)}, status="done", short="kept"), exit_code=0)
    assert files() == []
    ((state, res),) = door.admin("SELECT state, result FROM jobs WHERE id = %s", (j.id,))
    left = [k for k, v in res.items() if str(v).startswith("left out")]
    assert state == "done" and res["short"] == "kept" and 1 <= len(left) <= 2 and str(ASK) in res[left[0]]
