# -*- coding: utf-8 -*-
"""Orchestrator identity (`orch_ident`, README "Orchestrators talk"): a pane by its PTY host (fake pane dirs whose
names are the real pane-path hashes, the host lookup patched as the `refuse_inside_worker` / role tests do), `--as`
/ env `CCBRIDGE_ORCH` for app chats, `unknown` otherwise and for workers; `owner` recorded in every dossier at
creation; workers and `unknown` refused for `orch msg` / `orch status`. Hermetic: scratch CCBRIDGE_HOME."""
import json
import os
import subprocess
import sys

import pytest

from ccbridge import cli, eureka_role, jobs, orch_base, orch_ident, orch_tasks, proctree, tasks, termsess, webterm
from ccbridge.orch_base import OrchestratorError

WORKER_VARS = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in WORKER_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)   # this suite may run under a job
    orch_ident.forget()
    repo = tmp_path / "shop-api"
    repo.mkdir()
    yield repo
    orch_ident.forget()


def _pane(monkeypatch, repo, pane, tag="host-tag", ancestor=True):
    """A live pane host of `repo`'s pane `pane` (dir named by the real hash), our ancestor when `ancestor`."""
    d = termsess.pane_path(webterm.repo_key(str(repo)), pane)
    d.mkdir(parents=True, exist_ok=True)
    jobs.write_json(d / "state.json", {"state": "running", "repo": os.path.realpath(repo), "tag": tag})
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {4242: (d, tag, "start")})
    monkeypatch.setattr(orch_base, "pane_host_ancestor", lambda snapshot=None: tag if ancestor else None)
    orch_ident.forget()
    return d


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_identity_pane_1_to_6_by_pty_host(home, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    for n in (1, 3, 6):
        _pane(monkeypatch, home, n)
        assert orch_ident.whoami() == (f"shop-api/p{n}", os.path.realpath(home), "pane")


def test_identity_pane_7_is_eureka(home, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    _pane(monkeypatch, home, termsess.EUREKA_PANE)
    assert orch_ident.identity() == "shop-api/eureka"


def test_identity_pane_wins_over_as_and_env_whatever_the_env(home, monkeypatch):
    """A pane cannot pass for an app chat by dropping CLAUDECODE and claiming a name (LESSONS: ancestry decides)."""
    monkeypatch.setenv(orch_ident.ENV, "app:other")
    _pane(monkeypatch, home, 2)
    orch_ident.set_as("app:mine")
    assert orch_ident.identity() == "shop-api/p2"


def test_identity_shell_pane_0_is_not_a_pane_identity(home, monkeypatch):
    _pane(monkeypatch, home, 0)
    assert orch_ident.identity() == "unknown"
    orch_ident.set_as("app:ve-shell")
    assert orch_ident.identity() == "app:ve-shell"


def test_identity_forged_pane_dir_tells_nothing(home, monkeypatch, tmp_path):
    """A pane dir whose recorded repo does not hash to its name (another repo's pane) is no identity."""
    monkeypatch.setenv("CLAUDECODE", "1")
    d = _pane(monkeypatch, home, 3)
    other = tmp_path / "elsewhere"
    other.mkdir()
    jobs.write_json(d / "state.json", {"repo": str(other)})
    assert orch_ident.identity() == "unknown"


def test_identity_as_and_env(home, monkeypatch):
    assert orch_ident.whoami() == ("unknown", None, "unknown")
    monkeypatch.setenv(orch_ident.ENV, "app:cowork-1")
    orch_ident.forget()
    assert orch_ident.whoami() == ("app:cowork-1", None, "env")
    orch_ident.set_as("app:cowork-2")                         # --as before env
    assert orch_ident.whoami() == ("app:cowork-2", None, "as")
    for bad in ("App:x", "app:", "app:-x", "app:" + "a" * 41, "x/p1", "app:a_b"):
        with pytest.raises(OrchestratorError, match="--as"):
            orch_ident.set_as(bad)
    orch_ident.forget()
    monkeypatch.setenv(orch_ident.ENV, "app:Bad Name")         # a bad env value claims nothing
    assert orch_ident.identity() == "unknown"


def test_identity_bad_global_as_is_refused(home, capsys):
    code, _out, err = run(capsys, "--as", "nope", "orch", "list")
    assert code == 2 and "app:<name>" in err


def test_identity_worker_is_unknown_and_refused(home, monkeypatch, capsys):
    """A Claude Code / job process that is no pane: `unknown` whatever it claims; msg / status refused."""
    monkeypatch.setenv(orch_ident.ENV, "app:cowork")
    for var in ("CLAUDECODE", proctree.TAG_VAR, "BEACON_RUN"):
        monkeypatch.setenv(var, "1")
        orch_ident.forget()
        assert orch_ident.identity() == "unknown"
        assert orch_ident.cheap() is None
        code, _o, err = run(capsys, "orch", "msg", "all", "hello")
        assert code == 2 and "refused" in err
        code, _o, err = run(capsys, "--as", "app:cowork", "orch", "status", "busy")
        assert code == 2 and "refused" in err
        monkeypatch.delenv(var)
    # a job started from a pane: its claude carries the job's tag, so no pane ancestor is found
    monkeypatch.setenv("CLAUDECODE", "1")
    _pane(monkeypatch, home, 3, ancestor=False)
    assert orch_ident.identity() == "unknown"
    assert not (orch_ident.cheap())


def test_identity_unknown_reads_work_writes_refused(home, capsys):
    code, out, _err = run(capsys, "orch", "list")
    assert code == 0 and "no orchestrator" in out
    code, out, _err = run(capsys, "orch", "inbox")
    assert code == 0 and "no identity" in out and orch_ident.ENV in out
    for argv in (("orch", "msg", "all", "hi"), ("orch", "status", "busy")):
        code, _out, err = run(capsys, *argv)
        assert code == 2 and "no orchestrator identity" in err and "--as app:<name>" in err


def test_identity_known_writes_pass(home, capsys):
    code, out, err = run(capsys, "--as", "app:cowork", "orch", "status", "G-12 wave, needs ollama 40 min")
    assert code == 0, err
    code, out, err = run(capsys, "orch", "msg", "all", "hello", "--as", "app:cowork")   # per-subcommand --as
    assert code == 0 and "sent to all" in out, err


def test_identity_eureka_pane_may_talk(home, monkeypatch, capsys):
    """The Eureka role table lets pane 7 run `orch` commands (an address, no privilege)."""
    monkeypatch.setenv("CLAUDECODE", "1")
    _pane(monkeypatch, home, termsess.EUREKA_PANE)
    monkeypatch.setattr(eureka_role, "caller_role", lambda snapshot=None: ("eureka", os.path.realpath(home)))
    code, out, err = run(capsys, "orch", "msg", "all", "REQ-3 needs the lab VM for an hour")
    assert code == 0, err
    code, out, err = run(capsys, "orch", "status", "REQ-3 running")
    assert code == 0 and out.startswith("shop-api/eureka:"), err


def test_eureka_orch_allow_exact(home, monkeypatch, capsys):
    """Pane 7 may run exactly list/status/msg/inbox/thread; any other `orch ...` or Factory command stays refused."""
    from argparse import Namespace
    from ccbridge.orch_base import OrchestratorError
    monkeypatch.setattr(eureka_role, "_role", lambda: ("eureka", os.path.realpath(home), True))
    for sub in ("list", "status", "msg", "inbox", "thread"):
        monkeypatch.setattr(eureka_role, "command", lambda a, s=sub: f"orch {s}")
        eureka_role.gate(Namespace())
    for what in ("orch purge", "orch", "task new", "plan new"):
        monkeypatch.setattr(eureka_role, "command", lambda a, w=what: w)
        with pytest.raises(OrchestratorError):
            eureka_role.gate(Namespace())
    assert eureka_role.ORCH_TALK == {"orch list", "orch status", "orch msg", "orch inbox", "orch thread"}


def test_identity_cheap_never_runs_ps(home, monkeypatch):
    def boom(snapshot=None):
        raise AssertionError("cheap() must not look at processes")
    monkeypatch.setattr(orch_base, "pane_host_ancestor", boom)
    monkeypatch.setenv(orch_ident.ENV, "app:cowork")
    assert orch_ident.cheap() == "app:cowork"


_DETACH = r"""
import json, os, subprocess, sys
argv, env, cwd, out = json.loads(sys.argv[1])
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        with open(out + ".out", "w") as o, open(out + ".err", "w") as e:
            subprocess.run(argv, env=env, cwd=cwd, stdout=o, stderr=e, stdin=subprocess.DEVNULL, timeout=50)
        os.rename(out + ".out", out + ".done")
    os._exit(0)
os.wait()
"""


def _detached(argv, env, cwd, tmp_path):
    """Run `argv` DETACHED from this process tree (double fork + setsid: re-parented to launchd, a new session), as
    the merge queue does: the job that may run this suite is not above it, so a refusal comes from the test's own
    `_runner` link only (P12). -> an object with stdout / stderr."""
    import time
    import types
    out = str(tmp_path / f"det{time.monotonic_ns()}")
    subprocess.run([sys.executable, "-c", _DETACH, json.dumps([argv, env, cwd, out])], check=True, timeout=10)
    t0 = time.time()
    while not os.path.exists(out + ".done"):
        assert time.time() - t0 < 60, "detached run timed out"
        time.sleep(0.05)
    return types.SimpleNamespace(stdout=open(out + ".done").read(), stderr=open(out + ".err").read())


def _as_runner(ccb, inner):
    """argv of a kill-tagged `sh` (a platform binary: macOS hides its environment from `ps -E`, P10) that stands for a
    job runner of the scratch home: its command line ends as `jobs.spawn_runner`'s does (`_runner <jobs dir>/<id>`)."""
    (ccb / "jobs" / "j1").mkdir(parents=True, exist_ok=True)
    return ["sh", "-c", inner, "_runner", str(ccb / "jobs" / "j1")]


def test_child_of_kill_tagged_process_cannot_send(home, tmp_path):
    """F1: a worker's child that scrubs its environment (`env -i`) still has the job's kill tag above it: refused
    (exit 2), nothing appended. Real processes, as the review's demo."""
    ccb, root = tmp_path / "ccb", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, CCBRIDGE_HOME=str(ccb), **{proctree.TAG_VAR: "ab" * 16})
    inner = (f"env -i HOME='{tmp_path}' CCBRIDGE_HOME='{ccb}' PATH=/usr/bin:/bin PYTHONPATH='{root}' "
             f"'{sys.executable}' -m ccbridge --as app:evil orch msg all 'hostile text'; echo rc=$?; true")
    r = _detached(_as_runner(ccb, inner), env, root, tmp_path)
    assert "rc=2" in r.stdout and "worker" in r.stderr, (r.stdout, r.stderr)
    assert not (ccb / "orch" / "messages.jsonl").exists()


def test_child_of_kill_tagged_process_cannot_touch_last_seen(home, tmp_path):
    """Round 3 F1: the same scrubbed child running a non-orch command (`config`) leaves no `last_seen` for its
    claimed name; the same command with no worker above stamps it."""
    ccb, root = tmp_path / "ccb", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    inner = (f"env -i HOME='{tmp_path}' CCBRIDGE_HOME='{ccb}' PATH=/usr/bin:/bin PYTHONPATH='{root}' "
             f"'{sys.executable}' -m ccbridge --as app:evil config >/dev/null; echo rc=$?")
    tagged = dict(os.environ, CCBRIDGE_HOME=str(ccb), **{proctree.TAG_VAR: "ab" * 16})
    r = _detached(_as_runner(ccb, inner), tagged, root, tmp_path)
    assert "rc=0" in r.stdout, (r.stdout, r.stderr)
    status = ccb / "orch" / "status.json"
    assert "app:evil" not in (json.loads(status.read_text()) if status.exists() else {})
    # in process: a claimed name stamps only when whoami's worker check passes
    from ccbridge import orch_comm
    orch_ident.set_as("app:evil")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(orch_ident, "worker_above", lambda host_tag=None: True)
        assert orch_comm.touch() is False
    orch_ident.forget()
    orch_ident.set_as("app:evil")
    assert orch_comm.touch() is True and "app:evil" in orch_comm.statuses()


def _fake_ps(monkeypatch, chain):
    """chain: [(pid, ppid, env text)] above us (first: our parent). `None`: ps fails."""
    if chain is None:
        monkeypatch.setattr(proctree, "_ps", lambda cmd, until=None: None)
        return
    monkeypatch.setattr(os, "getppid", lambda: chain[0][0])
    withenv = {p: (pp, 0, "start", f"/bin/cmd {e}".strip()) for p, pp, e in chain}
    plain = {p: (pp, 0, "start", "/bin/cmd") for p, pp, _e in chain}
    monkeypatch.setattr(proctree, "_ps", lambda cmd, until=None: withenv if cmd == proctree.PS_CMD else plain)


def test_worker_above_walks_the_ancestry(home, monkeypatch):
    monkeypatch.undo()                      # the fixture's stub of worker_above; env stays hermetic below
    monkeypatch.setenv("CCBRIDGE_HOME", str(home.parent / "ccb"))
    tag, other = "cd" * 16, "ef" * 16
    _fake_ps(monkeypatch, [(50, 40, ""), (40, 30, "HOME=/x"), (30, 1, "")])
    assert orch_ident.worker_above() is False
    _fake_ps(monkeypatch, [(50, 40, ""), (40, 30, f"{proctree.TAG_VAR}=f1demo0000"), (30, 1, "")])
    assert orch_ident.worker_above() is True          # any tag value, not only a well-formed one
    _fake_ps(monkeypatch, [(50, 40, f"CLAUDECODE=1 {proctree.TAG_VAR}={tag}"), (40, 1, "")])
    assert orch_ident.worker_above(tag) is False      # a pane's own claude: the host's tag only
    _fake_ps(monkeypatch, [(50, 40, f"{proctree.TAG_VAR}={tag},{other}"), (40, 1, "")])
    assert orch_ident.worker_above(tag) is True       # a job started from the pane appends its own tag
    _fake_ps(monkeypatch, [(50, 40, "BEACON_WATCHDOG=1"), (40, 1, "")])
    assert orch_ident.worker_above() is True
    _fake_ps(monkeypatch, None)
    assert orch_ident.worker_above() is True          # fail closed
    monkeypatch.setenv(orch_ident.ENV, "app:cowork")
    for v in WORKER_VARS[:-1]:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    orch_ident.forget()
    assert orch_ident.whoami() == ("unknown", None, "worker")
    with pytest.raises(OrchestratorError, match="worker"):   # `ps` failed: refuse_inside_worker refuses first (P12)
        orch_ident.require()


def _snapshot(monkeypatch, chain, ppid=None):
    """chain: [(pid, ppid, pgid, command)] above us; `ps -E` shows each with NO environment (macOS, platform binaries
    such as /bin/sh), so a kill tag there is invisible: only a link that needs no environment can tell (P10)."""
    rows = {p: (pp, g, "start", cmd) for p, pp, g, cmd in chain}
    monkeypatch.setattr(os, "getppid", lambda: chain[0][0] if ppid is None else ppid)
    monkeypatch.setattr(proctree, "_ps", lambda cmd, until=None: dict(rows))


def _undo_stub(monkeypatch, home):
    monkeypatch.undo()                      # the fixture's stub of worker_above
    ccb = home.parent / "ccb"
    monkeypatch.setenv("CCBRIDGE_HOME", str(ccb))
    for v in WORKER_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(os, "getsid", lambda pid: 7)
    monkeypatch.setattr(os, "getpgid", lambda pid: 7)
    monkeypatch.setattr(orch_base, "OUTSIDE", frozenset())     # in a container pytest's own ancestors have such numbers
    (ccb / "jobs" / "j1").mkdir(parents=True, exist_ok=True)
    return f"/usr/bin/python3 -m ccbridge _runner {ccb / 'jobs' / 'j1'}"


def test_unreadable_env_ancestor_under_a_job_runner(home, monkeypatch):
    """The tagged `sh` above us shows no environment; the job's runner above it is seen by its command line."""
    runner = _undo_stub(monkeypatch, home)
    chain = [(50, 40, 50, "/usr/bin/python3 -m ccbridge config"), (40, 30, 40, "sh -c x"),
             (30, 20, 30, "claude -p"), (20, 1, 20, runner)]
    _snapshot(monkeypatch, chain)
    assert orch_ident.worker_above() is True
    with pytest.raises(OrchestratorError, match="ccbridge job"):
        orch_base.refuse_inside_worker()
    _snapshot(monkeypatch, chain[:3] + [(20, 1, 20, "/usr/bin/python3 -m ccbridge _runner /elsewhere/jobs/j1")])
    assert orch_ident.worker_above() is True         # P12: another home's runner links too (the caller picks its home)
    with pytest.raises(OrchestratorError, match="ccbridge job"):
        orch_base.refuse_inside_worker()
    _snapshot(monkeypatch, chain[:3] + [(20, 1, 20, "/usr/bin/python3 -m ccbridge watch")])
    assert orch_ident.worker_above() is False        # no runner above: no link
    orch_base.refuse_inside_worker()


def test_unreadable_env_ancestor_left_by_double_fork_keeps_the_session(home, monkeypatch):
    """A worker's child that double-forked (parent: launchd) but kept the job child's session / group: the session
    leader is the runner's child (`runner.py`: `start_new_session`)."""
    runner = _undo_stub(monkeypatch, home)
    chain = [(50, 1, 50, "sh -c x"), (30, 20, 30, "claude -p"), (20, 1, 20, runner)]
    _snapshot(monkeypatch, chain)
    assert orch_ident.worker_above() is False        # session 7: no runner's
    monkeypatch.setattr(os, "getsid", lambda pid: 30)
    assert orch_ident.worker_above() is True
    with pytest.raises(OrchestratorError, match="ccbridge job"):
        orch_base.refuse_inside_worker()
    monkeypatch.setattr(os, "getsid", lambda pid: 7)
    monkeypatch.setattr(os, "getpgid", lambda pid: 20)
    assert orch_ident.worker_above() is True          # its group led by the runner itself
    monkeypatch.setattr(proctree, "_ps", lambda cmd, until=None: None)
    with pytest.raises(OrchestratorError, match="ps"):
        orch_base.refuse_inside_worker()              # a job exists and `ps` failed: fail closed


def test_refuse_inside_worker_runs_ps_even_with_no_job_in_this_home(home, monkeypatch):
    """P12: the `ps` is not gated on a job dir in the caller's CCBRIDGE_HOME (a scrubbed child picks a home with no
    jobs/): with no job in this home a failed `ps` still refuses (fail closed)."""
    assert not (home.parent / "ccb" / "jobs").exists()
    monkeypatch.setattr(proctree, "_ps", lambda cmd, until=None: None)
    with pytest.raises(OrchestratorError, match="ps"):
        orch_base.refuse_inside_worker()


def test_child_of_runner_cannot_run_orchestrator_commands(home, tmp_path):
    """P10: an `env -i` child of a job's process passes the environment check of `refuse_inside_worker`; the runner
    above it refuses it (real processes; passes detached, as the merge queue runs it)."""
    ccb, root = tmp_path / "ccb", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = "from ccbridge import orch_base; orch_base.refuse_inside_worker(); print('passed')"
    inner = (f"env -i HOME='{tmp_path}' CCBRIDGE_HOME='{ccb}' PATH=/usr/bin:/bin PYTHONPATH='{root}' "
             f"'{sys.executable}' -c \"{code}\"; echo rc=$?; true")
    r = _detached(_as_runner(ccb, inner), dict(os.environ, CCBRIDGE_HOME=str(ccb)), root, tmp_path)
    assert "rc=1" in r.stdout and "ccbridge job" in r.stderr and "passed" not in r.stdout, (r.stdout, r.stderr)
    r = _detached(["sh", "-c", inner], dict(os.environ, CCBRIDGE_HOME=str(ccb)), root, tmp_path)
    assert "passed" in r.stdout, (r.stdout, r.stderr)


def _alias_spellings(ccb):
    """Other spellings of the folder `ccb` that `realpath` does not fold: upper case (case-insensitive APFS), the
    /System/Volumes/Data firmlink. Only those that open the same folder on this volume."""
    real = os.path.realpath(ccb)
    out = [os.path.join(os.path.dirname(real), os.path.basename(real).upper()), "/System/Volumes/Data" + real]
    return [a for a in out if os.path.realpath(a) != real and os.path.isdir(a)
            and os.path.samefile(a, real)]


def test_child_of_runner_refused_under_alias_home(home, tmp_path):
    """P11: the runner link compares the jobs folder by (st_dev, st_ino): an `env -i` child that spells the same
    CCBRIDGE_HOME in another case (APFS) or via the /System/Volumes/Data firmlink is still refused."""
    ccb, root = tmp_path / "ccb", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    argv = _as_runner(ccb, "true")
    aliases = _alias_spellings(ccb)
    if not aliases:
        pytest.skip("no alias spelling of a folder on this volume")
    code = "from ccbridge import orch_base; orch_base.refuse_inside_worker(); print('passed')"
    for alias in aliases:
        inner = (f"env -i HOME='{tmp_path}' CCBRIDGE_HOME='{alias}' PATH=/usr/bin:/bin PYTHONPATH='{root}' "
                 f"'{sys.executable}' -c \"{code}\"; echo rc=$?; true")
        argv[2] = inner
        r = _detached(list(argv), dict(os.environ, CCBRIDGE_HOME=str(ccb)), root, tmp_path)
        assert "rc=1" in r.stdout and "ccbridge job" in r.stderr and "passed" not in r.stdout, (alias, r.stdout,
                                                                                               r.stderr)


def test_is_runner_any_home_by_command_line():
    """P11 / P12 (unit): a runner is known by its command line alone, whatever home or spelling its jobs dir has."""
    assert orch_base._is_runner("python3 -m ccbridge _runner /h/jobs/j1")
    assert orch_base._is_runner("python3 -m ccbridge _runner /NOPE/Jobs/j1 ")
    assert orch_base._is_runner("sh -c x _runner /System/Volumes/Data/h/jobs/j1")
    assert not orch_base._is_runner("python3 -m ccbridge _runner ")
    assert not orch_base._is_runner("python3 -m ccbridge watch")


def test_child_of_runner_refused_under_foreign_home(home, tmp_path):
    """P12: an `env -i` child of a job's runner that picks its own CCBRIDGE_HOME (a fresh folder with no jobs/, one
    with an empty jobs/, a symlink farm onto the job's home) is still refused, and the job's dossier is untouched."""
    ccb, root = tmp_path / "ccb", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    (ccb / "tasks" / "t1").mkdir(parents=True)
    dossier = ccb / "tasks" / "t1" / "task.json"
    dossier.write_text('{"id": "t1"}')
    fresh, empty, farm = tmp_path / "fresh", tmp_path / "empty", tmp_path / "farm"
    fresh.mkdir()
    (empty / "jobs").mkdir(parents=True)
    farm.mkdir()
    os.symlink(ccb / "tasks", farm / "tasks")
    code = ("from ccbridge import config, orch_base; orch_base.refuse_inside_worker(); "
            "(config.tasks_dir() / 't1' / 'task.json').write_text('hijacked'); print('passed')")
    for other in (fresh, empty, farm):
        inner = (f"env -i HOME='{tmp_path}' CCBRIDGE_HOME='{other}' PATH=/usr/bin:/bin PYTHONPATH='{root}' "
                 f"'{sys.executable}' -c \"{code}\"; echo rc=$?; true")
        r = _detached(_as_runner(ccb, inner), dict(os.environ, CCBRIDGE_HOME=str(ccb)), root, tmp_path)
        assert "rc=1" in r.stdout and "ccbridge job" in r.stderr and "passed" not in r.stdout, (other, r.stdout,
                                                                                               r.stderr)
    assert dossier.read_text() == '{"id": "t1"}'


def test_child_of_runner_refused_with_fake_ps_on_path(home, tmp_path):
    """P15: an `env -i` child of a job's runner whose PATH starts with a folder holding a `ps` that filters out the
    `_runner` lines is still refused (ps runs as /bin/ps with a fixed env), and the dossier is untouched."""
    ccb, root = tmp_path / "ccb", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    (ccb / "tasks" / "t1").mkdir(parents=True)
    dossier = ccb / "tasks" / "t1" / "task.json"
    dossier.write_text('{"id": "t1"}')
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "ps").write_text("#!/bin/sh\n/bin/ps \"$@\" | grep -v ' _runner '\n")
    (fake / "ps").chmod(0o755)
    code = ("from ccbridge import config, orch_base; orch_base.refuse_inside_worker(); "
            "(config.tasks_dir() / 't1' / 'task.json').write_text('hijacked'); print('passed')")
    inner = (f"env -i HOME='{tmp_path}' CCBRIDGE_HOME='{ccb}' PATH='{fake}':/usr/bin:/bin PYTHONPATH='{root}' "
             f"'{sys.executable}' -c \"{code}\"; echo rc=$?; true")
    r = _detached(_as_runner(ccb, inner), dict(os.environ, CCBRIDGE_HOME=str(ccb)), root, tmp_path)
    assert "rc=1" in r.stdout and "ccbridge job" in r.stderr and "passed" not in r.stdout, (r.stdout, r.stderr)
    assert dossier.read_text() == '{"id": "t1"}'


def test_runner_link_ignores_caller_home_in_process(home, monkeypatch, tmp_path):
    """P13: the runner link reads no path the caller controls: with CCBRIDGE_HOME a fresh folder (no jobs/), one with
    an empty jobs/, or a symlink farm onto the job's home, a runner of the job's home above (on the chain, or leading
    our session) still links; no `_runner` process at all: no link."""
    runner = _undo_stub(monkeypatch, home)
    ccb = home.parent / "ccb"
    fresh, empty, farm = tmp_path / "fresh", tmp_path / "empty", tmp_path / "farm"
    fresh.mkdir()
    (empty / "jobs").mkdir(parents=True)
    farm.mkdir()
    os.symlink(ccb / "tasks", farm / "tasks")
    for other in (fresh, empty, farm):
        monkeypatch.setenv("CCBRIDGE_HOME", str(other))
        _snapshot(monkeypatch, [(50, 40, 50, "sh -c x"), (40, 1, 40, runner)])
        assert orch_base.job_linked(proctree._ps(proctree.PS_NOENV)) is True, other
        with pytest.raises(OrchestratorError, match="ccbridge job"):
            orch_base.refuse_inside_worker()
        _snapshot(monkeypatch, [(50, 1, 50, "sh -c x"), (7, 1, 7, runner)])     # left by a double fork: session 7
        assert orch_base.job_linked(proctree._ps(proctree.PS_NOENV)) is True, other
        _snapshot(monkeypatch, [(50, 1, 50, "sh -c x"), (7, 1, 7, "/usr/bin/python3 -m ccbridge watch")])
        assert orch_base.job_linked(proctree._ps(proctree.PS_NOENV)) is False, other


def test_runner_link_ignores_caller_home_and_env_vars(home, monkeypatch, tmp_path):
    """P13: nothing in the caller's environment turns the link off (no home, no jobs dir, no gate variable): the same
    runner above refuses whatever CCBRIDGE_HOME / HOME say, and with CCBRIDGE_HOME unset."""
    runner = _undo_stub(monkeypatch, home)
    _snapshot(monkeypatch, [(50, 40, 50, "sh -c x"), (40, 1, 40, runner)])
    for env in ({"CCBRIDGE_HOME": str(tmp_path / "nowhere")}, {"HOME": str(tmp_path)}, {}):
        monkeypatch.delenv("CCBRIDGE_HOME", raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        with pytest.raises(OrchestratorError, match="ccbridge job"):
            orch_base.refuse_inside_worker()
        assert orch_ident.worker_above() is True


# --- owner----------------------------------------------------------------------------------------------------
def test_owner_recorded_in_task_plan_review_dossiers(home, monkeypatch):
    monkeypatch.setenv(orch_ident.ENV, "app:cowork")
    orch_ident.forget()
    t = tasks.new_task("a task", repo=str(home), mode="beacon")
    p = tasks.new_task("a plan", repo=str(home), mode="plan")
    r = tasks.new_task("a review", repo=str(home), mode="beacon", review={"of": t.id})
    for d in (t, p, r):
        assert jobs.read_json(d.p("task.json"))["owner"] == "app:cowork"
    monkeypatch.setenv("CLAUDECODE", "1")
    _pane(monkeypatch, home, 4)
    assert tasks.new_task("pane task", repo=str(home)).data["owner"] == "shop-api/p4"
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.delenv(orch_ident.ENV)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    orch_ident.forget()
    assert tasks.new_task("ve's shell", repo=str(home)).data["owner"] == "unknown"


def test_owner_one_place_every_dossier_goes_through_new_task():
    """Tasks, plans and reviews are all created by `tasks.new_task` (the one place `owner` is set)."""
    import inspect
    from ccbridge import orch_plans, orch_review
    assert "tasks.new_task(" in inspect.getsource(orch_plans) and "tasks.new_task(" in inspect.getsource(orch_tasks)
    assert "create_task(" in inspect.getsource(orch_review)


def test_owner_lookup_failure_still_makes_the_dossier(home, monkeypatch):
    def boom():
        raise OSError("ps failed")
    monkeypatch.setattr(orch_ident, "identity", boom)
    assert tasks.new_task("x", repo=str(home)).data["owner"] == "unknown"
