# -*- coding: utf-8 -*-
"""After a Mac restart every pane that was running comes back (`termrecord`, `termrestore`, `term restore`).
In-process only: a fake bootinfo, fake starts (or a real `termsess.start` whose host never spawns), a scratch
CCBRIDGE_HOME; no real PTY, no real `~/.ccbridge`."""
import hashlib
import inspect
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import tmp_owner
from ccbridge import (boardsock, cli, config, eureka_pane, graphserver, logs, proctree, ptyhost, termctx,
                      termdelete, termforget, termhandoff, termnotify, termrecord, termrename, termrepos,
                      termrestart, termrestore, termsess)

_orig_start = termsess.start   # the real one (the env fixture fakes it)
BOOT = 1_765_000_000.0          # this boot
T0 = BOOT + 40                  # the board's first sight of it


class Stop(Exception):
    pass


class FakeBoot:
    """bootinfo's contract (W1-T1): boot_ts, read, update, suite_running, loop_guard, memory_ok, record_boot."""

    def __init__(self, home):
        self.p, self.bt = Path(home) / "boot.json", BOOT
        self.suite, self.loop, self.mem = False, (False, "normal"), (True, "plenty")

    def boot_ts(self):
        return self.bt

    def read(self):
        try:
            return json.loads(self.p.read_text())
        except (OSError, ValueError):
            return {}

    def update(self, fn):
        d = self.read()
        out = fn(d)
        d = d if out is None else out
        self.p.write_text(json.dumps(d))
        return d

    def suite_running(self):
        return self.suite

    def loop_guard(self, cfg):
        return self.loop

    def memory_ok(self, cfg):
        return self.mem

    def record_boot(self, ts, clean):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch, request):
    home = Path(tmp_owner.folder("ccbpr-", dir="/tmp"))   # short: a pane socket path fits 103 bytes
    request.addfinalizer(lambda: tmp_owner.remove(home))
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR):
        monkeypatch.delenv(v, raising=False)
    boot = FakeBoot(home)
    monkeypatch.setattr(termrestore, "bootinfo", boot)
    clock = {"t": T0, "sleeps": 0, "max": 10_000, "on_sleep": None}

    def sleep(s):
        clock["sleeps"] += 1
        clock["t"] += s
        if clock["on_sleep"]:
            clock["on_sleep"](clock)
        if clock["sleeps"] > clock["max"]:
            raise Stop()
    monkeypatch.setattr(termrestore, "_now", lambda: clock["t"])
    monkeypatch.setattr(termrecord, "_now", lambda: clock["t"])
    monkeypatch.setattr(termrestore, "_sleep", sleep)
    alive = {}                                   # str(pane dir) -> True / None (ps cannot tell); default gone
    monkeypatch.setattr(termsess, "_lives", lambda host, d, until=None: alive.get(str(d), False))
    calls = []

    def fake_start(key, repo, pane, **kw):
        calls.append({"key": key, "repo": repo, "pane": pane, "at": clock["t"], **kw})
        return "running"
    monkeypatch.setattr(termsess, "start", fake_start)
    monkeypatch.setattr(eureka_pane, "server_open",
                        lambda key, rp: calls.append({"key": key, "repo": rp, "pane": 7, "eureka": True}) or "running")
    tokens = {}
    monkeypatch.setattr(termctx, "usage", lambda repo, pane, *a, **k: {"context_tokens": tokens.get(pane)})
    lines = []
    monkeypatch.setattr(logs, "write", lambda msg, **kw: lines.append(msg))
    monkeypatch.setattr(termrepos, "known_paths", lambda: set())
    monkeypatch.setattr(eureka_pane, "open_panes", lambda: [])
    cfg = dict(config.load(), notify=True)

    class E:
        pass
    e = E()
    e.home, e.boot, e.clock, e.alive, e.calls, e.tokens, e.lines, e.cfg = (home, boot, clock, alive, calls,
                                                                                     tokens, lines, cfg)
    e.tmp = tmp_path
    return e


def repo(e, name="r1"):
    p = e.tmp / name
    p.mkdir(exist_ok=True)
    return os.path.realpath(p)


def key_of(rp):
    return termrepos.pane_keys(rp)[0]


def pane(e, rp, n, *, started=BOOT - 3600, ended=BOOT - 15, state="stopped", code=-9, record=True, mtime=None):
    """A pane dir as the 10 Dec state left it (state.json stopped, exit -9, ended 15 s before the boot)."""
    key = key_of(rp)
    d = termsess.pane_dir(key, n)
    ptyhost.write_json(str(d / "state.json"), {"state": state, "exit_code": code, "host_pid": 999999,
                                               "host_start": "x", "child_pid": 999998, "started": started,
                                               "ended": ended, "repo": rp})
    if mtime is not None:
        (d / "replay.bin").write_bytes(b"old output")
        os.utime(d / "replay.bin", (mtime, mtime))
    if record:
        termrecord._edit(lambda r: termrecord._put(r, key, rp, n), adds=True)
    return key, d


def rec_ids():
    return sorted(termrecord.read_record())


def run(e, **over):
    return termrestore.run_once(dict(e.cfg, **over))


def past_hold(e):
    """Go straight past the hold window (`go` would also lift the guards: here only the window ends)."""
    e.clock["t"] = T0


# --- pane_restore_record --------------------------------------------------------------------------------------
class Calls(list):
    hosts = None


@pytest.fixture
def no_host(monkeypatch):
    """A real `termsess.start` whose host is never spawned: Popen is a stub, the socket answers once it was 'run'."""
    run_ = set()

    class Proc:
        def __init__(self, argv, **kw):
            run_.add(argv[-1])

        def wait(self, timeout=None):
            return 0

    class Sock:
        def close(self):
            pass
    class Sub:                              # termsess's own `subprocess` only (never the shared module)
        Popen = Proc

        def __getattr__(self, name):
            return getattr(subprocess, name)
    monkeypatch.setattr(termsess, "subprocess", Sub())
    monkeypatch.setattr(termsess, "connect", lambda d, timeout=2.0: Sock() if str(d) in run_ else None)
    got = Calls()

    def command(repo_path, pane, *, fresh=False, **choice):
        got.append({"pane": pane, "fresh": fresh, **choice})
        return {"argv": ["/bin/sh"], "cwd": repo_path, "env": {}}
    monkeypatch.setattr(termsess, "pane_command", command)
    got.hosts = run_                        # a test ends a 'host' by discarding its dir
    return got


def test_pane_restore_record_start_adds_stop_drops(env, monkeypatch, no_host):
    monkeypatch.setattr(termsess, "start", _orig_start)
    rp = repo(env)
    k = key_of(rp)
    assert termsess.start(k, rp, 0) == "running"
    assert rec_ids() == [f"{k}#0"]
    assert termrecord.read_record()[f"{k}#0"]["repo"] == rp
    no_host.hosts.clear()                               # its host ends (as a stop would end it)
    termrestart.page_stop(k, 0)                         # Ve's Stop
    assert rec_ids() == []
    termsess.start(k, rp, 2)
    assert rec_ids() == [f"{k}#2"]
    no_host.hosts.clear()
    other = termsess.pane_dir(k, 3)                     # another Claude pane: 2 is not the last one
    (other / "state.json").write_text("{}")
    termsess.forget(k, 2)                               # the page's Close / Eureka close
    assert rec_ids() == []


def test_pane_restore_record_death_and_rules_restart_keep(env):
    rp = repo(env)
    k, d = pane(env, rp, 1)                              # host died: no stop path ran
    assert rec_ids() == [f"{k}#1"]
    termsess.stop(k, 1)                                  # a rules restart's stop (then its start)
    assert rec_ids() == [f"{k}#1"]
    assert termrecord.note("drop", k, None, 1, "kept") == "kept"      # Eureka reap kept it: nothing dropped
    assert rec_ids() == [f"{k}#1"]
    assert termrecord.note("add", k, rp, 3, "exited") == "exited"     # a child that ended at once: not added
    assert rec_ids() == [f"{k}#1"]


def test_pane_restore_record_rename_moves(env):
    old = repo(env, "old")
    pane(env, old, 1)
    termrecord._edit(lambda r: termrecord._put(r, old, old, 2), adds=True)      # the path key form too
    new = repo(env, "new")
    termrecord.move([old], new)
    got = termrecord.read_record()
    assert sorted(got) == sorted([f"{key_of(new)}#1", f"{new}#2"])
    assert {e["repo"] for e in got.values()} == {new}
    src = inspect.getsource(termrename._do_rename)
    assert src.index("termrecord.move(aliases, dest)") < src.index("after_rename(")


def test_pane_restore_record_delete_forget_remove(env):
    a, b = repo(env, "a"), repo(env, "b")
    pane(env, a, 1)
    pane(env, a, 7)
    pane(env, b, 1)
    termrecord.drop_repo([a])
    assert rec_ids() == [f"{key_of(b)}#1"]
    assert "termrecord.drop_repo([real, *aliases])" in inspect.getsource(termdelete._do_delete)
    assert "termrecord.drop_repo([path])" in inspect.getsource(termforget.forget)


def test_pane_restore_record_reads_and_noop_edits_create_nothing(env, monkeypatch):
    term = config.home() / "term"
    shutil.rmtree(term, ignore_errors=True)
    rp = repo(env, "quiet")
    shutil.rmtree(term, ignore_errors=True)
    termrecord.read_record()
    termrecord.note("drop", key_of(rp), None, 2, "stopped")             # a stop with no record yet
    termrecord.drop_repo([rp])
    termrecord.move([rp], rp + "-new")
    termrecord.save_watch()
    monkeypatch.setattr(termrepos, "known_paths", lambda: {rp})
    assert termrecord.seed() == []                                     # the board start's seed: no pane ever ran
    termrestore.run_once(env.cfg)
    assert not term.exists()                                           # a read-only path makes no term/ dir
    termrecord.note("add", key_of(rp), rp, 1, "running")
    assert rec_ids() == [f"{key_of(rp)}#1"]


def test_pane_restore_record_seeding(env, monkeypatch):
    rp = repo(env)
    k, d = pane(env, rp, 3, state="running", ended=None, record=False)
    k2, d2 = pane(env, rp, 4, state="running", ended=None, record=False)
    env.alive[str(d)] = True                             # pane 3 runs; pane 4's host is gone
    monkeypatch.setattr(termrepos, "known_paths", lambda: {rp})
    termrecord.seed()
    assert rec_ids() == [f"{k}#3"]


# --- pane_restore_candidate -----------------------------------------------------------------------------------
def test_pane_restore_candidate_restored_once(env):
    rp = repo(env)
    k, _ = pane(env, rp, 1)
    assert run(env) == "done"
    assert [(c["pane"], c["restart"]["mode"]) for c in env.calls] == [(1, "resume")]
    assert run(env) == "done"                            # a second board start in the same boot
    assert len(env.calls) == 1
    st = termrestore.status()
    assert st["started"] == 1 and st["queue"][0]["state"] == "started"


def test_pane_restore_candidate_10dec_fixture(env):
    rp = repo(env)
    pane(env, rp, 2, state="stopped", code=-9, started=BOOT - 7200, ended=BOOT - 15)
    run(env)
    assert [c["pane"] for c in env.calls] == [2]


def test_pane_restore_candidate_after_boot_running_and_exited_skipped(env):
    rp = repo(env)
    pane(env, rp, 1, started=BOOT + 5, ended=BOOT + 20)                # crashed after this boot
    k, d = pane(env, rp, 2)
    env.alive[str(d)] = True                                            # the page started it already
    pane(env, rp, 3, state="exited", code=0, ended=BOOT - 3600)         # ended by itself long before
    run(env)
    assert env.calls == []
    whys = {q["pane"]: q["why"] for q in termrestore.status()["queue"]}
    assert "after this boot" in whys[1] and 2 not in whys and "by itself" in whys[3]   # running: not listed


def test_pane_restore_candidate_kinds(env):
    rp = repo(env)
    pane(env, rp, 0, mtime=T0 - 10)
    pane(env, rp, 7, mtime=T0 - 20)                                     # an old record's Eureka: ignored (G-13)
    pane(env, rp, 4, mtime=T0 - 5)
    run(env)
    assert [c["pane"] for c in env.calls] == [4, 0]                     # most recently active first
    shell = env.calls[1]
    assert "restart" not in shell and shell.get("fresh") in (None, False)
    assert env.calls[0]["restart"] == {"mode": "resume"}                # idle, no watch: just resumes


def test_pane_restore_candidate_claude_resumes_own_conversation_and_prefs(env, monkeypatch, no_host):
    monkeypatch.setattr(termsess, "start", _orig_start)
    rp = repo(env)
    k, d = pane(env, rp, 2)
    ptyhost.write_json(str(d / "prefs.json"), {"model": "sonnet", "effort": "high"})
    k3, d3 = pane(env, rp, 3)
    ptyhost.write_json(str(d3 / "prefs.json"), {"model": "opus"})
    run(env)
    by = {g["pane"]: g for g in no_host}
    assert by[2]["model"] == "sonnet" and by[2]["effort"] == "high" and by[2]["restart"]["mode"] == "resume"
    assert by[3]["model"] == "opus" and by[3]["fresh"] is False
    assert sorted(rec_ids()) == sorted([f"{k}#2", f"{k}#3"])


def test_pane_restore_candidate_summary_at_max_tokens(env, monkeypatch):
    rp = repo(env)
    pane(env, rp, 1)
    pane(env, rp, 2)
    env.tokens.update({1: int(env.cfg.get("pane_resume_max_tokens", 150000)), 2: 1000})
    monkeypatch.setattr(termctx, "session_id", lambda repo, pane: "sid-1")
    monkeypatch.setattr(termhandoff, "start", lambda d, repo, sid, now=None: {"nonce": "n", "asked": now})
    monkeypatch.setattr(termhandoff, "poll", lambda d, ask, now=None: "done")
    monkeypatch.setattr(termhandoff, "read", lambda d, ask: "HANDOFF TEXT")
    run(env)
    by = {c["pane"]: c["restart"] for c in env.calls}
    assert by[1]["mode"] == "summary" and "HANDOFF TEXT" in by[1]["handoff"]
    assert by[2]["mode"] == "resume"


def test_pane_restore_candidate_summary_falls_back(env, monkeypatch):
    rp = repo(env)
    pane(env, rp, 1)
    env.tokens[1] = 10 ** 6
    monkeypatch.setattr(termctx, "session_id", lambda repo, pane: "sid-1")
    monkeypatch.setattr(termhandoff, "start", lambda d, repo, sid, now=None: {"nonce": "n", "asked": now})
    monkeypatch.setattr(termhandoff, "poll", lambda d, ask, now=None: "timeout")
    monkeypatch.setattr(termhandoff, "read", lambda d, ask: "")
    run(env)
    assert env.calls[0]["restart"]["mode"] == "resume"
    assert "no handoff" in termrestore.status()["queue"][0]["why"]


def test_pane_restore_candidate_first_message(env):
    rp = repo(env)
    k, d = pane(env, rp, 1)
    ptyhost.write_json(str(d / "activity.json"), {"state": "busy", "at": BOOT - 30})      # mid-turn
    k, d2 = pane(env, rp, 2)
    termrecord._edit(lambda r: r[f"{k}#2"].__setitem__("watch", True))                   # its watch was armed
    pane(env, rp, 3)                                                                       # idle
    run(env)
    by = {c["pane"]: c["restart"] for c in env.calls}
    iso = termrestore._iso(BOOT)
    assert iso in by[1]["message"] and "middle of a turn" in by[1]["message"]
    assert iso in by[2]["message"] and "ccbridge watch" in by[2]["message"]
    assert "message" not in by[3]


def test_pane_restore_candidate_ps_could_not_look(env):
    rp = repo(env)
    k, d = pane(env, rp, 1)
    env.alive[str(d)] = None                             # ps cannot tell
    env.clock["max"] = 3
    with pytest.raises(Stop):
        run(env)
    assert env.calls == []
    env.alive[str(d)] = False
    env.clock["max"] = 10_000
    run(env)
    assert [c["pane"] for c in env.calls] == [1]



def test_pane_restore_candidate_exited_at_shutdown_long_gap(env):
    """Review F2: a child that exited (code >= 0) at the shutdown comes back however long the Mac stayed off."""
    rp = repo(env)
    down = BOOT - 8 * 3600                                                  # an overnight shutdown
    pane(env, rp, 1, state="exited", code=143, ended=down)
    pane(env, rp, 2, state="exited", code=0, ended=down - 2)
    pane(env, rp, 3, state="stopped", code=-9, ended=down - 1)
    pane(env, rp, 4, state="exited", code=0, ended=down - 3600)            # ended by itself 1 h before it
    run(env)
    assert sorted(c["pane"] for c in env.calls) == [1, 2, 3]
    assert "by itself" in {q["pane"]: q["why"] for q in termrestore.status()["queue"]}[4]


def test_pane_restore_candidate_ended_by_itself_no_signal_pane(env):
    """Review F1 (round 4): with no signal-stopped pane, the newest `ended` stands for the shutdown, so a pane that
    ended by itself days before it is still skipped."""
    rp = repo(env)
    down = BOOT - 8 * 3600
    pane(env, rp, 1, state="exited", code=143, started=down - 3600, ended=down)   # exited at the shutdown
    pane(env, rp, 2, state="exited", code=0, started=BOOT - 4 * 86400, ended=BOOT - 3 * 86400)  # by itself, 3 days
    run(env)
    assert [c["pane"] for c in env.calls] == [1]
    assert "by itself" in {q["pane"]: q["why"] for q in termrestore.status()["queue"]}[2]


# --- pane_restore_guard ---------------------------------------------------------------------------------------
def test_pane_restore_guard_hold_window(env):
    rp = repo(env)
    pane(env, rp, 1)
    env.clock["max"] = 0
    with pytest.raises(Stop):
        run(env)
    assert env.calls == []
    st = termrestore.status()
    assert st["hold_until"] == T0 + 3 * 60 and st["waiting"].startswith("hold window")


def test_pane_restore_guard_held_then_go(env):
    rp = repo(env)
    pane(env, rp, 1)
    termrestore.hold("ve")
    env.clock["max"] = 40
    with pytest.raises(Stop):
        run(env)
    assert env.calls == [] and termrestore.status()["held"]["by"] == "ve"
    st = termrestore.go("ve")
    assert st["held"] is None
    env.clock["max"] = 10_000
    run(env)
    assert [c["pane"] for c in env.calls] == [1]


def test_pane_restore_guard_ps_give_up_holds(env, monkeypatch):
    """Review F1: ps failing for 30 min holds the pane (announced) instead of dropping it; `go` starts it."""
    rp = repo(env)
    k, d = pane(env, rp, 1)
    env.alive[str(d)] = None
    past_hold(env)
    assert run(env) == "done"
    q = termrestore.status()["queue"][0]
    assert q["state"] == "held" and "ps could not tell" in q["why"] and env.calls == []
    assert len(env.lines) == 2 and "held" in env.lines[1] and "--go" in env.lines[1] and len(env.lines) == 2
    passes = []
    real = termrestore.run_once
    monkeypatch.setattr(termrestore, "run_once", lambda cfg: passes.append(1) or real(cfg))
    env.clock.update(sleeps=0, max=1)
    with pytest.raises(Stop):                                # the board thread: a held pane starts no pass
        termrestore._main(env.cfg)
    assert passes == [1] and env.calls == []
    passes.clear()
    termrestore.go("ve")
    env.alive[str(d)] = False                                # ps works again
    env.clock.update(sleeps=0, max=1)
    with pytest.raises(Stop):
        termrestore._main(env.cfg)
    assert passes == [1] and [c["pane"] for c in env.calls] == [1]
    assert termrestore.status()["queue"][0]["state"] == "started"


def test_pane_restore_lines_keep_their_command(env, monkeypatch):
    """The log takes 200 characters: a long path, folder name, reason or launcher never cuts the command off."""
    deep = env.tmp / ("a" * 120) / ("b" * 120)
    deep.mkdir(parents=True)
    rp = os.path.realpath(deep)
    assert len(rp) > 200
    k, d = pane(env, rp, 1)
    env.alive[str(d)] = None                                # ps cannot tell: this pane is held
    past_hold(env)
    assert run(env) == "done"
    assert len(env.lines[-1]) <= logs.MSG_CHARS and env.lines[-1].endswith(f"; {termrestore.CCB} --go starts it")
    assert "bbb pane 1: ps could not tell" in env.lines[-1]
    item = {"key": k, "repo": rp, "pane": 1, "tries": 99}
    monkeypatch.setattr(termrestore, "classify", lambda item, bt: (None, "w" * 300))
    for ccb, shown in ((termrestore.CCB, termrestore.CCB), ("/" + "p" * 300 + "/ccbridge term restore", "ccbridge term restore")):
        monkeypatch.setattr(termrestore, "CCB", ccb)
        termrestore._step(env.cfg, env.boot, BOOT, dict(item))
        assert len(env.lines[-1]) <= logs.MSG_CHARS and env.lines[-1].endswith(f"…; {shown} --go starts it")
        assert "pane 1: www" in env.lines[-1]
        for loop in ((True, "l" * 300), (False, "normal")):
            env.boot.loop = loop
            env.boot.update(lambda d: d.pop("panes", None) and None)
            env.alive.clear()
            termrestore._announce(env.cfg, *termrestore._first_sight(env.cfg, env.boot, BOOT))
            want = f": 1 panes stay stopped; {shown} --go" if loop[0] else f"; {shown} --hold keeps them stopped"
            assert len(env.lines[-1]) <= logs.MSG_CHARS and env.lines[-1].endswith(want)


def test_pane_restore_memory_hold_keeps_its_command(env):
    pane(env, repo(env), 1)
    env.boot.mem = (False, "m" * 300)
    past_hold(env)
    env.clock.update(max=100)
    with pytest.raises(Stop):                               # held: the pass waits for `go`
        run(env)
    assert env.calls == [] and len(env.lines[-1]) <= logs.MSG_CHARS
    assert env.lines[-1].startswith("pane restore held: memory: mmm") and env.lines[-1].endswith(f"…; {termrestore.CCB} --go starts them")


def test_boot_restore_v2_no_suite_wait(env):
    """Ve, 11 Dec 2026: a whole test suite running (or ps unable to tell) no longer holds the boot restore back."""
    rp = repo(env)
    pane(env, rp, 1)
    for running in (True, None):
        env.boot.suite = running
        env.calls.clear()
        termrestore._bi().update(lambda d: d.pop("panes", None))
        run(env)
        assert len(env.calls) == 1
        assert termrestore.status()["held"] is None


def test_boot_restore_v2_hold_window_and_memory_stay(env):
    rp = repo(env)
    pane(env, rp, 1)
    env.boot.suite = True
    env.boot.mem = (False, "swap free 900 MB")
    env.clock["max"] = 20
    with pytest.raises(Stop):
        run(env)
    assert env.calls == [] and "memory" in termrestore.status()["waiting"]
    assert termrestore.status()["hold_until"] == T0 + 3 * 60


def test_boot_restore_v2_waiting_list_hides_running_panes(env, capsys):
    rp = repo(env)
    k1, d1 = pane(env, rp, 1)
    k2, d2 = pane(env, rp, 2)
    env.boot.mem = (False, "low")
    env.clock["max"] = 20
    with pytest.raises(Stop):
        run(env)
    assert sorted(x["pane"] for x in termrestore.status()["queue"]) == [1, 2]
    env.alive[str(d2)] = True                    # Ve started pane 2 from the page meanwhile
    assert [x["pane"] for x in termrestore.status()["queue"]] == [1]
    assert cli.main(["term", "restore", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"{rp} pane 1: restore" in out and f"{rp} pane 2" not in out
    from ccbridge import stopall
    assert [w["pane"] for w in stopall.status()["waiting"]] == [1]


def test_pane_restore_guard_loop(env):
    rp = repo(env)
    pane(env, rp, 1)
    pane(env, rp, 2)
    env.boot.loop = (True, "boot 5 min after the previous one")
    env.clock["max"] = 60
    with pytest.raises(Stop):
        run(env)
    assert env.calls == [] and len(env.lines) == 1 and "--go" in env.lines[0]
    termrestore.go("ve")
    env.clock["max"] = 10_000
    run(env)
    assert len(env.calls) == 2


def test_pane_restore_guard_memory(env):
    rp = repo(env)
    pane(env, rp, 1)
    for mem in ((False, "swap free 900 MB"), (None, "sysctl failed")):
        env.boot.mem = mem
        env.clock.update(sleeps=0, max=20)
        with pytest.raises(Stop):
            run(env)
        assert env.calls == [] and "memory" in termrestore.status()["waiting"]
    env.boot.mem = (True, "ok")
    env.clock["max"] = 10_000
    run(env)
    assert len(env.calls) == 1


def test_pane_restore_guard_spacing_and_one_announcement(env):
    rp = repo(env)
    pane(env, rp, 1, mtime=T0 - 1)
    pane(env, rp, 2, mtime=T0 - 2)
    run(env)
    assert [c["pane"] for c in env.calls] == [1, 2]
    assert env.calls[1]["at"] - env.calls[0]["at"] >= 120
    assert env.calls[0]["at"] >= T0 + 180                       # not before the hold window's end
    run(env)                                                     # a second board start: no second announcement
    assert len(env.lines) == 1
    assert env.lines[0].startswith("Computer restarted: 2 panes restart from ")
    assert "~/ccbridge/bin/ccbridge term restore --hold" in env.lines[0]


# --- pane_restore_cli -----------------------------------------------------------------------------------------
def _snapshot(root):
    out = {}
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            body = hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.isfile(p) else None
            out[p] = (st.st_mode, st.st_size, st.st_mtime_ns, body)
    return out


def test_pane_restore_cli_dry_run_writes_nothing(env, capsys):
    rp = repo(env)
    pane(env, rp, 1)
    k, d = pane(env, rp, 2)
    env.alive[str(d)] = True
    before = _snapshot(env.home)
    assert cli.main(["term", "restore", "--dry-run"]) == 0
    assert _snapshot(env.home) == before
    out = capsys.readouterr().out
    assert f"{rp} pane 1: restore (resume)" in out and f"{rp} pane 2" not in out     # running: not listed


def test_pane_restore_cli_hold_go_refused_in_worker(env, monkeypatch):
    monkeypatch.setenv("BEACON_RUN", "1")
    for flag in ("--hold", "--go"):
        assert cli.main(["term", "restore", flag]) == 2
    assert not env.boot.p.exists()


def test_pane_restore_cli_status_keys(env, capsys):
    keys = {"boot_ts", "hold_until", "held", "waiting", "queue", "started", "loop"}
    assert set(termrestore.status()) == keys
    assert set(termrestore.hold("cli")) == keys and set(termrestore.go("cli")) == keys
    assert cli.main(["term", "restore", "--status"]) == 0
    assert set(json.loads(capsys.readouterr().out)) == keys


@pytest.mark.parametrize("clean", [True, False, "unlisted"])
def test_pane_restore_guard_real_bootinfo(env, monkeypatch, clean):
    """The real bootinfo module (its sysctl / ps probes faked): the restore runs on it, and a boot `recover` already
    listed keeps its `clean` (record_boot overwrites it; termrestore records only an unlisted boot)."""
    from ccbridge import bootinfo
    monkeypatch.setattr(termrestore, "bootinfo", None)
    monkeypatch.setattr(bootinfo, "boot_ts", lambda: BOOT)
    monkeypatch.setattr(bootinfo, "loop_guard", lambda cfg: (False, "normal"))
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (True, "plenty"))
    monkeypatch.setattr(bootinfo, "suite_running", lambda: False)
    if clean != "unlisted":
        bootinfo.record_boot(BOOT, clean)
    rp = repo(env)
    pane(env, rp, 1)
    assert run(env) == "done"
    assert [c["pane"] for c in env.calls] == [1]
    boots = [b for b in bootinfo.read()["boots"] if b["boot_ts"] == BOOT]
    assert boots == [{"boot_ts": BOOT, "clean": None if clean == "unlisted" else clean}]
    assert termrestore.status()["queue"][0]["state"] == "started"


# --- pane_restore_wired ---------------------------------------------------------------------------------------
def test_pane_restore_wired_serve_starts_once(env, monkeypatch):
    started = []

    monkeypatch.setattr(graphserver, "_open_socket", lambda handler: (SimpleNamespace(serve_forever=lambda: None, heeds=False), None))
    monkeypatch.setattr(boardsock, "take_start", lambda: {"by": "direct", "why": ""})
    monkeypatch.setattr(termrestart, "start_loop", lambda *a, **k: None)
    monkeypatch.setattr(termnotify, "start_loop", lambda *a, **k: None)
    monkeypatch.setattr(termrestore, "start_once", lambda *a, **k: started.append(1))
    from ccbridge import pause_step, people_alerts, recover, store_door_panes, term_server, term_start
    monkeypatch.setattr(recover, "spawn_boot", lambda *a, **k: started.append("recover"))    # never a real process
    monkeypatch.setattr(term_start, "watch", lambda *a, **k: started.append("term"))
    for m in (pause_step, people_alerts, store_door_panes):
        monkeypatch.setattr(m, "start_loop", lambda *a, **k: None)      # a thread would go on in the tests after this one
    graphserver.serve(str(env.tmp))
    assert started == ["term", "recover"]                     # the board: no pane loop of its own
    del started[:]
    term_server._loops()
    assert started == [1]


def test_pane_restore_wired_switch(env, monkeypatch):
    ran = []
    monkeypatch.setattr(termrestore, "_main", lambda cfg: ran.append(cfg))
    monkeypatch.setattr(termrecord, "start_sampling", lambda: None)      # its thread would outlive this test's home
    assert termrestore.start_once(dict(env.cfg, restore_panes=False)) is None
    assert termrestore.run_once(dict(env.cfg, restore_panes=False)) == "off"
    th = termrestore.start_once(dict(env.cfg, restore_panes=True))
    th.join(60)
    assert len(ran) == 1


def test_pane_restore_termrecord_skips_eureka(env, monkeypatch):
    """G-13: a reboot never restores a Eureka (7 or `e:<owner>`) past the memory guard: not recorded by a start
    (`note`), not by the board start's `seed`, an old record's pane 7 is ignored, and the pass opens none."""
    rp = repo(env)
    k = key_of(rp)
    for pid in (7, "e:app:bob", "e:r1/p2"):
        assert termrecord.note("add", k, rp, pid, "running") == "running"
        assert termrecord.note("drop", k, None, pid, "forgotten") == "forgotten"
    pane(env, rp, 1)                                                     # a Claude pane: recorded
    assert rec_ids() == [f"{k}#1"]
    _, d7 = pane(env, rp, 7, state="running", ended=None, record=False)
    env.alive[str(d7)] = True
    monkeypatch.setattr(termrepos, "known_paths", lambda: {rp})
    assert termrecord.seed() == [] and rec_ids() == [f"{k}#1"]
    raw = json.loads(termrecord.record_path().read_text())               # a record written before this change
    raw[f"{k}#7"] = dict(raw[f"{k}#1"], pane=7)
    termrecord.record_path().write_text(json.dumps(raw))
    assert rec_ids() == [f"{k}#1"]
    env.alive.clear()
    run(env)
    assert [c["pane"] for c in env.calls] == [1] and not any(c.get("eureka") for c in env.calls)


def test_pane_restore_candidate_handoff_then_started_meanwhile(env, monkeypatch):
    rp = repo(env)
    k, d = pane(env, rp, 1)
    env.tokens[1] = 10 ** 6
    monkeypatch.setattr(termctx, "session_id", lambda repo, pane: "sid-1")
    monkeypatch.setattr(termhandoff, "start", lambda d, repo, sid, now=None: {"nonce": "n", "asked": now})
    monkeypatch.setattr(termhandoff, "poll", lambda d, ask, now=None: "done")

    def read(dd, ask):
        env.alive[str(d)] = True                         # Ve's page started the pane while the fork wrote
        return "HANDOFF TEXT"
    monkeypatch.setattr(termhandoff, "read", read)
    run(env)
    assert env.calls == [] and termrestore.status()["queue"] == []           # running now: not listed
    assert "started meanwhile" in termrestore._bi().read()["panes"]["queue"][0]["why"]


def test_pane_restore_cli_without_bootinfo_fails_clean(env, monkeypatch, capsys):
    monkeypatch.setattr(termrestore, "bootinfo", None)
    real = termrestore.importlib.import_module

    def imp(name, *a):
        if name == "ccbridge.bootinfo":
            raise ImportError("No module named 'ccbridge.bootinfo'")
        return real(name, *a)
    monkeypatch.setattr(termrestore.importlib, "import_module", imp)
    assert cli.main(["term", "restore", "--status"]) == 1
    assert "bootinfo unavailable" in capsys.readouterr().err


def test_pane_restore_record_seed_vs_stop(env, monkeypatch):
    rp = repo(env)
    k, d = pane(env, rp, 3, state="running", ended=None, record=False)
    looks = iter([True, False])                          # Ve's Stop ends the host between seed's two looks
    monkeypatch.setattr(termsess, "_lives", lambda host, dd, until=None: next(looks))
    monkeypatch.setattr(termrepos, "known_paths", lambda: {rp})
    monkeypatch.setattr(termsess, "PANES", [3])
    assert termrecord.seed() == [] and rec_ids() == []


# --- one boot read three ways (kern.boottime moved by fractions of a second, 17 Dec 2026) -------------------------
READS = (1797505579.789215, 1797505579.84978, 1797505579.906646)


def test_same_boot_second_board_start_is_no_new_boot(env):
    rp = repo(env)
    pane(env, rp, 1)
    env.boot.loop = (True, "boot loop")                  # crash-loop guard: nothing starts without `go`
    env.boot.bt = READS[0]
    env.clock["max"] = 3
    with pytest.raises(Stop):
        run(env)
    first = len(env.lines)
    assert first >= 1 and env.calls == []
    for bt in READS[1:]:
        env.boot.bt = bt
        with pytest.raises(Stop):
            run(env)
    assert len(env.lines) == first     # no second "Computer restarted"
    assert env.calls == [] and termrestore.status()["boot_ts"] == READS[2]
    assert termrestore.status()["loop"]


def test_same_boot_started_pane_not_started_again_and_real_new_boot_seen(env):
    rp = repo(env)
    pane(env, rp, 1)
    env.boot.bt = READS[0]
    assert run(env) == "done" and len(env.calls) == 1
    env.boot.bt = READS[2]
    assert run(env) == "done" and len(env.calls) == 1    # same boot: nothing again
    env.boot.bt = READS[0] + 20 * 60                      # a real restart minutes later
    pane(env, rp, 1, started=env.boot.bt - 600, ended=env.boot.bt - 15)
    assert run(env) == "done" and len(env.calls) == 2
