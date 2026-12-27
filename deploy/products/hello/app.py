"""The sample product: counts its visits, in its database or, without one, in the folder FOLDER. Also what the trials use to
look out of a pod.

    app.py          serves
    app.py check    asks the running product (APP_URL) whether it counts: `check` in the values file
    app.py save     writes a copy of the folder's database to standard output: `files.dump`

HELLO_IS makes the four versions of ../try/versions.sh: good; never (never ready); wrong (ready, answers wrong); changes
(renames its table, which no version should do, and then does not start)."""
import http.server
import os
import re
import signal
import socket
import sqlite3
import sys
import tempfile
import urllib.request

IS = os.environ.get("HELLO_IS", "good")
FILE = os.path.join(os.environ.get("FOLDER", "/data"), "hello.db")
TABLE = "create table if not exists visit (id bigserial primary key, at timestamptz default now())"


def ask(*lines):
    """Runs the lines in one transaction; the first field of the last answer."""
    if "DATABASE_URL" in os.environ:
        import psycopg
        db = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5)
    else:
        db = sqlite3.connect(FILE, timeout=30)
    try:
        with db:
            for line in lines:
                answer = db.execute(line)
            row = answer.fetchone() if answer.description else None
    finally:
        db.close()
    return row and row[0]


def start():
    names = "pg_tables where tablename" if "DATABASE_URL" in os.environ else "sqlite_master where name"
    if IS == "changes":
        ask("alter table visit rename to seen")
    if ask("select count(*) from %s = 'seen'" % names):
        sys.exit("the database is not the one this version knows: there is a table `seen`")
    ask(TABLE if "DATABASE_URL" in os.environ else "create table if not exists visit (id integer primary key, at text)")


def visits():
    if IS == "wrong":
        return -1
    return ask("insert into visit default values", "select count(*) from visit")


def check():
    said = [urllib.request.urlopen(os.environ["APP_URL"], timeout=10).read().decode() for _ in range(2)]
    first, second = [int(re.search(r"visit (-?\d+)", one).group(1)) for one in said]
    if not 0 < first < second:
        sys.exit("two visits, and the counter went from %d to %d" % (first, second))


def save():
    with tempfile.TemporaryDirectory() as scratch:
        copy = os.path.join(scratch, "copy")
        source, target = sqlite3.connect("file:%s?mode=rw" % FILE, uri=True, timeout=60), sqlite3.connect(copy)
        source.backup(target)
        target.close()
        with open(copy, "rb") as file:
            sys.stdout.buffer.write(file.read())


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code, text = 200, "ok"
        try:
            if self.path == "/models":
                url = os.environ.get("MODELS_URL", "http://models.machine.svc.cluster.local:8000") + "/v1/models"
                text = urllib.request.urlopen(url, timeout=5).read().decode()
            elif self.path != "/healthz":
                text = "%s: visit %d" % (os.environ.get("OTEL_SERVICE_NAME", socket.gethostname()), visits())
            elif IS == "never":
                code, text = 503, "this version is never ready"
        except Exception as error:
            code, text = 502, "%s: %s" % (type(error).__name__, error)
        body = (text + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if sys.argv[1:]:
        {"check": check, "save": save}[sys.argv[1]]()
        sys.exit()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # the first process of a container ignores it otherwise
    start()
    http.server.ThreadingHTTPServer(("", int(os.environ.get("PORT", "8080"))), Page).serve_forever()
