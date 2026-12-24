"""The sample product: counts its visits in its own database. Also what the trials use to look out of a pod."""
import http.server
import os
import signal
import socket
import sys
import urllib.request

import psycopg


def visits():
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as db:
        db.execute("create table if not exists visit (id bigserial primary key, at timestamptz default now())")
        db.execute("insert into visit default values")
        return db.execute("select count(*) from visit").fetchone()[0]


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code, text = 200, "ok"
        try:
            if self.path == "/models":
                url = os.environ.get("MODELS_URL", "http://models.machine.svc.cluster.local:8000") + "/v1/models"
                text = urllib.request.urlopen(url, timeout=5).read().decode()
            elif self.path != "/healthz":
                text = "%s: visit %d" % (os.environ.get("OTEL_SERVICE_NAME", socket.gethostname()), visits())
        except Exception as error:
            code, text = 502, "%s: %s" % (type(error).__name__, error)
        body = (text + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # the first process of a container ignores it otherwise
    http.server.ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Page).serve_forever()
