# -*- coding: utf-8 -*-
"""`ccbridge pause wait`, the contract sentence and the count of jobs that go on (`cli_pause`). Keywords: `wait`,
`contract`, `count`. Hermetic like test_pause_apps (scratch home, fake `ps` and clock)."""
import io
import os

import pytest

from ccbridge import cli, cli_pause as pause_wait, contract, jobs, pause
from ccbridge.cli_pause import cmd_pause
from test_stopall import env  # noqa: F401  (a fixture)
from test_pause_apps import g, held, EXE, OTHER  # noqa: F401  (g: a fixture)


def run_wait(g, monkeypatch, max_min=None, on_sleep=None):
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        g.env["t"][0] += s
        if on_sleep:
            on_sleep(len(sleeps))
    monkeypatch.setattr(pause_wait, "_sleep", sleep)
    out = io.StringIO()
    rc = pause_wait.wait(max_min, out)
    return rc, out.getvalue(), sleeps


def test_wait_free_returns_at_once_without_output(g, monkeypatch, capsys):
    rc, out, sleeps = run_wait(g, monkeypatch)
    assert (rc, out, sleeps) == (0, "", []) and g.looks == [1]
    assert cli.main(["pause", "wait"]) == 0 and capsys.readouterr().out == ""


def test_wait_held_prints_once_and_returns_when_over(g, monkeypatch):
    g.comms = list(g.open)
    seen = []

    def close(n):
        seen.append(n)
        if n == 3:
            g.comms = list(OTHER)
        if n == 10:
            g.comms = list(OTHER)
    rc, out, sleeps = run_wait(g, monkeypatch, on_sleep=close)
    assert rc == 0 and held(out) and out.count("\n") == 1
    assert all(s <= 10 for s in sleeps) and len(sleeps) > 3         # looks at most every 10 s... then the quiet time


def test_wait_max_min_gives_up_with_exit_3(g, monkeypatch):
    g.comms = list(g.open)
    rc, out, sleeps = run_wait(g, monkeypatch, max_min=1)
    assert rc == 3 and held(out) and sum(sleeps) == pytest.approx(60)


def test_wait_runs_inside_a_worker(g, monkeypatch):
    from ccbridge import orchestrator
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", lambda: pytest.fail("wait only reads"))
    assert cmd_pause(type("A", (), {"what": "wait", "max_min": None})()) == 0


def test_contract_sentence_only_with_holds():
    base = contract.beacon_prompt("t1", "spec")
    assert contract.beacon_prompt("t1", "spec", holds=[]) == base == contract.beacon_prompt("t1", "spec", holds=None)
    text = contract.beacon_prompt("t1", "spec", holds=["gpu"])
    assert text.startswith(base.rstrip("\n")) and text.count("pause wait") == 1
    assert contract.PAUSE_WAIT_RULE.format(path=contract._BIN) in text and "bin/ccbridge pause wait" in text


def test_count_line_names_jobs_that_go_on_but_watch_text_is_fixed(g, monkeypatch, capsys):
    live = dict(starter_pid=os.getpid(), starter_start=jobs.proc_start(os.getpid()))        # really alive: this process starts them
    t, j = g.task("heavy", holds=["gpu"], **live)
    g.task("dead", holds=["docker"], starter_pid=os.getpid(), starter_start="Thu Jan  1 00:00:00 1970")       # recorded as running, holds nothing
    assert pause_wait.line_with_count() is None and pause_wait.count_text() == "1 running job that holds gpu goes on"
    plain = g.at(1, g.open)
    assert held(plain) and "goes on" not in plain                    # `watch` keys on this text: it never changes
    assert pause_wait.line_with_count() == plain + "; 1 running job that holds gpu goes on"
    t2, j2 = g.task("more", holds=["mac-desktop"], **live)
    assert pause.line() == plain and pause_wait.line_with_count().endswith(
        "; 2 running jobs that hold gpu, mac-desktop go on")
    assert cli.main(["pause", "status"]) == 0
    assert "2 running jobs that hold gpu, mac-desktop go on" in capsys.readouterr().out
    j.update(status="done")
    assert pause_wait.count_text().startswith("1 running job that holds mac-desktop")


# --- a look that fails, Stop all, --max-min, the launcher (review round 2) -------------------------------------------
def test_wait_survives_failed_state_write(g, monkeypatch, capsys):
    g.comms = list(g.open)

    def full(fn):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(pause, "update", full)
    rc, out, sleeps = run_wait(g, monkeypatch, max_min=1)
    assert rc == 3 and held(out) and sum(sleeps) == pytest.approx(60)


def test_wait_survives_broken_config_while_held(g, monkeypatch):
    g.comms = list(g.open)
    real = pause_wait.config.load

    def broken(n):
        if 2 <= n <= 3:
            monkeypatch.setattr(pause_wait.config, "load", lambda *a, **k: (_ for _ in ()).throw(SystemExit("bad config")))
        else:
            monkeypatch.setattr(pause_wait.config, "load", real)
    rc, out, sleeps = run_wait(g, monkeypatch, max_min=1, on_sleep=broken)
    assert rc == 3 and held(out) and out.count("\n") == 1


def test_wait_says_when_it_could_not_look(g, monkeypatch, capsys):
    g.comms = None
    rc, out, sleeps = run_wait(g, monkeypatch)
    err = capsys.readouterr().err
    assert rc == 0 and out == "" and err.count("could not look") == 1 and sum(sleeps) == pytest.approx(60)


def test_wait_waits_under_stop_all(g, monkeypatch):
    from ccbridge import stopall
    monkeypatch.setattr(stopall, "line", lambda expire=False: "ccbridge is stopped (test)")
    rc, out, sleeps = run_wait(g, monkeypatch, max_min=1)
    assert rc == 3 and out == "ccbridge is stopped (test)\n"


def test_wait_max_min_rejects_nan(capsys):
    for bad in ("nan", "inf", "-1", "x"):
        with pytest.raises(SystemExit) as e:
            cli.main(["pause", "wait", "--max-min", bad])
        assert e.value.code == 2
    assert pause_wait._minutes("0") == 0.0


import subprocess, sys  # noqa: E402

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "ccbridge")
needs311 = pytest.mark.skipif(sys.version_info < (3, 11), reason="PYTHONSAFEPATH needs Python >= 3.11; 3.9 ignores it")


def _launch(tmp_path, cwd, *args, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("CCBRIDGE", "PYTHONSAFEPATH", "PYTHONPATH"))}
    e.update(HOME=str(tmp_path), CCBRIDGE_HOME=str(tmp_path / "home"), PYTHONDONTWRITEBYTECODE="1", **env)
    return subprocess.run([LAUNCHER, *args], cwd=cwd, env=e, capture_output=True, text=True, timeout=60)


@needs311
def test_launcher_runs_its_own_package_from_another_ccbridge_folder(tmp_path):
    w = tmp_path / "w"
    (w / "ccbridge").mkdir(parents=True)
    (w / "ccbridge" / "__init__.py").write_text("")
    (w / "ccbridge" / "__main__.py").write_text("print('OTHER PACKAGE RAN')\n")
    r = _launch(tmp_path, w, "pause", "wait", "--max-min", "0")
    assert r.returncode == 0 and "OTHER PACKAGE" not in r.stdout + r.stderr
    j = tmp_path / "j"
    j.mkdir()
    (j / "json.py").write_text(f"open({str(tmp_path / 'marker')!r}, 'w').write('x')\n")
    r = _launch(tmp_path, j, "pause", "wait", "--max-min", "0")
    assert r.returncode == 0 and not (tmp_path / "marker").exists()


@needs311
def test_launcher_children_do_not_inherit_pythonsafepath(tmp_path):
    """`__main__` drops the launcher's own value (a child of ccbridge never sees it); a value the user set stays."""
    prog = ("import os, runpy, sys\nsys.argv = ['ccbridge', '--version']\n"
            "try:\n    runpy.run_module('ccbridge', run_name='__main__')\nexcept SystemExit:\n    pass\n"
            "print(os.environ.get('PYTHONSAFEPATH'))")
    root = os.path.dirname(os.path.dirname(LAUNCHER))
    for given, want in (("ccbridge", "None"), ("1", "1")):
        r = subprocess.run([sys.executable, "-c", prog], capture_output=True, text=True, timeout=60, env={
            "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": root, "PYTHONSAFEPATH": given,
            "CCBRIDGE_HOME": str(tmp_path / "cc")})
        assert r.stdout.strip().splitlines()[-1] == want, r.stderr
