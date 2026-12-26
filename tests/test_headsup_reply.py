# -*- coding: utf-8 -*-
"""Collision threads need a reply (task T5, Ve: "Bat buoc tra loi, thong nhat thu tu"): a file-overlap or hold-wait
root carries `needs_reply` (both owners) and `subject`; an owner answers by posting any message in the thread (`orch
msg --re <any message of it>`); until then `orch inbox`, `tick` and `watch` show it `reply needed: <subject>` (watch:
once per thread per process, again after a reminder); after `heads_up_reply_min` (15) minutes without its answer one
reminder goes to the owners still missing, then at most one more every `heads_up_reply_repeat_min` (60); a thread
stops needing replies when every owner answered or one of its tasks closed. Fake clock (`step(now=...)`). Keyword:
headsup_reply. Hermetic: scratch CCBRIDGE_HOME, scratch git repos."""
import pathlib
import time

import pytest

from ccbridge import cli, cli_board, cli_watch, config, orch_aware, orch_comm, orch_headsup, orch_ident, orchestrator
from test_headsup_v2 import A, B, cfg, home, msgs, quiet, repo, state, wt_task  # noqa: F401 - fixtures

MIN = 60


@pytest.fixture
def pair(repo):
    a = wt_task(repo, "ta", A, edits=["f1.py", "f2.py"], title="eureka tab UI")
    b = wt_task(repo, "tb", B, edits=["f2.py"], title="names core")
    t0 = time.time()
    orch_headsup.step(cfg(), now=t0)
    (root,) = msgs()
    return a, b, root, t0


def say(who, text, re):
    orch_ident.forget()
    orch_ident.set_as(who)
    m = orch_comm.send([A if who == B else B], text, re=re)
    orch_ident.forget()
    return m


def reminders():
    return [m for m in msgs() if m["text"].startswith("Reminder")]


def test_headsup_reply_root_carries_needs_reply_and_subject(pair):
    _a, _b, root, _t0 = pair
    assert root["needs_reply"] == sorted([A, B]) and root["subject"].endswith("both change 1 file")
    assert [p["root"] for p in orch_aware.pending(A)] == [root["id"]] == [p["root"] for p in orch_aware.pending(B)]
    assert orch_aware.pending("app:gamma") == [] and orch_aware.pending("unknown") == []


def test_headsup_reply_lines_in_inbox_tick_and_watch(pair, capsys, monkeypatch):
    _a, _b, root, _t0 = pair
    line = f"reply needed: {root['subject']} - ccbridge orch thread {root['id']}"
    assert cli.main(["--as", A, "orch", "inbox"]) == 0
    out, _, card = capsys.readouterr().out.partition("\nrules for the step `")
    assert out.endswith(line) and card                                  # the last line; only the step's rules follow it
    assert cli.main(["orch", "inbox", "--as", A]) == 0                             # read, but still not answered
    assert line in capsys.readouterr().out
    assert line in cli_board._msg_block(A)[0]                           # tick
    monkeypatch.setattr(orchestrator, "tick_items", lambda c, window=True, only=None: ("board", []))
    got = []
    assert cli_watch.watch({}, interval=0, rounds=3, out=got.append, sleep=lambda s: None) == 0
    assert got.count(line) == 1                                         # watch: once per thread per process


def test_headsup_reply_answered_by_any_message_in_the_thread(pair, capsys):
    _a, b, root, t0 = pair
    (pathlib.Path(b.data["workdir"]) / "f1.py").write_text("b\n")      # a "now also" reply joins the thread
    orch_headsup.step(cfg(), now=t0 + 6 * MIN)
    more = msgs()[-1]
    assert more["re"] == root["id"]
    mb = say(B, "I merge first, you bring main in after", re=more["id"])       # answers the reply, not the root
    assert orch_aware.pending(B) == [] and len(orch_aware.pending(A)) == 1     # at once, before any round
    assert cli.main(["orch", "msg", "--re", mb["id"], B, "agreed, I wait", "--as", A]) == 0   # --re first
    orch_ident.set_as(A)
    capsys.readouterr()
    assert orch_aware.pending(A) == []
    orch_headsup.step(cfg(), now=t0 + 7 * MIN)
    (th,) = state()["threads"].values()
    assert sorted(th["answered"]) == sorted([A, B])
    orch_headsup.step(cfg(), now=t0 + 300 * MIN)
    assert reminders() == []                                            # answered: never reminded


def test_headsup_reply_reminder_after_15_min_to_the_missing_owner_only(pair, monkeypatch):
    _a, _b, root, t0 = pair
    say(B, "I can wait", re=root["id"])
    orch_headsup.step(cfg(), now=t0 + 14 * MIN)
    assert reminders() == []
    orch_headsup.step(cfg(), now=t0 + 15 * MIN)
    (r,) = reminders()
    assert r["to"] == [A] and r["re"] == root["id"] and r["kind"] == "system"
    assert r["text"].startswith(f"Reminder 1: {root['subject']}.") and "--re" not in r["text"] and "ccbridge" not in r["text"]
    (p,) = orch_aware.pending(A)
    assert p["reminders"] == 1 and orchestrator.orch_reply_line(p).startswith(
        f"reply needed: {root['subject']} (reminded 1 time)")
    assert "(reminded 1 time)" in cli_board._msg_block(A)[0]           # tick marks it
    assert orch_aware.pending(B) == []


def test_headsup_reply_repeat_at_most_every_60_min(pair):
    _a, _b, _root, t0 = pair
    for m, n in ((15, 1), (16, 1), (40, 1), (74, 1), (75, 2), (100, 2), (134, 2), (135, 3)):
        orch_headsup.step(cfg(), now=t0 + m * MIN)
        assert len(reminders()) == n, (m, n)
    assert sorted(reminders()[0]["to"]) == sorted([A, B])               # nobody answered: both reminded
    assert "<the other owner>" not in reminders()[0]["text"] and "--re" not in reminders()[0]["text"]


def test_headsup_reply_watch_marks_a_reminder(pair, monkeypatch):
    _a, _b, root, t0 = pair
    orch_ident.set_as(A)
    monkeypatch.setattr(orchestrator, "tick_items", lambda c, window=True, only=None: ("board", []))
    got = []

    def sleep(_s):
        if len(got) and not reminders():
            orch_headsup.step(cfg(), now=t0 + 15 * MIN)
    assert cli_watch.watch({}, interval=0, rounds=3, out=got.append, sleep=sleep) == 0
    need = [x for x in got if x.startswith("reply needed:")]
    assert len(need) == 2 and "(reminded 1 time)" in need[1]
    assert any(x.startswith("msg ") and "ccbridge -> you: Reminder 1:" in x for x in got)


def test_headsup_reply_stops_when_a_task_closes(pair):
    a, _b, _root, t0 = pair
    a.update(status="done")
    assert orch_aware.pending(A) == [] == orch_aware.pending(B)         # at once
    orch_headsup.step(cfg(), now=t0 + 20 * MIN)
    assert reminders() == [] and state()["threads"] == {}


def test_headsup_reply_hold_wait_root_needs_both(home, quiet, monkeypatch):
    from ccbridge import resources, tasks
    from test_headsup_v2 import Job, queued
    holder = tasks.new_task("training run", owner=B)
    j = Job("j-1", holder.id)
    monkeypatch.setattr(resources, "holders", lambda: {"ollama": [(j, holder.id)]})
    queued("eval", A, ["ollama"])
    t0 = time.time()
    orch_headsup.step(cfg(), now=t0)
    (root,) = msgs()
    assert root["needs_reply"] == [A, B] and "hold ollama" in root["subject"]
    say(A, "how long?", re=root["id"])
    orch_headsup.step(cfg(), now=t0 + 15 * MIN)
    (r,) = reminders()
    assert r["to"] == [B]


def test_headsup_reply_config_keys(home):
    assert config.DEFAULTS["heads_up_reply_min"] == 15 and config.DEFAULTS["heads_up_reply_repeat_min"] == 60
    config.validate(dict(config.DEFAULTS))
    for key, bad in (("heads_up_reply_min", 0), ("heads_up_reply_repeat_min", 1.5), ("heads_up_reply_min", True)):
        with pytest.raises(SystemExit, match=key):
            config.validate(dict(config.DEFAULTS, **{key: bad}))


def test_headsup_reply_custom_minutes(pair):
    _a, _b, _root, t0 = pair
    c = cfg(heads_up_reply_min=5, heads_up_reply_repeat_min=10)
    for m, n in ((4, 0), (5, 1), (14, 1), (15, 2)):
        orch_headsup.step(c, now=t0 + m * MIN)
        assert len(reminders()) == n, (m, n)
