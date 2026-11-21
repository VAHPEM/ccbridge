# -*- coding: utf-8 -*-
"""The local graph server (`python -m ccbridge.graphserver PORT ROOT`): serves beacon_runs on 127.0.0.1:PORT
for the browser, and only to requests whose Host header names this server (`127.0.0.1:PORT`, `localhost:PORT`,
`[::1]:PORT`); any other Host, or none, gets 403, so a web page cannot read the runs through DNS rebinding (its
requests carry the attacker's host name). Every answer carries `X-Ccbridge-Graph: 1` (`ledgerio.ensure_server`
tells this server from another program on the port by it). Standard library only."""
import functools
import http.server
import sys

MARK = "X-Ccbridge-Graph"


def allowed_hosts(port):
    return {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}


class Handler(http.server.SimpleHTTPRequestHandler):
    port = 0

    def host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        return host in allowed_hosts(self.port)

    def end_headers(self):
        self.send_header(MARK, "1")
        super().end_headers()

    def refuse(self):
        self.send_error(403, "Forbidden: unknown Host")

    def do_GET(self):
        if not self.host_ok():
            return self.refuse()
        return super().do_GET()

    def do_HEAD(self):
        if not self.host_ok():
            return self.refuse()
        return super().do_HEAD()


def serve(port, root, bind="127.0.0.1"):
    handler = functools.partial(type("H", (Handler,), {"port": int(port)}), directory=root)
    with http.server.ThreadingHTTPServer((bind, int(port)), handler) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    serve(sys.argv[1], sys.argv[2])
