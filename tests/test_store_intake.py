# -*- coding: utf-8 -*-
"""`ccbridge log` and the inbox (store_intake.py, logs.py) with store=on: a worker's line is its own job's `now` and can claim no other
job, person or time; a broken or huge file stops nothing; an orchestrator's line is an event with a kind; `--done` closes a needs-ve."""
import contextlib
import datetime
import json
import os
import pwd
import subprocess

import pytest

from ccbridge import cli, config, contract, jobs, jobsays, logs, orch_board, store, store_door_client, store_intake

TASK = "INSERT INTO tasks (id, kind, title, state, doc, created, updated) VALUES ('a', 'task', 't', 'open', '{}', now(), now())"
JOB = "INSERT INTO jobs (id, task_id, kind, state, host, doc, created) VALUES (%(id)s, 'a', 'claude', 'running', 'h', '{}', now())"


@pytest.fixture
def w(store_db, tmp_path):
    (tmp_path / "store-home" / "config.json").write_text(json.dumps({"store": "on"}))
    w = store.writer("pane 1")
    with w.transaction() as tx:
        tx.run(TASK)
        for j in ("j1", "j2"):
            tx.run(JOB, {"id": j})
    return w


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    monkeypatch.chdir(r)
    return os.path.realpath(r)


@pytest.fixture
def who(monkeypatch):
    """`who(by, job)`: whose process this is (`logs.identity` itself: tests/test_log_write_cli.py)."""
    def be(by, job=None):
        monkeypatch.setattr(logs, "identity", lambda snapshot=None: (by, job))
    be("pane 2")
    return be


def rows(sql, **args):
    with store.reader() as r:
        return r.all(sql, args)


def now(job="j1"):
    [r] = rows("SELECT now_text, now_at, state, version FROM jobs WHERE id = %(j)s", j=job)
    return r


def age(at):
    return (datetime.datetime.now(datetime.timezone.utc) - at).total_seconds()


def put(job, doc):
    d = logs.inbox() / job
    d.mkdir(parents=True, exist_ok=True)
    (d / "now.json").write_text(json.dumps(doc, ensure_ascii=False))
    return d / "now.json"


def test_store_intake_untrusted_a_worker_line_is_its_jobs_now_and_nothing_else(w, who):
    who("t9-demo/j1", "j1")
    assert cli.main(["log", "--kind", "needs-ve", "--level", "error", "reading the parser"]) == 0
    assert cli.main(["log", "fixing the parser"]) == 0
    assert (os.listdir(logs.root()), os.listdir(logs.inbox()), os.listdir(logs.inbox() / "j1")) == (["inbox"], ["j1"], ["now.json"])
    assert store_intake.take()["now"] == 1
    n = now()
    assert (n["now_text"], n["state"], n["version"]) == ("fixing the parser", "running", 1) and now("j2")["now_text"] is None
    assert 0 <= age(n["now_at"]) < 60
    assert store_intake.take()["now"] == 0 and rows("SELECT * FROM events") == []


def test_store_intake_untrusted_the_file_can_claim_no_job_person_or_time(w):
    f = put("j1", {"msg": "I am j2", "job": "j2", "by": "ve", "at": "2001-01-01T00:00:00Z", "state": "done", "kind": "needs-ve", "person": "bo"})
    for t in (1, 9e9):                                  # a program can set the modification time, not the one that is read
        os.utime(f, (t, t))
        assert store_intake.take()["now"] == 1
        n = now()
        assert (n["now_text"], n["state"]) == ("I am j2", "running") and 0 <= age(n["now_at"]) < 60
    assert now("j2")["now_text"] is None and rows("SELECT * FROM events") == []


BAD = {"huge": b'{"msg": "' + b"x" * 5000 + b'"}', "json": b"{", "nested": b"[" * 1000, "no msg": b"{}", "number": b'{"msg": 5}',
       "empty": b'{"msg": " \\u0000 "}', "link": None, "folder link": None, "pipe": None, "folder": None, "hard link": None}


@pytest.mark.parametrize("bad", BAD)
def test_store_intake_untrusted_a_broken_file_stops_nothing(w, tmp_path, bad):
    f = put("j1", {"msg": "x"})
    (tmp_path / "other").mkdir()
    secret = tmp_path / "other" / "now.json"
    secret.write_text(json.dumps({"msg": "a password"}))
    if BAD[bad] is not None:
        f.write_bytes(BAD[bad])
    else:
        f.unlink()
        if bad == "link":
            f.symlink_to(secret)
        elif bad == "hard link":
            os.link(secret, f)
        elif bad == "pipe":
            os.mkfifo(f)
        elif bad == "folder":
            f.mkdir()
        else:
            f.parent.rmdir()
            f.parent.symlink_to(secret.parent)
    put("j2", {"msg": "still heard"})
    (logs.inbox() / "no such job").mkdir()
    (logs.inbox() / "plain").write_text("x")
    got = store_intake.take()
    assert got["now"] == 1 and [j for j, _ in got["refused"]] == ["j1"] and got["later"] is None
    assert now()["now_text"] is None and now("j2")["now_text"] == "still heard"


def test_store_intake_untrusted_control_and_direction_characters_go(w):
    put("j1", {"msg": "a\u202eb\x1b[31m\u200bc\n d" + "ệ" * 150})
    store_intake.take()
    assert now()["now_text"] == "ab[31mc d" + "ệ" * 150


def test_store_intake_untrusted_the_longest_line_a_worker_may_write_comes_in(w):
    for msg in ("😀" * 200, '"\\' * 100, "\x01" * 199 + "x"):
        logs.set_now("j1", msg)
        got = store_intake.take()
        assert got["refused"] == [] and got["now"] == 1, msg[:5]
    with pytest.raises(logs.LogError):
        logs.set_now("j1", "x" * 201)


def test_store_intake_untrusted_an_ended_jobs_inbox_goes(w):
    put("j1", {"msg": "late"})
    with w.transaction() as tx:
        tx.run("UPDATE jobs SET state = 'done', ended = now() WHERE id = 'j1'")
    assert store_intake.take()["now"] == 0 and now()["now_text"] is None and os.listdir(logs.inbox()) == []


def test_store_intake_untrusted_a_worker_without_a_job_is_refused(w, who, repo):
    who("worker")
    assert cli.main(["log", "--kind", "milestone", "x"]) == 2
    assert not logs.root().exists() and rows("SELECT * FROM events") == []


def test_store_log_quiet_an_orchestrators_line_is_an_event_with_a_kind(w, who, repo, capsys):
    for argv in (["log", "x"], ["log", "--kind", "progress", "x"]):
        assert cli.main(argv) == 2 and "say what the line is" in capsys.readouterr().err
    kinds = ["merge", "decision", "problem", "milestone"]
    for kind in kinds:
        assert cli.main(["log", "--kind", kind, "--level", "warn", "The queue survives a restart"]) == 0
    got = rows("SELECT * FROM events ORDER BY id")
    assert [e["kind"] for e in got] == kinds and not logs.root().exists()
    assert {(e["actor"], e["trust"], e["from_role"], e["to_role"], e["level"], e["repo"]) for e in got} == {
        ("pane 2", "orchestrator", "orchestrator", None, "warn", logs.repo_key(repo))}
    assert rows("SELECT path FROM repos") == [{"path": repo}]


def test_store_log_quiet_done_closes_a_needs_ve_line_once(w, who, repo, capsys, monkeypatch):
    assert cli.main(["log", "--kind", "needs-ve", "Plug the backup disk in"]) == 0
    [e] = rows("SELECT id, to_role, closed_at FROM events")
    assert f"--done {e['id']}" in capsys.readouterr().out and e["to_role"] == "ve" and e["closed_at"] is None
    assert cli.main(["log", "--done", str(e["id"])]) == 0
    assert capsys.readouterr().out == "done: Plug the backup disk in\n"
    [c] = rows("SELECT closed_at, closed_by FROM events")
    assert c["closed_at"] and c["closed_by"] == "pane 2"
    assert cli.main(["log", "--done", str(e["id"])]) == 0 and "was done before" in capsys.readouterr().out
    assert rows("SELECT closed_at, closed_by FROM events") == [c]
    cli.main(["log", "--kind", "milestone", "Stage one is done"])
    other = rows("SELECT id FROM events WHERE kind = 'milestone'")[0]["id"]
    for bad in (other, 0, -1, 10**30, 999):
        assert cli.main(["log", "--done", str(bad)]) == 2 and "no needs-ve line" in capsys.readouterr().err
    assert cli.main(["log", "--done", str(e["id"]), "and more"]) == 2

    def refuse():
        raise cli.OrchestratorError("refused: a worker")
    monkeypatch.setattr("ccbridge.orch_base.refuse_inside_worker", refuse)
    assert cli.main(["log", "--done", str(e["id"])]) == 2


def test_store_log_quiet_ccbridges_own_lines_are_events_of_ccbridge(w, who, repo):
    logs.write("fast-forward done before the restart", repo=repo, source="mergeq")
    logs.write("the Eureka waits", repo=repo, level="warn", source="eureka", by="board")
    got = rows("SELECT kind, from_role, trust, actor, level FROM events ORDER BY id")
    assert got == [{"kind": "system", "from_role": "merge_queue", "trust": "ccbridge", "actor": "pane 2", "level": "info"},
                   {"kind": "system", "from_role": "ccbridge", "trust": "ccbridge", "actor": "board", "level": "warn"}]
    assert not logs.root().exists()


def test_store_intake_untrusted_tick_takes_in_and_a_server_that_is_away_is_a_line(w, monkeypatch):
    put("j1", {"msg": "from tick"})
    assert logs.intake({"store": "off"}) == [] and now()["now_text"] is None
    text, _ = orch_board.tick_items(dict(cli.config.load(), store="on"), window=False)
    assert now()["now_text"] == "from tick" and "the store" not in text
    p = store.folder() / "server.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), run=str(p.parent / "nowhere"))))
    store.close()
    [line] = logs.intake({"store": "on"})
    assert "the store is down" in line


def test_store_intake_untrusted_an_ended_jobs_inbox_goes_with_folders_in_it(w, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep").write_text("x")
    put("j1", {"msg": "late"})
    d = logs.inbox() / "j1"
    (d / "sub" / "a" / "b").mkdir(parents=True)
    (d / "sub" / "a" / "f").write_text("x")
    (d / "link").symlink_to(other)
    (d / "sub" / "link").symlink_to(other)
    (d / "shut" / "in").mkdir(parents=True)
    (d / "shut" / "in").chmod(0)
    (d / "shut").chmod(0)
    d.chmod(0o500)
    put("j2", {"msg": "still heard"})
    with w.transaction() as tx:
        tx.run("UPDATE jobs SET state = 'done', ended = now() WHERE id = 'j1'")
    assert store_intake.take()["now"] == 1
    assert os.listdir(logs.inbox()) == ["j2"] and (other / "keep").read_text() == "x"


def test_store_intake_untrusted_many_and_deep_folders_go_in_bounded_rounds(w, monkeypatch):
    d = logs.inbox() / "j1"
    d.mkdir(parents=True)
    for i in range(150):
        (d / f"d{i}").mkdir()
        (d / f"d{i}" / "f").write_text("x")
    fd = os.open(d, os.O_RDONLY)
    for _ in range(1500):                       # deeper than a path or a recursion may be
        os.mkdir("deep", dir_fd=fd)
        up, fd = fd, os.open("deep", os.O_RDONLY, dir_fd=fd)
        os.close(up)
    os.close(fd)
    with w.transaction() as tx:
        tx.run("UPDATE jobs SET state = 'done', ended = now() WHERE id = 'j1'")
    gone, real = [], os.unlink
    monkeypatch.setattr(store_intake.os, "unlink", lambda *a, **kw: (gone.append(a), real(*a, **kw)))
    rounds = 0
    while d.exists():
        before, rounds = len(gone), rounds + 1
        store_intake.take()
        assert len(gone) - before <= 2 * store_intake.ENTRIES and rounds < 100
    assert rounds > 1 and len(gone) == 150


def test_store_intake_untrusted_a_worker_is_told_that_its_kind_is_not_kept(w, who, capsys):
    who("t9-demo/j1", "j1")
    for kind in ("needs-ve", "milestone"):
        assert cli.main(["log", "--kind", kind, "Plug in the backup disk"]) == 0
        out = capsys.readouterr().out
        assert f"{kind} line reaches nobody" in out and "ask(" in out
    for argv in (["log", "reading"], ["log", "--kind", "progress", "reading"]):
        assert cli.main(argv) == 0 and capsys.readouterr().out == ""
    for text in (contract.beacon_prompt("t1", "s"), contract.beacon_prompt("t1", "s", mast="m"), contract.job_contract()):
        assert contract.LOG_RULE_ON in text and "needs-ve" not in text       # store=on
    assert contract.MAST_LOG_LINE in contract.beacon_prompt("t1", "s", mast="m")
    config.save({"store": "off"})
    assert contract.job_contract() == contract.CONTRACT and contract.LOG_RULE in contract.beacon_prompt("t1", "s")


def test_store_log_quiet_a_saved_line_is_not_reported_as_failed(w, who, repo, capsys, monkeypatch):
    def busy(*a, **kw):
        raise store.Down("the store is down (no free connection)")
    with monkeypatch.context() as m:
        m.setattr(store, "reader", busy)
        assert cli.main(["log", "--kind", "needs-ve", "Plug the backup disk in"]) == 0
    [e] = rows("SELECT id FROM events")
    assert f"--done {e['id']}" in capsys.readouterr().out
    real, broke = store.Writer.transaction, []

    @contextlib.contextmanager
    def lost(self, wait=store.WAIT):            # the first commit is made, its answer is lost
        with real(self, wait) as tx:
            yield tx
        if not broke:
            broke.append(1)
            err = store.Down("the connection broke")
            err.begun = True
            raise err
    monkeypatch.setattr(store.Writer, "transaction", lost)
    got = store_intake.line("Stage one is done", "milestone", "info", repo, "pane 2")
    assert broke and rows("SELECT id FROM events WHERE kind = 'milestone'") == [{"id": got}]


def test_store_log_quiet_a_line_belongs_to_the_person_who_runs_it(w, who, repo, capsys):
    assert cli.main(["log", "--kind", "needs-ve", "one person"]) == 0
    with w.transaction() as tx:
        tx.run("UPDATE people SET account = 'x-ve'")
        tx.run("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', %(a)s, 2)", {"a": pwd.getpwuid(os.getuid()).pw_name})
    store_door_client.drop()                    # each command is a process, with a line of its own to the door
    assert cli.main(["log", "--kind", "needs-ve", "the second person"]) == 0
    with w.transaction() as tx:
        tx.run("UPDATE people SET account = 'x-bo' WHERE id = 'bo'")
    store_door_client.drop()
    assert cli.main(["log", "--kind", "needs-ve", "nobody"]) != 0       # refused, never guessed
    assert "is no active person" in capsys.readouterr().err
    assert [(r["text"], r["person"]) for r in rows("SELECT text, person FROM events WHERE kind = 'needs-ve' ORDER BY id")] == [
        ("one person", "ve"), ("the second person", "bo")]


def test_store_intake_a_lost_jobs_ideas_are_kept_before_its_inbox_goes(w):
    for j in ("j1", "j2"):
        jobsays.put_idea(j, "the lexer leaks", "a.py")
    with w.transaction() as tx:
        tx.run("UPDATE jobs SET state = 'lost', ended = now() WHERE id = 'j1'")
        tx.run("UPDATE jobs SET state = 'done', ended = now() WHERE id = 'j2'")       # its runner took them
    store_intake.take()
    store_intake.take()
    assert not (logs.inbox() / "j1").exists() and not (logs.inbox() / "j2").exists()
    a, b = (jobs.Job(config.jobs_dir() / j) for j in ("j1", "j2"))
    assert jobsays.left(a)["ideas"] == [{"text": "the lexer leaks", "file": "a.py"}] and jobsays.told(a).startswith("; 1 idea(s)")
    assert jobsays.SAVED not in b.meta and jobsays.told(b) == ""
    # its worker outlived the runner and sends more: added, equal ones once, at most IDEAS, and the rest is said
    jobsays.put_idea("j1", "the lexer leaks", "a.py")
    for n in range(4):
        jobsays.put_idea("j1", f"late {n}")
    store_intake.take()
    assert [x["text"] for x in jobsays.left(a)["ideas"]] == ["the lexer leaks", "late 0", "late 1", "late 2", "late 3"]
    assert "ideas_left_out" not in jobsays.left(a)
    jobsays.put_idea("j1", "one too many")
    store_intake.take()
    assert len(jobsays.left(a)["ideas"]) == 5 and "over 5" in jobsays.left(a)["ideas_left_out"][0]
    assert not (logs.inbox() / "j1").exists()
