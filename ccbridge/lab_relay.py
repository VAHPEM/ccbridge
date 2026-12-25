# -*- coding: utf-8 -*-
"""The two ends of the lab's socket (`labside.py`), run as a plain script (`-I -S`, standard library, no import of ccbridge):

    lab_relay.py PATH               in the worker's box, as its MCP server: stdin and stdout <-> the socket at PATH
    lab_relay.py --serve FD CMD...  in the lab box: for each connection on the listening socket FD one CMD (`mast serve`, labhand) with the
                                    connection as its stdin and stdout; one at a time, the next waits. First says `ready` on stdout."""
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


def serve(fd, cmd):
    if shutil.which(cmd[0]) is None:
        print(f"{cmd[0]}: no such program in the lab box", flush=True)
        return 126
    door = socket.socket(fileno=fd)
    print("ready", flush=True)
    while True:
        c, _ = door.accept()
        with c:
            _one(c, cmd)


def _one(c, cmd):
    """One session: it ends when the server does, or GRACE_S after the client went. Then nothing of it is left."""
    try:
        p = subprocess.Popen(cmd, stdin=c, stdout=c, start_new_session=True)
    except OSError as e:
        print(f"ccbridge lab: {cmd[0]}: {e}", file=sys.stderr, flush=True)
        return
    gone = select.poll()
    gone.register(c, select.POLLRDHUP)
    left = GRACE_S
    while p.poll() is None and left > 0:
        if gone.poll(200):
            try:
                p.wait(0.2)
            except subprocess.TimeoutExpired:
                left -= 0.2
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()


if __name__ == "__main__":
    sys.exit(serve(int(sys.argv[2]), sys.argv[3:]) if sys.argv[1] == "--serve" else relay(sys.argv[1]))
