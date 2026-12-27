# -*- coding: utf-8 -*-
"""Is the caller of the door a worker? The core's own look, by the pid the kernel names (docs/design/STORE.md 3.2, "Is it a worker?").

The caller's `refuse_inside_worker` looks at its own environment first; the core sees no environment of another account and believes nothing the
caller says. It reads the caller's line of parents, and who leads their groups and its session, from `/proc`: what `ps` prints, for those
processes alone (a `ps` of the whole machine takes longer than the call it guards). Refused:
- a job's runner or a REQ background run's wrapper above it, or leading its session or a group (`orch_base._linked`);
- a `claude` above it, unless one of that person's pane hosts is above it too, by pid and start time (`store_door_panes`);
- a process that ended, changed or cannot be read while it was looked at.
This finds mistakes and a worker that got out by accident; the wall is the box, which has no door."""
import os

from . import orch_base, proctree

DEEP = 200              # parents looked at; more: refused


class Refused(Exception):
    """The caller is a worker's, or it cannot be told."""


def _process(pid):
    """(ppid, pgid, session, start in ticks, command line) from the kernel; Refused when it cannot be read whole."""
    try:
        with open(f"{proctree.PROC}/{pid}/stat", "rb") as fh:
            f = fh.read().rpartition(b")")[2].split()
        with open(f"{proctree.PROC}/{pid}/cmdline", "rb") as fh:
            line = fh.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        return int(f[1]), int(f[2]), int(f[3]), int(f[19]), line
    except (OSError, ValueError, IndexError):
        raise Refused(f"process {pid} on the caller's line of parents cannot be looked up") from None


def started(pid):
    """When `pid` began, in the kernel's ticks since the boot; None: there is no such process."""
    try:
        return _process(pid)[3]
    except Refused:
        return None


def _look(pid):
    """-> (the line of parents from `pid` on, its session, {pid: (ppid, pgid, start, command line)}); each one is read twice, so a number that
    went to another process meanwhile is seen."""
    seen, chain, p = {}, [], pid
    while p > 1 and p not in orch_base.OUTSIDE:
        if p in seen or len(chain) >= DEEP:
            raise Refused("the caller's line of parents has no end")
        seen[p] = _process(p)
        chain.append(p)
        p = seen[p][0]
    for p in chain:
        if _process(p)[3] != seen[p][3]:
            raise Refused(f"process {p} on the caller's line of parents changed while it was looked at")
    table, session = dict(seen), seen[pid][2] if pid in seen else 0
    for lead in {session, *(seen[p][1] for p in chain)}:
        for _ in range(2):                          # the leader and its parent: `linked` looks at both
            if lead <= 1:
                break
            if lead not in table:
                try:
                    table[lead] = _process(lead)
                except Refused:                     # a leader that has ended leaves its group behind: nothing to look at
                    break
            lead = table[lead][0]
    return chain, session, {p: (r[0], r[1], r[3], r[4]) for p, r in table.items()}


def linked(table, chain, session, is_top):
    """`orch_base._linked` for the process that `chain` starts with, from the table alone."""
    def top(p):
        return p in table and is_top(table[p][3])
    leaders = {table[p][1] for p in chain} | {session}
    return any(top(p) for p in chain) or any(top(x) or x in table and top(table[x][0]) for x in leaders if x > 1 and x not in orch_base.OUTSIDE)


def is_claude(command):
    """Claude Code's command line: the program itself, or node with its file."""
    return any(os.path.basename(w) == "claude" or "/@anthropic-ai/claude-code/" in w for w in command.split()[:3])


def pane_hosts(person, ask=False):
    """{pid: start in ticks} of the live pane hosts of `person`, as that person's terminal server told and the core looked up. `ask`: asked for now."""
    from . import store_door_panes
    return store_door_panes.anew(person) if ask else store_door_panes.known(person)


def _above(pid):
    """-> (the line of parents of `pid`, what `_look` read of them). Refused when a job or a background run is above it."""
    if not isinstance(pid, int) or pid <= 1:
        raise Refused("the kernel names no process of the caller")
    chain, session, table = _look(pid)
    if linked(table, chain, session, orch_base._is_runner):
        raise Refused("it descends from a ccbridge job's runner, so it is a worker's")
    if linked(table, chain, session, orch_base._is_reqbg):
        raise Refused("it runs under a REQ background run, so a Eureka's script chose it")
    return chain, table


def apart(pid):
    """Refused when a job, a background run or any Claude Code session is above `pid`: for a pane's host and for who names the hosts."""
    chain, table = _above(pid)
    if any(is_claude(table[p][3]) for p in chain):
        raise Refused("it runs under a Claude Code session")


def check(pid, person):
    """Refused, with the reason, when the caller is a worker's or it cannot be told."""
    chain, table = _above(pid)
    if any(is_claude(table[p][3]) for p in chain):
        def below(hosts):
            return any(hosts.get(p) == table[p][2] for p in chain)
        if not below(pane_hosts(person)) and not below(pane_hosts(person, ask=True)):       # perhaps the pane began just now
            raise Refused("it runs under a Claude Code session that is in none of your panes")
