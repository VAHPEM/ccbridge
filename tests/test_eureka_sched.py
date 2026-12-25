# -*- coding: utf-8 -*-
"""The Eureka scheduler (G-13 design "Scheduler and memory guard", `ccbridge/eureka_sched.py`): one Eureka per owner
with open REQs, FIFO among owners, at most `eureka_max` per repo, none opened while memory is low, at most 2 opens a
round, idle / pressed closes; watch's `req:eureka_wait`; a reboot never records Eurekas. Hermetic: scratch
CCBRIDGE_HOME; `eureka_pane.ensure_open` / `_post` faked (a "host" is a listed pane dir: role.json + state.json), the
role gate as on main, `bootinfo.memory_ok` patched: no board server, no real pane, no real memory."""
import json
import os
import shutil
import time

import pytest

from ccbridge import (bootinfo, eureka_ids, eureka_pane, eureka_sched, eureka_store as store, jobs,
                      orch_base, orch_reqs, orch_reqtasks, termrecord, termrestore, termsess, webterm)

MEM_OK = (True, "swap free 9000 MB, memory free 50%")
REAL_HOST_ALIVE = termsess.host_alive                       # before the fixture fakes it


class Env:
    pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setattr("ccbridge.logs.READ", (None,))          # written, so that these tests see what is said
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    e = Env()
    e.home, e.repo, e.mem, e.opened, e.closed = home, tmp_path / "repo", [MEM_OK], [], []
    e.repo.mkdir()
    e.real = os.path.realpath(e.repo)
    e.cfg = {"eureka_max": 6}
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: e.mem[0])
    e.host = {}                                                   # pane dir name -> host_alive (default: runs)
    monkeypatch.setattr(termsess, "host_alive", lambda st, d: e.host.get(d.name, True))
    e.restore = {}                                                # this boot's `termrestore.status()`
    monkeypatch.setattr(termrestore, "status", lambda: e.restore)

    def ensure_open(cfg, repo, pid=eureka_ids.SHARED):        # a fake host: its pane dir becomes listed
        real = os.path.realpath(repo)
        d = termsess.pane_path(webterm.repo_key(real), pid)
        d.mkdir(parents=True, exist_ok=True)
        jobs.write_json(d / "role.json", dict({"role": "eureka", "repo": real}, **eureka_ids.owner_field(pid)))
        jobs.write_json(d / "state.json", {"repo": real, "state": "running"})
        e.host.pop(d.name, None)                                  # a new host runs
        e.opened.append(pid)
        return "running"

    def post(cfg, real, op, keep=None, by=None, pid=eureka_ids.SHARED):
        assert op == "close"
        if keep is not None and keep():
            return "kept"
        shutil.rmtree(termsess.pane_path(webterm.repo_key(real), pid))
        e.closed.append(pid)
        return "forgotten"
    monkeypatch.setattr(eureka_pane, "ensure_open", ensure_open)
    monkeypatch.setattr(eureka_pane, "_post", post)
    return e


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t))


def req(env, rid, owner=None, state="submitted", ts=None, repo=None):
    """Write REQ `rid` (created `ts`, default now)."""
    ts = time.time() if ts is None else ts
    d = env.home / "eureka" / "reqs" / rid
    d.mkdir(parents=True, exist_ok=True)
    doc = {"id": rid, "kind": "experiment", "repo": os.path.realpath(repo or env.repo), "question": "is B faster?",
           "state": state, "created": iso(ts), "created_ts": ts, "updated": iso(ts), "history": [], "owner": owner,
           "input": [], "tasks": [], "blocks": [], "verdict": None, "ack": None}
    jobs.write_json(d / "req.json", doc)
    return rid


def live(env):
    return sorted(map(str, eureka_ids.live(webterm.repo_key(env.real), env.real)))


def pids(*owners):
    return sorted(str(eureka_ids.of_owner(o)) for o in owners)


def log_lines(env):
    out = []
    for root, _dirs, files in os.walk(env.home / "logs"):
        for f in files:
            if f.endswith(".jsonl"):
                with open(os.path.join(root, f), encoding="utf-8") as fh:
                    out += [json.loads(x) for x in fh if x.strip()]
    return [x.get("msg") or x.get("message") or "" for x in out]


# ------------------------------------------------------------------------------------------------- SC1
def test_two_owners_open_two_eurekas(env):
    req(env, "REQ-1", "repo/p1")
    assert orch_reqs._open_pane(env.cfg, env.real, owner="repo/p1") == "Eureka of owner repo/p1: running"
    req(env, "REQ-2", "repo/p2")
    assert orch_reqs._open_pane(env.cfg, env.real, owner="repo/p2") == "Eureka of owner repo/p2: running"
    assert live(env) == pids("repo/p1", "repo/p2") and env.opened == ["e:repo/p1", "e:repo/p2"]
    assert eureka_sched.round(env.cfg) == [] and len(env.opened) == 2          # both run: nothing more to do


def test_working_intervals_overlap(env, monkeypatch):
    clock = iter(range(1000, 2000))
    monkeypatch.setattr(jobs, "now_iso", lambda: iso(next(clock) + 1.8e9))
    a, b = req(env, "REQ-1", "repo/p1"), req(env, "REQ-2", "app:bob")
    eureka_sched.round(env.cfg)
    assert live(env) == pids("repo/p1", "app:bob")                              # two hosts at once
    for rid in (a, b):                                                          # each host takes its own REQ
        store.transition(rid, "working", "eureka", "req take")
    for rid in (a, b):
        store.transition(rid, "completed", "eureka", "req result")

    def working(rid):
        h = store.read_req(rid)["history"]
        i = next(k for k, x in enumerate(h) if x["to"] == "working")
        return eureka_pane._ts(h[i]["at"]), eureka_pane._ts(h[i + 1]["at"])
    (s1, e1), (s2, e2) = working(a), working(b)
    assert min(e1, e2) - max(s1, s2) > 0


# ------------------------------------------------------------------------------------------------- SC5
def test_opens_on_first_open_req_of_owner(env):
    assert eureka_sched.round(env.cfg) == [] and env.opened == []
    req(env, "REQ-1", "app:bob", state="completed")
    eureka_sched.round(env.cfg)
    assert env.opened == []                                                     # no open REQ: nothing opens
    req(env, "REQ-2", "app:bob")
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:bob: running"]
    req(env, "REQ-3", "app:bob")
    assert orch_reqs._open_pane(env.cfg, env.real, owner="app:bob") == "Eureka of owner app:bob: already running"
    assert env.opened == ["e:app:bob"]


def test_closes_when_owner_has_no_open_req(env):
    req(env, "REQ-1", "app:bob")
    eureka_sched.round(env.cfg)
    req(env, "REQ-1", "app:bob", state="completed")
    now = time.time()
    assert eureka_sched.round(env.cfg, now=now + 60) == [] and live(env) == pids("app:bob")   # the 10-min grace
    lines = eureka_sched.round(env.cfg, now=now + eureka_pane.IDLE_CLOSE + 60)
    assert env.closed == ["e:app:bob"] and live(env) == []
    assert lines == ["closed the idle Eureka pane of repo (e:app:bob) (no open REQ for 11 min)"]
    # another owner waits for the only slot: the idle one closes at once, no grace
    cfg = dict(env.cfg, eureka_max=1)
    req(env, "REQ-2", "app:amy")
    eureka_sched.round(cfg)
    req(env, "REQ-2", "app:amy", state="completed")
    req(env, "REQ-3", "app:bob")
    lines = eureka_sched.round(cfg, now=time.time() + 1)
    assert lines[0].startswith("closed the Eureka pane of repo (e:app:amy): no open REQ of its owner, another")
    assert lines[1:] == ["Eureka of owner app:bob: running"] and live(env) == pids("app:bob")


# ------------------------------------------------------------------------------------------------- SC4
def test_limit_waits_with_reason(env):
    owners = [f"repo/p{n}" for n in range(1, 7)]
    for n, o in enumerate(owners, 1):
        req(env, f"REQ-{n}", o, ts=1000.0 + n)
    for _ in range(3):
        eureka_sched.round(env.cfg)                                             # 2 opens a round
    assert live(env) == pids(*owners)
    req(env, "REQ-7", "app:seven", ts=2000.0)
    assert orch_reqs._open_pane(env.cfg, env.real, owner="app:seven") == \
        "Eureka of owner app:seven: waiting: limit (6/6 Eurekas of repo)"
    assert eureka_sched.why(env.cfg, env.real, "app:seven") == "limit (6/6 Eurekas of repo)"
    assert eureka_sched.why(env.cfg, env.real, "repo/p1") is None              # it runs
    eureka_sched.round(env.cfg)
    assert len(env.opened) == 6                                                 # no 7th open, no POST
    assert len([m for m in log_lines(env) if "waits: limit (6/6" in m]) == 1    # once per (owner, reason)
    # eureka_max lowers the limit; anything outside 1..6 reads as 6
    assert eureka_sched.why(dict(env.cfg, eureka_max=2), env.real, "app:seven") == "limit (6/2 Eurekas of repo)"
    for bad, want in ((0, 6), (7, 6), ("3", 6), (None, 6), (True, 6), (2.0, 6), (1, 1), (6, 6), (3, 3)):
        assert eureka_sched.max_of({"eureka_max": bad}) == want, bad
    assert eureka_sched.max_of({}) == 6


def test_memory_guard_waits_with_reason(env):
    req(env, "REQ-1", "app:bob")
    env.mem[0] = (False, "swap free 900 MB, memory free 12% (< 2048 MB and < 15%)")
    assert orch_reqs._open_pane(env.cfg, env.real, owner="app:bob") == \
        "Eureka of owner app:bob: waiting: memory (swap free 900 MB, memory free 12% (< 2048 MB and < 15%))"
    env.mem[0] = (None, "sysctl vm.swapusage failed")                           # could not look = wait
    assert eureka_sched.why(env.cfg, env.real, "app:bob") == "memory (sysctl vm.swapusage failed)"
    eureka_sched.round(env.cfg)
    assert env.opened == []
    assert [m for m in log_lines(env) if "waits: memory" in m] == [
        "the Eureka of app:bob of repo waits: memory (swap free 900 MB, memory free 12% (< 2048 MB and < 15%))",
        "the Eureka of app:bob of repo waits: memory (sysctl vm.swapusage failed)"]
    env.mem[0] = MEM_OK
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:bob: running"]
    env.mem[0] = (False, "swap free 1 MB, memory free 1%")                      # a running Eureka is never closed
    req(env, "REQ-2", "app:amy")
    eureka_sched.round(env.cfg, now=time.time() + 10 * eureka_pane.IDLE_CLOSE)
    assert live(env) == pids("app:bob") and env.closed == []


def test_fifo_among_waiting_owners(env):
    cfg = dict(env.cfg, eureka_max=1)
    req(env, "REQ-1", "app:late", ts=300.0)
    req(env, "REQ-10", "app:tie-b", ts=100.0)
    req(env, "REQ-9", "app:tie-a", ts=100.0)                                    # same time: the lower REQ number
    req(env, "REQ-4", "app:first", ts=50.0)
    req(env, "REQ-5", "app:first", ts=400.0)                                    # an owner's OLDEST REQ counts
    order = []
    for rid in ("REQ-4", "REQ-9", "REQ-10", "REQ-1"):
        eureka_sched.round(cfg)
        order.append(env.opened[-1])
        for r in [x for x in os.listdir(env.home / "eureka" / "reqs")]:
            d = store.read_req(r)
            if eureka_ids.of_owner(d["owner"]) == env.opened[-1]:
                req(env, r, d["owner"], state="completed", ts=d["created_ts"])
    assert order == ["e:app:first", "e:app:tie-a", "e:app:tie-b", "e:app:late"]
    assert len(env.closed) == 3                                                 # each one pressed out by the next


def test_at_most_two_opens_per_round(env):
    for n, o in enumerate(("app:a", "app:b", "app:c", "app:d"), 1):
        req(env, f"REQ-{n}", o, ts=100.0 + n)
    lines = orch_reqs._open_pane(env.cfg, env.real, owner="app:c").split("\n")
    assert lines == ["Eureka of owner app:a: running", "Eureka of owner app:b: running",
                     "Eureka of owner app:c: waiting: queue (at most 2 opens a round; the next tick opens it)"]
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:c: running", "Eureka of owner app:d: running"]
    assert len(env.opened) == 4


def test_eureka_wait_signal_in_watch(env):
    old = time.time() - 3600
    req(env, "REQ-1", "app:bob", ts=old)
    req(env, "REQ-2", "app:bob", ts=old + 1)
    env.mem[0] = (False, "swap free 900 MB, memory free 12%")
    items = {i["id"]: i for i in orch_reqtasks.eureka_items(env.cfg, "factory")}
    assert items["REQ-1"]["signals"] == ["req:eureka_wait"]                     # not req:nopane: the reason is known
    assert items["REQ-1"]["lines"]["req:eureka_wait"] == ("REQ-1: req_eureka_wait: owner app:bob waits for a Eureka "
                                                          "of repo: memory (swap free 900 MB, memory free 12%)")
    assert "REQ-2" not in items                                                 # the owner's oldest only
    env.mem[0] = MEM_OK                                                         # it should run but does not
    items = {i["id"]: i for i in orch_reqtasks.eureka_items(env.cfg, "factory")}
    assert items["REQ-1"]["signals"] == ["req:nopane"] and items["REQ-2"]["signals"] == ["req:nopane"]
    assert items["REQ-1"]["lines"]["req:nopane"].endswith(f"`ccbridge eureka open --repo {env.real} --owner app:bob`")
    long = "x" * 200 + "/p1"                                                    # one line, cut at LINE_MAX
    req(env, "REQ-3", long, ts=old)
    env.mem[0] = (False, "swap free 900 MB, memory free 12%")
    line = {i["id"]: i for i in orch_reqtasks.eureka_items(env.cfg, "factory")}["REQ-3"]["lines"]["req:eureka_wait"]
    assert len(line) == 240 and "\n" not in line


def test_termrecord_skips_eureka_pids(env):
    k = webterm.repo_key(env.real)
    for pid in (7, "e:app:bob", "e:repo/p2"):
        assert termrecord.note("add", k, env.real, pid, "running") == "running"
    assert termrecord.read_record() == {}                                       # no Eureka recorded
    termrecord.note("add", k, env.real, 3, "running")                           # a Claude pane is recorded
    assert [e["pane"] for e in termrecord.read_record().values()] == [3]


def test_eureka_open_close_restart_act_on_the_owners_eureka(env, monkeypatch):
    """`ccbridge eureka open|close|restart --owner X` (the req:nopane hint) acts on X's Eureka, `--shared` on pane 7."""
    monkeypatch.setattr(orch_reqs.worktree, "is_repo", lambda p: True)
    calls = []
    monkeypatch.setattr(eureka_pane, "close", lambda cfg, r, pid=7: calls.append(("close", pid)) or "closed")
    monkeypatch.setattr(eureka_pane, "restart", lambda cfg, r, pid=7: calls.append(("restart", pid)) or "running")
    assert orch_reqs.eureka_open(env.cfg, str(env.repo), owner="app:bob") == "Eureka of owner app:bob: running"
    assert orch_reqs.eureka_open(env.cfg, str(env.repo)) == "Eureka pane of repo: running"
    assert env.opened == ["e:app:bob", 7]
    assert orch_reqs.eureka_restart(env.cfg, str(env.repo), owner="app:bob") == (
        "Eureka of owner app:bob: restarted (running)")
    req(env, "REQ-1", "app:bob")                                    # an open REQ of bob only
    with pytest.raises(orch_base.OrchestratorError, match="REQ-1"):
        orch_reqs.eureka_close(env.cfg, str(env.repo), owner="app:bob")
    assert orch_reqs.eureka_close(env.cfg, str(env.repo), owner="repo/p2") == "Eureka of owner repo/p2: closed"
    assert orch_reqs.eureka_close(env.cfg, str(env.repo)) == "Eureka pane of repo: closed"   # bob's REQ is not 7's
    assert calls == [("restart", "e:app:bob"), ("close", "e:repo/p2"), ("close", 7)]
    with pytest.raises(orch_base.OrchestratorError, match="refused: not an owner"):
        orch_reqs.eureka_open(env.cfg, str(env.repo), owner="bad#owner")


# ------------------------------------------------------------------------------------------------- review round 2
def _wiring(env, monkeypatch):
    """A checkout-mode task's wiring that comes and goes (`wired[0]`); the fake host waits on it as the real one."""
    from ccbridge import eureka_guard
    wired, fake = [False], eureka_pane.ensure_open
    monkeypatch.setattr(eureka_guard, "wait_reason", lambda real: "t-wired" if wired[0] else None)

    def ensure_open(cfg, repo, pid=eureka_ids.SHARED):
        if wired[0]:
            return eureka_guard.mark_waiting(os.path.realpath(repo), "t-wired", pid)
        eureka_guard.clear_waiting(os.path.realpath(repo), pid)
        return fake(cfg, repo, pid)
    monkeypatch.setattr(eureka_pane, "ensure_open", ensure_open)
    return wired, eureka_guard


def test_wiring_retry_respects_limit_memory_and_budget(env, monkeypatch):
    wired, guard = _wiring(env, monkeypatch)
    cfg = dict(env.cfg, eureka_max=2)
    for n, o in enumerate(("app:a", "app:b", "app:c", "app:d"), 1):
        req(env, f"REQ-{n}", o, ts=100.0 + n)
    wired[0] = True
    lines = eureka_sched.round(cfg)
    assert env.opened == [] and len(lines) == 1 and "t-wired" in lines[0]
    assert len(guard.waiting_pids()) == 1                                       # one marker per repo is enough
    assert eureka_sched.round(cfg) == []                                        # still wired: nothing new
    assert eureka_sched.why(cfg, env.real, "app:c").startswith("wiring (")
    wired[0] = False
    env.mem[0] = (False, "swap free 900 MB, memory free 12%")                   # the wiring went, memory is low
    eureka_sched.round(cfg)
    assert env.opened == [] and live(env) == []
    env.mem[0] = MEM_OK
    lines = eureka_sched.round(cfg)
    assert env.opened == ["e:app:a", "e:app:b"]                                 # FIFO, the limit, 2 a round
    assert lines[0] == "Eureka of owner app:a: running (task t-wired ended or moved)"
    assert guard.waiting_pids() == []
    eureka_sched.round(cfg)
    assert live(env) == pids("app:a", "app:b") and len(env.opened) == 2        # eureka_max=2 holds
    # no limit: 4 owners after wiring still open 2 a round
    for p in list(env.opened):
        shutil.rmtree(termsess.pane_path(webterm.repo_key(env.real), p))
    env.opened.clear()
    wired[0] = True
    eureka_sched.round(env.cfg)
    wired[0] = False
    eureka_sched.round(env.cfg)
    assert env.opened == ["e:app:a", "e:app:b"]


def test_memory_wait_logged_once_while_numbers_move(env):
    req(env, "REQ-1", "app:bob")
    for swap, pct in ((900, 12), (887, 12), (912, 11), (905, 12)):
        env.mem[0] = (False, f"swap free {swap} MB, memory free {pct}%")
        eureka_sched.round(env.cfg)
    msgs = [m for m in log_lines(env) if "waits: " in m]
    assert msgs == ["the Eureka of app:bob of repo waits: memory (swap free 900 MB, memory free 12%)"]
    env.mem[0] = (None, "sysctl failed")                                        # could not look: a new kind
    eureka_sched.round(env.cfg)
    env.mem[0] = (False, "swap free 800 MB, memory free 10%")                   # low again: logged again
    eureka_sched.round(env.cfg)
    eureka_sched.round(env.cfg)
    assert len([m for m in log_lines(env) if "waits: " in m]) == 3
    assert eureka_sched.why(env.cfg, env.real, "app:bob") == "memory (swap free 800 MB, memory free 10%)"


# ------------------------------------------------------------------------------------------------- review round 3
def test_no_wiring_item_once_wiring_is_gone(env, monkeypatch):
    """Once the wiring is over the marker goes (no false `req:wiring` naming an ended task) while the Eureka waits on
    memory; the open that follows still names the ended task."""
    wired, guard = _wiring(env, monkeypatch)
    req(env, "REQ-1", "app:a")
    wired[0] = True
    eureka_sched.round(env.cfg)
    assert len(guard.wiring_items()) == 1
    wired[0] = False
    env.mem[0] = (False, "swap free 900 MB, memory free 12%")
    for _ in range(3):
        eureka_sched.round(env.cfg)
    assert guard.wiring_items() == [] and guard.waiting_pids() == []
    assert eureka_sched.why(env.cfg, env.real, "app:a") == "memory (swap free 900 MB, memory free 12%)"
    env.mem[0] = MEM_OK
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:a: running (task t-wired ended or moved)"]
    assert eureka_sched.round(env.cfg) == []


def test_cli_open_respects_limit_and_memory(env, monkeypatch):
    """`ccbridge eureka open --owner X` waits on `eureka_max` and the memory guard as the round does."""
    monkeypatch.setattr(orch_reqs.worktree, "is_repo", lambda p: True)
    cfg = dict(env.cfg, eureka_max=1)
    req(env, "REQ-1", "app:a", ts=100.0)
    req(env, "REQ-2", "app:b", ts=101.0)
    eureka_sched.round(cfg)
    assert live(env) == pids("app:a")
    out = orch_reqs.eureka_open(cfg, str(env.repo), owner="app:b")
    assert out == "Eureka of owner app:b: waiting: limit (1/1 Eurekas of repo)" and live(env) == pids("app:a")
    assert orch_reqs.eureka_open(cfg, str(env.repo)).startswith("Eureka pane of repo: waiting: limit (")
    env.mem[0] = (False, "swap free 300 MB, memory free 5%")
    out = orch_reqs.eureka_open(env.cfg, str(env.repo), owner="app:b")
    assert out == "Eureka of owner app:b: waiting: memory (swap free 300 MB, memory free 5%)"
    assert live(env) == pids("app:a")
    env.mem[0] = MEM_OK
    assert orch_reqs.eureka_open(env.cfg, str(env.repo), owner="app:b") == "Eureka of owner app:b: running"


# ------------------------------------------------------------------------------------------------- review round 5
def test_wiring_while_waiting_on_memory_is_signalled(env, monkeypatch):
    """The checkout gets wired while the Eureka already waits on memory (no marker written): the Factory still gets
    `req:eureka_wait` saying wiring; with a marker, `req:wiring` alone says it (no second item)."""
    wired, guard = _wiring(env, monkeypatch)
    req(env, "REQ-1", "app:a")
    env.mem[0] = (False, "swap free 900 MB, memory free 12%")
    eureka_sched.round(env.cfg)
    wired[0] = True
    for _ in range(3):
        eureka_sched.round(env.cfg)
    assert guard.waiting_pids() == [] and eureka_sched.why(env.cfg, env.real, "app:a").startswith("wiring (")
    sigs = lambda: sorted(s for i in orch_reqtasks.eureka_items(env.cfg, "factory") for s in i["signals"])  # noqa
    assert sigs() == ["req:eureka_wait"]
    line = {i["id"]: i for i in orch_reqtasks.eureka_items(env.cfg, "factory")}["REQ-1"]["lines"]["req:eureka_wait"]
    assert "waits for a Eureka of repo: wiring (the checkout holds task t-wired's wiring" in line
    env.mem[0] = MEM_OK
    eureka_sched.round(env.cfg)                                                 # memory back: the open marks
    assert len(guard.waiting_pids()) == 1 and sigs() == ["req:wiring"]


# ------------------------------------------------------------------------------------------------- a Mac restart
def _host(env, owner, alive):
    """The host of the owner's listed Eureka: True runs, False gone (a reboot left its state.json), None `ps` failed."""
    env.host[termsess.pane_path(webterm.repo_key(env.real), eureka_ids.of_owner(owner)).name] = alive


def test_eureka_dead_host_reopened(env):
    """A listed Eureka whose host died is reopened by the round, takes no slot meanwhile; why() agrees."""
    cfg = dict(env.cfg, eureka_max=1)
    req(env, "REQ-1", "app:a")
    eureka_sched.round(cfg)
    _host(env, "app:a", False)
    assert eureka_sched._live(env.real) == {} and eureka_sched.why(cfg, env.real, "app:a") is None
    assert eureka_sched.round(cfg) == ["Eureka of owner app:a: running"]        # the slot is free: reopened
    assert env.opened == ["e:app:a", "e:app:a"] and live(env) == pids("app:a")
    assert eureka_sched.round(cfg) == [] and len(env.opened) == 2               # runs again: nothing more


def test_eureka_dead_host_ps_unknown_not_reopened(env):
    """`ps` cannot tell (None): could not look, so it counts as running (a slot, no reopen); a gone one beside it
    reopens."""
    cfg = dict(env.cfg, eureka_max=2)
    for n, o in enumerate(("app:a", "app:b"), 1):
        req(env, f"REQ-{n}", o, ts=100.0 + n)
    eureka_sched.round(cfg)
    _host(env, "app:a", None)
    _host(env, "app:b", False)
    req(env, "REQ-3", "app:c", ts=200.0)
    assert eureka_sched.why(cfg, env.real, "app:a") is None
    assert eureka_sched.why(cfg, env.real, "app:c") == "limit (1/2 Eurekas of repo)"   # b reopens first (FIFO)
    lines = eureka_sched.round(cfg)
    assert "Eureka of owner app:b: running" in lines and env.opened[2:] == ["e:app:b"]   # a: never reopened
    assert eureka_sched.why(cfg, env.real, "app:c") == "limit (2/2 Eurekas of repo)"


def test_eureka_dead_host_alive_unchanged(env):
    """A running host is left alone (no second open); only the gone one beside it reopens."""
    for n, o in enumerate(("app:a", "app:b"), 1):
        req(env, f"REQ-{n}", o, ts=100.0 + n)
    eureka_sched.round(env.cfg)
    _host(env, "app:a", True)
    _host(env, "app:b", False)
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:b: running"]
    assert env.opened == ["e:app:a", "e:app:b", "e:app:b"]
    assert orch_reqs._open_pane(env.cfg, env.real, owner="app:a") == "Eureka of owner app:a: already running"


def test_eureka_exited_not_reopened_every_round(env, monkeypatch):
    """Review F1: a recorded end (its Claude Code exited at once, or Stop all: state exited / stopped) is not a
    reboot's dead host: with the real `host_alive` it is not reopened round after round; it keeps its slot."""
    monkeypatch.setattr(termsess, "host_alive", REAL_HOST_ALIVE)
    cfg = dict(env.cfg, eureka_max=1)
    req(env, "REQ-1", "app:a", ts=100.0)
    eureka_sched.round(cfg)
    req(env, "REQ-2", "app:b", ts=200.0)
    d = termsess.pane_path(webterm.repo_key(env.real), eureka_ids.of_owner("app:a"))
    for state in ("exited", "stopped"):
        jobs.write_json(d / "state.json", {"repo": env.real, "state": state, "host_pid": 999999})
        for _ in range(3):
            eureka_sched.round(cfg)
        assert env.opened == ["e:app:a"] and list(eureka_sched._live(env.real)[env.real]) == ["e:app:a"]
        assert eureka_sched.why(cfg, env.real, "app:b") == "limit (1/1 Eurekas of repo)"


def test_eureka_boot_hold_waits_while_held_or_waiting(env, monkeypatch):
    """This boot's pane restore held / in its hold window / waiting: the reopen waits, why() names it, one Log line
    per reason; a first open and `eureka open` by hand do not wait."""
    monkeypatch.setattr(orch_reqs.worktree, "is_repo", lambda p: True)
    req(env, "REQ-1", "app:a", ts=100.0)
    eureka_sched.round(env.cfg)
    _host(env, "app:a", False)
    held = "pane restore (held: held by ve; ~/ccbridge/bin/ccbridge term restore --go)"
    for restore, want in (({"held": {"by": "ve", "ts": 1.0, "why": "held by ve"}}, held),
                          ({"hold_until": time.time() + 600}, "pane restore (hold window until "),
                          ({"waiting": "boot loop (3 boots); --go starts them"},
                           "pane restore (boot loop (3 boots); --go starts them)")):
        env.restore = restore
        assert eureka_sched.why(env.cfg, env.real, "app:a").startswith(want)
        assert eureka_sched.round(env.cfg, env.real, owner="app:a")[-1].startswith("Eureka of owner app:a: waiting: " + want)
        assert env.opened == ["e:app:a"]
    assert len([m for m in log_lines(env) if "waits: pane restore (" in m]) == 1
    req(env, "REQ-2", "app:b", ts=200.0)                                         # never opened: not a reopen
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:b: running"]
    assert orch_reqs.eureka_open(env.cfg, str(env.repo), owner="app:a") == "Eureka of owner app:a: running"


def test_eureka_boot_hold_opens_once_clear(env):
    """Once restore is clear (`term restore --go`: held gone, nothing waiting) the reopen goes ahead."""
    req(env, "REQ-1", "app:a")
    eureka_sched.round(env.cfg)
    _host(env, "app:a", False)
    env.restore = {"held": {"by": "termrestore", "ts": 1.0, "why": "memory low for 30 min"}, "waiting": "x"}
    eureka_sched.round(env.cfg)
    assert env.opened == ["e:app:a"]
    env.restore = {"held": None, "hold_until": None, "waiting": None, "queue": []}
    assert eureka_sched.why(env.cfg, env.real, "app:a") is None
    assert eureka_sched.round(env.cfg) == ["Eureka of owner app:a: running"] and len(env.opened) == 2
