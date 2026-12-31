# -*- coding: utf-8 -*-
"""Heads-ups between orchestrators (`orch_headsup`, README "Orchestrators talk"): hold waits, long job-slot waits and
file overlap between open tasks of different owners become system messages (`orch_comm.post`), each once
(`headsup.json`, kept across a restart, pruned when the wait / task ends); the tick step runs it outside the start
lock and never raises; `heads_up` false turns it off. Live jobs / holders are stand-ins (no runner); the overlap tests
use real git repos in a scratch dir. Hermetic: scratch CCBRIDGE_HOME."""
import fcntl
import json
import os
import subprocess
import time

import pytest

from ccbridge import config, jobs, orch_base, orch_comm, orch_headsup, orch_ident, orchestrator, proctree, resources, \
    tasks

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A, B, C = "app:alpha", "app:beta", "app:gamma"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    orch_ident.forget()
    yield tmp_path
    orch_ident.forget()


def cfg(**over):
    c = dict(config.DEFAULTS)
    c.update(max_parallel=3, **over)
    return c


class Job:
    def __init__(self, jid, task, started=None):
        self.id = jid
        self.meta = {"task": task, "status": "running", "started_ts": started or time.time() - 600}


def msgs():
    p = config.orch_dir() / "messages.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def state():
    return json.loads((config.orch_dir() / "headsup.json").read_text())


def queued(title, owner, holds=(), ago=60, **more):
    t = tasks.new_task(title, owner=owner, holds=list(holds), **more)
    t.update(status="queued", queued_ts=time.time() - ago, waiting_for=list(holds) or None)
    return t


def holding(monkeypatch, r, task, jid="j-hold", started=None):
    j = Job(jid, task.id, started)
    monkeypatch.setattr(resources, "holders", lambda: {r: [(j, task.id)]})
    return j


# --- 1. hold waits --------------------------------------------------------------------------------------------
def test_hold_wait_tells_waiter_once_with_holder_status_place_and_aging(home, monkeypatch):
    holder = tasks.new_task("beta work", owner=B)
    orch_comm._update_status(B, text="training run until 15:00")
    j = holding(monkeypatch, "ollama", holder, started=time.mktime((2026, 12, 11, 10, 12, 0, 0, 0, -1)))
    w = queued("alpha work", A, ["ollama"])
    assert orch_headsup.step(cfg()) == 1
    (m,) = msgs()
    assert orch_ident.is_system(m["from"]) and m["kind"] == "system" and m["to"] == [A, B] and m["needs_reply"] == [A, B]
    t = m["text"]
    for part in (w.id, "ollama", "app chat · beta", holder.id, "since 10:12", "training run until 15:00", "1 of 1 in line",
                 "level normal", "from normal to high in", "agree"):
        assert part in t, (part, t)
    assert orch_headsup.step(cfg()) == 0 and len(msgs()) == 1          # never twice
    assert len(msgs()) == 1                                             # the holder: not higher, nothing


def test_hold_wait_free_task_behind_utm_tells_both(home, monkeypatch):
    """The lab's three machines and `utm` shut each other out: the task that waits names no `utm` itself."""
    machines = ["kali", "ubuntu-desktop", "windows-desktop"]
    for held, wanted, more, name in ((["utm"], machines, {}, "utm"), (machines, ["utm"], {}, "utm"),
                                     ([], machines, {"allow_labhand": True}, "lab tools")):
        holder = tasks.new_task("beta work", owner=B)
        me = os.getpid()                # a real record of a live job (this process starts it): `resources.holders` finds it by its own rule
        j = jobs.new_job("hold", "beacon", cwd=str(home), task=holder.id, holds=held, starter_pid=me, starter_start=jobs.proc_start(me), **more)
        before = len(msgs())
        w = queued("alpha work", A, wanted)
        assert orch_headsup.step(cfg()) == 1
        (m,) = msgs()[before:]
        assert m["to"] == [A, B] and w.id in m["text"] and holder.id in m["text"]
        assert f"waits for the hold {name}, " in m["text"] and f"1 of 1 in line for {name}" in m["text"]
        assert orch_headsup.step(cfg()) == 0
        w.update(status="done", queued_ts=None)
        j.end("done", {"status": "done"})
        assert resources.holders() == {}


def test_hold_holder_told_when_waiter_first_and_higher(home, monkeypatch):
    plan = tasks.new_task("alpha plan", owner=A, mode="plan", priority="high")
    holder = tasks.new_task("beta work", owner=B)
    holding(monkeypatch, "ollama", holder)
    w = queued("alpha urgent", A, ["ollama"], plan=plan.id)
    queued("gamma later", C, ["ollama"], ago=10)
    orch_headsup.step(cfg())
    to_ab = [m for m in msgs() if m["to"] == [A, B]]
    assert len(to_ab) == 1 and f"{w.id}: alpha urgent (app chat · alpha) waits for the hold ollama" in to_ab[0]["text"]
    assert "1 of 2 in line for ollama, level high" in to_ab[0]["text"]
    to_cb = [m for m in msgs() if m["to"] == [C, B]]
    assert len(to_cb) == 1 and "2 of 2 in line" in to_cb[0]["text"]     # one thread per (waiter, holder) pair
    orch_headsup.step(cfg())
    assert len(msgs()) == 2


def test_hold_holder_not_told_when_waiter_not_higher(home, monkeypatch):
    holder = tasks.new_task("beta work", owner=B)
    holding(monkeypatch, "ollama", holder)
    queued("alpha work", A, ["ollama"])
    orch_headsup.step(cfg())
    assert [m["to"] for m in msgs()] == [[A, B]]                       # both must agree an order


def test_hold_never_about_own_tasks(home, monkeypatch):
    holder = tasks.new_task("alpha one", owner=A)
    holding(monkeypatch, "ollama", holder)
    queued("alpha two", A, ["ollama"])
    assert orch_headsup.step(cfg()) == 0 and msgs() == []


def test_hold_owner_less_named_question_mark_and_never_addressed(home, monkeypatch):
    holder = tasks.new_task("no owner", owner=None)
    holding(monkeypatch, "ollama", holder)
    queued("alpha work", A, ["ollama"])
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert m["to"] == [A] and m["needs_reply"] == [A] and f"{holder.id}: no owner (no owner) has held" in m["text"]
    # a waiter with no owner (or `unknown`) cannot be told: only its holder is
    holder2 = tasks.new_task("beta", owner=B)
    holding(monkeypatch, "lab-vm", holder2, jid="j2")
    queued("unknown work", "unknown", ["lab-vm"])
    orch_headsup.step(cfg())
    assert len(msgs()) == 2 and msgs()[-1]["to"] == [B]


def test_hold_dedupe_survives_restart_and_is_pruned_when_wait_ends(home, monkeypatch):
    holder = tasks.new_task("beta work", owner=B)
    holding(monkeypatch, "ollama", holder)
    w = queued("alpha work", A, ["ollama"])
    orch_headsup.step(cfg())
    st = state()
    assert any(w.id in k for k in st["threads"])
    orch_headsup.step(cfg())                                       # a fresh read of the state: a restart
    assert len(msgs()) == 1
    w.update(status="active", waiting_for=None)                    # the wait ended: the thread stays (both open)
    orch_headsup.step(cfg())
    assert any(w.id in k for k in state()["threads"])
    holding(monkeypatch, "ollama", holder, jid="j-new")            # a new holder job, same hold: nothing new
    w.update(status="queued")
    orch_headsup.step(cfg())
    assert len(msgs()) == 1
    holder.update(status="done")                                   # a task closed: the thread is dropped
    orch_headsup.step(cfg())
    assert state()["threads"] == {}


# --- 2. job slots ----------------------------------------------------------------------------------------------
def running(monkeypatch, *pairs):
    js = [Job(f"j{i}", t.id) for i, t in enumerate(pairs)]
    monkeypatch.setattr(jobs, "active_jobs", lambda: js)
    monkeypatch.setattr(resources, "holders", lambda: {})
    return js


def test_slot_wait_after_threshold_lists_who_runs_the_slots(home, monkeypatch):
    bs = [tasks.new_task(f"beta {i}", owner=B) for i in range(2)]
    g = tasks.new_task("gamma", owner=C)
    orch_comm._update_status(B, text="big refactor")
    running(monkeypatch, *bs, g)
    w = queued("alpha", A, ago=5 * 60)
    orch_headsup.step(cfg())
    assert msgs() == []                                             # 5 min < heads_up_slot_wait_min 20
    w.update(queued_ts=time.time() - 25 * 60)
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert m["to"] == [A]
    for part in (w.id, "waited 25 min", 'app chat · beta runs 2 (status "big refactor")', "app chat · gamma runs 1 (no status set)",
                 "1 of 1 in the queue", "no reply needed"):
        assert part in m["text"], (part, m["text"])
    orch_headsup.step(cfg())
    assert len(msgs()) == 1


def test_slot_heavy_owner_told_at_most_hourly(home, monkeypatch):
    bs = [tasks.new_task(f"beta {i}", owner=B) for i in range(3)]
    running(monkeypatch, *bs)
    w1 = queued("alpha 1", A, ago=25 * 60)
    orch_headsup.step(cfg())
    to_b = [m for m in msgs() if m["to"] == [B]]
    assert len(to_b) == 1 and f"{w1.id}: alpha 1 (app chat · alpha) has waited" in to_b[0]["text"] and \
        "you run 3 of the 3" in to_b[0]["text"]
    queued("gamma 1", C, ago=24 * 60)
    orch_headsup.step(cfg())
    assert len([m for m in msgs() if m["to"] == [B]]) == 1          # within the hour: not again
    assert len([m for m in msgs() if m["to"] == [C]]) == 1
    queued("gamma 2", C, ago=21 * 60)
    orch_headsup.step(cfg(), now=time.time() + 3601)
    assert len([m for m in msgs() if m["to"] == [B]]) == 2          # an hour later: again


def test_slot_not_when_a_slot_is_free_or_waiting_for_a_hold(home, monkeypatch):
    b = tasks.new_task("beta", owner=B)
    running(monkeypatch, b)
    w = queued("alpha", A, ago=25 * 60)
    orch_headsup.step(cfg())
    assert msgs() == []                                             # 1 of 3 slots used
    running(monkeypatch, b, b, b)
    holder = tasks.new_task("gamma holds", owner=B)
    holding(monkeypatch, "ollama", holder)                          # the hold is really held now
    h = queued("alpha hold", A, ["ollama"], ago=25 * 60)
    orch_headsup.step(cfg())
    slot = [m["text"] for m in msgs() if m["to"] == [A] and "job slot" in m["text"]]
    assert len(slot) == 1 and w.id in slot[0] and h.id not in slot[0]


def test_slot_when_stored_waiting_for_is_stale(home, monkeypatch):
    """Review F1: the hold was freed but every slot is busy, so tick never retried the start and waiting_for stayed
    set; the task waits for a slot and gets the slot heads-up (decided from live holders)."""
    b = tasks.new_task("beta", owner=B)
    running(monkeypatch, b, b, b)
    monkeypatch.setattr(resources, "holders", lambda: {})
    h = queued("alpha hold", A, ["ollama"], ago=45 * 60)            # waiting_for=["ollama"], stale
    orch_headsup.step(cfg())
    to_a = [m["text"] for m in msgs() if m["to"] == [A]]
    assert len(to_a) == 1 and h.id in to_a[0] and "job slot" in to_a[0]
    assert any(m["to"] == [B] and h.id in m["text"] for m in msgs())   # beta runs 3 of 3


def test_slot_never_about_own_tasks(home, monkeypatch):
    bs = [tasks.new_task(f"alpha {i}", owner=A) for i in range(3)]
    running(monkeypatch, *bs)
    queued("alpha waits", A, ago=25 * 60)
    orch_headsup.step(cfg())
    assert [m["to"] for m in msgs()] == [[A]]                       # the waiter's own; no "heavy" to itself


# --- 3. file overlap -------------------------------------------------------------------------------------------
def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd)] + list(args), check=True, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


@pytest.fixture
def repo(home):
    r = home / "shop"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    for i in range(14):
        (r / f"f{i}.py").write_text("x\n")
    (r / "CLAUDE.md").write_text("# map\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


def worktree_task(repo, name, owner, edits=(), new=()):
    wt = repo.parent / name
    git(repo, "worktree", "add", "-q", "-b", name, str(wt))
    base = git(wt, "rev-parse", "HEAD")
    for f in edits:
        (wt / f).write_text(f"{name}\n")
    for f in new:
        (wt / f).write_text("new\n")
    return tasks.new_task(name, owner=owner, repo=str(repo), workdir=str(wt), worktree=True, base_commit=base)


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(resources, "holders", lambda: {})
    monkeypatch.setattr(jobs, "active_jobs", lambda: [])


def test_overlap_message_to_both_with_files_and_merge_order(repo, quiet):
    plan = tasks.new_task("beta plan", owner=B, mode="plan", priority="high")
    a = worktree_task(repo, "ta", A, edits=["f1.py", "f2.py"], new=["shared_new.py"])
    b = worktree_task(repo, "tb", B, edits=["f2.py", "f3.py"], new=["shared_new.py"])
    b.update(plan=plan.id)
    git(repo.parent / "ta", "add", "f1.py")
    git(repo.parent / "ta", "commit", "-qm", "a commit")             # committed changes count too
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert sorted(m["to"]) == [A, B]
    t = m["text"]
    assert a.id in t and b.id in t and m["subject"].startswith("shop ") and "both change f2.py and shared_new.py." in t
    assert m["subject"].endswith("both change 2 files") and m["needs_reply"] == sorted(m["to"])
    assert f"would take {b.id} first" in t                              # beta's plan is high
    assert "f1.py" not in t and "f3.py" not in t


def test_overlap_resent_only_when_shared_set_grows(repo, quiet):
    worktree_task(repo, "ta", A, edits=["f1.py", "f2.py"])
    worktree_task(repo, "tb", B, edits=["f2.py"])
    now = time.time()
    orch_headsup.step(cfg(heads_up_reply_min=60), now=now)
    assert len(msgs()) == 1
    orch_headsup.step(cfg(heads_up_reply_min=60), now=now + 600)                             # same set: nothing
    assert len(msgs()) == 1
    (repo.parent / "tb" / "f1.py").write_text("b\n")
    orch_headsup.step(cfg(heads_up_reply_min=60), now=now + 1200)
    last = msgs()[-1]
    assert len(msgs()) == 2 and last["re"] == msgs()[0]["id"] and "now also both change f1.py." in last["text"]
    assert "f2.py" not in last["text"] and "needs_reply" not in last


def test_overlap_computed_at_most_every_overlap_min(repo, quiet, monkeypatch):
    worktree_task(repo, "ta", A, edits=["f2.py"])
    worktree_task(repo, "tb", B)
    calls = []
    real = orch_headsup.changed_files
    monkeypatch.setattr(orch_headsup, "changed_files", lambda d, c: calls.append(d["id"]) or real(d, c))
    now = time.time()
    orch_headsup.step(cfg(), now=now)
    assert len(calls) == 2 and msgs() == []
    (repo.parent / "tb" / "f2.py").write_text("b\n")
    orch_headsup.step(cfg(), now=now + 120)                             # within 5 min: cached, not recomputed
    assert len(calls) == 2 and msgs() == []
    orch_headsup.step(cfg(), now=now + 301)
    assert len(calls) == 4 and len(msgs()) == 1


def test_overlap_names_at_most_ten_files_then_plus_n(repo, quiet):
    fs = [f"f{i}.py" for i in range(13)]
    worktree_task(repo, "ta", A, edits=fs)
    worktree_task(repo, "tb", B, edits=fs)
    orch_headsup.step(cfg())
    t = msgs()[0]["text"]
    shown = sorted(fs)[:5]                                              # f0, f1, f10, f11, f12, f2, ...
    assert ", ".join(shown) + " and 8 more files." in t and t.count(".py") == 5
    assert msgs()[0]["subject"].endswith("13 files")


def test_overlap_leaves_out_wiring_and_same_owner(repo, quiet):
    a = worktree_task(repo, "ta", A, new=[".mcp.json", "CLAUDE.md.beacon-bak"])
    b = worktree_task(repo, "tb", B, new=[".mcp.json"])
    for name in ("ta", "tb"):
        p = repo.parent / name / "CLAUDE.md"
        p.write_text(p.read_text() + "\n<!-- beacon:worker-rules:begin -->\nrules\n<!-- beacon:worker-rules:end -->\n")
    worktree_task(repo, "tc", A, edits=["f5.py"])
    worktree_task(repo, "td", A, edits=["f5.py"])                       # same owner: never
    orch_headsup.step(cfg())
    assert msgs() == []
    assert orch_headsup.changed_files(a.data, cfg()) == set() == orch_headsup.changed_files(b.data, cfg())
    p = repo.parent / "tb" / "CLAUDE.md"
    p.write_text("# map, changed\n" + p.read_text())                    # a real CLAUDE.md change counts
    assert orch_headsup.changed_files(b.data, cfg()) == {"CLAUDE.md"}


def test_overlap_checkout_mode_diffs_against_head_and_closed_tasks_drop(repo, quiet):
    (repo / "f4.py").write_text("ve\n")
    co = tasks.new_task("checkout", owner=A, repo=str(repo), workdir=str(repo), worktree=False, base_commit="")
    wt = worktree_task(repo, "tb", B, edits=["f4.py"])
    now = time.time()
    orch_headsup.step(cfg(), now=now)
    (m,) = msgs()
    assert co.id in m["text"] and "f4.py" in m["text"]
    assert list(state()["threads"])
    wt.update(status="done")
    orch_headsup.step(cfg(), now=now + 400)
    assert state()["threads"] == {}


# --- 4. hook, dedupe, off switch -------------------------------------------------------------------------------
def test_hook_tick_runs_it_outside_the_start_lock_and_survives_errors(home, quiet, monkeypatch):
    seen = []

    def probe(c, now=None):
        config.home().mkdir(parents=True, exist_ok=True)
        fd = os.open(str(resources.lock_path()), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)             # the start lock is free here
            seen.append("free")
        except BlockingIOError:
            seen.append("held")
        finally:
            os.close(fd)
        return real(c, now)
    real = orch_headsup.step
    monkeypatch.setattr(orch_headsup, "step", probe)

    def boom(self):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(orch_headsup.Round, "run", boom)
    logged = []
    from ccbridge import logs
    monkeypatch.setattr(logs, "write", lambda text, **kw: logged.append((text, kw)))
    text, items = orchestrator.tick_items(cfg(), window=False)
    assert seen == ["free"] and isinstance(text, str)
    assert len(logged) == 1 and "disk on fire" in logged[0][0] and len(logged[0][0]) <= logs.MSG_CHARS


def test_hook_in_tick_step_source():
    src = open(os.path.join(ROOT, "ccbridge", "orch_board.py"), encoding="utf-8").read()
    body = src[src.index("def _tick_items"):src.index("TICK_DONE_ACTION =")]
    assert "orch_headsup.step(cfg)" in body
    assert body.index("orch_headsup.step(cfg)") > body.index("queue_round.start_queued(cfg, start_task")      # after the starts
    w = open(os.path.join(ROOT, "ccbridge", "cli_watch.py"), encoding="utf-8").read()
    assert "orchestrator.tick_items(" in w                                         # watch runs the same step


def test_hook_busy_lock_skips_the_round(home, monkeypatch):
    holder = tasks.new_task("beta work", owner=B)
    holding(monkeypatch, "ollama", holder)
    queued("alpha work", A, ["ollama"])
    d = config.orch_dir()
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(d / "headsup.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert orch_headsup.step(cfg()) == 0 and msgs() == []
    finally:
        os.close(fd)
    assert orch_headsup.step(cfg()) == 1


def test_dedupe_state_file_is_atomic_and_corrupt_state_recovers(home, monkeypatch):
    holder = tasks.new_task("beta work", owner=B)
    holding(monkeypatch, "ollama", holder)
    queued("alpha work", A, ["ollama"])
    d = config.orch_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "headsup.json").write_text("{not json")
    assert orch_headsup.step(cfg()) == 1
    st = json.loads((d / "headsup.json").read_text())
    assert set(st) >= {"threads", "slot", "heavy", "slot_root"}
    assert not [p for p in os.listdir(d) if ".tmp" in p]


def test_off_switch(home, monkeypatch):
    holder = tasks.new_task("beta work", owner=B)
    holding(monkeypatch, "ollama", holder)
    queued("alpha work", A, ["ollama"])
    assert orch_headsup.step(cfg(heads_up=False)) == 0 and msgs() == []
    assert not (config.orch_dir() / "headsup.json").exists()


def test_off_switch_config_keys_validated(home):
    assert config.DEFAULTS["heads_up"] is True
    assert config.DEFAULTS["heads_up_slot_wait_min"] == 20 and config.DEFAULTS["heads_up_overlap_min"] == 5
    config.validate(dict(config.DEFAULTS))
    for key, bad in (("heads_up", "yes"), ("heads_up_slot_wait_min", 0), ("heads_up_overlap_min", 1.5),
                     ("heads_up_overlap_min", True)):
        with pytest.raises(SystemExit, match=key):
            config.validate(dict(config.DEFAULTS, **{key: bad}))
    cfgp = config.path()
    cfgp.parent.mkdir(parents=True, exist_ok=True)
    cfgp.write_text(json.dumps({"heads_up": False, "heads_up_overlap_min": 9}))
    c = config.load()
    assert c["heads_up"] is False and c["heads_up_overlap_min"] == 9 and c["heads_up_slot_wait_min"] == 20


def test_hook_config_py_line_cap_and_env_table_unchanged():
    n = len(open(os.path.join(ROOT, "ccbridge", "config.py"), encoding="utf-8").read().splitlines())
    assert n <= 450
    assert config._ENV["CCBRIDGE_MODEL"] == "model" and config._ENV["CCBRIDGE_WORKER_MODEL"] == "worker_model"
    assert config.DEFAULTS["log_max_per_min"] == 60 and config.DEFAULTS["log_max_day_bytes"] == 5_000_000
