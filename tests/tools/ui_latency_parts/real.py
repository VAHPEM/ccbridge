# -*- coding: utf-8 -*-
"""`ui_latency.py --real`: the same measurements in the app's own window, with a board of a scratch home. Only an orchestrator runs it.

Everything goes through ccbridge's ordinary commands (`repo add`, `plan new`, `task new`, `req new`, `app`), which refuse inside a
worker. `run` asks the same check first, before anything is started or written, and the variables that check reads are handed on to
every command as they are (`guards`), so each command decides for itself on the same facts.

The scratch home lies in the private session's folder: `Session.end` ends the board, the pane hosts and their programs with it. A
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
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLANS, REQS = 8, 10
COMMAND_S = 120


def guards(root):
    """The variables `refuse_inside_worker` reads, by their names in this tree, with the values they have here."""
    sys.path.insert(0, str(root))
    from ccbridge import orch_base, proctree
    names = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_base.REQBG_VAR)
    return {k: os.environ[k] for k in names if k in os.environ}


def beacon():
    """Where the user's own beacon is: the scratch home has none, and a plan or a task needs it. The other settings that lie in the home
    stay in the scratch home, as they are written to (runs, worktrees), or belong to what is not used here (Mast, the coach)."""
    from ccbridge import config
    cfg = config.load()
    return {"CCBRIDGE_BEACON_HOME": config.expand(cfg["beacon_home"]), "CCBRIDGE_BEACON_PYTHON": config.expand(cfg["beacon_python"])}


def refuse(root):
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
                        **guards(tree), **beacon())
        for who in ("AUTHOR", "COMMITTER"):
            self.env.update({"GIT_%s_NAME" % who: "Tester", "GIT_%s_EMAIL" % who: "tester@example.invalid"})
        self.notes = []

    def cc(self, *args, needed=True):
        return self.do([str(self.tree / "bin" / "ccbridge")] + [str(a) for a in args], needed)

    def do(self, argv, needed=True, cwd=None):
        from .session import Trouble
        r = subprocess.run(argv, env=self.env, cwd=str(cwd or self.home), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=COMMAND_S, errors="replace")
        if r.returncode:
            why = "`%s` ended with %d: %s" % (" ".join(argv[:4])[-80:], r.returncode, (r.stderr or r.stdout).strip()[-500:])
            if needed:
                raise Trouble(why)
            self.notes.append(why)
        return r

    def fill(self):
        from . import fixtures
        self.repos = [self.home / "work" / n for n in fixtures.NAMES]
        for r in self.repos:
            r.mkdir(parents=True)
            self.do(["git", "init", "-q", "-b", "main"], cwd=r)
            self.do(["git", "commit", "-q", "--allow-empty", "-m", "start"], cwd=r)
        self.cc("repo", "add", *self.repos)
        steps = "".join("- [ ] P%d step %d\n" % (i, i) for i in range(1, 8))
        for i, r in enumerate(self.repos):
            self.say("%s: %d plans" % (r.name, PLANS))
            for n in range(PLANS):
                title = "Make part %d of %s calm" % (n, r.name)
                f = self.home / "checklist.md"
                f.write_text("# %s\n%s" % (title, steps), encoding="utf-8")
                self.cc("plan", "new", "--title", title, "--checklist", f, "--workdir", r)
        self.reqs()

    def reqs(self):
        """For the Eureka page; an experiment needs a task to come from. Without them only that page is not measured."""
        f, c = self.home / "spec.md", self.home / "checklist.md"
        f.write_text("# Read one thing\nRead it.\n", encoding="utf-8")
        c.write_text("# Read one thing\n- [ ] P1 read\n", encoding="utf-8")
        for n in range(REQS):
            r = self.repos[n % len(self.repos)]
            made = self.cc("task", "new", "--repo", r, "--spec", f, "--checklist", c, needed=False)
            words = [w.strip(".,:;()`") for w in made.stdout.split()]
            task = next((w for w in words if (self.home / ".ccbridge" / "tasks" / w).is_dir() and w), None)
            if made.returncode or not task:
                return
            if self.cc("req", "new", "--repo", r, "--kind", "experiment", "--title", "Way %d" % n, "--question",
                       "Is way %d faster than today's way?" % n, "--decision", "take it or not", "--from-task", task, "--default",
                       "keep today's", needed=False).returncode:
                return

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
            return measure.Places(w, hands)
        finally:
            hands.close()
    finally:
        w.close()


def run(o, results, states, say):
    refuse(HERE.parents[2])
    from . import eyes, measure
    from .session import Session, Trouble
    s = Session(o.size[0], o.size[1], o.scale / 100.0)
    try:
        with s:
            boards, at = {}, {}
            for name, path in o.trees:
                say("%s: learning the places in a test window" % name)
                at[name] = places(s, path, o)
                b = boards[name] = Board(s, path, name, o, lambda text, name=name: say("%s: %s" % (name, text)))
                b.fill()
                b.panes()
                results.notes += b.notes
            for i, count in enumerate(o.shares):
                for name, _path in o.trees:
                    b = boards[name]
                    pid, hands = b.window(), eyes.Hands(s)
                    try:
                        bench = measure.Bench(s, hands, at[name], o.delays)
                        if o.shots:
                            time.sleep(5)
                            eyes.shot(s, Path(o.shots) / ("real-%s-%d.png" % (name, i + 1)))
                        try:
                            bench.learn()
                        except Trouble:
                            if o.shots:
                                eyes.shot(s, Path(o.shots) / ("real-%s-%d-failed.png" % (name, i + 1)))
                            raise
                        bench.thread = lambda seconds: Thread(b.pid("WebKitWebProcess")).watch(seconds)
                        results.facts[name] = {"screen": "%dx%d at %g" % s.logical_size(), "compositor": s.compositor(),
                                               "rows": bench.order, "panes off by (px)": bench.off}
                        states(o, results, name, bench, count, i + 1, b.printing)
                    finally:
                        b.printing(False)
                        hands.close()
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
