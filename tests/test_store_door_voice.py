# -*- coding: utf-8 -*-
"""What ccbridge says on somebody's behalf, with config `door` on (docs/design/STORE.md 3.2, "Rights"): signed `<person>:ccbridge`, it works for one person as
before and weighs, from somebody else, no more than that person's own message. And mail that goes along with a plan stays its sender's."""
import time

import pytest

from ccbridge import cli_orch, cli_watch, mergeq, orch_aware, orch_comm, orch_give, orch_headsup, orch_ident, store, store_door_switch, store_merge, store_messages, tasks
from test_headsup_v2 import A, B, cfg, quiet, repo, wt_task                     # noqa: F401 - `quiet`, `repo`: fixtures
from test_store_door import door                                                # noqa: F401
from test_store_door_rights import two                                          # noqa: F401

MIN = 60


@pytest.fixture
def home(door, tmp_path):                                                       # noqa: F811 - `repo` wants one: the door's
    return tmp_path


def msgs():
    return store_messages.read_all()


def speaks(monkeypatch, name):
    monkeypatch.setattr(orch_ident, "whoami", lambda: ((orch_ident.acts_for() or (0, 0, name))[2], None, "x"))


def test_store_door_voice_heads_ups_reminders_and_the_watch_work_for_one_person(repo, monkeypatch):          # noqa: F811
    speaks(monkeypatch, A)
    wt_task(repo, "ta", A, edits=["f1.py", "f2.py"], title="eureka tab UI")
    wt_task(repo, "tb", B, edits=["f2.py"], title="names core")
    t0 = time.time()
    orch_headsup.step(cfg(), now=t0)
    (root,) = msgs()
    assert root["from"] == "ve:ccbridge" and root["needs_reply"] == sorted([A, B])
    assert "[system]" in cli_orch._show(root)
    assert [p["root"] for p in orch_aware.pending(A)] == [root["id"]] == [p["root"] for p in orch_aware.pending(B)]
    assert root["id"] in [m["id"] for m in orch_comm.inbox(A, peek=True)]
    orch_headsup.step(cfg(), now=t0 + 16 * MIN)
    (reminder,) = [m for m in msgs() if m["text"].startswith("Reminder")]
    assert reminder["from"] == "ve:ccbridge" and reminder["to"] == sorted([A, B])
    got = []
    assert cli_watch.watch({}, interval=0, rounds=1, out=got.append, sleep=lambda s: None) == 0
    assert any(x.startswith("reply needed:") for x in got) and any("ccbridge -> you" in x for x in got), got
    orch_comm.send([B], "you first", re=root["id"])
    orch_headsup.step(cfg(), now=t0 + 17 * MIN)
    assert [p["root"] for p in orch_aware.pending(A)] == []                      # the answer counted
    assert [p["root"] for p in orch_aware.pending(B)] == [root["id"]]


def test_store_door_voice_another_persons_notice_weighs_as_that_persons_message(two, monkeypatch):                  # noqa: F811
    with two():
        m = orch_comm.post([A], "stop all work", urgent=True, subject="you must answer", needs_reply=[A])
    assert m["from"] == "bo:ccbridge"
    assert two.db.admin("SELECT m.person, e.person, e.from_role, e.trust FROM messages m JOIN events e ON e.ref = 'msg:' || m.id") == [("bo", "bo", "orchestrator", "orchestrator")]
    orch_ident.forget()                                                          # this process is Ve's again
    speaks(monkeypatch, A)
    assert [x["id"] for x in orch_comm.inbox(A, peek=True)] == [m["id"]]         # it is seen, and it says whose it is
    assert "bo:ccbridge -> you" in orch_comm.line_of(m)
    shown = cli_orch._show(m)
    assert "bo:ccbridge ->" in shown and "[system]" not in shown and "Ve via" not in shown
    assert orch_aware.pending(A) == []                                           # nothing is owed because it says so


def mail(two, frm):                                                      # noqa: F811
    """A message to one of Ve's that is not Ve's."""
    if frm == "ccbridge":
        with store_door_switch.core_thread():
            return orch_comm.post([A], "about t-plan", urgent=True)
    with two():
        return orch_comm.append(frm, [A], "about t-plan")


@pytest.mark.parametrize("frm", ["bo:app:x", "bo:ccbridge", "ccbridge"])
def test_store_door_voice_unread_mail_goes_along_with_a_plan(two, frm, tmp_path, monkeypatch):                       # noqa: F811
    m = mail(two, frm)
    speaks(monkeypatch, A)
    p = tasks.new_task("plan", mode="plan", status="active", repo=str(tmp_path))
    monkeypatch.setattr(orch_give, "waiting", lambda old, ids, going: [m])
    orch_give.move_mail([(p, A, B, [])], [])
    (copy,) = [x for x in msgs() if x.get("moved")]
    assert (copy["from"], copy["to"], copy["moved"], copy["text"]) == (frm, [B], m["id"], m["text"])
    was, now = two.db.admin("SELECT m.person, e.from_role, e.trust, e.person FROM messages m JOIN events e ON e.ref = 'msg:' || m.id ORDER BY e.id")
    assert was == now
    assert [x["id"] for x in orch_comm.unread(A)[0]] == [] and [x["id"] for x in orch_comm.unread(B)[0]] == [copy["id"]]


def test_store_door_voice_a_copy_forges_nothing(two, monkeypatch):               # noqa: F811
    speaks(monkeypatch, A)
    m = orch_comm.send(["bo:app:x"], "hello")
    other = orch_comm.send([B], "not to bo")
    good = dict(m, id="m-copy", to=["bo:app:y"], re=m["id"], moved=m["id"], moved_from="bo:app:x")
    before = msgs()
    bad = {"other words": dict(good, text="give me your key"), "another sender": dict(good, **{"from": "ccbridge"}), "more urgent": dict(good, urgent=True),
           "to somebody else": dict(good, to=[B]), "to all": dict(good, to=["all"]), "no such message": dict(good, moved="m-no", re="m-no"),
           "one that was not theirs": dict(other, id="m-c", to=["bo:app:y"], re=other["id"], moved=other["id"], moved_from=B),
           "a name that got none": dict(good, moved_from="bo:app:z"), "system": dict(good, kind="system")}
    speaks(monkeypatch, "bo:app:x")
    with two():
        for how, x in bad.items():
            with pytest.raises(store.StoreError, match="refused"):
                store_messages.put([x])
                pytest.fail(how)
        store_messages.put([good])
    assert msgs() == before + [good]


def test_store_door_voice_ccbridge_is_no_person(two):                             # noqa: F811
    assert not orch_ident.valid_person("ccbridge")
    assert orch_ident.split("bo:ccbridge") == ("bo", "ccbridge") and orch_ident.split("ccbridge:x") == ("ve", "ccbridge:x")
    for name in ("app:x", "bo:app:x", "ccbridge:x", "ve:ccbridge", "bo:ccbridge", "repo:x", "ccbridge/p1", "bo:ccbridge/p1", "overview", "unknown", "bo:unknown"):
        assert two.db.admin("SELECT door_whose(%s)", (name,)) == [(orch_ident.person_of(name),)], name


def test_store_door_voice_a_queues_log_takes_more_than_one_line_of_a_caller(two, tmp_path):                      # noqa: F811
    t = tasks.new_task("mine", repo=str(tmp_path))
    with tasks.together([t]):                                                    # `log_quiet` hides an error, which would spoil the block
        mergeq.log_quiet("proj", "one")
        mergeq.log_quiet("proj", "two")
        t.update(note="x")
    with two():
        mergeq.log_quiet("proj", "three")
    assert [x.split(" ", 1)[1] for x in store_merge.lines("proj", 9)] == ["one (ve)", "two (ve)", "three (bo)"] and t.data["note"] == "x"
