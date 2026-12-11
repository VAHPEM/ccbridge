# -*- coding: utf-8 -*-
"""Safe Stop all (`stopall` mode "safe", `stopall_safe`; plan stopall-1211 T2 part A): the lock at once, what is at rest
stops now, what is busy at the end of its turn, everything at the deadline (`stopall_grace_min`); Stop now cuts the
wait; Restart all during the wait cancels it; an expired deadline is acted on by a status read or tick. Hermetic: the
`env` fixture of tests/test_stopall.py (scratch CCBRIDGE_HOME, fake clock), fake parts; no real process."""
import importlib.util
import json
import os

import pytest

from ccbridge import cli, config, proctree, stopall, stopall_bg, stopall_parts as sp, stopall_safe
from test_stopall import FakeParts, env  # noqa: F401  (the fixture)

J1, P1, P2 = {"job": "j1", "task": "t1"}, {"repo": "/r", "pane": 1, "key": "k"}, {"repo": "/r", "pane": 2, "key": "k"}
M1 = {"repo": "/r", "batch": "b1", "name": "q"}
BG = {"kind": "proc", "pid": 500, "start": "Fri Dec 11 21:00:00 2026", "pgid": 500, "argv": ["/bin/zsh", "run.sh"],
      "cwd": "/r", "env": {}, "out": None, "err": None, "tree": [[500, "Fri Dec 11 21:00:00 2026"]]}


class SafeParts(FakeParts):
    """FakeParts with `busy` (what a safe stop waits for) and `stop_everything(found=, soft=)`."""

    def __init__(self, busy=()):
        super().__init__(found={"jobs": [dict(J1)], "panes": [dict(P1), dict(P2)], "merge": [dict(M1)],
                                "vms": ["kali"], "bg": [dict(BG)]})
        self.busy_ids = set(busy)
        self.calls = []

    def busy(self, cfg, found):
        out = [(k, x, "turn running") for k in ("jobs", "panes", "merge", "bg") for x in found.get(k) or []
               if sp.label(k, x) in self.busy_ids]
        return out + ([("vms", v, "waits") for v in found.get("vms") or []] if out else [])

    def stop_everything(self, cfg, only=None, found=None, soft=False):
        self.seen_state.append(stopall.read()["state"])
        if found is None:
            found, _ = self.find(cfg, only)
            if only:
                return {k: [] for k in found}, []
        self.calls.append(({k: [sp.label(k, x) for x in v] for k, v in found.items() if v}, soft))
        for k, v in found.items():                   # stopped: no longer running
            self.found[k] = [x for x in self.found.get(k, []) if x not in v]
        return {k: [dict(x, mid=False, armed=False) if k == "panes" else x for x in v] for k, v in found.items()}, []


@pytest.fixture
def safe(env, monkeypatch):  # noqa: F811
    spawned, killed = [], []
    monkeypatch.setattr(stopall_safe, "spawn_driver", lambda: spawned.append(1) or 4242)
    monkeypatch.setattr(stopall_bg, "kill_left", lambda items: killed.extend(items) or [stopall_bg.label(x)
                                                                                       for x in items])
    p = SafeParts(busy={"job j1 (task t1)", "/r pane 2", "merge queue q batch b1", stopall_bg.label(BG)})
    monkeypatch.setattr(stopall, "parts", p)
    env.update(p=p, spawned=spawned, killed=killed)
    return env


def test_stopall_safe_locks_at_once_idle_stops_busy_waits(safe):
    p = safe["p"]
    res = stopall.stop_all("board")
    d = stopall.read()
    assert d["state"] == "stopping" and stopall.stopped()               # the lock: nothing starts from now on
    assert d["safe"]["deadline_ts"] == safe["t"][0] + 300               # default 5 min
    assert p.calls == [({"panes": ["/r pane 1"]}, False), ({"bg": [stopall_bg.label(BG)]}, True)]   # idle now; bg TERM
    assert [x["pane"] for x in d["stopped"]["panes"]] == [1] and len(d["stopped"]["bg"]) == 1
    assert d["stopped"]["vms"] == [] and d["stopped"]["jobs"] == [] and d["stopped"]["merge"] == []
    whats = [r["what"] for r in res["stopping"]["running"]]
    assert whats == ["job j1 (task t1)", "/r pane 2", "merge queue q batch b1", stopall_bg.label(BG), "VM kali"]
    assert res["stopping"]["mode"] == "safe" and res["stopping"]["left_s"] == 300
    assert safe["spawned"] == [1]
    assert "is stopping since" in stopall.line() and "safe stop, forced at" in stopall.line()
    st = stopall.status()
    assert st["state"] == "stopping" and len(st["stopping"]["running"]) == 5


def test_stopall_safe_step_stops_each_at_turn_end_then_the_rest(safe):
    p = safe["p"]
    stopall.stop_all("board")
    p.busy_ids.discard("/r pane 2")                                      # its turn ended
    assert stopall_safe.step() == "waiting"
    assert p.calls[-1] == ({"panes": ["/r pane 2"]}, False)              # the bg item is not signalled twice
    assert [r["what"] for r in stopall.status()["stopping"]["running"]][0] == "job j1 (task t1)"
    p.busy_ids.clear()                                                   # the job between steps, batch done, bg gone
    p.found["merge"], p.found["bg"] = [], []
    assert stopall_safe.step() == "done"
    d = stopall.read()
    assert d["state"] == "stopped" and "safe" not in d
    assert [x["job"] for x in d["stopped"]["jobs"]] == ["j1"] and d["stopped"]["vms"] == ["kali"]
    assert sorted(x["pane"] for x in d["stopped"]["panes"]) == [1, 2]
    assert safe["killed"] == []                                          # nothing forced
    assert stopall_safe.step() == "done"                                 # the driver ends


def test_stopall_safe_deadline_forces_now_on_status_read(safe):
    p = safe["p"]
    stopall.stop_all("board")
    safe["t"][0] += 299
    stopall.status()
    assert stopall.read()["state"] == "stopping"
    safe["t"][0] += 2                                                    # the driver died; the board polls
    st = stopall.status()
    assert st["state"] == "stopped" and "stopping" not in st
    d = stopall.read()
    assert [x["job"] for x in d["stopped"]["jobs"]] == ["j1"] and d["stopped"]["merge"][0]["batch"] == "b1"
    assert d["stopped"]["vms"] == ["kali"] and sorted(x["pane"] for x in d["stopped"]["panes"]) == [1, 2]
    assert [x["pid"] for x in safe["killed"]] == [500]                  # background work left: SIGKILL
    assert any("forced at its deadline" in t for t in safe["logs"])


def test_stopall_safe_tick_acts_on_expired_deadline(safe):
    stopall.stop_all("board")
    safe["t"][0] += 301
    assert stopall.read()["state"] == "stopping"
    assert stopall.line(expire=True).startswith("ccbridge is stopped since")
    assert stopall.read()["state"] == "stopped"


def test_stopall_safe_expire_skips_while_a_stepper_holds_the_lock(safe):
    stopall.stop_all("board")
    safe["t"][0] += 400
    with stopall_safe.driving(True):
        stopall_safe.expire()                                            # the stepper at it decides
        assert stopall.read()["state"] == "stopping"
    stopall_safe.expire()
    assert stopall.read()["state"] == "stopped"


def test_stopall_safe_stop_now_cuts_the_wait(safe):
    p = safe["p"]
    stopall.stop_all("board")
    res = stopall.stop_all("cli", mode="now")
    d = stopall.read()
    assert d["state"] == "stopped" and "safe" not in d and "stopping" not in res
    assert [x["job"] for x in d["stopped"]["jobs"]] == ["j1"] and d["by"] == "board"   # since / by: the first
    assert sorted(x["pane"] for x in d["stopped"]["panes"]) == [1, 2]
    assert p.found["jobs"] == [] and stopall_safe.step() == "done"


def test_stopall_safe_second_safe_stop_keeps_the_deadline(safe):
    stopall.stop_all("board")
    end = stopall.read()["safe"]["deadline_ts"]
    safe["t"][0] += 60
    stopall.stop_all("cli")
    assert stopall.read()["safe"]["deadline_ts"] == end


def test_stopall_safe_restart_all_cancels_the_stop(safe):
    p = safe["p"]
    stopall.stop_all("board")
    res = stopall.restart_all("cli")
    assert res["cancelled"] is True
    assert ("panes", {"repo": "/r", "pane": 1}) in [(k, x) for k, x, *_ in p.starts]
    assert all(x != {"repo": "/r", "pane": 2} for _k, x, *_ in p.starts)   # not stopped yet: runs on
    d = stopall.read()
    assert d["state"] == "running" and "safe" not in d and not stopall.stopped()
    n = len(p.calls)
    assert stopall_safe.step() == "done" and len(p.calls) == n              # the driver stops nothing more
    assert any("cancelled" in t for t in safe["logs"])


def test_stopall_safe_nothing_busy_is_todays_stop(safe):
    safe["p"].busy_ids.clear()
    res = stopall.stop_all("board")
    assert stopall.read()["state"] == "stopped" and "stopping" not in res and safe["spawned"] == []
    assert res["stopped"]["vms"] == ["kali"] and len(res["stopped"]["bg"]) == 1


def test_stopall_safe_halting_lets_a_batch_finish_inside_the_window(safe):
    stopall.stop_all("board")
    assert stopall.halting(lambda: "suite ran") == "suite ran"            # inside the window: the batch finishes
    safe["t"][0] += 301
    with pytest.raises(stopall.Halt):                                    # past the deadline: cut, requeued
        stopall.halting(lambda: "late")


def test_stopall_safe_halting_cuts_on_stop_now(safe):
    safe["p"].busy_ids = {"merge queue q batch b1"}
    stopall.stop_all("board")
    stopall._update(lambda d: d.pop("safe"))                             # the instant a Stop now sets its state
    with pytest.raises(stopall.Halt):
        stopall.halting(lambda: "x")


def test_stopall_safe_grace_from_config(safe, monkeypatch):
    assert config.load()["stopall_grace_min"] == 5
    monkeypatch.setattr(config, "load", lambda: dict(config.DEFAULTS, stopall_grace_min=2))
    stopall.stop_all("board")
    assert stopall.read()["safe"]["deadline_ts"] == safe["t"][0] + 120


def test_stopall_safe_dry_run_lists_what_it_waits_for(safe):
    res = stopall.stop_all("cli", dry_run=True)
    assert not stopall.path().exists() and safe["p"].calls == []
    assert res["mode"] == "safe" and res["grace_min"] == 5
    assert [b["what"] for b in res["busy"]][:2] == ["job j1 (task t1)", "/r pane 2"]


def test_stopall_safe_cli_safe_and_now(safe, capsys):
    assert cli.main(["stop-all", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "stopped pane: repo /r, pane 1" in out and "stopping: 5 still running" in out
    assert "--now` cuts the wait" in out and "  /r pane 2: turn running" in out
    assert cli.main(["stop-all", "--yes", "--now"]) == 0
    assert stopall.read()["state"] == "stopped" and "ccbridge is stopped since" in capsys.readouterr().out
    assert cli.main(["restart-all", "--dry-run"]) == 0


def test_stopall_safe_cli_restart_says_cancelled(safe, capsys):
    stopall.stop_all("board")
    capsys.readouterr()
    cli.main(["restart-all"])
    assert "the safe Stop all under way was cancelled" in capsys.readouterr().out


def test_stopall_safe_pending_tools_of_a_session(tmp_path):
    f = tmp_path / "s.jsonl"
    use = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a"}, {"type": "text", "text": "x"}]}}
    res = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a"}]}}
    f.write_text(json.dumps(use) + "\nnot json\n")
    assert stopall_safe.pending_tools(f) == 1
    f.write_text(json.dumps(use) + "\n" + json.dumps(res) + "\n")
    assert stopall_safe.pending_tools(f) == 0
    f.write_text(json.dumps(use) + "\n" + json.dumps({"type": "result"}) + "\n")
    assert stopall_safe.pending_tools(f) == 0                            # the session ended
    assert stopall_safe.pending_tools(tmp_path / "none") is None


def test_stopall_safe_job_busy_reads_its_newest_session(safe, monkeypatch, tmp_path):
    from ccbridge import jobs, jobtokens
    j = jobs.new_job("work", "claude", cwd=str(safe["repo"]))
    monkeypatch.setattr(jobs.Job, "status", lambda self: "running")
    s = tmp_path / "stream.jsonl"
    s.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b"}]}}) + "\n")
    monkeypatch.setattr(jobtokens, "files", lambda job, m: [str(s)])
    assert stopall_safe.job_busy({"job": j.id}) == "1 tool call(s) running"
    s.write_text("")
    assert stopall_safe.job_busy({"job": j.id}) == ""
    monkeypatch.setattr(jobtokens, "files", lambda job, m: [])
    assert stopall_safe.job_busy({"job": j.id}) == "its session could not be read"   # not known: it waits


def test_stopall_safe_pane_busy_by_its_activity(safe, monkeypatch, tmp_path):
    from ccbridge import termsess
    monkeypatch.setattr(termsess, "pane_path", lambda key, pane: tmp_path)
    (tmp_path / "activity.json").write_text(json.dumps({"state": "busy"}))
    assert stopall_safe.pane_busy(P1) == "turn running"
    (tmp_path / "activity.json").write_text(json.dumps({"state": "idle", "agents": 0}))
    assert stopall_safe.pane_busy(P1) == ""
    (tmp_path / "activity.json").unlink()
    assert stopall_safe.pane_busy(P1) == ""                              # never had a turn: at rest


def test_stopall_safe_busy_vms_wait_for_the_rest(monkeypatch):
    monkeypatch.setattr(stopall_safe, "pane_busy", lambda x: "")
    monkeypatch.setattr(stopall_safe, "job_busy", lambda x: "")
    assert stopall_safe.busy({}, {"panes": [P1], "jobs": [J1], "vms": ["kali"]}) == []
    got = stopall_safe.busy({}, {"panes": [P1], "merge": [M1], "vms": ["kali"]})
    assert [(k, w) for k, _x, w in got] == [("merge", "its batch runs"), ("vms", "waits for the work above")]
    monkeypatch.setattr(stopall_safe, "pane_busy", lambda x: 1 / 0)
    assert stopall_safe.busy({}, {"panes": [P1]})[0][2] == "could not look: ZeroDivisionError"


def test_stopall_safe_driver_has_no_kill_tag_or_session_marker(env, monkeypatch):  # noqa: F811
    spec = importlib.util.find_spec("ccbridge.stopall_safe")
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)                                        # the real spawn_driver (conftest fakes it)
    seen = {}

    class P:
        def __init__(self, argv, **kw):
            seen.update(argv=argv, **kw)
            open(argv[5], "w").write("4321\n")

        def wait(self, timeout=None):
            return 0
    import types
    real.subprocess = types.SimpleNamespace(Popen=P, DEVNULL=-3, SubprocessError=Exception)   # this copy only
    monkeypatch.setenv(proctree.TAG_VAR, "ab" * 16)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert real.spawn_driver() == 4321
    assert seen["argv"][-2:] == ["-m", "ccbridge.stopall_safe"] and seen["start_new_session"] is True
    assert proctree.TAG_VAR not in seen["env"] and "CLAUDECODE" not in seen["env"]
    assert stopall_bg.CCB_CMD.search(" ".join(seen["argv"][4:]))         # never taken for background work


def test_stopall_safe_drive_loop_ends(safe, monkeypatch):
    stopall.stop_all("board")
    safe["p"].busy_ids.clear()
    safe["p"].found["merge"], safe["p"].found["bg"] = [], []
    monkeypatch.setattr(stopall_safe, "_sleep", lambda s: None)
    assert stopall_safe.drive() == 0 and stopall.read()["state"] == "stopped"
    assert os.environ.get("CCBRIDGE_HOME")
