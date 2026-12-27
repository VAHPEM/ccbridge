# -*- coding: utf-8 -*-
"""What a job's runner may do at the door (docs/design/STORE.md 3.2, "The runner at the door"): change the one job that this very process runs. The pid and
the start time come from the kernel; a line of a command gets none of it; the database judges the job's row here too."""
import json
import os
import subprocess
import sys

import pytest

from ccbridge import jobs, store, store_door, store_door_client, store_door_list, store_door_runner, store_jobrun, store_jobs, store_jobwriter, store_spool, tasks
from door_case import name_self
from store_cluster import ROOT
from test_store_door import door                                                # noqa: F401
from test_store_door_rights import two                                          # noqa: F401


@pytest.fixture(autouse=True)
def clean():
    yield
    store_jobs._own.clear()
    store_jobs._docs.clear()
    store_door_client._runner.clear()


def job(tmp_path, name="work", **kw):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    return jobs.new_job(name, "claude", cwd=str(d), **kw)


def named(j, pid=None):
    """The row of `j` names this process (or `pid`) as its runner."""
    store_door_client._runner.clear()
    store_door_client.drop()
    j.p("runner.pid").write_text(f"{pid or os.getpid()}\n")
    (store_jobs.name_runner if pid else name_self)(j)
    return j


def runs(j):
    named(j)
    assert store_jobrun.begin(j)
    return store_jobs._own[j.id]


def state(db, j):
    return db.admin("SELECT to_jsonb(j)::text FROM jobs j WHERE id = %s", (j.id,)) + db.admin("SELECT count(*) FROM events WHERE job_id = %s", (j.id,))


def signed(j, key, change, events=None, n=None, **more):
    body = {"job": j.id, "n": n or 7, "at": store_spool._now().isoformat(), "set": change,
            "events": [{"kind": "state", "from_role": "ccbridge", "text": "x"}] if events is None else events, **more}
    text = json.dumps(body)
    return text, store_spool.sign(key, text)


def call(job_id, name, *args):
    """What a process that says it runs `job_id` gets from the core."""
    return store_jobwriter.RunnerWriter(job_id)._send(name, *args)


def test_store_door_runner_rights_its_own_job_and_no_other_of_the_same_person(door, tmp_path):          # noqa: F811
    mine, other = job(tmp_path), job(tmp_path, "other")
    own = runs(mine)
    assert own.writer._own is None                                              # it never went to the server itself
    mine.update(status="running", a=1)
    assert mine.meta["status"] == "running" and mine.meta["a"] == 1
    before = state(door, other)
    for name, args in (("begin", ()), ("fields", ({"a": 1},)), ("record", signed(other, own.spool.key, {"state": "done"}))):
        with pytest.raises(store.StoreError, match="refused: this process is not the runner of job"):
            call(other.id, name, *args)
    # on its own line, a record that names the other one
    with pytest.raises(store.StoreError, match="no record of job"):
        call(mine.id, "record", *signed(other, own.spool.key, {"state": "done"}))
    assert state(door, other) == before


def test_store_door_runner_rights_the_pid_and_the_start_are_the_kernels(door, tmp_path):               # noqa: F811
    j = named(job(tmp_path))
    assert call(j.id, "begin")["over"] is False
    door.admin("UPDATE jobs SET runner_start = 'Mon Jan 1 00:00:00 2024' WHERE id = %s", (j.id,))       # an earlier process had this number
    with pytest.raises(store.StoreError, match="not the runner"):
        call(j.id, "fields", {"a": 1})                                          # on the line that was let in: asked again for each change
    store_door_client.drop()
    with pytest.raises(store.StoreError, match="not the runner"):
        call(j.id, "begin")
    right = "UPDATE jobs SET host = %s, runner_pid = %s, runner_start = %s WHERE id = %s"
    as_it_was = (store.host(), os.getpid(), jobs.proc_start(os.getpid()), j.id)
    door.admin(right, as_it_was)
    for column, value in (("host", "elsewhere"), ("runner_pid", 1)):
        door.admin(f"UPDATE jobs SET {column} = %s WHERE id = %s", (value, j.id))
        store_door_client.drop()
        with pytest.raises(store.StoreError, match="not the runner"):
            call(j.id, "begin")
        door.admin(right, as_it_was)
        store_door_client.drop()
        assert call(j.id, "begin")["over"] is False
    with pytest.raises(store.StoreError, match="refused"):
        call("no-such-job", "begin")


@pytest.mark.parametrize("bad", ["", "a b", "../x", 7, True, ["x"], {"id": "x"}])
def test_store_door_runner_rights_a_hello_names_a_job(door, bad):                # noqa: F811
    store_door_client._runner.update(pid=os.getpid(), job=bad)
    store_door_client.drop()
    with pytest.raises(store.StoreError, match="refused: that is no job's id"):
        store_door_client._line()


def test_store_door_runner_rights_a_process_below_the_runner_is_not_the_runner(door, tmp_path):         # noqa: F811
    """A worker says it is its runner: the kernel names another pid."""
    j = named(job(tmp_path))
    code = ("import sys\nfrom ccbridge import store_jobwriter, store\nw = store_jobwriter.RunnerWriter(sys.argv[1])\n"
            "try:\n    print('GOT', w.begin())\nexcept store.StoreError as e:\n    print('NO', e)\n")
    p = subprocess.run([sys.executable, "-c", code, j.id], env=door.env(), cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    assert "NO refused: this process is not the runner of job" in p.stdout, p.stdout + p.stderr


SECOND = """import sys
from ccbridge import store, store_jobwriter
w = store_jobwriter.RunnerWriter(sys.argv[1])
for line in sys.stdin:
    try:
        print("KEY", w.begin()[0].hex(), flush=True)
    except store.StoreError as e:
        print("NO", e, flush=True)
"""


def test_store_door_runner_rights_a_command_names_no_second_runner(door, tmp_path):                     # noqa: F811
    """Who runs a job is said once: neither a command nor a process it starts takes the place of the runner, while that one lives or after it."""
    j, free = job(tmp_path), job(tmp_path, "free")
    ps = [subprocess.Popen([sys.executable, "-c", SECOND, j.id], env=door.env(), cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
          for _ in range(2)]

    def asks(p):
        p.stdin.write("\n")
        p.stdin.flush()
        return p.stdout.readline()
    try:
        runner, other = ps
        named(j, runner.pid)
        key = asks(runner)
        assert key.startswith("KEY ") and len(key.split()[1]) == 64
        before = state(door, j)
        for alive in (True, False):
            for pid in (os.getpid(), other.pid):
                with pytest.raises(store.StoreError, match="refused"):
                    store_door_client._runner.clear()
                    j.p("runner.pid").write_text(f"{pid}\n")
                    store_jobs.name_runner(j)
            with pytest.raises(store.StoreError, match="not the runner"):
                call(j.id, "begin")
            assert asks(other).startswith("NO refused") and state(door, j) == before
            store_door_client._runner.clear()
            store_door_client.drop()
            if alive:
                j.p("runner.pid").write_text(f"{runner.pid}\n")
                store_jobs.name_runner(j)                       # the same one again: the answer to the first time may have been lost
                before = state(door, j)
                assert asks(runner) == key
                runner.kill()
                runner.wait()
        # a job that has no runner yet: a command does not name itself, but it names another process, as `spawn_runner` does
        free.p("runner.pid").write_text(f"{os.getpid()}\n")
        with pytest.raises(store.StoreError, match="a command does not name itself"):
            store_jobs.name_runner(free)
        assert door.admin("SELECT runner_pid FROM jobs WHERE id = %s", (free.id,)) == [(None,)]
        named(free, other.pid)
    finally:
        for p in ps:
            p.kill()
            p.wait()


def test_store_door_runner_rights_a_command_has_none_of_its_functions(door, tmp_path):                  # noqa: F811
    j = named(job(tmp_path))
    key = bytes(door.admin("SELECT spool_key FROM jobs WHERE id = %s", (j.id,))[0][0])
    before = state(door, j)
    text, sig = signed(j, key, {"state": "done"})
    for name, args in (("begin", []), ("fields", [{"a": 1}]), ("record", [text, sig])):
        with pytest.raises(store.StoreError, match="only a job's runner calls that"):
            store_door_client._ask({"call": f"store_door_runner.{name}", "args": args})
        with pytest.raises((store.StoreError, OSError)), store_door_client.block("store_tasks.transaction", "block"):       # inside a block of its own
            store_door_client._ask({"call": f"store_door_runner.{name}", "args": args})
        store_door_client.drop()
    assert state(door, j) == before


def test_store_door_runner_rights_a_runner_has_nothing_else(door, tmp_path):     # noqa: F811
    runs(job(tmp_path))
    reads = {f"{m}.{f}" for m, fs in store_door_runner.READS.items() for f in fs}
    listed = {f"{m}.{f}": spec.kind for m, fs in store_door_list.CALLS.items() for f, spec in fs.items()}
    assert reads <= set(listed) and {listed[r] for r in reads} == {"read"}
    for name in listed:
        if name not in reads:
            for key in ("call", "begin"):
                with pytest.raises(store.StoreError, match="a job's runner has no"):
                    store_door_client._ask({key: name, "args": []})
    for name in ("store_door_runner._key", "store_door_runner.greeted", "os.system", "", None, 7, "store_door_runner.begin.x"):
        with pytest.raises(store.StoreError, match="refused"):
            store_door_client._ask({"call": name, "args": []})


def test_store_door_runner_rights_another_persons_job(two, tmp_path):            # noqa: F811
    """Bo's process, named as the runner of Ve's job: the row's person decides."""
    j = named(job(tmp_path))
    before = state(two.db, j)
    with two(), pytest.raises(store.StoreError, match="is ve's, this caller works for bo"):
        call(j.id, "begin")
    assert state(two.db, j) == before


def test_store_door_runner_rights_the_database_judges_the_row(two, tmp_path, monkeypatch):              # noqa: F811
    """With the look at the person taken out of the code, the trigger still refuses: the write runs in the door's role."""
    j = named(job(tmp_path))
    before = state(two.db, j)
    monkeypatch.setattr(store_door_runner.Who, "runs", lambda self, row: None)
    key = bytes(two.db.admin("SELECT spool_key FROM jobs WHERE id = %s", (j.id,))[0][0])
    with two():
        with pytest.raises(store.StoreError, match="is ve's, this caller works for bo"):
            call(j.id, "fields", {"a": 1})
        with pytest.raises(store.StoreError, match="is ve's, this caller works for bo"):
            call(j.id, "record", *signed(j, key, {"state": "done", "ended": store_spool._now().isoformat()}))
    assert state(two.db, j) == before


def test_store_door_runner_rights_what_a_record_may_not_say(two, tmp_path):      # noqa: F811
    t = tasks.new_task("mine", repo=str(tmp_path))
    t.save()
    other = tasks.new_task("another", repo=str(tmp_path))
    other.save()
    j = job(tmp_path, task=t.id)
    key = runs(j).spool.key
    before = state(two.db, j)
    say = {"kind": "state", "from_role": "ccbridge", "text": "x"}
    end = store_spool._now().isoformat()
    text, sig = signed(j, key, {"state": "done"})
    bad = {"another plan": signed(j, key, {}, [dict(say, plan_id=other.id)]), "for ve": signed(j, key, {}, [dict(say, kind="needs-ve")]),
           "as ve": signed(j, key, {}, [dict(say, from_role="ve")]), "trust": signed(j, key, {}, [dict(say, trust="orchestrator")]),
           "a column": signed(j, key, {"person": "bo"}), "the runner": signed(j, key, {"runner_pid": 1}), "its key": signed(j, key, {"spool_key": "x"}),
           "an end without a state": signed(j, key, {"ended": end}), "another task": signed(j, key, {"doc": {"task": other.id}}),
           "another person": signed(j, key, {"doc": {"person": "bo"}}), "a number below one": signed(j, key, {}, n=-1), "a word as number": signed(j, key, {}, n="7"),
           "wrong key": signed(j, b"x" * 32, {"state": "done"}), "changed": (text + " ", sig),
           "no text": (7, "x"), "no signature": (text, None), "a list": ("[]", store_spool.sign(key, "[]"))}
    for how, args in bad.items():
        with pytest.raises(store.StoreError, match="refused|is bo's"):
            call(j.id, "record", *args)
            pytest.fail(how)
    for new in ({"person": "bo"}, {"task": other.id}, {"status": "done"}, {"owner": "bo:app:x"}, [], None, "x"):
        with pytest.raises(store.StoreError):
            call(j.id, "fields", new)
            pytest.fail(str(new))
    assert state(two.db, j) == before


def test_store_door_runner_rights_the_now_line_is_its_own_jobs(door, tmp_path):  # noqa: F811
    j, other = job(tmp_path), job(tmp_path, "other")
    key = runs(j).spool.key
    call(j.id, "record", *signed(j, key, {"now_text": "reads the parser", "now_at": store_spool._now().isoformat()}))
    assert door.admin("SELECT now_text FROM jobs WHERE id = ANY(%s) ORDER BY now_text NULLS LAST", ([j.id, other.id],)) == [("reads the parser",), (None,)]


def test_store_door_runner_rights_a_line_dies_with_its_process(door, tmp_path, monkeypatch):            # noqa: F811
    """Whoever got the open line of a runner that is gone (a child that kept the file) gets nothing over it."""
    j = job(tmp_path)
    p = subprocess.Popen(["sleep", "60"])
    try:
        named(j, p.pid)
        store_door_client.drop()
        real = store_door._peer
        monkeypatch.setattr(store_door, "_peer", lambda sock: (p.pid, real(sock)[1]))
        assert call(j.id, "begin")["over"] is False
        p.kill()
        p.wait()
        with pytest.raises(store.StoreError, match="not the runner"):
            call(j.id, "fields", {"a": 1})
        with pytest.raises(store.StoreError, match="not the runner"):
            store_door_client._ask({"call": "store_jobrows.documents", "args": [[j.id]]})
    finally:
        p.kill()
        p.wait()


def test_store_door_runner_rights_the_key_goes_to_the_runner_alone(door, tmp_path, capfd):              # noqa: F811
    j = job(tmp_path)
    key = runs(j).spool.key.hex()
    j.update(status="running")
    whole = json.dumps([door.admin("SELECT to_jsonb(e)::text FROM events e"), j.meta, store_jobs.store_jobrows.documents([j.id])], default=str)
    assert key not in whole + capfd.readouterr().err
