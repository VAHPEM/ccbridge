# -*- coding: utf-8 -*-
"""`ccbridge test`: whose setup counts, what the image is built from, the exact container, the exit codes, who may ask. A
fake docker (testenv_world.py); the real one: test_testenv_live.py."""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testenv_world import ENV, World, git, write  # noqa: E402

from ccbridge import cli, cli_test, config, orchestrator, testenv, testenv_setup  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="`ccbridge test` runs on Linux only")


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_env_run_exact_docker_arguments(w):
    p = w.run()
    assert p.returncode == 0, p.out
    (got,) = w.calls("run")
    name, stage = got[got.index("--name") + 1], got[got.index("--mount") + 1].split("source=")[1].split(",")[0]
    owner = [x for x in got if x.startswith("ccbridge.test.owner=")][0].split("=")[1]
    assert name.startswith("ccb-test-product-") and stage.startswith(str(w.home / "testenv" / "run-"))
    assert owner.endswith(testenv.proctree.pid_space())
    pid, _, start = owner.partition("@")[0].partition(":")
    assert name.split("-")[3] == pid and start.isdigit()
    uid, gid = os.getuid() or 65534, os.getgid() or 65534
    fs = f"rw,exec,nosuid,nodev,size=2g,uid={uid},gid={gid}"
    proxies = [x for n in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY") for v in (n, n.lower())
               for x in ("--env", v + "=")]
    assert got == [
        "run", "--rm", "--init", "--interactive", "--pull", "never", "--name", name, "--label", "ccbridge.test=1", "--label",
        "ccbridge.test.repo=product", "--label", "ccbridge.test.owner=" + owner, "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "1024", "--shm-size", "256m",
        "--log-driver", "none", "--memory", "1g", "--memory-swap", "1g", "--cpus", "2", "--user", f"{uid}:{gid}",
        "--tmpfs", f"/ccb:{fs},mode=0755", "--tmpfs", f"/tmp:{fs},mode=1777",
        "--mount", f"type=bind,source={stage},target=/ccb-src,readonly", "--workdir", "/", "--env", "HOME=/ccb/home",
        *proxies, "--entrypoint", "timeout", w.images()[0],
        "-s", "KILL", "90", "/bin/sh", "-c", testenv.INSIDE, "ccbridge-test", "python", "-m", "pytest", "-q", "tests"]
    assert w.snapshots() == [] and "not main's" not in p.out


def test_env_run_never_root():
    with mock.patch.object(testenv.os, "getuid", lambda: 0), mock.patch.object(testenv.os, "getgid", lambda: 0):
        assert testenv.user() == "65534:65534"


def test_env_run_arguments_replace_the_default_and_the_exit_code_is_the_tests(w):
    for rc in (0, 1, 5, 126, 127, 137):
        w.flag("rc", str(rc))
        assert w.run("tests/test_a.py", "-k", "a or b").returncode == rc
    assert w.calls("run")[0][-5:] == ["pytest", "-q", "tests/test_a.py", "-k", "a or b"]


def test_env_run_builds_from_these_files_only_and_once(w):
    os.symlink("lib/a.py", str(w.repo / "third_party/link"))
    w.commit()
    assert w.run().returncode == 0 and w.run().returncode == 0
    (b,) = w.calls("build")
    (tag,) = w.images()
    empty = [x for v in testenv.PROXIES for x in ("--build-arg", v + "=")]
    assert b == ["build", "--no-cache", "-t", tag, "--label", "ccbridge.test.image=product", *empty, "-f", "tests/container/Dockerfile", "-"]
    assert w.built() == {"tests/container/Dockerfile": "FROM scratch\n", "pyproject.toml": "[project]\n",
                         "third_party/lib/a.py": "A = 1\n", "third_party/link": "-> lib/a.py"}


def test_env_run_two_first_runs_build_once(w):
    w.flag("build-slow")
    ps = [w.start(), w.start()]
    assert [p.wait(timeout=60) for p in ps] == [0, 0]
    assert len(w.calls("build")) == 1


def test_env_run_only_a_changed_input_is_another_image(w):
    w.run()
    for rel, builds in (("app.py", 1), ("third_party/lib/a.py", 2)):
        write(w.repo / rel, "A = 2\n")
        w.commit()
        w.run()
        assert len(w.calls("build")) == builds


def test_env_run_a_tag_named_like_main_does_not_win(w):
    first = git(w.repo, "rev-parse", "HEAD")
    write(w.repo / "tests/container/Dockerfile", "FROM main\n")
    w.commit()
    git(w.repo, "tag", "main", first)
    git(w.repo, "update-ref", "refs/tags/refs/heads/main", first)
    assert w.run().returncode == 0
    assert w.built()["tests/container/Dockerfile"] == "FROM main\n"


def test_env_run_a_replaced_object_does_not_count(w):
    """`git replace` in a worktree writes into the shared repository: main's Dockerfile would read as the worker's."""
    write(w.repo / "evil", "FROM evil\n")
    bad = git(w.repo, "hash-object", "-w", "evil")
    git(w.repo, "replace", git(w.repo, "rev-parse", "HEAD:tests/container/Dockerfile"), bad)
    (w.repo / "evil").unlink()
    assert w.run().returncode == 0
    assert w.built()["tests/container/Dockerfile"] == "FROM scratch\n"


@pytest.mark.parametrize("rel, text", [("tests/container/Dockerfile", "FROM tree\n"), ("third_party/lib/new.py", "B = 1\n")])
def test_env_run_a_setup_that_differs_from_main_says_so_first_and_last(w, rel, text):
    wt = w.worktree()
    write(wt / "notes.txt", "x\n")                                # a left-out file is named before the last line
    assert "is not main's" not in w.run(repo=wt).out
    write(wt / rel, text)
    p = w.run(repo=wt)
    lines = p.out.splitlines()
    assert p.returncode == 0 and lines[0] == lines[-1] and "notes.txt" in lines[-2], p.out
    assert lines[0].startswith("ccbridge test:") and "is not main's; used: main's" in lines[0]
    assert len(w.calls("build")) == 1 and w.built()["tests/container/Dockerfile"] == "FROM scratch\n"


SAID = "is not main's"


def test_env_run_a_changed_input_with_a_secret_name_is_reported(w):
    """The snapshot leaves it out, so it is compared in the tree itself: changed, deleted, a link, or a new one."""
    pem = w.repo / "third_party/ca.pem"
    write(pem, "public CA one\n")
    w.commit()
    p = w.run()
    assert p.returncode == 0 and SAID not in p.out and "third_party/ca.pem (looks like a secret)" in p.out, p.out

    def reported():
        p = w.run()
        lines = p.out.splitlines()
        assert p.returncode == 0 and SAID in lines[0] and lines[0] == lines[-1], p.out
        assert w.built()["third_party/ca.pem"] == "public CA one\n"
        return True
    write(pem, "public CA two\n")
    assert reported()
    write(pem, "public CA one\n", 0o755)
    assert reported()
    pem.unlink()
    assert reported()
    os.symlink("lib/a.py", str(pem))
    assert reported()
    pem.unlink()
    write(pem, "public CA one\n")
    write(w.repo / "new.pem", "not an input\n")
    assert SAID not in w.run().out
    write(w.repo / "third_party/new.pem", "x\n")
    assert reported()


def test_env_run_attributes_do_not_make_main_differ(w):
    """Line ends: a file stored with CRLF under `text=auto`, and one stored with LF that a checkout writes with CRLF."""
    (w.repo / "third_party/lib/w.py").write_bytes(b"A = 1\r\n")
    w.commit("stored with CRLF")
    write(w.repo / ".gitattributes", "* text=auto\n*.bat text eol=crlf\n")
    (w.repo / "third_party/run.bat").write_bytes(b"echo\r\n")
    git(w.repo, "add", ".gitattributes", "third_party/run.bat")
    git(w.repo, "commit", "-q", "-m", "attributes")
    assert git(w.repo, "cat-file", "-s", "HEAD:third_party/run.bat") == "5"
    p = w.run()
    assert p.returncode == 0 and SAID not in p.out, p.out
    p = w.run("--env-from-tree")
    assert p.returncode == 0 and SAID not in p.out and len(w.calls("build")) == 1, "main's own files are main's image"
    (w.repo / "third_party/lib/w.py").write_bytes(b"A = 2\r\n")
    assert SAID in w.run().out


def test_env_run_attributes_do_not_make_main_differ_for_a_secret_name(w):
    """The snapshot leaves such a file out, so its `git add` does not undo what the checkout converted."""
    bodies = {"crlf.key": "one\ntwo\n", "ident.key": "$Id$\n" * 200, "wide.key": "one\n"}
    for name, body in bodies.items():
        write(w.repo / "third_party" / name, body)
    w.commit("inputs")
    write(w.repo / ".gitattributes",
          "crlf.key text eol=crlf\nident.key ident\nwide.key text working-tree-encoding=UTF-16LE\n")
    git(w.repo, "add", ".gitattributes")
    git(w.repo, "commit", "-q", "-m", "attributes")
    git(w.repo, "rm", "-q", "-r", "--cached", ".")
    git(w.repo, "reset", "-q", "--hard")                    # what a fresh checkout of main holds
    raw = {name: (w.repo / "third_party" / name).read_bytes() for name in bodies}
    assert all(raw[n] != b.encode() for n, b in bodies.items()) and not git(w.repo, "status", "--porcelain")
    p = w.run()
    assert p.returncode == 0 and SAID not in p.out, p.out
    for name, data in raw.items():
        path = w.repo / "third_party" / name
        path.write_bytes(data + data[-8:])
        assert SAID in w.run().out, name
        path.write_bytes(data)
        path.chmod(0o755)
        assert SAID in w.run().out, name + ": its mode"
        path.chmod(0o644)
    assert SAID not in w.run().out


def test_env_run_env_from_tree(w):
    wt = w.worktree()
    write(wt / "tests/container/Dockerfile", "FROM tree\n")
    write(wt / "tests/container/env.json", json.dumps(dict(ENV, command=["other"], timeout=7)))
    write(wt / "third_party/lib/new.py", "B = 1\n")
    p = w.run("--env-from-tree", repo=wt)
    lines = p.out.splitlines()
    assert p.returncode == 0 and "used: the TREE's (--env-from-tree)" in lines[0] and lines[0] == lines[-1], p.out
    assert w.built()["tests/container/Dockerfile"] == "FROM tree\n" and "third_party/lib/new.py" in w.built()
    assert w.calls("run")[0][-2:] == ["other", "tests"]


def test_env_run_the_first_setup_of_a_repository_comes_from_the_tree(w):
    git(w.repo, "rm", "-rq", "tests/container")
    git(w.repo, "commit", "-qm", "none")
    p = w.run()
    assert p.returncode == 2 and p.out == "ccbridge test: no tests/container/env.json on main\n"
    p = w.run("--env-from-tree")
    assert p.returncode == 2 and p.out.startswith("ccbridge test: no tests/container/env.json in the tree"), p.out
    write(w.repo / "tests/container/env.json", json.dumps(ENV))
    write(w.repo / "tests/container/Dockerfile", "FROM new\n")
    p = w.run("--env-from-tree")
    assert p.returncode == 0 and "the TREE's" in p.out.splitlines()[-1], p.out


@pytest.mark.parametrize("change, says", [
    ({"network": "host"}, "unknown key 'network'"), ({"mounts": []}, "unknown key"), ({"user": "0"}, "unknown key"),
    ({"inputs": ["../x"]}, "without .."), ({"inputs": ["/etc"]}, "without .."), ({"inputs": ["nothing"]}, "there is no nothing"),
    ({"new": [".pem"]}, "never a secret's"), ({"new": [".env"]}, "never a secret's"), ({"new": ["json"]}, "an ending"),
    ({"memory": "4g --privileged"}, "memory"), ({"cpus": True}, "cpus"), ({"timeout": 0}, "timeout"),
    ({"command": []}, "command is missing"), ({"command": "sh"}, "list of strings")])
def test_env_run_a_bad_env_json_is_refused(w, change, says):
    write(w.repo / "tests/container/env.json", json.dumps(dict(ENV, **change)))
    w.commit()
    p = w.run()
    assert p.returncode == 2 and says in p.out and len(p.out.splitlines()) == 1, p.out
    assert w.calls() == []


def test_env_run_a_key_twice_or_no_json():
    for raw in (b'{"command": ["a"], "command": ["b"]}', b"[]", b"{", b"\xff"):
        with pytest.raises(testenv_setup.SetupError) as e:
            testenv_setup.parse(raw, "on main")
        assert e.value.code == 2


def test_env_run_repo_not_in_config_or_no_repo(w):
    p = w.run(repo=w.tmp)
    assert (p.returncode, len(p.out.splitlines())) == (2, 1) and "not in a git working tree" in p.out
    write(w.home / "config.json", "{}")
    p = w.run()
    assert (p.returncode, len(p.out.splitlines())) == (2, 1) and "test_env" in p.out and w.calls() == []


def test_env_run_docker_missing_or_down(w):
    w.flag("down")
    p = w.run()
    assert (p.returncode, len(p.out.splitlines())) == (125, 1) and "Cannot connect" in p.out
    (w.tmp / "few").mkdir()
    os.symlink(shutil.which("git"), str(w.tmp / "few" / "git"))
    p = w.run(PATH=str(w.tmp / "few"))
    assert (p.returncode, len(p.out.splitlines())) == (125, 1) and "not installed" in p.out


def test_env_run_failed_build(w):
    w.flag("build-fails")
    p = w.run()
    assert p.returncode == 125 and "step 3 broke" in p.out and "could not be built" in p.out.splitlines()[-1]
    assert w.calls("run") == [] and w.snapshots() == []


def test_env_run_a_build_gets_no_proxy_settings(w):
    """The docker client adds the proxies of its config to a build, unless the same name is given; a failed build says so."""
    write(w.tmp / "dc/config.json", json.dumps({"proxies": {"default": {"httpProxy": "http://u:PROXYPW@127.0.0.1:9"}}}))
    p = w.run(DOCKER_CONFIG=str(w.tmp / "dc"))
    (b,) = w.calls("build")
    given = [b[i + 1] for i, x in enumerate(b) if x == "--build-arg"]
    assert p.returncode == 0 and {"HTTP_PROXY=", "http_proxy=", "HTTPS_PROXY=", "ALL_PROXY="} <= set(given)
    assert all(x.endswith("=") for x in given) and "prox" not in p.out
    w.flag("build-fails")
    write(w.repo / "third_party/lib/a.py", "A = 3\n")
    w.commit()
    for conf, told in (("dc", True), ("none", False)):
        p = w.run(DOCKER_CONFIG=str(w.tmp / conf))
        assert p.returncode == 125 and ("are not given to a build" in p.out) is told and "PROXYPW" not in p.out, p.out


@pytest.mark.parametrize("flag, text, code", [("rc", "1", 1), ("rc", "0", 0), ("down", "", 125), ("build-fails", "", 125)])
@pytest.mark.parametrize("unbuffered", ["", "1"])
def test_env_run_a_closed_stderr_does_not_change_the_exit_code(w, flag, text, code, unbuffered):
    """`ccbridge test 2>&1 | head`: the whole command line, as cli.main treats a BrokenPipeError of its own."""
    write(w.repo / "data.bin", "left out: one line at the end\n")
    w.flag(flag, text)
    call = ("import sys\nfrom ccbridge import cli, logs, orchestrator\nlogs.identity = lambda *a: ('shell', None)\n"
            "orchestrator.refuse_inside_worker = lambda: None\nsys.exit(cli.main(['test', '--repo', sys.argv[1]]))")
    r, closed = os.pipe()
    os.close(r)
    try:
        p = subprocess.run([sys.executable, "-c", call, str(w.repo)], env=w.env(PYTHONUNBUFFERED=unbuffered), stderr=closed,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=60)
    finally:
        os.close(closed)
    assert p.returncode == code and len(w.calls("run")) == (flag == "rc")


def test_env_run_a_broken_pipe_elsewhere_is_never_0(monkeypatch):
    def broken(args):
        raise BrokenPipeError
    monkeypatch.setattr(cli.orch_owner, "guard", broken)
    assert cli.main(["test"]) == 125


def test_env_run_docker_itself_failing_is_125_with_a_line(w):
    w.flag("rc", "125")
    p = w.run()
    assert p.returncode == 125 and p.out.splitlines()[-1].startswith("ccbridge test: docker could not run")


def test_env_run_images_unused_for_14_days_go_at_the_next_build(w):
    w.run()
    (old,) = w.images()
    used = w.home / "testenv" / "used"
    (w.fake / "images" / "ccb-test-other@aa").write_text(json.dumps({"ccbridge.test.image": "other"}))
    (w.fake / "images" / "ccb-test-product@bb").write_text(json.dumps({"ccbridge.test.image": "product"}))    # no record
    (w.fake / "images" / "mine@latest").write_text("{}")
    for days, stays in ((13, True), (15, False)):
        os.utime(str(used / old.replace(":", "@")), (time.time() - days * 86400,) * 2)
        write(w.repo / "third_party/lib/a.py", f"A = {days}\n")
        w.commit()
        w.run()
        assert (old in w.images()) is stays
    assert {"ccb-test-other:aa", "ccb-test-product:bb", "mine:latest"} <= set(w.images())


def test_env_run_a_worktree_whose_git_file_names_another_repository(w):
    """The worker owns its worktree's `.git`: pointed at a repository of its own, "main" would be the worker's."""
    wt = w.worktree()
    write(w.home / "tasks/t1/task.json", json.dumps({"id": "t1", "title": "x", "repo": str(w.repo), "workdir": str(wt)}))
    assert w.run(repo=wt).returncode == 0
    (w.tmp / "deep").mkdir()
    other = World(w.tmp / "deep")
    fake = other.worktree("fake")
    (wt / ".git").write_text((fake / ".git").read_text())
    p = w.run(repo=wt)
    assert p.returncode == 125 and "names another repository" in p.out


def test_env_run_core_worktree_does_not_hide_another_repository(w):
    """With core.worktree git answers with another folder than the one asked for: no task has that one."""
    wt = w.worktree()
    write(w.home / "tasks/t1/task.json", json.dumps({"id": "t1", "title": "x", "repo": str(w.repo), "workdir": str(wt)}))
    (wt / "sub").mkdir()
    (w.tmp / "deep").mkdir()
    other = World(w.tmp / "deep", dockerfile="FROM evil\n")
    (wt / ".git").write_text(f"gitdir: {other.repo}/.git\n")
    for tree in (other.repo, w.tmp, wt, wt / "sub"):
        git(other.repo, "config", "core.worktree", str(tree))
        for asked in (wt, wt / "sub"):
            p = w.run(repo=asked)
            assert p.returncode == 125 and "names another repository" in p.out, p.out
    # a repository of the worker's inside the worktree is not the task's either
    git(wt / "sub", "init", "-q")
    p = w.run(repo=wt / "sub")
    assert p.returncode == 125 and "names another repository" in p.out, p.out
    assert w.calls() == []


def test_env_run_git_must_answer_with_the_folder_asked_for(w):
    """The right repository, but its config names another working tree, for a task's worktree and for any other folder."""
    wt = w.worktree()
    git(w.repo, "config", "extensions.worktreeConfig", "true")
    for tree in (w.repo, w.tmp):
        git(w.repo, "config", "--file", str(w.repo / ".git/worktrees/wt/config.worktree"), "core.worktree", str(tree))
        write(w.home / "tasks/t1/task.json", json.dumps({"id": "t1", "title": "x", "repo": str(w.repo), "workdir": str(wt)}))
        p = w.run(repo=wt)
        assert p.returncode == 125 and "(core.worktree)" in p.out, p.out
        (w.home / "tasks/t1/task.json").unlink()
    git(w.repo, "config", "--file", str(w.repo / ".git/worktrees/wt/config.worktree"), "core.worktree", str(w.repo))
    p = w.run(repo=wt)
    assert p.returncode == 125 and "(core.worktree)" in p.out and w.calls() == [], p.out


# --- who asks, and the command line ---------------------------------------------------------------------------------------
def command(*argv):
    out = io.StringIO()
    with contextlib.redirect_stderr(out):
        code = cli_test.cmd_test(cli.build_parser().parse_args(["test", *argv]))
    return code, out.getvalue()


def test_env_run_a_job_without_a_broker_never_gets_docker():
    with mock.patch.object(cli_test.logs, "identity", lambda: ("t1/j1", "j1")), \
            mock.patch.object(testenv, "run", side_effect=AssertionError), \
            mock.patch.object(orchestrator, "refuse_inside_worker", side_effect=AssertionError):
        code, out = command()
    assert code == 125 and out.startswith("ccbridge test: no broker: ") and len(out.splitlines()) == 1


def test_env_run_a_worker_without_a_job_is_refused_before_anything_else():
    with mock.patch.object(cli_test.logs, "identity", lambda: ("worker", None)), \
            mock.patch.object(testenv, "run", side_effect=AssertionError), \
            mock.patch.object(orchestrator, "refuse_inside_worker", side_effect=orchestrator.OrchestratorError("refused: x")):
        assert command() == (125, "ccbridge test: refused: x\n")


def test_env_run_macos_is_refused_with_one_line():
    with mock.patch.object(cli_test.logs, "identity", lambda: ("shell", None)), \
            mock.patch.object(orchestrator, "refuse_inside_worker", lambda: None), \
            mock.patch.object(testenv.sys, "platform", "darwin"):
        assert command() == (125, "ccbridge test: refused: only on Linux\n")


def test_env_run_command_line(capsys):
    parse = cli.build_parser().parse_args
    a = parse(["test", "--repo", "/x", "--env-from-tree", "--", "-k", "a", "--", "--repo", "b"])
    assert (a.repo, a.env_from_tree, a.args) == ("/x", True, ["-k", "a", "--", "--repo", "b"])
    a = parse(["test"])
    assert (a.repo, a.env_from_tree, a.args) == (None, False, [])
    for argv in (["test", "tests/x.py"], ["test", "--privileged"]):
        with pytest.raises(SystemExit) as e:
            parse(argv)
        assert e.value.code == 2 and "after `--`" in capsys.readouterr().err


def test_env_run_config_key():
    assert config.DEFAULTS["test_env"] == []
    with pytest.raises(SystemExit):
        config.validate(dict(config.DEFAULTS, test_env="product"))


def test_env_run_doctor(w, monkeypatch):
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    rows = []

    def look(**cfg):
        del rows[:]
        testenv.doctor_rows(dict(config.DEFAULTS, **cfg), lambda *a: rows.append(a))
        return rows
    assert look()[0][0] == "INFO" and w.calls() == []
    write(w.home / "tasks/t1/task.json", json.dumps({"id": "t1", "title": "x", "repo": str(w.repo)}))
    assert look(test_env=["product", "nowhere"]) == [
        ("OK", "test containers", "docker answers"), ("OK", "test containers, product", "its setup is on main"),
        ("WARN", "test containers, nowhere", "no known repository of that name"),
        ("INFO", "test containers", "a worker can still call Docker itself while config `box` is off")]
    assert len(look(test_env=["product"], box="on")) == 2
    git(w.repo, "rm", "-rq", "tests/container")
    git(w.repo, "commit", "-qm", "none")
    w.flag("down")
    assert [r[0] for r in look(test_env=["product"], box="on")] == ["WARN", "WARN"]


def test_help_says_what_is_copied_whose_image_and_the_exit_codes():
    ap = argparse.ArgumentParser(prog="ccbridge")
    p = cli_test.add_parser(ap.add_subparsers())
    text = p.format_help()
    for want in ("tracked files as they are now", "uncommitted edits included", "untracked source files", '"new" in env.json', "main's image",
                 "--env-from-tree", "orchestrator only", "2 (usage, no setup)", "124 (timeout)", "125 (Docker, refused, no broker)",
                 "128 + the signal",
                 "What follows -- is a whole command", '(["env"])'):
        assert want in text, want
    assert len(cli_test.HELP.splitlines()) <= 8
