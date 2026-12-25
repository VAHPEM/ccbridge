# -*- coding: utf-8 -*-
"""`ccbridge test` through a broker: whom it serves, and for what; the box around the client. A fake docker (testenv_world.py)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from box_world import real_box  # noqa: E402
from broker_world import CLIENT, end, only_linux, w, write  # noqa: E402,F401
from testenv_world import git  # noqa: E402

from ccbridge import testenv_broker, testenv_server  # noqa: E402

pytestmark = only_linux


def test_broker_guard_a_rewritten_meta_changes_nothing(w):  # noqa: F811
    """Nor does a new commit on main, nor the config: tree, repository and setup are what they were at the start."""
    evil = w.tmp / "evil"
    script = f"""
{CLIENT} -- one > $OUT 2>&1
python3 - <<'X'
import json
p = "{w.home}/jobs/20260101-000000-x/meta.json"
d = json.load(open(p))
d.update(cwd="{evil}", repo="{evil}", task="t-evil")
json.dump(d, open(p, "w"))
json.dump({{"test_env": ["evil"]}}, open("{w.home}/config.json", "w"))
json.dump({{"command": ["evil"], "timeout": 5}}, open("{w.repo}/tests/container/env.json", "w"))
X
git -C {w.repo} -c user.name=t -c user.email=t@localhost commit -qam evil
{CLIENT} -- two >> $OUT 2>&1; echo code $? >> $OUT
"""
    evil.mkdir()
    job = w.ran(script)
    one, two = w.calls("run")
    assert "code 0" in job.out.splitlines() and "used: main's" in job.out, job.out
    assert one[-5:] == ["python", "-m", "pytest", "-q", "one"] and two[-5:] == ["python", "-m", "pytest", "-q", "two"]

    def fixed(call):
        return [x for x in call if not x.startswith(("type=bind", "ccb-test-product-", "ccbridge.test.owner"))][:-1]
    assert fixed(one) == fixed(two) and len(w.calls("build")) == 1


def test_broker_guard_a_stranger_is_refused(w):  # noqa: F811
    """A process that is not below the job's runner can open the socket, and gets nothing."""
    other = subprocess.Popen(["sleep", "60"])
    try:
        b = w.broker(root=other.pid)
        code, out = w.asked(b)
        assert code == 125 and out.startswith("ccbridge test: refused: you are not a process of the job") and len(out.splitlines()) == 1, out
        assert w.calls("run") == []
    finally:
        end(other)


def test_broker_guard_below():
    me = (os.getpid(), testenv_server.testenv.started(os.getpid()))
    p = subprocess.Popen(["sleep", "60"])
    try:
        assert testenv_server.below(me[0], me) and testenv_server.below(p.pid, me)
        assert not testenv_server.below(p.pid, (me[0], "1"))            # that pid, but another process
        assert not testenv_server.below(p.pid, (me[0], None))
        assert not testenv_server.below(os.getppid(), me) and not testenv_server.below(1, me) and not testenv_server.below(0, me)
    finally:
        end(p)
    assert not testenv_server.below(p.pid, me)


def test_broker_guard_a_socket_the_worker_removes_or_replaces(w):  # noqa: F811
    """Without the box it can; then it has no broker, and the job's end still leaves nothing."""
    job = w.ran(f"""rm "$CCBRIDGE_TEST_SOCK"; {CLIENT} > $OUT 2>&1; echo code $? >> $OUT
echo x > "$CCBRIDGE_TEST_SOCK"; {CLIENT} >> $OUT 2>&1; echo code $? >> $OUT""")
    got = job.out.splitlines()
    assert got[1::2] == ["code 125"] * 2 and all(x.startswith("ccbridge test: no broker answers") for x in got[::2]), got
    assert w.nothing_left() and w.calls("run") == []


def test_broker_guard_the_tree_replaced_by_another(w):  # noqa: F811
    wt = w.worktree()
    b = w.broker(tree=wt)
    assert w.asked(b)[0] == 0
    os.rename(str(wt), str(w.tmp / "gone"))
    os.symlink(str(w.home), str(wt))
    code, out = w.asked(b)
    assert code != 0 and out.splitlines()[-1].startswith("ccbridge test: ") and len(w.calls("run")) == 1, out


def test_broker_guard_a_review_tests_the_tree_under_review(w):  # noqa: F811
    impl, mine = w.worktree("impl"), w.worktree("mine")
    write(impl / "app.py", "x = 'under review'\n")
    w.task("t-impl", workdir=str(impl))
    w.task("t-rev", workdir=str(mine), review_of="t-impl")
    job = w.ran(f"{CLIENT} > $OUT 2>&1; echo code $? >> $OUT", cwd=str(mine), task="t-rev")
    assert job.out.splitlines() == [f"ccbridge test: this tests the tree under review, {impl}", "tests say hello", "code 0"], job.out
    assert (w.stage() / "app.py").read_text() == "x = 'under review'\n"


@pytest.mark.parametrize("meta", [{"mast": {"bin": "/bin/true"}}, {"allow_labhand": True}, {"untrusted": True}])
def test_broker_guard_not_for_lab_work(w, meta):  # noqa: F811
    job = w.ran(f"""echo "sock=$CCBRIDGE_TEST_SOCK" > $OUT; {CLIENT} >> $OUT 2>&1; echo code $? >> $OUT""", **meta)
    assert job.out.splitlines() == ["sock=", "ccbridge test: refused: not for a job with --mast, --allow-labhand or --untrusted",
                                    "code 125"], job.out
    assert w.calls() == [] and w.sockets() == []


@pytest.mark.parametrize("data", [{"mast": {"bin": "x"}}, {"allow_labhand": True}, {"mast_auto": {"reasons": ["--untrusted: a sample"]}}])
def test_broker_guard_not_for_a_review_of_lab_work(w, data):  # noqa: F811
    w.task("t-impl", workdir=str(w.repo), **data)
    w.task("t-rev", workdir=str(w.repo), review_of="t-impl")
    assert testenv_broker.why_none({"cwd": str(w.repo), "task": "t-rev"}).startswith("refused: ")
    w.task("t-own", workdir=str(w.repo), **data)
    assert testenv_broker.why_none({"cwd": str(w.repo), "task": "t-own"}).startswith("refused: ")


def test_broker_guard_a_repository_that_is_not_in_test_env(w):  # noqa: F811
    write(w.home / "config.json", json.dumps({"test_env": ["another"]}))
    w.monkeypatch.setenv("CCBRIDGE_TEST_SOCK", "/stale")
    job = w.ran(f"""echo "sock=$CCBRIDGE_TEST_SOCK" > $OUT; {CLIENT} >> $OUT 2>&1; echo code $? >> $OUT""")
    got = job.out.splitlines()
    assert got[0] == "sock=" and got[1].startswith("ccbridge test: no broker: ") and got[2:] == ["code 125"], got
    assert w.calls() == [] and not (w.home / "testenv").exists()


def test_broker_guard_a_broker_that_cannot_start_keeps_no_job_from_running(w):  # noqa: F811
    write(w.home / "testenv", "a file in its place")
    job = w.ran(f"{CLIENT} > $OUT 2>&1; echo code $? >> $OUT")
    assert "code 125" in job.out and "no broker for `ccbridge test`" in job.p("runner.log").read_text()


@real_box
def test_broker_guard_in_the_box(w):  # noqa: F811
    """The client reaches its broker; no Docker socket, no config, and the socket is a mount that stays."""
    write(w.home / "config.json", json.dumps({"test_env": [w.name], "box": "on"}))
    wt = w.home / "worktrees" / "t"
    git(w.repo, "worktree", "add", "-q", str(wt))
    w.flag("rc", "6")
    job = w.ran(f"""{CLIENT} -- a > $OUT 2>&1; echo code $? >> $OUT
S="$CCBRIDGE_TEST_SOCK"
rm -f "$S" 2>/dev/null; mv "$S" "$S.old" 2>/dev/null; ln -sf /dev/null "$S" 2>/dev/null
[ -S "$S" ] && echo still there >> $OUT
D=$(dirname "$S"); for x in "$D" "$(dirname "$D")"; do mv "$x" "$x-moved" 2>/dev/null && echo moved >> $OUT; done
touch "$D/x" 2>/dev/null && echo wrote >> $OUT
{CLIENT} -- b >> $OUT 2>&1; echo code $? >> $OUT
for f in /run/docker.sock /var/run/docker.sock {w.home}/config.json {w.home}/testenv/used; do [ -e $f ] && echo sees $f >> $OUT; done
ls "$D" >> $OUT""", cwd=str(wt))
    got = job.out.splitlines()
    assert got[:5] == ["tests say hello", "code 6", "still there", "tests say hello", "code 6"], job.out
    assert len(got) == 6 and got[5] == "s", job.out
    assert [c[-1] for c in w.calls("run")] == ["a", "b"] and w.nothing_left()
