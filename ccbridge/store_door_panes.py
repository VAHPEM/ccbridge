# -*- coding: utf-8 -*-
"""Which pane hosts a person has, told to the core through the door (docs/design/STORE.md 3.2, "The panes at the door"). A caller below a `claude` process
passes only below one of them (`store_door_worker.check`).

The person's terminal server (`term_server`) tells it, on one line that it holds open (`start_loop`): at each connect, at each change of a pane's
`state.json` (looked at every `EVERY` s), and whenever the core asks. The core asks when a caller stands below a `claude` and no known host: a pane's program
waits until `state.json` names its host (`ptyhost`), so a pane's very first command is found. After a restart of the core the terminal server
connects again by itself, and a caller waits up to `WAIT` s for that instead of being refused at once.

What the core believes: the line's other end is the process that listens at that person's terminal socket, and nothing of a job or a Claude Code session is
above it; each host runs as the caller's own account, is a `ccbridge.ptyhost` of the folder named, began when the list says, and has no job and no
Claude Code session above it either. All that is read from the kernel; the list is kept in memory, by pid and start in ticks. That keeps order, it is no
wall: a program of the same account that takes the terminal server's place on purpose could tell a list. The wall is the box, which has no door."""
import contextlib
import json
import select
import socket
import sys
import threading
import time

from . import proctree, store_door_worker, watch_round
from .store_door_wire import _HEAD, PART, Bad, Cut, receive, send

EVERY = 1.0             # s between looks at the panes, and before the next try to connect
WAIT = 3.0              # s that a caller waits for a list that names its pane
MOST, BYTES = 512, 1 << 20      # hosts in a list; bytes of it
_cond = threading.Condition()
_lines, _hosts = {}, {}         # person -> the line that tells; -> {pid: start in ticks}


# --- the core ----------------------------------------------------------------------------------------------------------
def known(person):
    """{pid: start in ticks} of the pane hosts of `person` that the core has looked up."""
    with _cond:
        return dict(_hosts.get(person, {}))


def anew(person):
    """The same, after the terminal server of `person` was asked now. One that is not there has `WAIT` s to come."""
    end, line, n = time.monotonic() + WAIT, None, 0
    with _cond:
        while (left := end - time.monotonic()) > 0:
            if _lines.get(person) is not line:
                line = _lines.get(person)
                n = line.ask() if line else 0
            if line and line.got >= n:
                break
            _cond.wait(left)
        return dict(_hosts.get(person, {}))


def forget():
    """A door that opens or closes knows no pane; a line that is left ends, so that the terminal server connects to the next door."""
    with _cond:
        for line in _lines.values():
            line.cut()
        _lines.clear()
        _hosts.clear()


def _uid(pid):
    """The account that `pid` runs as (the real one), from the kernel; None: it cannot be told."""
    with contextlib.suppress(OSError, ValueError, IndexError), open(f"{proctree.PROC}/{pid}/status", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("Uid:"):
                return int(line.split()[1])
    return None


def _looked_up(row, uid):
    """(pid, start in ticks) of one host of a list, or None: it is none."""
    if not isinstance(row, list) or len(row) != 3:
        return None
    pid, start, folder = row
    if type(pid) is not int or pid <= 1 or not isinstance(start, str) or not isinstance(folder, str) or not folder.startswith("/"):
        return None
    try:
        ticks, command = store_door_worker._process(pid)[3:]
        if _uid(pid) != uid or not command.endswith(f" -m ccbridge.ptyhost {folder}") or watch_round.same(pid, start, time.time()) is not True:
            return None
        store_door_worker.apart(pid)
    except store_door_worker.Refused:
        return None
    return (pid, ticks) if store_door_worker.started(pid) == ticks else None


def greeted(sock, pid, uid, person, places):
    """The line of a caller that wants to tell the panes of `person`; refused unless it is that person's terminal server."""
    from . import boardpeople, boardsock, store
    store_door_worker.apart(pid)
    with places(person):                            # it may ask the store whose home this is
        at, there = boardpeople.terminal(person), None
    if at is not None:
        with contextlib.suppress(OSError, boardsock.NotOwn), boardsock._open(1.0, at) as s:
            there = boardsock.peer(s)[0]            # who listens there, as the kernel noted it
    if there != pid:
        raise store.StoreError(f"refused: only {person}'s terminal server says which panes {person} has")
    return _Line(sock, uid, person)


class _Line:
    """The line of one terminal server, at the core. Nothing can be called on it."""

    def __init__(self, sock, uid, person):
        self.sock, self.uid, self.person = sock, uid, person
        self.n = self.got = 0                       # how often it was asked; the last question it answered

    def ask(self):
        """Ask for the list; `_cond` is held. Never waits, and leaves the socket's time limit to the thread that reads."""
        self.n += 1
        raw = json.dumps({"ask": self.n}).encode("ascii")
        with contextlib.suppress(OSError):
            self.sock.send(_HEAD.pack(len(raw)) + raw, socket.MSG_DONTWAIT)
        return self.n

    def cut(self):
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)

    def serve(self):
        with _cond:
            old, _lines[self.person] = _lines.get(self.person), self
            _cond.notify_all()
        if old:                                     # of a terminal server that is gone: only one listens at the socket
            old.cut()
        try:
            while self.let_in():
                if select.select([self.sock], [], [], EVERY)[0]:
                    self.told(receive(self.sock, None, BYTES))
        finally:
            with _cond:                             # its hosts stay: each is a process that was looked up, and a dead one matches nobody
                if _lines.get(self.person) is self:
                    del _lines[self.person]

    def let_in(self):
        """The administrator may pause this person while the line is open: then it ends, and the next try to connect says why."""
        from . import orch_ident, store_paused
        return self.person == orch_ident.FIRST or self.person not in store_paused.now()

    def told(self, m):
        rows, n = m.get("hosts"), m.get("n", 0)
        if not isinstance(rows, list) or len(rows) > MOST or type(n) is not int or not 0 <= n <= self.n:
            raise Bad("that is no list of panes")
        new = dict(h for h in (_looked_up(r, self.uid) for r in rows) if h)
        with _cond:
            if _lines.get(self.person) is self:
                _hosts[self.person], self.got = new, max(n, self.got)
                _cond.notify_all()


# --- the terminal server ------------------------------------------------------------------------------------------------
_out = {"why": None}            # the core's sentence while this home's person is paused (`store_paused`): no terminal starts (`termsess.start`)


def shut_out():
    """Why no terminal of this home starts now: the administrator paused its person. None: it may."""
    return _out["why"]


def end_terminals():
    """End every terminal of this home, shells too. A job is none and goes on. -> what could not be ended; tried again while the pause stands."""
    from . import termsess
    left = []
    for d in sorted(termsess.term_dir().iterdir()):
        st = termsess.read_state(d)
        if not st or termsess._lives(termsess._host(st), d) is False:
            continue
        try:
            doc = json.loads((d / "started.json").read_text(encoding="utf-8"))
            if termsess.pane_path(doc["key"], doc["pane"]) != d:
                raise ValueError("its record names another folder")
            termsess.stop(doc["key"], doc["pane"])
        except (OSError, ValueError, KeyError, TypeError, termsess.TermError) as e:
            left.append(f"{d.name}: {type(e).__name__}")
    return left


def _here():
    """[[pid, start, folder]] of the hosts that this home's panes name as running. Files alone, no `ps`: the core looks each one up."""
    from . import config, termsess
    out = []
    for p in (config.home() / "term").glob("*/state.json"):
        st = termsess.read_state(p.parent)
        host = termsess._host(st)
        if st.get("state") == "running" and host and isinstance(host[1], str):
            out.append([*host, str(p.parent)])
    return sorted(out)[:MOST]


def _tell(done):
    """One line, until it is cut, `done` is set or the door is switched off."""
    from . import store, store_door_client, store_door_switch
    with store_door_client._connect(0.0) as s:
        send(s, {"door": store_door_client.PROTOCOL, "schema": store.LATEST, "panes": 1})
        m = receive(s, PART)
        if "error" in m:
            raise store_door_client.raised(m["error"])
        said, _out["why"] = None, None
        while not done.is_set() and store_door_switch.away():
            rows = _here()
            if rows != said:
                send(s, {"hosts": rows})
                said = rows
            if select.select([s], [], [], EVERY)[0]:
                n = receive(s, PART).get("ask")
                said = _here()
                send(s, {"hosts": said, "n": n})


def start_loop():
    """The terminal server's thread. With config `door` off it looks at the config and does nothing. -> an Event: set it to end the thread."""
    from . import store, store_door_switch
    done, said = threading.Event(), []

    def loop():
        while not done.is_set():
            try:
                if store_door_switch.away():
                    _tell(done)
                else:
                    _out["why"] = None
            except store.Paused as e:
                _out["why"], left = str(e), []
                try:
                    left = end_terminals()
                except Exception as x:  # noqa: BLE001 - tried again
                    left = [type(x).__name__]
                now = [str(e), *left]
                if said != now:
                    said[:] = now
                    sys.stderr.write(f"{e}: its terminals were ended{'; not yet: ' + ', '.join(left) if left else ''}\n")
            except (Cut, Bad, store.Down):          # the core restarts, or is not there yet: again
                pass
            except (Exception, SystemExit) as e:  # noqa: BLE001 - a refusal, a broken config: said once, tried again
                if said != [str(e)]:
                    said[:] = [str(e)]
                    sys.stderr.write(f"the panes are not known at the store's door: {type(e).__name__}: {e}\n")
            done.wait(EVERY)
    threading.Thread(target=loop, name="door panes", daemon=True).start()
    return done
