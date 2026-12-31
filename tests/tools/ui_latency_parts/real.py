# -*- coding: utf-8 -*-
"""`ui_latency.py --real`: the same measurements in the app's own window, with a board of a scratch home. Only an orchestrator runs it.

Everything goes through ccbridge's ordinary commands (`repo add`, `plan new`, `task new`, `req new`, `app`), which refuse inside a
worker. Who is asking is decided once, by the same check: `run` asks it in the caller's own home, before anything is started or written.
A pane is known by its host's record in that home. The scratch home has no such record, so there CLAUDECODE and the pane's kill tag
would refuse the very orchestrator that just passed. The commands get the session's environment, which is built from nothing and has
neither; what each still checks for itself is who its ancestors are, and the tool is one of them.

The scratch home lies in the private session's folder: `Session.end` ends the board, the pane hosts and their programs with it, by the
session's own mark; `Session.outlive` sees to it when the tool is killed (closing the pane finds only what has the pane's tag). A
stand-in prints in the panes (`real_pane`), never Claude Code. Where things are is learned from a test window of the same tree and
size, which is closed before the app opens, and set right by where the app shows its panes' coloured status lines; which repository a
row is, from the same colours."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent import futures
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLANS, REQS = 8, 10
COMMAND_S = 120
AT_ONCE = 6                    # so many commands fill a scratch home side by side, at most


def beacon():
    """Where the user's own beacon is: the scratch home has none, and a plan or a task needs it. The other settings that lie in the home
    stay in the scratch home, as they are written to (runs, worktrees), or belong to what is not used here (Mast, the coach)."""
    from ccbridge import config
    cfg = config.load()
    return {"CCBRIDGE_BEACON_HOME": config.expand(cfg["beacon_home"]), "CCBRIDGE_BEACON_PYTHON": config.expand(cfg["beacon_python"])}


def refuse(root):
    """The guard of the tree `root`, on this process as it is."""
    sys.path.insert(0, str(root))
    from ccbridge import orch_base
    orch_base.refuse_inside_worker()


class Board:
    """The scratch home of one tree: its repositories, plans, REQs and panes."""

    def __init__(self, session, tree, name, o, say):
        self.s, self.tree, self.o, self.say = session, Path(tree), o, say
        self.home = Path(session.folder, "home-" + name)
        self.flag = self.home / "print"
        self.home.mkdir(0o700)
        self.env = dict(session.env, HOME=str(self.home), CCBRIDGE_HOME=str(self.home / ".ccbridge"), CCBRIDGE_CLAUDE="/bin/false",
                        # never the user's own services: the board is then a process of this session
                        CCBRIDGE_SYSTEMCTL="/bin/false", CCBRIDGE_SYSTEMD_RUN="/bin/false", CCBRIDGE_LOGINCTL="/bin/false",
                        **beacon())
        for who in ("AUTHOR", "COMMITTER"):
            self.env.update({"GIT_%s_NAME" % who: "Tester", "GIT_%s_EMAIL" % who: "tester@example.invalid"})
        self.notes = []
        self.lock, self.running, self.stopped = threading.Lock(), set(), False

    def cc(self, *args, needed=True):
        return self.do([str(self.tree / "bin" / "ccbridge")] + [str(a) for a in args], needed)

    def do(self, argv, needed=True, cwd=None):
        from .session import Trouble
        with self.lock:                                 # so `stop` misses none that starts just now
            if self.stopped:
                raise Trouble("not started, the run ends: " + " ".join(argv[:4])[-80:])
            p = subprocess.Popen(argv, env=self.env, cwd=str(cwd or self.home), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
            self.running.add(p)
        with p:
            try:
                out, err = p.communicate(timeout=COMMAND_S)
            except BaseException:
                self.kill(p)
                raise
            finally:
                with self.lock:
                    self.running.discard(p)
        r = subprocess.CompletedProcess(argv, p.returncode, out, err)
        if r.returncode:
            why = "`%s` ended with %d: %s" % (" ".join(argv[:4])[-80:], r.returncode, (r.stderr or r.stdout).strip()[-500:])
            if needed:
                raise Trouble(why)
            self.notes.append(why)
        return r

    def stop(self):
        """No command starts any more, and those that run are ended (what they started ends with the session)."""
        with self.lock:
            self.stopped = True
            for p in self.running:
                self.kill(p)

    @staticmethod
    def kill(p):
        """With its own children, or one that holds its pipe would keep us waiting."""
        if p.returncode is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def side_by_side(self, line):
        """`line(i, repo)` for each repository, at most `AT_ONCE` at a time. A line does one command after the other. The first error
        ends the other lines too and is raised here; so does a signal."""
        with futures.ThreadPoolExecutor(AT_ONCE) as pool:
            try:
                for f in futures.as_completed([pool.submit(line, i, r) for i, r in enumerate(self.repos)]):
                    f.result()
            except BaseException:
                self.stop()
                raise

    def fill(self):
        """The repositories are independent of each other, so they are filled side by side; `repo add` takes all of them at once."""
        from . import fixtures
        self.repos = [self.home / "work" / n for n in fixtures.NAMES]
        self.side_by_side(self.start)
        self.cc("repo", "add", *self.repos)
        spec, checklist = self.home / "spec.md", self.home / "checklist.md"
        spec.write_text("# Read one thing\nRead it.\n", encoding="utf-8")
        checklist.write_text("# Read one thing\n- [ ] P1 read\n", encoding="utf-8")
        model = self.model()

        def line(i, r):
            self.plans(r)
            self.reqs(i, r, spec, checklist, model)
        self.say("%d plans in each of %d repositories, and %d REQs" % (PLANS, len(self.repos), REQS))
        self.side_by_side(line)

    def start(self, _i, r):
        r.mkdir(parents=True)
        self.do(["git", "init", "-q", "-b", "main"], cwd=r)
        self.do(["git", "commit", "-q", "--allow-empty", "-m", "start"], cwd=r)

    def plans(self, r):
        steps = "".join("- [ ] P%d step %d\n" % (i, i) for i in range(1, 8))
        f = self.home / ("checklist-%s.md" % r.name)
        for n in range(PLANS):
            title = "Make part %d of %s calm" % (n, r.name)
            f.write_text("# %s\n%s" % (title, steps), encoding="utf-8")
            self.cc("plan", "new", "--title", title, "--checklist", f, "--workdir", r)

    def reqs(self, i, r, f, c, model):
        """The REQs of the repository number `i`, for the Eureka page; an experiment needs a task to come from. Without them only that
        page is not measured."""
        for n in range(i, REQS, len(self.repos)):
            made = self.cc("task", "new", "--repo", r, "--spec", f, "--checklist", c, *model, needed=False)
            if made.returncode:
                return
            names = [os.path.basename(w.strip(".,:;()`")) for w in made.stdout.split()]       # its id, or the path of its folder
            task = next((w for w in names if w and (self.home / ".ccbridge" / "tasks" / w).is_dir()), None)
            if not task:
                self.notes.append("no REQs: `task new` did not name its task: " + made.stdout.strip()[-300:])
                return
            if self.cc("req", "new", "--repo", r, "--kind", "experiment", "--title", "Way %d" % n, "--question",
                       "Is way %d faster than today's way?" % n, "--decision", "take it or not", "--from-task", task, "--default",
                       "keep today's", needed=False).returncode:
                return

    def model(self):
        """What `task new` of this tree wants to know about the model and the kind: newer ones refuse a task without them, older ones do
        not know the options. No model ever runs here (CCBRIDGE_CLAUDE)."""
        known = self.cc("task", "new", "--help", needed=False).stdout
        return ((["--model", "sonnet", "--model-why", "made-up task of a speed measurement, no model runs"] if "--model-why" in known else [])
                + (["--kind", "build"] if "--kind" in known else []))

    def panes(self):
        """All panes run before the window opens, so the page starts none (it would start Claude Code 1)."""
        o = self.o
        more = {"flag": str(self.flag), "rate": o.rate, "lines": o.lines, "replay": o.replay, "echo_ms": o.echo, "redraw_all": o.redraw_all}
        self.do(["/usr/bin/python3", "-B", str(HERE / "real.py"), json.dumps(
            {"tree": str(self.tree), "repos": [str(r) for r in self.repos], "more": more})])

    def printing(self, on):
        if on:
            self.flag.touch()
        elif self.flag.exists():
            self.flag.unlink()

    # ---- the app's window
    def window(self):
        """-> the pid of the window's process."""
        env = dict(self.env)
        env.update({k: "0" if v is None else v for k, v in self.o.env.items()})     # the app sets its own where none is given
        r = subprocess.run([str(self.tree / "bin" / "ccbridge"), "app"], env=env, cwd=str(self.home), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=COMMAND_S, errors="replace")
        if r.returncode:
            from .session import Trouble
            raise Trouble("`ccbridge app` ended with %d: %s" % (r.returncode, (r.stderr or r.stdout).strip()[-800:]))
        return self.pid("ccbridge.deskapp_win")

    def pid(self, word):
        """The app's process whose name, or an argument, is `word` (WebKit's sandbox names the page's process in its arguments too)."""
        from .session import Trouble, marked
        for pid, _start in marked(self.s.ident, self.s.folder):
            try:
                words = Path("/proc/%d/cmdline" % pid).read_bytes().decode("utf-8", "replace").split("\0")
                if os.path.basename(words[0]) == word or words[1:3] == ["-m", word]:
                    return pid
            except OSError:
                pass
        raise Trouble("no process of the app is called " + word)


def end_window(pid, seconds=15):
    """The window ends as at a logout (SIGTERM drops its login)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        end = time.monotonic() + seconds
        try:
            os.kill(pid, sig)
            while time.monotonic() < end:
                os.kill(pid, 0)
                if b") Z " in Path("/proc/%d/stat" % pid).read_bytes():
                    return
                time.sleep(0.05)
        except OSError:
            return


class Thread:
    """How long a process's main thread is on a processor (or waits for one) without a break: its state every millisecond. It is
    seen from outside, so the page is not touched; what the thread waits for with a lock counts as a break."""

    def __init__(self, pid):
        self.path, self.stop, self.out = "/proc/%d/task/%d/stat" % (pid, pid), threading.Event(), []

    def watch(self, seconds):
        end, began = time.monotonic() + seconds, None
        with open(self.path, "rb", buffering=0) as f:
            while time.monotonic() < end:
                f.seek(0)
                running, now = f.read(400).rpartition(b")")[2].split()[0] == b"R", time.monotonic()
                if running and began is None:
                    began = now
                elif not running and began is not None:
                    self.out.append(round((now - began) * 1000, 1))
                    began = None
                time.sleep(0.001)
        return [x for x in self.out if x >= 1]


def places(s, tree, o):
    """From a test window of the same tree: the same page files at the same size put everything at the same place."""
    from . import eyes, measure
    w = measure.TestWindow(s, tree, o.window_options, o.env)
    try:
        hands = eyes.Hands(s)
        try:
            at = measure.Places(w, hands)
            at.listed(PLANS)                            # the scratch board's list is shorter than the test window's
            return at
        finally:
            hands.close()
    finally:
        w.close()


def run(o, results, states, say):
    from .session import Session, Trouble
    try:
        refuse(HERE.parents[2])
    except Exception as e:  # noqa: BLE001 - a refusal, or a check that could not be made: nothing starts either way
        raise Trouble("--real: %s" % (e or type(e).__name__)) from e
    from . import eyes, measure
    s = Session(o.size[0], o.size[1], o.scale / 100.0)
    try:
        with s:
            s.outlive()
            boards, at = {}, {}
            for name, path in o.trees:
                say("%s: learning the places in a test window" % name)
                at[name] = places(s, path, o)
                b = boards[name] = Board(s, path, name, o, lambda text, name=name: say("%s: %s" % (name, text)))
                b.fill()
                b.panes()
                results.notes += b.notes
            for i, count in enumerate(o.shares):
                for name, _path in measure.in_turn(o.trees, i + 1):
                    b = boards[name]
                    pids, hands = [b.window()], eyes.Hands(s)

                    def learned(b=b, name=name, number=i + 1, hands=hands):
                        bench = measure.Bench(s, hands, at[name], o.delays)
                        try:
                            bench.learn()
                        except Trouble:
                            results.notes += bench.notes
                            if o.shots:
                                eyes.shot(s, eyes.shot_file(o, name, number, "failed"))
                            raise
                        finally:
                            bench.tell(results, "at the start", name, "learning the places")
                        bench.thread = lambda seconds: Thread(b.pid("WebKitWebProcess")).watch(seconds)
                        results.facts[name] = {"screen": "%dx%d at %g" % s.logical_size(), "compositor": s.compositor(),
                                               "rows": bench.order, "panes off by (px)": bench.off}
                        return bench

                    def anew(b=b, pids=pids, learned=learned):
                        b.printing(False)                               # learned as at the start: while the panes are quiet
                        end_window(pids.pop())
                        pids.append(b.window())
                        return learned()
                    try:
                        if o.shots:
                            time.sleep(5)
                            eyes.shot(s, eyes.shot_file(o, name, i + 1))
                        states(o, results, name, learned(), count, i + 1, b.printing, anew)
                    finally:
                        b.printing(False)
                        hands.close()
                        for pid in pids:
                            end_window(pid)
    finally:
        results.left = s.left


def start_panes(doc):
    """In a process of the measured tree: the panes' hosts, as the board starts them, with the stand-in as their program."""
    refuse(doc["tree"])
    from ccbridge import termsess, webterm
    sys.path.insert(0, str(HERE))
    import fixtures
    for i, repo in enumerate(doc["repos"]):
        for pane in fixtures.PANES:
            argv = ["/usr/bin/python3", "-B", str(HERE / "real_pane.py"), json.dumps(dict(doc["more"], repo=i, pane=pane))]

            def command(path, _pane, argv=argv, **_choice):
                return {"argv": argv, "cwd": path, "env": dict(os.environ)}
            termsess.start(webterm.repo_key(repo), repo, pane, command=command)


if __name__ == "__main__":
    start_panes(json.loads(sys.argv[1]))
