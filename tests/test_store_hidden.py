# -*- coding: utf-8 -*-
"""`repo forget` / `repo delete` / `repo restore` and the undone start, with config `store` "off" and "on" (docs/design/STORE.md 2, the row
`repo forget`; step 5b): the rows are hidden before a folder moves, a run that died is finished by the same command, a manifest that was edited
is refused. Every home, repository and Trash here is the test's own."""
import json
import os
import pwd
import shlex
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

import store_both
import store_cluster
from ccbridge import (cli, config, orch_base, orch_reqtasks, store, store_plans, store_tasks, tasks, termback, termdelete, termforget,
                      termguard, termrename, termrepos)
from mac_only import mac_branch
from timing_gate import sitecustomize

ROOT = Path(__file__).resolve().parent.parent
CHILD = """import os
from ccbridge import box, orch_base, store_plans, termdelete, termforget
orch_base.refuse_inside_worker = lambda *a, **k: None
box.on = lambda cfg=None: False
real, n = termdelete._rename_excl, [0]
def dies(at):
    def move(a, b):
        n[0] += 1
        os._exit(9) if n[0] == at else real(a, b)
    termdelete._rename_excl = move
"""


class World:
    def __init__(self, tmp, db):
        self.tmp, self.db, self.trash = tmp, db, tmp / "data" / "Trash"
        cfg = config.load()
        self.runs, self.wts = Path(cfg["beacon_runs"]), Path(cfg["worktrees_dir"])
        self.gone = str(tmp / "w" / "gone-repo")

    def dossier(self, tid, repo, status="done"):
        t = tasks.new_task(tid, task_id=tid, repo=repo, beacon_run=str(self.runs / tid))
        t.update(status=status, jobs=[f"j-{tid}"])
        for d in (self.runs / tid, self.wts / tid, config.jobs_dir() / f"j-{tid}"):
            d.mkdir(parents=True)
            (d / "f.txt").write_text(tid)
        (config.jobs_dir() / f"j-{tid}" / "meta.json").write_text(json.dumps({"task": tid, "status": "done"}))
        return t

    def repo(self):
        path = termrepos.create(str(self.tmp / "w"))["path"]
        (Path(path) / "mine.txt").write_text("Ve's work")
        return path

    def files(self):
        """Every file of the places a forget or a delete takes from, with its text."""
        out = {}
        for root in (config.tasks_dir(), config.jobs_dir(), self.runs, self.wts, self.tmp / "w"):
            for p in sorted(root.rglob("*")):
                out[str(p)] = p.read_bytes() if p.is_file() else None
        return out

    def listed(self):
        return [t.id for t in tasks.all_tasks()]

    def child(self, code):
        """`code` in a process of its own, which dies in it."""
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([sitecustomize.HERE, str(ROOT)]), PYTHONDONTWRITEBYTECODE="1")
        if self.db:
            env[sitecustomize.STORE_ENV] = store_cluster.client()
        p = subprocess.run([sys.executable, "-c", CHILD + code], env=env, capture_output=True, text=True, cwd=str(self.tmp), timeout=60)
        assert p.returncode == 9, p.stderr


@pytest.fixture(params=store_both.BOTH)
def w(request, tmp_path, monkeypatch):
    if request.param != "files":
        store_cluster.client()
    home = tmp_path / "h"
    for d in (home, tmp_path / "w", tmp_path / "data"):
        d.mkdir(mode=0o700)
    for k, v in {"CCBRIDGE_HOME": str(home), "HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "data"),
                 "CLAUDE_CONFIG_DIR": str(tmp_path / "cl")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CCBRIDGE_TERM_PANE", raising=False)
    (home / "config.json").write_text(json.dumps({"beacon_runs": str(tmp_path / "runs"), "worktrees_dir": str(tmp_path / "wts")}))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    store_tasks._passed.clear()
    with store_both.setting(request.param, str(home)) as db:
        yield World(tmp_path, db)
    store_tasks._passed.clear()


@pytest.fixture
def on(w):
    if w.db is None:
        pytest.skip("only the store has it")
    return w


def forget(w):
    return termforget.forget(w.gone, confirm_name="gone-repo")


def delete(path, **kw):
    return termdelete.delete(path, confirm_name="new-repository", **kw)


def manifest(r):
    return os.path.join(r["trashed_to"] if "moved" in r else r["history_trashed_to"], "manifest.json")


def hidden(w):
    return dict(w.db.admin("SELECT id, hidden_why FROM tasks WHERE hidden_at IS NOT NULL")) if w.db else {}


# --- there and back ---------------------------------------------------------------------------------------------------
def test_store_forget_and_restore(w):
    w.dossier("t-1", w.gone), w.dossier("t-2", w.gone, "abandoned"), w.dossier("t-3", str(w.tmp / "w" / "other"))
    before = w.files()
    r = forget(w)
    assert r["moved"] == 8 and w.listed() == ["t-3"]
    if w.db:
        assert hidden(w) == {"t-1": "forgotten", "t-2": "forgotten"}
        assert w.db.admin("SELECT task_id, person FROM events WHERE text LIKE '%hidden (forgotten)' ORDER BY 1") == [("t-1", "ve"), ("t-2", "ve")]
    with pytest.raises(ValueError, match="nothing to remove"):
        forget(w)
    back = termback.restore(manifest(r))
    assert (back["moved"], back["shown"], back["notes"]) == (8, 2, []) and w.files() == before and w.listed() == ["t-1", "t-2", "t-3"]
    assert hidden(w) == {}
    with pytest.raises(ValueError, match="was restored before"):
        termback.restore(manifest(r))


def test_store_delete_and_restore(w):
    path = w.repo()
    w.dossier("t-1", path)
    before, rows = w.files(), [x["path"] for x in termrepos.registered()]
    notes = termrepos.term_dir() / "sessions.json"
    notes.write_text(json.dumps({f"{path}#1": "sid-a"}))
    r = delete(path)
    assert r["history_error"] is None and not os.path.exists(path) and w.listed() == [] and termrepos.registered() == []
    assert Path(r["trashed_to"]).parent == w.trash / "files" and (w.trash / "info" / "new-repository.trashinfo").exists()
    termback.restore(manifest(r))
    assert w.files() == before and w.listed() == ["t-1"] and [x["path"] for x in termrepos.registered()] == rows
    assert not (w.trash / "info" / "new-repository.trashinfo").exists() and json.loads(notes.read_text()) == {f"{path}#1": "sid-a"}


def test_store_restore_an_older_manifest(w):
    """One that the ccbridge before this step wrote: no planned moves, no list of tasks."""
    w.dossier("t-1", w.gone)
    before, r = w.files(), forget(w)
    doc = json.loads(Path(manifest(r)).read_text())
    Path(manifest(r)).write_text(json.dumps({k: doc[k] for k in ("repo", "created", "moved", "failed", "skipped")}))
    if w.db:                                                # its tasks were files, which nobody reads now
        with pytest.raises(ValueError, match="written with config store=off, which is on now"):
            termback.restore(manifest(r))
        assert w.listed() == []
    else:
        termback.restore(manifest(r))
        assert w.files() == before


def test_store_forget_and_restore_with_the_macos_trash(w):
    """The Mac's branch of the code on this system; a real Mac: untested."""
    w.dossier("t-1", w.gone)
    before = w.files()
    with mac_branch(termforget, termback, termdelete):
        r = forget(w)
        assert Path(r["trashed_to"]).parent == w.tmp / ".Trash"
        termback.restore(manifest(r))
    assert w.files() == before and w.listed() == ["t-1"]


def test_store_restore_a_repository_of_the_scratch_folder(w):
    """`repo delete` takes one there, so its manifest brings it back; the rest of ccbridge's home stays refused."""
    up = config.home() / "scratch"
    up.mkdir()
    path = termrepos.create(str(up))["path"]
    w.dossier("t-1", path)
    before, mine = w.files(), sorted(str(p) for p in Path(path).rglob("*"))
    r = delete(path)
    assert r["history_error"] is None and not os.path.exists(path)
    git, aside = Path(r["trashed_to"], ".git"), Path(r["trashed_to"], "x")
    git.rename(aside)                                       # no repository any more: nothing goes into ccbridge's home
    with pytest.raises(ValueError, match="lies inside ccbridge's home"):
        termback.restore(manifest(r))
    aside.rename(git)
    termback.restore(manifest(r))
    assert sorted(str(p) for p in Path(path).rglob("*")) == mine and w.files() == before and w.listed() == ["t-1"]
    for bad in (up, up / "orchestrator" / "x", config.home() / "x"):
        assert "ccbridge's home" in termguard.path_refusal(str(bad), lies=path)


# --- a run that died --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("at", [1, 2, 6])
def test_store_forget_that_died_is_finished_by_the_same_command(w, at):
    w.dossier("t-1", w.gone), w.dossier("t-2", w.gone)
    before = w.files()
    w.child(f"dies({at})\ntermforget.forget({w.gone!r}, confirm_name='gone-repo')")
    if w.db:
        assert hidden(w) == {"t-1": "forgotten", "t-2": "forgotten"} and w.listed() == []       # before the first folder
        assert forget(w)["moved"] == 8 - (at - 1) and not any("t-1" in p or "t-2" in p for p in w.files())
    for m in sorted((w.trash / "files").glob("ccbridge history */manifest.json")):              # one manifest per run
        termback.restore(str(m))
    assert w.files() == before and w.listed() == ["t-1", "t-2"] and hidden(w) == {}


def test_store_restore_that_died_is_finished_by_the_same_command(w):
    w.dossier("t-1", w.gone), w.dossier("t-2", w.gone)
    before, m = w.files(), manifest(forget(w))
    w.child(f"from ccbridge import termback\ndies(4)\ntermback.restore({m!r})")
    assert w.db is None or w.listed() == []
    termback.restore(m)
    assert w.files() == before and w.listed() == ["t-1", "t-2"]


@pytest.mark.parametrize("where", ["before", "after"])
def test_store_delete_that_died_is_finished_by_the_same_command(on, where):
    """Before / after the repository's folder went to the Trash."""
    w, path = on, on.repo()
    w.dossier("t-1", path)
    first = "" if where == "before" else "go(real), "
    w.child(f"go = termforget.linux_trash\ntermforget.linux_trash = lambda real: ({first}os._exit(9))\n"
            f"termdelete.delete({path!r}, confirm_name='new-repository')")
    assert hidden(w) == {"t-1": "forgotten"} and os.path.exists(path) == (where == "before")
    with pytest.raises(ValueError, match="type the folder's name"):
        termdelete.delete(path, confirm_name="other")
    r = delete(path if where == "before" else "new-repository")
    assert r["history_error"] is None and not os.path.exists(path) and w.listed() == [] and hidden(w) == {"t-1": "forgotten"}
    assert not (config.tasks_dir() / "t-1").exists() and not (w.wts / "t-1").exists()


def test_store_delete_by_name_prefers_the_repository_that_is_there(on):
    w, live = on, on.repo()
    gone = str(w.tmp / "elsewhere" / "new-repository")
    w.dossier("t-live", live), w.dossier("t-old", gone)
    w.child(f"dies(2)\ntermforget.forget({gone!r}, confirm_name='new-repository')")
    left = [p for p in w.files() if "t-old" in p]
    assert left and termforget.left_repo("new-repository") == gone
    r = delete("new-repository")
    assert r["path"] == live and not os.path.exists(live) and [p for p in w.files() if "t-old" in p] == left
    assert delete("new-repository")["path"] == gone and not [p for p in w.files() if "t-old" in p]       # now the name means the other one


@pytest.mark.parametrize("known", [False, True])
def test_store_delete_by_name_again_ignores_a_folder_of_the_current_directory(on, monkeypatch, known):
    """./NAME is a plain folder, or a repository some old task used."""
    w, path = on, on.repo()
    other = w.tmp / "new-repository"                        # the child runs in w.tmp
    other.mkdir()
    w.dossier("t-1", path)
    if known:
        w.dossier("t-other", str(other))
    monkeypatch.chdir(w.tmp)
    w.child("go = termforget.linux_trash\ntermforget.linux_trash = lambda real: (go(real), os._exit(9))\n"
            "termdelete.delete('new-repository', confirm_name='new-repository')")
    assert not os.path.exists(path) and hidden(w) == {"t-1": "forgotten"}
    r = delete("new-repository")
    assert r["path"] == path and r["history_error"] is None and other.is_dir()
    assert not (config.tasks_dir() / "t-1").exists() and w.listed() == (["t-other"] if known else [])


def test_store_delete_by_a_name_several_left_overs_have_is_refused(on, monkeypatch):
    w, gone = on, [str(on.tmp / d / "new-repository") for d in ("a", "b")]
    other = w.tmp / "new-repository"
    other.mkdir()
    w.dossier("t-0", gone[0]), w.dossier("t-1", gone[1]), w.dossier("t-other", str(other))
    monkeypatch.chdir(w.tmp)
    for g in gone:
        w.child(f"dies(2)\ntermforget.forget({g!r}, confirm_name='new-repository')")
    before = w.files()
    with pytest.raises(ValueError, match="2 repositories named 'new-repository'.*give the path"):
        delete("new-repository")
    assert w.files() == before and other.is_dir()
    assert [delete(g)["path"] for g in gone] == gone and w.listed() == ["t-other"]


def test_store_delete_that_died_before_the_move_is_rolled_back_by_a_listing(w):
    path = w.repo()
    w.dossier("t-1", path)
    w.child(f"termforget.linux_trash = lambda real: os._exit(9)\ntermdelete.delete({path!r}, confirm_name='new-repository')")
    if w.db:
        with mock.patch.object(store_tasks, "_writer", side_effect=store.Down("the store is down")):
            termrepos.extra_repos()
        assert w.listed() == []                             # tried again by the next one
    assert [r["path"] for r in termrepos.extra_repos()] == [path] and w.listed() == ["t-1"] and hidden(w) == {}


def test_store_add_after_a_delete_that_died_keeps_the_repository_on_the_list(w, capsys):
    """The dead delete is finished first: it would take the new repository of that path off the list again."""
    path = w.repo()
    w.dossier("t-1", path)
    w.child("go = termforget.linux_trash\ntermforget.linux_trash = lambda real: (go(real), os._exit(9))\n"
            f"termdelete.delete({path!r}, confirm_name='new-repository')")
    subprocess.run(["git", "init", "-q", path], check=True)
    assert cli.main(["repo", "add", path]) == 0
    assert capsys.readouterr().out == f"added new-repository: {path}\n"
    assert [r["path"] for r in termrepos.extra_repos()] == [path]
    if w.db:
        assert w.listed() == [] and hidden(w) == {"t-1": "forgotten"}


# --- nothing moved -----------------------------------------------------------------------------------------------------
def test_store_delete_that_failed_shows_its_tasks_again(w):
    path = w.repo()
    w.dossier("t-1", path)
    before = w.files()
    with pytest.raises(ValueError, match="the folder is still at"):
        delete(path, mover=mock.Mock(side_effect=OSError("no")))
    assert w.files() == before and w.listed() == ["t-1"] and hidden(w) == {}


def test_store_delete_that_failed_with_the_store_away_shows_its_tasks_later(on):
    """In a process that lives on, as the board server does: the next listing tries again, and the record from before is back."""
    w, path = on, on.repo()
    w.dossier("t-1", path)
    termrepos.set_status(path, state="failed", reason="x")
    before, was = w.files(), termrepos._read_status()
    with mock.patch.object(store_plans, "unforget", side_effect=store.Down("the store is down")):
        with pytest.raises(ValueError, match="the folder is still at"):
            delete(path, mover=mock.Mock(side_effect=OSError("the Trash is full")))
        termrepos.extra_repos()
        assert w.listed() == [] and hidden(w) == {"t-1": "forgotten"}
    assert [r["path"] for r in termrepos.extra_repos()] == [path]
    assert w.listed() == ["t-1"] and hidden(w) == {} and w.files() == before and termrepos._read_status() == was
    assert delete(path)["history_error"] is None


def failed_delete(w, path):
    """The move fails, and the store is away when the rows should be shown again."""
    with mock.patch.object(store_plans, "unforget", side_effect=store.Down("the store is down")):
        with pytest.raises(ValueError, match="the folder is still at"):
            delete(path, mover=mock.Mock(side_effect=OSError("the Trash is full")))
    assert w.listed() == []


@pytest.mark.parametrize("detach", [False, True])
def test_store_rename_after_a_failed_delete_shows_its_tasks(on, detach):
    """No listing in between. While the store is away the rename is refused and the record stays."""
    w, path = on, on.repo()
    w.dossier("t-1", path)
    failed_delete(w, path)
    was = termrepos._read_status()
    with mock.patch.object(store_plans, "unforget", side_effect=store.Down("the store is down")):
        with pytest.raises(ValueError, match="rename refused: a delete of it failed and its tasks are still hidden"):
            termrename.rename(path, "other", detach=detach)
    assert os.path.isdir(path) and termrepos._read_status() == was
    if not detach:                                          # the helper is a process of its own
        assert os.path.isdir(termrename.rename(path, "other", detach=False)["path"])
        assert w.listed() == ["t-1"] and hidden(w) == {}


def test_store_delete_whose_hiding_was_saved_without_an_answer_shows_its_tasks(on):
    """The connection broke during the commit: the rows are hidden, the call failed."""
    w, path, real = on, on.repo(), store_plans.forget
    w.dossier("t-1", path)
    before = w.files()

    def lost(items):
        real(items)
        raise store.Down("the connection broke (it broke while saving)")
    with mock.patch.object(store_plans, "forget", lost):
        with pytest.raises(ValueError, match="delete refused"):
            delete(path)
        assert w.listed() == ["t-1"] and hidden(w) == {}    # the store answers again at once
        with mock.patch.object(store_plans, "unforget", side_effect=store.Down("away")), pytest.raises(ValueError, match="delete refused"):
            delete(path)
    assert w.listed() == [] and hidden(w) == {"t-1": "forgotten"}
    termrepos.extra_repos()
    assert w.listed() == ["t-1"] and hidden(w) == {} and w.files() == before


def test_store_delete_that_failed_twice_shows_its_tasks(on):
    """The second run finds the rows hidden by the first; they are its own to show again."""
    w, path = on, on.repo()
    w.dossier("t-1", path)
    failed_delete(w, path)
    with mock.patch.object(termrepos, "_finish_stale"), pytest.raises(ValueError, match="the folder is still at"):
        delete(path, mover=mock.Mock(side_effect=OSError("the Trash is full")))
    assert w.listed() == ["t-1"] and hidden(w) == {}


def test_store_delete_that_failed_leaves_the_history_of_an_older_repository_hidden(on):
    """A delete died while it moved the history; a new repository got the same path. Its own failed delete, once and
    twice, shows its own tasks again and not the older repository's."""
    w, path = on, on.repo()
    w.dossier("t-old", path)
    w.child(f"dies(2)\ntermdelete.delete({path!r}, confirm_name='new-repository')")
    assert not os.path.exists(path) and w.repo() == path
    w.dossier("t-new", path)
    full = mock.Mock(side_effect=OSError("the Trash is full"))
    with pytest.raises(ValueError, match="the folder is still at"):
        delete(path, mover=full)
    assert w.listed() == ["t-new"] and hidden(w) == {"t-old": "forgotten"}
    failed_delete(w, path)
    with mock.patch.object(termrepos, "_finish_stale"), pytest.raises(ValueError, match="the folder is still at"):
        delete(path, mover=full)
    assert w.listed() == ["t-new"] and hidden(w) == {"t-old": "forgotten"}


def test_store_delete_refused_after_a_failed_one_still_knows_its_tasks(on):
    """Refused before it looks at the rows: the record it overwrote is the only place that knows them."""
    w, path = on, on.repo()
    w.dossier("t-1", path)
    failed_delete(w, path)
    with mock.patch.object(termrepos, "_finish_stale"), mock.patch.object(termdelete, "_stop_panes", side_effect=ValueError("a pane stays")):
        with pytest.raises(ValueError, match="a pane stays"):
            delete(path)
    assert w.listed() == ["t-1"] and hidden(w) == {}


def test_store_down_refuses_before_anything_moved(on):
    w, path = on, on.repo()
    w.dossier("t-1", path), w.dossier("t-2", w.gone)
    m = manifest(forget(w))
    w.dossier("t-4", w.gone)
    before, trash = w.files(), sorted(w.trash.rglob("*"))
    down = mock.Mock(side_effect=store.Down("the store does not answer (nothing was changed)"))
    # away from the start, and away from the moment the rows are to be hidden
    for patch in (mock.patch.object(store, "open_connection", down), mock.patch.object(store_plans, "forget", down)):
        store.close()
        with patch:
            for call in (lambda: forget(w), lambda: delete(path)):
                with pytest.raises((ValueError, store.StoreError), match="does not answer"):
                    call()
    store.close()
    with mock.patch.object(store, "open_connection", down), pytest.raises((ValueError, store.StoreError), match="does not answer"):
        termback.restore(m)
    store.close()
    assert w.files() == before and sorted(w.trash.rglob("*")) == trash and w.listed() == ["t-1", "t-4"] and hidden(w) == {"t-2": "forgotten"}


def test_store_down_when_the_rows_are_to_be_shown(on):
    w = on
    w.dossier("t-1", w.gone)
    before, m = w.files(), manifest(forget(w))
    with mock.patch.object(store_plans, "unforget", side_effect=store.Down("the store does not answer")):
        with pytest.raises(ValueError, match="where they were, its tasks are still hidden.*run the same command again"):
            termback.restore(m)
    assert w.files() == before and w.listed() == []
    termback.restore(m)
    assert w.listed() == ["t-1"]


def test_store_forget_a_task_opened_meanwhile_refuses_all(on):
    a, b = on.dossier("t-1", on.gone), on.dossier("t-2", on.gone)
    b.update(status="running")
    with pytest.raises(store.StoreError, match="t-2 is open again"):
        store_plans.forget([a, b])
    assert hidden(on) == {}


def test_store_forget_no_transaction_is_open_while_a_folder_moves(on):
    on.dossier("t-1", on.gone)
    seen, real = [], termdelete._rename_excl

    def move(a, b):
        seen.append((store_tasks._now.tx, on.db.admin("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND xact_start "
                                                      "IS NOT NULL AND pid <> pg_backend_pid() AND backend_type = 'client backend'")))
        real(a, b)
    with mock.patch.object(termdelete, "_rename_excl", move):
        termback.restore(manifest(forget(on)))
    assert seen == [(None, [(0,)])] * 8


def test_store_forget_another_persons_private_repository(on):
    w, path = on, on.repo()
    w.dossier("t-1", path), w.dossier("t-2", w.gone)
    m = manifest(forget(w))
    w.db.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', 'x-bo', 2)")
    w.db.admin("UPDATE people SET account = %s WHERE id = 've'", (pwd.getpwuid(os.getuid()).pw_name,))
    w.db.admin("UPDATE tasks SET person = 'bo'")
    w.db.admin("UPDATE repos SET person = 'bo'")
    before = w.files()
    for call in (lambda: delete(path), lambda: termback.restore(m)):
        with pytest.raises(ValueError, match="is private to Bo"):
            call()
    assert w.files() == before and hidden(w) == {"t-2": "forgotten"}


# --- a manifest somebody edited ------------------------------------------------------------------------------------------
def test_store_restore_refuses_an_edited_manifest(w):
    path = w.repo()
    w.dossier("t-1", path), w.dossier("t-9", w.gone)
    r = delete(path)
    m, d = manifest(r), r["history_trashed_to"]
    good, other = json.loads(Path(m).read_text()), forget(w)
    away = str(w.tmp / "away")
    os.mkdir(away)
    os.mkdir(os.path.join(d, "runs", "t-9"))
    before, trash = w.files(), sorted(w.trash.rglob("*"))

    def edit(change, why):
        doc = json.loads(json.dumps(good))
        change(doc)
        Path(m).write_text(json.dumps(doc))
        with pytest.raises(ValueError, match="restore refused: .*" + why):
            termback.restore(m)
        assert w.files() == before and sorted(w.trash.rglob("*")) == trash and not os.listdir(away), why

    def move(kind, **kw):
        kw = {k.rstrip("_"): v for k, v in kw.items()}
        return lambda doc: next(x for x in doc["moves"] if f"/{kind}/" in x["to"]).update(kw)
    edit(move("tasks", from_=away + "/t-1"), "is not where ccbridge keeps its tasks")
    edit(move("tasks", from_=str(config.tasks_dir() / ".." / "t-1")), "is not where ccbridge keeps")
    edit(move("runs", from_=str(config.tasks_dir() / "t-1")), "is not where ccbridge keeps its runs")
    edit(move("tasks", to=away), "is not in the manifest's own folder")
    edit(move("tasks", to=os.path.join(other["trashed_to"], "tasks", "t-9")), "is not in the manifest's own folder")
    edit(move("tasks", to=os.path.join(d, "tasks", "..", "..")), "is not in the manifest's own folder")
    edit(lambda doc: doc["moves"].append({"from": str(w.runs / "t-9"), "to": os.path.join(d, "runs", "t-9")}), "is not a folder of a task of this")
    edit(lambda doc: doc["moves"].append(doc["moves"][0]), "names a folder twice")
    edit(lambda doc: doc["moves"].append("x"), "is no move")
    edit(lambda doc: doc.update(moves=None), "lists no moves")
    edit(lambda doc: doc.update(tasks=[]), "does not fit its moves")
    edit(lambda doc: doc.update(tasks=["../t-1"]), "does not fit its moves")
    edit(lambda doc: doc.update(repo="relative"), "names no repository")
    edit(lambda doc: doc["folder"].update({"from": away + "/x"}), "no `repo delete` moved")
    edit(lambda doc: doc["folder"].update(to=away), "no `repo delete` moved")
    edit(lambda doc: doc["folder"].update(ident=[1, 2]), "is not the folder that was deleted")
    edit(lambda doc: doc.update(panes=away), "is no pane state of a delete")
    edit(lambda doc: doc.update(store=not doc["store"]), "it was written with config store=")
    if w.db:
        edit(lambda doc: doc.update(tasks=doc["tasks"] + ["t-9"]), "t-9 is no forgotten task of")
        edit(lambda doc: doc.update(tasks=doc["tasks"] + ["t-0"]), "the store has no task t-0")
    else:
        edit(lambda doc: doc.update(repo=away, folder=None, panes=None), "t-1 is not a task of")
    Path(m).write_text(json.dumps(good))
    at, aside = Path(d, "tasks", "t-1"), Path(d, "tasks", "x")
    at.rename(aside)                                        # a link in place of what was moved
    at.symlink_to(away)
    with pytest.raises(ValueError, match="is not a folder of a task"):
        termback.restore(m)
    at.unlink()
    aside.rename(at)
    assert termback.restore(m)["shown"] == 1 and w.listed() == ["t-1"]


def test_store_restore_refuses_edited_pane_state(w):
    path = w.repo()
    w.dossier("t-1", path)
    r = delete(path)
    keep = Path(json.loads(Path(manifest(r)).read_text())["panes"])
    (keep / "0-x").write_text("x")
    target = w.tmp / "target"
    for moves in ([[str(target), str(keep / "0-x")]], [[str(termrepos.term_dir() / "repos.json"), str(keep / "0-x")]], [["x"]], None):
        (keep / "manifest.json").write_text(json.dumps({"path": path, "moves": moves}))
        with pytest.raises(ValueError, match="restore refused"):
            termback.restore(manifest(r))
    assert not target.exists() and not os.path.exists(path) and w.listed() == []


def test_store_restore_refuses_a_manifest_from_elsewhere(w):
    w.dossier("t-1", w.gone)
    m = manifest(forget(w))
    away = w.tmp / "ccbridge history x"
    away.mkdir()
    (away / "manifest.json").write_bytes(Path(m).read_bytes())
    link = w.trash / "files" / "ccbridge history link"
    link.symlink_to(os.path.dirname(m))
    before = w.files()
    for bad in (str(away / "manifest.json"), str(link / "manifest.json"), str(w.tmp / "none"), os.path.join(os.path.dirname(m), "tasks"), ""):
        with pytest.raises(ValueError, match="restore refused"):
            termback.restore(bad)
    assert w.files() == before


def test_store_restore_refuses_a_place_that_is_taken(w):
    path = w.repo()
    w.dossier("t-1", path)
    r = delete(path)
    before = sorted(w.trash.rglob("*"))
    for p in (Path(path), w.wts / "t-1"):
        p.mkdir()
        (p / "new.txt").write_text("new")
        with pytest.raises(ValueError, match="exists"):
            termback.restore(manifest(r))
        assert [x.name for x in p.iterdir()] == ["new.txt"] and sorted(w.trash.rglob("*")) == before and w.listed() == []
        (p / "new.txt").unlink()
        p.rmdir()


def test_store_restore_a_move_that_fails_takes_the_others_back(w):
    w.dossier("t-1", w.gone)
    m = manifest(forget(w))
    before, real, n = sorted(w.trash.rglob("*")), termdelete._rename_excl, []

    def move(a, b):
        n.append(a)
        if len(n) == 3:
            raise OSError(18, "Invalid cross-device link")
        real(a, b)
    with mock.patch.object(termdelete, "_rename_excl", move), pytest.raises(ValueError, match="cross-device.*nothing was changed"):
        termback.restore(m)
    assert sorted(w.trash.rglob("*")) == before and w.listed() == []


# --- a start that is undone ----------------------------------------------------------------------------------------------
def test_store_start_undone_hides_its_row(w):
    def refused(t, cfg, window=None):
        raise orch_base.OrchestratorError("the budget is used up")
    a = tasks.new_task("a", repo=str(w.tmp), req="REQ-1")
    with pytest.raises(orch_base.OrchestratorError, match="budget"):
        orch_reqtasks.first_start(refused, a, {}, None, "REQ-1")
    assert w.listed() == [] and not a.dir.exists()
    if w.db:
        assert hidden(w) == {a.id: "start undone"} and termforget.find(str(w.tmp)) == []
        b = tasks.new_task("b", repo=str(w.tmp), req="REQ-1")
        with mock.patch.object(store_plans, "hide", side_effect=store.Down("the store does not answer")):
            with pytest.raises(orch_base.OrchestratorError, match="budget is used up; .* is still there: the store does not answer"):
                orch_reqtasks.first_start(refused, b, {}, None, "REQ-1")
        assert w.listed() == [b.id] and b.dir.exists()


# --- the command ---------------------------------------------------------------------------------------------------------
def test_store_forget_cli_there_and_back(w, capsys):
    w.dossier("t-1", w.gone)
    assert cli.main(["repo", "forget", w.gone, "--confirm", "gone-repo"]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if "repo restore" in x)
    m = shlex.split(line.partition("repo restore ")[2])[0]
    assert cli.main(["repo", "restore", m + ".x"]) == 2 and "restore refused" in capsys.readouterr().err
    assert cli.main(["repo", "restore", m]) == 0 and "1 dossier(s) are on the lists again" in capsys.readouterr().out
    assert w.listed() == ["t-1"]
