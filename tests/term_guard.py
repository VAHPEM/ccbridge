# -*- coding: utf-8 -*-
"""The suite's guard for the Terminal tab (orchestrator finding L1: a test once left 12 pane hosts in the REAL
`~/.ccbridge/term/`, and a running pane is left alone by `start`, so Ve saw shells instead of Claude Code).

- `install(environ)`: `termsess.FORBID_VAR` = the real ccbridge homes (the user's `~/.ccbridge` from the password
  database, not $HOME, plus a CCBRIDGE_HOME this pytest inherited), so `termsess.term_dir` refuses them (TermError)
  in this process and in every child that inherits the environment.
- `real_entries()`: the names in the real `~/.ccbridge/term/` that this code writes (pane dirs = 16 hex, termlaunch's
  `sessions.json` / `sessions.lock` / `orchestrator.token`; conftest fails a test after which a new one appears: pane
  state or a token written by a child that dropped the variable). Other names are ignored: a real board / another
  checkout running meanwhile writes its own files there (e.g. `board.secret`), which no test here can create.
- `snapshot()` / `me()` / `new_entries(before, me)`: what conftest fails on: a new name that this run may have made.
  A pane dir the live board (or its panes, Ve's shell) makes meanwhile is not: its owner.json (`termsess.pane_dir`,
  written before the dir appears) records its maker's ancestry, without this pytest (pid + start) and WITH the board
  server (run/board.json) or a board pane's host (state.json): positive evidence, since a chain read by ppid stops
  at a double fork, so a detached child of this run has neither (review F1). Why this signal: the maker knows its
  own ancestry at that moment; the environment is what a leaking child drops, and repo key / path / time do not
  tell a test from the board.
- `outsiders(plain)`: the second sure sign, for what a board or a Claude Code of the user makes: the processes that ran
  when the suite started. What the suite forks has as ancestors only the suite, processes started later, and the
  suite's own ancestors (an orphan goes to pid 1 or to a "child subreaper" above it, which is above the suite too).
  So a maker that ran before is not the suite's. Nor is one whose nearest ancestor that ran before is not above the
  suite, but only when that ancestor is known to start programs for its own user alone (`starts_for_user`: ccbridge,
  Claude Code, a shell somebody types in). Any other program may start what others ask it to (`systemd --user`, a tmux
  server, a terminal application), so the suite may have asked: nobody can tell, and that is a failure. One more is
  known, by what the kernel says and not by its name alone: a Claude app's own command server (`asked_by_claude_only`).
  `sessions.json` / `sessions.lock` have such a record too (`termlaunch._record_owner`: sessions.owner.json, for
  exactly that file: device, inode, mtime).
- `Watch`: what conftest asks after each test: the new names to blame, each ONCE; the others are kept for one line
  at the end of the run.
- `Recorder`: wraps `termsess.start` for one test; `leftovers()` stops every host that test started and still runs
  (through its socket, then SIGKILL to host and child) and names them: conftest fails the test.
Standard library only."""
import json
import os
import pwd
import re
import signal
import socket
import stat
import struct
import subprocess
import time
from pathlib import Path

ENV = "CCBRIDGE_TEST_FORBID_HOME"            # = ccbridge.termsess.FORBID_VAR (no ccbridge import at conftest load)


def real_homes(inherited=None):
    homes = [os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".ccbridge")]
    if inherited:
        homes.append(os.path.expanduser(inherited))
    return [os.path.realpath(h) for h in homes]


def install(environ, inherited=None):
    environ[ENV] = os.pathsep.join(real_homes(inherited))


OWN = re.compile(r"[0-9a-f]{16}|sessions\.json|sessions\.lock|orchestrator\.token")


def real_entries():
    return set(snapshot())


def snapshot():
    """{name: (st_dev, st_ino)} of `real_entries`' names in the real `~/.ccbridge/term/`."""
    return {n: i[:2] for n, i in look().items()}


def look():
    """{name: (st_dev, st_ino, more)}: `more` changes when the entry's record (`record_of`) may no longer be true of it:
    the mtime of a file, (inode, mtime) of a pane dir's owner.json (the dir's own mtime changes in normal use)."""
    base, out = os.path.join(real_homes()[0], "term"), {}
    try:
        names = os.listdir(base)
    except OSError:
        return out
    for n in names:
        if OWN.fullmatch(n):
            try:
                st = os.lstat(os.path.join(base, n))
            except OSError:
                continue                         # gone again: nothing to blame
            more = st.st_mtime_ns
            if stat.S_ISDIR(st.st_mode):
                try:
                    rec = os.lstat(os.path.join(base, n, "owner.json"))
                    more = (rec.st_ino, rec.st_mtime_ns)
                except OSError:
                    more = None
            out[n] = (st.st_dev, st.st_ino, more)
    return out


def me():
    """(pid, `ps lstart`) of this pytest; lstart None when ps fails (the pid alone is then this process: a chain is
    recorded while its maker runs, during this suite, while this pid is ours)."""
    return os.getpid(), lstart(os.getpid())


def lstart(pid, command=False):
    """`ps lstart` of `pid` (words joined by one space, as `proctree.ancestry` records it), None when ps fails;
    `command`: (lstart, command line) or None."""
    try:
        r = subprocess.run(["ps", "-ww", "-o", "lstart=,command=" if command else "lstart=", "-p", str(int(pid))],
                           capture_output=True, text=True, timeout=10, env=dict(os.environ, LC_ALL="C"),
                           stdin=subprocess.DEVNULL)
        f = r.stdout.split(None, 5) if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        f = []
    if len(f) < 5:
        return None
    return (" ".join(f[:5]), f[5] if len(f) > 5 else "") if command else " ".join(f[:5])


def board_server():
    """{(pid, start)} of the live board server and terminal server: the pids the real home's run/board.json and term.json name
    (`boardsock`) while they run `-m ccbridge.graphserver` / `term_server`, their start from ps. A file missing / bad or a failed ps: not in it (its panes count)."""
    out = set()
    for name, module in (("board", "ccbridge.graphserver"), ("term", "ccbridge.term_server")):
        try:
            with open(os.path.join(real_homes()[0], "run", name + ".json"), encoding="utf-8") as fh:
                pid = int(json.load(fh)["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        got = lstart(pid, command=True) if pid > 1 else None   # a reused pid runs another program: not the server
        if got and f" -m {module} " in f" {got[1]} ":
            out.add((pid, got[0]))
    return out


def host_of(d):
    """(host_pid, host_start) a pane dir's state.json records (`ptyhost`), else None."""
    try:
        with open(os.path.join(d, "state.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        pid, start = st.get("host_pid"), st.get("host_start")
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return None
    return (pid, start) if isinstance(pid, int) and pid > 1 and isinstance(start, str) and start else None


SHELL = re.compile(r"-?(ba|z|da|k|mk|fi|tc|c)?sh")
TYPED_IN = re.compile(r"-[ils]+|--(login|interactive)")         # a shell with a script or `-c` may serve anybody
PYTHON, CCBRIDGE = re.compile(r"python[\d.]*", re.I), re.compile(r"ccbridge(\.\w+)*")


def starts_for_user(command):
    """True when this command line is a program known to start others only for the user it belongs to: a program of
    ccbridge (`python [flags] -m ccbridge...`: the board server, a pane's host, the app), Claude Code, a shell somebody
    types in. Anything else, a path with spaces too: False (could not tell)."""
    words = command.split()
    if not words:
        return False
    name, args = os.path.basename(words[0]), words[1:]
    if SHELL.fullmatch(name):
        return all(TYPED_IN.fullmatch(w) for w in args)
    if name == "node" and args:                                 # Claude Code from npm
        return "/@anthropic-ai/claude-code/" in args[0] or os.path.basename(args[0]) == "claude"
    if PYTHON.fullmatch(name):
        while args and re.fullmatch(r"-[bBdEiIOPqsSuv]+", args[0]):      # flags without a value
            args = args[1:]
        return len(args) > 1 and args[0] == "-m" and bool(CCBRIDGE.fullmatch(args[1]))
    return name == "claude"


def runs_commands(command):
    """Desktop Commander, the MCP server through which a Claude app's chat runs commands: it takes orders on stdin."""
    words = command.split()
    return len(words) > 1 and os.path.basename(words[0]) == "node" and (
        os.path.basename(words[1]) == "desktop-commander" or "/@wonderwhy-er/desktop-commander/" in words[1])


def is_claude(command):
    """The Claude desktop app or Claude Code: what they order of their own server comes from the user's chat."""
    name = os.path.basename((command.split() or [""])[0])
    return name == "claude-desktop" or name in ("claude", "node") and starts_for_user(command)


def unix_peer(inode):
    """The inode at the other end of a connected unix socket (Linux: sock_diag), None when the kernel does not say."""
    ask = struct.pack("=BBHIIIII", socket.AF_UNIX, 0, 0, 0xffffffff, inode, 4, 0xffffffff, 0xffffffff)     # 4: the peer
    try:
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as s:        # NETLINK_SOCK_DIAG
            s.settimeout(5)
            s.send(struct.pack("=IHHII", 16 + len(ask), 20, 1, 1, 0) + ask)    # SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST
            got = s.recv(65536)
        size, kind = struct.unpack_from("=IH", got)
        if kind != 20 or struct.unpack_from("=I", got, 20)[0] != inode:
            return None
        at = 32                                                                # past nlmsghdr and unix_diag_msg
        while at + 8 <= size:
            n, what = struct.unpack_from("=HH", got, at)
            if what == 2:                                                      # UNIX_DIAG_PEER
                return struct.unpack_from("=I", got, at + 4)[0] or None
            at += max(4, n + 3 & ~3)
    except (OSError, AttributeError, struct.error):
        pass
    return None


def listening():
    """The inodes of the sockets that take connections (tcp, unix); None when that cannot be read."""
    out = set()
    try:
        for name, state, want, inode in (("tcp", 3, "0A", 9), ("tcp6", 3, "0A", 9), ("unix", 3, "00010000", 6)):
            if name == "tcp6" and not os.path.exists("/proc/net/tcp6"):
                continue                                                       # a kernel without IPv6
            with open(f"/proc/net/{name}", encoding="utf-8", errors="replace") as fh:
                out |= {int(f[inode]) for f in map(str.split, list(fh)[1:]) if len(f) > inode and f[state] == want}
    except (OSError, ValueError):
        return None
    return out


def sockets(pid):
    """{fd: inode} of the sockets `pid` holds; None when that cannot be read."""
    out = {}
    try:
        for fd in os.listdir(f"/proc/{pid}/fd"):
            try:
                to = os.readlink(f"/proc/{pid}/fd/{fd}")
            except FileNotFoundError:
                continue                                                       # closed meanwhile
            if to.startswith("socket:["):
                out[int(fd)] = int(to[8:-1])
    except (OSError, ValueError):
        return None
    return out


def asked_by_claude_only(plain):
    """The pids in `plain` of command servers (`runs_commands`) that nobody but the Claude app above them can ask: stdin is
    a socket whose other end that app holds and no other process, and the server listens nowhere. So the suite cannot
    have asked. Another client, a leaked end, no /proc (macOS): not in it, could not tell. Not seen: a holder that is root's
    or hides its files (a browser's sandbox); a process of the suite does neither."""
    servers = [p for p, row in plain.items() if runs_commands(row[3])]
    if not servers:
        return set()
    held, listens, out = {p: sockets(p) for p in plain}, listening(), set()
    for p in servers:
        above, q = set(), plain[p][0]
        while q in plain and q > 1 and q not in above:
            above.add(q)
            q = plain[q][0]
        fds = held[p] or {}
        peer = unix_peer(fds[0]) if 0 in fds else None
        holders = {q for q, has in held.items() if peer and has and peer in has.values()}
        if listens is not None and not listens & set(fds.values()) and len(holders) == 1 and holders <= above \
                and is_claude(plain[min(holders)][3]):
            out.add(p)
    return out


class Outsiders:
    """`older`: {(pid, start)} that ran when the suite started, not the suite or below it; `above`: the pids of the
    suite's ancestors; `known`: those of `older` that start programs for their user only (`starts_for_user`,
    `asked_by_claude_only`)."""

    def __init__(self, older=(), above=(), known=()):
        self.older, self.above, self.known = frozenset(older), frozenset(above), frozenset(known)

    def made(self, chain):
        """True when a process with this ancestry cannot be the suite's."""
        chain = [tuple(x) for x in chain]
        by = next((x for x in chain if x in self.older), None)       # who started it, or the maker itself
        if by is None or by[0] <= 1:
            return False
        return by == chain[0] or by[0] not in self.above and by in self.known


def outsiders(plain, me=None, suites=()):
    """`Outsiders` from one `proctree._ps(PS_NOENV)`; empty (nobody is excused by it) when this process's chain up
    to pid 1 is not whole in it. `suites`: pids another run of a suite started (`leftovers.marked`: a part that runs
    beside this one, or left it behind): never the user's."""
    me = os.getpid() if me is None else me
    above, p = [], me
    while p in (plain or {}) and p > 1 and p not in above:
        above.append(p)
        p = plain[p][0]
    if not above or p != 1:
        return Outsiders()
    below, grew = {me}, True
    while grew:
        more = {q for q, row in plain.items() if row[0] in below} - below
        below |= more
        grew = bool(more)
    older = {(q, row[2]): row[3] for q, row in plain.items() if q not in below and q not in suites}
    served = asked_by_claude_only(plain)
    return Outsiders(older, above[1:] + [1], {x for x, command in older.items()
                                              if starts_for_user(command) or x[0] in served})


def new_entries(before, own, out=Outsiders()):
    """The names in the real term dir since `before` (`snapshot()`) that this test run may have made. Not counted:
    a name whose (dev, inode) was there (a repo rename moved it), and a pane dir the live board made (`foreign`):
    its owner.json (written before the dir appears, `termsess.pane_dir`; sessions.*: sessions.owner.json) records a maker chain
    (`proctree.owner`) without `own` (`me()`) that holds the board server (recorded then, or `board_server`) or the host of a
    pane dir not counted (one there before, or the board's: a pane's shell descends from its host, which the
    host's double fork cut off from the board). Counted (could not tell is never "not ours"): no or a bad
    owner.json, a chain None (its maker's ps failed), a chain with neither (a detached child of this run: F1), any
    other name. `out`: `Outsiders`, the maker's chain says the same without a board."""
    known = set(before.values())
    base = os.path.join(real_homes()[0], "term")
    new = {n for n, ident in snapshot().items() if n not in before and ident not in known}
    boards = board_server()
    for n in before:
        h = host_of(os.path.join(base, n))
        if h:
            boards.add(h)
    grew = True
    while grew:                                  # a pane the board's new pane made: its host joins the board
        grew = False
        for n in sorted(new):
            d = os.path.join(base, n)
            if foreign(d, own, boards, out):
                new.discard(n)
                h = host_of(d)
                if h:
                    boards.add(h)
                grew = True
    return sorted(new)


def record_of(d):
    """The maker's record of entry `d`: a pane dir's owner.json, or what sessions.owner.json says of this very
    sessions.* file. None: there is none, or it is another file's."""
    base, name = os.path.split(d)
    try:
        if not name.startswith("sessions."):
            with open(os.path.join(d, "owner.json"), encoding="utf-8") as fh:
                rec = json.load(fh)
        else:
            with open(os.path.join(base, "sessions.owner.json"), encoding="utf-8") as fh:
                rec = json.load(fh)[name]
            st = os.lstat(d)
            if rec["id"] != [st.st_dev, st.st_ino, st.st_mtime_ns]:
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return rec if isinstance(rec, dict) else None


def foreign(d, own, boards, out=Outsiders()):
    """True only when `d`'s record (`record_of`) names a full chain without `own` (pid, start or None) that holds its
    recorded "board" (`proctree.owner`: the board server named by run/board.json when the dir was made, so a
    board restart mid-suite changes nothing: review round 3) or one of `boards` ((pid, start): the board server
    now, a board pane's host), or that `out` knows. A board or host the suite itself runs under proves nothing by being
    in the chain: it may have adopted an orphan of the suite (Linux: a child subreaper)."""
    rec = record_of(d) or {}
    chain, board = rec.get("chain"), rec.get("board")
    if not isinstance(chain, list) or not chain or not all(
            isinstance(x, list) and len(x) == 2 and type(x[0]) is int and isinstance(x[1], str) for x in chain):
        return False
    if any(x[0] == own[0] and (own[1] is None or x[1] == own[1]) for x in chain):
        return False
    if out.made(chain):
        return True
    chain = [x for x in chain if x[0] not in out.above]
    if isinstance(board, list) and len(board) == 2 and isinstance(board[1], str) and board in chain:
        return True                              # the board server it ran under when made (survives a restart)
    return any((x[0], x[1]) in boards for x in chain)


class Watch:
    """The real term dir during one run: `check()` after each test."""
    WAIT = 2.0      # the maker's record follows its file at once; so long is a name without one looked at again

    def __init__(self, own, out=Outsiders()):
        self.own, self.out, self.last = own, out, look()
        self.before = {n: i[:2] for n, i in self.last.items()}
        self.told, self.ignored = set(), set()

    def check(self):
        """-> the names this run may have made, each told once."""
        if look() == self.last:                  # as after the last test, no file written since: no need to ask `ps`
            return []
        known, bad = set(self.before.values()), {}         # bad: {name: when its wait ends}
        limit = time.monotonic() + 5 * self.WAIT           # names may join the wait, but not for ever
        while True:
            t, seen = time.monotonic(), look()
            blamed = set(new_entries(self.before, self.own, self.out)) - self.told
            after = look()
            now = {n: i for n, i in seen.items() if after.get(n) == i}      # what that judged; the rest: once more
            for n in blamed:
                bad.setdefault(n, t + self.WAIT)
            for n in set(bad) - blamed:
                if n in now:                     # only a name still there can be cleared: one gone again stays blamed
                    del bad[n]
            if t >= limit or now == after and all(t >= end for end in bad.values()):
                break
            time.sleep(0.1)
        bad = sorted(bad)
        self.last = now
        self.told.update(bad)
        self.ignored |= {n for n, i in now.items() if n not in self.before and i[:2] not in known} - self.told
        return bad

    def line(self):
        """The one line for the end of the run, or None."""
        names = sorted(self.ignored - self.told)
        n = len(names)
        return n and (f"Terminal guard: {n} new entr{'y' if n == 1 else 'ies'} in the real ~/.ccbridge/term ignored, made "
                      f"by the user's own board or Claude Code during the run: {', '.join(names)}") or None


class Recorder:
    """The pane dirs `termsess.start` was called for during one test."""

    def __init__(self, termsess):
        self.ts, self.dirs, self.real = termsess, [], termsess.start

    def __enter__(self):
        def start(key, repo_path, pane, **kw):
            try:
                return self.real(key, repo_path, pane, **kw)
            finally:
                try:
                    self.dirs.append(Path(self.ts.pane_dir(key, pane)))
                except Exception:  # noqa: BLE001 - refused home / bad pane: nothing was started
                    pass
        self.ts.start = start
        return self

    def __exit__(self, *a):
        if self.ts.start is not self.real:
            self.ts.start = self.real

    def leftovers(self, grace=3.0):
        """Stop every recorded host still running (after `grace` s for one that is ending) -> their pane dirs."""
        left = []
        for d in dict.fromkeys(self.dirs):
            end = time.time() + grace
            while time.time() < end and self.running(d):
                time.sleep(0.05)
            if self.running(d):
                left.append(str(d))
                kill(self.ts, d)
        return left

    def running(self, d):
        s = self.ts.connect(d, timeout=0.5)
        if s is not None:
            s.close()
            return True
        return self.ts.host_alive(self.ts.read_state(d), d)


def kill(termsess, d):
    from ccbridge import ptyhost
    s = termsess.connect(d, timeout=1)
    if s is not None:
        try:
            s.settimeout(10)
            ptyhost.send_msg(s, b"k")
            while s.recv(65536):
                pass
        except OSError:
            pass
        s.close()
    st = termsess.read_state(d)
    if st.get("state") == "running":
        for k in ("host_pid", "child_pid"):
            pid = st.get(k)
            if isinstance(pid, int) and pid > 1:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
