# -*- coding: utf-8 -*-
"""`ccbridge store off` and the import after it: what the review of step 8b found. Goes into tests/. A line `DEFECT ...` says what is wrong;
any other failure is one of the test itself."""
import errno
import os

import pytest

from ccbridge import config, logread, logs, store, store_again, store_back, store_brake, store_freeze, store_import, store_kv, store_load_more, store_off, store_spool, tasks
from store_home import T, put
from store_off_case import again, back, db, files, give_key, home, load, on, refuses, replaced, spool  # noqa: F401 - three are fixtures

BRAKE = "stopall.json"


def right(ok, text):
    if not ok:
        pytest.fail("DEFECT " + text)


def from_file(home):
    return [e.get("argv") for e in load(home, BRAKE)["stopped"]["bg"]]


def from_store():
    return [e.get("argv") for e in store_brake.view(store_load_more.spec(BRAKE))["stopped"]["bg"]]


def stranger(name):
    store_spool.folder().mkdir(mode=0o700, exist_ok=True)
    (store_spool.folder() / name).write_text("what is this")


class Killed(BaseException):
    """As a kill: nothing that catches an `Exception` sees it."""


@pytest.mark.parametrize("step", ("said", "off"))
def test_a_refused_store_off_does_not_make_old_files_the_truth(home, on, monkeypatch, step):
    """Beside it: test_store_off_again.py::test_files_older_than_the_store_are_not_taken_in, the same without the refused run."""
    with monkeypatch.context() as m:
        m.setattr(store_off, "_at", lambda s: stranger("a.txt") if s == step else None)
        refuses("The store stays on")
    os.unlink(store_spool.folder() / "a.txt")
    tasks._switch["sig"] = None
    assert store.enabled() and store_freeze.marker() is None
    tasks.Task(config.home() / "tasks" / T).update(title="Newer")
    config.save({"store": "off"}, defaults=False)
    tasks._switch["sig"] = None
    p = f"tasks/{T}/task.json"
    put(home, p, dict(load(home, p), title="By hand"))
    with store.reader() as r:
        assert r.one("SELECT title FROM tasks WHERE id = %(i)s", {"i": T})["title"] == "Newer"
    try:
        store_import.run(say=lambda s: None)
        said = "the import took the file in"
    except store.StoreError as e:
        said = str(e)
    title = on.admin(f"SELECT title FROM tasks WHERE id = '{T}'")[0][0]
    right(title == "Newer", f"the store's newer title 'Newer' is {title!r} now: {said}")
    assert "not switched off" in said                           # refused for this reason, not for another


def test_an_unconfirmed_change_of_the_brake_keeps_its_commands(home, on, monkeypatch):
    was = from_store()
    assert was and all(was)

    def dies(key, fn):                                          # after the private file, before the COMMIT
        with store.reader() as r:
            fn(r.one("SELECT doc FROM kv WHERE key = %(k)s", {"k": key})["doc"])
        raise Killed
    with monkeypatch.context() as m:
        m.setattr(store_kv, "change", dies)
        with pytest.raises(Killed):
            store_brake.update(store_load_more.spec(BRAKE), lambda d: d["stopped"]["bg"].clear())
    assert from_store() == was                                  # the store still knows it: "old" of the private file
    back()
    right(from_file(home) == was, f"{BRAKE} lost the command of stopped background work: {from_file(home)} for {len(was)} known one(s)")


def test_an_end_behind_a_kill_at_the_last_step_keeps_the_brakes_commands(home, on, monkeypatch):
    was = from_store()
    assert was and all(was)

    def at(step):
        if step == "done":
            raise Killed
    with monkeypatch.context() as m:
        m.setattr(store_off, "_at", at)
        with pytest.raises(Killed):
            store_off.run(say=lambda s: None)
    assert from_file(home) == was and store_freeze.marker()["why"] == store_off.WHY and not store.enabled()
    give_key(on)
    spool()
    back()
    assert load(home, "jobs/j2/result.json") == {"result": "late"}
    right(from_file(home) == was, f"{BRAKE} lost the command of stopped background work: {from_file(home)} for {len(was)} known one(s)")


def test_keep_moves_nothing_when_the_command_is_refused(home, on):
    stranger("a.txt")
    stranger("b.txt")
    text = refuses("b.txt", keep=["a.txt"])
    assert "nothing was changed" in text and store.enabled() and store_freeze.marker() is None
    there = sorted(os.listdir(store_spool.folder()))
    n = on.admin("SELECT count(*) FROM events WHERE ref LIKE 'store-off:keep:%'")[0][0]
    right(there == ["a.txt", "b.txt"] and not replaced(home) and not n,
          f"it said 'nothing was changed', but the spool has only {there}, there are {replaced(home)} and {n} decision event(s)")


def test_keep_of_the_brakes_document_keeps_its_commands(home, on):
    was = from_store()
    assert was and all(was)
    back()
    assert from_file(home) == was
    d = load(home, BRAKE)
    d["stopped"]["bg"] = []
    put(home, BRAKE, d)
    again(keep=[BRAKE])
    now = from_store()
    assert len(now) == len(was)                                 # the row stayed
    right(now == was, f"--keep {BRAKE}: the store's entry is there, its command is not: {now}")


def test_the_swap_never_puts_a_file_over_one_it_did_not_see(home, on, monkeypatch):
    tasks.Task(config.home() / "tasks" / T).append("report.md", "from the store\n")
    p, raw, did = home / "tasks" / T / "task.json", '{"title": "a pane with old code"}', []
    tasks.Task(config.home() / "tasks" / T).update(title="In the store")

    def at(step):
        if step == "moved away" and not p.exists() and not did:
            did.append(step)
            p.write_text(raw)
    monkeypatch.setattr(store_off, "_at", at)
    try:
        store_off.run(say=lambda s: None)
        said = "it ended well"
    except store.StoreError as e:
        said = str(e)
    assert did
    right(any(f.read_text() == raw for f in home.rglob("task.json")), f"a file written during the swap was overwritten and is nowhere: {said}")


def test_a_log_folder_that_comes_back_knows_its_repository(home, on):
    """`logs.cleanup` removes a folder without day files, its repo.json too; later the store has a line of that repository."""
    back()
    d = next(p.parent for p in sorted((home / "logs").glob("*/repo.json")))
    for f in d.iterdir():
        f.unlink()
    d.rmdir()
    again()
    repo = on.admin(f"SELECT path FROM repos WHERE key = '{d.name}'")[0][0]
    logs.write("After the cleanup", repo=repo, kind="milestone", by="orchestrator")
    back()
    assert "After the cleanup" in "".join(f.read_text() for f in d.glob("*.jsonl"))
    got = logread.claude_repo(d.name)
    right((d / "repo.json").exists() and got["path"] == repo, f"logs/{d.name}/ has its lines but no repo.json: the page shows {got['name']!r}, repository {got['path']!r}")


# --- beside the findings -----------------------------------------------------------------------------------------------
def test_every_other_write_of_the_switch_ends_what_store_off_left(home, on):
    back()
    run, name = store_back.last()
    assert run and [name] == replaced(home)
    config.save({"notify": False}, defaults=False)
    assert store_back.last() == (run, name)
    config.save({"store": "on"}, defaults=False)
    config.save({"store": "off"}, defaults=False)               # by hand: the files may be older now
    assert store_back.last() == ("", "")
    with store.reader() as r:
        assert not store_again.away(r)


def test_a_command_that_is_nowhere_stops_it_and_keep_goes_on(home, on):
    f, = home.glob("stopall-private-*.json")
    f.rename(home / "term" / "elsewhere.json")
    text = refuses("nothing was changed")
    assert BRAKE in text and f"--keep {BRAKE}" in text and store.enabled() and store_freeze.marker() is None and not replaced(home)
    back(keep=[BRAKE])
    assert from_file(home) == [None]
    (text,), = on.admin("SELECT text FROM events WHERE kind = 'decision' AND ref LIKE 'store-off:keep:%'")
    assert BRAKE in text


def test_a_refusal_behind_the_move_says_where_the_kept_file_is(home, on, monkeypatch):
    stranger("a.txt")
    said = []
    monkeypatch.setattr(store_off, "_at", lambda s: stranger("b.txt") if s == "switch" else None)
    with pytest.raises(store.StoreError, match="b.txt"):
        store_off.run(keep=["a.txt"], say=said.append)
    name = replaced(home)[0]
    assert (home / name / "spool" / "a.txt").exists() and f"{name}/spool/a.txt" in said[-1] and "put it back" in said[-1]
    assert store.enabled() and store_freeze.marker() is None


def test_no_room_leaves_the_kept_file_in_the_spool(home, on, monkeypatch):
    stranger("a.txt")

    def full(*_a, **_k):
        raise OSError(errno.ENOSPC, "no room")
    with monkeypatch.context() as m:
        m.setattr(store_back, "write", full)
        refuses("no room", keep=["a.txt"])
    assert os.listdir(store_spool.folder()) == ["a.txt"] and not replaced(home)


def test_a_file_system_without_hard_links_is_swapped_all_the_same(home, on, monkeypatch):
    tasks.Task(config.home() / "tasks" / T).update(title="In the store")

    def none(*_a, **_k):
        raise OSError(errno.EPERM, "no links here")
    monkeypatch.setattr(os, "link", none)
    back()
    assert load(home, f"tasks/{T}/task.json")["title"] == "In the store"


def test_the_file_that_stopped_the_swap_is_moved_aside_by_the_next_run(home, on, monkeypatch):
    tasks.Task(config.home() / "tasks" / T).update(title="In the store")
    p, did = home / "tasks" / T / "task.json", []

    def at(step):
        if step == "moved away" and not p.exists() and not did:
            did.append(step)
            p.write_text('{"title": "a pane"}')
    with monkeypatch.context() as m:
        m.setattr(store_off, "_at", at)
        text = refuses("do it again")
    assert f"tasks/{T}/task.json" in text and store.enabled() and store_freeze.marker() is None and not [d for d in replaced(home) if d.endswith(".new")]
    back()
    assert load(home, f"tasks/{T}/task.json")["title"] == "In the store"
    assert '{"title": "a pane"}' in [f.read_text() for f in home.glob(f"replaced-*/tasks/{T}/task.json")]


def test_only_the_repo_json_of_a_log_folder_is_gone(home, on):
    """The import takes that in, though the store would write one beside its own lines."""
    f = next(iter(sorted((home / "logs").glob("*/repo.json"))))
    logs.write("A line of the store", repo=on.admin(f"SELECT path FROM repos WHERE key = '{f.parent.name}'")[0][0], kind="milestone", by="orchestrator")
    back()
    assert "A line of the store" in "".join(x.read_text() for x in f.parent.glob("*.jsonl"))
    f.unlink()
    again()
    back()
    assert f.exists()


def test_a_kept_document_that_was_removed_keeps_its_commands_too(home, on):
    was = from_store()
    back()
    (home / BRAKE).unlink()
    again(keep=[BRAKE])
    assert from_store() == was and all(was)
