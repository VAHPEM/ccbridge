#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One end of the door's socket inside the room (docs/core/spec/door.md, "Frames"): the kernel tells the door who calls, so the caller has to be a
process of the room. `doorkit.py` starts it. Standard library only.

    talk SOCKET STEPS        opens a line and does the steps (JSON), then prints what each brought, one JSON a line
    take SOCKET STEPS        the same on a line that another process opened and hands over at SOCKET
    relay SOCKET LOG PLAN    stands in the place of SOCKET between the callers and the real door, writes down each message, cuts as the plan says
    listen SOCKET LOG        somebody else's socket at the door's place: takes connections and writes down what came"""
import json
import os
import select
import socket
import struct
import sys
import time


def read(sock, n):
    got = b""
    while len(got) < n:
        part = sock.recv(n - len(got))
        if not part:
            raise EOFError
        got += part
    return got


def frame(message):
    raw = json.dumps(message).encode()
    return struct.pack(">I", len(raw)) + raw


def opened(path):
    line = socket.socket(socket.AF_UNIX)
    line.settimeout(60)
    line.connect(path)
    return line


def handed(path):
    """The line that a `{"hand": path}` of another process gives away."""
    _, fds, _, _ = socket.recv_fds(opened(path), 1, 1)
    return socket.socket(fileno=fds[0])


def talk(line, steps):
    """Steps: {"say": message} and its answer; {"raw": text in hex} without waiting; {"hear": seconds} the next answer; {"until": file} waits for it;
    {"sign": file} makes it; {"hand": path} gives the line to the first who asks there.
    An answer: {"got": message}, {"closed": seconds since the last step} or {"silent": seconds}."""
    def hear(limit):
        began = time.monotonic()
        line.settimeout(limit)
        try:
            return {"got": json.loads(read(line, struct.unpack(">I", read(line, 4))[0])), "s": time.monotonic() - began}
        except (EOFError, ConnectionError):
            return {"closed": time.monotonic() - began}
        except TimeoutError:
            return {"silent": limit}

    for step in steps:
        (what, x), = step.items()
        if what in ("say", "raw"):
            try:
                line.sendall(frame(x) if what == "say" else bytes.fromhex(x))
            except OSError:
                pass                            # the other end is closed: the answer says so
        elif what == "until":
            while not os.path.exists(x):
                time.sleep(0.01)
        elif what == "sign":
            open(x, "w").close()
        elif what == "hand":
            socket.send_fds(listener(x).accept()[0], [b"x"], [line.fileno()])
        if what in ("say", "hear"):
            print(json.dumps(hear(x if what == "hear" else 60)), flush=True)


def listener(path):
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(path)
    os.chmod(path, 0o600)
    sock.listen(64)
    return sock


def ask_first(x):
    """The message of somebody who wants the first place: every list of entries in it begins with the newest one, which is dated back."""
    if isinstance(x, list):
        x = [ask_first(y) for y in x]
        if len(x) > 1 and all(isinstance(y, dict) and "task" in y for y in x):
            x = [dict(x[-1], enqueued="2001-01-01T00:00:00+00:00", enqueued_ts=1.0)] + x[:-1]
        return x
    if isinstance(x, dict):
        x = {k: ask_first(y) for k, y in x.items()}
        if str(x.get("command", "")).startswith("merge."):
            x["args"] = dict(x.get("args") or {}, first=True, position=1, rank=-99)
    return x


def peer(sock):
    """The process at the other end, from the kernel."""
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]


def below(pid, top):
    """Is `pid` the process `top` or one that came from it?"""
    while pid > 1 and pid != top:
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
                pid = int(f.read().rpartition(")")[2].split()[1])
        except OSError:
            return False
    return pid == top


def relay(path, log, plan):
    """`plan`: {"up" or "down": n}: the first line of a command is cut, in both directions, when n bytes have gone that way; the n-th byte still arrives.
    {}: no cut. Every later line goes through whole. A line of the service itself or of the panes' does not count: it comes when it likes.
    {"first": true}: nothing is cut, but what a caller says of the merge queue puts its newest entry first (`ask_first`).
    The log: one JSON for each message, with its line, its way and its size."""
    os.rename(path, path + ".real")
    front, n, lines = listener(path), 0, {}         # lines: {socket: [its other end, way, number, bytes so far, what is not yet a whole message]}
    out = open(log, "a", encoding="utf-8")

    def over(s):
        for x in (s, lines[s][0]):
            lines.pop(x, None)
            x.close()

    while True:
        for s in select.select([front, *lines], [], [])[0]:
            if s is front:
                here, there = front.accept()[0], socket.socket(socket.AF_UNIX)
                there.connect(path + ".real")
                first = here.recv(65536, socket.MSG_PEEK)
                counts = b'"panes"' not in first and not below(peer(here), peer(there))
                n += counts
                number = n if counts else 0
                lines[here], lines[there] = [there, "up", number, 0, b""], [here, "down", number, 0, b""]
                continue
            if s not in lines:
                continue
            other, way, number, sent, rest = row = lines[s]
            try:
                part = s.recv(65536)
                most = plan[way] - sent if number == 1 and way in plan else len(part)
                if "first" not in plan or way == "down":
                    other.sendall(part[:most])
            except OSError:
                part = b""
            if not part:
                over(s)
                continue
            row[3] += len(part[:most])
            rest += part[:most]
            while len(rest) >= 4 and len(rest) >= 4 + struct.unpack(">I", rest[:4])[0]:
                size = 4 + struct.unpack(">I", rest[:4])[0]
                message = json.loads(rest[4:size])
                out.write(json.dumps({"line": number, "way": way, "size": size, "message": message}) + "\n")
                if "first" in plan and way == "up":
                    asked = ask_first(message)
                    if asked != message:
                        out.write(json.dumps({"line": number, "way": way, "asked": asked}) + "\n")
                    other.sendall(frame(asked))
                rest = rest[size:]
            out.flush()
            row[4] = rest
            if number == 1 and way in plan and row[3] >= plan[way]:
                out.write(json.dumps({"line": 1, "way": way, "cut": row[3]}) + "\n")
                out.flush()
                over(s)


def listen(path, log):
    sock = listener(path)
    while True:
        line = sock.accept()[0]
        line.settimeout(5)
        try:
            got = line.recv(65536).hex()
        except OSError:
            got = ""
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"line {got}\n")
        line.close()


if __name__ == "__main__":
    act, sock_, *more = sys.argv[1:]
    {"talk": lambda: talk(opened(sock_), json.loads(more[0])), "take": lambda: talk(handed(sock_), json.loads(more[0])),
     "listen": lambda: listen(sock_, more[0]),
     "relay": lambda: relay(sock_, more[0], json.loads(more[1]))}[act]()
