# -*- coding: utf-8 -*-
"""Killing a child process and everything it started (`ledgerio._kill_group`: the ledger helper, a verify pre-check).

Who counts as a member of the tree:
- every descendant of the root still linked by ppid, also one in a session / process group of its own (beacon's
  verify child runs with start_new_session);
- every process of this user whose environment carries the root's kill tag (`TAG_VAR=<hex>`, set in the root's
  environment, inherited by its descendants), and their descendants: this reaches a descendant re-parented to pid 1
  before the kill (a double fork, `nohup ... &` from a shell that exits). macOS shows the environment (`ps -E`) only
  of non-platform binaries: a re-parented `/bin/sh` or `/bin/sleep` has no visible tag, nor has a process that
  cleared its environment; such a process, once re-parented, is not found (the residual).

Identity is (pid, start time `ps lstart`). Nothing is killed before the kill set is decided: the tree is frozen by
SIGSTOP in rounds of fresh `ps` snapshots (a stopped process can neither fork nor exit, so its pid stays its own),
then one snapshot taken after every stop decides: a stopped pid whose start time is still the one it had when it was
seen as a member is killed; any other stopped pid (gone, reused, or of unknown start time) is resumed with SIGCONT
and never killed. A root that is already reaped (`returncode` set) is never signalled, nor walked from: its pid may
belong to someone else now; tagged processes are still killed. Standard library only."""
import os
import re
import secrets
import signal
import subprocess
import sys
import time

TAG_VAR = "CCBRIDGE_KILL_TAG"
_TAG_RE = re.compile(r"(?:^|\s)" + TAG_VAR + r"=([0-9a-f,]+)(?=\s|$)")
PS_CMD = ["ps", "-A", "-E", "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="]
PS_NOENV = ["ps", "-A", "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="]   # a ps without -E: no tags


def new_tag():
    return secrets.token_hex(16)


def tagged_env(env, tag):
    """`env` with `tag` added to its kill tags (a tag it inherited is kept: an outer kill still finds the child)."""
    old = env.get(TAG_VAR, "")
    return dict(env, **{TAG_VAR: f"{old},{tag}" if _TAG_RE.fullmatch(f"{TAG_VAR}={old}") else tag})


def _tags(text):
    return frozenset(t for m in _TAG_RE.findall(text) for t in m.split(",") if len(t) == 32)


def _ps(cmd):
    """-> {pid: (ppid, pgid, start, command text)} of `cmd`'s output, None when ps fails."""
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                           timeout=10, env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    rows = {}
    for ln in r.stdout.splitlines():
        f = ln.split(None, 8)                    # pid ppid pgid + lstart's 5 words + command (and environment)
        if len(f) >= 8 and all(x.isdigit() for x in f[:3]):
            rows[int(f[0])] = (int(f[1]), int(f[2]), " ".join(f[3:8]), f[8] if len(f) > 8 else "")
    return rows


def ps_table():
    """-> {pid: (ppid, pgid, start, tags, executable)} of every process, or None when ps fails. tags = the kill tags
    in its ENVIRONMENT only (pol-rev5 F6): `ps -E` prints the arguments and then the environment as one text, so the
    environment is the `-E` text past the plain command line of the same process (same start time), read after it;
    a process whose plain line is missing or does not prefix its `-E` line has no tags (never a tag from argv)."""
    withenv = _ps(PS_CMD)
    plain = _ps(PS_NOENV)
    if withenv is None:
        withenv, plain = plain, {}
    if not withenv:
        return None
    table = {}
    for pid, (ppid, pgid, start, text) in withenv.items():
        base = (plain or {}).get(pid)
        env = text[len(base[3]):] if base and base[2] == start and text.startswith(base[3]) else ""
        exe = (base[3] if base else text).split(None, 1)
        table[pid] = (ppid, pgid, start, _tags(env), exe[0][-80:] if exe else "")   # the executable only: no env
    return table or None


def env_tags(pid):
    """The kill tags in the environment of one process, as `ps -E` would show them, without a `ps` (macOS: sysctl
    KERN_PROCARGS2, what `ps` itself asks); none when it is gone, not ours, or hides its environment."""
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
    return frozenset(t for x in rest if x.startswith(TAG_VAR.encode() + b"=") for t in _tags(x.decode("ascii", "replace")))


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
