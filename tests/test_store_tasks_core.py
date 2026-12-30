# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 5, step 5a): a task and a plan are made, read, changed and appended to through the functions of
`tasks.py`, from the tables alone; each change has its event and its person in the same transaction. Two processes, a server that is down:
test_store_tasks_race.py; plans, reviews, owners: test_store_tasks_plans.py."""
import json
import re
import os
import pwd
import subprocess
from unittest import mock

import pytest

import store_both
from ccbridge import (box, config, orch_base, orch_ident, orch_tasks, store, store_intake, store_people, store_plans, store_tasks, tasks,
                      watch_round)

ME = pwd.getpwuid(os.getuid()).pw_name


@pytest.fixture
def on(store_db, tmp_path, monkeypatch):
    (tmp_path / "store-home" / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)            # the suite may run below a job's runner
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    monkeypatch.setattr(orch_ident, "identity", lambda: "repo/p1")
    store_tasks._passed.clear()
    yield store_db
    store_tasks._passed.clear()


def table(db, name, columns="*", where="true"):
    return db.admin(f"SELECT {columns} FROM {name} WHERE {where}")


def whole(db):
    """Everything a change of a task could touch."""
    return [db.admin(f"SELECT to_jsonb(t)::text FROM {n} t ORDER BY 1") for n in ("tasks", "texts", "notes", "decisions", "findings", "events")]


def events(db, t=None):
    return db.admin("SELECT kind, from_role, text, person FROM events WHERE %s::text IS NULL OR task_id = %s ORDER BY id", (t and t.id, t and t.id))


def test_store_tasks_core_a_new_task_is_rows_and_no_file(on, tmp_path):
    t = tasks.new_task("Fix the parser", repo=str(tmp_path), mode="beacon", beacon_run="/runs/x")
    left = [f.name for f in t.dir.iterdir()]
    assert left == []                                                               # the folder claims the id, nothing in it
    assert table(on, "tasks", "id, kind, title, state, owner, beacon_run, person, version") == [
        (t.id, "task", "Fix the parser", "new", "repo/p1", "/runs/x", "ve", 1)]
    assert table(on, "tasks", "repo") == table(on, "repos", "key")
    d = t.data
    assert (d["id"], d["title"], d["status"], d["jobs"], d["owner"]) == (t.id, "Fix the parser", "new", [], "repo/p1")
    assert t.read("decisions.md") == f"# decisions — Fix the parser ({t.id})\n"
    assert events(on) == [("created", "orchestrator", "task created: Fix the parser", "ve"),
                          ("handover", "orchestrator", "Fix the parser: default (nothing named one: Claude Code's own default)", "ve")]
    assert [x.id for x in tasks.all_tasks()] == [t.id] and tasks.resolve(t.id).id == t.id
    with pytest.raises(FileExistsError):
        tasks.new_task("again", task_id=t.id)
    assert len(table(on, "tasks")) == 1


def test_store_tasks_core_same_document_as_the_files(on, tmp_path, monkeypatch):
    """The same calls, once on files and once on the store, end in the same document and the same books."""
    out = []
    for setting in ("off", "on"):
        home = tmp_path / "store-home"
        (home / "config.json").write_text('{"store": "%s"}' % setting, encoding="utf-8")
        with monkeypatch.context() as m:
            m.setattr("ccbridge.jobs.now_iso", lambda: "2026-12-25T10:00:00+0100")
            m.setattr("ccbridge.askq_file.now_iso", lambda: "2026-12-25T10:00:00+0100")
            m.setattr("time.time", lambda: 1.0e9)
            m.setattr("ccbridge.orch_trigger.attribution", lambda: "pane=-")
            t = tasks.new_task("Ünïcode · one", task_id=f"same-{setting}", repo=str(tmp_path), n=1.5, deep={"b": [1, None], "a": True})
            t.write("spec.md", "the spec\n")
            t.append("spec.md", "\n## Round 1\nmore")
            t.update(status="active", n=2)
            t.update(lambda d: d["deep"].pop("a"))
            t.add_job(mock.Mock(id="j1"))
            t.note("half way")
            t.log_decision("hold", t.id, "holds: x", "it needs it")
            t.ask_ve("Push it?")
            out.append([re.sub(r"\bQ[12]\b", "Q", str(x).replace(t.id, "ID")) for x in (json.dumps(t.data, sort_keys=True), t.read("spec.md"), t.read("decisions.md"),
                                                             t.read("progress.md"), t.read("checklist.md", "none"))])
    for a, b in zip(*out):
        assert a == b


def test_store_tasks_core_every_change_writes_its_event_and_person(on):
    t = tasks.new_task("one")
    seen = len(events(on))
    for change in (lambda: t.update(note="x"), lambda: t.update(status="queued"), lambda: t.append("spec.md", "round"),
                   lambda: t.write("checklist.md", "- a"), lambda: t.append("progress.md", "went well"), lambda: t.log_decision("hold", t.id, "x", "y"),
                   lambda: t.ask_ve("Really?"), lambda: store_plans.set_need(t, {"tree": "a"}),
                   lambda: store_plans.mark(t, {"P1": {"kind": "build", "req": None, "reason": None, "at": "2026-12-25T10:00:00+01:00"}}),
                   lambda: store_plans.hide(t, "forgotten"), lambda: store_plans.show(t)):
        before = table(on, "tasks", "version")[0][0], len(table(on, "texts")) + len(table(on, "notes")) + len(table(on, "decisions"))
        change()
        after = table(on, "tasks", "version")[0][0], len(table(on, "texts")) + len(table(on, "notes")) + len(table(on, "decisions"))
        assert after != before
        new = events(on)[seen:]
        assert new and all(e[3] == "ve" or e[0] == "needs-ve" for e in new), new
        seen += len(new)
    assert ("state", "orchestrator", "one: new -> queued", "ve") in events(on)


@pytest.mark.parametrize("change", ["update", "append", "write", "mark", "new"])
def test_store_tasks_core_no_event_no_change(on, monkeypatch, change):
    """The event is part of the transaction: when it cannot be written, nothing is."""
    t = tasks.new_task("one", status="active")
    before = whole(on)
    folders = sorted(os.listdir(config.tasks_dir()))
    monkeypatch.setattr(store_tasks, "event", mock.Mock(side_effect=store.StoreError("no")))
    with pytest.raises(store.StoreError):
        {"update": lambda: t.update(x=1), "append": lambda: t.append("progress.md", "x"), "write": lambda: t.write("spec.md", "x"),
         "mark": lambda: store_plans.mark(t, {"P1": {"kind": "build", "req": None, "reason": None, "at": "2026-12-25T10:00:00+01:00"}}),
         "new": lambda: tasks.new_task("two")}[change]()
    assert whole(on) == before and sorted(os.listdir(config.tasks_dir())) == folders


def test_store_tasks_core_together_is_all_or_nothing(on):
    a, b = tasks.new_task("a"), tasks.new_task("b")
    before = whole(on)
    with pytest.raises(KeyError):
        with tasks.together([a, b]):
            a.update(x=1)
            assert a.data["x"] == 1                                                 # its own changes are seen inside
            b.append("progress.md", "noted")
            raise KeyError("stop")
    assert whole(on) == before and "x" not in a.data                                # and nothing of it was kept in memory
    with tasks.together([a, b]):
        a.update(x=1)
        b.append("progress.md", "noted")
    assert a.data["x"] == 1 and "noted" in b.read("progress.md")


def test_store_tasks_core_data_is_the_callers_own_and_never_old(on):
    t = tasks.new_task("one", deep={"n": 1})
    t.data["deep"]["n"] = 7                                                         # not a change of the task
    assert t.data["deep"]["n"] == 1
    on.admin("UPDATE tasks SET doc = jsonb_set(doc, '{deep,n}', '2'), version = version + 1")      # another process
    assert t.data["deep"]["n"] == 2 and tasks.Task(config.tasks_dir() / "no-such").data == {}


def test_store_tasks_core_an_end_closes_what_waited(on):
    t = tasks.new_task("one", status="active")
    t.ask_ve("Push it?")
    t.ask_ve("Push it now?")
    assert table(on, "events", "text, closed_at IS NULL", "kind = 'needs-ve' ORDER BY id") == [("Push it?", True), ("Push it now?", True)]
    t.update(status="done")
    assert table(on, "tasks", "ended IS NOT NULL") == [(True,)]
    assert table(on, "events", "closed_by", "kind = 'needs-ve'") == [("ended",), ("ended",)]
    t.update(status="active")
    assert table(on, "tasks", "ended") == [(None,)]


def test_store_tasks_core_a_text_as_a_file_is_a_copy_for_the_moment(on):
    t = tasks.new_task("one")
    t.write("checklist.md", "- P1: a\n")
    with t.as_file("checklist.md") as path:
        with open(path, encoding="utf-8") as fh:
            assert fh.read() == "- P1: a\n"
        assert not path.startswith(str(config.home()))
    assert not os.path.exists(path) and not os.path.exists(os.path.dirname(path))
    with t.as_file("spec.md") as path:                                              # none written: no file, as before
        assert not os.path.exists(path)


def test_store_tasks_core_a_draft_that_ends_early_leaves_nothing(on):
    undone = []
    with pytest.raises(KeyError):
        t = tasks.new_task("one", draft=True)
        with t.drafting(lambda: undone.append(1)):
            t.update(status="active")
            t.write("spec.md", "x")
            assert t.data["status"] == "active" and t.read("spec.md") == "x"
            assert table(on, "tasks") == [] and tasks.all_tasks() == []
            raise KeyError("beacon did not start")
    assert undone and not t.dir.exists() and table(on, "tasks") == [] and table(on, "events") == []


def test_store_tasks_core_a_worker_is_refused(on, monkeypatch):
    t = tasks.new_task("one")
    before = whole(on)

    def no():
        raise orch_base.OrchestratorError("refused: inside a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", no)
    store_tasks._passed.clear()
    for change in (lambda: t.update(x=1), lambda: t.append("progress.md", "x"), lambda: t.write("spec.md", "x"), lambda: tasks.new_task("two")):
        with pytest.raises(orch_base.OrchestratorError):
            change()
    assert whole(on) == before and os.listdir(config.tasks_dir()) == [t.id]


# --- two people --------------------------------------------------------------------------------------------------------
@pytest.fixture
def bo(on):
    """This process is Bo's; what was made before is Ve's. -> a function that says whose account it is."""
    on.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', 'x-bo', 2)")

    def be(who):
        on.admin("UPDATE people SET account = 'x-' || id")
        on.admin("UPDATE people SET account = %s WHERE id = %s", (ME, who))
    be("ve")
    return be


def open_lines(db):
    return {text: ident for ident, text in db.admin("SELECT id, text FROM events WHERE kind = 'needs-ve' AND closed_at IS NULL")}


def test_store_tasks_core_done_closes_only_ones_own_plans_line(on, bo):
    p = tasks.new_task("plan", mode="plan", status="active")
    t = tasks.new_task("task", plan=p.id, status="active")
    p.ask_ve("Which way?")
    t.ask_ve("Push it?")
    neither = store_intake_line(on, "Top up the account")
    bo("bo")
    before = whole(on)
    for text in ("Which way?", "Push it?"):
        with pytest.raises(store.StoreError, match="is Ve's: only Ve closes it"):
            store_intake.done(open_lines(on)[text], "bo")
    assert whole(on) == before
    assert store_intake.done(neither, "bo") == ("Top up the account", True)         # names neither: both may
    with store.Writer("bo").transaction() as tx:                                    # the plan changes hands: its lines go along
        assert store_people.give(tx, p.id, "bo", "bo") is not False
    push = open_lines(on)["Push it?"]
    assert store_intake.done(push, "bo") == ("Push it?", True)
    assert "needs_ve" not in t.data and p.data["needs_ve"]["question"] == "Which way?"
    assert store_intake.done(push, "bo") == ("Push it?", False)
    bo("ve")
    with pytest.raises(store.StoreError, match="is Bo's: only Bo closes it"):
        store_intake.done(open_lines(on)["Which way?"], "ve")


def store_intake_line(db, text):
    return db.admin("INSERT INTO events (kind, actor, from_role, text, person, trust) VALUES ('needs-ve', 'x', 'orchestrator', %s, 've', 'orchestrator') RETURNING id", (text,))[0][0]


def test_store_tasks_core_done_of_an_old_line_keeps_the_new_question(on):
    t = tasks.new_task("task", status="active")
    t.ask_ve("Push it?")
    old = open_lines(on)["Push it?"]
    t.ask_ve("Delete it?")
    assert store_intake.done(old, "ve") == ("Push it?", True) and store_intake.done(old, "ve") == ("Push it?", False)
    assert t.data["needs_ve"]["question"] == "Delete it?" and list(open_lines(on)) == ["Delete it?"]


def test_store_tasks_core_a_plans_task_belongs_to_the_plans_owner(on, bo):
    p = tasks.new_task("plan", mode="plan", status="active")
    bo("bo")
    t = tasks.new_task("task", plan=p.id)
    own = tasks.new_task("alone")
    rev = tasks.new_task("review", review_of=t.id)
    assert dict(table(on, "tasks", "id, person")) == {p.id: "ve", t.id: "ve", own.id: "bo", rev.id: "ve"}
    assert events(on, t)[0][3] == "bo"                                              # who did it


def test_store_tasks_core_anothers_private_repository_is_closed(on, bo, tmp_path):
    t = tasks.new_task("task", repo=str(tmp_path), status="active")
    on.admin("UPDATE repos SET person = 've'")
    bo("bo")
    before = whole(on)
    for change in (lambda: t.update(x=1), lambda: t.append("progress.md", "x"), lambda: tasks.new_task("mine", repo=str(tmp_path))):
        with pytest.raises(store.StoreError, match="private .*nothing was changed|nothing was changed.*private"):
            change()
    assert whole(on) == before
    bo("ve")
    t.update(x=1)
    assert t.data["x"] == 1


def test_store_tasks_core_anothers_private_repository_is_on_no_list(on, bo, tmp_path):
    """Neither outside a round nor in one, and his `tick` has nothing of it to change. `Task.data` by id stays open, as for a hidden row."""
    (tmp_path / "r").mkdir()
    t = tasks.new_task("private work", repo=str(tmp_path / "r"), mode="beacon", status="active")
    free, none = tasks.new_task("shared work", repo=str(tmp_path)), tasks.new_task("no repository")
    on.admin("UPDATE repos SET person = 've' WHERE key = (SELECT repo FROM tasks WHERE id = %s)", (t.id,))

    def lists():
        with store_tasks.transaction():
            inside = {x.id for x in tasks.all_tasks()}
        with watch_round.one():
            assert {x.id for x in tasks.all_tasks()} == inside
        assert {x.id for x in tasks.all_tasks()} == inside
        return inside
    assert lists() == {t.id, free.id, none.id}
    bo("bo")
    assert lists() == {free.id, none.id} and t.data["title"] == "private work"
    with pytest.raises(LookupError):
        tasks.resolve(t.id)


def git(repo, *a):
    return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", *a], cwd=repo, check=True, capture_output=True, text=True).stdout


def test_store_tasks_core_an_undone_task_leaves_an_older_branch(on, tmp_path, monkeypatch):
    """The store fails when the task is to be saved: only the worktree and branch this call made are taken back."""
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "commit", "-q", "--allow-empty", "-m", "one")
    git(r, "checkout", "-q", "-b", "ccbridge/t-old")
    git(r, "commit", "-q", "--allow-empty", "-m", "old work, merged nowhere")
    git(r, "checkout", "-q", "main")
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("/nonexistent/b", "py"))
    monkeypatch.setattr(store_tasks, "save", mock.Mock(side_effect=store.Down("the store is down")))
    cfg = dict(config.load(), worktrees_dir=str(tmp_path / "wt"))
    for tid in ("t-old", "t-new"):                          # the first gets no worktree: its branch is there already
        with pytest.raises(store.Down):
            orch_tasks.create_task(cfg, str(r), "x", "spec", "- [ ] a", worktree_mode="yes", task_id=tid, start=False)
    assert git(r, "branch", "--format=%(refname:short)").split() == ["ccbridge/t-old", "main"]
    assert git(r, "worktree", "list").count("\n") == 1 and not (config.tasks_dir() / "t-old").exists()


def test_store_tasks_core_an_undone_task_takes_back_what_a_failing_hook_left(on, tmp_path, monkeypatch):
    """Git makes branch and worktree, then fails with the repository's post-checkout hook; the task cannot be saved either."""
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "commit", "-q", "--allow-empty", "-m", "one")
    hook = r / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho ran >> '{tmp_path}/ran'\nexit 1\n")
    hook.chmod(0o755)
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("/nonexistent/b", "py"))
    monkeypatch.setattr(store_tasks, "save", mock.Mock(side_effect=store.Down("the store is down")))
    cfg = dict(config.load(), worktrees_dir=str(tmp_path / "wt"))
    with pytest.raises(store.Down):
        orch_tasks.create_task(cfg, str(r), "x", "spec", "- [ ] a", worktree_mode="yes", task_id="t-new", start=False)
    assert (tmp_path / "ran").exists()
    assert git(r, "branch", "--format=%(refname:short)").split() == ["main"]
    assert git(r, "worktree", "list").count("\n") == 1 and not (tmp_path / "wt" / "t-new").exists()


@pytest.mark.parametrize("there", ["worktree", "folder", "same name, ref gone"])
def test_store_tasks_core_an_undone_task_leaves_an_older_worktree(on, tmp_path, monkeypatch, there):
    """The new worktree's path is taken: git makes the branch, then fails. Only that branch is taken back, and the store's error is
    the one that is told."""
    r, older = tmp_path / "r", tmp_path / "wt" / "t-old"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "commit", "-q", "--allow-empty", "-m", "one")
    if there == "worktree":
        git(r, "worktree", "add", "-q", "-b", "ves-own", str(older))
    elif there != "folder":                                 # an older one on the task's own branch name; somebody deleted the ref
        git(r, "worktree", "add", "-q", "-b", "ccbridge/t-old", str(older))
        git(r, "update-ref", "-d", "refs/heads/ccbridge/t-old")
    else:
        older.mkdir(parents=True)
    (older / "unsaved.txt").write_text("Ve's work")
    before = git(r, "worktree", "list"), git(r, "branch", "--format=%(refname:short)")
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("/nonexistent/b", "py"))
    monkeypatch.setattr(store_tasks, "save", mock.Mock(side_effect=store.Down("the store is down")))
    cfg = dict(config.load(), worktrees_dir=str(tmp_path / "wt"))
    with pytest.raises(store.Down):
        orch_tasks.create_task(cfg, str(r), "x", "spec", "- [ ] a", worktree_mode="yes", task_id="t-old", start=False)
    assert (older / "unsaved.txt").read_text() == "Ve's work"
    assert (git(r, "worktree", "list"), git(r, "branch", "--format=%(refname:short)")) == before


class TestStoreTasksCoreAskVe(store_both.StoreOn, __import__("test_ask_ve").AskVe):
    """`task ask-ve` as a command. The board reads the files until step 4; the store's own tests lock rows, not files."""
    test_ask_ve_reaches_the_board_as_ve = test_ask_ve_under_the_task_flock = None
