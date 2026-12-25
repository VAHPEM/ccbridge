# -*- coding: utf-8 -*-
"""A repository has an id that never changes and a list of clones (`repoid`, docs/ARCHITECTURE.md "Repositories and their clones"): in the file
(store off) and, the tests with `store` in their name, in the table `repos` on the suite's own PostgreSQL."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

import store_cluster
import test_merge_queue as mq
from ccbridge import (box, cli, config, logread, logs, mergeq, mergeq_run, names, names_store, orch_base, orch_ident, repoaddr, repoid,
                      overview_feed, repoid_rows, store, store_people, store_repos, store_tasks, tasks, termalias, termback, termdelete, termforget, termlaunch, termpoll, termrepos, webparts)
from ccbridge.orch_base import OrchestratorError

ROOT = str(Path(__file__).resolve().parent.parent)
URL = "https://git.example.invalid/team/proj.git"


def sha(path):
    return hashlib.sha256(os.path.realpath(str(path)).encode()).hexdigest()[:12]


def checkout(path, origin=None):
    """A folder that looks like a main checkout, without git."""
    path = Path(path)
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "config").write_text("[core]\n\tbare = false\n" + (f'[remote "origin"]\n\turl = {origin}\n' if origin else ""))
    return str(path)


def git_repo(path, origin=None):
    path = Path(path)
    path.mkdir(parents=True)
    mq.git("init", "-q", "-b", "main", cwd=path)
    mq.git("commit", "-q", "--allow-empty", "-m", "x", cwd=path)
    if origin:
        mq.git("remote", "add", "origin", origin, cwd=path)
    return str(path)


def ccb(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)            # the suite may run below a job's runner
    monkeypatch.setattr("ccbridge.orchestrator.refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_ident, "identity", lambda: orch_ident.UNKNOWN)
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {})
    return h


@pytest.fixture
def on(store_db, tmp_path, monkeypatch):
    (tmp_path / "store-home" / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr("ccbridge.orchestrator.refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_ident, "identity", lambda: "repo/p1")
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {})
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    names._cache.update(key=None, ix=None)
    store_tasks._passed.clear()
    yield store_db
    store_tasks._passed.clear()


# --- the address --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    URL, "https://GIT.Example.invalid/team/proj", "http://git.example.invalid/team/proj/", "https://user:word@git.example.invalid/team/proj.git",
    "ssh://git@git.example.invalid/team/proj.git", "ssh://git@git.example.invalid:22/team/proj", "git@git.example.invalid:team/proj.git",
    "git@Git.example.invalid:/team/proj", "https://git.example.invalid:443/team//proj.git/"])
def test_repo_id_one_address_in_all_its_forms(url):
    assert repoaddr.address(url) == "git.example.invalid/team/proj"


def test_repo_id_other_addresses_are_others():
    seen = [repoaddr.address(u) for u in (URL, "https://git.example.invalid/Team/proj", "https://git.example.invalid:8443/team/proj",
                                          "https://git.example.invalid/team/proj2", "git@other.example.invalid:team/proj.git", "/srv/git/proj.git")]
    assert len(set(seen)) == len(seen) and None not in seen
    assert [repoaddr.address(u) for u in ("", None, "../proj", "https://git.example.invalid/")] == [None] * 4


def test_repo_id_the_user_counts_in_a_path_below_a_home(home, tmp_path):
    """git's path starts in the home of the ssh user, unless it is absolute; `git` is the same for everybody."""
    at = lambda u: repoaddr.address(u.replace("SRV", "srv.example.invalid"))
    own = [at(u) for u in ("alice@SRV:proj.git", "alice@SRV:~/proj", "ssh://alice@SRV/~/proj.git", "ssh://alice:word@SRV:22/~/proj", "bob@SRV:~alice/proj")]
    assert set(own) == {"srv.example.invalid/~alice/proj"}
    assert at("bob@SRV:proj.git") == "srv.example.invalid/~bob/proj"
    assert {at(u) for u in ("alice@SRV:/srv/proj.git", "ssh://bob@SRV/srv/proj", "https://bob@SRV/srv/proj", "git@SRV:srv/proj")} == {"srv.example.invalid/srv/proj"}
    a, b = (checkout(tmp_path / u, f"{u}@srv.example.invalid:proj.git") for u in ("alice", "bob"))
    assert repoid.meet(a) == sha(a) and repoid.meet(b) == sha(b) and repoid.clones(a) == [a]


def test_repo_id_no_password_with_a_slash_in_the_list(home, tmp_path):
    host = "git.example.invalid"
    bad = [f"https://user:se/cret@{host}/team/proj.git", f"https://user:12/cret@{host}/team/proj", f"https://se/cret@{host}/team/proj",
           f"https://us@er:se/cret@{host}/team/proj", f"user:cret@{host}:team/proj", f"user:se/cret@{host}:team/proj", f"ssh://user:se/cret@{host}/team/proj",
           f"https://{host}/team/proj?token=cret", f"helper::https://user:cret@{host}/team/proj", "helper::cret"]
    for i, url in enumerate(bad):
        assert repoaddr.address(url) is None, url
        p = checkout(tmp_path / f"r{i}", url)
        assert repoid.meet(p) == sha(p)
    assert "cret" not in (home / "repos.json").read_text()
    assert repoaddr.address(f"https://user:se%2Fcret@{host}/team/proj.git") == f"{host}/team/proj"


def test_repo_id_origin_as_git_reads_it(tmp_path):
    p = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(p)], check=True)
    assert repoaddr.origin(p) is None
    subprocess.run(["git", "-C", str(p), "remote", "add", "upstream", "https://git.example.invalid/other/x"], check=True)
    assert repoaddr.origin(p) is None
    subprocess.run(["git", "-C", str(p), "remote", "add", "origin", URL], check=True)
    assert repoaddr.origin(p) == "git.example.invalid/team/proj"


# --- which repository ---------------------------------------------------------------------------------------------------
def test_repo_id_known_repositories_keep_the_key_they_have(home, tmp_path):
    """Two old folders with one origin stay two; the files that are there are not written."""
    a, b = checkout(tmp_path / "a", URL), checkout(tmp_path / "b", URL)
    (home / "term").mkdir()
    termrepos._write_registry([{"name": "a", "path": a}, {"name": "b", "path": b}])
    (home / "tasks" / "t1").mkdir(parents=True)
    (home / "tasks" / "t1" / "task.json").write_text(json.dumps({"id": "t1", "title": "x", "repo": a, "status": "done", "created": "2026-01-01T00:00:00"}))
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file()}
    assert (repoid.key(a), repoid.key(b)) == (sha(a), sha(b)) and not (home / "repos.json").exists()       # asking writes nothing
    repoid.meet(checkout(tmp_path / "new"))
    assert {k: r["clones"][0]["path"] for k, r in repoid.table().rows.items()} == {sha(p): p for p in (a, b, str(tmp_path / "new"))}
    assert (logs.repo_key(a), logs.repo_key(b)) == (sha(a), sha(b))
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before} == before


def test_repo_id_a_second_clone_is_known_by_its_origin(home, tmp_path):
    a, b = checkout(tmp_path / "a" / "proj", URL), checkout(tmp_path / "b" / "mine", "git@git.example.invalid:team/proj")
    assert repoid.meet(a) == sha(a)
    assert repoid.key(b) == sha(a) and repoid.clones(b) == [a, b]                   # before it is written down too
    assert repoid.meet(b) == sha(a) and repoid.clones(a) == [a, b]
    assert [c["machine"] for c in repoid.table().rows[sha(a)]["clones"]] == [repoid_rows.machine()] * 2
    assert (repoid.name(b), repoid.main(b), repoid.further(b), repoid.further(a)) == ("proj", a, True, False)
    assert repoid.same(a, b) and termrepos.pane_keys(a)[0] == sha(a) != termrepos.pane_keys(b)[0]       # a pane's folder is its own


def test_repo_id_what_is_a_new_repository(home, tmp_path):
    a, b = checkout(tmp_path / "a", URL), checkout(tmp_path / "b", URL)
    repoid.meet(checkout(tmp_path / "first"))
    for p in (a, b):                                                # two that have it, as from before the list
        repoid._change(lambda rows, p=p: rows.update({sha(p): repoid_rows.new_row(p)}))
    c, none = checkout(tmp_path / "c", URL), checkout(tmp_path / "d")
    assert repoid.meet(c) == sha(c)                                 # not exactly one
    assert repoid.meet(none) == sha(none)                           # a copy without `origin`
    assert repoid.meet(checkout(tmp_path / "e")) == sha(tmp_path / "e")


def test_repo_id_a_worktree_belongs_to_its_main_checkout(home, tmp_path):
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    mq.git("init", "-q", "-b", "main", cwd=main)
    mq.git("commit", "-q", "--allow-empty", "-m", "x", cwd=main)
    rid = repoid.meet(str(main))
    mq.git("worktree", "add", "-q", str(wt), cwd=main)
    assert repoid.key(str(wt)) == rid == repoid.meet(str(wt)) and repoid.clones(str(main)) == [str(main)]


def test_repo_id_a_rename_and_a_folder_moved_by_hand_keep_the_id(home, tmp_path):
    a = git_repo(tmp_path / "a", URL)
    termrepos.register(a)
    rid = repoid.key(a)
    termrepos.rename(a, "b", detach=False)
    b = str(tmp_path / "b")
    assert repoid.key(b) == rid == sha(a) != sha(b) and repoid.key(a) == rid                             # the old path still finds it
    checkout(a)                                                     # another repository in the old place
    assert repoid.meet(a) not in (rid, sha(b)) and repoid.key(b) == rid
    os.rename(b, tmp_path / "moved")
    assert repoid.meet(str(tmp_path / "moved")) == rid and repoid.clones(str(tmp_path / "moved")) == [str(tmp_path / "moved")]


def test_repo_id_a_new_folder_where_a_deleted_repository_once_lay_is_new(home, tmp_path):
    a = git_repo(tmp_path / "a")
    termrepos.register(a)
    rid = repoid.key(a)
    termrepos.rename(a, "b", detach=False)
    shutil.rmtree(tmp_path / "b")
    repoid.drop(str(tmp_path / "b"))
    assert repoid.meet(checkout(a)) != rid
    assert repoid.meet(checkout(tmp_path / "b")) == rid                              # taken back from the Trash


def test_repo_id_a_list_that_cannot_be_read_is_not_written_over(home, tmp_path):
    repoid.meet(checkout(tmp_path / "a"))
    (home / "repos.json").write_text("{broken")
    with pytest.raises(ValueError, match="not readable as the list of repositories"):
        repoid.meet(checkout(tmp_path / "b"))
    assert (home / "repos.json").read_text() == "{broken"


def in_new_process(code, *args, host=None):
    pre = "import sys, socket\n" + (f"socket.gethostname = lambda: {host!r}\n" if host else "") + "from ccbridge import mergeq, repoid\n"
    return subprocess.run([sys.executable, "-c", pre + code, *args], cwd=ROOT, env=dict(os.environ, PYTHONPATH=ROOT), capture_output=True, text=True)


def test_repo_id_a_changed_host_name_keeps_the_ids(home, tmp_path):
    a, b = checkout(tmp_path / "a" / "proj"), checkout(tmp_path / "b")               # no origin
    was, _ = repoid.meet(a), repoid.meet(b)
    assert ccb("repo", "join", b, a)[0] == 0 and repoid.queue_folder(a, record=True) == "proj"
    ask = "print(repoid.meet(sys.argv[1]), repoid.meet(sys.argv[2]), mergeq.folder_of(sys.argv[2]), len(repoid.clones(sys.argv[1])))"
    for host in (None, "the-new-host-name"):
        p = in_new_process(ask, a, b, host=host)
        assert p.stdout.split() == [was, was, "proj", "2"], p.stderr
    doc = json.loads((home / "repos.json").read_text())                             # a file whose rows name the host, as a Mac's may
    for r in doc["repos"].values():
        for c in r["clones"]:
            c["machine"] = "the-old-host-name"
    (home / "repos.json").write_text(json.dumps(doc))
    assert in_new_process(ask, a, b).stdout.split() == [was, was, "proj", "2"]


def test_repo_id_the_machine_kept_in_the_home_counts(home, monkeypatch):
    first = repoid_rows.machine()
    assert not (home / "machine-id").exists()                                       # asking writes nothing
    repoid_rows.keep_machine()
    kept = (home / "machine-id").read_text().strip()
    assert len(kept) == 12 and (kept == first or first == socket.gethostname())      # the latter without /etc/machine-id
    (home / "machine-id").write_text("0123456789ab\n")                              # a home from another computer
    repoid_rows.keep_machine()
    monkeypatch.setattr(socket, "gethostname", lambda: "another-name")
    assert repoid_rows.machine() == "0123456789ab" and [p.name for p in home.iterdir()] == ["machine-id"]


def test_repo_id_an_unreadable_list_gives_no_new_id(home, tmp_path):
    a = git_repo(tmp_path / "a")
    termrepos.register(a)
    was, new = repoid.key(a), str(tmp_path / "new")
    termrepos.rename(a, "new", detach=False)
    ask = "print(repoid.key(sys.argv[1]))"
    assert in_new_process(ask, new).stdout.strip() == was
    f = home / "repos.json"
    good = f.read_text()
    for text in (good[:40], "", "[]", '{"repos": {"x": 1}}'):
        f.write_text(text)
        p = in_new_process(ask, new)
        assert p.returncode != 0 and p.stdout == "" and f"{f} is not readable as the list of repositories" in p.stderr
        assert repoid.key(new) == was                                               # who has read it before goes on with that
    repoid._seen.clear()
    code, out, err = ccb("repo", "clones", new)
    assert code == 2 and out == "" and "is not readable as the list of repositories" in err and "Traceback" not in err
    f.unlink()
    os.mkdir(f)                                                                     # cannot be opened: the same
    assert in_new_process(ask, new).returncode != 0
    os.rmdir(f)
    assert in_new_process(ask, new).returncode == 0                                 # only a missing file is an empty list


def test_repo_id_a_config_that_cannot_be_loaded_ends_nothing(home, tmp_path):
    a = checkout(tmp_path / "a")
    was = repoid.meet(a)
    (home / "config.json").write_text(json.dumps({"pane_ctx_restart": {"a": 1}}))
    with pytest.raises(SystemExit):
        config.load()
    assert repoid.key(a) == was and in_new_process("print(repoid.key(sys.argv[1]))", a).stdout.strip() == was


def test_repo_id_a_local_origin_counts_on_its_own_machine(home, tmp_path):
    up = str(tmp_path / "up.git")
    mine, far = checkout(tmp_path / "mine", up), {"machine": "another-machine", "path": "/srv/x/other"}
    here = {"machine": repoid_rows.machine(), "path": str(tmp_path / "gone")}
    meets = lambda *clones, **more: repoid_rows.meet_in({"r": dict({"clones": list(clones), "origin": "file:" + up}, **more)}, mine)[0]
    assert meets(far) == meets(here, far) == sha(mine)                               # whose folder it was is not known
    assert meets(here) == "r"
    assert meets(far, origin=None, was=[mine]) == sha(mine)                          # a path it had on the other machine
    assert repoid_rows.meet_in({"r": {"clones": [far], "origin": repoaddr.address(URL)}}, checkout(tmp_path / "web", URL))[0] == "r"


def test_repo_id_two_processes_meet_a_new_clone_at_once(home, tmp_path):
    a = checkout(tmp_path / "a", URL)
    repoid.meet(a)
    clones = [checkout(tmp_path / f"c{i}", URL) for i in range(2)]
    assert set(meet_at_once(clones * 2)) == {sha(a)}
    assert list(repoid.table().rows) == [sha(a)] and sorted(repoid.clones(a)) == sorted([a, *clones])


def meet_at_once(paths, *more_path):
    code = ("import sys\nfrom ccbridge import orch_base, repoid\norch_base.refuse_inside_worker = lambda: None\nprint('ready', flush=True)\nsys.stdin.readline()\nprint(repoid.meet(sys.argv[1]))\n")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([ROOT, *more_path]))
    ps = [subprocess.Popen([sys.executable, "-c", code, p], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           env=env, cwd=ROOT) for p in paths]
    for p in ps:
        assert p.stdout.readline() == "ready\n", p.stderr.read()
    for p in ps:
        p.stdin.write("go\n")
        p.stdin.flush()
    out = [p.communicate(timeout=60) for p in ps]
    assert [(e, p.returncode) for (_, e), p in zip(out, ps)] == [("", 0)] * len(ps)
    return [o.strip() for o, _ in out]


# --- what goes by the id ------------------------------------------------------------------------------------------------
def plan(repo, title):
    t = tasks.new_task(title, repo=repo, mode="plan")
    names_store.allocate(t)
    return t


def test_repo_id_clones_share_short_names_log_and_board_row(home, tmp_path):
    a, b, z = checkout(tmp_path / "x" / "proj", URL), checkout(tmp_path / "y" / "proj", URL), checkout(tmp_path / "z" / "proj")
    ps = [plan(r, f"plan {i}") for i, r in enumerate((a, b, z))]
    assert [names.ref(p.id) for p in ps] == ["P1", "P2", "P1"]                      # z is another repository of that name
    assert names.resolve("P2", repo=a) == names.resolve("P2", repo=b) == ps[1].id
    assert [webparts.project_of({"repo": r}) for r in (a, b, z)] == ["proj", "proj", f"proj-{sha(z)}"]
    for r, text in ((a, "from a"), (b, "from b"), (z, "from z")):
        logs.write(text, repo=r, by="t", kind="milestone")
    msgs = lambda r: sorted(x["msg"] for x in logread.query("claude", logs.repo_key(r))["lines"])
    assert (msgs(a), msgs(b), msgs(z)) == (["from a", "from b"], ["from a", "from b"], ["from z"])


def test_repo_id_the_board_finds_the_pane_of_an_owner_by_its_folder(home, tmp_path, monkeypatch):
    """A pane is called after its folder, a repository's row after its label: the first clone's name, or `<name>-<id>`."""
    a, b, z = checkout(tmp_path / "x" / "proj", URL), checkout(tmp_path / "y" / "mine", URL), checkout(tmp_path / "z" / "proj")
    for r in (a, b, z):
        repoid.meet(r)
    pane = lambda who, r: (overview_feed.owner_pane(who, repoid.label(r), repoid.key(r)) or {}).get("pane")
    assert [pane("proj/p1", a), pane("mine/p2", a), pane("mine/p2", b), pane("proj/p3", z), pane("proj/eureka", z)] == [1, 2, 2, 3, 7]
    assert pane("mine/p2", z) is None and pane("other/p1", a) is None and pane("ana:proj/p3", z) is None
    monkeypatch.setattr(orch_ident, "person", lambda: "ana")
    assert pane("ana:proj/p3", z) == 3 and pane("ana:mine/p2", b) == 2 and pane("proj/p3", z) is None


def two_clones(tmp_path, first="proj", second="mine"):
    a, b = git_repo(tmp_path / "x" / first, URL), git_repo(tmp_path / "y" / second, URL)
    termrepos.register(a), termrepos.register(b)
    assert repoid.key(a) == repoid.key(b) and repoid.main(b) == a
    return a, b


def test_repo_id_forget_of_the_first_clone_keeps_the_log_of_the_other(home, tmp_path):
    a, b = two_clones(tmp_path)
    msgs = lambda r: sorted(x["msg"] for x in logread.query("claude", logs.repo_key(r))["lines"])
    say = lambda text, r: logs.write(text, repo=r, by="t", kind="milestone")
    tasks.new_task("old", repo=a, mode="plan").update(status="done")
    say("1 from a", a), say("2 from b", b)
    shutil.rmtree(a)
    say("3 while a is missing", b)
    assert msgs(b) == ["1 from a", "2 from b", "3 while a is missing"]
    termforget.forget(a, confirm_name="proj")
    say("4 after", b)
    want = ["1 from a", "2 from b", "3 while a is missing", "4 after"]
    assert msgs(b) == want
    time.sleep(1.1)                                                                 # a line has whole seconds
    other = checkout(a)                                                             # another repository where the first clone lay
    repoid.meet(other)
    say("other", other)
    assert repoid.key(other) != repoid.key(b) and msgs(other) == ["other"] and msgs(b) == want
    termrepos.rename(b, "later", detach=False)
    b = str(tmp_path / "y" / "later")
    say("5 renamed", b)
    assert msgs(b) == want + ["5 renamed"] and msgs(other) == ["other"]


def test_repo_id_the_log_goes_along_with_a_folder_moved_by_hand(home, tmp_path):
    a, c = checkout(tmp_path / "a", URL), str(tmp_path / "c")
    msgs = lambda r: sorted(x["msg"] for x in logread.query("claude", logs.repo_key(r))["lines"])
    repoid.meet(a)
    logs.write("before", repo=a, by="t", kind="milestone")
    os.rename(a, c)
    logs.write("moved", repo=c, by="t", kind="milestone")
    assert msgs(c) == ["before", "moved"]
    assert repoid.meet(c) == sha(a) and repoid.name(c) == "c"
    logs.write("met", repo=c, by="t", kind="milestone")
    assert msgs(c) == ["before", "met", "moved"]


def test_repo_id_settings_stay_when_the_first_clone_is_gone(home, tmp_path):
    (home / "config.json").write_text(json.dumps({"merge_queue": {"proj": True}, "merge_suite": {"proj": "run-the-suite"}}))
    a, b = two_clones(tmp_path)
    ask = lambda p: (mergeq.queue_on(config.load(), p), mergeq.suite_command(config.load(), p), repoid.name(p), termlaunch.files_name(p), mergeq.folder_of(p))
    want = (True, "run-the-suite", "proj", "proj", "proj")
    assert ask(b) == want
    shutil.rmtree(a)
    assert ask(b) == want and repoid.named("proj") == [b]                            # only missing: a disk that is not there
    repoid.drop(a)
    assert ask(b) == want and repoid.clones(b) == [b]
    assert in_new_process("print(repoid.name(sys.argv[1]))", b).stdout.strip() == "proj"
    p = plan(b, "one")
    assert names.resolve("P1", repo=b) == p.id and [x["id"] for x in termpoll.plan_labels(b)] == [p.id]
    z = checkout(tmp_path / "z" / "proj")                                           # another one of that name: told apart, as ever
    repoid.meet(z)
    with pytest.raises(repoid.Ambiguous):
        mergeq.queue_on(config.load(), b)
    shutil.rmtree(z)
    p.update(status="done")
    termrepos.rename(b, "later", detach=False)                                      # only a rename changes the name
    assert repoid.name(str(tmp_path / "y" / "later")) == "later"
    with pytest.raises(ValueError, match="no suite command for later"):
        mergeq.suite_to_run(config.load(), str(tmp_path / "y" / "later"))


def pane_notes(p, text=None):
    f = termlaunch.notes_path(termlaunch.files_name(p), list(termlaunch.CLAUDE_PANES)[0])
    if text:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return f.read_text() if f.exists() else None


def test_repo_id_a_rename_to_the_kept_name_keeps_the_notes(home, tmp_path):
    a, b = two_clones(tmp_path)
    pane_notes(b, "my notes")
    shutil.rmtree(a)
    repoid.drop(a)
    assert repoid.name(b) == "proj" and pane_notes(b) == "my notes"
    assert not termrepos.rename(b, "proj", detach=False).get("kept")
    b = str(tmp_path / "y" / "proj")
    assert (repoid.name(b), termlaunch.files_name(b), pane_notes(b)) == ("proj", "proj", "my notes")
    termrepos.rename(b, "later", detach=False)                                      # and an ordinary one takes them along
    assert pane_notes(str(tmp_path / "y" / "later")) == "my notes"


def test_repo_id_a_rename_of_a_further_clone_leaves_the_notes(home, tmp_path):
    a, b = two_clones(tmp_path)
    pane_notes(a, "our notes")
    termrepos.rename(b, "other", detach=False)
    b = str(tmp_path / "y" / "other")
    assert repoid.name(b) == "proj" and pane_notes(a) == pane_notes(b) == "our notes"


def test_repo_id_a_rename_to_the_name_of_another_repository(home, tmp_path):
    a, z = git_repo(tmp_path / "x" / "proj"), git_repo(tmp_path / "z" / "mine")
    termrepos.register(a), termrepos.register(z)
    pane_notes(a, "of a"), pane_notes(z, "of z")
    termrepos.rename(z, "proj", detach=False)
    z = str(tmp_path / "z" / "proj")
    assert termlaunch.files_name(z) == f"proj-{repoid.key(z)}" and (pane_notes(a), pane_notes(z)) == ("of a", "of z")


def test_repo_id_the_kept_name_is_of_one_machine():
    clone = lambda m, p: {"machine": m, "path": p}
    rows = {"r": {"clones": [clone("m1", "/x/proj"), clone("m1", "/x/mine"), clone("m2", "/y/foo")]}}
    called = lambda: [repoid_rows.Table(rows, m).called(rows["r"]) for m in ("m1", "m2")]
    assert called() == ["proj", "foo"]
    repoid_rows.drop_in(rows, "/x/proj", "m1")
    assert called() == ["proj", "foo"]
    repoid_rows.move_in(rows, "/y/foo", "/y/bar", "m2")
    assert called() == ["proj", "bar"]
    repoid_rows.move_in(rows, "/x/mine", "/x/new", "m1")
    assert called() == ["new", "bar"] and "names" not in rows["r"]


def test_repo_id_the_mark_of_a_second_name_is_of_one_machine(tmp_path):
    z = checkout(tmp_path / "z" / "proj")
    rows = {"r": {"clones": [{"machine": "m1", "path": "/x/proj"}, {"machine": "m2", "path": "/y/foo"}]}, "z": {"clones": [{"machine": "m1", "path": z}]}}
    second = lambda: [repoid_rows.Table(rows, m).second(rows["r"]) for m in ("m1", "m2")]
    repoid_rows.name_in(rows, "r", "m1")
    assert second() == [True, False]
    repoid_rows.move_in(rows, "/y/foo", "/y/bar", "m2")
    assert second() == [True, False]
    repoid_rows.move_in(rows, "/x/proj", "/x/new", "m1")
    assert second() == [False, False] and "second" not in rows["r"]


def test_repo_id_a_new_repository_at_a_forgotten_path_has_its_own_name(home, tmp_path):
    a, b = two_clones(tmp_path)
    for p in (a, b):
        shutil.rmtree(p)
        repoid.drop(p)
    checkout(b, URL)                                                                # the same one put back
    assert repoid.meet(b) == sha(a) and repoid.name(b) == "proj"
    shutil.rmtree(b)
    repoid.drop(b)
    checkout(b)                                                                     # another one
    repoid.meet(b)
    assert repoid.name(b) == "mine" and "origin" not in repoid.table().rows[repoid.key(b)]


def delete(p, tmp_path):
    """`repo delete` into a folder of the test. -> the manifest"""
    tasks.new_task(f"a plan {time.time_ns()}", repo=p, mode="plan").update(status="done")            # two in one second: two names
    to = str(tmp_path / f"bin-{time.time_ns()}")
    out = termdelete.delete(p, confirm_name=os.path.basename(p), mover=lambda real: os.rename(real, to) or to)
    assert not os.path.exists(p), out
    return os.path.join(out["history_trashed_to"], "manifest.json")


@pytest.fixture
def bin_(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "user" / "data"))


def test_repo_id_a_restore_with_a_later_origin_keeps_name_and_notes(home, tmp_path, bin_):
    a, z = git_repo(tmp_path / "x" / "proj"), git_repo(tmp_path / "z" / "proj")
    termrepos.register(a), termrepos.register(z)
    mq.git("remote", "add", "origin", URL, cwd=a)
    pane_notes(a, "of a"), pane_notes(z, "of z")
    was = [(repoid.key(p), termlaunch.files_name(p)) for p in (a, z)]
    for p in (a, z):                                                                # z has the mark, and keeps it
        termback.restore(delete(p, tmp_path))
        assert [(repoid.key(q), termlaunch.files_name(q)) for q in (a, z)] == was
        assert (pane_notes(a), pane_notes(z)) == ("of a", "of z")


def test_repo_id_a_restore_after_another_one_took_the_name(home, tmp_path, bin_):
    a = git_repo(tmp_path / "x" / "proj")
    termrepos.register(a)
    pane_notes(a, "of a")
    m = delete(a, tmp_path)
    z = git_repo(tmp_path / "z" / "proj")
    termrepos.register(z)
    assert termlaunch.files_name(z) == "proj" and pane_notes(z) is None
    termback.restore(m)
    assert termlaunch.files_name(a) == f"proj-{sha(a)}" and (pane_notes(a), pane_notes(z)) == ("of a", None)


@pytest.mark.parametrize("url", [URL, None])
def test_repo_id_a_restore_of_the_last_clone_here_keeps_the_name(tmp_path, url):
    mine, new = checkout(tmp_path / "mine", url), checkout(tmp_path / "new", url)
    clone = lambda m, p: {"machine": m, "path": p}
    rows = {"r": dict({"clones": [clone("m1", "/x/proj"), clone("m1", mine), clone("m2", "/y/foo")]}, **({"origin": repoaddr.address(url)} if url else {}))}
    called = lambda: [repoid_rows.Table(rows, m).called(rows["r"]) for m in ("m1", "m2")]
    repoid_rows.drop_in(rows, "/x/proj", "m1")
    repoid_rows.drop_in(rows, mine, "m1")
    assert [c["machine"] for c in rows["r"]["clones"]] == ["m2"]
    left = json.loads(json.dumps(rows))
    assert repoid_rows.meet_in(rows, mine, "m1", back=True) == ("r", True) and called() == ["proj", "foo"]
    if url:                                                                         # met again without the command; another folder
        rows = json.loads(json.dumps(left))
        assert repoid_rows.meet_in(rows, mine, "m1")[0] == "r" and called() == ["proj", "foo"]
        rows = left
        assert repoid_rows.meet_in(rows, new, "m1")[0] == "r" and called() == ["new", "foo"]


def joined(tmp_path):
    """Two clones without `origin`, one repository by `repo join`; it is called proj."""
    a, b = git_repo(tmp_path / "x" / "proj"), git_repo(tmp_path / "y" / "mine")
    termrepos.register(a)
    assert ccb("repo", "join", b, a)[0] == 0
    termrepos.register(b)
    pane_notes(a, "ours")
    return a, b


def is_one(a, b, rid):
    assert [(repoid.key(p), repoid.name(p), termlaunch.files_name(p), pane_notes(p)) for p in (a, b)] == [(rid, "proj", "proj", "ours")] * 2


def test_repo_id_a_restore_of_one_of_two_joined_clones_keeps_the_id(home, tmp_path, bin_):
    a, b = joined(tmp_path)
    for p in (b, a, b):                                                             # a further clone, the first one, the one that was second
        termback.restore(delete(p, tmp_path))
        is_one(a, b, sha(a))
        assert "left" not in repoid.table().rows[sha(a)]


@pytest.mark.parametrize("order", ["abab", "abba", "baab", "baba"])
def test_repo_id_a_restore_of_both_joined_clones_in_any_order(home, tmp_path, bin_, order):
    a, b = joined(tmp_path)
    where = {"a": a, "b": b}
    m = {k: delete(where[k], tmp_path) for k in order[:2]}
    for k in order[2:]:
        termback.restore(m[k])
        assert (repoid.key(where[k]), repoid.name(where[k]), pane_notes(where[k])) == (sha(a), "proj", "ours" if k == order[1] or k == order[3] else None)
    is_one(a, b, sha(a))


def test_repo_id_a_restore_leaves_a_clone_that_is_only_missing(home, tmp_path, bin_):
    a, b = joined(tmp_path)
    m = delete(b, tmp_path)
    os.rename(a, str(tmp_path / "away"))
    termback.restore(m)
    os.rename(str(tmp_path / "away"), a)
    is_one(a, b, sha(a))


def test_repo_id_a_restore_ignores_a_repository_that_left_the_path_before(home, tmp_path, bin_):
    a = git_repo(tmp_path / "proj")
    termrepos.register(a)
    old = repoid.key(a)
    termrepos.rename(a, "older", detach=False)
    b, a = str(tmp_path / "older"), git_repo(tmp_path / "proj", URL)
    termrepos.register(a)
    rid = repoid.key(a)
    assert ccb("repo", "join", b, a)[0] == 0 and rid != old
    termback.restore(delete(a, tmp_path))
    assert repoid.key(a) == repoid.key(b) == rid


def test_repo_id_the_last_deletion_of_a_path_counts(home, tmp_path):
    a, b = joined(tmp_path)
    shutil.rmtree(b)
    repoid.drop(b)
    checkout(b)                                                                     # another repository, deleted there later
    new = repoid.meet(b)
    assert new != sha(a)
    shutil.rmtree(b)
    repoid.drop(b)
    checkout(b)
    assert repoid.back(b) == new and repoid.key(a) == sha(a)


def test_repo_id_a_restore_takes_the_path_from_one_that_is_gone(home, tmp_path):
    a, b = joined(tmp_path)
    shutil.rmtree(b)
    repoid.drop(b)
    checkout(b)
    new = repoid.meet(b)
    shutil.rmtree(b)                                                                # by hand: nobody said so
    checkout(b)
    assert repoid.back(b) == sha(a) and repoid.key(b) == sha(a) and repoid.table().rows[new]["clones"] == []


def test_repo_id_deleted_clones_go_along_with_a_join(home, tmp_path):
    a, b = joined(tmp_path)
    c = checkout(tmp_path / "c")
    shutil.rmtree(b)
    repoid.drop(b)
    repoid.join(a, c)
    checkout(b)
    assert repoid.back(b) == repoid.key(a) == sha(c)


def test_repo_id_a_join_leaves_the_deleted_clones_of_others():
    clone = lambda p: {"machine": "m1", "path": p}
    dead = {"clones": [], "left": [clone("/x/old")], "gone": True}
    rows = {"dead": dict(dead), "a": {"clones": [clone("/x/a")]}, "b": {"clones": [clone("/x/b")]}}
    repoid_rows.join_in(rows, "/x/b", "a", "m1")
    assert rows["dead"] == dead and "left" not in rows["a"] and repoid_rows.Table(rows, "m1").put_back("/x/old") == "dead"


def test_repo_id_a_restored_last_clone_is_no_deleted_one(home, tmp_path, bin_):
    a = git_repo(tmp_path / "proj")
    termrepos.register(a)
    m = delete(a, tmp_path)
    assert [c["path"] for c in repoid.table().rows[sha(a)]["left"]] == [a]
    termback.restore(m)
    assert repoid.key(a) == sha(a) and "left" not in repoid.table().rows[sha(a)]


def test_repo_id_a_killed_restore_is_finished_by_the_same_command(home, tmp_path, bin_, monkeypatch):
    a, b = two_clones(tmp_path)
    pane_notes(a, "ours")
    tasks.new_task("old", repo=a, mode="plan").update(status="done")
    shutil.rmtree(a)
    termforget.forget(a, confirm_name="proj")
    m = delete(b, tmp_path)
    z = git_repo(tmp_path / "z" / "proj")
    termrepos.register(z)

    def killed(*_a):
        raise KeyboardInterrupt
    with monkeypatch.context() as mp:
        mp.setattr(termdelete, "_restore", killed)
        with pytest.raises(KeyboardInterrupt):
            termback.restore(m)
    assert termback.restore(m)["notes"] == []
    assert (termlaunch.files_name(b), pane_notes(b), pane_notes(z)) == (f"proj-{sha(a)}", "ours", None)


def test_repo_id_two_folders_of_one_name_share_nothing(home, tmp_path):
    a, z = checkout(tmp_path / "x" / "proj", URL), checkout(tmp_path / "z" / "proj")
    repoid.meet(a), repoid.meet(z)
    assert repoid.key(a) != repoid.key(z)
    assert (mergeq.folder_of(a), mergeq.folder_of(z)) != ("proj", "proj") and mergeq.folder_of(a) != mergeq.folder_of(z)
    assert termlaunch.files_name(a) == "proj" and termlaunch.files_name(z) == f"proj-{sha(z)}"            # notes, reports
    for values in ({"proj": True}, {sha(a): True, "proj": True}):
        with pytest.raises(repoid.Ambiguous) as e:
            repoid.setting(values, z)
        assert a in str(e.value) and z in str(e.value)
    assert repoid.setting({sha(a): 1, sha(z): 2}, a) == 1 and repoid.setting({sha(a): 1, sha(z): 2}, z) == 2
    assert repoid.setting({"other": True}, a) is None
    code, _, err = ccb("merge", "status", "--repo", "proj")
    assert code == 2 and a in err and z in err


def test_repo_id_test_containers_find_the_setting_through_the_id(home, tmp_path):
    a, b = checkout(tmp_path / "x" / "proj", URL), checkout(tmp_path / "y" / "mine", URL)
    repoid.meet(a), repoid.meet(b)
    assert repoid.listed(["proj"], b) and not repoid.listed(["mine"], b)


# --- by hand ------------------------------------------------------------------------------------------------------------
def test_repo_id_join_show_and_leave(home, tmp_path):
    a, b = checkout(tmp_path / "a"), checkout(tmp_path / "b")
    repoid.meet(a), repoid.meet(b)
    code, out, err = ccb("repo", "join", b, a)
    assert code == 0 and f"{b} is now a clone of {a} ({sha(a)})" in out, err
    assert repoid.key(b) == sha(a) and ccb("repo", "join", b, a)[1].startswith(f"{b} was already")
    doc = json.loads(ccb("repo", "clones", a, "--json")[1])
    assert [(r["id"], [c["path"] for c in r["clones"]]) for r in doc] == [(sha(a), [a, b])]
    code, out, err = ccb("repo", "leave", a)
    assert code != 0 and "first or only clone" in err and repoid.clones(a) == [a, b]
    code, out, err = ccb("repo", "leave", b)
    assert code == 0 and repoid.key(b) != sha(a) and repoid.clones(a) == [a], err
    assert ccb("repo", "leave", b)[0] != 0
    assert ccb("repo", "join", str(tmp_path), a)[0] != 0                             # no checkout


def test_repo_id_a_joined_clone_counts_at_once_in_a_process_that_runs(home, tmp_path):
    """The board: it has read the short names before, and learns of the change without a restart."""
    a, b, c = checkout(tmp_path / "a" / "proj"), checkout(tmp_path / "b" / "mine"), checkout(tmp_path / "c" / "proj")
    pa, pb, pc = (plan(r, x) for r, x in ((a, "one"), (b, "two"), (c, "three")))
    ids = lambda r: [x["id"] for x in termpoll.plan_labels(r)]
    assert [ids(r) for r in (a, b, c)] == [[pa.id], [pb.id], [pc.id]]                # not those of the other `proj`
    assert names.resolve("P1", repo=b) == pb.id
    assert ccb("repo", "join", b, a)[0] == 0
    assert set(ids(a)) == set(ids(b)) == {pa.id, pb.id} and ids(c) == [pc.id]
    with pytest.raises(names.RefError, match="ambiguous"):
        names.resolve("P1", repo=a)
    assert names.ref(plan(b, "four").id) == "P2"


def test_repo_id_join_and_leave_wait_for_open_panes(home, tmp_path, monkeypatch):
    a, b = checkout(tmp_path / "a"), checkout(tmp_path / "b")
    repoid.meet(a), repoid.meet(b)
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {"b/p1": b})
    code, _, err = ccb("repo", "join", b, a)
    assert code != 0 and "close its panes first: b/p1" in err and repoid.key(b) == sha(b)


# --- the merge queue ----------------------------------------------------------------------------------------------------
class TestRepoIdQueue(mq.MQBase):
    def setUp(self):
        super().setUp()
        up = self.tmp / "up.git"
        mq.git("clone", "-q", "--bare", str(self.repo), str(up), cwd=self.tmp)
        mq.git("remote", "add", "origin", str(up), cwd=self.repo)
        self.other = self.tmp / "second" / "mine"
        self.other.parent.mkdir()
        mq.git("clone", "-q", str(up), str(self.other), cwd=self.tmp)

    def main_of(self, repo):
        return mq.git("rev-parse", "main", cwd=repo).strip()

    def test_repo_id_two_clones_one_queue_one_main(self):
        a, b = self.task("a", {"a.txt": "a\n"}), self.task("b", {"b.txt": "b\n"}, repo=self.other)
        self.enqueue(a, b)
        self.assertEqual((mergeq.names(), self.spawned), (["proj"], ["proj", "proj"]))
        self.run_queue()
        self.assertEqual([self.results()[t.id]["state"] for t in (a, b)], ["done", "done"])
        self.assertEqual(len(self.runs()), 1)                                       # tested together, on one main
        self.assertEqual(self.main_files(), ["README.md", "a.txt", "b.txt"])
        self.assertEqual(self.main_of(self.repo), self.main_of(self.other))
        self.assertTrue((self.other / "a.txt").exists())
        c = self.task("c", {"c.txt": "c\n"}, repo=self.other)
        self.enqueue(c)
        self.run_queue()
        self.assertEqual((self.results()[c.id]["state"], "c.txt" in self.main_files()), ("done", True))

    def test_repo_id_a_clone_with_changed_files_stays_and_the_log_says_so(self):
        a = self.task("a", {"a.txt": "a\n"})
        repoid.meet(str(self.repo)), repoid.meet(str(self.other))
        (self.other / "README.md").write_text("mine\n")
        was = self.main_of(self.other)
        self.enqueue(a)
        self.run_queue()
        self.assertEqual((self.results()[a.id]["state"], self.main_of(self.other)), ("done", was))
        self.assertEqual((self.other / "README.md").read_text(), "mine\n")
        self.assertIn(f"main of the clone {self.other} is not brought along", (mergeq.qdir("proj") / "events.log").read_text())

    def test_repo_id_an_ignored_file_of_a_clone_is_not_overwritten(self):
        a = self.task("a", {"local.txt": "theirs\n"})
        repoid.meet(str(self.repo)), repoid.meet(str(self.other))
        (self.other / ".git" / "info" / "exclude").write_text("local.txt\n")
        (self.other / "local.txt").write_text("mine\n")
        was = self.main_of(self.other)
        self.enqueue(a)
        self.run_queue()
        self.assertEqual((self.results()[a.id]["state"], self.main_of(self.other)), ("done", was))
        self.assertEqual((self.other / "local.txt").read_text(), "mine\n")
        self.assertIn(f"main of the clone {self.other} is not brought along", (mergeq.qdir("proj") / "events.log").read_text())

    def test_repo_id_a_queue_from_before_a_move_by_hand_is_found(self):
        old, z = str(self.tmp / "old" / "proj"), checkout(self.tmp / "z" / "proj")
        t = self.task("a", {"a.txt": "a\n"})
        mergeq.update("proj", lambda st: st.update(repo=old))
        self.assertEqual(mergeq.folder_of(str(self.repo)), "proj")                  # the only one of that name
        repoid.meet(str(self.repo)), repoid.meet(z)
        self.assertEqual({mergeq.folder_of(p) for p in (str(self.repo), z)} & {"proj"}, set())      # two: whose it is cannot be told
        mergeq.update("proj", lambda st: st.update(queue=[{"task": t.id}]))          # its task tells
        self.assertEqual((mergeq.folder_of(str(self.repo)), mergeq.folder_of(z)), ("proj", f"proj-{sha(z)}"))
        self.assertEqual(mergeq.folder_of(str(self.repo), record=True), "proj")
        mergeq.update("proj", lambda st: st.update(queue=[]))
        self.assertEqual(mergeq.folder_of(str(self.repo)), "proj")

    def test_repo_id_a_queue_keeps_its_folder_after_a_rename(self):
        self.enqueue(self.task("a", {"a.txt": "a\n"}))
        self.run_queue()
        new = self.tmp / "renamed"
        repoid.move(str(self.repo), str(new), [])
        os.rename(self.repo, new)
        self.assertEqual((mergeq.folder_of(str(new)), mergeq.name_of(str(new))), ("proj", "renamed"))

    def test_repo_id_a_queue_from_before_is_found(self):
        """state.json of a home without repos.json: its folder stays, and it is that repository's."""
        mergeq.update("proj", lambda st: st.update(repo=str(self.repo)))
        self.assertEqual(mergeq.folder_of(str(self.repo)), "proj")
        z = self.tmp / "z" / "proj"
        checkout(z)
        self.assertEqual(mergeq.folder_of(str(z)), f"proj-{sha(z)}")


# --- the store ----------------------------------------------------------------------------------------------------------
def rows(db):
    return {k: (path, name, doc) for k, path, name, doc in db.admin("SELECT key, path, name, doc FROM repos ORDER BY key")}


def test_store_repo_id_clones_are_in_the_row(on, tmp_path):
    a, b, z = checkout(tmp_path / "x" / "proj", URL), checkout(tmp_path / "y" / "mine", URL), checkout(tmp_path / "z" / "proj")
    ps = [plan(r, f"plan {i}") for i, r in enumerate((a, b, z))]
    here, got = (config.home() / "machine-id").read_text().strip(), rows(on)
    assert repoid_rows.machine() == here != store.host()
    assert set(got) == {sha(a), sha(z)} and got[sha(a)][:2] == (a, "proj")
    assert got[sha(a)][2]["clones"] == [{"machine": here, "path": a}, {"machine": here, "path": b}]
    assert dict(on.admin("SELECT id, repo FROM tasks")) == {ps[0].id: sha(a), ps[1].id: sha(a), ps[2].id: sha(z)}
    assert [names.ref(p.id) for p in ps] == ["P1", "P2", "P1"]
    assert not (config.home() / "repos.json").exists()


def test_store_repo_id_found_by_machine_and_path(on, tmp_path):
    """The same path on another machine is another folder; a row from before the list counts as on this machine."""
    a, b = checkout(tmp_path / "a"), checkout(tmp_path / "b")
    on.admin("INSERT INTO repos (key, path, name, doc) VALUES ('far', %s, 'a', %s), ('old', %s, 'b', '{\"of\": 1}')",
             (a, json.dumps({"clones": [{"machine": "elsewhere", "path": a}]}), b))
    assert repoid.meet(a) == sha(a) and repoid.meet(b) == "old"
    assert rows(on)["far"][2]["clones"] == [{"machine": "elsewhere", "path": a}] and rows(on)["old"][2] == {"of": 1}


def test_store_repo_id_the_name_stays_and_so_does_the_machine(on, tmp_path, monkeypatch):
    a, b = checkout(tmp_path / "x" / "proj", URL), checkout(tmp_path / "y" / "mine", URL)
    repoid.meet(a), repoid.meet(b)
    monkeypatch.setattr(socket, "gethostname", lambda: "the-new-host-name")
    repoid._seen.clear()
    assert repoid.meet(b) == sha(a) and repoid.clones(b) == [a, b]
    shutil.rmtree(a)
    repoid.drop(a)
    got = rows(on)[sha(a)]
    assert got[:2] == (b, "proj") and got[2]["names"] == {repoid_rows.machine(): "proj"} and repoid.name(b) == "proj" and [c["path"] for c in got[2]["clones"]] == [b]


def test_store_repo_id_two_processes_make_one_row(on, tmp_path):
    new = [checkout(tmp_path / f"c{i}", URL) for i in range(2)]
    got = set(meet_at_once(new * 2, store_cluster.client()))                                # no row yet, two clones, each met by two processes
    assert len(got) == 1 and list(rows(on)) == list(got) and got <= {sha(p) for p in new}
    assert sorted(c["path"] for c in rows(on)[got.pop()][2]["clones"]) == sorted(new)


def test_store_repo_id_the_second_waits_and_finds_the_row(on, tmp_path):
    """Forced: the first has decided and not committed when the second asks."""
    a, b = checkout(tmp_path / "a", URL), checkout(tmp_path / "b", URL)
    w, _ = store_people.writer("repositories")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([ROOT, store_cluster.client()]))
    with w.transaction() as tx:
        assert store_repos.meet_in(tx, a) == sha(a)
        p = subprocess.Popen([sys.executable, "-c", "import sys\nfrom ccbridge import orch_base, repoid\n"
                              "orch_base.refuse_inside_worker = lambda: None\nprint(repoid.meet(sys.argv[1]))", b], env=env, cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        end = time.time() + 20
        while not on.admin("SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted") and time.time() < end:
            time.sleep(0.05)
        assert p.poll() is None and time.time() < end
    out, err = p.communicate(timeout=30)
    assert (out.strip(), err) == (sha(a), "") and list(rows(on)) == [sha(a)]


def test_store_repo_id_a_rename_keeps_key_and_tasks(on, tmp_path):
    a = git_repo(tmp_path / "a", URL)
    termrepos.register(a)
    p = plan(a, "one")
    p.update(status="done")
    termrepos.rename(a, "b", detach=False)
    b = str(tmp_path / "b")
    got = rows(on)
    assert list(got) == [sha(a)] and got[sha(a)][:2] == (b, "b") and got[sha(a)][2]["was"] == [a]
    assert repoid.key(b) == sha(a) and on.admin("SELECT repo FROM tasks") == [(sha(a),)] and names.resolve("P1", repo=b) == p.id


def test_store_repo_id_a_rename_takes_the_notes_to_the_right_name(on, tmp_path):
    a, b = two_clones(tmp_path)
    pane_notes(b, "my notes")
    shutil.rmtree(a)
    repoid.drop(a)
    termrepos.rename(b, "proj", detach=False)
    b = str(tmp_path / "y" / "proj")
    assert (termlaunch.files_name(b), pane_notes(b)) == ("proj", "my notes") and "names" not in rows(on)[repoid.key(b)][2]
    z = git_repo(tmp_path / "z" / "third")
    termrepos.register(z)
    pane_notes(z, "of z")
    termrepos.rename(z, "proj", detach=False)
    z = str(tmp_path / "z" / "proj")
    assert termlaunch.files_name(z) == f"proj-{repoid.key(z)}" and (pane_notes(b), pane_notes(z)) == ("my notes", "of z")


@pytest.mark.parametrize("url", [URL, None])
def test_store_repo_id_a_restore_beside_a_clone_on_another_machine(on, tmp_path, bin_, url):
    """The whole command: the last clone here comes back with id, name and notes, while the row has a clone elsewhere."""
    a, b = git_repo(tmp_path / "x" / "proj", url), git_repo(tmp_path / "y" / "mine", url)
    z = git_repo(tmp_path / "z" / "proj")
    termrepos.register(a), termrepos.register(z)
    assert url or ccb("repo", "join", b, a)[0] == 0
    termrepos.register(b)
    far = {"machine": "elsewhere", "path": "/y/foo"}
    store_repos.change(lambda rows: rows[sha(a)]["clones"].append(far))
    pane_notes(a, "ours"), pane_notes(z, "of z")
    shutil.rmtree(a)
    repoid.drop(a)
    assert (repoid.key(b), termlaunch.files_name(b), pane_notes(b)) == (sha(a), "proj", "ours")
    m = delete(b, tmp_path)
    assert rows(on)[sha(a)][2]["clones"] == [far]
    termback.restore(m)
    assert (repoid.key(b), termlaunch.files_name(b), pane_notes(b), pane_notes(z)) == (sha(a), "proj", "ours", "of z")


def test_store_repo_id_a_restore_of_a_joined_clone(on, tmp_path, bin_):
    a, b = joined(tmp_path)
    for p in (b, a):
        m = delete(p, tmp_path)
        assert [c["path"] for c in rows(on)[sha(a)][2]["left"]] == [p]
        termback.restore(m)
        is_one(a, b, sha(a))
    assert list(rows(on)) == [sha(a)]


def test_store_repo_id_join_and_leave_take_the_tasks_along(on, tmp_path):
    a, b = checkout(tmp_path / "a"), checkout(tmp_path / "b")
    pa, pb = (tasks.new_task(x, repo=r, mode="plan") for x, r in (("one", a), ("two", b)))
    whose = lambda: dict(on.admin("SELECT id, repo FROM tasks"))
    assert whose() == {pa.id: sha(a), pb.id: sha(b)}
    assert ccb("repo", "join", b, a)[0] == 0 and whose() == {pa.id: sha(a), pb.id: sha(a)}
    assert ccb("repo", "leave", b)[0] == 0 and whose()[pa.id] == sha(a)
    assert whose()[pb.id] == repoid.key(b) != sha(a)


def test_store_repo_id_private_goes_for_every_clone(on, tmp_path):
    a, b = checkout(tmp_path / "a", URL), checkout(tmp_path / "b", URL)
    repoid.meet(a), repoid.meet(b)
    code, out, err = ccb("repo", "private", b)
    assert code == 0, err
    assert on.admin("SELECT key, person FROM repos") == [(sha(a), "ve")]
    assert "already" in ccb("repo", "private", a)[1]
