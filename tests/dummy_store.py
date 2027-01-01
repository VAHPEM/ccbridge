# -*- coding: utf-8 -*-
"""A store that is there and does not answer: a Unix socket that speaks just enough of PostgreSQL's protocol, in a process of its own (the test
counts its own open files), and a CCBRIDGE_HOME that leads to it. Modes: `mute` says nothing at all, `login` lets one log in and answers no
question, `refuse` refuses the login."""
import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile

import store_cluster
from ccbridge import store, store_limit


def _msg(kind, body):
    return kind + struct.pack("!I", len(body) + 4) + body


def _serve(path, mode):
    s, keep = socket.socket(socket.AF_UNIX), []
    s.bind(path)
    s.listen(128)
    print("ready", flush=True)
    while True:
        c, _ = s.accept()
        keep.append(c)
        if mode == "mute" or not c.recv(4096):              # nothing: `open_connection`'s look whether anybody is there
            continue
        if mode == "refuse":
            c.sendall(_msg(b"E", b"SFATAL\0C28P01\0Mno such password\0\0"))
            c.close()
            continue
        told = ("client_encoding", "UTF8"), ("standard_conforming_strings", "on"), ("server_version", "18.0"), ("DateStyle", "ISO")
        c.sendall(_msg(b"R", struct.pack("!I", 0)) + b"".join(_msg(b"S", f"{k}\0{v}\0".encode()) for k, v in told) + _msg(b"Z", b"I"))


@contextlib.contextmanager
def home(monkeypatch, mode="mute", limit=0.2):
    """The psycopg2 module, `store_limit`'s callback in place, its limits `limit` s, and this home's store the dummy."""
    store_cluster.client()
    pg = store.client()
    d = tempfile.mkdtemp(prefix="ccb-", dir=store_cluster.BASE)        # short: a socket's path
    proc = None
    try:
        os.mkdir(os.path.join(d, "store"), 0o700)
        with open(os.path.join(d, "store", "server.json"), "w", encoding="utf-8") as fh:
            json.dump({"home": d, "run": d, "db": "x"}, fh)
        for role in ("factory", "factory_read"):
            fd = os.open(os.path.join(d, "store", role + ".pass"), os.O_WRONLY | os.O_CREAT, 0o600)
            os.write(fd, b"x\n")
            os.close(fd)
        proc = subprocess.Popen([sys.executable, __file__, os.path.join(d, ".s.PGSQL.5432"), mode], stdout=subprocess.PIPE,
                                env=dict(os.environ, PYTHONPATH=store_cluster.ROOT + os.pathsep + os.path.dirname(__file__)))
        assert proc.stdout.readline() == b"ready\n"
        monkeypatch.setenv("CCBRIDGE_HOME", d)
        monkeypatch.setattr(store_limit, "LIMIT", limit)
        monkeypatch.setattr(store_limit, "AGAIN", limit)
        monkeypatch.setitem(store_limit._quiet, "until", 0.0)
        monkeypatch.setattr(store, "_away", {})
        store_limit.install(pg)
        yield pg
    finally:
        if proc:
            proc.kill()
            proc.wait()
            proc.stdout.close()
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    _serve(*sys.argv[1:])
