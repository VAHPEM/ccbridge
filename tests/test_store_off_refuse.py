# -*- coding: utf-8 -*-
"""`ccbridge store off` (docs/design/STORE.md 4): what refuses it leaves no marker and no change; the spool gets in first."""
import errno
import os
import subprocess
import sys
import time

import pytest

import store_both
import store_home
from ccbridge import config, jobs, store, store_back, store_export, store_freeze, store_import, store_off, store_spool, tasks
from store_home import T
from store_off_case import KEY, back, db, files, give_key, home, load, on, refuses, replaced, spool  # noqa: F401 - three are fixtures


def state(home, on):
    """The files, the folders, and what the tables have."""
    return files(home), replaced(home), on.admin("SELECT count(*), max(id) FROM events"), on.admin("SELECT count(*) FROM imports")


def as_before(home, was, on):
    assert store_freeze.marker() is None and store.enabled() and state(home, on) == was
    tasks.Task(config.home() / "tasks" / T).update(title="The store takes a write")


# --- running work ------------------------------------------------------------------------------------------------------
def a_job(home, on):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "j2"])
    time.sleep(0.1)
    on.admin("UPDATE jobs SET state = 'running', ended = NULL, runner_pid = %(p)s, runner_start = %(s)s, doc = doc || jsonb_build_object('runner_pid', %(p)s) WHERE id = 'j2'", {"p": p.pid, "s": jobs.proc_start(p.pid)})
    return p, "job j2"


def a_batch(home, on):
    on.admin("INSERT INTO merge_batches (repo, id, state, runner, doc, started) SELECT substr(key, 8), 'b9', 'running', 'w', '{\"id\": \"b9\", \"entries\": []}', now() "
             "FROM kv WHERE starts_with(key, 'mergeq/') LIMIT 1")
    return None, "merge queue of"


def a_watch(home, on):
    tool = home.parent / "ccbridge"
    tool.write_text("import time\ntime.sleep(60)\n")
    p = subprocess.Popen([sys.executable, str(tool), "watch"], env=dict(os.environ))
    time.sleep(0.1)
    return p, "a board watch"


@pytest.mark.parametrize("make", (a_job, a_batch, a_watch))
def test_running_work_refuses_it(home, on, make):
    p, says = make(home, on)
    try:
        was = state(home, on)
        text = refuses("nothing was changed")
        assert says in text and "stopall" in text and "\n" not in text
        assert store_freeze.marker() is None and store.enabled() and state(home, on) == was
    finally:
        if p:
            p.kill()
            p.wait()


# --- the server --------------------------------------------------------------------------------------------------------
def test_a_dead_server_refuses_it_and_names_the_backup(home, on, monkeypatch):
    was = state(home, on)
    monkeypatch.setattr(store, "WAIT", 0.1)
    store.close()
    with store_both.down(home):
        text = refuses("nothing was changed")
        assert "restore the backup first" in text and "ccbridge store off" in text and "\n" not in text
        assert store_freeze.marker() is None and store.enabled()
    as_before(home, was, on)


@pytest.mark.parametrize("step", ("spool", "export", "proved", "swap"))
def test_a_server_that_dies_on_the_way_leaves_no_marker(home, on, monkeypatch, step):
    def at(s):
        if s == step:
            raise store.Down("the server went away")
    monkeypatch.setattr(store_off, "_at", at)
    was = files(home)
    refuses("went away")
    assert store_freeze.marker() is None and store.enabled() and files(home) == was
    monkeypatch.setattr(store_off, "_at", lambda s: None)
    back()


# --- the spool ---------------------------------------------------------------------------------------------------------
def unsigned(home):
    p = store_spool.folder() / store_spool.Spool("j2", b"another key, which nobody knows").put({"state": "done"})
    return p.name, "sign"


def garbage(home):
    store_spool.folder().mkdir(mode=0o700, exist_ok=True)
    (store_spool.folder() / "j2-5.json").write_text("{not json")
    (store_spool.folder() / "j2-5.json").chmod(0o600)
    return "j2-5.json", ""


def a_stranger(home):
    store_spool.folder().mkdir(mode=0o700, exist_ok=True)
    (store_spool.folder() / "notes.txt").write_text("what is this")
    return "notes.txt", "not a name of the spool"


@pytest.mark.parametrize("make", (unsigned, garbage, a_stranger))
def test_a_spool_file_that_cannot_be_taken_in_stops_it_and_keep_goes_on(home, on, make):
    give_key(on)
    name, why = make(home)
    raw, was = (store_spool.folder() / name).read_bytes(), files(home)
    text = refuses("nothing was changed")
    assert name in text and why in text and f"--keep {name}" in text
    assert store_freeze.marker() is None and store.enabled() and files(home) == was and (store_spool.folder() / name).read_bytes() == raw
    said = back(keep=[str(store_spool.folder() / name)])
    aside, = replaced(home)
    assert (home / aside / "spool" / name).read_bytes() == raw and not os.listdir(store_spool.folder()) and any(name in s for s in said)
    (actor, text), = on.admin("SELECT actor, text FROM events WHERE kind = 'decision' AND ref LIKE 'store-off:keep:%'")
    assert name in text and aside in text


def test_keep_names_only_a_file_of_the_spool_that_was_refused(home, on):
    was = state(home, on)
    refuses("not a file of the spool", keep=["/etc/hostname"])
    refuses("no such file", keep=["j9-1.json"])
    as_before(home, was, on)


def test_a_good_file_named_by_keep_is_taken_in_all_the_same(home, on):
    give_key(on)
    name = spool()
    refuses("no such file", keep=[name])                        # it is in the store by now, not aside
    back()
    assert load(home, "jobs/j2/result.json") == {"result": "late"}


# --- an end that comes late --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("step", ("export", "swap", "switch", "said", "off"))
def test_an_end_that_arrives_behind_the_look_is_not_lost(home, on, monkeypatch, step):
    give_key(on)
    came = []

    def at(s):
        if s == step and not came:
            came.append(spool())
    monkeypatch.setattr(store_off, "_at", at)
    back()
    assert came and not store.enabled() and store_freeze.marker() is None and not os.listdir(store_spool.folder())
    assert load(home, "jobs/j2/meta.json")["status"] == "done" and load(home, "jobs/j2/result.json") == {"result": "late"}
    assert on.admin("SELECT count(*) FROM events WHERE ref LIKE 'store-off:%'")[0][0] == 1


def test_a_spool_that_never_gets_quiet_stops_it(home, on, monkeypatch):
    give_key(on)
    s = store_spool.Spool("j2", KEY)
    monkeypatch.setattr(store_off, "_at", lambda x: s.put({"now_text": "x"}) if x == "switch" else None)
    refuses("all the time")
    assert store_freeze.marker() is None and store.enabled()


# --- the disk, and the proof -------------------------------------------------------------------------------------------
def test_no_room_on_the_disk_stops_it_before_an_original_moves(home, on, monkeypatch):
    was, n = state(home, on), []
    real = store_export.put

    def put(old, dest, p):
        n.append(p)
        if len(n) == 5:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(old, dest, p)
    monkeypatch.setattr(store_export, "put", put)
    text = refuses("no room on the disk")
    assert "nothing was changed" in text and "\n" not in text and not list(home.glob("replaced-*"))
    as_before(home, was, on)


def test_an_export_that_is_not_what_the_store_has_stops_it(home, on, monkeypatch):
    was, real = state(home, on), store_back.write

    def write(live, dest, home=None):
        n = real(live, dest, home)
        p = os.path.join(dest, "tasks", T, "task.json")
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text.replace("Alpha", "Beta", 1))
        return n
    monkeypatch.setattr(store_back, "write", write)
    assert T in refuses("nothing was changed")
    as_before(home, was, on)


def test_a_file_written_past_the_freeze_is_named_and_the_store_stays_on(home, on, monkeypatch):
    p = home / "tasks" / T / "spec.md"
    monkeypatch.setattr(store_off, "_at", lambda s: p.write_text("old code wrote this\n") if s == "swapped" else None)
    assert "spec.md" in refuses("changed while they were put in place")
    assert store_freeze.marker() is None and store.enabled()


# --- an import and the way back ---------------------------------------------------------------------------------------
def test_one_does_not_go_over_the_other(home, on, monkeypatch):
    with store_freeze.hold(store_off.WHY):
        pass                                                    # it died at once: the marker is there, no step yet
    for fn in (store_import.run, store_import.abort):
        with pytest.raises(store.StoreError, match="store off` is not finished"):
            fn(say=lambda s: None)
    assert store_freeze.marker()["why"] == store_off.WHY
    back()
    with store_freeze.hold(store_import.WHY):
        pass
    refuses("store import` is not finished")
    assert store_freeze.marker()["why"] == store_import.WHY and not store.enabled()
