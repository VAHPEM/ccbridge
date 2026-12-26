# -*- coding: utf-8 -*-
"""A fake Anthropic API for the tests of an API job's relay (`test_api_relay.py`): TLS on 127.0.0.1 with a certificate made for the
real name, a made-up key from a fake `systemd-creds`. Nothing here can reach the real API: the relay takes the test's address only
together with a fake key reader, and that reader only ever gives the made-up key."""
import http.client
import json
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ccbridge import api_relay, api_relay_server, apikey, jobs
from test_api_key_linux import fake_creds

KEY = f"sk-ant-api03-FAKE-relay-test-key-{os.getpid()}-7c1e"       # its own: a search for it finds no other test's
MODEL = "claude-opus-5-6"
USAGE = {"input_tokens": 1000, "output_tokens": 1000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
USD = (1000 * 4 + 1000 * 20) / 1e6          # one answer with USAGE


def event(kind, **d):
    return f"event: {kind}\ndata: {json.dumps(dict(d, type=kind))}\n\n".encode()


def start(**usage):
    return event("message_start", message={"id": "m", "type": "message", "model": MODEL, "content": [],
                                           "usage": dict(USAGE, output_tokens=1, **usage)})


def word(text):
    return event("content_block_delta", index=0, delta={"type": "text_delta", "text": text})


def end(**usage):
    return event("message_delta", delta={"stop_reason": "end_turn"}, usage=dict({"output_tokens": 1000}, **usage)) + event("message_stop")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        self.server.seen.append((self.command, self.path, [(k.lower(), v) for k, v in self.headers.items()], body))
        self.server.answer(self)

    def json(self, obj, code=200, **headers):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def stream(self, *pieces):
        """Each piece as one chunk; a callable is called in its place."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for p in pieces:
            if callable(p):
                p()
            else:
                self.wfile.write(b"%x\r\n%s\r\n" % (len(p), p))
        self.wfile.write(b"0\r\n\r\n")


def plain(h):
    h.json({"id": "m", "type": "message", "model": MODEL, "content": [{"type": "text", "text": "ok"}], "usage": USAGE})


class FakeApi(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, folder, name=api_relay_server.HOST):
        crt, key = os.path.join(str(folder), f"{name}.crt"), os.path.join(str(folder), f"{name}.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt, "-days", "2", "-subj",
                        "/CN=fake", "-addext", f"subjectAltName=DNS:{name}", "-addext", "keyUsage=critical,digitalSignature,keyCertSign"],
                       check=True, capture_output=True)
        super().__init__(("127.0.0.1", 0), Handler)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(crt, key)
        self.names, self.seen, self.answer = [], [], plain
        self.ctx.sni_callback = lambda _s, asked, _c: self.names.append(asked)
        self.at = f"{self.server_address[1]} {crt}"
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def finish_request(self, request, addr):
        with self.ctx.wrap_socket(request, server_side=True) as s:
            super().finish_request(s, addr)

    def handle_error(self, *a):
        pass

    def close(self):
        self.shutdown()
        self.server_close()


def machine(folder, home, api, monkeypatch, key=True):
    """This process's environment as that of a runner whose ccbridge home is `home`, with a stored made-up key."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setenv(apikey.TEST_CREDS, fake_creds(folder))
    monkeypatch.setenv(api_relay.TEST_API, api.at)
    monkeypatch.delenv("CCBRIDGE_TEST_SECURITY", raising=False)
    if key:
        apikey.store(KEY)


def an_api_job(**fields):
    return jobs.new_job("x", "claude", cwd="/", billing="api", billing_why="job", api_reserved_usd=10, **fields)


class Unix(http.client.HTTPConnection):
    """A client's connection to the socket `path`."""

    def __init__(self, path, timeout=20):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def token(relay):
    with open(os.path.join(relay.folder, "token"), encoding="ascii") as f:
        return f.read()


def ask(relay, body=b"{}", path="/v1/messages?beta=true", method="POST", key=None, **headers):
    """-> the answer (`http.client.HTTPResponse`), not read yet; its connection is `.conn`."""
    c = Unix(relay.sock)
    c.request(method, path, body, dict({"x-api-key": token(relay) if key is None else key, "content-type": "application/json"}, **headers))
    r = c.getresponse()
    r.conn = c
    return r


def files_with_key(*roots):
    """Every file under `roots` that holds KEY."""
    found = []
    for p in (os.path.join(dp, n) for root in roots for dp, _dn, fn in os.walk(root) for n in fn):
        if os.path.isfile(p):
            with open(p, "rb") as f:
                found += [p] if KEY.encode() in f.read() else []
    return found


def until(what, seconds=15):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        if what():
            return True
        time.sleep(0.02)
    return bool(what())
