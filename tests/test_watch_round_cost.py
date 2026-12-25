# -*- coding: utf-8 -*-
"""`ccbridge/watch_round.py`: one watch / tick / board round asks `ps` a constant number of times and opens each JSON
file a small constant number of times, whatever the number of panes and tasks (counts, never wall time); the shared look
never hides a change (a write, a started task, a host gone, its pid reused, a failed `ps`); a watch ends with its starter
and only with it. Hermetic: a scratch CCBRIDGE_HOME; the pane hosts are `sh` stand-ins with a host's command line."""
import builtins
import collections
import contextlib
import io
import os
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from ccbridge import (cli_board, cli_watch, config, jobs, orch_base, orch_board, orch_owner, orch_tasks, overview_feed,
                      overview_watch, proctree, ptyhost, tasks, termsess, watch_round, webterm)
from ccbridge import eureka_store as store
from ports import own_port
from term_helpers import stop_all_hosts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEW, MANY = 5, 40
PS_MAX = 5           # a round's `ps` runs: the process snapshot, the caller's ancestry (2), the same for the watch's start
OPENS_MAX = 4        # opens of one file: the watch's start, its round, and a reader with a cache of its own (`webread`)


@pytest.fixture
def home(tmp_path, monkeypatch, request):
    h = tmp_path / "h"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    # `watch --plan` starts the board: on the default port it would be the user's own board, or one that stays there
    monkeypatch.setenv("CCBRIDGE_GRAPH_PORT", str(own_port(request.addfinalizer)))
    fake = tmp_path / "fake-agent"                   # a watch opens the Eureka pane of an open REQ
    fake.write_text("#!/bin/sh\nexec sleep 600\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CCBRIDGE_CLAUDE", str(fake))
    procs = []
    yield SimpleNamespace(path=h, procs=procs, tmp=tmp_path)
    for p in procs:
        p.kill()
        p.wait()
        p.stdin.close()
    with contextlib.suppress(FileNotFoundError, ProcessLookupError):
        board = int((h / "graph-server.pid").read_text())
        os.kill(board, signal.SIGTERM)
        until(lambda: not alive(board))              # it opens panes too: none after the next line
    stop_all_hosts(h)


def stand_in(home, *tail):
    """A live process whose command line ends with `tail`."""
    p = subprocess.Popen(["/bin/sh", "-c", "read x", *tail], stdin=subprocess.PIPE)
    home.procs.append(p)
    return p


def info(p, tail):
    """`ptyhost.proc_info` of a stand-in once its exec is through."""
    end = time.time() + 30
    while time.time() < end:
        got = ptyhost.proc_info(p.pid)
        if got and got[1].endswith(tail):
            return got
        time.sleep(0.02)
    raise AssertionError(f"no stand-in {tail}")


def pane(home, i):
    """Pane 1 of a repo of its own with a live host. -> (its dir, the host process)."""
    repo = home.tmp / "repos" / f"r{i}"
    repo.mkdir(parents=True, exist_ok=True)
    d = termsess.pane_dir(webterm.repo_key(str(repo)), 1)
    p = stand_in(home, "-m", "ccbridge.ptyhost", str(d))
    start = info(p, f"-m ccbridge.ptyhost {d}")[0]
    ptyhost.write_json(str(d / "state.json"), {"state": "running", "host_pid": p.pid, "host_start": start,
                                               "tag": "%032x" % (i + 1), "repo": str(repo), "pane": 1})
    return d, p


def task(home, i, state="running", **job):
    repo = home.tmp / "repos" / f"r{i}"
    repo.mkdir(parents=True, exist_ok=True)
    t = tasks.new_task(f"work {i}", repo=str(repo), workdir=str(repo), owner=f"r{i}/p1")
    if job:
        j = jobs.new_job(f"job {i}", "beacon", cwd=str(repo), task=t.id)
        j.update(**job)
        t.add_job(j)
    t.update(status=state, finished=jobs.now_iso() if state == "done" else None)
    return t


class Count:
    """Counts `ps` runs and the opens of each JSON file under the home."""

    def __init__(self, home):
        self.root, self.ps, self.opens = str(home.path), [], collections.Counter()

    def __enter__(self):
        run, real_open = subprocess.run, builtins.open

        def counted_run(args, *a, **k):
            if os.path.basename(args[0]) == "ps":
                self.ps.append(list(args))
            return run(args, *a, **k)

        def counted_open(f, mode="r", *a, **k):
            if isinstance(f, (str, os.PathLike)) and "r" in mode:
                p = os.fspath(f)
                if p.startswith(self.root) and p.endswith(".json"):
                    self.opens[p[len(self.root):]] += 1
            return real_open(f, mode, *a, **k)
        self.patches = [mock.patch.object(subprocess, "run", counted_run), mock.patch.object(builtins, "open", counted_open)]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()

    def per_item(self):
        """{path: opens} of the files there is one of per task, job or pane."""
        return {p: n for p, n in self.opens.items() if p.startswith(("/tasks/", "/jobs/", "/term/"))}


def watch(**kw):
    lines = []
    kw.setdefault("rounds", 1)
    code = cli_watch.watch(config.load(), interval=0, window=False, out=lines.append, sleep=lambda s: None, **kw)
    return code, lines


def quiet(fn, *a):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        fn(*a)
    return out.getvalue()


ROUNDS = {
    "watch": lambda: watch(),
    "tick": lambda: orch_board.tick_items(config.load(), window=False),
    "board": lambda: quiet(cli_board.cmd_board, SimpleNamespace(done=3, all=True)),
    "overview": lambda: overview_watch.watch(config.load(), rounds=1, out=lambda line: None),
}


# --- the cost of a round --------------------------------------------------------------------------------------------
def test_a_round_costs_the_same_ps_for_few_and_many(home):
    seen = {}
    done = 0
    for n in (FEW, MANY):
        for i in range(done, n):
            pane(home, i)
            task(home, i, "done" if i % 3 == 0 else "running", status="stopped", ended_ts=time.time())
        done = n
        for name, fn in ROUNDS.items():
            fn()                                        # what only a home's first round writes is settled
            with Count(home) as c:
                fn()
            seen[name, n] = len(c.ps)
            worst = max(c.per_item().values(), default=0)
            assert worst <= OPENS_MAX, (name, n, c.opens.most_common(5))
            assert len(c.ps) <= PS_MAX, (name, n, c.ps)
    for name in ROUNDS:
        assert seen[name, FEW] == seen[name, MANY], seen
    assert seen["watch", MANY] and seen["board", MANY]          # the counter did count


def test_many_waiting_tasks_cost_no_ps_each(home):
    """Tasks that wait for a held resource are looked at again by every round: no `ps` per task."""
    counts = []
    holder = task(home, 900, "running", status="running", holds=["lab"], created_ts=time.time())
    j = holder.last_job
    p = stand_in(home, "_runner", str(j.dir))
    info(p, str(j.dir))
    j.p("runner.pid").write_text(f"{p.pid}\n")
    for n in (3, 12):
        for i in range(len(tasks.all_tasks()) - 1, n):
            t = task(home, i, "queued")
            t.update(beacon_run=str(home.tmp / "run"), holds=["lab"], queued_ts=time.time(), waiting_for=["lab"],
                     queued_reason="waiting for lab")
        with Count(home) as c:
            text, _ = orch_board.tick_items(config.load(), window=False)
        assert f"{n + 1} open task(s)" in text
        counts.append(len(c.ps))
    assert counts[0] == counts[1] <= PS_MAX


def test_a_start_looks_afresh(home):
    """A round that saw the working tree free: the start looks again and sees the job that runs there by now."""
    other, t = task(home, 1, "running", status="running", created_ts=time.time()), task(home, 2, "queued")
    j, wd = other.last_job, t.data["workdir"]
    p = stand_in(home, "_runner", str(j.dir))
    info(p, str(j.dir))
    j.p("runner.pid").write_text(f"{p.pid}\n")
    cfg = {**config.load(), "max_parallel": 5}
    with watch_round.one():
        assert [x.id for x in jobs.active_jobs()] == [j.id]
        with Count(home) as c, mock.patch.object(jobs, "new_job", return_value="started"):
            assert orch_tasks._new_task_job(t, t.data, wd, "", "", "", cfg) == ("started", None)
        assert len(c.ps) == 1 and "-A" in c.ps[0]
        with mock.patch.object(jobs, "new_job", side_effect=AssertionError("started")), \
                mock.patch.object(jobs, "active_job_in", side_effect=[None, j]), \
                pytest.raises(orch_base.OrchestratorError, match="already runs"):
            orch_tasks._new_task_job(t, t.data, wd, "", "", "", cfg)


def test_the_worker_guard_looks_itself_once_for_all_panes(home, monkeypatch):
    """`refuse_inside_worker`'s pane check inside a round: a new `ps` of its own, one for any number of panes."""
    monkeypatch.setenv("CLAUDECODE", "1")
    counts = []
    for n in (2, 9):
        for i in range(len(home.procs), n):
            pane(home, i)
        with watch_round.one():
            assert len(orch_base._known_pane_hosts()) == n
            assert orch_base.pane_host_ancestor() is None
            with Count(home) as c:
                orch_base._known_pane_hosts()
                orch_base.pane_host_ancestor()
            assert c.ps == []                                   # the round answers
            with Count(home) as c:
                assert orch_base._orchestrator_pane() is False  # none of them is above us
            counts.append(len(c.ps))
    assert counts[0] == counts[1] == 3                           # hosts; ancestry with and without the environment


# --- the shared look hides nothing ------------------------------------------------------------------------------------
def test_a_write_inside_the_round_is_seen(home):
    t = task(home, 1)
    path = t.p("task.json")
    with watch_round.one():
        assert t.data["status"] == "running"
        t.update(status="done")
        assert t.data["status"] == "done" and t.status() == "done"
        code = "import json,sys; d=json.load(open(sys.argv[1])); d['status']='gone'; json.dump(d,open(sys.argv[1],'w'))"
        subprocess.run([sys.executable, "-c", code, str(path)], check=True)        # another process, in place
        assert t.data["status"] == "gone"
        path.write_text("{")
        assert t.data == {} and t.data == {}
        path.unlink()
        assert jobs.read_json(path, "none") == "none"


def test_every_reader_gets_an_object_of_its_own(home):
    t = task(home, 1)
    with watch_round.one():
        for _ in range(3):
            d = t.data
            assert d["jobs"] == []
            d["jobs"].append("x")
            d["status"] = "x"


def test_a_task_started_in_the_round_is_seen_by_its_board(home):
    t = task(home, 1, "queued")
    t.update(queued_ts=time.time())

    def start(task_, cfg, window=True):
        j = jobs.new_job("started", "beacon", cwd=task_.data["workdir"], task=task_.id)
        p = stand_in(home, "_runner", str(j.dir))            # after the round's snapshot
        info(p, str(j.dir))
        j.p("runner.pid").write_text(f"{p.pid}\n")
        j.update(status="running", started_ts=time.time())
        task_.add_job(j)
        task_.update(status="active")
        return j, []
    with mock.patch.object(orch_board, "start_task", start), watch_round.one():
        assert jobs.pid_alive(os.getpid()) and t.status() == "queued"        # the snapshot and the file are taken
        text, _ = orch_board.tick_items(config.load(), window=False)
    assert "1/" in text.split("job(s) running")[0] and f"started queued task {t.id}" in text
    assert t.status() == "running"


def test_a_failed_ps_is_could_not_look_never_gone(home):
    d, _p = pane(home, 1)
    st = termsess.read_state(d)
    real = subprocess.run

    def no_ps(args, *a, **k):
        if os.path.basename(args[0]) == "ps":
            raise subprocess.TimeoutExpired(args, 5)
        return real(args, *a, **k)
    with watch_round.one():
        with mock.patch.object(subprocess, "run", no_ps):
            assert termsess.host_alive(st, d) is None
            assert list(orch_owner.pane_hosts().values()) == [None]
            assert orch_base._known_pane_hosts() == {}           # trusted for nothing, as before
        assert termsess.host_alive(st, d) is True                # the failure was not kept


def test_a_host_gone_since_the_snapshot_is_gone(home):
    d, p = pane(home, 1)
    st = termsess.read_state(d)
    with watch_round.one():
        assert termsess.host_alive(st, d) is True
        p.kill()
        until(lambda: watch_round.kernel_start(p.pid) is False)      # dead, not reaped: it keeps the pid
        assert termsess.host_alive(st, d) is False
        p.wait()
        assert termsess.host_alive(st, d) is False


def test_a_pid_reused_since_the_snapshot_is_no_host(home):
    """The snapshot shows the host; then its pid is another process (the kernel names a later start)."""
    d, p = pane(home, 1)
    st = termsess.read_state(d)
    with watch_round.one():
        assert termsess.host_alive(st, d) is True
        with mock.patch.object(watch_round, "kernel_start", return_value=time.time()), \
                mock.patch.object(ptyhost, "proc_info", return_value=("Tue Dec 15 13:00:00 2026", "/bin/zsh")) as ps:
            assert termsess.host_alive(st, d) is False
            assert ps.call_count == 1
            assert orch_base._known_pane_hosts() == {}
        with mock.patch.object(watch_round, "kernel_start", return_value=None):      # the kernel does not say: `ps` does
            with Count(home) as c:
                assert termsess.host_alive(st, d) is True
            assert len(c.ps) == 1


def test_stale_pane_states_cost_no_ps_each(home):
    """state.json files left by a reboot name pids that other processes have now."""
    d, p = pane(home, 1)
    live = termsess.read_state(d)
    for i in range(2, 12):
        repo = home.tmp / f"old{i}"
        repo.mkdir()
        old = termsess.pane_dir(webterm.repo_key(str(repo)), 1)
        ptyhost.write_json(str(old / "state.json"), dict(live, host_start="Mon Jan 5 00:00:00 2026", repo=str(repo)))
    with watch_round.one(), Count(home) as c:
        assert list(orch_base._known_pane_hosts()) == [p.pid]
        assert sorted(map(str, orch_owner.pane_hosts().values())) == ["False"] * 10 + ["True"]
    assert len(c.ps) == 1


def test_the_kernel_start_is_the_one_ps_shows(home):
    p = stand_in(home, "x")
    start = info(p, "x")[0]
    now = time.time()
    assert watch_round.same(p.pid, start, now) is True
    assert watch_round.same(p.pid, start, now - 3600) is False       # it started after that look
    h, m, s = start.split()[3].split(":")
    other = start.replace(f"{h}:{m}:{s}", f"{h}:{m}:{(int(s) + 1) % 60:02d}")
    assert watch_round.same(p.pid, other, now) is False
    if sys.platform == "darwin":                                     # Linux's /proc answers for every user's
        assert watch_round.same(1, start, now) is None               # launchd: another user's
    p.kill()
    p.wait()
    assert watch_round.same(p.pid, start, now) is False


def test_a_round_is_this_threads_and_ends_with_its_block(home):
    d, _p = pane(home, 1)
    st, got = termsess.read_state(d), []

    def other():
        with Count(home) as c:
            termsess.host_alive(st, d)
        got.append(len(c.ps))
    with watch_round.one():
        assert termsess.host_alive(st, d)
        th = threading.Thread(target=other)
        th.start()
        th.join()
        with watch_round.one():                                  # nested: the outer one goes on
            pass
        with Count(home) as c:
            assert termsess.host_alive(st, d)
        assert c.ps == []
        with watch_round.fresh(), Count(home) as c:
            assert termsess.host_alive(st, d)
        assert len(c.ps) == 1
    with Count(home) as c:
        assert termsess.host_alive(st, d)
    assert got == [1] and len(c.ps) == 1
    assert watch_round._now.round is None and jobs._SNAP["table"] is None


def test_every_pane_lock_and_file_lock_looks_afresh(home):
    d, _p = pane(home, 1)
    with watch_round.one():
        with termsess._Flock(d), jobs.locked(home.path / "x.lock"):
            assert watch_round._now.round is None
        assert watch_round._now.round is not None


def test_a_tagless_table_is_not_kept(home):
    with watch_round.one(), mock.patch.object(proctree, "ps_table", side_effect=[
            None, proctree.Tagless({1: 1}), {2: 2}, AssertionError("asked again")]):
        assert watch_round.table() is None
        assert watch_round.table() == {1: 1}
        assert watch_round.table() == {2: 2} == watch_round.table()


# --- a watch ends with its starter --------------------------------------------------------------------------------------
class Parent(watch_round.Starter):
    """A starter that dies after `alive` looks."""

    def __init__(self, alive):
        self.pid, self.left = 4242, alive

    def gone(self):
        self.left -= 1
        return self.left < 0


def test_the_loop_ends_before_the_next_round_starts_anything(home):
    with mock.patch("ccbridge.orchestrator.tick_items", return_value=("", [])) as tick:
        code, lines = watch(rounds=9, starter=Parent(2))
    assert code == 0 and tick.call_count == 2
    assert lines == ["watch: the process that started it (pid 4242) is gone, so it ends"]
    built, out = [], []
    code = overview_watch.watch(config.load(), rounds=9, starter=Parent(2), out=out.append, sleep=lambda s: None,
                                build=lambda now: built.append(now) or {"events": []})
    assert code == 0 and len(built) == 2 and len(out) == 1 and out[0].startswith("overview watch: ")


def test_a_closed_output_ends_it_quietly():
    def closed(line):
        raise BrokenPipeError
    assert Parent(0).ends(closed) is True


def test_started_by_launchd_is_never_gone(monkeypatch):
    monkeypatch.setattr(watch_round, "_BORN", (os.getpid(), 1))
    assert watch_round.Starter().gone() is False
    monkeypatch.setattr(watch_round, "_BORN", (os.getpid(), os.getppid()))
    assert watch_round.Starter().gone() is False
    monkeypatch.setattr(watch_round, "_BORN", (os.getpid(), 2 ** 22))
    assert watch_round.Starter().gone() is True


RUN = ("import sys\nfrom ccbridge import watch_round\nopen(sys.argv[1], 'w').close()\nfrom ccbridge.cli import main\n"
       "sys.exit(main(sys.argv[2:]))")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until(what, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        got = what()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("not in time")


def starter(home, script):
    """`sh -c script` as launchd's child in a session of its own (this suite may run under a job, whose children the
    worker guard refuses). -> its pid. The script begins once the process that started it is gone: until then that one is
    its parent, and a watch in it would rightly end with it."""
    go = home.tmp / f"go-{time.monotonic_ns()}"
    script = f'until [ -e "{go}" ]; do sleep 0.02; done\n{script}'
    code = ("import subprocess, sys; p = subprocess.Popen(['/bin/sh', '-c', sys.argv[1]], start_new_session=True, "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid); p.returncode = 0")
    env = dict(os.environ, PYTHONPATH=ROOT, PY=sys.executable, RUN=RUN, OUT=str(home.tmp))
    try:
        return int(subprocess.run([sys.executable, "-c", code, script], env=env, capture_output=True, text=True, check=True).stdout)
    finally:
        go.touch()


def test_orphaned_watches_end_by_themselves(home):
    t = task(home, 1)
    plan = tasks.new_task("plan", mode="plan", repo=str(home.tmp), workdir=str(home.tmp))
    d = store.req_dir("REQ-1")
    d.mkdir(parents=True)
    jobs.write_json(d / "req.json", {"id": "REQ-1", "state": "submitted", "repo": str(home.tmp), "owner": None,
                                     "created": jobs.now_iso(), "updated": jobs.now_iso(), "created_ts": time.time()})
    kinds = ["watch", "watch --once", f"watch --task {t.id}", f"watch --plan {plan.id}", "watch --req REQ-1",
             "overview watch", "overview watch --once"]
    quiet_home = home.tmp / "quiet"                  # `--once` ends after its first line: a home with nothing to say
    quiet_home.mkdir()
    other = home.tmp / "quiet2"                      # one overview watch per home
    other.mkdir()
    homes = {1: quiet_home, 6: other}
    script = "".join(f'CCBRIDGE_HOME={homes.get(i, home.path)} "$PY" -c "$RUN" "$OUT/ready{i}" {k} --interval 0.5'
                     f'{" --no-window" if k.startswith("watch") else ""} > "$OUT/out{i}" 2>&1 & echo $! > "$OUT/pid{i}"\n'
                     for i, k in enumerate(kinds))
    top = starter(home, script + "exec sleep 600")
    pids = []
    try:
        for i in range(len(kinds)):
            until((home.tmp / f"ready{i}").exists)
            pids.append(int((home.tmp / f"pid{i}").read_text()))
        until(lambda: (home.path / "overview" / "watch.json").exists())       # one round is through
        assert [k for k, p in zip(kinds, pids) if not alive(p)] == []          # their starter lives
        os.kill(top, signal.SIGKILL)
        until(lambda: not any(alive(p) for p in pids))
    finally:
        for p in pids + [top]:
            with contextlib.suppress(ProcessLookupError):
                os.kill(p, signal.SIGKILL)
    for i, k in enumerate(kinds):
        last = (home.tmp / f"out{i}").read_text().splitlines()[-1]
        assert last.endswith(f"watch: the process that started it (pid {top}) is gone, so it ends"), (k, last)


def test_a_watch_whose_starter_lives_goes_on(home):
    """In the background of a living shell, behind a pipe, and as launchd's own child: every round runs."""
    args = "watch --no-window --interval 0.5 --rounds 4"
    starter(home, f'"$PY" -c "$RUN" "$OUT/a" {args} > "$OUT/out_bg" 2>&1 & wait $!; echo $? > "$OUT/rc_bg"\n'
                  f'{{ "$PY" -c "$RUN" "$OUT/b" {args}; echo $? > "$OUT/rc_pipe.t"; }} 2>&1 | cat > "$OUT/out_pipe"\n'
                  'mv "$OUT/rc_pipe.t" "$OUT/rc_pipe"')
    starter(home, f'exec "$PY" -c "$RUN" "$OUT/c" {args} > "$OUT/out_launchd" 2>&1')
    until((home.tmp / "rc_pipe").exists, 120)
    assert (home.tmp / "rc_bg").read_text() == (home.tmp / "rc_pipe").read_text() == "0\n"
    for name in ("bg", "pipe", "launchd"):
        assert "is gone" not in (home.tmp / f"out_{name}").read_text()


# --- the same result ------------------------------------------------------------------------------------------------------
def test_a_round_says_what_it_says_without_the_shared_look(home):
    for i in range(6):
        pane(home, i)
        task(home, i, "done" if i % 3 == 0 else "running", status="failed" if i % 2 else "done", ended_ts=time.time())
    now = time.time()
    home.procs[2].kill()
    home.procs[2].wait()

    @contextlib.contextmanager
    def nothing_shared():
        with jobs.ps_snapshot():
            yield
    for fn in (ROUNDS["watch"], ROUNDS["tick"], ROUNDS["board"], lambda: overview_feed.build(now=now)["events"],
               lambda: sorted(orch_base._known_pane_hosts())):
        fn()
        with_round = fn()
        with mock.patch.object(watch_round, "one", nothing_shared):
            assert fn() == with_round
        assert with_round
