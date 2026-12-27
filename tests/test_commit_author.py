# -*- coding: utf-8 -*-
"""The author of a commit ccbridge makes for a task (`commit_author`): the finish commit, the merge of a finish without the queue, the
queue's merge commits; and `ccbridge person`, which keeps the name and address. Two people: `ve`, the first, and `ana`."""
import json
import subprocess
from unittest import mock

import pytest

from store_both import BOTH, QueueOn, setting, works_for
from test_merge_queue import MQBase, git
from test_store_merge_away import Away

from ccbridge import cli, commit_author, config, orch_base, orch_finish, orch_ident, store_people, tasks, worktree
from ccbridge.orch_base import OrchestratorError

ANA = {"name": "Ana Example", "email": "ana@example.com"}
TESTER = "Tester <tester@example.invalid>"
BY_ANA = "Ana Example <ana@example.com>"


class TestCommits(MQBase):
    def setUp(self):
        super().setUp()
        for m in (orch_base, orch_finish):
            p = mock.patch.object(m, "refuse_inside_worker", lambda: None)
            p.start()
            self.addCleanup(p.stop)
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)

    def owned(self, name, owner, **more):
        t = self.task(name, {f"{name}.txt": name + "\n"})
        t.update(owner=owner, **more)
        return tasks.resolve(t.id)

    def as_person(self, pid, **more):
        self.write_cfg(**dict({"person": "" if pid == "ve" else pid, "people": {"ana": ANA}}, **more))
        orch_ident.forget()

    def commits(self, ref="main"):
        """{subject: (author, committer)}"""
        out = git("log", "--format=%s|%an <%ae>|%cn <%ce>", ref, cwd=self.repo).splitlines()
        return {s: (a, c) for s, a, c in (x.split("|") for x in out) if s != "init"}

    def queued(self, record):
        """A task of each, and one of nobody, through the queue in one batch. -> {the task's name: {(author, committer)} of its commits}"""
        ts = [self.owned("b", "app:x"), self.owned("a", "ana:app:x"), self.owned("c", "")]
        for t, pid in zip(ts, ("ve", "ana", "ve")):
            self.as_person(pid, people=record)
            self.enqueue(t)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual({r["state"] for r in self.results().values()}, {"done"}, self.results())
        got = self.commits()
        self.assertEqual(sum(s.startswith("Merge ") for s in got), 2, got)      # the first of a batch is fast-forwarded
        self.assertEqual(len(got), 5, got)
        return {n: {who for s, who in got.items() if s.endswith(f"task {n}")} for n in "abc"}

    def test_author_of_the_queues_commits_is_the_tasks_person(self):
        self.assertEqual(self.queued({"ana": ANA}), {"a": {(BY_ANA, TESTER)}, "b": {(TESTER, TESTER)}, "c": {(TESTER, TESTER)}})

    def test_author_without_a_record_is_as_before(self):
        self.assertEqual(self.queued({}), {n: {(TESTER, TESTER)} for n in "abc"})

    def finish(self, t):
        return orch_finish.finish_task(tasks.resolve(t.id), self.cfg, force=True)

    def test_author_of_a_finish_and_its_merge_without_the_queue(self):
        t = self.owned("a", "ana:app:x")
        (self.repo / "moved.txt").write_text("main went on\n")          # so the merge is a commit, not a fast-forward
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self.as_person("ana", merge_queue={})
        out = "\n".join(map(str, self.finish(t)))
        self.assertEqual(set(self.commits().values()), {(BY_ANA, TESTER)})
        self.assertEqual(len(self.commits()), 2)
        t = tasks.resolve(t.id)
        for text in (out, json.dumps(t.data), t.read("progress.md") or ""):
            self.assertNotIn(ANA["email"], text)

    def test_author_is_the_person_of_the_plan(self):
        plan = tasks.new_task("the plan", mode="plan", repo=str(self.repo), workdir=str(self.repo), status="active", owner="ana:app:x")
        t = self.owned("a", "app:x", plan=plan.id)
        self.as_person("ana")
        self.assertEqual(commit_author.of(t), ANA)
        self.assertIsNone(commit_author.of(self.owned("b", "app:x")))
        self.assertIsNone(commit_author.of(self.owned("c", "legacy-unknown")))

    def default_for(self, t):
        """Every entry point gives the identity of before."""
        self.assertIsNone(commit_author.of(t))
        self.assertEqual(commit_author.identity(self.cfg, t), orch_base.identity(self.cfg))
        self.assertEqual(commit_author.batch(self.cfg, [{"task": t.id}]), dict(orch_base.identity(self.cfg), authors={}))

    def test_author_of_a_task_without_a_record_is_the_default(self):
        self.as_person("ana")
        self.default_for(tasks.Task(config.tasks_dir() / "t1"))       # no task at all
        t = self.owned("a", "ana:app:x")
        self.default_for(tasks.Task(config.tasks_dir() / t.id[:-1]))  # its id begins like another's: not that one's author
        self.assertEqual(commit_author.batch(self.cfg, [{"task": "t1"}, {"task": t.id}])["authors"], {t.id: ANA})

    def test_author_that_cannot_be_read_is_the_default(self):
        self.as_person("ana")
        t = self.owned("a", "ana:app:x")
        self.assertEqual(commit_author.of(t), ANA)
        for bad in ({}, {"ana": None}, {"ana": {"name": "Ana"}}, {"ana": dict(ANA, email="")}, {"ana": dict(ANA, name="<>")}, None):
            with self.subTest(people=bad), mock.patch.object(commit_author, "_all", lambda: bad):
                self.default_for(t)
        for e in (ValueError("x"), OSError("x"), LookupError("x"), SystemExit("ccbridge: config.json is damaged")):
            with self.subTest(error=e), mock.patch.object(commit_author, "_all", side_effect=e):
                self.default_for(t)
            with self.subTest(record=e), mock.patch.object(tasks.Task, "data", mock.PropertyMock(side_effect=e)):
                self.default_for(t)

    def test_author_is_in_no_command_line_and_no_error(self):
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho no >&2\nexit 1\n")
        hook.chmod(0o755)
        (self.repo / "x.txt").write_text("x\n")
        ident, real, argv = dict(orch_base.identity(self.cfg), author=ANA), subprocess.run, []

        def run(a, *args, **kw):
            argv.append(" ".join(map(str, a)))
            return real(a, *args, **kw)
        with mock.patch.object(subprocess, "run", run):
            with self.assertRaises(worktree.GitError) as e:
                worktree.commit_all(self.repo, "m", ident)
        self.assertIn(" commit ", argv[-1])
        for text in (str(e.exception), *argv):
            self.assertNotIn("ana", text.replace(str(self.tmp), "").lower())


class PeopleOn(QueueOn):
    """The same with config `store` "on": the people and what is on record for them are rows, the queue too."""

    def setUp(self):
        super().setUp()
        works_for(self.db, "ve")

    def owned(self, name, owner, **more):
        """Made by the one whose it is; what comes after is Ve's again."""
        works_for(self.db, orch_ident.person_of(owner))
        t = super().owned(name, owner, **more)
        works_for(self.db, "ve")
        return t

    def as_person(self, pid, people=None, **more):
        self.write_cfg(**more)
        for p in ("ve", "ana"):
            a = ({"ana": ANA} if people is None else people).get(p) or {"name": None, "email": None}
            self.db.admin("UPDATE people SET git_name = %s, git_mail = %s WHERE id = %s", (a["name"], a["email"], p))
        works_for(self.db, pid)


class TestCommitsOn(PeopleOn, TestCommits):
    def test_author_waits_for_a_store_that_is_away(self):
        t = self.owned("a", "ana:app:x")
        for e in (store_people.store.Down("away"), store_people.store.Held("held")):
            with self.subTest(e), mock.patch.object(store_people, "authors", side_effect=e), self.assertRaises(type(e)):
                commit_author.of(t)


class TestCommitsAway(PeopleOn, Away):
    def test_author_is_asked_again_when_the_store_went_away(self):
        self.as_person("ana")
        ts = [self.task(n, {f"{n}.txt": n + "\n"}) for n in "ab"]
        for t in ts:
            t.update(owner="ana:app:x")
        self.enqueue(*ts)
        with self.gone_at(store_people, "authors", nth=3):       # the two finish commits asked first: this is the batch's merge
            self.assertEqual(self.run_queue(), 0)
        self.assertEqual(len(self.calls), 5)          # one for each task, the third again
        self.all_merged(*ts)
        out = git("log", "--format=%s|%an <%ae>", "main", cwd=self.repo).splitlines()
        self.assertEqual({x.split("|")[1] for x in out if not x.startswith("init|")}, {BY_ANA})
        self.assertTrue([x for x in out if x.startswith("Merge ")], out)


# --- ccbridge person -----------------------------------------------------------------------------------------------------
@pytest.fixture(params=BOTH)
def db(request, tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for m in (orch_base, commit_author):
        monkeypatch.setattr(m, "refuse_inside_worker", lambda: None)
    orch_ident.forget()
    with setting(request.param, tmp_path / "ccb") as got:
        if got is not None:
            works_for(got, "ve")
        yield got
    orch_ident.forget()


def person(capsys, *argv):
    code = cli.main(["person", *argv])
    out, err = capsys.readouterr()
    assert ANA["email"] not in out + err
    return code, out, err


SET = ("ana", "--name", ANA["name"], "--email", ANA["email"])


def test_person_sets_shows_and_clears(db, capsys):
    assert "nobody has a git name" in person(capsys)[1]
    assert person(capsys, *SET)[:2] == (0, "ana: commits as Ana Example, address on record\n")
    assert commit_author._all() == {"ana": ANA}
    assert "ve: no git name and address on record" in person(capsys, "ve")[1]
    assert person(capsys)[1] == "ana: commits as Ana Example, address on record\n"
    assert cli.main(["config"]) == 0 and ANA["email"] not in capsys.readouterr().out
    if db is not None:
        with store_people.store.reader() as r:
            said = [json.dumps(x, default=str) for x in r.all("SELECT * FROM events")]
        assert any("ana's commits were set" in x for x in said) and not any(ANA["email"] in x for x in said)
    assert person(capsys, "ana", "--clear")[0] == 0
    assert commit_author._all() == {}


def test_person_changes_only_its_own_record(db, capsys):
    person(capsys, *SET)
    assert person(capsys, "ve", "--name", "Ve", "--email", "ve@example.com")[0] == 0
    person(capsys, "ve", "--clear")
    assert commit_author._all() == {"ana": ANA}


@pytest.mark.parametrize("argv", [
    ("ana", "--name", "Ana"), ("ana", "--email", "ana@example.com"), ("--name", "Ana", "--email", "a@example.com"), ("ana", "--clear", "--name", "x"),
    ("No One", "--name", "Ana", "--email", "a@example.com"), ("unknown", "--name", "Ana", "--email", "a@example.com"),
    ("ana", "--name", "", "--email", "a@example.com"), ("ana", "--name", "A <b>", "--email", "a@example.com"),
    ("ana", "--name", "A\nb", "--email", "a@example.com"), ("ana", "--name", "Ana", "--email", "nowhere")])
def test_person_refuses(db, capsys, argv):
    person(capsys, *SET)
    assert person(capsys, *argv)[0] == 2
    assert commit_author._all() == {"ana": ANA}


def test_person_is_not_for_a_worker(db, capsys, monkeypatch):
    def refused():
        raise OrchestratorError("refused: a worker")
    monkeypatch.setattr(commit_author, "refuse_inside_worker", refused)
    assert person(capsys, *SET)[0] == 2
    assert commit_author._all() == {}


@pytest.mark.parametrize("people", [[], {"ana": {}}, {"ana": {"name": "Ana"}}, {"A B": ANA}, {"ana": dict(ANA, email="x")}, {"ana": dict(ANA, more=1)}])
def test_config_people_is_checked(people):
    with pytest.raises(SystemExit, match="people must be"):
        commit_author.check_config(dict(config.DEFAULTS, people=people))
