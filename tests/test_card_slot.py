# -*- coding: utf-8 -*-
"""A card's time slot (docs/design/STORE.md 2.2; `card_slot`, config `card_models`): the model of a card stops for one job and comes back, also when
the job's runner is killed at any point. No real container, model or card: `docker` and `ccb-helper` are stand-ins that write down what they were
asked, and one file says whether "the model" runs."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest
import store_both
import test_resources
from ccbridge import card_slot, cli_jobs, config, corehome, holdroom, jobs, localmodel, orch_ident, person_runner, procenv, proctree, recover, resources, store, store_door_client, store_jobs, store_kv, store_slots, tasks
from test_store_door import door                                                # noqa: F401 - a fixture
from test_store_door_rights import two                                          # noqa: F401 - a fixture
from test_store_door_runner_rights import call, named
from test_store_holds_claim import CARDS, end, held, setup, start
from test_store_holds_start import begin, task
from test_store_tasks_core import on                                            # noqa: F401 - a fixture

KEEPS = {"card0": 16000}                        # 8000 beside the model of card0, 24000 without it; card1 has no model: 16000
MODEL = {"card0": {"container": "some-model", "local": False}}
LOCAL = {"card0": {"container": "some-model"}}

PROGRAM = """#!%s
import json, os, signal, sys, time
d, argv = %r, sys.argv
op = next(w for w in argv[1:] if w in ("stop", "start", "inspect", "state"))
state = open(d + "/state").read()
with open(d + "/asked", "a") as fh:
    fh.write(json.dumps([os.path.basename(argv[0])] + argv[1:]) + "\\n")
kill = open(d + "/kill").read() if os.path.exists(d + "/kill") else ""
def die(at):
    if kill == at:
        os.remove(d + "/kill")
        os.kill(os.getppid(), signal.SIGKILL)
        time.sleep(0.2)
        sys.exit(1)
if op in ("inspect", "state"):
    n = d + "/looks"
    looks = int(open(n).read()) + 1 if os.path.exists(n) else 1
    open(n, "w").write(str(looks))
    if state == "exited" and looks > 1:
        die("at the job's end")
    print({"running": "active", "exited": "inactive"}[state] if op == "state" else state)
elif os.path.exists(d + "/broken-" + op):
    sys.exit("no such thing today")
else:
    die("before the " + op)
    with open(d + "/state", "w") as fh:
        fh.write({"stop": "exited", "start": "running"}[op])
    die("after the " + op)
"""


class World:
    """The stand-ins, first on PATH."""

    def __init__(self, folder):
        self.d = folder / "stand-ins"
        (self.d / "bin").mkdir(parents=True)
        for name in ("docker", "ccb-helper"):
            p = self.d / "bin" / name
            p.write_text(PROGRAM % (sys.executable, str(self.d)))
            p.chmod(0o755)
        (self.d / "state").write_text("running")
        self.path = f"{self.d / 'bin'}{os.pathsep}{os.environ['PATH']}"

    @property
    def state(self):
        return (self.d / "state").read_text()

    def put(self, name, text=""):
        (self.d / name).write_text(text)

    def asked(self, *ops):
        p = self.d / "asked"
        got = [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []
        return [a for a in got if set(ops) & set(a)] if ops else got

    @property
    def starts(self):
        return len(self.asked("start"))


@pytest.fixture
def world(on, tmp_path, monkeypatch):           # noqa: F811
    w = World(tmp_path)
    w.db = on
    monkeypatch.setenv("PATH", w.path)
    monkeypatch.setattr(card_slot, "LOOK_S", 0.05)
    yield w
    store_jobs._own.clear()
    store_jobs._docs.clear()


@pytest.fixture
def clock(monkeypatch):
    c = mock.Mock(t=time.time())
    monkeypatch.setattr(card_slot, "_now", lambda: c.t)
    return c


def slots(model=MODEL, **more):
    setup(CARDS, support_model_keeps=KEEPS, card_models=model, **more)


def dead(db, j):
    """Its starter and runner are gone, its row says nothing of it: as after a `kill -9` or a restart of the machine."""
    db.admin("UPDATE jobs SET doc = (doc - 'starter_pid' - 'starter_start') || '{\"created_ts\": 1}', created = now() - interval '1 hour' WHERE id = %s RETURNING 1", (j.id,))
    store_jobs._docs.clear()
    store_jobs._forget_look()


def local(name):
    me = os.getpid()
    return jobs.new_job(name, "claude", cwd=f"/w/{name}", model="local", starter_pid=me, starter_start=jobs.proc_start(me))


# --- 1: asking ------------------------------------------------------------------------------------------------------------
def test_card_slot_1_is_asked_for_by_an_amount_that_only_the_whole_card_has(world):
    slots()
    got = resources.parse(["card0=20000"])
    assert card_slot.slots_of(got, resources.amounts(got)) == ["card0=20000"]
    names, lines = resources.asked(["card0=20000"])
    assert names == ["card0"] and len(lines) == 1 and "a time slot" in lines[0]
    assert resources.asked(["card0=8000"])[1] == [] == resources.asked(["card0"])[1]
    with pytest.raises(resources.ResourceError, match="24001 of card0 is more than there is: 24000 MiB"):
        resources.parse(["card0=24001"])
    a = start("a", "card0")                     # no number: the room beside the model, as ever
    assert a.meta["held"] == {"card0": 8000} and "slot" not in a.meta and store_slots.notes() == {}
    end(a)
    b = start("b", "card0=20000")
    assert b.meta["held"] == {"card0": 8000} and b.meta["slot"] == ["card0"] and "time slot" in resources.told(b.meta)[0]


def test_card_slot_1_without_a_model_in_the_config_it_is_refused_as_before(world):
    setup(CARDS, support_model_keeps=KEEPS)
    with pytest.raises(resources.ResourceError, match="^20000 of card0 is more than there is: 8000 MiB$"):
        resources.parse(["card0=20000"])


def test_card_slot_1_a_group_takes_a_card_with_room_first(world):
    slots()
    a = start("a", "card=16000")
    assert a.meta["held"] == {"card1": 16000} and "slot" not in a.meta
    with pytest.raises(resources.NotNow):       # card1 could have the room, later: no slot because of a wait
        start("b", "card=16000")
    c = start("c", "card=16001")
    assert c.meta["slot"] == ["card0"]


def test_card_slot_1_the_task_and_the_board_say_that_it_is_one(world, tmp_path):
    slots()
    t = task(tmp_path, "one", "card0=20000")
    assert card_slot.marked(t.data) == ["card0=20000 (time slot)"]
    assert card_slot.marked(task(tmp_path, "two", "card0=2000", "docker").data) == ["card0", "docker"]


@pytest.mark.parametrize("bad", [{"card1": {"container": "x"}}, {"card0": {"container": "-x"}}, {"card0": {"container": "x y"}}, {"card0": {"helper": "a/b"}},
                                 {"card0": {}}, {"card0": {"container": "x", "helper": "x"}}, {"card0": {"container": "x", "local": 1}}, {"card0": "x"}, []])
def test_card_slot_1_a_config_that_cannot_be_used_is_refused(world, bad):
    with pytest.raises(SystemExit, match="card_models"):
        holdroom.check_config({"resources": CARDS, "support_model_keeps": KEEPS, "card_models": bad}, lambda n: True)


# --- 2: the order ---------------------------------------------------------------------------------------------------------
def test_card_slot_2_the_slot_waits_for_who_is_beside_the_model_and_shuts_out_all(world):
    slots()
    a = start("a", "card0=1")
    with pytest.raises(resources.NotNow):
        start("b", "card0=20000")
    assert store_slots.notes() == {}            # the claim that failed left no note
    end(a)
    b = start("b", "card0=20000")
    note = store_slots.notes()["card0"]
    assert (note["job"], note["step"], note["person"]) == (b.id, "owed", b.meta["person"]) and world.asked() == []
    with pytest.raises(resources.NotNow):
        start("c", "card0=1")
    end(b)                                      # the job is over, its model is still owed
    assert held(world.db) == []
    with pytest.raises(resources.NotNow):
        start("c", "card0=1")


def test_card_slot_2_the_note_is_there_before_the_stop(world, monkeypatch):
    slots()
    j, seen, note = start("a", "card0=20000"), [], store_slots.notes
    monkeypatch.setattr(card_slot, "_writer", lambda job: lambda c, n, new: store_slots.move(c, n["job"], n["n"], new))
    real = card_slot._run
    monkeypatch.setattr(card_slot, "_run", lambda cfg, card, op: (seen.append((op, note()["card0"]["step"])), real(cfg, card, op))[1])
    card_slot.enter(j, config.load())
    assert seen == [("stop", "stopping"), ("state", "stopping")] and note()["card0"]["step"] == "stopped" and world.state == "exited"
    end(j)
    seen.clear()
    card_slot.leave(j, config.load())
    assert ("start", "starting") in seen and world.state == "running" and note() == {} and world.starts == 1
    start("b", "card0=1")


def test_card_slot_2_a_model_that_does_not_stop_ends_the_start(world, monkeypatch, clock):
    slots()
    world.put("broken-stop")
    j = start("a", "card0=20000")
    monkeypatch.setattr(card_slot, "_writer", lambda job: lambda c, n, new: store_slots.move(c, n["job"], n["n"], new))
    with pytest.raises(card_slot.NoSlot, match="did not stop"):
        card_slot.enter(j, config.load())
    end(j)
    card_slot.leave(j, config.load())
    assert store_slots.notes() == {} and world.starts == 0 and world.state == "running"        # it never went away


class TestCardSlotRunner(store_both.StoreOn, test_resources.ResBase):
    """With real commands and runners, killed at each step."""

    def setUp(self):
        super().setUp()
        self.w = World(self.tmp)
        self.env["PATH"] = self.w.path
        for p in (mock.patch.dict(os.environ, PATH=self.w.path), mock.patch.object(card_slot, "LOOK_S", 0.05)):
            p.start()
            self.addCleanup(p.stop)
        slots()

    def gone(self, pid):
        until = time.time() + 30
        while jobs.pid_alive(pid, fresh=True) and time.time() < until:
            time.sleep(0.05)
        self.assertFalse(jobs.pid_alive(pid, fresh=True))

    def until(self, look):
        end_ = time.time() + 60
        while not look() and time.time() < end_:
            time.sleep(0.05)
        self.assertTrue(look())

    def back(self, t, starts):
        """Two recoverers at once, after the time a dead one's program may take."""
        store_jobs._forget_look()
        self.gone(t.last_job.runner_pid)
        with mock.patch.object(card_slot, "_now", lambda: time.time() + 1000):
            for _ in range(6):
                with_card = [(n, self.w.state) for n in store_slots.notes()]
                self.assertTrue(with_card or self.w.state == "running")         # never a stopped model without a note
                ts = [threading.Thread(target=lambda: (card_slot.tick(config.load()), store.close())) for _ in range(2)]
                [x.start() for x in ts]
                [x.join() for x in ts]
        self.assertEqual((store_slots.notes(), self.w.state, self.w.starts), ({}, "running", starts))
        store_jobs._forget_look()
        end(start("next", "card0=1"))                                                 # the card is free again

    def killed(self, at, starts=1):
        self.w.put("kill", at)
        t, _ = self.task("--hold", "card0=20000")
        self.until(lambda: not (self.w.d / "kill").exists())
        self.assertIn("card0", store_slots.notes())
        with self.assertRaises(resources.NotNow):
            start("early", "card0=1")
        self.back(t, starts)
        return t

    def test_card_slot_2_the_whole_way(self):
        t, p = self.task("--hold", "card0=20000", env=dict(FAKE_BEACON_WAIT_FILE=self.go("a")))
        self.assertIn("a time slot", p.stdout)
        self.until(lambda: self.w.state == "exited" and (store_slots.notes().get("card0") or {}).get("step") == "stopped")
        self.assertIn("time slot", self.cc("tick", "--rows", check=False).stdout)
        self.assertEqual(self.w.starts, 0)                                      # not while the job lives
        self.release("a")
        self.wait_job(t)
        self.until(lambda: store_slots.notes() == {})
        self.assertEqual((self.w.state, self.w.starts), ("running", 1))

    def test_card_slot_3_killed_after_the_note(self):
        self.killed("before the stop")

    def test_card_slot_3_killed_after_the_stop(self):
        self.killed("after the stop")

    def test_card_slot_3_killed_during_the_job(self):
        t, _ = self.task("--hold", "card0=20000", env=dict(FAKE_BEACON_WAIT_FILE=self.go("a")))
        self.until(lambda: t.last_job.child_pid)
        store_jobs._forget_look()
        os.kill(t.last_job.runner_pid, signal.SIGKILL)
        self.gone(t.last_job.runner_pid)
        card_slot.tick(config.load())
        self.assertEqual(self.w.starts, 0)                                      # its child lives on: the card is still in use
        self.release("a")
        self.gone(t.last_job.child_pid)
        self.back(t, 1)

    def test_card_slot_3_killed_after_the_jobs_end(self):
        t = self.killed("at the job's end")
        self.assertTrue(t.last_job.meta["ended"])                               # it has its result

    def test_card_slot_3_killed_after_the_start(self):
        t = self.killed("after the start")
        self.assertTrue(t.last_job.meta["ended"])

    def test_card_slot_7_a_stop_brings_it_back_by_the_same_road(self):
        t, _ = self.task("--hold", "card0=20000", env=dict(FAKE_BEACON_WAIT_FILE=self.go("a")))
        self.until(lambda: t.last_job.child_pid)
        self.cc("task", "abandon", t.id, "--why", "not needed", check=False)
        self.gone(t.last_job.child_pid)
        store_jobs._forget_look()
        with mock.patch.object(card_slot, "_now", lambda: time.time() + 1000):
            self.until(lambda: card_slot.tick(config.load()) is not None and store_slots.notes() == {})
        self.assertEqual((self.w.state, self.w.starts), ("running", 1))


# --- 3: coming back -------------------------------------------------------------------------------------------------------
def test_card_slot_3_killed_before_the_runner_did_anything(world, clock):
    slots()
    j = start("a", "card0=20000")
    assert card_slot.tick(config.load()) == [] and world.asked() == []         # it lives
    dead(world.db, j)
    assert "is back" in card_slot.tick(config.load())[0]
    assert store_slots.notes() == {} and world.state == "running" and world.starts == 0        # nobody had stopped it


def stopped(world, db):
    j = start("a", "card0=20000")
    store_slots.move("card0", j.id, 1, {"step": "stopped", "next": 0})
    world.put("state", "exited")
    dead(db, j)
    return j


def test_card_slot_3_after_a_restart_of_the_machine_the_boots_pass_stays_for_it(world, monkeypatch):
    slots()
    stopped(world, world.db)
    monkeypatch.setattr(recover, "_run", lambda *a: [])
    lines = recover.run(config.load(), "boot")
    assert store_slots.notes() == {} and world.state == "running" and world.starts == 1 and "is back" in lines[-1]


def test_card_slot_3_not_while_a_stop_may_still_be_under_way(world, clock):
    slots()
    j = start("a", "card0=20000")
    store_slots.move("card0", j.id, 1, {"step": "stopping", "next": clock.t + 150})
    dead(world.db, j)
    card_slot.tick(config.load())
    assert world.asked() == []
    clock.t += 151
    for _ in range(3):
        card_slot.tick(config.load())
    assert store_slots.notes() == {} and world.starts == 1 and world.state == "running"


@pytest.mark.parametrize("table", [None, proctree.Tagless({1: (0, 1, "x", frozenset(), "init")})])
def test_card_slot_3_a_ps_that_fails_starts_nothing(world, clock, table):
    slots()
    j = start("a", "card0=20000")
    j.update(kill_tag="a" * 32)
    store_slots.move("card0", j.id, 1, {"step": "stopped", "next": 0})
    world.put("state", "exited")
    dead(world.db, j)
    with mock.patch.object(proctree, "ps_table", lambda *a, **k: table):
        card_slot.tick(config.load())
    assert world.starts == 0 and store_slots.notes()["card0"]["step"] == "stopped"
    for _ in range(2):                          # the next round looks again
        card_slot.tick(config.load())
    assert store_slots.notes() == {} and world.starts == 1


def test_card_slot_3_a_change_that_saw_an_older_note_does_nothing(world):
    slots()
    j = start("a", "card0=20000")
    assert store_slots.move("card0", j.id, 1, {"step": "stopping"})["n"] == 2
    assert store_slots.move("card0", j.id, 1, None) is None and store_slots.move("card0", "another", 2, None) is None
    for bad in ({"next": float("nan")}, {"next": "x"}, {"tries": 1.5}, {"step": "gone"}, {"why": "x" * 301}):
        with pytest.raises(store.StoreError, match="refused"):
            store_slots.move("card0", j.id, 2, bad)
    assert store_slots.notes()["card0"]["step"] == "stopping"


def test_card_slot_3_a_clock_that_was_set_back_does_not_keep_the_model_away(world, clock):
    slots()
    j = start("a", "card0=20000")
    store_slots.move("card0", j.id, 1, {"step": "stopped", "next": clock.t + 86400})
    world.put("state", "exited")
    dead(world.db, j)
    [card_slot.tick(config.load()) for _ in range(2)]
    assert store_slots.notes() == {} and world.starts == 1


# --- 4: it does not come back ---------------------------------------------------------------------------------------------
def test_card_slot_4_tries_are_spaced_the_board_says_it_once_and_the_card_stays_closed(world, clock):
    slots()
    world.put("broken-start")
    stopped(world, world.db)
    at, begun, due = [], clock.t, [0, 300, 900, 2100, 4500, 8100, 11700, 15300]
    for s in sorted({t for d in due for t in (d - 1, d, d + 60) if t >= 0}):        # each try: a second before it, then, and a minute later
        before, clock.t = world.starts, begun + s
        card_slot.tick(config.load())
        at += [s] * (world.starts - before)
    assert at == due                            # 300, 600, 1200, 2400 and then always 3600 s apart
    items = card_slot.items(config.load())
    clock.t += 7200
    card_slot.tick(config.load())
    assert len(items) == 1 and items[0]["signals"] == card_slot.items(config.load())[0]["signals"]       # one signal: said once
    assert "has not come back" in items[0]["attention"] and "\n" not in items[0]["attention"]
    assert items[0]["id"] in [i["id"] for i in recover.board_items([])]
    with pytest.raises(resources.NotNow):
        start("b", "card0=1")
    assert "which is coming back" in resources.report()
    os.remove(world.d / "broken-start")
    clock.t += 3600
    [card_slot.tick(config.load()) for _ in range(2)]
    assert store_slots.notes() == {} and card_slot.items(config.load()) == [] and start("b", "card0=1")


def test_card_slot_4_one_that_loads_is_not_started_again_nor_stopped(world, clock):
    slots(LOCAL)
    with mock.patch.object(localmodel, "why_not", lambda cfg: "it loads"):
        stopped(world, world.db)
        for _ in range(12):                     # an hour, also at the moment where a start that failed would be tried again
            card_slot.tick(config.load())
            clock.t += 300
        assert world.starts == 1 and world.asked("stop") == [] and len(card_slot.items(config.load())) == 1
    with mock.patch.object(localmodel, "why_not", lambda cfg: ""):
        card_slot.tick(config.load())
    assert store_slots.notes() == {} and world.starts == 1


# --- 5: the model's own users ---------------------------------------------------------------------------------------------
def test_card_slot_5_the_slot_waits_until_the_local_jobs_have_ended(world, tmp_path):
    slots(LOCAL)
    a, b = local("a"), local("b")               # they share it
    assert resources.told(a.meta) == [] and jobs.holds_now(a) == []
    t = task(tmp_path, "slot", "card0=20000", at=100)
    job, why = begin(t)
    assert job is None and "waiting for card0 (held by" in why and world.asked() == []
    with pytest.raises(resources.NotNow):
        start("c", "card0=20000")
    end(a)
    assert begin(t)[0] is None
    late = task(tmp_path, "late", model="local", at=200)
    assert begin(late)[0] is None               # the slot is older: a new one does not pass it
    end(b)
    assert begin(late)[0] is None
    job, _ = begin(t)
    assert job.meta["slot"] == ["card0"]
    assert begin(late)[0] is None               # taken
    with pytest.raises(resources.NotNow):
        local("d")


def test_card_slot_5_a_local_job_that_waits_longer_goes_first(world, tmp_path):
    slots(LOCAL)
    t = start("other", "docker")
    old = task(tmp_path, "old", "docker", model="local", at=100)
    new = task(tmp_path, "new", "card0=20000", at=200)
    assert begin(old)[0] is None and "old" in begin(new)[1]
    end(t)
    assert begin(new)[0] is None
    job, _ = begin(old)
    assert job and begin(new)[0] is None
    end(job)
    old.update(status="done")
    assert begin(new)[0].meta["slot"] == ["card0"]


def test_card_slot_5_a_local_job_from_before_the_config_is_seen_too(world, tmp_path):
    setup(CARDS, support_model_keeps=KEEPS)
    a = local("a")
    assert "local model" not in a.meta.get("held", {})
    slots(LOCAL)
    t = task(tmp_path, "slot", "card0=20000", at=100)
    assert begin(t)[0] is None
    end(a)
    assert begin(t)[0]


def test_card_slot_5_who_runs_on_the_model_cannot_stop_it(world):
    slots(LOCAL)
    got, me = resources.parse(["card0=20000"]), os.getpid()
    with pytest.raises(store.StoreError, match="a job that runs on that model cannot have it"):
        jobs.new_job("a", "claude", cwd="/w/a", model="local", starter_pid=me, starter_start=jobs.proc_start(me), holds=list(got), **resources.given(got))


def test_card_slot_5_no_local_job_starts_while_the_model_is_owed(world, tmp_path, clock):
    """Killed between the note and the stop, the model still runs and answers; the way back stops it once more, so nobody may be on it."""
    slots(LOCAL)
    with mock.patch.object(localmodel, "why_not", lambda cfg: ""):
        j = start("a", "card0=20000")
        store_slots.move("card0", j.id, 1, {"step": "stopping", "next": clock.t + 150})
        dead(world.db, j)
        assert world.state == "running"
        t = task(tmp_path, "user", model="local", at=100)
        job, why = begin(t)
        assert job is None and f"waiting for local model (held by {resources.BACK})" in why
        with pytest.raises(resources.NotNow, match="local model"):              # the claim by itself, without the look before it
            local("user")
        clock.t += 151
        for _ in range(3):
            card_slot.tick(config.load())
        assert store_slots.notes() == {} and world.state == "running"
        asked = len(world.asked("stop"))
        assert begin(t)[0]
        card_slot.tick(config.load())
        assert len(world.asked("stop")) == asked
    slots()                                     # `--model local` runs elsewhere: a note of this card is nothing to it
    assert holdroom.closed({"card0": {}}, holdroom.table(config.load()), holdroom.slots(config.load())) == {"card0": 8000}


def test_card_slot_5_a_group_slot_never_stops_the_jobs_own_model(world, tmp_path):
    cards = dict(CARDS, card1=dict(CARDS["card1"], capacity=30000))
    setup(cards, support_model_keeps={"card0": 16000, "card1": 22000},
          card_models={"card0": {"container": "one"}, "card1": {"container": "two", "local": False}})
    t, late = task(tmp_path, "slot", "card=20000", model="local", at=100), task(tmp_path, "late", "card=20000", model="local", at=200)
    job = begin(t)[0]
    assert job.meta["slot"] == ["card1"] and [(r, n) for r, _, n in held(world.db)] == [("card1", 8000), ("local model", 1)]
    got, why = begin(late)
    assert got is None and "card" in why        # card0 is free, but its model is the job's own


def test_card_slot_5_a_bare_local_run_behind_a_slot_says_why(world, tmp_path):
    """No task, so it cannot wait: it takes the fallback, as when the local model is away, and says why."""
    slots(LOCAL)
    beside = start("beside", "card0=1")
    slot = task(tmp_path, "slot", "card0=20000", at=100)
    assert begin(slot)[0] is None
    a = cli_jobs._new_job("x", "claude", cwd="/w/x", model="local", model_why="asked")
    assert a.meta["model"] == "haiku" and "asked; local not ready: waiting for local model" in a.meta["model_why"] and jobs.holds_now(a) == []
    end(beside)
    assert begin(slot)[0].meta["slot"] == ["card0"]
    b = cli_jobs._new_job("y", "claude", cwd="/w/y", model="local")             # taken
    assert b.meta["model"] == "haiku" and "held by" in b.meta["model_why"]
    with pytest.raises(cli_jobs.UsageError) as e:                               # what else is in its way still is
        cli_jobs._new_job("z", "claude", cwd="/w/z", model="local", holds=["card0"])
    assert "card0" in str(e.value) and "local model" not in str(e.value)


# --- 6: the two roads -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("model, want", [
    ({"container": "some-model"}, [["docker", "stop", "-t", "60", "some-model"], ["docker", "start", "some-model"],
                                   ["docker", "inspect", "--type", "container", "--format", mock.ANY, "some-model"]]),
    ({"helper": "some-model"}, [["ccb-helper", "model", op, "some-model"] for op in ("stop", "start", "state")])])
def test_card_slot_6_each_road_asks_with_a_fixed_list(world, monkeypatch, model, want):
    slots({"card0": dict(model, local=False)})
    monkeypatch.setattr(card_slot, "_writer", lambda job: lambda c, n, new: store_slots.move(c, n["job"], n["n"], new))
    j = start("a", "card0=20000")
    card_slot.enter(j, config.load())
    assert world.state == "exited"
    end(j)
    card_slot.leave(j, config.load())
    assert world.state == "running" and store_slots.notes() == {}
    assert world.asked("stop") == [want[0]] and world.asked("start") == [want[1]]
    looks = world.asked("inspect", "state")
    assert looks and all(a == want[2] for a in looks)


# --- 7: a pause, Stop all -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["pause", "stopall"])
def test_card_slot_7_it_comes_back_in_a_pause_and_after_stop_all(world, monkeypatch, how):
    from ccbridge import orch_board, pause, stopall
    slots()
    stopped(world, world.db)
    if how == "pause":
        monkeypatch.setattr(pause, "line", lambda *a, **k: "paused since now")
    else:
        monkeypatch.setattr(stopall, "line", lambda *a, **k: "Stop all")
    for _ in range(2):
        orch_board.tick_items(config.load(), window=False)
    assert store_slots.notes() == {} and world.starts == 1


# --- 8: off ---------------------------------------------------------------------------------------------------------------
def test_card_slot_8_with_the_key_empty_nothing_is_asked(world, tmp_path, monkeypatch):
    setup(CARDS, support_model_keeps=KEEPS)
    assert config.DEFAULTS["card_models"] == {}
    monkeypatch.setattr(store_slots, "notes", lambda: pytest.fail("a question"))
    monkeypatch.setattr(store_slots, "_of", lambda tx: pytest.fail("a question"))
    a = start("a", "card0=8000")
    local("b")
    assert resources.holders() and "8000" in resources.report() and card_slot.marked(task(tmp_path, "t", "card0=1").data) == ["card0"]
    assert card_slot.tick(config.load()) == [] == card_slot.items(config.load()) == recover.board_items([])
    assert held(world.db) == [("card0", a.id, 8000)] and world.asked() == []


def test_card_slot_8_store_off_refuses_an_amount_as_before(monkeypatch):
    monkeypatch.setattr(tasks, "on", lambda: False)
    with pytest.raises(resources.ResourceError, match="an amount needs the store"):
        resources.parse(["card0=20000"])
    assert card_slot.slots_of(["card0"], {"card0": 20000}) == []


# --- with the core in its own account (config `door`) -----------------------------------------------------------------------
@pytest.fixture
def cards(door, tmp_path, monkeypatch):         # noqa: F811
    w = World(tmp_path)
    monkeypatch.setenv("PATH", w.path)
    slots()
    yield w
    store_jobs._own.clear()
    store_jobs._docs.clear()
    store_door_client._runner.clear()


def test_card_slot_6_at_the_door_the_runner_changes_the_note_of_its_own_job_only(cards, tmp_path):
    j, k = start("a", "card0=20000"), start("b", "card1=1")
    named(j)
    assert j.meta["slot"] == ["card0"]
    note = call(j.id, "slot", "card0", 1, {"step": "stopped", "job": "another", "person": "bo"})
    assert (note["step"], note["job"], note["n"]) == ("stopped", j.id, 2) and note["person"] == j.meta["person"]
    named(k)
    assert call(k.id, "slot", "card0", 2, None) is None and "card0" in store_slots.notes()
    with pytest.raises(store.StoreError, match="refused"):
        call(k.id, "slot", "card0", "2", None)


def test_card_slot_6_at_the_door_a_model_is_brought_back_by_whoever_looks_once_the_job_is_over(two, cards, clock):       # noqa: F811
    j = start("a", "card0=20000")
    with pytest.raises(store.StoreError):       # nobody writes the row but through `store_slots`
        store_kv.change("cardslot/card0", lambda d: None)
    store_slots.move("card0", j.id, 1, {"step": "stopped", "next": 0})
    cards.put("state", "exited")
    with two():
        with pytest.raises(store.StoreError, match="still holds card0"):
            store_slots.move("card0", j.id, 2, None)
    end(j)
    with two():
        for _ in range(2):
            card_slot.tick(config.load())
        assert store_slots.notes() == {}
    assert cards.state == "running" and cards.starts == 1


@pytest.fixture
def left(two, cards, clock):                    # noqa: F811
    """A slot of Ve's whose runner was killed, and a process of its job that lives on; `with bo():` a caller whom the kernel refuses its environment."""
    tag = proctree.new_tag()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], env=dict(os.environ, **{proctree.TAG_VAR: tag}))
    j = start("a", "card0=20000")
    j.update(kill_tag=tag)
    store_slots.move("card0", j.id, 1, {"step": "stopped", "next": 0})
    cards.put("state", "exited")
    dead(two.db, j)
    raw = procenv._raw

    def refused(pid):
        if pid == child.pid:
            raise PermissionError(13, "Permission denied")
        return raw(pid)

    @contextlib.contextmanager
    def bo():
        with two(), mock.patch.object(procenv, "_raw", refused):
            orch_ident._state["person"] = None              # another process of another account: nothing is kept
            try:
                yield
            finally:
                orch_ident._state["person"] = None
    orch_ident._state["person"] = None
    try:
        yield mock.Mock(job=j, child=child, bo=bo, world=cards, db=two.db)
    finally:
        child.kill()
        child.wait()
        orch_ident._state["person"] = None


def back(w):
    return store_slots.notes() == {} and w.state == "running" and w.starts == 1


def test_card_slot_3_what_another_account_cannot_see_counts_as_alive(left):
    left.db.admin("UPDATE jobs SET state = 'lost', ended = now() WHERE id = %s RETURNING 1", (left.job.id,))     # somebody saw that its runner is gone
    left.db.admin("DELETE FROM holds WHERE job_id = %s RETURNING 1", (left.job.id,))
    with left.bo():
        assert card_slot.tick(config.load()) == [] and left.world.starts == 0 and "card0" in store_slots.notes()
        (item,) = card_slot.items(config.load())
        assert "only ve's own ccbridge can see" in item["attention"] and "\n" not in item["attention"]
    assert card_slot.tick(config.load()) == [] and left.world.starts == 0      # its own person sees that it lives
    assert card_slot.items(config.load()) == []
    with mock.patch.object(corehome, "is_core", lambda: True):                  # the core is nobody: also on Ve's page it cannot see it
        assert not card_slot.over(store_slots.notes()["card0"]) and "only ve's own" in card_slot.items(config.load())[0]["attention"]
    left.child.kill()
    left.child.wait()
    with left.bo():
        assert card_slot.tick(config.load()) == [] and left.world.starts == 0
    for _ in range(2):
        card_slot.tick(config.load())
    assert back(left.world)


def test_card_slot_3_after_a_proper_end_anybody_brings_it_back(left):
    end(left.job)
    with left.bo():
        for _ in range(2):
            card_slot.tick(config.load())
        assert back(left.world)


def test_card_slot_3_after_a_restart_of_the_machine_anybody_brings_it_back(left, monkeypatch):
    with left.bo():
        assert card_slot.tick(config.load()) == [] and left.world.starts == 0
        with pytest.raises(store.StoreError, match="still holds card0"):
            store_slots.move("card0", left.job.id, 2, None)
        monkeypatch.setattr(store_slots, "_boot", lambda: "another start")
        for _ in range(2):
            card_slot.tick(config.load())
        assert back(left.world)
    assert held(left.db) == []


def test_card_slot_3_a_persons_own_program_settles_what_its_killed_runner_left(left, monkeypatch):
    left.child.kill()
    left.child.wait()
    monkeypatch.setattr(card_slot, "ROUND_S", 0.05)
    for mod, name in ((person_runner.term_server, "_loops"), (person_runner.pause_step, "start_loop"), (person_runner.store_spoolhand, "start"),
                      (person_runner.mergeq_hand, "start"), (person_runner.store_public, "keep"), (person_runner, "_newer"), (person_runner, "_recover")):
        monkeypatch.setattr(mod, name, lambda *a: None)
    done = person_runner.loops()
    try:
        limit = time.time() + 30
        while store_slots.notes() and time.time() < limit:
            time.sleep(0.05)
    finally:
        done.set()
    assert back(left.world)
