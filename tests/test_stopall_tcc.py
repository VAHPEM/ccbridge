# -*- coding: utf-8 -*-
"""Stop all / Restart all when macOS refuses Automation to utmctl (OSStatus -1743; `utmctl list` exits 0 on it) and
the restart preview's merge runner label (plan stopall-1211 T4, items 5 and 6). Keyword `stopall_vm_tcc`.
Hermetic: scratch CCBRIDGE_HOME, a fake utmctl script, faked job / pane / merge looks; no real pane, job or VM."""
import json
import os
import shlex
import stat
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from test_stopall import env  # noqa: E402,F401 - `env` is a fixture

from ccbridge import cli, mergeq, stopall, stopall_parts as sp, stopall_vms  # noqa: E402

# what utmctl printed on Ve's Mac (13:12, 11 Dec) from a process macOS denies Apple Events to; it exits 0
REFUSED = ("Error from event: The operation couldn't be completed. (OSStatus error -1743.)\\n"
           "Error: The operation couldn't be completed. (OSStatus error -1743.)\\n"
           "Note: utmctl does not work from SSH sessions or before logging in.\\n")


def _utm(tmp, out_for):
    """A fake utmctl: per subcommand, what it prints on stderr; exit 0 always (as the real one on -1743)."""
    log = tmp / "utm.log"
    exe = tmp / "utmctl"
    cases = "".join(f"{k}) printf {shlex.quote(v)} >&2;;\n" for k, v in out_for.items())
    exe.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\ncase \"$1\" in\n{cases}esac\nexit 0\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe), log


def _refusing(env, monkeypatch, jobs=()):
    exe, log = _utm(env["tmp"], {"list": REFUSED, "status": REFUSED, "start": REFUSED, "stop": REFUSED})
    monkeypatch.setattr(stopall_vms, "utmctl", lambda cfg: exe)
    stopped = []
    monkeypatch.setattr(sp, "live_jobs", lambda: [dict(j) for j in jobs if j not in stopped])
    monkeypatch.setattr(sp, "stop_job", lambda x: stopped.append(x) or x)
    for k in ("live_panes", "live_merge"):
        monkeypatch.setattr(sp, k, lambda: [])
    return log, stopped


def _says_automation(text):
    return ("-1743" in text and "Automation" in text and "System Settings" in text and "UTM window" in text)


def test_stopall_vm_tcc_list_is_automation_not_failure(env, monkeypatch):
    log, _ = _refusing(env, monkeypatch)
    found, errors = sp.find({})
    assert found["vms"] == [] and errors == [sp.AUTOMATION] and _says_automation(errors[0])
    assert "list" in log.read_text()


def test_stopall_vm_tcc_stop_all_dry_run_exits_0(env, monkeypatch, capsys):
    _refusing(env, monkeypatch, jobs=[{"job": "j1", "task": "t1"}])
    res = stopall.stop_all("cli", dry_run=True)
    assert res["errors"] == [] and res["warnings"] == [sp.AUTOMATION]
    assert res["stopped"]["jobs"] == [{"job": "j1", "task": "t1"}]
    assert cli.main(["stop-all", "--yes", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would stop job: job j1, task t1" in out
    warn = [ln for ln in out.splitlines() if ln.startswith("warning: ")]
    assert len(warn) == 1 and _says_automation(warn[0]) and "error" not in out
    assert not stopall.stopped()


def test_stopall_vm_tcc_real_stop_stops_the_rest(env, monkeypatch, capsys):
    _, stopped = _refusing(env, monkeypatch, jobs=[{"job": "j1", "task": "t1"}])
    assert cli.main(["stop-all", "--yes"]) == 0
    out = capsys.readouterr().out
    assert stopped == [{"job": "j1", "task": "t1"}] and stopall.stopped()
    assert "stopped job: job j1, task t1" in out and _says_automation(out) and "error:" not in out
    d = json.loads((Path(os.environ["CCBRIDGE_HOME"]) / "stopall.json").read_text())
    assert d["errors"] == [] and d["stopped"]["vms"] == []
    assert any("Automation" in x for x in env["logs"])


def test_stopall_vm_tcc_stop_vm_refused_is_a_warning(env, monkeypatch):
    """The list worked but the stop is refused: still the one warning, never a failure."""
    exe, _ = _utm(env["tmp"], {"stop": REFUSED, "status": REFUSED})
    monkeypatch.setattr(stopall_vms, "utmctl", lambda cfg: exe)
    monkeypatch.setattr(sp, "live_vms", lambda cfg: ["kali"])
    for k in ("live_jobs", "live_panes", "live_merge"):
        monkeypatch.setattr(sp, k, lambda: [])
    got, errors = sp.stop_everything({})
    assert got["vms"] == [] and errors == [sp.AUTOMATION]


def test_stopall_vm_tcc_restart_skips_vm_keeps_it(env, monkeypatch, capsys):
    """Restart all: the VM it cannot start is a skipped line naming the permission, kept for the next Restart all;
    the exit is 0 and the lock is cleared."""
    _refusing(env, monkeypatch)
    for k in ("merge_plan", "waiting"):
        monkeypatch.setattr(sp, k, lambda d: [])
    monkeypatch.setattr(sp, "lost_jobs", lambda: [])
    stopall._update(lambda d: d.update(state="stopped", by="cli") or d["stopped"].update(vms=["kali"]))
    assert cli.main(["restart-all"]) == 0
    out = capsys.readouterr().out
    assert "skipped VM kali: " in out and _says_automation(out) and "error:" not in out
    assert not stopall.stopped() and stopall.read()["stopped"]["vms"] == ["kali"]


def test_stopall_vm_tcc_restart_preview_names_merge_runner(env, monkeypatch, capsys):
    """`restart-all --dry-run` printed `would start merge batch: ` with nothing after it (13:12, 11 Dec): a runner
    Restart all would start has no batch yet. It names the queue, its repo and how many wait."""
    st = {"repo": "/r", "queue": [{"task": "t1"}, {"task": "t2"}], "running": None}
    monkeypatch.setattr(mergeq, "names", lambda: ["ccbridge"])
    monkeypatch.setattr(mergeq, "read", lambda n: st)
    monkeypatch.setattr(sp, "waiting", lambda d: [])
    monkeypatch.setattr(sp, "lost_jobs", lambda: [])
    res = stopall.restart_all("board", dry_run=True)
    assert res["started"]["merge"] == [{"repo": "/r", "batch": None, "queue": "ccbridge", "queued": 2}]
    assert cli.main(["restart-all", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would start the merge runner of queue ccbridge: /r, 2 queued" in out
    assert not any(ln.rstrip().endswith(":") for ln in out.splitlines())
    assert sp.label("merge", sp.merge_plan(stopall.read())[0]) == "the merge runner of queue ccbridge (2 queued)"


def test_stopall_vm_tcc_vm_name_not_automation(env, monkeypatch):
    """A VM whose name holds the -1743 words (stdout) is a VM, not a refusal: only utmctl's stderr is read for it."""
    name = "tcc OSStatus error -1743 repro (does not work from SSH sessions)"
    log, exe = env["tmp"] / "utm2.log", env["tmp"] / "utmctl2"
    exe.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\ncase \"$1\" in\n"
                   "list) echo 'UUID Status Name'; echo '1111 started kali';"
                   f" echo '2222 started {name}';;\n"
                   f"stop) echo 'stopping {name}';;\nstatus) echo stopped;;\n"
                   f"start) echo 'started {name}';;\nesac\nexit 0\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(stopall_vms, "utmctl", lambda cfg: str(exe))
    assert stopall_vms.live_vms({}) == ["kali", name]
    assert stopall_vms.stop_vm(name, {}) == name
    monkeypatch.setattr(stopall_vms, "_status", lambda cfg, n: "stopped")
    assert stopall_vms.start_vm(name, {}, "t", "now")[0] == "started"
    assert f"stop {name} --request" in log.read_text()
