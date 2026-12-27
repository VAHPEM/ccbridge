# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 3.1; step 6a): the end of a job is never lost. The runner writes a signed file, then the row, then the
file goes; a server that is away before the end, during it or for the whole job, a full disk, a kill in between: the end comes in, once, and it
beats `lost`, also late."""
import json
import os
import signal
import time

import pytest

import store_both
import test_ccbridge
from test_store_jobs_rows import child, clean, row, runs_here  # noqa: F401  (`clean` is a fixture)
from test_store_people import lose_answer
from test_store_tasks_core import events, on  # noqa: F401  (`on` is a fixture)

from ccbridge import jobs, jobtokens, store, store_jobrun, store_spool, tasks

DONE = {"status": "done", "report": {"STATUS": "done"}}
RUNNER = ("import os\nj.p('runner.pid').write_text(str(os.getpid()))\nfrom ccbridge import store_door_switch\nwith store_door_switch.core_thread(): store_jobs.name_runner(j)\nassert j.own()\n"
          "j.update(status='running', runner_pid=os.getpid())\n")


def spooled():
    d = store_spool.folder()
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def said(db, text):
    return [e[2] for e in events(db)].count(text)


def full(name, data):
    raise OSError(28, "No space left on device")


@pytest.fixture
def mine(on, tmp_path, monkeypatch):
    monkeypatch.setattr(store_jobrun, "RETRY", 0.0)
    j = jobs.new_job("work", "claude", cwd=str(tmp_path / "tree"))
    runs_here(j)
    j.update(status="running", runner_pid=os.getpid())
    return j


def ended(db, j):
    """The end is in the row, whole, and was said once."""
    state, over, doc, result = row(db, j)
    assert (state, over, result) == ("done", True, DONE) and doc["exit_code"] == 0 and spooled() == []
    assert said(db, "job ended: done: work") == 1


def test_store_jobs_end_the_file_is_there_before_the_row(on, mine, monkeypatch):
    seen, real = [], store.JobWriter.job

    def job(self, fn, version=None, ref=None):
        seen.append((spooled(), row(on, mine)[0]))
        return real(self, fn, version, ref)
    monkeypatch.setattr(store.JobWriter, "job", job)
    mine.end("done", dict(DONE), exit_code=0)
    assert len(seen) == 1 and len(seen[0][0]) == 1 and seen[0][1] == "running"
    ended(on, mine)


@pytest.mark.parametrize("when", ["before", "since the start"])
def test_store_jobs_end_server_away(on, mine, tmp_path, when):
    with store_both.down(tmp_path / "store-home"):
        if when != "before":
            mine.child_pid = 99
            mine.update(ran={"model": "m"})
        mine.end("done", dict(DONE), exit_code=0)
        assert mine.meta["status"] == "done" and mine.result == DONE            # its own process knows it
        assert spooled() and all(x.startswith(mine.id) for x in spooled())
    assert row(on, mine)[0] == "running"
    assert store_spool.take()["refused"] == []
    ended(on, mine)
    if when != "before":
        assert row(on, mine)[2]["child_pid"] == 99 and row(on, mine)[2]["ran"] == {"model": "m"}


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("disk", ["disk", "no disk"])
def test_store_jobs_end_server_goes_while_it_is_saved(on, mine, monkeypatch, saved, disk):
    """The answer to the COMMIT is lost, whether it was saved or not; with no room for the file either, the row is looked at and written once."""
    if disk == "no disk":
        monkeypatch.setattr(store_spool, "_put", full)
    lost = lose_answer(monkeypatch, store.Down("it broke while saving"), lambda: True, saved=saved)
    mine.end("done", dict(DONE), exit_code=0)
    assert lost
    store_spool.take()
    ended(on, mine)


def test_store_jobs_end_no_disk_and_no_server_is_tried_until_one_is_back(on, mine, tmp_path, monkeypatch):
    monkeypatch.setattr(store_spool, "_put", full)
    away, naps, real = store_both.down(tmp_path / "store-home"), [], time.sleep
    away.__enter__()

    def sleep(s):
        if s < 1:                               # a connection's own wait
            return real(s)
        naps.append(s)
        if len(naps) == 2:
            away.__exit__(None, None, None)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(store, "WAIT", 0.1)
    mine.end("done", dict(DONE), exit_code=0)
    assert len(naps) >= 2
    ended(on, mine)


def test_store_jobs_end_what_the_database_cannot_hold(on, mine):
    mine.end("done", {"status": "done", "text": "a\0b\ud800", "cost": float("nan"), "huge": "x" * (store_jobrun.MOST + 5)}, exit_code=0)
    r = row(on, mine)[3]
    assert (r["status"], r["cost"]) == ("done", None) and "\0" not in r["text"] and r["huge"].startswith("left out") and spooled() == []


@pytest.mark.parametrize("point", ["before the row", "before the file goes"])
def test_store_jobs_end_a_killed_runner(on, tmp_path, point):
    """Killed between the file and the row, or between the row and the file's end: the next look at the job finds its end, never `lost`."""
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    where = {"before the row": "store.JobWriter.job = die", "before the file goes": "store_spool.os.unlink = die"}[point]
    p = child(on, j, RUNNER + "import signal\nfrom ccbridge import store_spool\ndef die(*a, **k): os.kill(os.getpid(), signal.SIGKILL)\n"
              f"{where}\nj.end('done', {DONE!r}, exit_code=0)\n")
    assert p.wait(30) == -signal.SIGKILL and len(spooled()) == 1
    assert row(on, j)[0] == ("running" if point == "before the row" else "done")
    assert j.status() == "done"
    store_spool.take()
    ended(on, j)


def test_store_jobs_end_a_signed_end_beats_lost_also_late(on, tmp_path):
    t = tasks.new_task("one", repo=str(tmp_path))
    tree = str(tmp_path / "tree")
    a = jobs.new_job("work", "claude", cwd=tree, task=t.id)
    p = child(on, a, RUNNER + "from ccbridge import store_spool\nstore_spool.Spool.store = lambda self, rec, writer=None: not self.write(rec)\n"
              f"j.end('done', {DONE!r}, exit_code=0)\n")
    assert p.wait(30) == 0 and len(spooled()) == 1
    late = store_spool.folder() / spooled()[0]
    late.rename(tmp_path / "later")                                 # nobody sees it yet
    assert a.status() == "lost"
    b = jobs.new_job("next", "claude", cwd=tree, task=t.id)
    assert row(on, a)[0] == "lost"
    (tmp_path / "later").rename(late)
    store_spool.take()
    ended(on, a)
    assert row(on, b)[:2] == ("starting", False)
    assert any(e[0] == "problem" and b.id in e[2] for e in events(on, t))


def test_store_jobs_end_a_stopped_job_keeps_its_first_end(on, mine):
    on.admin("UPDATE jobs SET state = 'stopped', ended = now(), version = version + 1")
    mine.end("done", dict(DONE), exit_code=0)
    assert row(on, mine)[0] == "stopped" and row(on, mine)[3] == DONE and spooled() == []


LINE = {"type": "result", "subtype": "success", "session_id": "s1", "total_cost_usd": 0.5, "is_error": False,
        "usage": {"input_tokens": 10, "output_tokens": 5}, "modelUsage": {"m": {"inputTokens": 10, "outputTokens": 5, "costUSD": 0.5}}}


def test_store_jobs_end_the_usage_is_measured_without_the_server(on, tmp_path):
    """The runner measures its usage from the session files; that a younger job exists asks the store nothing."""
    j = jobs.new_job("work", "claude", cwd=str(tmp_path / "a"), session_id="s1")
    runs_here(j)
    j.update(status="running", runner_pid=os.getpid())
    j.p("stream.jsonl").write_text(json.dumps(LINE) + "\n")
    jobs.new_job("zz later", "claude", cwd=str(tmp_path / "b"), session_id="s1")
    there = jobtokens.stored(j)
    with store_both.down(tmp_path / "store-home"):
        assert jobtokens.stored(j) == there and there["usage"]["usd"] == 0.5


def test_store_jobs_end_a_resumed_job_keeps_its_usage_without_the_server(on, tmp_path):
    """What its session had used before it is subtracted, over a chain of two parents: the row names them from its start on."""
    def job(name, usd, tokens, **more):
        j = jobs.new_job(name, "claude", cwd=str(tmp_path / "a"), session_id="s1", **more)
        j.p("stream.jsonl").write_text(json.dumps(dict(LINE, total_cost_usd=usd, modelUsage={"m": {"inputTokens": tokens, "outputTokens": 5,
                                                                                                  "costUSD": usd}})) + "\n")
        return j
    a = job("parent", 0.5, 10)
    a.end("done", {"status": "done"})
    b = job("second", 0.6, 12, parent=a.id, resume=True)
    b.p("stream.jsonl").unlink()                                            # stopped before it said anything
    b.end("stopped", {"status": "stopped"})
    j = job("third", 0.8, 16, parent=b.id, resume=True)
    assert j.meta["resumed"] == [b.id, a.id]
    runs_here(j)
    j.update(status="running", runner_pid=os.getpid())
    there = jobtokens.stored(j)
    with store_both.down(tmp_path / "store-home"):
        assert jobtokens.stored(j) == there and there["usage"]["input"] == 6


class TestStoreJobsEndWhole(store_both.StoreOn, test_ccbridge.Base):
    """A real runner and a real child."""

    def test_the_server_is_away_for_the_whole_job(self):
        self.cc("run", "--cwd", str(self.project), "--prompt", "long SLEEP6")
        j = jobs.resolve()
        self.wait_text(j.p("stream.jsonl"), '"subtype": "init"')
        with store_both.down(self.home, self.db):
            end = time.time() + 60
            while jobs.pid_alive(j.runner_pid, expect=j.id) and time.time() < end:
                time.sleep(0.1)
            self.assertFalse(jobs.pid_alive(j.runner_pid), "the runner went on to its end")
            self.assertTrue(spooled())
        self.assertEqual(j.status(), "done")                        # the look itself takes the end in
        self.assertEqual((j.result["report"]["STATUS"], spooled()), ("done", []))
        log = j.p("runner.log").read_text()
        self.assertIn("the job goes on", log)
        key = bytes(self.db.admin("SELECT spool_key FROM jobs")[0][0]).hex()
        self.assertNotIn(key, log + json.dumps(j.meta))
