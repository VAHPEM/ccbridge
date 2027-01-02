# -*- coding: utf-8 -*-
"""Store: the freeze, and the moves between files and database (docs/core/spec/store.md, "The store as a whole", "Away, frozen, old")."""
import hashlib
import os
import re
import signal
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

MARKER = world.STATE + "/store/freeze"


def room(**config):
    return world.World(config={"queue_round": "off", **config})


def files(w, top=world.STATE):
    """What files mode keeps of tasks, jobs and names -> {its path below `top`: a checksum}"""
    root = w.path(top)
    found = [p for d in ("tasks", "jobs", "names.json") for p in ([root / d] if (root / d).is_file() else (root / d).rglob("*"))]
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in found if p.is_file() and not p.name.endswith(".lock")}


def mode(w):
    """`on` or `off`."""
    return re.search(r"config store: (\w+)", w.cc("store", "status").out)[1]


def frozen(w):
    return w.path(MARKER).exists()


@checks("STORE-33")
def test_a_freeze_gives_up_after_30_s_while_a_change_is_open():
    with room() as w:
        p, q = w.plan("Plan"), w.plan("Other")
        slack = w.slack()
        w.sql("CREATE FUNCTION slow_end() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(600); RETURN NULL; END $$; "
              "CREATE CONSTRAINT TRIGGER slow_end AFTER UPDATE ON tasks DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
              f"WHEN (NEW.id = '{p}') EXECUTE FUNCTION slow_end()")
        change = w.begin("rename", p, "New name", limit=900)
        at_commit = "SELECT pid FROM pg_stat_activity WHERE wait_event = 'PgSleep' AND query ILIKE 'commit%'"
        world.until(lambda: w.sql(at_commit) or change.done(), "the change is at its commit")
        t0 = time.monotonic()
        r = w.cc("store", "off", code=1)
        took = time.monotonic() - t0
        assert 29 <= took <= 32 + slack, f"gave up after {took:.1f} s: {r.err[-300:]}"
        assert not change.done(), change.result()
        assert not frozen(w) and mode(w) == "on"
        w.sql(f"SELECT pg_cancel_backend(pid) FROM ({at_commit}) q")
        change.result()
        w.cc("rename", q, "Nothing is frozen")
        assert w.tasks()[q]["title"] == "Nothing is frozen"


def killed_at_work(w, command, stage):
    """`command` is killed when its marker is there (`stage` 0) or has changed that many times; False: it was over before."""
    seen = []
    run = w.begin(*command)

    def look():
        try:
            text = w.path(MARKER).read_text()
        except FileNotFoundError:
            return run.done()
        if text and text not in seen:
            seen.append(text)
        return len(seen) > stage or run.done()
    world.until(look, "the command has frozen the state", every=0.001)
    for p in w.processes("ccbridge", " ".join(command)):
        w.cell.kill(p["pid"], signal.SIGKILL)
    run.result()
    return frozen(w)


@checks("STORE-34", "STORE-38")
@pytest.mark.parametrize("command", ["off", "import"])
def test_a_freeze_outlives_the_command_that_was_killed_and_the_same_command_ends_it(command):
    with room() as w:
        p = w.plan("Plan")
        hit = 0
        for stage in range(3):
            if command == "import":
                w.cc("store", "off")
                w.cc("rename", p, f"Files {stage}")
                before = files(w)
            title = f"Files {stage}" if command == "import" else f"Base {stage}"
            if command == "off":
                w.cc("rename", p, title)
            if killed_at_work(w, ("store", command), stage):
                hit += 1
                r = w.cc("rename", p, "Lost", code=1)
                said = r.out + r.err
                assert f"ccbridge store {command}" in said and re.search(r"\d\d:\d\d", said), f"since when, and what goes on: {said[-400:]}"
                w.cc("store", command)
            assert not frozen(w) and mode(w) == {"off": "off", "import": "on"}[command]
            if command == "import":
                now = files(w)
                assert {k: now.get(k) for k in before} == before, "the import changed a file"
            assert title in w.cc("plan", "show", p).out
            if command == "off":
                w.cc("store", "import")
            w.cc("rename", p, "Writes again")
        assert hit, "the command was never killed in its middle"


@differs("STORE-34", "store", "does not say who froze the state")
def test_a_refusal_during_a_freeze_says_who_froze_the_state():
    with room() as w:
        p = w.plan("Plan")
        marker = w.path(MARKER)
        marker.write_text('{"who": "someone", "why": "ccbridge store import", "since": "2027-01-02T08:00:00+00:00", "pid": 1, "start": 1, "stage": null}')
        r = w.cc("rename", p, "Lost", code=1)
        assert "someone" in r.out + r.err, f"it does not say who froze the state: {r.err[-300:]}"


@checks("STORE-34")
@pytest.mark.parametrize("damage", ["", "{\"who\": \"ve\"", "[]"])
def test_a_marker_that_cannot_be_read_counts_as_frozen(damage):
    with room() as w:
        p = w.plan("Plan")
        before = w.tasks()[p]
        w.path(MARKER).write_text(damage)
        r = w.cc("rename", p, "Lost", code=1)
        assert "ccbridge store import" in r.out + r.err, r.err[-400:]
        assert w.tasks()[p] == before


@checks("STORE-38")
def test_an_import_switches_on_only_what_it_has_read_back_as_it_is_in_the_files():
    with room() as w:
        p = w.plan("Plan")
        w.cc("store", "off")
        w.cc("plan", "note", p, "the words of the files", code=None)
        w.cc("rename", p, "From the files")
        before = files(w)
        w.sql("CREATE FUNCTION other_hand() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN NEW.doc := NEW.doc || '{\"title\": \"From another hand\"}'; RETURN NEW; END $$; "
              "CREATE TRIGGER other_hand BEFORE INSERT OR UPDATE ON tasks FOR EACH ROW EXECUTE FUNCTION other_hand()")
        r = w.cc("store", "import", code=None)
        assert r.code and mode(w) == "off", f"the store is on with a row that is not as in its file: {r.out[-300:]}"
        assert files(w) == before
        w.sql("DROP TRIGGER other_hand ON tasks")
        w.cc("store", "import")
        assert mode(w) == "on" and w.tasks()[p]["title"] == "From the files"
        now = files(w)
        assert {k: now.get(k) for k in before} == before, "the import changed a file"


@checks("STORE-40")
def test_leaving_the_store_deletes_no_file_and_names_the_folder_of_the_old_ones():
    with room() as w:
        p, q = w.plan("Plan"), w.plan("Other")
        w.cc("store", "off")
        w.cc("store", "import")
        old = files(w)
        assert any(p in k for k in old) and any(q in k for k in old), old
        w.cc("rename", p, "Changed in the store")
        r = w.cc("store", "off")
        now = files(w)
        gone = {k: v for k, v in old.items() if now.get(k) != v}
        assert any(p in k for k in gone), "nothing differs, so nothing was looked at"
        aside = re.search(r"/\S*replaced-\d{4}-\d\d-\d\d\S*", r.out)
        assert aside, f"the command names no folder: {r.out[-500:]}"
        kept = files(w, aside[0].rstrip(".,;:/"))
        assert {k: kept.get(k) for k in gone} == gone, "an old file is lost"
        assert "Changed in the store" in w.cc("plan", "show", p).out
