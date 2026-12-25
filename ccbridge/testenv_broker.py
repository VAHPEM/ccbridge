# -*- coding: utf-8 -*-
"""`ccbridge test` for those who must not call Docker: a job's worker, and a verify that ccbridge or beacon runs (Linux only).

- `Broker`, in the job's runner (`for_job`) or in the ccbridge that checks something (`beside`): it resolves tree, repository and main's
  setup, opens the socket, and gives the server all of it through its stdin. Nothing is read again from a file that a worker can write.
- the server (testenv_server.py), one process: it lives by that pipe from the `Broker`. The pipe's end, also by a SIGKILL there, ends the
  run in progress with its container, the image's build and the socket. A job's unit (jobunit.py) ends by a SIGKILL to all in its control
  group: there the server gets a scope of its own, or that clean-up would die with the runner.
- the client (testenv_wire.py), `ccbridge test` itself: it finds the socket by the variable CCBRIDGE_TEST_SOCK. Not by a name in the job's
  folder: a worker can write there, and a check by an orchestrator has no job."""
import contextlib
import os
import select
import socket
import subprocess
import sys

from . import autostart_linux, box, config, jobkill, jobunit, testenv
from .testenv_setup import Setup, SetupError, locate, main_commit, say
from .testenv_wire import VAR, at, hand, unlink

# seconds: for the image and for the run before this one; for a request; for a client that takes no output. Bytes of output kept
LIMITS = {"wait": 60, "read": 10, "send": 60, "head": 1 << 20, "tail": 4 << 20}
WAITING = 16                            # connections the kernel holds
END_S = 60                              # the server's end: a container that is still being created takes a while to remove
SCOPE_S = 10                            # for systemd to make the server's scope
KINDS = "--mast, --allow-labhand or --untrusted"


class Broker:
    """One tree's broker. `start` returns with the socket open and the server started; `stop` with its container gone."""

    def __init__(self):
        self.p = self.sock = None
        self.why = ""                   # no scope of its own although this process is in a job's unit

    def start(self, tree, repo, setup, sock, allowed_root_pid, note="", problem=None):
        """`setup`: main's (`testenv_setup.Setup`), or None with `problem`, (why, exit code), the answer to every request. `sock`: a path in
        a folder of its own, made for it. Only processes at or below `allowed_root_pid` are served."""
        job = {"tree": tree, "repo": repo, "name": os.path.basename(repo), "setup": setup, "sock": sock, "note": note, "problem": problem,
               "root": (allowed_root_pid, testenv.started(allowed_root_pid)), "limits": dict(LIMITS)}
        self.sock = sock
        env = {k: v for k, v in os.environ.items() if k != VAR}
        env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
        door = socket.socket(socket.AF_UNIX)
        try:
            at(door.bind, sock)
            os.chmod(sock, 0o600)
            door.listen(WAITING)
            if not (jobunit.in_unit(os.getpid()) and self._in_scope(door, env)):
                self._serve(door, env)
            hand(self.p.stdin, job)
        except BaseException:
            self.stop()
            raise
        finally:
            door.close()
        return self

    def _serve(self, door, env, before=(), after=()):
        self.p = subprocess.Popen([*before, sys.executable, "-m", "ccbridge.testenv_server", "serve", str(door.fileno()), *after],
                                  cwd="/", env=env, pass_fds=[door.fileno()], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, start_new_session=True)

    def _in_scope(self, door, env):
        """Start the server outside this job's unit. systemd-run moves itself into the scope and then becomes the server: the same pid, a
        child of this process, with the same pipes. -> did it come up? If not, it is gone, and `why` says so."""
        env = dict(env)
        if at_run := autostart_linux.session_env().get("XDG_RUNTIME_DIR"):
            env["XDG_RUNTIME_DIR"] = at_run
        try:
            self._serve(door, env, [os.environ.get("CCBRIDGE_SYSTEMD_RUN") or "systemd-run", "--user", "--scope", "--quiet", "--collect",
                                    "--no-ask-password", f"--unit=ccb-test-{os.getpid()}-{os.urandom(4).hex()}.scope",
                                    "--slice=ccb-jobs.slice", "--description=ccbridge test: a job's broker", "--"], ["up"])
        except OSError as e:
            self.why = str(e)
            return False
        if select.select([self.p.stdout], [], [], SCOPE_S)[0] and os.read(self.p.stdout.fileno(), 1):
            return True
        self.why = f"systemd-run --scope: {'no answer' if self.p.poll() is None else f'exit {self.p.returncode}'}"
        self.p.kill()                   # it was told nothing yet
        self.p.wait()
        self.p.stdin.close()
        self.p.stdout.close()
        self.p = None
        return False

    def ready(self, seconds):
        """Wait until the image is there or cannot be -> True; False when the server ended; None when `seconds` are over."""
        if not select.select([self.p.stdout], [], [], seconds)[0]:
            return None
        if self.p.stdout.readline():
            return True
        self.p.wait()
        return False

    def stop(self):
        try:
            if self.p:
                try:
                    self.p.stdin.close()
                except OSError:                         # it is gone, and did not take all
                    pass
                try:
                    self.p.wait(END_S)
                except subprocess.TimeoutExpired:       # its children end by themselves: their pipe is gone, too
                    self.p.kill()
                    self.p.wait()
                self.p.stdout.close()
        finally:
            self.p = None
            unlink(self.sock)


def _lab(d):
    """Is this job or task (its data) one whose code must not run here?"""
    return bool(d.get("mast") or d.get("allow_labhand") or d.get("untrusted")
                or (d.get("mast_auto") or {}).get("reasons"))


def subject(d, task):
    """What a job tests -> (tree or "", a note for the output, refused?). `d`: the job's meta; `task`: its task's data. A review tests the
    tree under review."""
    of = task.get("review_of")
    impl = box.task(of) if of else {}
    tree = impl.get("workdir") if of else d.get("cwd")
    return tree or "", f"this tests the tree under review, {tree}" if of else "", any(_lab(x) for x in (d, task, impl))


def told(cfg, d):
    """Is a session of the task with data `d` told of `ccbridge test`? Where its job gets a broker: see `for_job`."""
    if not _wanted(cfg):
        return False
    try:
        tree, _, lab = subject({**d, "cwd": d.get("workdir")}, d)
        return bool(tree) and not lab and os.path.basename(locate(tree)[1]) in cfg["test_env"]
    except Exception:       # noqa: BLE001 - a sentence never keeps a task from its start
        return False


def _open(cfg, tree, note, root):
    """-> a started Broker; None where the tree's repository is not in config test_env. SetupError: that repository is in it, but the
    tree is refused."""
    try:
        tree, repo = locate(tree)
    except SetupError:
        # which repository it is, git does not say: its task's, else one with the folder's own name
        repo = _task_of(None, tree).get("repo") or tree
        if os.path.exists(os.path.join(tree, ".git")) and os.path.basename(os.path.realpath(repo)) in cfg["test_env"]:
            raise
        return None
    if os.path.basename(repo) not in cfg["test_env"]:
        return None
    setup = problem = None
    try:
        setup = Setup(repo, main_commit(repo), "on main")
    except SetupError as e:
        problem = (str(e), e.code)
    return Broker().start(tree, repo, setup, new_sock(), root, note, problem)


def new_sock():
    """A path for a socket in a new folder, right in ccbridge's home. A box mounts that folder read-only, and its parent there is a mount,
    too: in the box nobody can remove, replace or move any part of the path."""
    testenv.state_dir()                 # `ccbridge cleanup` looks for leftovers where this is
    return os.path.join(testenv.own_folder("testsock", config.home())[1], "s")


def _wanted(cfg):
    return bool(cfg and cfg.get("test_env")) and sys.platform.startswith("linux")


def for_job(job, state, env):
    """The runner's: the job's broker, or None; its address goes into the child's `env`. It never keeps a job from its start."""
    broker, meta, cfg = None, job.meta, state.get("cfg")
    if _wanted(cfg):
        try:
            tree, note, lab = subject(meta, box.task(meta.get("task")))
            if tree and not lab:
                broker = _open(cfg, tree, note, os.getpid())
            if broker and broker.why:
                jobkill.log(job, [f"the broker of `ccbridge test` has no scope of its own, it shares the job's unit: {broker.why}"])
        except Exception as e:      # noqa: BLE001 - the job runs all the same
            jobkill.log(job, [f"no broker for `ccbridge test`: {type(e).__name__}: {' '.join(str(e).split())}"])
    give(broker, env)
    return broker


def why_none(meta):
    """Why a job without a broker has none."""
    if subject(meta, box.task(meta.get("task")))[2]:
        return f"refused: not for a job with {KINDS}"
    return "no broker: this job's repository was not in config test_env when the job started, or the broker did not start (runner.log)"


def _task_of(run, tree):
    """The data of the task with this beacon run or this worktree, {} when there is none. A main checkout belongs to no task."""
    run, tree = run and os.path.realpath(run), os.path.realpath(tree)
    for _tid, d in box._tasks():         # files or the store, the newest first
        wd = d.get("workdir") and os.path.realpath(d["workdir"])
        if (run and d.get("beacon_run") and os.path.realpath(d["beacon_run"]) == run) or (
                wd == tree and d.get("repo") and os.path.realpath(d["repo"]) != wd):
            return d
    return {}


@contextlib.contextmanager
def beside(cfg, tree, run=None, during=None):
    """For ccbridge's own check of `tree` (a verify, a merge suite): its broker, or None. The image is there when the check starts: a build in
    it would eat its time. `run`: the beacon run it belongs to. `during(pid)` is told the server's pid before a long wait."""
    broker = None
    try:
        if _wanted(cfg) and tree:
            try:
                wanted, note, lab = subject({"cwd": tree}, _task_of(run, tree))
                broker = _open(cfg, wanted, note, os.getpid()) if wanted and not lab else None
            except (SetupError, OSError, subprocess.SubprocessError) as e:
                say(f"no broker for this check: {type(e).__name__}: {e}")
        if broker and broker.ready(2) is None:
            say(f"the image for the tests of {tree} is being built; the check starts after it")
            if during:
                during(broker.p.pid)
            broker.ready(testenv.BUILD_S)
        yield broker
    finally:
        if broker:
            broker.stop()


def give(broker, env, inside=None):
    """Tell a program that is about to start: its environment, and the box it starts in. -> env"""
    env.pop(VAR, None)
    if broker:
        env[VAR] = broker.sock
        if inside:
            inside.read.append(os.path.dirname(broker.sock))
    return env
