# -*- coding: utf-8 -*-
"""Orchestrator messages (`orch_comm`, `cli_orch`, README "Orchestrators talk") on the store contract: append-only
`messages.jsonl` under the flock (several processes at once), rotation past the size limit (readers read every
`messages*.jsonl`, a read mark survives it), malformed lines skipped and counted, unknown keys ignored, `inbox`
(marks read unless `--peek`, `--all`), `thread`, `post()` from ccbridge, and the 10 000-message read budget (CPU time,
not wall time: LESSONS "Timing tests under CPU load"; plus a count of parsed lines). Hermetic: scratch CCBRIDGE_HOME."""
import json
import os
import re
import subprocess
import sys
import time

import pytest

from ccbridge import cli, config, jobs, orch_base, orch_comm, orch_files, orch_ident, proctree, tasks

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def as_(name):
    orch_ident.set_as(name)


def lines():
    with open(config.orch_dir() / "messages.jsonl", encoding="utf-8") as fh:
        return [json.loads(x) for x in fh]


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_msg_store_format_append_only(home):
    as_("app:alpha")
    a = orch_comm.send(["app:beta", "repo:shop", "all"], "ollama free at 15:00")
    raw1 = (config.orch_dir() / "messages.jsonl").read_bytes()
    b = orch_comm.send("app:beta", "thanks", re=a["id"], urgent=True)
    raw2 = (config.orch_dir() / "messages.jsonl").read_bytes()
    assert raw2.startswith(raw1)                                     # appended, never rewritten
    got = lines()
    assert [m["id"] for m in got] == [a["id"], b["id"]]
    m = got[0]
    assert set(m) == {"v", "id", "ts", "from", "to", "re", "urgent", "kind", "text", "from_plans"}   # additive key
    assert m["from_plans"] == []                                     # app:alpha owns no plan
    assert m["v"] == 1 and m["from"] == "app:alpha" and m["to"] == ["app:beta", "repo:shop", "all"]
    assert m["re"] is None and m["urgent"] is False and m["kind"] == "msg"
    assert re.match(r"^m-\d{8}T\d{6}-[0-9a-f]{6}$", m["id"])
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$", m["ts"])
    assert got[1]["re"] == a["id"] and got[1]["urgent"] is True


def test_msg_post_system(home):
    m = orch_comm.post(["app:beta"], "task t1 finished: the merge queue holds main", urgent=True)
    assert lines()[-1] == m
    assert orch_ident.is_system(m["from"]) and m["kind"] == "system" and m["urgent"] is True and m["re"] is None
    r = orch_comm.post("all", "answer", re=m["id"], kind="system")
    assert r["re"] == m["id"] and r["to"] == ["all"]
    as_("app:beta")
    assert [x["id"] for x in orch_comm.inbox("app:beta")] == [m["id"], r["id"]]


def test_msg_refusals(home, capsys):
    as_("app:alpha")
    for to, text, match in ((["app:beta"], "x" * 1001, "1001 chars"), (["Bad"], "hi", "bad recipient"),
                            ([], "hi", "no recipient"), (["app:beta"], "  ", "empty"), (["unknown"], "hi", "bad"),
                            (["ccbridge"], "hi", "bad")):
        with pytest.raises(orch_base.OrchestratorError, match=match):
            orch_comm.send(to, text)
    assert orch_comm.send(["app:beta"], "x" * 1000)["text"] == "x" * 1000
    with pytest.raises(orch_base.OrchestratorError, match="no message"):
        orch_comm.send(["app:beta"], "hi", re="m-20261210T000000-abcdef")
    code, _o, err = run(capsys, "--as", "app:alpha", "orch", "msg", "only-text")
    assert code == 2
    code, _o, err = run(capsys, "--as", "app:alpha", "orch", "status", "x" * 201)
    assert code == 2 and "at most 200" in err


def test_msg_inbox_addressing_marks_read_peek_all(home, capsys):
    repo = home / "shop"
    repo.mkdir()
    as_("app:beta")
    tasks.new_task("beta's task", repo=str(repo))                   # app:beta owns an open task on repo shop
    as_("app:alpha")
    ids = [orch_comm.send(to, f"to {to}")["id"] for to in (["app:beta"], ["all"], ["repo:shop"], ["repo:other"],
                                                           ["app:gamma"])]
    as_("app:beta")
    own = orch_comm.send(["all"], "from beta to all")["id"]
    code, out, _ = run(capsys, "--as", "app:beta", "orch", "inbox", "--peek")
    assert code == 0 and ids[0] in out and ids[1] in out and ids[2] in out
    assert ids[3] not in out and ids[4] not in out and own not in out
    code, out, _ = run(capsys, "--as", "app:beta", "orch", "inbox", "--json")
    assert [m["id"] for m in json.loads(out)] == ids[:3]
    code, out, _ = run(capsys, "--as", "app:beta", "orch", "inbox")
    assert "no unread" in out                                        # marked read
    later = orch_comm.post(["app:beta"], "later")["id"]
    code, out, _ = run(capsys, "--as", "app:beta", "orch", "inbox", "--all", "--json")
    assert [m["id"] for m in json.loads(out)] == ids[:3] + [later]
    assert orch_comm.unread("app:beta")[0] == []                     # --all marked it read too
    assert [m["id"] for m in orch_comm.unread("app:gamma")[0]] == [ids[1], ids[4], own]


def test_msg_pane_identity_gets_repo_messages(home, monkeypatch):
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {"shop/p2": "/x/shop"})
    as_("app:alpha")
    m = orch_comm.send(["repo:shop"], "shop's main moved")
    assert [x["id"] for x in orch_comm.unread("shop/p2")[0]] == [m["id"]]
    assert orch_comm.unread("shop/p3")[0] == []


def test_msg_thread(home, capsys):
    as_("app:alpha")
    a = orch_comm.send(["app:beta"], "can I take ollama?")
    noise = orch_comm.send(["app:beta"], "unrelated")
    as_("app:beta")
    b = orch_comm.send(["app:alpha"], "after 15:00", re=a["id"])
    as_("app:alpha")
    c = orch_comm.send(["app:beta"], "ok", re=b["id"])
    for start in (a, b, c):
        assert [m["id"] for m in orch_comm.thread(start["id"])] == [a["id"], b["id"], c["id"]]
    code, out, _ = run(capsys, "orch", "thread", c["id"])
    assert code == 0 and a["id"] in out and noise["id"] not in out
    code, _o, err = run(capsys, "orch", "thread", "m-nope")
    assert code == 2


def test_msg_malformed_lines_skipped_unknown_keys_ignored(home, capsys):
    as_("app:alpha")
    orch_comm.send(["app:beta"], "first")
    p = config.orch_dir() / "messages.jsonl"
    with open(p, "a", encoding="utf-8") as fh:
        fh.write("not json\n")
        fh.write('{"v": 1, "id": "x"}\n')                            # no to / text
        fh.write('["app:beta"]\n')
        fh.write(json.dumps({"v": 2, "id": "m-20991231T000000-abcdef", "ts": "2099-12-31T00:00:00+00:00",
                             "from": "app:alpha", "to": ["app:beta"], "re": None, "urgent": False, "kind": "msg",
                             "text": "future", "extra": {"x": 1}}) + "\n")
    stats = {}
    got = orch_comm.unread("app:beta", stats)[0]
    assert [m["text"] for m in got] == ["first", "future"] and stats["bad"] == 1   # the lines read in full
    stats = {}
    assert [m["text"] for m in orch_comm.read_all(stats)] == ["first", "future"] and stats["bad"] == 3
    code, out, _ = run(capsys, "--as", "app:beta", "orch", "inbox", "--all")
    assert "3 malformed line(s) skipped" in out and "future" in out


def test_msg_partial_last_line_waits(home):
    """A line still being written (no newline yet) is neither shown nor skipped past."""
    as_("app:alpha")
    orch_comm.send(["app:beta"], "one")
    p = config.orch_dir() / "messages.jsonl"
    whole = json.dumps({"v": 1, "id": "m-20261210T000000-aaaaaa", "ts": "x", "from": "app:alpha",
                        "to": ["app:beta"], "re": None, "urgent": False, "kind": "msg", "text": "two"})
    with open(p, "a") as fh:
        fh.write(whole[:20])
    msgs, mark = orch_comm.unread("app:beta")
    assert [m["text"] for m in msgs] == ["one"]
    orch_comm.mark_read("app:beta", mark)
    with open(p, "a") as fh:
        fh.write(whole[20:] + "\n")
    assert [m["text"] for m in orch_comm.unread("app:beta")[0]] == ["two"]


def test_msg_rotation(home, monkeypatch):
    monkeypatch.setattr(orch_comm, "ROTATE_BYTES", 600)
    as_("app:alpha")
    first = [orch_comm.send(["app:beta"], f"m{i} " + "x" * 200)["id"] for i in range(3)]
    orch_comm.inbox("app:beta")                                      # beta has read these three
    more = [orch_comm.send(["app:beta"], f"n{i} " + "y" * 200)["id"] for i in range(6)]
    names = sorted(p.name for p in config.orch_dir().glob("messages*.jsonl"))
    day = time.strftime("%Y%m%d")
    assert f"messages-{day}.jsonl" in names and f"messages-{day}-1.jsonl" in names and "messages.jsonl" in names
    assert [m["id"] for m in orch_comm.read_all()] == first + more  # every messages*.jsonl, in order
    assert [m["id"] for m in orch_comm.unread("app:beta")[0]] == more  # the mark survives the rotation
    assert all(os.path.getsize(p) <= 600 + 400 for p in config.orch_dir().glob("messages*.jsonl"))


def test_msg_concurrent_appends_under_flock(home):
    """Four processes append 50 messages each at once: 200 whole lines."""
    code = ("import sys; from ccbridge import orch_comm\n"
            "for i in range(50): orch_comm.post(['app:beta'], sys.argv[1] + str(i) + ' ' + 'z' * 300)\n")
    env = dict(os.environ, PYTHONPATH=ROOT)
    ps = [subprocess.Popen([sys.executable, "-c", code, f"w{n}-"], env=env, cwd=ROOT) for n in range(4)]
    assert [p.wait(timeout=60) for p in ps] == [0] * 4
    got = lines()
    assert len(got) == 200 and len({m["id"] for m in got}) == 200
    for n in range(4):                                              # each writer's own order kept
        mine = [m["text"].split()[0] for m in got if m["text"].startswith(f"w{n}-")]
        assert mine == [f"w{n}-{i}" for i in range(50)]


def _big_store(n=10000):
    d = config.orch_dir()
    d.mkdir(parents=True, exist_ok=True)
    who = ["app:a", "app:b", "shop/p1", "shop/p2", "web/eureka"]
    with open(d / "messages.jsonl", "w", encoding="utf-8") as fh:
        for i in range(n):
            to = ["app:me"] if i % 1000 == 7 else ["all"] if i % 500 == 3 else [who[i % 5]]
            fh.write(orch_comm._dumps({"v": 1, "id": f"m-20261210T{i:06d}-abcdef", "ts": "2026-12-10T10:00:00+07:00",
                                       "from": who[(i + 1) % 5], "to": to, "re": None, "urgent": False,
                                       "kind": "msg", "text": f"message {i} " + "t" * 150}) + "\n")


def _cpu(fn, tries=3):
    best = None
    for _ in range(tries):
        t = time.process_time()
        fn()
        best = min(best or 9e9, time.process_time() - t)
    return best


def test_rotation_keeps_unread_without_mark(home, monkeypatch):
    """F2: bob never ran `orch inbox` (no read mark, or an empty store's `{"ino": null}`); a rotation must not hide
    his unread message from inbox, watch (`follow`) or tick (`unread`)."""
    monkeypatch.setattr(orch_comm, "ROTATE_BYTES", 600)
    orch_comm.inbox("app:bob")                                       # empty store: stores nothing or ino None
    first = orch_comm.post("app:bob", "the first message to bob")["id"]
    for i in range(12):
        orch_comm.post("app:carol", f"filler {i} " + "x" * 120)
    assert len(orch_comm.files()) > 2
    assert [m["id"] for m in orch_comm.unread("app:bob")[0]] == [first]
    msgs, mark = orch_comm.follow("app:bob")
    assert [m["id"] for m in msgs] == [first]
    assert orch_comm.follow("app:bob", mark)[0] == []                # the watch's next poll: not twice
    assert [m["id"] for m in orch_comm.inbox("app:bob", peek=True)] == [first]
    assert [m["id"] for m in orch_comm.inbox("app:bob")] == [first]
    assert orch_comm.inbox("app:bob") == []                          # now marked read
    orch_comm.post("app:dave", "x")                                  # rotated, no active file yet: found once
    act = config.orch_dir() / "messages.jsonl"
    os.rename(act, config.orch_dir() / f"messages-{time.strftime('%Y%m%d')}-99.jsonl")
    msgs, mark = orch_comm.follow("app:dave", {"ino": None, "off": 0})
    assert [m["text"] for m in msgs] == ["x"] and mark["ino"]
    assert orch_comm.follow("app:dave", mark)[0] == []
    orch_comm.post("app:dave", "y")                                  # a new active file after it
    assert [m["text"] for m in orch_comm.follow("app:dave", mark)[0]] == ["y"]


def test_msg_read_10000_under_50ms(home, monkeypatch):
    _big_store()
    calls = []
    real = orch_files.parse
    monkeypatch.setattr(orch_files, "parse", lambda raw, stats=None: calls.append(1) or real(raw, stats))
    msgs = orch_comm.unread("app:me")[0]
    assert len(msgs) == 10 + 20                                     # to me + to all
    assert len(calls) < 100                                          # only lines that may concern me are parsed
    assert _cpu(lambda: orch_comm.inbox("app:me", peek=True)) < 0.05
    assert _cpu(lambda: orch_comm.inbox("app:me")) < 0.05             # reads and marks
    assert _cpu(lambda: orch_comm.inbox("app:me")) < 0.05             # nothing new: from the mark
    rd = orch_comm.reader("app:me")
    assert _cpu(lambda: orch_comm.follow("app:me", None, rd)) < 0.05  # the watch's first round
    _m, mark = orch_comm.follow("app:me", None, rd)
    calls.clear()
    assert orch_comm.follow("app:me", mark, rd)[0] == [] and calls == []   # later polls read only new bytes


def test_msg_read_10000_rotated_unmarked_under_50ms(home):
    """F2's fix reads every rotated file for an identity without a mark: still under 50 ms on 10 000 messages."""
    _big_store()
    d = config.orch_dir()
    lines = (d / "messages.jsonl").read_bytes().splitlines(keepends=True)
    for k in range(4):                                               # four rotated files and the active one
        (d / f"messages-20261209-{k}.jsonl").write_bytes(b"".join(lines[k * 2000:(k + 1) * 2000]))
    (d / "messages.jsonl").write_bytes(b"".join(lines[8000:]))
    assert len(orch_comm.unread("app:me")[0]) == 30
    assert _cpu(lambda: orch_comm.unread("app:me")) < 0.05
    assert _cpu(lambda: orch_comm.follow("app:me", None, orch_comm.reader("app:me"))) < 0.05


def test_msg_rotation_between_look_and_read(home, monkeypatch):
    """A rotation right before the active file is opened: the mark is checked against the inode actually read, so
    the message in the new file is not skipped (reading it from the old file's offset would)."""
    import builtins
    as_("app:alpha")
    orch_comm.send(["app:beta"], "one " + "x" * 100)
    orch_comm.inbox("app:beta")                                      # marked at the end of the first file
    act = config.orch_dir() / "messages.jsonl"
    done = []

    def hook(path, *a, **k):
        if str(path) == str(act) and not done:
            done.append(1)
            os.rename(act, config.orch_dir() / "messages-20261210.jsonl")
            orch_comm.append("app:alpha", ["app:beta"], "two")
        return builtins.open(path, *a, **k)
    monkeypatch.setattr(orch_comm, "open", hook, raising=False)
    real_stat = os.stat

    def stat(p, *a, **k):                       # a stat-then-open reader: the rotation lands between the two
        st = real_stat(p, *a, **k)
        if str(p) == str(act):
            hook(p).close()
        return st
    monkeypatch.setattr(orch_comm.os, "stat", stat)
    assert [m["text"] for m in orch_comm.unread("app:beta")[0]] == ["two"]
