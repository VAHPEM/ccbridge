# -*- coding: utf-8 -*-
"""The two ends of the lab's socket (`labside.py`), run as a plain script (`-I -S`, standard library, no import of ccbridge):

    lab_relay.py PATH               in the worker's box, as its MCP server: stdin and stdout <-> the socket at PATH
    lab_relay.py --serve FD CMD...  in the lab box: for each connection on the listening socket FD one CMD (`mast serve`, labhand) with the
                                    connection as its stdin and stdout; one at a time, the next waits. First says `ready` on stdout.
    lab_relay.py --serve FD:MOST CMD...  the same (the real screen's side, `realscreen.py`), and a request (a line) of more than MOST bytes
                                    ends its session."""
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading

GRACE_S = 10.0          # what a server gets to end by itself once its client is gone


def address(path):
    """(an address for `path`, the fd it lives by): a socket's name holds 107 bytes, a folder's own number is short."""
    fd = os.open(os.path.dirname(path), os.O_PATH | os.O_DIRECTORY)
    return f"/proc/self/fd/{fd}/{os.path.basename(path)}", fd


def _pump(read, write, end):
    try:
        while True:
            data = read(65536)
            if not data:
                break
            write(data)
    except OSError:
        pass
    end()


def relay(path):
    s = socket.socket(socket.AF_UNIX)
    try:
        name, fd = address(path)
        try:
            s.connect(name)
        finally:
            os.close(fd)
    except OSError as e:
        print(f"ccbridge lab: no lab side at its socket: {e}", file=sys.stderr)
        return 1

    def half():
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def out(data):
        while data:
            data = data[os.write(1, data):]
    threading.Thread(target=_pump, args=(lambda n: os.read(0, n), s.sendall, half), daemon=True).start()
    _pump(s.recv, out, lambda: None)
    os._exit(0)             # the lab side ended: Claude Code sees its server end (the thread above may still wait for stdin)


def serve(fd, cmd, most=0):
    if shutil.which(cmd[0]) is None:
        print(f"{cmd[0]}: no such program in the lab box", flush=True)
        return 126
    door = socket.socket(fileno=fd)
    print("ready", flush=True)
    while True:
        c, _ = door.accept()
        with c:
            _one(c, cmd, most)


def _feed(c, into, most, over):
    """What the client says, to the server's stdin `into`, up to a line of more than `most` bytes. It never waits in the write: who else
    has that pipe may keep it full, and the session is `over`."""
    line, room = 0, select.poll()
    try:
        os.set_blocking(into.fileno(), False)
        room.register(into, select.POLLOUT)
        while data := c.recv(65536):
            first, *more = data.split(b"\n")
            if max([line + len(first), *map(len, more)]) > most:
                print(f"ccbridge: a request of more than {most} bytes: the session ends", file=sys.stderr, flush=True)
                break
            line = len(more[-1]) if more else line + len(first)
            while data:
                if over.is_set():
                    return
                if room.poll(200):
                    data = data[into.write(data) or 0:]
    except OSError:
        pass
    finally:                    # however it ends: the server sees its end, never a session that hangs
        into.close()


def _one(c, cmd, most=0):
    """One session: it ends when the server does, or GRACE_S after the client went or the server's input was ended (`_feed`: a request too
    long), whether the server heeds that or not. Then its process group is killed; a child that left the group does not hold up the next
    session."""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE if most else c, stdout=c, bufsize=0, start_new_session=True)
    except OSError as e:
        print(f"ccbridge lab: {cmd[0]}: {e}", file=sys.stderr, flush=True)
        return
    over = threading.Event()
    feeder = threading.Thread(target=_feed, args=(c, p.stdin, most, over), daemon=True) if most else None
    if feeder:
        feeder.start()
    gone = select.poll()
    gone.register(c, select.POLLRDHUP)
    left = GRACE_S
    while p.poll() is None and left > 0:
        if (feeder and not feeder.is_alive()) or gone.poll(200):
            try:
                p.wait(0.2)
            except subprocess.TimeoutExpired:
                left -= 0.2
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()
    over.set()
    if feeder:                  # before the socket's number is another one's
        try:
            c.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        feeder.join(GRACE_S)


def _door(word):
    """(FD, MOST) of `FD` or `FD:MOST`."""
    fd, _, most = word.partition(":")
    return int(fd), int(most or 0)


if __name__ == "__main__":
    if sys.argv[1] == "--serve":
        door_fd, longest = _door(sys.argv[2])
        sys.exit(serve(door_fd, sys.argv[3:], longest))
    sys.exit(relay(sys.argv[1]))
