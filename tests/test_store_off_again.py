# -*- coding: utf-8 -*-
"""After `ccbridge store off` (docs/design/STORE.md 4): the commands work on the files, and the next import takes in what changed meanwhile."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import board_http
import detach
from ccbridge import askq, askq_mark, config, logs, mergeq, orch_comm, store, store_freeze, store_import, tasks
from model_args import named
from store_home import AT, P, R, T, put
from store_off_case import again, back, db, files, home, load, on, one  # noqa: F401 - three are fixtures

HERE = Path(__file__).resolve().parent
KILLED = 128 + 9            # as `detach` says it
BOOK = f"tasks/{T}/decisions.md"
TABLES = ("tasks", "texts", "notes", "events", "messages", "jobs", "merge_queue", "merge_batches", "names", "kv", "goals", "reqs", "ideas", "decisions", "imports",
          "findings", "cursors")


def counts(on):
    return {t: one(on, f"SELECT count(*) FROM {t}")[0] for t in TABLES}


def stops(on, match, **kw):
    """The import refuses, and nothing is another than before. -> the sentence"""
    was = files(config.home()), counts(on)
    with pytest.raises(store.StoreError, match=match) as e:
        store_import.run(say=lambda s: None, **kw)
    assert store_freeze.marker() is None and not store.enabled() and (files(config.home()), counts(on)) == was
    return str(e.value)


def edit(home, p, fn):
    d = load(home, p)
    fn(d)
    put(home, p, d)


def add(home, p, text):
    with open(home / p, "a", encoding="utf-8", newline="") as fh:
        fh.write(text)


def day_file(home):
    return next(p for p in files(home) if p.startswith("logs/") and p.endswith("2026-12-01.jsonl") and (home / p).stat().st_size)


def notes(on, owner=T, book="decisions"):
    return [r[0] for r in on.admin("SELECT body FROM notes WHERE owner = %(o)s AND book = %(b)s ORDER BY id", {"o": owner, "b": book})]


def decisions(on):
    return [r[0] for r in on.admin("SELECT text FROM events WHERE kind = 'decision' AND ref LIKE 'again:choice:%' ORDER BY id")]


def meaning(home):
    """What the files say; of a document and a log not how it is written: they come back so."""
    def line(x):
        try:
            return json.loads(x)
        except ValueError:
            return x
    return {p: json.loads(b) if p.endswith(".json") and not p.endswith("rule.json") else [line(x) for x in b.decode().splitlines()] if p.startswith(("orch/", "logs/"))
            else b for p, b in files(home).items()}


def settled(home, on):
    """A second import changes nothing, the store gives the same files next, and to take those in adds nothing."""
    n = counts(on)
    again()
    assert counts(on) == n
    was = meaning(home)
    back()
    now = meaning(home)
    assert sorted(p for p in set(was) | set(now) if was.get(p) != now.get(p) and p != "orch/reads.json") == []
    n = counts(on)
    assert "0 file(s) changed" in "\n".join(again())
    assert counts(on) == dict(n, events=n["events"] + 1)        # only that it was done


# --- the table -----------------------------------------------------------------------------------------------------------
def test_nothing_changed(home, on):
    back()
    n = counts(on)
    assert "0 file(s) changed" in "\n".join(again()) and store.enabled()
    assert counts(on) == dict(n, events=n["events"] + 1)
    settled(home, on)


def test_a_document_is_the_row_again(home, on):
    back()
    v, = one(on, f"SELECT version FROM tasks WHERE id = '{T}'")
    edit(home, f"tasks/{T}/task.json", lambda d: (d.update(title="By hand", new=[1]), d.pop("half")))
    edit(home, "eureka/goals/G-1/goal.json", lambda d: d.update(title="Goal two"))
    edit(home, "orch/status.json", lambda d: d.update({"pane 2": {"text": "new", "ts": AT}}))
    again()
    title, doc, w = one(on, f"SELECT title, doc, version FROM tasks WHERE id = '{T}'")
    assert title == "By hand" and doc["new"] == [1] and "half" not in doc and w == v + 1
    assert one(on, "SELECT title FROM goals WHERE id = 'G-1'")[0] == "Goal two"
    settled(home, on)


def test_a_text_is_a_new_revision(home, on):
    back()
    revs = f"SELECT array_agg(rev ORDER BY rev) FROM texts WHERE owner = '{T}' AND name LIKE 'spec%'"
    was, = one(on, revs)
    put(home, f"tasks/{T}/spec.md", "# another\n")
    again()
    assert one(on, revs)[0] == was + [was[-1] + 1]
    assert one(on, f"SELECT body FROM texts WHERE owner = '{T}' AND name LIKE 'spec%' ORDER BY rev DESC LIMIT 1")[0] == "# another\n"
    settled(home, on)


def test_a_book_and_logs_that_grew_give_their_new_lines(home, on):
    back()
    was, n = notes(on), counts(on)
    add(home, BOOK, f"\n## {AT} ve\nlater\n")
    add(home, day_file(home), json.dumps({"at": AT, "repo": on.repos["a"], "level": "info", "source": "claude", "by": "orchestrator", "msg": "one more",
                                         "kind": "milestone"}) + "\n")
    add(home, "mergeq/alpha/events.log", f"{AT} batch b9 begins\n")
    orch_comm.append("app:x", ["all"], "while it was off")
    add(home, "eureka/reqs/REQ-1/observations.jsonl", '\n{"a": 2}')
    again()
    now = notes(on)
    assert now[:len(was)] == was and "later" in "".join(now[len(was):])
    assert one(on, "SELECT count(*) FROM events WHERE text = 'one more'")[0] == 1
    assert counts(on)["messages"] == n["messages"] + 1
    settled(home, on)


def test_messages_that_rotated_are_the_same_messages(home, on):
    back()
    n = counts(on)["messages"]
    os.rename(home / "orch/messages.jsonl", home / "orch/messages-20261224.jsonl")
    orch_comm.append("app:x", ["all"], "in the new file")
    again()
    assert counts(on)["messages"] == n + 1
    settled(home, on)


def test_new_files_and_folders_that_are_gone(home, on):
    back()
    n, new = counts(on), "t1203-090000-new"
    put(home, f"tasks/{new}/task.json", {"id": new, "title": "New", "status": "done", "repo": on.repos["a"], "created": AT, "updated": AT, "jobs": [], "plan": P})
    put(home, f"tasks/{new}/spec.md", "# New\n")
    shutil.rmtree(home / f"tasks/{R}")
    shutil.rmtree(home / "jobs/j3")                             # as `cleanup` does
    again()
    assert one(on, f"SELECT plan_id FROM tasks WHERE id = '{new}'")[0] == P
    hidden, why = one(on, f"SELECT hidden_at, hidden_why FROM tasks WHERE id = '{R}'")
    assert hidden is not None and why == "forgotten"
    assert counts(on)["jobs"] == n["jobs"] and counts(on)["tasks"] == n["tasks"] + 1
    settled(home, on)
    assert not (home / "jobs/j3/meta.json").exists()


# --- what a person decides -----------------------------------------------------------------------------------------------
def test_an_old_line_that_changed_stops_and_names_the_file(home, on):
    back()
    (home / BOOK).write_text((home / BOOK).read_text().replace("yes", "perhaps") + f"\n## {AT} ve\nlater\n")
    n = counts(on)
    said = stops(on, "a line in it changed")
    assert BOOK in said and "--take" in said and "--keep" in said
    assert store_import.run(dry=True, take=[BOOK], say=lambda s: None) == 0 and counts(on) == n
    with pytest.raises(store.StoreError, match="a line in it changed"):
        store_import.run(dry=True, say=lambda s: None)


def test_take_adds_only_the_lines_the_store_does_not_have(home, on):
    back()
    mine = (home / BOOK).read_text().replace("yes", "perhaps") + f"\n## {AT} ve\nlater\n"
    (home / BOOK).write_text(mine)
    was = notes(on)
    again(take=[BOOK])
    now = notes(on)
    assert now[:len(was)] == was and "perhaps" in now[len(was)] and "later" in now[-1]
    assert "".join(now).count("not a time") == 1                 # an entry with nothing new but a blank line behind it is the same
    refs = [r[0] for r in on.admin("SELECT ref FROM notes WHERE owner = %(o)s AND book = 'decisions' ORDER BY id", {"o": T})]
    assert all(BOOK in r for r in refs[len(was):])              # marked: from this file
    said, = decisions(on)
    assert "--take" in said and BOOK in said
    n = counts(on)
    again()
    assert counts(on) == n
    assert (sorted(home.glob("before-store-*"))[-1] / BOOK).read_text() == mine
    back()                                                      # the next export has the old and the new lines, once each
    text = (home / BOOK).read_text()
    assert [text.count(x) for x in ("yes", "perhaps", "later")] == [1, 1, 1]
    again()
    assert notes(on) == now and len(decisions(on)) == 1


def test_take_of_a_log_and_of_messages(home, on):
    back()
    log, msgs = day_file(home), "orch/messages.jsonl"
    for p, old, new in ((log, "A stage is done", "A stage is redone"), (msgs, '"m3"', '"m3b"')):
        t = (home / p).read_text()
        assert old in t
        (home / p).write_text(t.replace(old, new, 1))
    stops(on, "a line in it changed")
    assert msgs in stops(on, "a line in it changed", take=[log])
    n = counts(on)
    again(take=[log, msgs])
    assert [one(on, f"SELECT count(*) FROM events WHERE text = '{x}'")[0] for x in ("A stage is done", "A stage is redone")] == [1, 1]
    assert counts(on)["messages"] == n["messages"] + 1
    m = counts(on)
    again()
    assert counts(on) == m


def test_a_message_that_changed_under_its_own_id_cannot_be_taken(home, on):
    """A message is one row, its id; the store's is not overwritten, and the file's is not dropped without a word."""
    back()
    p = home / "orch/messages.jsonl"
    p.write_text(p.read_text().replace("hello", "goodbye", 1))
    assert "--keep" in stops(on, "orch/messages.jsonl", take=["orch/messages.jsonl"])
    again(keep=["orch/messages.jsonl"])
    assert one(on, "SELECT count(*) FROM messages WHERE doc::text LIKE '%goodbye%'")[0] == 0


def test_keep_leaves_the_stores_rows(home, on):
    back()
    p, brief = f"tasks/{T}/task.json", "eureka/goals/G-1/brief.md"
    old = files(home)
    edit(home, p, lambda d: d.update(title="By hand"))
    os.chmod(home / brief, 0o600)
    (home / brief).write_text("# Other\n")
    mine = files(home)
    assert brief in stops(on, "locked text", keep=[p])
    said = stops(on, "locked text", keep=[p], take=[brief])     # it cannot be taken
    assert brief in said and "--keep" in said and "copy" in said and "adds" not in said
    again(keep=[p, brief])
    assert one(on, f"SELECT title FROM tasks WHERE id = '{T}'")[0] != "By hand"
    assert one(on, "SELECT count(*) FROM texts WHERE body = E'# Other\\n'")[0] == 0
    copy = sorted(home.glob("before-store-*"))[-1]
    for x in (p, brief):
        assert (copy / x).read_bytes() == mine[x]
        d, = [s for s in decisions(on) if x in s]
        assert all(hashlib.sha256(b).hexdigest() in d for b in (old[x], mine[x])), d
    n = counts(on)
    again()
    assert counts(on) == n
    back()
    now = files(home)
    assert now[brief] == old[brief] and now[p] == old[p]
    assert (home / brief).stat().st_mode & 0o222 == 0


def test_a_choice_that_fits_nothing_is_refused(home, on):
    back()
    spec = f"tasks/{T}/spec.md"
    stops(on, "no file that changed", keep=[BOOK])
    stops(on, "no file that changed", take=["nothing/here"])
    put(home, spec, "x")
    stops(on, "not both", take=[spec], keep=[spec])
    stops(on, "--take is for", take=[spec])                     # its change comes in without a choice
    again()
    with pytest.raises(store.StoreError, match="store off"):
        store_import.run(say=lambda s: None, keep=[BOOK])


def test_files_older_than_the_store_are_not_taken_in(home, on):
    """`store: off` set by hand, not by `store off`: the rows are newer than the files."""
    tasks.Task(config.home() / "tasks" / T).update(title="Newer")
    config.save({"store": "off"}, defaults=False)
    edit(home, f"tasks/{T}/task.json", lambda d: d.update(title="By hand"))
    stops(on, "not switched off")
    assert one(on, f"SELECT title FROM tasks WHERE id = '{T}'")[0] == "Newer"


# --- the commands on the files ---------------------------------------------------------------------------------------------
def test_the_commands_work_on_the_files_and_nothing_is_doubled_or_lost(home, on, tmp_path):
    back()
    n = counts(on)
    fake, project = tmp_path / "claude", tmp_path / "project"
    shutil.copy(HERE / "fake_claude.py", fake)
    fake.chmod(0o755)
    project.mkdir()
    mine = on.env()
    env = {k: mine[k] for k in ("PATH", "HOME", "LANG", "TMPDIR", "CCBRIDGE_HOME", "PYTHONPATH", "PYTHONUSERBASE") if k in mine}      # nothing of the session the suite runs in; the last: tests/childshim, no board
    env.update(CCBRIDGE_CLAUDE=str(fake), CCBRIDGE_NO_WINDOW="1", CCBRIDGE_NO_NOTIFY="1", CCBRIDGE_BEACON_HOME=str(HERE / "fake_beacon"),
               CCBRIDGE_BEACON_PYTHON=sys.executable, CCBRIDGE_BEACON_RUNS=str(tmp_path / "runs"), FAKE_BEACON_LOG=str(tmp_path / "beacon.jsonl"),
               FAKE_CLAUDE_ARGS=str(tmp_path / "args.jsonl"))

    def cc(*args):
        p = subprocess.run([*detach.PREFIX, sys.executable, "-m", "ccbridge", *named(args)], env=env, cwd=str(tmp_path), capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, (args, p.stdout, p.stderr)
        return p.stdout
    (tmp_path / "list.md").write_text("- [ ] P1: one\n")
    had = {p.name for p in (home / "tasks").iterdir()}, {p.name for p in (home / "jobs").iterdir()}
    cc("merge", "dequeue", T)
    cc("plan", "new", "--title", "A new plan", "--checklist", str(tmp_path / "list.md"))
    cc("task", "note", T, "said while it was off")
    cc("log", "--kind", "milestone", "--repo", on.repos["a"], "done while it was off")
    cc("orch", "msg", "all", "sent while it was off", "--as", "app:x")
    cc("run", "--cwd", str(project), "--prompt", "# Fix a.py")
    jid, = {p.name for p in (home / "jobs").iterdir()} - had[1]
    cc("wait", jid, "--timeout", "60", "--interval", "0.1")
    assert load(home, f"jobs/{jid}/meta.json")["status"] == "done"
    assert T not in [x["task"] for x in mergeq.read("alpha")["queue"]]
    plan, = {p.name for p in (home / "tasks").iterdir()} - had[0]
    again()
    assert one(on, f"SELECT title FROM tasks WHERE id = '{plan}'")[0] == "A new plan"
    assert one(on, f"SELECT state FROM jobs WHERE id = '{jid}'")[0] == "done"
    assert one(on, f"SELECT count(*) FROM notes WHERE owner = '{T}' AND body LIKE '%said while it was off%'")[0] == 1
    assert one(on, "SELECT count(*) FROM messages WHERE doc->>'text' = 'sent while it was off'")[0] == 1
    assert one(on, "SELECT count(*) FROM events WHERE text = 'done while it was off' AND kind = 'milestone'")[0] == 1
    assert one(on, f"SELECT count(*) FROM merge_queue WHERE task_id = '{T}'")[0] == 0
    got = counts(on)
    assert [got[t] - n[t] for t in ("tasks", "jobs", "messages")] == [1, 1, 1]
    tasks._switch["sig"] = None
    assert [m["text"] for m in orch_comm.inbox("pane 1")].count("sent while it was off") == 1
    logs.write("after", repo=on.repos["a"], kind="milestone", by="orchestrator")
    back()
    assert (home / "orch/messages.jsonl").read_text().count("sent while it was off") == 1
    assert "0 file(s) changed" in "\n".join(again())
    settled(home, on)
    left = board_http._servers(home)
    board_http.stop_board(home)
    assert not left, "a server of this test goes on"


# --- questions to Ve ---
@pytest.mark.parametrize("gone, left", [((), ["One?", "Two?"]), (("Q2",), ["One?"]), (("Q1",), ["Two?"]), (("Q1", "Q2"), [])])
def test_store_off_again_a_question_that_is_gone_leaves_the_others_open(home, on, tmp_path, monkeypatch, gone, left):
    """Twice: at the second import the rows are the first import's, or older ones."""
    monkeypatch.setattr(askq, "_pane_dir", lambda: None)
    t = tasks.new_task("two questions", repo=str(tmp_path), status="active")
    t.ask_ve("One?")
    t.ask_ve("Two?")

    def lines():
        return [r[0] for r in on.admin("SELECT text FROM events WHERE kind = 'needs-ve' AND closed_at IS NULL AND task_id = %(t)s ORDER BY text", {"t": t.id})]
    assert lines() == ["One?", "Two?"]
    back()
    for q in gone:
        askq.close(q, "withdrawn while the store was off")
    again()
    tasks._switch["sig"] = None
    askq_mark.settle()
    assert tasks.on() and lines() == left
    back()
    t.ask_ve("Three?")
    again()
    tasks._switch["sig"] = None
    assert tasks.on() and lines() == sorted([*left, "Three?"])
    back()
    askq.close(t.data["needs_ve"]["ids"][-1], "withdrawn while the store was off")      # not Q3: `settle` took the home's older question in
    again()
    tasks._switch["sig"] = None
    assert tasks.on() and lines() == left


# --- crashes ---------------------------------------------------------------------------------------------------------------
def child(on, step):
    store.close()
    return subprocess.run([*detach.PREFIX, sys.executable, str(HERE / "store_off_child.py"), step, "1", "import"], env=on.env(), capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("step", ("quiet", "copy", "load", "prove", "look again", "commit", "saved", "switch", "done"))
def test_a_kill_at_every_step_is_finished_by_the_same_command(home, on, step):
    back()
    edit(home, f"tasks/{T}/task.json", lambda d: d.update(title="By hand"))
    add(home, BOOK, f"\n## {AT} ve\nlater\n")
    n = counts(on)
    p = child(on, step)
    assert p.returncode == KILLED, p.stdout + p.stderr
    assert store_freeze.marker() is not None
    p = child(on, "")
    assert p.returncode == 0, p.stdout + p.stderr
    assert store.enabled() and store_freeze.marker() is None
    assert one(on, f"SELECT title FROM tasks WHERE id = '{T}'")[0] == "By hand" and "".join(notes(on)).count("later") == 1
    assert counts(on)["notes"] == n["notes"] + 1


def test_an_abort_after_a_kill_leaves_the_store_off(home, on):
    back()
    edit(home, f"tasks/{T}/task.json", lambda d: d.update(title="By hand"))
    was = files(home)
    assert child(on, "prove").returncode == KILLED
    store_import.abort(say=lambda s: None)
    assert not store.enabled() and store_freeze.marker() is None and files(home) == was
    again()
    assert one(on, f"SELECT title FROM tasks WHERE id = '{T}'")[0] == "By hand"
