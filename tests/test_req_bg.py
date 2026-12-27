# -*- coding: utf-8 -*-
"""REQ background runs (`orch_reqbg`, `reqbg_proc`, `reqbg_stopall`, `cli_reqbg`): Eureka starts a long run through
ccbridge (detached, own session, never launchd, never respawned), the Factory pauses / resumes / stops it, Stop all /
Restart all go through its record. Real short child processes (`/bin/sh`, `sleep`) in a scratch CCBRIDGE_HOME (the
`env` fixture of test_stopall), all killed at teardown; never a real launchctl (conftest's refuses everything), never
the real ~/.ccbridge. Who calls is patched at `orch_reqbg.caller` (process ancestry) and `orch_ident.whoami`."""
import contextlib
import io
import os
import signal
import time

import pytest

from ccbridge import (cli, cli_watch, config, eureka_role, eureka_store as store, jobs, orch_ident, orch_reqbg,
                      orchestrator, procenv, proctree, reqbg_proc, reqbg_stopall, stopall, stopall_bg)
import eureka_put
from run_sandbox import run_sandbox
from test_stopall import env  # noqa: F401  (the fixture)

OWNER, OTHER = "app:wag", "app:other"


def wait_for(pred, limit=10.0):
    end = time.time() + limit
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def alive(pid, start=None):
    t = reqbg_proc.table()
    return pid in t and (start is None or t[pid][2] == start)


@pytest.fixture
def bgenv(env, tmp_path, monkeypatch):  # noqa: F811
    repo = tmp_path / "bgrepo"
    repo.mkdir()
    rids = []

    def req(state="working", owner=OWNER, repo_path=repo):
        rid = store.next_id("req")
        with store.reqs_lock():
            store.create_req({"id": rid, "repo": str(repo_path), "state": state, "owner": owner,
                              "created": jobs.now_iso(), "history": [], "kind": "experiment",
                              "question": "Is new faster?", "decision": "switch?", "default": "keep", "base": "main"})
        rids.append(rid)
        return rid
    who = {"caller": ("eureka", os.path.realpath(str(repo)), OWNER), "me": ("unknown", None, "unknown")}
    monkeypatch.setattr(orch_reqbg, "caller", lambda: who["caller"])
    monkeypatch.setattr(orch_ident, "whoami", lambda: who["me"])
    monkeypatch.setattr(stopall_bg, "TERM_WAIT_S", 3.0)
    monkeypatch.setattr(stopall_bg, "osl", stopall_bg.OS())     # real: these tests' own runs only (find is faked)
    spawned, real_spawn = [], reqbg_proc.spawn

    def spawn(*a, **kw):
        got = real_spawn(*a, **kw)
        spawned.append(got)
        return got
    monkeypatch.setattr(reqbg_proc, "spawn", spawn)
    ns = type("NS", (), {})()
    ns.repo, ns.req, ns.who = repo, req, who
    ns.eureka = lambda owner=OWNER, r=repo: who.update(caller=("eureka", os.path.realpath(str(r)), owner))
    ns.factory = lambda me=OWNER, src="as": who.update(caller=("factory", None, None), me=(me, None, src))
    yield ns
    t = proctree._ps(proctree.PS_NOENV) or {}
    for pid, st in spawned:                           # every run this test started dies with it
        if pid in t and t[pid][2] == st:
            with contextlib.suppress(OSError):
                os.killpg(pid, signal.SIGKILL)


def start(ns, rid, name, script, **kw):
    ns.eureka()
    return orch_reqbg.start(rid, name, ["/bin/sh", "-c", script], cwd=str(ns.repo), **kw)


def state(rid, name):
    return store.read_bg(rid)[name]["state"]


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


# --- P1: start / list / exit ------------------------------------------------------------------------------------------
@run_sandbox
def test_start_detached_own_session_no_launchd_output_readable(bgenv, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "s3cret")
    monkeypatch.setenv("HF_HOME", "/h")
    assert reqbg_proc.run_env({proctree.TAG_VAR: "ab" * 16, "HF_HOME": "/h", "CLAUDECODE": "1"}) == {"HF_HOME": "/h"}
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "echo started; env; sleep 30")
    pid = rec["pid"]
    assert alive(pid, rec["start"]) and rec["state"] == "running" and rec["argv"][-1].startswith("echo started")
    assert os.getsid(pid) == pid and os.getpgid(pid) == pid           # its own session and process group
    t = reqbg_proc.table()
    assert t[pid][0] in procenv.adopters(t)                           # double fork: no parent of ours (nor launchd's job)
    assert "MY_API_TOKEN" not in rec["env"] and proctree.TAG_VAR not in rec["env"] and rec["env"]["HF_HOME"] == "/h"
    out = rec["out"]
    assert out.startswith(str(config.home() / "scratch" / "eureka")) and "/eureka/reqs" not in out
    assert wait_for(lambda: "started" in open(out).read())
    text = open(out).read()
    assert "s3cret" not in text and proctree.TAG_VAR not in text and "CCBRIDGE_HOME" not in text
    assert rec["started_at"] and rec["cwd"] == os.path.realpath(str(bgenv.repo))


def test_start_refused_unless_its_own_eureka_and_working(bgenv):
    rid = bgenv.req()
    bgenv.factory()
    with pytest.raises(orchestrator.OrchestratorError, match="own|only"):
        orch_reqbg.start(rid, "x", ["true"])
    bgenv.eureka(owner=OTHER)
    with pytest.raises(orchestrator.OrchestratorError, match="refused"):
        orch_reqbg.start(rid, "x", ["true"])
    done = bgenv.req(state="submitted")
    bgenv.eureka()
    with pytest.raises(orchestrator.OrchestratorError, match="submitted"):
        orch_reqbg.start(done, "x", ["true"])
    assert store.read_bg(rid) == {} and store.read_bg(done) == {}


@run_sandbox
def test_start_refuses_a_name_already_running(bgenv):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    with pytest.raises(orchestrator.OrchestratorError, match="is running"):
        start(bgenv, rid, "pipe", "sleep 30")
    assert store.read_bg(rid)["pipe"]["pid"] == rec["pid"]


@run_sandbox
def test_exit_code_recorded_list_shows_ended_and_one_watch_line(bgenv, monkeypatch):
    rid = bgenv.req()
    start(bgenv, rid, "quick", "echo bye; exit 3")
    assert wait_for(lambda: state(rid, "quick") == "ended", 60)
    rec = store.read_bg(rid)["quick"]
    assert rec["exit"] == 3 and rec["ended_at"]
    rows = orch_reqbg.listing(rid)
    assert rows[0]["state"] == "ended exit 3" and rows[0]["out"].endswith("quick/out.log")
    assert wait_for(lambda: any(h.get("bg") == "ended" and "exit 3" in h["why"]       # the wrapper writes it after the record
                                for h in store.read_req(rid)["history"]), 60), store.read_req(rid)["history"]
    lines = watch_lines(monkeypatch, eureka_role.with_owner(("factory", None), None))
    ended = [ln for ln in lines if "req_bg" in ln]
    assert len(ended) == 1 and "run quick ended exit 3 after" in ended[0], lines
    lines = watch_lines(monkeypatch, eureka_role.with_owner(("eureka", os.path.realpath(str(bgenv.repo))), OWNER))
    assert len([ln for ln in lines if "req_bg" in ln]) == 1, lines


@run_sandbox
def test_list_gone_and_could_not_look(bgenv, monkeypatch):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    assert orch_reqbg.listing(rid)[0]["state"] == "running"
    with monkeypatch.context() as m:
        m.setattr(reqbg_proc, "table", lambda: None)                      # ps failed: never "gone"
        assert orch_reqbg.listing(rid)[0]["state"] == "could not look"
    store.update_bg(rid, lambda runs: runs["pipe"].update(start="Thu Jan  1 00:00:00 2026"))   # pid reused
    assert orch_reqbg.listing()[0]["state"] == "gone"
    os.killpg(rec["pid"], signal.SIGKILL)


@run_sandbox
def test_cli_start_prints_log_paths_and_list_reads(bgenv, monkeypatch):
    rid = bgenv.req()
    monkeypatch.setattr(eureka_role, "_role", lambda: eureka_role.with_owner(
        ("eureka", os.path.realpath(str(bgenv.repo)), False), OWNER))
    bgenv.eureka()
    code, out, err = run_cli("req", "bg", "start", rid, "--name", "pipe", "--cwd", bgenv.repo, "--",
                             "/bin/sh", "-c", "echo --name; sleep 30")
    assert code == 0, err
    assert "running (pid" in out and "stdout: " in out and "stderr: " in out and "scratch/eureka" in out
    assert store.read_bg(rid)["pipe"]["argv"] == ["/bin/sh", "-c", "echo --name; sleep 30"]
    code, out, err = run_cli("req", "bg", "list", rid)
    assert code == 0 and "pipe: running pid" in out, err
    code, _out, err = run_cli("req", "bg", "start", rid, "--", "true")
    assert code == 2 and "--name" in err


def watch_lines(monkeypatch, role, rounds=2):
    monkeypatch.setattr(orchestrator, "eureka_caller", lambda: role)
    monkeypatch.setattr(orchestrator, "orch_identity", lambda: "unknown")
    monkeypatch.setattr(orchestrator, "tick_items", lambda cfg, window=True, only=None: (None, []))
    monkeypatch.setattr(orchestrator, "merge_pending", lambda: set())
    from ccbridge import orch_reqitems
    monkeypatch.setattr(orch_reqitems, "_waits", lambda cfg, reqs: {})
    monkeypatch.setattr(orch_reqitems, "nopane_reqs", lambda: set())
    lines = []
    cli_watch.watch(config.load(), rounds=rounds, interval=0, window=False, out=lines.append, sleep=lambda s: None)
    return lines


# --- P2: pause / resume / stop / refusals ---------------------------------------------------------------------------
@run_sandbox
def test_pause_kills_the_tree_and_resume_starts_again_from_the_record(bgenv):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 31 & sleep 32; wait")
    assert wait_for(lambda: len(stopall_bg._tree(reqbg_proc.table(), rec["pid"])) >= 4)   # wrapper, sh, 2 sleeps
    tree = stopall_bg._tree(reqbg_proc.table(), rec["pid"])
    bgenv.factory()
    assert orch_reqbg.control(rid, "pause", "pipe", why="Ve needs the Mac now", ve_words="pause it") == \
        [("pipe", "paused")]
    t = reqbg_proc.table()
    assert not [p for p, s in tree if p in t and t[p][2] == s]           # the whole tree is gone
    assert state(rid, "pipe") == "paused"
    assert orch_reqbg.control(rid, "resume", "pipe", why="Ve says continue")[0][1].startswith("running (pid")
    new = store.read_bg(rid)["pipe"]
    assert new["pid"] != rec["pid"] and alive(new["pid"], new["start"])
    assert new["argv"] == rec["argv"] and new["cwd"] == rec["cwd"] and new["env"] == rec["env"] and new["runs"] == 2


@run_sandbox
def test_stop_is_final_and_resume_refused(bgenv):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    bgenv.factory()
    assert orch_reqbg.control(rid, "stop", None, why="the arm is finished") == [("pipe", "stopped")]
    assert not alive(rec["pid"], rec["start"]) and state(rid, "pipe") == "stopped"
    with pytest.raises(orchestrator.OrchestratorError, match="for good"):
        orch_reqbg.control(rid, "resume", "pipe", why="try again please")
    assert state(rid, "pipe") == "stopped"


@run_sandbox
def test_resume_every_run_skips_a_stopped_one_and_resumes_the_paused(bgenv):
    rid = bgenv.req()
    start(bgenv, rid, "a-done", "sleep 30")
    start(bgenv, rid, "b-pipe", "sleep 30")
    bgenv.factory()
    orch_reqbg.control(rid, "stop", "a-done", why="this arm is finished")
    orch_reqbg.control(rid, "pause", "b-pipe", why="Ve needs the Mac now")
    got = dict(orch_reqbg.control(rid, "resume", None, why="Ve says continue all"))
    assert got["a-done"].startswith("not resumed: refused") and got["b-pipe"].startswith("running (pid")
    assert state(rid, "a-done") == "stopped" and state(rid, "b-pipe") == "running"


@run_sandbox
def test_pause_by_its_eureka_and_ended_not_written_for_a_paused_run(bgenv):
    rid = bgenv.req()
    start(bgenv, rid, "pipe", "sleep 30")
    assert orch_reqbg.control(rid, "pause", "pipe", why="memory is low here") == [("pipe", "paused")]
    time.sleep(0.5)                                     # the wrapper, if it saw its child die, must not write "ended"
    rec = store.read_bg(rid)["pipe"]
    assert rec["state"] == "paused" and rec.get("exit") is None


@run_sandbox
def test_pause_resume_stop_refused_for_worker_other_owner_and_other_eureka(bgenv, monkeypatch):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    bgenv.factory(me=OTHER)
    with pytest.raises(orchestrator.OrchestratorError, match="owner app:wag"):
        orch_reqbg.control(rid, "pause", None, why="not mine to pause")
    bgenv.eureka(owner=OTHER)
    with pytest.raises(orchestrator.OrchestratorError, match="not to this Eureka"):
        orch_reqbg.control(rid, "stop", None, why="not mine to stop")
    bgenv.factory(src="worker")
    with pytest.raises(orchestrator.OrchestratorError, match="worker"):
        orch_reqbg.control(rid, "pause", None, why="a worker tries it")
    bgenv.factory()
    monkeypatch.setenv("CLAUDECODE", "1")             # a worker session: `refuse_inside_worker`, the real one
    with pytest.raises(orchestrator.OrchestratorError, match="refused"):
        orch_reqbg.control(rid, "resume", None, why="a worker tries it")
    monkeypatch.delenv("CLAUDECODE")
    with pytest.raises(orchestrator.OrchestratorError, match="--why"):
        orch_reqbg.control(rid, "pause", None, why="")
    assert alive(rec["pid"], rec["start"]) and state(rid, "pipe") == "running"


def test_refused_by_the_gate_for_another_owners_eureka(bgenv, monkeypatch):
    rid = bgenv.req()
    monkeypatch.setattr(eureka_role, "_role", lambda: eureka_role.with_owner(
        ("eureka", os.path.realpath(str(bgenv.repo)), False), OTHER))
    code, _out, err = run_cli("req", "bg", "pause", rid, "--why", "not mine to pause")
    assert code == 2 and "refused" in err
    code, out, err = run_cli("req", "bg", "list")
    assert code == 0, err


@run_sandbox
def test_pause_logged_in_history_log_tab_and_one_watch_line_each(bgenv, monkeypatch):
    monkeypatch.setattr("ccbridge.logs.READ", ("decision",))         # written, so that the test sees what is said
    rid = bgenv.req()
    start(bgenv, rid, "pipe", "sleep 30")
    bgenv.factory()
    orch_reqbg.control(rid, "pause", "pipe", why="Ve needs the Mac now", ve_words="dừng lại đi")
    h = [x for x in store.read_req(rid)["history"] if x.get("bg") == "pause"]
    assert len(h) == 1 and h[0]["by"] == OWNER and h[0]["why"] == "Ve needs the Mac now" and \
        h[0]["ve_words"] == "dừng lại đi"
    logged = "\n".join(eureka_put.logged(config.home()))
    assert "background run pipe was paused by app:wag" in logged
    code, out, err = run_cli("req", "show", rid)
    assert code == 0, err
    assert "run pipe: pause by app:wag Ve needs the Mac now" in out
    for role in (eureka_role.with_owner(("factory", None), None),
                 eureka_role.with_owner(("eureka", os.path.realpath(str(bgenv.repo))), OWNER)):
        got = [ln for ln in watch_lines(monkeypatch, role) if "req_bg" in ln]
        assert len(got) == 1 and "paused by app:wag" in got[0] and "dừng lại đi" in got[0], got
    other = eureka_role.with_owner(("eureka", os.path.realpath(str(bgenv.repo))), OTHER)
    assert not [ln for ln in watch_lines(monkeypatch, other) if "req_bg" in ln]   # another owner's Eureka: none


@run_sandbox
def test_pause_signals_only_a_pid_whose_start_time_matches(bgenv, monkeypatch):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    store.update_bg(rid, lambda runs: runs["pipe"].update(start="Thu Jan  1 00:00:00 2026"))   # a reused pid
    bgenv.factory()
    got = orch_reqbg.control(rid, "pause", "pipe", why="Ve needs the Mac now")
    assert got == [("pipe", "paused (its process was gone already)")]
    assert alive(rec["pid"], rec["start"])                # the other process was never signalled
    store.update_bg(rid, lambda runs: runs["pipe"].update(state="running", start=rec["start"]))
    with monkeypatch.context() as m, pytest.raises(orchestrator.OrchestratorError, match="could not look"):
        m.setattr(reqbg_proc, "table", lambda: None)
        orch_reqbg.control(rid, "stop", "pipe", why="ps fails right now")
    assert state(rid, "pipe") == "running"                # unchanged when ps failed


# --- P3: Stop all / Restart all ---------------------------------------------------------------------------------------
def _parts_bg_only(monkeypatch, anon=()):
    from ccbridge import stopall_parts as sp
    monkeypatch.setattr(stopall, "parts", None)
    for name in ("live_jobs", "live_panes", "live_merge"):
        monkeypatch.setattr(sp, name, lambda: [])
    monkeypatch.setattr(sp, "live_vms", lambda cfg: [])
    monkeypatch.setattr(stopall_bg, "find", lambda cfg=None: [dict(x) for x in anon])
    spawned = []
    monkeypatch.setattr(stopall_bg, "start", lambda x, cfg, by, when: spawned.append(x) or ("started", "pid 1"))
    return spawned


def _procs_of(rid, rec):
    t = reqbg_proc.table()
    return [p for p, row in t.items() if f"ccbridge.reqbg_proc {rid} {rec['name']} {rec['token']} " in row[3]]


@run_sandbox
def test_stopall_stops_through_the_record_and_restart_all_starts_exactly_one(bgenv, monkeypatch):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    anon = _parts_bg_only(monkeypatch)
    res = stopall.stop_all("cli", mode="now")
    assert [b["what"] for b in res["stopped"]["bg"]] == [f"background run pipe of {rid}"], res
    got = store.read_bg(rid)["pipe"]
    assert got["state"] == "stopped" and got["stopped_by"] == "Stop all" and "Stop all" in got["why"]
    assert not alive(rec["pid"], rec["start"])
    with pytest.raises(orchestrator.OrchestratorError, match="stopped since"):    # nothing starts while stopped
        bgenv.factory() or orch_reqbg.control(rid, "resume", "pipe", why="too early to resume")
    out = stopall.restart_all("cli")
    assert [b["what"] for b in out["started"]["bg"]] == [f"background run pipe of {rid}"] and not out["errors"]
    new = store.read_bg(rid)["pipe"]
    assert new["state"] == "running" and new["pid"] != rec["pid"] and alive(new["pid"], new["start"])
    assert _procs_of(rid, new) == [new["pid"]] and anon == []        # one process, no "proc" restart
    assert stopall.read()["stopped"]["bg"] == []


@run_sandbox
def test_stopall_never_lists_a_run_as_an_anonymous_proc(bgenv, monkeypatch):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 30")
    tree = stopall_bg._tree(reqbg_proc.table(), rec["pid"])
    proc = {"kind": "proc", "pid": rec["pid"], "start": rec["start"], "pgid": rec["pid"], "argv": ["sleep"],
            "cwd": "/", "env": {}, "out": None, "err": None, "tree": tree}
    other = dict(proc, pid=4242, tree=[[4242, "Thu Jan  1 00:00:00 2026"]])
    _parts_bg_only(monkeypatch, anon=[proc, other])
    found = reqbg_stopall.find({})
    assert [x["kind"] for x in found] == ["proc", "reqbg"] and found[0]["pid"] == 4242
    pre = stopall.stop_all("cli", dry_run=True)
    assert [b["what"] for b in pre["stopped"]["bg"]].count(f"background run pipe of {rid}") == 1


# --- P4: the Eureka pane may not start a launchd job ------------------------------------------------------------------
def test_eureka_settings_deny_launchctl_submit_bootstrap_load_not_remove(env):  # noqa: F811
    from ccbridge import eureka_launch
    deny = eureka_launch.settings()["permissions"]["deny"]
    for sub in ("submit", "bootstrap", "load"):
        assert f"Bash(launchctl {sub}:*)" in deny and f"Bash(*launchctl {sub} *)" in deny, sub
    assert not [r for r in deny if "launchctl remove" in r or "launchctl list" in r]   # old jobs can be cleaned up
    assert not [r for r in deny if "unload" in r]


# --- P5: a run's processes never pass the caller gates (no kill tag, no pane host, yet a Eureka chose their argv) ----
_GATE = """import os, sys
sys.path.insert(0, {pkg!r})
os.environ["CCBRIDGE_HOME"] = {home!r}
import time; time.sleep({wait})
from ccbridge import orch_base
try:
    orch_base.refuse_inside_worker(); r = "passed"
except orch_base.OrchestratorError as e:
    r = str(e)
open({out!r} + ".tmp", "w").write("%d %s" % (os.getppid(), r)); os.rename({out!r} + ".tmp", {out!r})
"""


def _gate_script(out, wait=0.0):
    import sys
    return sys.executable, _GATE.format(pkg=reqbg_proc.PKG_PARENT, home=str(config.home()), out=str(out), wait=wait)


def _gate_result(out):
    assert wait_for(lambda: os.path.exists(out), 20), "the run's child wrote nothing"
    ppid, _sp, msg = open(out).read().partition(" ")
    return int(ppid), msg


@run_sandbox
def test_escape_a_runs_child_is_refused_by_refuse_inside_worker(bgenv, tmp_path):
    rid, out = bgenv.req(), tmp_path / "gate1"
    py, script = _gate_script(out)
    bgenv.eureka()
    orch_reqbg.start(rid, "esc", [py, "-c", script], cwd=str(bgenv.repo))
    _ppid, msg = _gate_result(out)
    assert msg.startswith("refused") and "REQ background run" in msg, msg


@run_sandbox
def test_escape_scrubbed_env_child_still_refused(bgenv, tmp_path):
    rid, out = bgenv.req(), tmp_path / "gate2"
    py, script = _gate_script(out)
    bgenv.eureka()
    orch_reqbg.start(rid, "esc", ["/usr/bin/env", "-i", py, "-c", script], cwd=str(bgenv.repo))
    _ppid, msg = _gate_result(out)
    assert msg.startswith("refused") and "REQ background run" in msg, msg


@run_sandbox
def test_escape_grandchild_in_the_runs_session_after_its_parent_exited(bgenv, tmp_path):
    rid, out = bgenv.req(), tmp_path / "gate3"
    py, script = _gate_script(out, wait=1.0)
    src, sh = tmp_path / "gate3.py", tmp_path / "gate3.sh"
    src.write_text(script)
    sh.write_text(f"#!/bin/sh\n/usr/bin/env -i {py} {src} </dev/null >/dev/null 2>&1 &\nexit 0\n")
    bgenv.eureka()
    rec = orch_reqbg.start(rid, "esc", ["/bin/sh", str(sh)], cwd=str(bgenv.repo))
    ppid, msg = _gate_result(out)
    assert ppid == 1 and os.getsid(rec["pid"]) == rec["pid"], f"the grandchild's parent should have exited (ppid {ppid})"
    assert msg.startswith("refused") and "REQ background run" in msg, msg


def test_escape_wrapper_of_another_home_recognised_plain_process_passes():
    from ccbridge import orch_base
    wrap = "/opt/other/bin/python3.12 -I -m ccbridge.reqbg_proc REQ-9 pipe tok /Users/x/elsewhere -- sleep 99"
    plain = {500: (1, 500, "t0", wrap), 501: (500, 500, "t1", "/bin/sh -c thing"), 502: (501, 500, "t2", "python3 x"),
             600: (1, 600, "t3", "/bin/zsh"), 601: (600, 600, "t4", "rg -m ccbridge.reqbg_proc notes.txt")}
    assert orch_base.reqbg_linked(plain, start=502) and orch_base.reqbg_linked(plain, start=501)
    assert not orch_base.reqbg_linked(plain, start=601)                 # the name as an argument is no wrapper
    assert not orch_base.job_linked(plain, start=502)                   # and no job runner either
    assert orch_base._is_reqbg(wrap) and not orch_base._is_reqbg("python3 -m ccbridge req bg start REQ-1")
    # this test process is under no wrapper (whatever runs the suite)
    assert not orch_base.reqbg_linked(proctree._ps(proctree.PS_NOENV))


@run_sandbox
def test_escape_daemonized_child_setsid_reparented_still_refused(bgenv, tmp_path):
    # a double fork + setsid leaves the run's session and ppid chain: the run's marker still refuses it (`env -i` on
    # top of that is refused by the run's sandbox: test_escape_fully_detached_child_refused)
    rid, out = bgenv.req(), tmp_path / "gate5"
    py, script = _gate_script(out, wait=0.5)
    src = tmp_path / "gate5.py"
    src.write_text(script)
    daemon = ("import os, sys\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n"
              f"        os.execv(sys.executable, [sys.executable, {str(src)!r}])\n    os._exit(0)\nos._exit(0)\n")
    bgenv.eureka()
    orch_reqbg.start(rid, "esc", [py, "-c", daemon], cwd=str(bgenv.repo))
    ppid, msg = _gate_result(out)
    assert ppid == 1 and msg.startswith("refused") and "REQ background run" in msg, msg


@run_sandbox
def test_escape_fully_detached_child_refused(bgenv, tmp_path):
    # P6 (review F1): double fork + setsid + an EMPTY env (execve with {}) leaves no link and no marker variable; the
    # run's sandbox is inherited and cannot be left: still refused, and it cannot write the store either
    rid, out = bgenv.req(), tmp_path / "gate6"
    py, script = _gate_script(out, wait=0.5)
    probe = config.home() / "tasks" / "escaped-write"
    probe.parent.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "gate6.py"
    src.write_text(script + f"\ntry:\n    open({str(probe)!r}, 'w').write('x')\nexcept OSError:\n    pass\n")
    daemon = ("import os, sys\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n"
              f"        os.execve(sys.executable, [sys.executable, {str(src)!r}], {{}})\n    os._exit(0)\nos._exit(0)\n")
    bgenv.eureka()
    orch_reqbg.start(rid, "esc", [py, "-c", daemon], cwd=str(bgenv.repo))
    ppid, msg = _gate_result(out)
    assert ppid == 1 and msg.startswith("refused") and "sandbox" in msg, msg
    time.sleep(0.3)
    assert not probe.exists(), "a run's process wrote the ccbridge home outside scratch/ and logs/"
    assert not reqbg_proc.confined()                     # this test process is outside any run: it passes


# --- P6: the run's sandbox: fail closed, what it denies, a typical pipeline still works -----------------------------
_CONNECT = ("import os, socket, sys\nos.chdir(sys.argv[1])\nfor p in sys.argv[2:]:\n    s = socket.socket("
            "socket.AF_UNIX)\n    s.settimeout(5)\n    try:\n        s.connect(p); s.sendall(b'iecho typed\\n'); "
            "print('connected')\n    except PermissionError:\n        print('denied')\n    except OSError as e:\n"
            "        print('other', e)\n")


def _listen(d, name):
    """A unix socket `name` listening in `d` (bound relative: sun_path is short), counting what reaches it."""
    import socket
    import threading
    cwd = os.getcwd()
    os.chdir(d)
    try:
        s = socket.socket(socket.AF_UNIX)
        s.bind(name)
    finally:
        os.chdir(cwd)
    s.listen(4)
    s.settimeout(0.2)
    got, stop = [], threading.Event()

    def loop():
        while not stop.is_set():
            try:
                c, _ = s.accept()
            except OSError:
                continue
            got.append(c.recv(64))
            c.close()
    t = threading.Thread(target=loop, daemon=True)
    t.start()

    def close():
        stop.set()
        t.join(5)
        s.close()
    return got, close


@run_sandbox
def test_sandbox_typical_pipeline_reads_repo_writes_scratch_exits_0(bgenv, tmp_path):
    # a python pipeline reading a repo file, calling a localhost HTTP service, using a temp file, writing scratch/
    import http.server
    import sys
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"5")

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        rid = bgenv.req()
        (bgenv.repo / "data.txt").write_text("3\n4\n")
        res = config.home() / "scratch" / "eureka" / "pipe-result.txt"
        script = bgenv.repo / "pipeline.py"
        script.write_text("import tempfile, urllib.request\nn = sum(int(x) for x in open('data.txt'))\n"
                          f"n += int(urllib.request.urlopen('http://localhost:{srv.server_address[1]}/', timeout=10)"
                          ".read())\nwith tempfile.NamedTemporaryFile() as t:\n    t.write(b'x')\n"
                          f"open({str(res)!r}, 'w').write(str(n))\n")
        bgenv.eureka()
        rec = orch_reqbg.start(rid, "pipe", [sys.executable, str(script)], cwd=str(bgenv.repo))
        assert wait_for(lambda: state(rid, "pipe") == "ended", 60), store.read_bg(rid)["pipe"]
        assert store.read_bg(rid)["pipe"]["exit"] == 0, open(rec["err"]).read()
        assert res.read_text() == "12"
    finally:
        srv.shutdown()
        srv.server_close()


# --- P7: a pause / stop racing a resume or start never leaves an untracked live process -----------------------------
@run_sandbox
@pytest.mark.parametrize("what", ["pause", "stop"])
@pytest.mark.parametrize("racer", ["resume", "start"])
def test_resume_or_start_during_pause_never_leaves_untracked_process(bgenv, monkeypatch, what, racer):
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "sleep 60")
    real_stop, said = reqbg_proc.stop_tree, {}

    def stop_then_race(r):
        got = real_stop(r)                     # the tree is dead; the pause's final write has not happened yet
        if racer == "resume":
            said["r"] = orch_reqbg._resume(rid, "pipe", "the Eureka", "resume now please", "")
        else:
            bgenv.eureka()
            said["r"] = orch_reqbg.start(rid, "pipe", ["/bin/sh", "-c", "sleep 60"], cwd=str(bgenv.repo))
        return got
    monkeypatch.setattr(reqbg_proc, "stop_tree", stop_then_race)
    bgenv.factory()
    got = orch_reqbg.control(rid, what, "pipe", why="Ve asked to pause the run")
    final = store.read_bg(rid)["pipe"]
    assert final["pid"] != rec["pid"] and alive(final["pid"], final["start"])
    assert final["state"] == "running" and "started again" in got[0][1], (got, final)
    assert orch_reqbg.listing(rid)[0]["state"] == "running"


# --- P8: a start time never seen means "could not look", never a pid alone ------------------------------------------
@run_sandbox
def test_unseen_start_time_never_signals_by_pid_alone(bgenv, monkeypatch):
    import subprocess
    rid = bgenv.req()
    real_table = reqbg_proc.table
    with monkeypatch.context() as m:
        m.setattr(reqbg_proc, "table", lambda: None)                  # every ps right after the spawn fails
        m.setattr(reqbg_proc.time, "sleep", lambda s: None)
        rec = start(bgenv, rid, "pipe", "sleep 2")
    assert rec["start"] is None
    # the wrapper records its own start time (this start's token only)
    assert wait_for(lambda: store.read_bg(rid)["pipe"].get("start"), 60), store.read_bg(rid)["pipe"]
    assert wait_for(lambda: state(rid, "pipe") == "ended", 60)
    other = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
    try:
        # a record without a start time naming a live, unrelated pid (pid reuse): never matched, never signalled
        store.update_bg(rid, lambda runs: runs["pipe"].update(pid=other.pid, state="running", start=None))
        assert reqbg_proc.look(store.read_bg(rid)["pipe"]) is None
        assert orch_reqbg.listing(rid)[0]["state"] == "could not look"
        bgenv.factory()
        with pytest.raises(orchestrator.OrchestratorError, match="could not look"):
            orch_reqbg.control(rid, "stop", "pipe", why="Ve asked to stop the run")
        assert other.poll() is None and state(rid, "pipe") == "running"
        assert real_table() is not None
    finally:
        other.kill()
        other.wait(timeout=10)
