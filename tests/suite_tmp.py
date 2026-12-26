# -*- coding: utf-8 -*-
"""Starts tests/run_suite.sh again, once, with a private /tmp (Linux, bubblewrap). Only run_suite.sh calls this:

    python3 -I -S tests/suite_tmp.py start SCRIPT [ID ...]

It takes the script's place (`exec`: the same pid) and either becomes the script again, in the shared /tmp, with one line on
stderr that says why; or stays as the parent of the script in a mount namespace whose /tmp is an empty tmpfs. That one is
gone with the last process that sees it, and `--die-with-parent` with `--unshare-pid` ends them all, also after a `kill -9`
of this process: no code has to clean up. docs/ARCHITECTURE.md, "The suite's private /tmp".

- `GUARD` in the script's environment: it was started from here and goes on where it is.
- bwrap can fail to start while Docker changes mounts. The last step inside (`inside`) says that it stands and waits for
  the word to go on; only a start without that sign is made again (`STARTS` in all), so a suite never runs twice.
- A stop (Ctrl-C, TERM, HUP) goes on to the script by its pidfd: bwrap itself has them blocked, or it would end first and
  the suite with it, by SIGKILL. The script then ends as it does without all this, and its exit code is this one's.
- Containers are the Docker daemon's, not the namespace's, and what watches them inside (`store_cluster.watch_container`) ends
  with it. So a small process outside (`cleaner`) removes those of this namespace once this process is gone.
Standard library, Python 3.9."""
import os
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

TMP = "/tmp"
GUARD = "CCBRIDGE_SUITE_TMP_STARTED"
SIZE = 4 << 30                      # bytes of the private /tmp; one suite holds about 154 MB
SHM = 1 << 30                       # of the private /dev/shm: the tests' PostgreSQL is killed with the namespace and leaves segments
STARTS = 5                          # as `ccbridge/reqbg_bwrap.py`
STOPS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
OURS, OWNER = "ccbridge.test", "ccbridge.owner"      # the labels of `tests/store_cluster.py`: 1, uid|pid namespace|pid|start
TEST_OWNER = "ccbridge.test.owner"  # of `ccbridge/testenv.py`, beside the same OURS: pid:start@number of the pid namespace
GRACE = 10.0                        # s the cleaner goes on after a stop: a `docker run` under way still ends
# what must still be there under the new mount, besides the tree, the script and this Python
PATHS = ("TMPDIR", "CCBRIDGE_MAST_SRC", "CCBRIDGE_TOKAUDIT_SRC")


def say(text):
    try:
        os.write(2, f"run_suite: {text}\n".encode())
    except OSError:
        pass


def is_private(path=TMP):
    """Is `path` a private one already (the box of ccbridge/box.py, a suite around this one)? The sign: it is a mount of its
    own that belongs to this user and that nobody else may write to. The machine's /tmp is root's and open to all, a tmpfs
    or not; bwrap makes its tmpfs as the user, 0755."""
    try:
        st = os.stat(path)
        return os.path.ismount(path) and st.st_uid == os.getuid() and not stat.S_IMODE(st.st_mode) & 0o022
    except OSError:
        return False


def hidden(paths, tmp=TMP):
    """The first (name, path) that lies below `tmp`, by its name or resolved; `tmp` itself does not count."""
    for name, p in paths:
        for q in {os.path.abspath(p), os.path.realpath(p)} if p else ():
            if any(q.startswith(t + "/") for t in {tmp, os.path.realpath(tmp)}):
                return name, p
    return None


def why_shared(script):
    """Why this run cannot have a /tmp of its own; None when it can."""
    if not sys.platform.startswith("linux"):
        return "a private one needs Linux"
    if not shutil.which("bwrap"):
        return "no bwrap here (bubblewrap)"
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):       # some builds of 3.9
        return "this Python has no pidfd"
    hit = hidden([("the tree", os.getcwd()), ("the script", script), ("python3", sys.executable)]
                 + [(k, os.environ.get(k)) for k in PATHS])
    return f"{hit[0]} lies below it ({hit[1]})" if hit else None


def become(script, args):
    """This process is the script from here on."""
    for s in (signal.SIGPIPE, signal.SIGXFSZ):      # Python ignores them, and an ignored signal stays so
        signal.signal(s, signal.SIG_DFL)
    os.execve("/bin/bash", ["/bin/bash", script, "--", *args], dict(os.environ, **{GUARD: "1"}))


def inside(sock, err, script, args):
    """The last step in the namespace: says that it stands, with a pidfd of this process, and waits for the word."""
    s = socket.socket(fileno=sock)
    socket.send_fds(s, [b"1"], [os.pidfd_open(os.getpid()), os.open("/proc/self/ns/pid", os.O_RDONLY)])
    if s.recv(1) != b"1":                           # the parent is gone, or was stopped meanwhile
        os._exit(1)
    s.close()
    os.dup2(err, 2)                                 # the suite's own error output; bwrap's words went elsewhere
    os.close(err)
    if signal.getsignal(signal.SIGINT) != signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.SIG_DFL)            # not Python's exception
    signal.pthread_sigmask(signal.SIG_UNBLOCK, STOPS)
    become(script, args)


def cleaner(alive, ns):
    """Outside, detached: when the run is over (`alive` ends; a byte before: by itself, so one look is enough), remove the
    containers that processes of the pid namespace `ns` started. The open `ns` keeps its number from being given again."""
    ended = os.read(alive, 1) == b"1"
    space, end = os.fstat(ns).st_ino, time.monotonic() + GRACE
    server, test = f"{os.getuid()}|pid:[{space}]|", f"@{space}"

    def docker(*args):
        try:
            return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    while True:
        rows = docker("ps", "-a", "--no-trunc", "--filter", f"label={OURS}=1", "--format",
                      '{{.ID}}\t{{.Label "%s"}}\t{{.Label "%s"}}' % (OWNER, TEST_OWNER))
        cells = [(x.split("\t") + ["", ""])[:3] for x in rows.splitlines()]
        ids = [c for c, owner, tester in cells if c and (owner.startswith(server) or tester.endswith(test))]
        if ids:
            docker("rm", "-f", "-v", *ids)
        if ended or time.monotonic() >= end:
            return
        time.sleep(1)


class Run:
    """The starts and the one run."""

    def __init__(self, script, args):
        self.script, self.args = script, args
        self.got, self.pidfd = [], None             # stop signals so far; the script's pidfd once it stands
        self.alive = None                           # the cleaner waits for its end
        for s in STOPS:
            if signal.getsignal(s) != signal.SIG_IGN:           # `nohup`: a hang-up stays ignored, inside too
                signal.signal(s, self.stop)

    def stop(self, signum, frame):
        self.got.append(signum)
        if self.pidfd is not None:
            self.send(signum)

    def send(self, signum):
        try:
            signal.pidfd_send_signal(self.pidfd, signum)
        except OSError:                             # it has ended
            pass

    def start(self):
        """One start. -> (bwrap's process, does the script run, bwrap's words)"""
        ours, theirs = socket.socketpair()
        heard, words = os.pipe()                    # bwrap says a line or two: never full
        os.set_blocking(heard, False)
        try:
            err = os.dup(2)
        except OSError:                             # closed by the caller
            err = os.open(os.devnull, os.O_WRONLY)
        argv = [shutil.which("bwrap") or "bwrap", "--dev-bind", "/", "/", "--size", str(SIZE), "--tmpfs", os.path.realpath(TMP),
                "--size", str(SHM), "--tmpfs", "/dev/shm", "--unshare-ipc", "--unshare-pid", "--proc", "/proc",
                "--die-with-parent", "--", sys.executable, "-I", "-S", os.path.abspath(__file__), "inside",
                str(theirs.fileno()), str(err), self.script, *self.args]
        with ours:
            before = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)        # bwrap inherits that, `inside` ends it
            try:
                p = subprocess.Popen(argv, stderr=words, pass_fds=(theirs.fileno(), err))
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, before)
                theirs.close()
                os.close(err)
                os.close(words)
            while not self.got and not select.select([ours], [], [], 0.2)[0]:
                pass
            fds = [] if self.got else socket.recv_fds(ours, 1, 2)[1]        # none: bwrap has ended
            if fds:
                self.watch(fds.pop())
                self.pidfd = fds[0]
                if self.got:                        # came before the pidfd was known: nothing has begun
                    fds = []
                else:
                    ours.sendall(b"1")
        if not fds:                                 # no word was given: what stands inside ends by itself
            try:
                p.wait(5 if self.got else None)
            except subprocess.TimeoutExpired:       # stopped, and bwrap hangs: it ends with this process
                pass
        try:
            text = os.read(heard, 4000).decode("utf-8", "replace")
        except BlockingIOError:
            text = ""
        if not fds:                                 # else it stays open: bwrap may still have a word, and no broken pipe
            os.close(heard)
        return p, bool(fds), " ".join(text.split())[:300]

    def watch(self, ns):
        if shutil.which("docker"):
            # not the run's mark: what stops a job or a suite must not stop this one
            keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "XDG_RUNTIME_DIR") or k.startswith("DOCKER_")}
            theirs, self.alive = os.pipe()
            try:
                subprocess.Popen([sys.executable, "-I", "-S", os.path.abspath(__file__), "cleaner", str(theirs), str(ns)], env=keep, cwd="/",
                                 pass_fds=(theirs, ns), start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:                         # the run goes on without
                pass
            os.close(theirs)
        os.close(ns)

    def main(self):
        words = ""
        for n in range(STARTS):
            try:
                p, runs, said = self.start()
            except OSError as e:                    # bwrap cannot be executed
                words = str(e)
                break
            if runs:
                if n:
                    say(f"bwrap did not start {n} time(s), nothing had begun, started again ({words})")
                return self.end(p.wait())
            if self.got:
                self.die(self.got[0])
            if p.returncode < 0:                    # somebody killed it: not a failed start
                return 128 - p.returncode
            words = said or f"exit {p.returncode}"
        say(f"uses the shared {TMP}: bwrap does not start here ({words})")
        self.let_go()
        become(self.script, self.args)

    def let_go(self):
        """The stops are no longer noted here, where the script would never hear of them: one that came ends this process now,
        a later one does it by itself. Blocked meanwhile, so that none falls between the two."""
        before = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)        # the handler of one that came before has run
        for s in STOPS:
            if signal.getsignal(s) != signal.SIG_IGN:
                signal.signal(s, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
        if self.got:
            self.die(self.got[0])

    def end(self, code):
        """The script's exit code. Killed by the signal that came here (bwrap tells it as 128 + n): so ends this one."""
        if self.alive is not None and not self.got and code in (0, 1):
            try:
                os.write(self.alive, b"1")
            except OSError:
                pass
        for s in self.got:
            if s != signal.SIGINT and code == 128 + s:
                self.die(s)
        return code if code >= 0 else 128 - code

    @staticmethod
    def die(signum):
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def main(argv):
    if argv[0] == "inside":
        inside(int(argv[1]), int(argv[2]), argv[3], argv[4:])
    if argv[0] == "cleaner":
        return cleaner(int(argv[1]), int(argv[2]))
    script, args = argv[1], argv[2:]
    if is_private():
        become(script, args)
    why = why_shared(script)
    if why:
        say(f"uses the shared {TMP}: {why}")
        become(script, args)
    return Run(script, args).main()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
