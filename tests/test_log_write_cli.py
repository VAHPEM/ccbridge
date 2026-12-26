# -*- coding: utf-8 -*-
"""`ccbridge log` (stream "Claude" of the board's Log tab, logs.py): the line, `by` decided by ccbridge (a job's tag,
a pane host ancestor, else shell), a worker may log but is still refused other orchestrator commands, limits (message
cut, rate per writer, day cap with one "log full" line), cleanup of old day files, two writers never interleave."""
import argparse
import datetime
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ccbridge import cli, eureka_role, jobs, logs, orch_base, webterm

ROOT = Path(__file__).resolve().parent.parent
CFG = {"log_max_per_min": 60, "log_max_day_bytes": 5_000_000, "log_keep_days": 14}


@pytest.fixture(autouse=True)
def every_kind(monkeypatch):
    """Day files from before store.py's step 3 hold lines of every kind: `write` makes such files here."""
    monkeypatch.setattr(logs, "READ", logs.KINDS + (None,))


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    return h


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                    "--allow-empty", "-m", "x"], check=True)
    return Path(os.path.realpath(r))


def lines(home, repo):
    d = home / "logs" / logs.repo_key(str(repo))
    out = []
    for f in sorted(d.glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return out


# the suite itself may run under a job (a verify, a worker): its ancestors' real tags would make every writer a
# "worker", so the CLI runs with no ps (logs.writer then reads only its own environment, still checked against jobs)
NO_PS = ("import sys; from ccbridge import proctree, cli; proctree.ps_table = lambda: None; "
         "sys.exit(cli.main(sys.argv[1:]))")


def run_cli(args, home, cwd, extra=None):
    env = {k: v for k, v in os.environ.items() if k not in ("CCBRIDGE_KILL_TAG", "CLAUDECODE", "BEACON_RUN")}
    env.update(CCBRIDGE_HOME=str(home), PYTHONPATH=str(ROOT), **(extra or {}))
    return subprocess.run([sys.executable, "-c", NO_PS, *args], cwd=str(cwd), env=env, capture_output=True,
                          text=True, timeout=60)


def fake_job(home, jid, tag, task="t9-demo"):
    d = home / "jobs" / jid
    d.mkdir(parents=True)
    jobs.write_json(d / "meta.json", {"kill_tag": tag, "task": task, "status": "running"})


def test_log_write_cli_line_modes_and_shell_by(home, repo):
    sub = repo / "sub"
    sub.mkdir()
    r = run_cli(["log", "--kind", "milestone", "--level", "warn", "--source", "bench", "measured", "3.2 s"], home, sub)
    assert r.returncode == 0, r.stderr
    [ln] = lines(home, repo)
    assert set(ln) == {"at", "repo", "level", "source", "msg", "by", "kind"} and ln["kind"] == "milestone"
    assert (ln["repo"], ln["level"], ln["source"], ln["msg"], ln["by"]) == (str(repo), "warn", "bench",
                                                                         "measured 3.2 s", "shell")
    datetime.datetime.fromisoformat(ln["at"])
    d = home / "logs" / logs.repo_key(str(repo))
    assert stat.S_IMODE(os.stat(home / "logs").st_mode) == 0o700 and stat.S_IMODE(os.stat(d).st_mode) == 0o700
    for f in d.iterdir():
        if f.name != ".lock":
            assert stat.S_IMODE(os.stat(f).st_mode) == 0o600, f
    assert json.loads((d / "repo.json").read_text())["repo"] == str(repo)
    assert logs.repo_key(str(repo)) == webterm.repo_key(str(repo))


def test_log_write_cli_worktree_maps_to_main_repo(home, repo, tmp_path):
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt)], check=True)
    assert logs.resolve_repo(str(wt)) == str(repo)
    assert run_cli(["log", "--kind", "milestone", "from worktree"], home, wt).returncode == 0
    assert lines(home, repo)[0]["msg"] == "from worktree"


def test_log_write_cli_cwd_outside_git_refuses(home, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    r = run_cli(["log", "--kind", "milestone", "x"], home, plain)
    assert r.returncode == 2 and "--repo" in r.stderr
    assert run_cli(["log", "--kind", "milestone", "--repo", str(plain), "x"], home, tmp_path).returncode == 0   # explicit folder: as is


def test_log_write_cli_worker_logs_but_stays_refused(home, repo):
    tag = "ab" * 16
    fake_job(home, "j-0001", tag)
    worker = {"CCBRIDGE_KILL_TAG": tag, "CLAUDECODE": "1"}
    r = run_cli(["log", "--kind", "milestone", "decided X because Y"], home, repo, worker)
    assert r.returncode == 0, r.stderr
    assert lines(home, repo)[-1]["by"] == "t9-demo/j-0001"
    for cmd in (["cleanup"], ["tick"], ["graph"]):
        r = run_cli(cmd, home, repo, worker)
        assert r.returncode == 2 and "refused" in r.stderr, (cmd, r.stderr)
    r = run_cli(["log", "--kind", "milestone", "x"], home, repo, {"CCBRIDGE_KILL_TAG": "cd" * 16, "BEACON_RUN": "r"})   # unknown tag
    assert r.returncode == 0 and lines(home, repo)[-1]["by"] == "worker"


def test_log_write_cli_caller_cannot_set_by(home, repo):
    r = run_cli(["log", "--by", "pane 1", "x"], home, repo)
    assert r.returncode == 2
    r = run_cli(["log", "--kind", "milestone", "x"], home, repo, {"CCBRIDGE_TERM_PANE": "repo:1", "CCBRIDGE_TERM_HOST_TAG": "ef" * 16})
    assert r.returncode == 0 and lines(home, repo)[-1]["by"] == "shell"


def test_log_write_cli_by_from_ancestry(home, monkeypatch, tmp_path):
    me = os.getpid()
    real, forged = "11" * 16, "22" * 16
    fake_job(home, "j-real", real, task="t1")
    fake_job(home, "j-other", forged, task="t2")
    # top-down: launchd(1) -> 50 (job's claude, real tag) -> me (forged tag on myself): the ancestor wins
    table = {50: (1, 50, "S50", (real,), "claude"), me: (50, me, "Sme", (forged, real), "python")}
    assert logs.writer(lambda: table) == "t1/j-real"
    pane_dir = tmp_path / "pane"
    pane_dir.mkdir()
    jobs.write_json(pane_dir / "started.json", {"pane": 3})
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {40: (pane_dir, "33" * 16, "S40")})
    table = {40: (1, 40, "S40", (), "python"), me: (40, me, "Sme", ("33" * 16,), "python")}
    assert logs.writer(lambda: table) == "pane 3"
    table[40] = (1, 40, "OTHER-START", (), "python")          # a reused pid: not the pane's host
    assert logs.writer(lambda: table) == "worker"
    (pane_dir / "started.json").unlink()                      # a shell pane writes no started.json
    table[40] = (1, 40, "S40", (), "python")
    assert logs.writer(lambda: table) == "pane 0"


def test_log_write_cli_message_cut(home, repo):
    msg = logs.cut_message("é" * 3000)             # write() refuses over 200 characters: the byte cut is a backstop
    assert msg.endswith("more bytes)") and "cut, 1904 more bytes" in msg
    assert len(msg.split(" …(cut")[0].encode()) == logs.MAX_MSG


def test_log_write_cli_rate_per_writer(home, repo):
    cfg = dict(CFG, log_max_per_min=3)
    for i in range(3):
        logs.write(f"a{i}", repo=str(repo), cfg=cfg, by="A", now=1000.0 + i)
    with pytest.raises(logs.LogError, match="log_max_per_min"):
        logs.write("a3", repo=str(repo), cfg=cfg, by="A", now=1003.0)
    logs.write("b0", repo=str(repo), cfg=cfg, by="B", now=1003.0)        # another writer is not held
    logs.write("a4", repo=str(repo), cfg=cfg, by="A", now=1061.0)        # a minute later
    assert [x["msg"] for x in lines(home, repo)] == ["a0", "a1", "a2", "b0", "a4"]


def test_log_write_cli_day_cap_one_full_line(home, repo):
    cfg = dict(CFG, log_max_day_bytes=600)
    n = 0
    with pytest.raises(logs.LogError, match="full"):
        while n < 50:
            logs.write("x" * 100, repo=str(repo), cfg=cfg, by=f"w{n}")
            n += 1
    for i in range(3):
        with pytest.raises(logs.LogError, match="full"):
            logs.write("more", repo=str(repo), cfg=cfg, by=f"z{i}")
    got = lines(home, repo)
    assert len(got) == n + 1 and got[-1]["source"] == "ccbridge" and "log full" in got[-1]["msg"]
    assert sum("log full" in x["msg"] for x in got) == 1


def test_log_write_cli_validation(home, repo):
    for kw in ({"level": "debug"}, {"source": "../x"}, {"source": ""}, {"source": "a" * 65}):
        with pytest.raises(logs.LogError):
            logs.write("m", repo=str(repo), cfg=CFG, by="shell", **kw)
    with pytest.raises(logs.LogError):
        logs.write("   ", repo=str(repo), cfg=CFG, by="shell")
    with pytest.raises(logs.LogError, match="log_keep_days"):
        logs.limits(dict(CFG, log_keep_days=0))
    assert not (home / "logs").exists() or not list((home / "logs").glob("*/*.jsonl"))


def test_log_write_cli_cleanup_old_days(home, repo, tmp_path, monkeypatch, capsys):
    import plugin_checkouts
    from ccbridge.macos import windows
    mast_guard = plugin_checkouts.mast("mast_guard")
    monkeypatch.setattr(windows, "cleanup", lambda dry_run=False: {})      # no Terminal window helper in a test
    monkeypatch.setattr(windows, "report_lines", lambda rep, dry: [])
    monkeypatch.setattr(mast_guard, "ended_bare", lambda: [])
    logs.write("today", repo=str(repo), cfg=CFG, by="shell")
    d = home / "logs" / logs.repo_key(str(repo))
    today = datetime.date.today()
    old = d / f"{(today - datetime.timedelta(days=15)).isoformat()}.jsonl"
    keep = d / f"{(today - datetime.timedelta(days=14)).isoformat()}.jsonl"
    old.write_text("{}\n")
    keep.write_text("{}\n")
    gone_repo = home / "logs" / ("0" * 12)
    gone_repo.mkdir()
    (gone_repo / "2001-01-01.jsonl").write_text("{}\n")
    (gone_repo / "repo.json").write_text("{}")
    outside = tmp_path / "outside.jsonl"
    outside.write_text("keep")
    (home / "logs" / ("1" * 12)).symlink_to(tmp_path)          # a symlinked folder is never followed
    assert len(logs.cleanup(dry_run=True, cfg=CFG)) == 2 and old.exists()
    assert cli.main(["cleanup"]) == 0
    assert "removed log" in capsys.readouterr().out
    assert not old.exists() and keep.exists() and not gone_repo.exists() and outside.exists()
    assert (d / f"{today.isoformat()}.jsonl").exists()


def test_log_write_cli_two_writers_never_interleave(home, repo):
    (home / "config.json").write_text(json.dumps({"log_max_per_min": 1000}))
    code = ("import sys; from ccbridge import logs\n"
            "for i in range(60): logs.write(sys.argv[1] * (100 + i), repo=sys.argv[2], by=sys.argv[1], kind='milestone')")
    env = dict(os.environ, CCBRIDGE_HOME=str(home), PYTHONPATH=str(ROOT))
    ps = [subprocess.Popen([sys.executable, "-c", code, w, str(repo)], env=env) for w in ("A", "B", "C")]
    assert all(p.wait(timeout=120) == 0 for p in ps)
    got = lines(home, repo)
    assert len(got) == 180 and all(set(x["msg"]) == {x["by"]} for x in got)


def test_log_write_cli_eureka_pane_may_log(monkeypatch):
    monkeypatch.setattr(eureka_role, "_role", lambda: ("eureka", "/r", True))
    eureka_role.gate(argparse.Namespace(command="log"))
    with pytest.raises(cli.OrchestratorError):
        eureka_role.gate(argparse.Namespace(command="cleanup"))


def test_log_msg_limit_200_chars_accepted(home, repo):
    assert logs.MSG_CHARS == 200
    logs.write("x" * 200, repo=str(repo), cfg=CFG, by="shell")
    assert lines(home, repo)[0]["msg"] == "x" * 200


def test_log_msg_limit_201_refused_nothing_written(home, repo, capsys):
    with pytest.raises(logs.LogError):
        logs.write("x" * 201, repo=str(repo), cfg=CFG, by="shell")
    assert not list((home / "logs").rglob("*.jsonl"))
    with pytest.raises(cli.UsageError):
        cli.cmd_log(argparse.Namespace(message=["x" * 100, "y" * 101], repo=str(repo), level="info", kind="milestone", done=None,
                                       source="claude", verbose=False))
    assert not list((home / "logs").rglob("*.jsonl"))


def test_log_msg_limit_vietnamese_200_chars_accepted(home, repo):
    msg = "ạ" * 100 + "Việt " * 20                       # 200 characters, far more bytes
    assert len(msg) == 200 and len(msg.encode()) > 300 and logs.MSG_CHARS == 200
    logs.write(msg, repo=str(repo), cfg=CFG, by="shell")
    assert lines(home, repo)[0]["msg"] == msg


def test_log_msg_limit_refusal_names_limit(home, repo):
    with pytest.raises(logs.LogError) as e:
        logs.write("ạ" * 250, repo=str(repo), cfg=CFG, by="shell")
    t = str(e.value)
    assert "250" in t and "200" in t and "task note" in t and "one sentence" in t
