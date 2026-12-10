# -*- coding: utf-8 -*-
"""`ccbridge plan next <plan> "<text>"` (`orch_adopt.plan_next`, README "Orphan plans and adopt"): one printable line
of at most 300 characters (longer: refused, nothing written), control characters stripped, stored as `next {text,
by, ts}` with `next_hist` (the last 5); shown by `plan show`, the orphan line and `plan adopt`'s output.
Hermetic: scratch CCBRIDGE_HOME."""
import time

import pytest

from ccbridge import cli, orch_base, orch_comm, orch_ident, orch_owner, proctree, tasks

H = 3600.0
CFG = {"orphan_app_silence_min": 60, "orphan_boot_grace_min": 45, "orphan_pane_silence_min": 120}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    orch_ident.forget()
    (tmp_path / "repoA").mkdir()
    yield tmp_path
    orch_ident.forget()


def plan(home, owner="app:me"):
    repo = str(home / "repoA")
    return tasks.new_task("split mast", mode="plan", repo=repo, workdir=repo, owner=owner)


def run(capsys, *argv):
    orch_ident.forget()
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_next_action_cap_300_refused_nothing_written(home, capsys):
    p = plan(home)
    code, out, err = run(capsys, "--as", "app:me", "plan", "next", p.id, "x" * 300)
    assert code == 0, err
    assert p.data["next"]["text"] == "x" * 300 and p.data["next"]["by"] == "app:me" and p.data["next"]["ts"]
    before = p.p("task.json").read_bytes()
    code, out, err = run(capsys, "--as", "app:me", "plan", "next", p.id, "y" * 301)
    assert code == 2 and "at most 300" in err and p.p("task.json").read_bytes() == before
    code, out, err = run(capsys, "--as", "app:me", "plan", "next", p.id, "\x07\x1b ")
    assert code == 2 and "empty" in err and p.p("task.json").read_bytes() == before


def test_next_action_control_chars_stripped(home):
    p = plan(home)
    orch_ident.set_as("app:me")
    orch_owner.plan_next(p.id, "merge\x1b[31m P3\nthen\tverify\x07 P4\x7f done")
    assert p.data["next"]["text"] == "merge[31m P3 then verify P4 done"
    # on read too: a hand-edited task.json never reaches a view raw
    p.update(next={"text": "evil\x1b]0;title\x07 line", "by": "app:me", "ts": "2026-12-10T10:00:00+0700"})
    assert orch_owner.next_text(p.data) == "evil]0;title line"


def test_next_action_bidi_and_zero_width_stripped(home):
    p = plan(home)
    orch_ident.set_as("app:me")
    bad = "\u202e\u2066\u2069\u202a\u200b\u200e\u200f\u061c\u2060\ufeff\ud800"
    orch_owner.plan_next(p.id, f"merge{bad} P3 then{bad} verify")
    assert p.data["next"]["text"] == "merge P3 then verify"
    p.update(next={"text": "evil\u202e1234 \u2067x", "by": "app:me", "ts": "2026-12-10T10:00:00+0700"})
    assert orch_owner.next_text(p.data) == "evil1234 x"


def test_next_action_history_keeps_5(home):
    p = plan(home)
    orch_ident.set_as("app:me")
    for i in range(7):
        orch_owner.plan_next(p.id, f"step {i}")
    d = p.data
    assert d["next"]["text"] == "step 6"
    assert [h["text"] for h in d["next_hist"]] == [f"step {i}" for i in range(2, 7)]


def test_next_action_shown_in_plan_show_orphan_line_and_adopt(home, capsys, monkeypatch):
    p = plan(home, owner="app:old")
    orch_ident.set_as("app:old")
    orch_owner.plan_next(p.id, "re-run the suite, then merge P3")
    code, out, err = run(capsys, "plan", "show", p.id)
    assert code == 0, err
    assert "owner: app:old (owner)" in out and 'next (by app:old, 0m ago): "re-run the suite, then merge P3"' in out
    orch_comm._update_status("app:old", last_seen=time.time() - 3 * H)
    o = orch_owner.orphans(CFG)
    assert 'next: "re-run the suite, then merge P3"' in orch_owner.orphan_line(o[0])
    monkeypatch.setattr(orch_ident, "whoami", lambda: ("repoA/p2", str(home / "repoA"), "pane"))
    lines = orch_owner.adopt(p.id, "the app chat stopped at the restart")
    assert 'next (by app:old, 0m ago): "re-run the suite, then merge P3"' in lines


def test_next_action_claims_legacy_owner_once(home, capsys):
    p = plan(home, owner=None)
    code, out, err = run(capsys, "--as", "app:first", "plan", "next", p.id, "write the report")
    assert code == 0, err
    assert (p.data["owner"], p.data["owner_source"]) == ("app:first", "first command")
