# -*- coding: utf-8 -*-
"""`orch list [--json]` / `orch status` (`orch_aware`, `orch_comm`, README "Orchestrators talk"): who is active (a
pane by its live host, an app chat by `last_seen` within 30 min), seen in 24 h or owning an open dossier, with its
plans, tasks (state), running jobs, holds held and waited for, queued tasks, merge-queue entries, status line and its
age; `last_seen` stamped by every command at most once a minute. Live jobs / holders are stand-ins (no runner).
Hermetic: scratch CCBRIDGE_HOME."""
import json
import os
import time

import pytest

from ccbridge import cli, config, jobs, orch_aware, orch_base, orch_comm, orch_ident, proctree, resources, tasks


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)   # this suite may run under a job
    orch_ident.forget()
    yield tmp_path
    orch_ident.forget()


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def put_statuses(doc):
    jobs.write_json(config.orch_dir() / "status.json", doc)


def args_touch(monkeypatch, argv):
    """Run cli.main on `argv` with a no-op handler: did it stamp last_seen?"""
    from ccbridge import cli_parser
    real = cli_parser.build_parser

    def build():
        ap = real()
        ns = ap.parse_args(argv)
        ap.parse_args = lambda a=None: ns.__setattr__("fn", lambda _a: 0) or ns
        return ap
    monkeypatch.setattr(cli, "build_parser", build)
    cli.main(argv)
    monkeypatch.setattr(cli, "build_parser", real)
    return "app:late" in orch_comm.statuses()


class Job:
    def __init__(self, jid, task):
        self.id, self.meta = jid, {"task": task, "status": "running"}


def test_status_set_clear(home, capsys):
    code, out, err = run(capsys, "--as", "app:cowork", "orch", "status", "G-12 latency wave, needs ollama about 40 min")
    assert code == 0, err
    rec = orch_comm.statuses()["app:cowork"]
    assert rec["text"] == "G-12 latency wave, needs ollama about 40 min" and rec["ts"] and rec["last_seen"]
    assert "repo" in rec
    code, out, _ = run(capsys, "--as", "app:cowork", "orch", "status", "--clear")
    assert code == 0 and "cleared" in out and orch_comm.statuses()["app:cowork"]["text"] is None
    assert run(capsys, "--as", "app:cowork", "orch", "status")[0] == 2               # text or --clear
    assert run(capsys, "--as", "app:cowork", "orch", "status", "x", "--clear")[0] == 2


def test_last_seen_every_command_at_most_once_a_minute(home, capsys, monkeypatch):
    p = config.orch_dir() / "status.json"
    assert run(capsys, "--as", "app:cowork", "task", "list")[0] == 0              # any command
    first = orch_comm.statuses()["app:cowork"]["last_seen"]
    m1 = os.stat(p).st_mtime_ns
    writes = []
    real = jobs.write_json
    monkeypatch.setattr(jobs, "write_json", lambda path, obj: writes.append(str(path)) or real(path, obj))
    assert run(capsys, "--as", "app:cowork", "task", "list")[0] == 0
    assert not [w for w in writes if w.endswith("status.json")] and os.stat(p).st_mtime_ns == m1
    monkeypatch.setattr(orch_comm.time, "time", lambda: first + 61)
    assert orch_comm.touch("app:cowork") is True
    assert orch_comm.statuses()["app:cowork"]["last_seen"] == first + 61
    # the hidden runner / window commands never stamp (a job's end is no sign of life)
    assert not args_touch(monkeypatch, ["--as", "app:late", "_runner", "/nonexistent"])
    assert args_touch(monkeypatch, ["--as", "app:late", "task", "list"])            # the helper does see a stamp
    # unknown / a worker: no stamp
    monkeypatch.setenv("CLAUDECODE", "1")
    orch_ident.forget()
    assert orch_comm.touch() is False


def test_list_blocks(home, capsys, monkeypatch):
    repo = home / "shop"
    repo.mkdir()
    now = time.time()
    orch_ident.set_as("app:alpha")
    plan = tasks.new_task("the plan", repo=str(repo), mode="plan")
    run_t = tasks.new_task("running task", repo=str(repo))
    q_t = tasks.new_task("queued task", repo=str(repo), holds=["ollama"])
    q_t.update(status="queued", queued_ts=now)
    m_t = tasks.new_task("merging task", repo=str(repo))
    done = tasks.new_task("old task", repo=str(repo))
    done.update(status="done")
    orch_ident.set_as("app:beta")
    other = tasks.new_task("beta's task", repo=str(repo))
    orch_ident.forget()
    # beta's job holds ollama; alpha's queued task waits for it
    monkeypatch.setattr(jobs, "active_jobs", lambda: [Job("j-run", run_t.id), Job("j-beta", other.id)])
    monkeypatch.setattr(resources, "holders", lambda: {"ollama": [(Job("j-beta", other.id), other.id)],
                                                       "lab-vm": [(Job("j-run", run_t.id), run_t.id)]})
    qd = config.home() / "mergeq" / "shop"
    qd.mkdir(parents=True)
    jobs.write_json(qd / "state.json", {"repo": str(repo), "queue": [{"task": m_t.id}], "running": None})
    config.orch_dir().mkdir(parents=True, exist_ok=True)
    put_statuses({
        "app:alpha": {"text": "G-12 wave, needs ollama about 40 min", "ts": "2026-12-10T09:00:00+07:00",
                      "last_seen": now - 120, "repo": None},
        "app:gone": {"text": "old", "ts": "x", "last_seen": now - 25 * 3600, "repo": None},
        "app:idle": {"text": None, "ts": "x", "last_seen": now - 3600, "repo": None},
        "shop/p2": {"text": "pane work", "ts": "x", "last_seen": now - 60, "repo": str(repo)},
        "web/p1": {"text": None, "ts": "x", "last_seen": now - 60, "repo": "/x/web"},
    })
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {"shop/p2": str(repo)})
    entries = {e["identity"]: e for e in orch_aware.gather(now)}
    assert set(entries) == {"app:alpha", "app:beta", "app:idle", "shop/p2", "web/p1"}   # app:gone: > 24 h, no task
    a = entries["app:alpha"]
    assert a["alive"] is True and a["status"].startswith("G-12")
    assert [p["id"] for p in a["plans"]] == [plan.id] and a["plans"][0]["state"] == "plan"
    assert {t["id"]: t["state"] for t in a["tasks"]} == {run_t.id: "new", q_t.id: "queued", m_t.id: "new"}
    assert a["jobs"] == [{"id": "j-run", "task": run_t.id}]
    assert a["holds"] == ["lab-vm"] and a["waits_for"] == ["ollama"] and a["queued"] == [q_t.id]
    assert a["merge"] == [{"task": m_t.id, "state": "queued in shop"}]
    assert entries["app:beta"]["alive"] is False and entries["app:beta"]["holds"] == ["ollama"]   # never seen
    assert entries["app:idle"]["alive"] is False                                   # seen 1 h ago: > 30 min
    assert entries["shop/p2"]["alive"] is True and entries["web/p1"]["alive"] is False   # pane: by its live host
    text = orch_aware.text(list(entries.values()), me="app:alpha", now=now)
    assert "app:alpha (you): repo shop, alive, seen 2m ago" in text
    assert "status: G-12 wave" in text and f"{q_t.id} queued" in text and "waits for: ollama" in text
    assert f"{m_t.id} queued in shop" in text and "j-run" in text
    code, out, _ = run(capsys, "--as", "app:alpha", "orch", "list", "--json")
    got = {e["identity"]: e for e in json.loads(out)}
    assert code == 0 and got["app:alpha"]["queued"] == [q_t.id]
    code, out, _ = run(capsys, "--as", "app:alpha", "orch", "list")
    assert code == 0 and "app:alpha (you)" in out and "beta's" not in out


def test_list_running_merge_batch(home, monkeypatch):
    orch_ident.set_as("app:alpha")
    t = tasks.new_task("t", repo=str(home))
    qd = config.home() / "mergeq" / "shop"
    qd.mkdir(parents=True)
    jobs.write_json(qd / "state.json", {"queue": [], "running": {"id": "b1", "entries": [{"task": t.id}]}})
    (e,) = orch_aware.gather()
    assert e["merge"] == [{"task": t.id, "state": "merging in shop"}]


def test_summary_line(home, monkeypatch):
    now = time.time()
    config.orch_dir().mkdir(parents=True)
    put_statuses({
        "app:alpha": {"last_seen": now - 60}, "app:old": {"last_seen": now - 7200}, "x/p1": {"last_seen": now}})
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {"shop/p2": "/x/shop"})
    orch_comm.post(["app:alpha"], "hello")
    line = orch_aware.summary("app:alpha", now)
    assert line == "orchestrators: app:alpha, shop/p2; you: app:alpha, 1 unread"
    assert orch_aware.summary("unknown", now).endswith("you: unknown (`ccbridge orch --help`)")
