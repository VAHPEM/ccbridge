# -*- coding: utf-8 -*-
"""Killing a child process and everything it started (`ledgerio._kill_group`: the ledger helper, a verify pre-check).

Who counts as a member of the tree:
- every descendant of the root still linked by ppid, also one in a session / process group of its own (beacon's
  verify child runs with start_new_session);
- every process of this user whose environment carries the root's kill tag (`TAG_VAR=<hex>`, set in the root's
  environment, inherited by its descendants), and their descendants: this reaches a descendant re-parented to pid 1
  before the kill (a double fork, `nohup ... &` from a shell that exits). macOS shows the environment (`ps -E`) only
  of non-platform binaries: a re-parented `/bin/sh` or `/bin/sleep` has no visible tag, nor has a process that
  cleared its environment; such a process, once re-parented, is not found (the residual). Linux: the environment is
  /proc/<pid>/environ (`ps` has no `-E` there).

Identity is (pid, start time `ps lstart`, Linux: `steady`). Nothing is killed before the kill set is decided: the
tree is frozen by SIGSTOP in rounds of fresh `ps` snapshots (a stopped process can neither fork nor exit: its pid stays),
then one snapshot taken after every stop decides: a stopped pid whose start time is still the one it had when it was
seen as a member is killed; any other stopped pid (gone, reused, or of unknown start time) is resumed with SIGCONT
and never killed. A root that is already reaped (`returncode` set) is never signalled, nor walked from: its pid may
belong to someone else now; tagged processes are still killed. Standard library only."""
import errno
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time

TAG_VAR = "CCBRIDGE_KILL_TAG"
PS_LIMIT, PS_FLOOR = 10.0, 2.0   # one `ps`; and the least it still gets when its caller's deadline is (nearly) past
_TAG_RE = re.compile(r"(?:^|\s)" + TAG_VAR + r"=([0-9a-f,]+)(?=\s|$)")
PROC = "/proc"                   # Linux: a process's facts as files (tests point it at a fake folder)
PS, PS_ENV = "/bin/ps", {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}   # never the caller's PATH: a fake ps hides runners
PS_CMD = [PS, "-A", "-E", "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="]
PS_NOENV = [PS, "-A", "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="]   # a ps without -E: no tags


def new_tag():
    return secrets.token_hex(16)


def tagged_env(env, tag):
    """`env` with `tag` added to its kill tags (a tag it inherited is kept: an outer kill still finds the child)."""
    old = env.get(TAG_VAR, "")
    return dict(env, **{TAG_VAR: f"{old},{tag}" if _TAG_RE.fullmatch(f"{TAG_VAR}={old}") else tag})


def _tags(text):
    return frozenset(t for m in _TAG_RE.findall(text) for t in m.split(",") if len(t) == 32)


def ps_timeout(until=None):
    """The limit of one `ps` run for a caller that must end by `until` (time.time(); None: no deadline)."""
    return PS_LIMIT if until is None else min(PS_LIMIT, max(PS_FLOOR, until - time.time()))


def _linux():
    return sys.platform.startswith("linux")


def steady(run):
    """`run()` (one `ps`) -> (its result, fix): `fix(words)` = the start time to record and compare, from the words of
    `lstart`. Linux's ps adds the start ticks to btime, so a step of the wall clock (a paused VM, NTP) moves the lstart
    of every live process; fix gives the one by this boot's first btime (`bootinfo.first_btime`). btime is read before
    and after: when it changed, `run()` once more. No step, nothing readable, or macOS: the words as they are."""
    shift = 0
    if _linux():
        from . import bootinfo
        now, got = bootinfo.btime(), run()
        if bootinfo.btime() != now:
            now, got = bootinfo.btime(), run()
        shift = bootinfo.clock_shift(now) if now else 0
    else:
        got = run()

    def fix(words):
        text = " ".join(words)
        try:
            t = time.mktime(time.strptime(text, "%a %b %d %H:%M:%S %Y")) + shift if shift else None
            return " ".join(time.asctime(time.localtime(t)).split()) if shift else text
        except (ValueError, OverflowError):
            return text
    return got, fix


def _ps(cmd, until=None):
    """-> {pid: (ppid, pgid, start, command text)} of `cmd`'s output, None when ps fails. `PS_CMD` on
    Linux, whose ps has no -E: `procenv.rows`."""
    if cmd == PS_CMD and _linux():
        from . import procenv
        return procenv.rows(until)
    try:
        r, fix = steady(lambda: subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                               errors="replace", timeout=ps_timeout(until), env=dict(PS_ENV)))
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    rows = {}
    for ln in r.stdout.splitlines():
        f = ln.split(None, 8)                    # pid ppid pgid + lstart's 5 words + command (and environment)
        if len(f) >= 8 and all(x.isdigit() for x in f[:3]):
            rows[int(f[0])] = (int(f[1]), int(f[2]), fix(f[3:8]), f[8] if len(f) > 8 else "")
    from . import procenv
    return procenv.named(rows, 3)


def ancestry(pid=None, table=None):
    """-> [[pid, start], ...] from `pid` (this process) up to launchd, None when ps fails or a link is missing: who
    made a pane dir in the user's own home (`termsess.pane_dir` owner.json; tests/term_guard.py, L1)."""
    t = _ps(PS_NOENV) if table is None else table
    pid, out = os.getpid() if pid is None else pid, []
    while t and pid in t and len(out) < 256:
        out.append([pid, t[pid][2]])
        if pid <= 1 or t[pid][0] < 1:
            return out
        pid = t[pid][0]
    return None


SERVERS = {"term": "ccbridge.term_server", "board": "ccbridge.graphserver"}      # `boardsock` name -> what runs; a pane's maker


def owner(home):
    """owner.json of a pane dir made in the user's own `home`: {"chain": `ancestry()`, "board": [pid, start] of the
    chain's process that `home`/run/term.json or board.json names while it runs `term_server` / `graphserver`, else None}; the
    board is settled now, from one ps, so a board restart before the L1 guard looks does not unsettle it."""
    t, board = _ps(PS_NOENV), None
    chain = ancestry(table=t) if t else None
    for name, module in SERVERS.items():
        try:
            with open(os.path.join(home, "run", name + ".json"), encoding="utf-8") as fh:
                bp = int(json.load(fh)["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        for pid, start in chain or ():
            if pid == bp and pid > 1 and f" -m {module} " in f" {t[pid][3]} ":
                board = [pid, start]
    return {"chain": chain, "board": board}


class Tagless(dict):
    """A `ps_table` whose kill tags could not be read: what only a tag names may be missing from it."""


def env_text(row, base):
    """The environment in a `PS_CMD` row: its text past `base`, the PS_NOENV row of the same process; else ""."""
    return row[3][len(base[3]):] if base and base[2] == row[2] and row[3].startswith(base[3]) else ""


def ps_table(until=None):
    """-> {pid: (ppid, pgid, start, tags, executable)} of every process, or None when ps fails (`until`: `ps_timeout`). tags = the kill tags
    in its ENVIRONMENT only (pol-rev5 F6): `ps -E` prints the arguments and then the environment as one text, so the
    environment is the `-E` text past the plain command line of the same process (same start time), read after it;
    a process whose plain line is missing or does not prefix its `-E` line has no tags (never a tag from argv).
    Linux: `_linux_table`."""
    if _linux():
        return _linux_table(until)
    withenv = _ps(PS_CMD, until)
    plain = _ps(PS_NOENV, until)
    tagless = withenv is None or plain is None
    if withenv is None:
        withenv, plain = plain, {}
    if not withenv:
        return None
    table = {}
    for pid, (ppid, pgid, start, text) in withenv.items():
        base = (plain or {}).get(pid)
        env = env_text(withenv[pid], base)
        exe = (base[3] if base else text).split(None, 1)
        table[pid] = (ppid, pgid, start, _tags(env), exe[0][-80:] if exe else "")   # the executable only: no env
    return (Tagless(table) if tagless else table) or None


def _var_tags(env):
    """The kill tags in an environment given as its NAME=value entries (bytes)."""
    name = TAG_VAR.encode() + b"="
    return frozenset(t for x in env if x.startswith(name) for t in _tags(x.decode("ascii", "replace")))


def _linux_table(until=None):
    """`ps_table` on Linux, by `procenv.listed`; `Tagless` when it could not look at one environment or more."""
    from . import procenv
    first, envs = procenv.listed(until)
    table = {pid: (ppid, pgid, start, _var_tags((envs or {}).get(pid) or ()), (text.split(None, 1) or [""])[0][-80:])
             for pid, (ppid, pgid, start, text) in (first or {}).items()}
    return (Tagless(table) if envs is None or None in envs.values() else table) or None


def env_tags(pid):
    """The kill tags in the environment of one process, as `ps -E` would show them, without a `ps` (macOS: sysctl
    KERN_PROCARGS2, what `ps` itself asks; Linux: /proc/<pid>/environ); none when it is gone, not ours, or hides its environment."""
    if _linux():
        from . import procenv
        return _var_tags(procenv.environ(pid) or ())
    import ctypes
    size, most = ctypes.c_size_t(ctypes.sizeof(ctypes.c_int)), ctypes.c_int(0)
    try:
        sysctl = ctypes.CDLL(None).sysctl
    except (OSError, AttributeError):
        return frozenset()
    none = ctypes.c_size_t(0)
    if sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(most), ctypes.byref(size), None, none) or most.value <= 4:
        return frozenset()                                                  # CTL_KERN, KERN_ARGMAX: the most it can be
    buf, size = ctypes.create_string_buffer(most.value), ctypes.c_size_t(most.value)
    if sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buf, ctypes.byref(size), None, none) or size.value <= 4:
        return frozenset()
    raw = ctypes.string_at(buf, size.value)                                 # argc, executable, padding, argv, environment
    rest = raw[4:].partition(b"\0")[2].lstrip(b"\0").split(b"\0")[int.from_bytes(raw[:4], sys.byteorder):]
    return _var_tags(rest)


def wait_through(p, limit=60.0):
    """Wait for the short-lived child `p` to its end even when an interrupt (Ctrl-C, a signal handler that raises)
    arrives meanwhile; killed after `limit` seconds. -> the first such exception, for the caller to raise, or None."""
    cut, end = None, time.monotonic() + limit
    while p.returncode is None:
        try:
            p.wait(timeout=max(0.1, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            p.kill()
        except BaseException as e:  # noqa: BLE001 - handed back, not swallowed
            cut = cut or e
    return cut


def _start(row):
    return row[2] if len(row) > 2 else None      # a row without a start time can never be identity-checked


def _tagged(row, tag):
    return bool(tag) and len(row) > 3 and tag in row[3]


def members(table, root, tag):
    """The pids of `table` in root's tree: root's descendants by ppid (root None: none), the processes tagged `tag`
    and their descendants. Never root itself, pid 0 / 1, nor this process."""
    kids = {}
    for pid, row in table.items():
        kids.setdefault(row[0], []).append(pid)
    tagged = [pid for pid, row in table.items() if _tagged(row, tag)]
    found, todo = set(tagged), ([root] if root is not None else []) + tagged
    while todo:
        for c in kids.get(todo.pop(), ()):
            if c not in found:
                found.add(c)
                todo.append(c)
    return found - {root, 0, 1, os.getpid()}


def signal_pid(pid, sig, group=False):
    try:
        (os.killpg if group else os.kill)(pid, sig)
    except OSError:                  # gone meanwhile, or not ours
        pass


def freeze(root, tag, snapshot, rounds=20, find=None):
    """SIGSTOP root's group (root not None) and every member, in rounds of fresh snapshots until one finds nothing
    new (or the bound). -> ({pid: start when seen as a member and stopped}, the last snapshot, taken after every
    stop; None when ps failed). `find(table)`: the members instead of `members(table, root, tag)`."""
    if root is None and not tag and find is None:
        return {}, None
    if root is not None:
        signal_pid(root, signal.SIGSTOP, group=True)
    find = find or (lambda t: members(t, root, tag))
    stopped, table = {}, None
    for i in range(rounds + 1):
        table = snapshot()
        if table is None:
            return stopped, None
        new = {pid: _start(table[pid]) for pid in find(table) if pid in table
               if pid not in stopped or stopped[pid] != _start(table[pid])}
        if not new or i == rounds:   # the last round only checks (its snapshot follows every stop)
            return stopped, table
        for pid, st in new.items():
            signal_pid(pid, signal.SIGSTOP)
            stopped[pid] = st


def kill_found(find, snapshot=ps_table):
    """Freeze and kill the processes `find(table)` names (identity-checked like kill_tree, groups a killed member
    leads included). -> [(pid, start, executable)] killed."""
    stopped, final = freeze(None, None, snapshot, find=find)
    kill = {pid for pid, st in stopped.items()
            if st is not None and final and pid in final and _start(final[pid]) == st}
    for pid in set(stopped) - kill:
        if final is None or pid in final:
            signal_pid(pid, signal.SIGCONT)
    final = final or {}
    for pg in {final[pid][1] for pid in kill} & kill:
        signal_pid(pg, signal.SIGKILL, group=True)
    for pid in kill:
        signal_pid(pid, signal.SIGKILL)
    return sorted((pid, final[pid][2], final[pid][4] if len(final[pid]) > 4 else "") for pid in kill)


def wait_for(pred, deadline):
    """True once `pred()` holds, False when it does not by `deadline` (time.time())."""
    while not pred():
        if time.time() >= deadline:
            return False
        time.sleep(0.05)
    return True


def kill_rooted(roots, tag=None, snapshot=ps_table):
    """`kill_found` of processes that are not children of this one: each of `roots` [(pid, start)] that is still that
    process, with its descendants, and every process tagged `tag` with theirs."""
    def find(table):
        found = members(table, None, tag)
        for pid, start in roots:
            if start and pid in table and _start(table[pid]) == start:
                found |= members(table, pid, None) | {pid}
        return found
    return kill_found(find, snapshot)


def _thread_id(pid):
    """Linux: is `pid` the number of a thread, not of a process (`Tgid:` in /proc/<pid>/status is another number, the
    rule of psutil's `pid_exists`)? False when it is a process, on another system, and when /proc cannot tell."""
    if not _linux():
        return False
    try:
        with open(f"{PROC}/{pid}/status", "rb") as fh:
            for ln in fh:
                if ln.startswith(b"Tgid:"):
                    return int(ln[5:]) != pid
    except (OSError, ValueError):
        pass
    return False


def pid_space():
    """"@<number>" of this process's pid namespace where it is not the machine's own (a suite or box with --unshare-pid): there a
    pid of another one names nothing, or somebody else. "" in the machine's own, and where there are none."""
    try:
        ns = os.readlink("/proc/self/ns/pid")
    except OSError:
        return ""
    return "" if ns == "pid:[4026531836]" else "@" + ns[5:-1]       # Linux's PROC_PID_INIT_INO


def probe(pid):
    """`os.kill(pid, 0)` (same exceptions; each caller keeps its own rule for them) that asks for a PROCESS: Linux's
    kill() also answers for a thread's number, which `ps -p` never lists. That one raises ProcessLookupError."""
    try:
        os.kill(pid, 0)
    except PermissionError:
        if not _thread_id(pid):
            raise
    else:
        if not _thread_id(pid):
            return
    raise ProcessLookupError(errno.ESRCH, "a thread's number, not a process's")


def _exists(pid):
    try:
        probe(pid)
    except (ProcessLookupError, PermissionError, OverflowError):  # PermissionError: another user's, not ours
        return False
    return True


def _is(info, start, tail):
    """Is `info` (start, command) the process started at `start` (None: unrecorded) whose command ends `tail`?"""
    return info[1].endswith(tail) and (not start or info[0] == start)     # a zombie's command is not it either


def _ending(pid):
    """Linux: is `pid` on its way out, without a command line but no zombie yet? For about 1 ms it still holds its files and sockets."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as st, open(f"/proc/{pid}/cmdline", "rb") as cmd:
            return st.read().rpartition(b")")[2].split()[0] not in (b"Z", b"X") and not cmd.read()
    except (OSError, IndexError):
        return False


def lives(host, tail, info_of):
    """Does `host` (pid, recorded start or None; None: no host) still run? `info_of(pid)` -> (start, command) or None.
    False: no host, pid gone, or another process now. None: `ps` cannot tell, or it is just ending (not gone, and nothing to signal)."""
    if not host or not _exists(host[0]):
        return False
    info = info_of(host[0])
    if info is not None:
        return _is(info, host[1], tail) or (None if _ending(host[0]) and host[1] in (None, info[0]) else False)
    return None if _exists(host[0]) else False


def kill_host(host, tail, info_of, child, tag, until=None):
    """SIGKILL the tree of `host` (and its `child` (pid, start), and what carries `tag`), only when one look says it is
    positively still that process; its start is checked again on the frozen processes (`kill_rooted`)."""
    info = info_of(host[0])
    if info is not None and _is(info, host[1], tail):
        kill_rooted([(host[0], info[0]), child], tag, lambda: ps_table(until))


def kill_orphans(child, start, tag, until=None):
    """Kill what a dead parent left: `child` (when its start time is still `start`) with its descendants, and every
    process tagged `tag` with theirs. -> False when `ps` failed (or the tags could not be read, with one to look for),
    so they were not (all) looked for."""
    looked = []

    def snapshot():
        looked.append(ps_table(until))
        return looked[-1]

    def find(table):
        root = child if isinstance(child, int) and start and child in table and _start(table[child]) == start else None
        return members(table, root, tag) | ({root} if root else set())
    if not (tag or start):
        return True
    kill_found(find, snapshot)
    last = looked[-1] if looked else None          # the last look follows every stop: it decides
    return last is not None and not (tag and isinstance(last, Tagless))


def kill_tree(p, tag=None, snapshot=ps_table):
    """Kill `p` (a Popen in its own session), its process group and every member of its tree (module docstring).
    Never reaps `p` (the caller does), never signals it once reaped."""
    root = p.pid if p.returncode is None else None   # reading returncode does not reap
    stopped, final = freeze(root, tag, snapshot)
    kill = {pid for pid, st in stopped.items()
            if st is not None and final and pid in final and _start(final[pid]) == st}
    for pid in set(stopped) - kill:  # dropped (or ps failed: unverifiable): never leave it stopped, never kill it
        if final is None or pid in final:
            signal_pid(pid, signal.SIGCONT)
    final = final or {}
    # a group a killed member leads (the leader is stopped, so its group id cannot be reused), then each member
    for pg in {final[pid][1] for pid in kill} & kill:
        signal_pid(pg, signal.SIGKILL, group=True)
    for pid in kill:
        signal_pid(pid, signal.SIGKILL)
    if root is None:
        return
    try:
        os.killpg(root, signal.SIGKILL)
    except OSError:                  # the group is already gone (or not ours): at least the helper itself
        try:
            p.kill()
        except OSError:
            pass
