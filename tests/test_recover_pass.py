# -*- coding: utf-8 -*-
"""The recover pass (`ccbridge/recover.py`, README "After a restart"): a job lost by a Mac restart resumes once
(claimed under the task's flock, logged `auto: lost-after-restart`), what it skips, the retry cap, holds' health,
`--req` tasks, a bare job's own session, `--dry-run`, two passes at once, the merge queue at boot, and the boot
guards (shared hold with the pane restore, crash loop, memory; keyword `boot_guard`). Hermetic: scratch
CCBRIDGE_HOME, the boot time / guards are stand-ins, a task's start is a stand-in (a bare job: fake claude)."""
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

from ccbridge import (bootinfo, cli, cli_admin, config, health, jobs, ledgerio, mergeq, orch_base, orch_board,
                      orch_ident, orch_labback, orch_owner, orch_reqtasks, orch_tasks, orchestrator, proctree, recover, recover_jobs, tasks,
                      termrestore)
from ccbridge.cli_watch import event_line

TESTS = Path(__file__).resolve().parent
DEAD = 4194000          # a pid nothing runs as (macOS pid_max 99998): its runner is gone


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV,
              "CCBRIDGE_MAX_PARALLEL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    st = {"boot": time.time() - 3600, "loop": (False, "normal"), "mem": (True, "ok"), "log": [], "starts": []}
    monkeypatch.setattr(bootinfo, "boot_ts", lambda: st["boot"])
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: st["boot"])
    monkeypatch.setattr(bootinfo, "loop_guard", lambda cfg: st["loop"])
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: st["mem"])
    monkeypatch.setattr(bootinfo, "net_ok", lambda timeout=5: True)
    monkeypatch.setattr(recover, "_log", lambda cfg, text: st["log"].append(text))
    monkeypatch.setattr(recover, "_notify", lambda cfg, text: st["log"].append("notify: " + text))
    monkeypatch.setattr(recover, "_sleep", lambda s: None)

    def no_ledger(cfg, t):
        raise ledgerio.LedgerOpError("no ledger in this test")
    monkeypatch.setattr(orch_tasks, "ledger_state", no_ledger)

    def start(t, cfg, window=True):         # a started job: alive as far as this test cares (started after the boot)
        j = jobs.new_job("resumed", "beacon", cwd=t.data["workdir"], task=t.id)
        j.update(status="running", started_ts=time.time(), runner_pid=DEAD)
        t.add_job(j)
        st["starts"].append((t.id, j.id))
        return j, [f"started job {j.id}"]
    monkeypatch.setattr(orch_tasks, "start_task", start)
    recover._last.clear()
    (tmp_path / "repo").mkdir()
    st["tmp"], st["repo"] = tmp_path, tmp_path / "repo"
    st["cfg"] = dict(config.load(), boot_hold_min=0, boot_start_spacing_s=0, notify=False, max_parallel=4)
    return st


def task(env, title="impl", **kw):
    repo = str(env["repo"])
    t = tasks.new_task(title, repo=repo, workdir=repo, **kw)
    t.update(status="started")
    return t


def lost(env, t, ago=600.0, kind="beacon", **meta):
    """A job of `t` (None: a bare job) that ran when the Mac restarted: started `ago` s before the boot."""
    j = jobs.new_job("work", kind, cwd=str(env["repo"]), **({"task": t.id} if t else {}), **meta)
    j.update(status="running", started_ts=env["boot"] - ago, runner_pid=DEAD)
    if t:
        t.add_job(j)
    return j


def run(env, source="cli", **kw):
    return recover.run(env["cfg"], source, **kw)


def entries(t):
    return [ln for ln in t.read("decisions.md").splitlines() if ln.startswith("trigger=auto: lost-after-restart")]


# --- eligibility, once ----------------------------------------------------------------------------------------------
def test_recover_pass_lost_before_boot_resumed_once_and_logged(env):
    t = task(env)
    j = lost(env, t)
    out = run(env)
    assert len(env["starts"]) == 1 and env["starts"][0][0] == t.id
    c = t.data["recover"]
    assert (c["job"], c["n"], c["capped"], c["started"]) == (j.id, 1, False, env["starts"][0][1])
    assert c["result"] == f"resumed {c['started']}" and c["boot"] == env["boot"] and c["pid"] == os.getpid()
    ln = entries(t)
    assert ln == [f"trigger=auto: lost-after-restart; mode=auto; boot={recover_jobs.iso(env['boot'])}; job={j.id}; "
                  "pane=-"]
    assert "computer restarted" in t.data["pending_note"] and j.id in t.data["pending_note"]
    assert any(f"{t.id} (lost job {j.id}): resumed" in x for x in out)
    r = bootinfo.read()["recover"]
    assert r["boot_ts"] == env["boot"] and r["summary_done"] is True
    assert r["jobs"] == [{"task": t.id, "lost_job": j.id, "result": c["result"]}]
    assert [x for x in env["log"] if not x.startswith("notify")] == [
        f"restart {recover_jobs.iso(env['boot'])}: 1 jobs resumed, 0 waiting, 0 capped; orphan plans: none"]
    assert run(env) == [] and len(env["starts"]) == 1 and len(entries(t)) == 1      # the second pass: nothing
    assert run(env, "tick") == []


def test_recover_pass_not_lost_after_boot_or_with_recorded_end(env):
    a, b = task(env, "crash"), task(env, "ended")
    lost(env, a, ago=-60)                            # started after the boot: a crash, attention only
    jb = lost(env, b)
    jb.update(status="failed", ended_ts=env["boot"] - 5)        # a recorded end wins
    run(env)
    assert env["starts"] == [] and "recover" not in a.data and "recover" not in b.data


def test_recover_pass_boot_ts_none_does_nothing(env):
    t = task(env)
    lost(env, t, ago=10)
    env["boot"] = None
    assert run(env) == ["recover: boot time unknown (sysctl failed): nothing done"]
    assert run(env, "tick") == []
    assert env["starts"] == [] and not bootinfo.path().exists() and "recover" not in t.data


def test_recover_pass_skips_needs_ve_race_plan_and_final(env):
    ve, race, fin = task(env, "ve"), task(env, "race"), task(env, "fin")
    for t in (ve, race, fin):
        lost(env, t)
    ve.update(needs_ve={"question": "which VM?", "since": "x"})
    race.update(race_lost_to="t-other")
    fin.update(status="abandoned")
    plan = tasks.new_task("plan", mode="plan", repo=str(env["repo"]), workdir=str(env["repo"]), status="active")
    run(env)
    assert env["starts"] == []
    res = {e["task"]: e["result"] for e in bootinfo.read()["recover"]["jobs"]}
    assert res == {ve.id: "skipped: waits for Ve", race.id: "skipped: lost a race to t-other"}
    assert plan.id not in res


def test_recover_pass_max_parallel_full_queued_note_kept(env):
    t = task(env)
    j = lost(env, t)
    env["cfg"]["max_parallel"] = 0
    run(env)
    d = t.data
    assert env["starts"] == [] and d["status"] == "queued" and "computer restarted" in d["pending_note"]
    assert (d["recover"]["result"], d["recover"]["started"]) == ("queued", "queued")
    assert len(entries(t)) == 1 and f"job={j.id}" in entries(t)[0]
    run(env)
    assert len(entries(t)) == 1                       # queued: never a second continue


def test_recover_pass_queued_resume_lost_again_capped(env, monkeypatch):
    t = task(env)
    lost(env, t)
    env["cfg"]["max_parallel"] = 0
    run(env)
    assert t.data["recover"]["started"] == "queued"
    env["cfg"]["max_parallel"] = 4
    real = orch_tasks.start_task

    def start(t, cfg, window=True):                   # the real start_task sets status active
        out = real(t, cfg, window)
        t.update(status="active", queued_reason=None, waiting_for=None)
        return out
    monkeypatch.setattr(orch_board, "start_task", start)
    orch_board.tick_items(env["cfg"], window=False)   # the queue starts it later
    assert len(env["starts"]) == 1
    second = env["starts"][0][1]
    env["boot"] += 7200                               # that job is lost by the next restart
    run(env)
    c = t.data["recover"]
    assert (len(env["starts"]), c["job"], c["n"], c["capped"]) == (1, second, 2, True)


def test_recover_pass_hold_health_fails_waits_then_resumes(env, monkeypatch):
    t = task(env, holds=["kali"])
    lost(env, t)
    up = {"ok": (False, "utmctl: kali is stopped")}
    monkeypatch.setattr(health, "check", lambda hold, cfg: up["ok"])
    out = run(env)
    assert env["starts"] == [] and "recover" not in t.data
    assert any("waiting: kali: health check failed: utmctl: kali is stopped" in x for x in out)
    items = [i for i in recover.board_items() if i["id"].startswith("recover:waits:")]
    assert [i["id"] for i in items] == [f"recover:waits:{t.id}:kali"]
    assert "waits for kali (health check failed" in items[0]["attention"]
    assert t.status() == "needs_orchestrator"         # never failed
    up["ok"] = (True, "up")
    run(env, "tick")
    assert len(env["starts"]) == 1 and t.data["recover"]["n"] == 1
    assert not [i for i in recover.board_items() if i["id"].startswith("recover:waits:")]


def test_recover_pass_lab_given_back_does_not_wait_for_the_lab(env, monkeypatch):
    t = task(env, holds=["kali"], allow_labhand=True)
    lost(env, t, holds=["kali"], allow_labhand=True)
    monkeypatch.setattr(health, "check", lambda hold, cfg: (False, f"{hold} is down"))
    run(env)
    assert env["starts"] == []                        # with the lab it waits
    orch_labback.give_back_lab(t, clear=True, why="the lab part is over")
    run(env, "tick")
    assert len(env["starts"]) == 1


def test_recover_pass_req_task_open_resumed_budget_refused(env, monkeypatch):
    ok, broke = task(env, "req ok", req="REQ-1"), task(env, "req broke", req="REQ-2")
    lost(env, ok)
    jb = lost(env, broke)
    why = "the budget of REQ-2 is exhausted (3/3 sessions): no more job starts for it"
    monkeypatch.setattr(orch_reqtasks, "start_refusal", lambda d: why if d.get("req") == "REQ-2" else None)
    run(env)
    assert [s[0] for s in env["starts"]] == [ok.id]
    c = broke.data["recover"]
    assert c["job"] == jb.id and c["result"] == "refused: " + why
    items = [i for i in recover.board_items() if i["id"] == f"recover:refused:{broke.id}"]
    assert len(items) == 1 and why in items[0]["attention"]
    run(env, "tick")
    assert len(env["starts"]) == 1                    # refused once per boot: not retried


def test_recover_pass_lost_twice_capped_one_attention_line(env):
    t = task(env)
    lost(env, t)
    run(env)
    first = env["starts"][0][1]
    env["boot"] += 7200                               # the resumed job is lost by the next restart too
    run(env)
    c = t.data["recover"]
    assert len(env["starts"]) == 1 and (c["job"], c["n"], c["capped"], c["result"]) == (first, 2, True, "capped")
    items = [i for i in recover.board_items() if i["id"] == f"recover:capped:{t.id}"]
    assert len(items) == 1
    assert f"ccbridge task continue {t.id}" in items[0]["attention"] and "lost again" in items[0]["attention"]
    sig = items[0]["signals"][0]
    assert event_line(items[0], sig) and "lost again" in event_line(items[0], sig)
    assert "1 capped" in env["log"][-1]


def test_recover_pass_bare_claude_job_resumes_its_session(env, monkeypatch):
    fake = env["tmp"] / "claude"
    shutil.copy(TESTS / "fake_claude.py", fake)
    fake.chmod(0o755)
    args_log = env["tmp"] / "claude-args.jsonl"
    monkeypatch.setenv("CCBRIDGE_CLAUDE", str(fake))
    monkeypatch.setenv("FAKE_CLAUDE_ARGS", str(args_log))
    monkeypatch.setenv("CCBRIDGE_NO_WINDOW", "1")
    monkeypatch.setenv("CCBRIDGE_NO_NOTIFY", "1")
    monkeypatch.setenv("PYTHONPATH", str(TESTS.parent))
    j = lost(env, None, kind="claude", claude=str(fake), session_id="sid-restart-1", permission_mode="auto",
             model="", resume=False, parent=None, add_dirs=[], contract=True)
    run(env)
    m = j.meta["recover"]
    assert m["job"] == j.id and m["n"] == 1 and m["result"].startswith("resumed ")
    child = jobs.Job(config.jobs_dir() / m["started"])
    deadline = time.time() + 30
    while time.time() < deadline and not (args_log.exists() and args_log.read_text().strip()):
        time.sleep(0.2)
    argv = json.loads(args_log.read_text().splitlines()[-1])
    i = argv.index("--resume")
    assert argv[i + 1] == "sid-restart-1" and child.meta["parent"] == j.id
    deadline = time.time() + 30
    while time.time() < deadline and child.status() in jobs.ACTIVE:
        time.sleep(0.2)
    run(env)
    assert len([x for x in jobs.all_jobs() if x.meta.get("parent") == j.id]) == 1      # once


# --- dry run, two passes, merge queue, tick / doctor ----------------------------------------------------------------
def _snap(root):
    out = {}
    for dp, _dn, fns in os.walk(root):
        for f in fns:
            p = os.path.join(dp, f)
            if not os.path.isfile(p):               # the door's socket
                continue
            with open(p, "rb") as fh:
                out[p] = (fh.read(), os.stat(p).st_mtime_ns)
    return out


def test_recover_dry_run_writes_nothing(env, capsys):
    t = task(env)
    j = lost(env, t)
    before = _snap(config.home())
    code = cli.main(["recover", "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0 and f"would resume {t.id} (lost job {j.id})" in out and "hold window" in out
    assert _snap(config.home()) == before and env["starts"] == []
    assert not bootinfo.path().exists() and not (config.home() / "recover.lock").exists()


def test_recover_pass_two_concurrent_runs_one_says_running(env, monkeypatch):
    t = task(env)
    lost(env, t)
    inside, release, res = threading.Event(), threading.Event(), {}
    real = recover.collect

    def slow(bt, cfg=None):
        inside.set()
        release.wait(10)
        return real(bt, cfg)
    monkeypatch.setattr(recover, "collect", slow)
    th = threading.Thread(target=lambda: res.setdefault("a", run(env)))
    th.start()
    assert inside.wait(10)
    second = run(env)
    release.set()
    th.join(20)
    assert second == [f"recover: running (pid {os.getpid()})"]
    assert len(env["starts"]) == 1 and t.data["recover"]["n"] == 1


def test_recover_pass_merge_queue_lost_batch_gets_runner(env, monkeypatch):
    d = mergeq.qdir("proj")
    d.mkdir(parents=True)
    jobs.write_json(d / "state.json", {"queue": [], "running": {"id": "b1", "entries": [{"task": "t-x"}]},
                                       "runner": None})
    spawned = []
    monkeypatch.setattr(mergeq, "spawn", lambda name: spawned.append(name) or 4242)
    out = run(env)
    assert spawned == ["proj"]
    assert any("runner 4242 started (re-runs a batch whose runner was gone)" in x for x in out)


def test_recover_pass_tick_hook_runs_once_per_minute(env):
    t = task(env)
    lost(env, t)
    text, _items = orchestrator.tick_items(env["cfg"], window=False)
    assert len(env["starts"]) == 1 and "resumed" in text
    t2 = task(env, "later")
    lost(env, t2)
    bootinfo.update(lambda d: d["recover"].update(summary_done=False))     # not settled: only the throttle holds it
    orchestrator.tick_items(env["cfg"], window=False)
    assert len(env["starts"]) == 1                    # within TICK_GAP_S of the last pass in this process
    recover._last.clear()
    orchestrator.tick_items(env["cfg"], window=False)
    assert len(env["starts"]) == 2


def test_recover_doctor_one_line_per_unchecked_hold(env):
    rows = []
    cli_admin.hold_rows(env["cfg"], lambda level, what, detail="": rows.append((level, what, detail)))
    want = health.unchecked(env["cfg"])
    assert want and [w for _l, w, _d in rows] == [f"hold {h}" for h in want]
    assert all(lv == "INFO" and "no health check" in d for lv, _w, d in rows)
    cfg = dict(env["cfg"], hold_health={h: ["/usr/bin/true"] for h in want})
    rows.clear()
    cli_admin.hold_rows(cfg, lambda level, what, detail="": rows.append(what))
    assert rows == []


# --- boot guards ----------------------------------------------------------------------------------------------------
def test_boot_guard_hold_window_claims_nothing(env):
    t = task(env)
    lost(env, t)
    env["cfg"]["boot_hold_min"] = 3
    out = run(env)
    assert env["starts"] == [] and "recover" not in t.data
    assert any("waiting: hold window until" in x for x in out)
    d = bootinfo.read()
    assert d["hold_until"] > time.time() + 60 and d["recover"]["summary_done"] is False and env["log"] == []
    assert not [i for i in recover.board_items() if i["id"].startswith("recover:held")]    # the window: no item


def test_boot_guard_shared_hold_then_go_resumes_once(env):
    t = task(env)
    lost(env, t)
    bootinfo.update(lambda d: d.update(hold_until=env["boot"] + 1))   # the window is over
    termrestore.hold("test")                           # the pane restore's hold: the same keys
    out = run(env)
    assert env["starts"] == [] and "recover" not in t.data and any("held (held by test)" in x for x in out)
    assert [i["id"] for i in recover.board_items()] == [f"recover:held:{int(env['boot'])}"]
    assert "notify: restart" in env["log"][-1] and "1 waiting (held)" in env["log"][-1]
    assert "panes" not in bootinfo.read()             # termrestore's own record untouched
    termrestore.go("test")
    run(env)
    assert len(env["starts"]) == 1 and t.data["recover"]["n"] == 1
    run(env)
    assert len(env["starts"]) == 1


def test_boot_guard_cli_hold_and_go_call_termrestore(env, capsys):
    t = task(env)
    lost(env, t)
    bootinfo.update(lambda d: d.update(hold_until=env["boot"] + 1))
    assert cli.main(["recover", "--hold"]) == 0
    assert bootinfo.read()["held"]["by"] == "cli"
    assert cli.main(["recover"]) == 0 and env["starts"] == []
    assert cli.main(["recover", "--go"]) == 0
    assert len(env["starts"]) == 1 and bootinfo.read()["go"]["by"] == "cli"
    capsys.readouterr()


def test_boot_guard_dry_run_hold_go_refused_inside_worker(env, monkeypatch, capsys):
    def refuse():
        raise orch_base.OrchestratorError("refused inside a worker")
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", refuse)
    before = json.dumps(bootinfo.read(), sort_keys=True)
    for flag in ("--go", "--hold"):
        assert cli.main(["recover", "--dry-run", flag]) == 2
    assert json.dumps(bootinfo.read(), sort_keys=True) == before
    assert cli.main(["recover", "--dry-run"]) == 0    # a plain dry run stays allowed
    capsys.readouterr()


def test_boot_guard_crash_loop_resumes_at_most_one(env):
    a, b, c = task(env, "a"), task(env, "b"), task(env, "c")
    for i, t in enumerate((a, b, c)):
        lost(env, t, ago=900 - i)
    env["loop"] = (True, "boot 10 min after the previous one (< 30 min)")
    out = run(env)
    assert len(env["starts"]) == 1
    waits = [x for x in out if "waiting: boot loop" in x]
    assert len(waits) == 2
    assert [i["id"] for i in recover.board_items()] == [f"recover:held:{int(env['boot'])}"]
    run(env, "tick")
    assert len(env["starts"]) == 1                    # still one
    termrestore.go("test")
    run(env)
    assert len(env["starts"]) == 3


@pytest.mark.parametrize("mem", [(False, "swap free 900 MB, memory free 14%"), (None, "sysctl vm.swapusage failed")])
def test_boot_guard_memory_low_or_unknown_waits(env, mem):
    t = task(env)
    lost(env, t)
    env["mem"] = mem
    out = run(env, "tick")
    assert env["starts"] == [] and "recover" not in t.data
    assert any("waiting: memory" in x for x in out)
    env["mem"] = (True, "ok")
    recover._last.clear()
    run(env, "tick")
    assert len(env["starts"]) == 1


def test_boot_guard_memory_one_start_at_a_time_with_spacing(env, monkeypatch):
    a, b = task(env, "a"), task(env, "b")
    lost(env, a, ago=900)
    lost(env, b, ago=800)
    env["cfg"]["boot_start_spacing_s"] = 120
    run(env, "tick")
    assert len(env["starts"]) == 1                    # the second waits for the spacing
    assert any("spacing" in e["result"] for e in bootinfo.read()["recover"]["jobs"])
    clock, slept = {"t": time.time()}, []
    monkeypatch.setattr(recover, "_now", lambda: clock["t"])
    monkeypatch.setattr(recover, "_sleep", lambda s: (slept.append(s), clock.__setitem__("t", clock["t"] + s)))
    run(env, "boot")                                  # the boot pass waits the spacing out, then starts the next
    assert len(env["starts"]) == 2 and slept and 100 < sum(slept) <= 120


def test_same_boot_recover_record_kept_when_boot_time_moves(env):
    t = task(env)
    lost(env, t)
    run(env)
    first = bootinfo.read()["recover"]
    n_log = len(env["log"])
    for d in (0.06, 0.12):                               # kern.boottime moved by a fraction of a second
        env["boot"] += d
        run(env)
        assert bootinfo.read()["recover"] == first and len(env["starts"]) == 1
    assert len(env["log"]) == n_log and len(bootinfo.read().get("boots") or []) == 1
    env["boot"] += 20 * 60                               # a real new boot is a new record
    run(env)
    assert bootinfo.read()["recover"]["boot_ts"] == env["boot"]
