# -*- coding: utf-8 -*-
"""The slow round of the queue (`queue_round`): waiting tasks start without `tick` or `watch`. Once, and only when they may: tests/test_queue_round_race.py.

test_queue_round_*: the rules, with the fake starts of tests/test_pause.py. TestQueueRoundLoop: the real thread and its
detached step."""
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pause import w  # noqa: E402,F401  (a fixture)
from test_req_bg import bgenv  # noqa: E402,F401  (a fixture of `w`'s file)
from test_resources import ResBase  # noqa: E402
from test_stopall import env  # noqa: E402,F401  (the fixture under `w`)

from ccbridge import config, corehome, graphserver, jobs, orch_board, orch_person, pause_step, person_runner, queue_round  # noqa: E402


def cfg(**more):
    return dict(config.load(), queue_round="on", recover_after_boot=False, **more)


def queued(w, title, ts, **fields):  # noqa: F811
    t, _ = w.task(title, job=None)
    t.update(status="queued", queued_ts=ts, **fields)
    return t


@pytest.fixture
def spawned(monkeypatch):
    got = []
    monkeypatch.setattr(queue_round, "_spawn", lambda: got.append(1))
    return got


# --- what it starts ------------------------------------------------------------------------------------------------------
def test_queue_round_starts_what_waits_in_order_up_to_the_limit(w, spawned):  # noqa: F811
    old, new, third = queued(w, "new", 200.0), queued(w, "old", 100.0), queued(w, "third", 300.0)
    old, new = new, old
    queue_round.look(cfg(max_parallel=2))
    assert spawned == [1] and w.starts == []                     # the look itself starts nothing
    out = queue_round.step(cfg(max_parallel=2))
    assert w.ids() == [old.id, new.id] and [ln.split()[3] for ln in out] == w.ids()
    assert third.status() == "queued"
    queue_round.look(cfg(max_parallel=2))
    assert spawned == [1]                                        # full: no step
    old.last_job.update(status="done")
    queue_round.look(cfg(max_parallel=2))
    assert spawned == [1, 1]
    queue_round.step(cfg(max_parallel=2))
    assert w.ids() == [old.id, new.id, third.id]


def test_queue_round_is_the_same_loop_as_tick(w, monkeypatch):  # noqa: F811
    seen = []
    real = queue_round.start_queued
    monkeypatch.setattr(queue_round, "start_queued", lambda *a, **k: seen.append(1) or real(*a, **k))
    t = queued(w, "a", 1.0)
    text, _items = orch_board.tick_items(config.load(), window=False)
    assert seen == [1] and f"started queued task {t.id}" in text and w.ids() == [t.id]


def test_queue_round_another_persons_task_stays(w, spawned, monkeypatch):  # noqa: F811
    his, mine = queued(w, "his", 1.0), queued(w, "mine", 2.0)
    monkeypatch.setattr(orch_person, "mine", lambda t, pid=None: t.id != his.id)
    queue_round.step(cfg())
    assert w.ids() == [mine.id] and his.status() == "queued"
    queue_round.look(cfg())
    assert spawned == []


def test_queue_round_nothing_but_starts(w, monkeypatch):  # noqa: F811
    """No merge runner, no recovery, no automatic step: only `start_queued`."""
    from ccbridge import next_step, orch_auto, orch_merge, recover
    for m, name in ((orch_merge, "merge_tick"), (recover, "tick_run"), (recover, "run"), (next_step, "run"), (orch_auto, "rounds")):
        monkeypatch.setattr(m, name, lambda *a, **k: pytest.fail("the round only starts queued tasks"))
    done, _ = w.task("ended", job="needs_human")
    t = queued(w, "a", 1.0)
    queue_round.step(cfg())
    assert w.ids() == [t.id] and len(done.jobs) == 1


# --- the setting, and who runs it ---------------------------------------------------------------------------------------------
def test_queue_round_the_setting(w, spawned, monkeypatch):  # noqa: F811
    t = queued(w, "a", 1.0)
    assert config.load()["queue_round"] == "core" and not queue_round.on(config.load())         # one account: as before
    assert queue_round.look(config.load()) == [] and queue_round.step(config.load()) == [] and spawned == []
    monkeypatch.setattr(corehome, "is_person", lambda: True)
    assert queue_round.on(config.load()) and not queue_round.on(dict(config.load(), queue_round="off"))
    queue_round.look(dict(cfg(), queue_round="core"))
    assert spawned == [1] and t.status() == "queued"
    with pytest.raises(SystemExit, match="queue_round"):
        config.save({"queue_round": "yes"})


def test_queue_round_stands_in_the_board_and_in_a_persons_program(monkeypatch):
    import inspect
    assert "queue_round" in inspect.getsource(graphserver.serve)
    began = []
    for mod, name in ((person_runner.term_server, "_loops"), (pause_step, "start_loop"), (person_runner.store_spoolhand, "start"),
                      (person_runner.mergeq_hand, "start"), (person_runner.card_slot, "start_loop"), (person_runner.store_public, "keep"),
                      (person_runner, "_newer"), (person_runner, "_recover")):
        monkeypatch.setattr(mod, name, lambda *a: None)
    monkeypatch.setattr(queue_round, "start_loop", began.append)
    done = person_runner.loops()
    done.set()
    assert began == [done]


def test_queue_round_looks_soon_after_a_job_ended(monkeypatch):
    child, looks = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", "job-1"], stdin=subprocess.PIPE), []
    ready = threading.Event()

    def look():
        looks.append(time.monotonic())
        queue_round.EVERY = 1000.0                               # the next slow look is far away: only the end can bring it
        ready.set()
        return [(child.pid, "job-1")] if len(looks) == 1 else []
    monkeypatch.setattr(queue_round, "look", look)
    monkeypatch.setattr(queue_round, "LOOK_S", 0.02)
    monkeypatch.setattr(queue_round, "EVERY", 0.05)
    done = queue_round.start_loop()
    try:
        assert ready.wait(20)
        time.sleep(0.2)
        assert len(looks) == 1                                   # it runs: no look
        child.stdin.close()
        child.wait(20)
        limit = time.time() + 20
        while len(looks) == 1 and time.time() < limit:
            time.sleep(0.01)
        assert len(looks) == 2
    finally:
        done.set()
        child.kill()
        child.wait()
        child.stdin.close()


class TestQueueRoundLoop(ResBase):
    def test_queue_round_a_waiting_task_starts_without_tick(self):
        """The thread of a standing program and its detached step, real processes: the task starts after the first one's job ends."""
        self.configure("max_parallel=1", "queue_round=on", "recover_after_boot=false")
        self.task(env={"FAKE_BEACON_WAIT_FILE": self.go("first")})
        waits, _ = self.task()
        code = ("import sys\nfrom ccbridge import queue_round\nqueue_round.EVERY, queue_round.LOOK_S = 0.5, 0.1\n"
                "done = queue_round.start_loop()\nsys.stdin.read()\ndone.set()")
        p = subprocess.Popen([sys.executable, "-c", code], env=self.env, cwd=str(self.tmp), stdin=subprocess.PIPE)
        try:
            time.sleep(1.5)
            self.assertEqual(waits.jobs, [])                     # no room yet
            self.release("first")
            limit = time.time() + 60
            while not waits.jobs and time.time() < limit:
                time.sleep(0.1)
            self.assertEqual(len(waits.jobs), 1, (Path(self.env["CCBRIDGE_HOME"]) / "queue-round.log").read_text())
        finally:
            p.stdin.close()
            p.wait(20)
        limit = time.time() + 60
        while jobs.active_jobs() and time.time() < limit:
            time.sleep(0.1)
