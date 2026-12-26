# -*- coding: utf-8 -*-
"""Whose tokens (`usage_people`, `ccbridge usage`): runs.json's `usage.people` and the command over the same files. Two people: `ve`,
the first, whose home this is, and `ana`; one repository in two clones. Hermetic: temporary HOME / CLAUDE_CONFIG_DIR / CCBRIDGE_HOME."""
import json
import os
import re
import subprocess
import time
import unittest

import pytest

from ccbridge import boardpeople, cli, config, jobs, orch_base, orch_ident, repoid, store, store_tasks, tasks, usage_people, webruns, webusage
from store_both import works_for
from test_store_jobs_rows import clean  # noqa: F401  (a fixture)
from test_store_tasks_core import on  # noqa: F401  (a fixture)
from test_usage_windows import at
from test_web_board import NODE
from test_web_finder import plans_page

SECRET = "words of a session"
KEYS = {"total_7d", "total_24h", "total_1h", "by_repo", "other_repos", "api"}


class World:
    def __init__(self, tmp):
        self.tmp, self.home, self.runs, self.claude, self.n = tmp, tmp / "home", tmp / "runs", tmp / "claude", 0
        self.now = time.time()
        for d in (self.home / "tasks", self.home / "jobs", self.runs):
            d.mkdir(parents=True)
        self.config()

    def config(self, **more):
        (self.home / "config.json").write_text(json.dumps(dict({"beacon_runs": str(self.runs)}, **more)))
        orch_ident.forget()

    def repo(self, path, origin=None, meet=True):
        p = self.tmp / path
        p.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(p)], check=True)
        if origin:
            subprocess.run(["git", "remote", "add", "origin", origin], cwd=str(p), check=True)
        if meet:
            repoid.meet(str(p))
        return str(p)

    def line(self, tokens, ago):
        self.n += 1
        e = at(self.now - ago, f"m{self.n}", i=tokens)
        e["message"]["content"] = [{"type": "text", "text": SECRET}]
        return e

    def task(self, tid, repo, tokens=0, ago=60, **d):
        """A task whose run used `tokens`, `ago` seconds ago."""
        t = {"id": tid, "title": tid, "status": "done", "jobs": [], "created_ts": self.now - 9e5, "updated": "2026-11-27T10:00:00+0100",
             "repo": repo, "beacon_run": str(self.runs / tid)}
        t.update(d)
        (self.home / "tasks" / tid).mkdir(exist_ok=True)
        (self.home / "tasks" / tid / "task.json").write_text(json.dumps(t))
        s = self.runs / tid / "sessions"
        s.mkdir(parents=True, exist_ok=True)
        if tokens:
            name = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now - ago)) + "-00001-001.jsonl"
            (s / name).write_text(json.dumps(self.line(tokens, ago)) + "\n")

    def pane(self, repo, tokens, ago=60):
        self.n += 1
        sid = f"00000000-0000-4000-8000-{self.n:012d}"
        d = self.claude / "projects" / "".join(c if c.isalnum() else "-" for c in os.path.realpath(repo))
        d.mkdir(parents=True, exist_ok=True)
        head = {"type": "user", "entrypoint": "cli", "sessionId": sid, "cwd": repo, "message": {"role": "user", "content": SECRET}}
        (d / f"{sid}.jsonl").write_text(json.dumps(head) + "\n" + json.dumps(self.line(tokens, ago)) + "\n")
        return sid

    def job(self, jid, cwd, tokens, ago=60, **m):
        d = self.home / "jobs" / jid
        d.mkdir()
        (d / "meta.json").write_text(json.dumps(dict({"id": jid, "kind": "claude", "status": "done", "cwd": cwd, "ended_ts": self.now - ago}, **m)))
        u = {"input": tokens, "cache_write": 0, "cache_read": 0, "output": 0, "total": tokens, "usd": 0.0, "sessions": 1}
        (d / "result.json").write_text(json.dumps({"usage": u, "result": SECRET}))

    def usage(self):
        return webruns.runs_doc(str(self.runs), self.now)["usage"]


def forget():
    for c in (webusage._cache, webusage._panes, webusage._series, webusage._sums, webusage._names, usage_people._whose, usage_people._folded, usage_people._tasked):
        c.clear()
    orch_ident.forget()


@pytest.fixture
def w(tmp_path, monkeypatch):
    for k, v in (("CCBRIDGE_HOME", "home"), ("CLAUDE_CONFIG_DIR", "claude"), ("HOME", "user")):
        monkeypatch.setenv(k, str(tmp_path / v))
    forget()
    yield World(tmp_path)
    forget()


def flat(people, window="total_7d"):
    """{person: (tokens, {repository's name: tokens})}, the ones without any left out."""
    return {p["person"]: (p[window]["total"], {r["name"]: r[window]["total"] for r in p["repos"] if r[window]["total"]})
            for p in people if p[window]["total"]}


def totals(people):
    return {p: n for p, (n, _) in flat(people).items()}


URL = "https://example.com/team/proj.git"


def two_clones(w):
    a, b = w.repo("one/proj", URL), w.repo("two/mine", URL)
    assert repoid.key(a) == repoid.key(b)
    return a, b


def test_two_people_two_clones_add_up_under_one_repository(w):
    a, b = two_clones(w)
    other = w.repo("other")
    w.task("t-ve", a, 100, owner="app:x")
    w.task("t-ana", a, 1000, owner="ana:app:x")
    w.task("t-ana2", b, 2000, ago=2 * 86400, owner="ana:proj/p1")
    w.task("t-ana3", other, 5, owner="ana:app:x")
    w.pane(a, 30)
    w.pane(b, 7)
    got = w.usage()
    name = repoid.label(a)
    assert flat(got["people"]) == {"ana": (3005, {name: 3000, "other": 5}), "ve": (137, {name: 137})}
    assert flat(got["people"], "total_24h")["ana"] == (1005, {name: 1000, "other": 5})
    ana = got["people"][0]                                                  # most first, persons and repositories
    assert ana["person"] == "ana" and [r["repo"] for r in ana["repos"]] == [repoid.key(a), repoid.key(other)]
    assert sum(p["total_7d"]["total"] for p in got["people"]) == got["total_7d"]["total"]       # nothing lost, nothing twice


def test_a_pane_and_a_job_of_each(w):
    """Interactive sessions and jobs without a task are the home's person's, whoever that is; a task's jobs its owner's."""
    a, _ = two_clones(w)
    w.task("t-ve", a, 100, owner="app:x")
    w.task("t-ana", a, 1000, owner="ana:app:x")
    w.pane(a, 30)
    w.job("j1", a, 4)
    w.job("j2", a, 50, task="t-ana")                                       # counted in its run
    w.job("j3", a, 600, ago=8 * 86400)                                     # out of every window
    w.job("j4", a, 700, status="running", ended_ts=None)
    assert totals(w.usage()["people"]) == {"ana": 1000, "ve": 134}
    w.config(person="ana")
    assert totals(w.usage()["people"]) == {"ana": 1034, "ve": 100}


def test_a_bare_jobs_run_that_a_plan_has_counts_once(w):
    """`ccbridge beacon` made the run, `plan new --run` adopted it (or `beacon --run` went on with a task's): its sessions are the run's."""
    a, _ = two_clones(w)
    w.task("t-ve", a, 20, owner="app:x")
    w.task("p-ana", a, 500, mode="plan", owner="ana:app:x", status="active")
    outside = w.tmp / "elsewhere" / "run"
    w.task("t-out", a, owner="ana:app:x", beacon_run=str(outside))
    (w.tmp / "link").symlink_to(w.runs)
    w.job("j1", a, 500, kind="beacon", beacon_run=str(w.runs / "p-ana"))
    w.job("j2", a, 500, kind="beacon", beacon_run=str(w.tmp / "link" / "p-ana") + "/")
    w.job("j3", a, 500, kind="beacon", beacon_run=str(outside))             # a task's as well, though the board reads no such run
    got = w.usage()
    assert totals(got["people"]) == {"ana": 500, "ve": 20} and got["total_7d"]["total"] == 520
    w.job("j4", a, 7, kind="beacon", beacon_run=str(w.runs / "j4"))         # a run no task has
    w.job("j5", a, 1, kind="beacon", beacon_run=str(w.tmp / "else" / "p-ana"))      # nor this one, of the same name
    assert totals(w.usage()["people"]) == {"ana": 500, "ve": 28}


def test_a_job_in_a_subfolder_is_its_repositorys(w):
    a, b = two_clones(w)
    w.task("t-ana", a, 1000, owner="ana:app:x")
    for n, folder in enumerate((a, a + "/src/deep", b + "/src")):
        os.makedirs(folder, exist_ok=True)
        w.job(f"j{n}", folder, 10 ** n)
    w.job("j3", a + "/gone", 1000)                                          # a subfolder that was deleted
    new, plain = w.repo("new", meet=False), str(w.tmp / "plain" / "sub")    # a repository nobody has met yet; no repository
    os.makedirs(new + "/src")
    os.makedirs(plain)
    w.job("j4", new + "/src", 5)
    w.job("j5", plain, 3)
    ve = {p["person"]: p for p in w.usage()["people"]}["ve"]
    assert {(r["repo"], r["name"]): r["total_7d"]["total"] for r in ve["repos"]} == {
        (repoid.key(a), repoid.label(a)): 1111, (repoid.key(new), "new"): 5, (repoid.key(plain), "sub"): 3}


def test_with_the_store_on_a_job_without_a_task_is_its_rows_persons(on, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    forget()
    works_for(on, "ve")
    repo = tmp_path / "proj"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    root = os.path.normpath(config.expand(config.load()["beacon_runs"]))
    t = tasks.new_task("one", mode="beacon", repo=str(repo))

    def job(tokens, who="ve", ago=0, **m):
        works_for(on, who)
        j = jobs.new_job("work", "claude", **dict({"cwd": str(repo)}, **m))
        j.end("done", {"usage": {"input": tokens, "sessions": 1}, "result": SECRET})
        assert not j.p("meta.json").exists() and not j.p("result.json").exists()
        on.admin("UPDATE jobs SET ended = ended - make_interval(days => %s) WHERE id = %s", (ago, j.id))
    job(20)
    job(300, "ana", cwd=str(repo / "src"))
    job(4000, "ana", ago=3)
    job(50000, "ana", ago=8)                                            # too old
    job(600000, "ana", task=t.id)                                       # a task's: its run is counted
    job(7000000, "ana", beacon_run=root + "/p-1")                       # a plan has the run
    works_for(on, "ve")
    recs = [{"id": "p-1", "d": {"beacon_run": root + "/p-1"}, "run": None}]
    got = usage_people.people(root, recs, [], [], "ve", time.time() + 1)
    assert flat(got) == {"ana": (4300, {"proj": 4300}), "ve": (20, {"proj": 20})}
    assert flat(got, "total_24h")["ana"][0] == 300
    assert {r["repo"] for p in got for r in p["repos"]} == {repoid.key(str(repo))} and SECRET not in json.dumps(got)
    assert cli.main(["usage", "--days", "2", "--person", "ve"]) == 0
    assert [x.split() for x in capsys.readouterr().out.splitlines()[1:]] == [["ve", "20"], ["proj", "20"]]

    def away(*a, **k):
        raise store.Down("the store does not answer")

    def usage():
        return usage_people.annotate({"other_repos": []}, root, recs, [], time.time() + 1)
    monkeypatch.setattr(usage_people, "known", lambda recs, home: True)
    assert "people" in usage()
    monkeypatch.setattr(store_tasks, "rows", away)
    assert usage() == {"other_repos": []}                               # the page goes on, without sums that lack a part


def test_the_kept_sums_follow_new_tokens_and_the_time(w):
    a, _ = two_clones(w)
    w.task("t-ve", a, 100, owner="app:x")
    w.task("t-ana", a, 1000, ago=3000, owner="ana:app:x")
    w.job("j1", a, 4, ago=3000)
    for _ in range(2):                                                      # the second time from what was kept
        got = w.usage()["people"]
        assert totals(got) == {"ana": 1000, "ve": 104}
        assert {p["person"]: p["total_1h"]["total"] for p in got} == {"ana": 1000, "ve": 104}
    w.task("t-ve", a, 50, ago=30, owner="app:x")                            # a further session
    w.now += 1000
    got = w.usage()["people"]
    assert totals(got) == {"ana": 1000, "ve": 154}
    assert {p["person"]: p["total_1h"]["total"] for p in got} == {"ana": 0, "ve": 150}


def test_a_plan_gives_its_owner_to_its_tasks(w):
    a, _ = two_clones(w)
    w.task("p-ana", a, mode="plan", owner="ana:app:x", status="active")
    w.task("t-1", a, 10, owner="app:x", plan="p-ana")
    assert flat(w.usage()["people"]) == {"ana": (10, {repoid.label(a): 10})}
    w.task("p-ana", a, mode="plan", owner="app:x", status="active")          # given back: the kept answer does not stay
    w.task("t-2", a, 1, owner="ana:app:x")
    assert totals(w.usage()["people"]) == {"ve": 10, "ana": 1}


def test_unknown_is_never_silently_somebody(w, monkeypatch):
    a, _ = two_clones(w)
    w.task("t-ana", a, 1000, owner="ana:app:x")
    w.task("t-none", a, 20)
    w.task("t-old", a, 3, owner="legacy-unknown")
    assert totals(w.usage()["people"]) == {"ana": 1000, "unknown": 23}

    def away():
        raise OSError("the store is away")
    w.pane(a, 400)
    monkeypatch.setattr(orch_ident, "person", away)
    w.task("t-bob", a, 5, owner="bob:app:x")
    assert totals(w.usage()["people"]) == {"ana": 1000, "ve": 400, "unknown": 23, "bob": 5}       # whose home it was known to be
    boardpeople._kept_file().unlink()
    monkeypatch.setitem(boardpeople._own, "at", None)
    assert totals(w.usage()["people"]) == {"ana": 1000, "unknown": 423, "bob": 5}                  # never known


def test_one_person_has_the_same_keys_as_before(w):
    a, b = two_clones(w)
    w.task("t-1", a, 10, owner="app:x")
    w.task("t-2", b, 20, owner="proj/p1")
    w.task("t-3", b, 20)
    w.pane(a, 5)
    w.job("j1", a, 4)
    assert set(w.usage()) == KEYS


def test_no_text_or_path_of_a_transcript(w, capsys):
    a, b = two_clones(w)
    w.task("t-ana", b, 1000, owner="ana:app:x")
    w.job("j1", a, 4)
    sid = w.pane(a, 30)
    people = json.dumps(w.usage()["people"])
    assert cli.main(["usage", "--json"]) == 0
    for text in (people, capsys.readouterr().out):
        assert '"ana"' in text and '"ve"' in text
        for bad in (SECRET, sid, ".jsonl", str(w.tmp), "t-ana", "j1"):
            assert bad not in text


def test_repositories_of_one_name(w):
    """Two that were met are apart. Two that nobody has met yet have one name for `webusage`, which keeps the sums of the interactive
    sessions by it: no id is claimed for those."""
    for met, folders in ((True, "xy"), (False, "vw")):
        a, b = (w.repo(f"{x}/proj{met}", meet=met) for x in folders)
        assert repoid.key(a) != repoid.key(b)
        w.task(f"t-1{met}", a, 10, owner="app:x")
        w.task(f"t-ana{met}", b, 20, owner="ana:app:x")
        w.pane(a, 3)
        ve = {p["person"]: p for p in w.usage()["people"]}["ve"]
        got = [(r["repo"], r["total_7d"]["total"]) for r in ve["repos"] if r["name"].startswith(f"proj{met}")]
        assert got == ([(repoid.key(a), 13)] if met else [(repoid.key(a), 10), ("", 3)])


# --- the command ---------------------------------------------------------------------------------------------------------
def filled(w):
    a, b = two_clones(w)
    w.task("t-ve", a, 100, owner="app:x")
    w.task("t-ana", b, 1000, ago=2 * 86400, owner="ana:app:x")
    w.task("t-ana2", w.repo("other"), 5000, ago=20 * 86400, owner="ana:app:x")
    w.pane(a, 30)
    w.job("j1", a, 4)
    return repoid.label(a)


def test_command_says_the_boards_numbers(w, capsys):
    filled(w)
    board = w.usage()["people"]
    assert cli.main(["usage", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["days"] == 7
    assert flat(got["people"], "tokens") == flat(board)
    assert cli.main(["usage", "--days", "30", "--person", "ana", "--json"]) == 0
    (ana,) = json.loads(capsys.readouterr().out)["people"]
    assert (ana["person"], ana["tokens"]["total"], [r["tokens"]["total"] for r in ana["repos"]]) == ("ana", 6000, [5000, 1000])


def test_command_prints_persons_then_repositories_most_first(w, capsys):
    name = filled(w)
    assert cli.main(["usage", "--days", "30"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "tokens in the last 30 days"
    assert [x.split() for x in out[1:]] == [["ana", "6.0k"], ["other", "5.0k"], [name, "1.0k"], ["ve", "134"], [name, "134"]]
    assert cli.main(["usage", "--days", "1", "--person", "ana"]) == 0
    assert capsys.readouterr().out == "no tokens of ana in the last day\n"


def test_command_for_one_person_and_in_a_worker(w, capsys, monkeypatch):
    """Read only: where every writing command is refused it answers, and nothing in the home changes."""
    a, _ = two_clones(w)
    w.task("t-1", a, 10, owner="app:x")
    files = lambda: {str(p): p.read_bytes() for p in w.home.rglob("*") if p.is_file()}
    was = files()

    def refused():
        raise orch_base.OrchestratorError("refused in a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", refused)
    assert cli.main(["usage"]) == 0
    assert [x.split() for x in capsys.readouterr().out.splitlines()[1:]] == [["ve", "10"], [repoid.label(a), "10"]]
    assert files() == was


@pytest.mark.parametrize("argv", [["--days", "0"], ["--days", "x"], ["--days", "-1"], ["--days", "9999"], ["--person", "No One"]])
def test_command_refuses(w, argv, capsys):
    try:
        code = cli.main(["usage", *argv])
    except SystemExit as e:
        code = e.code
    assert code == 2 and not capsys.readouterr().out


# --- the page ------------------------------------------------------------------------------------------------------------
@unittest.skipIf(NODE is None, "node not installed")
class TestPage(unittest.TestCase):
    BOX = """return txt(w.all((e) => e.getAttribute("aria-label") === "Repositories")[0]);"""

    def test_the_box_has_a_line_per_person_only_with_several(self):
        alone = plans_page(self.BOX)
        both = plans_page(self.BOX, setup="""
          const s = (n) => ({input: n, cache_write: 0, cache_read: 0, output: 0, total: n, usd: 0, sessions: 1});
          runs.usage.people = [{person: "ana", total_7d: s(3000000), repos: [{repo: "r1", name: "proj", total_7d: s(2000000)},
            {repo: "r2", name: "other", total_7d: s(1000000)}, {repo: "r3", name: "idle", total_7d: s(0)}]},
            {person: "ve", total_7d: s(0), repos: []}, 7, {person: ""}];""")
        line = "ana: 3.0M tokens in 7 days (proj 2.0M, other 1.0M)"
        self.assertIn(line, both)
        self.assertEqual(both.replace(line, ""), alone)
        self.assertIsNone(re.search(r"\bana\b", alone))
