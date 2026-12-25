# -*- coding: utf-8 -*-
"""The local graph server (`python -m ccbridge.graphserver PORT ROOT [WEB_DIR]`): serves the run board on
127.0.0.1:PORT for the browser (`webapi`: `/`, `/web/*`, `/api/*`, read from the runs root ROOT; every other path
404 with nosniff: no static run files, no directory listing), and only to requests whose
Host header names this server (`127.0.0.1:PORT`, `localhost:PORT`, `[::1]:PORT`) or, set up, the Mac's Tailscale
Serve name (config `remote_host`: `webremote`, approved devices only); any other Host, or none, gets 403, so a web page cannot read the runs through DNS rebinding (its requests carry the attacker's host name). Only
GET and HEAD (any other method: 405); nothing changes state, except the Terminal tab's endpoints (`webterm`:
`/api/term/*`, Contract A, POST for login / start / stop, a WebSocket, behind the login cookie (`termauth`) and a
per-start token `term_token`; a POST to any other path: 405). Every answer carries `X-Ccbridge-Graph: 1` (`ledgerio.ensure_server` tells this server from
another program on the port by it) and `X-Ccbridge-Code`, the fingerprint of the code it started from
(`ensure_server` replaces a server whose code differs from the checkout's), and `X-Ccbridge-Pid`, its pid.
Request log (review R1 F2): `log_message` never writes a query string (every `?...` is cut), and the log file
`ensure_server` opens is 0600 (`open_log`, which also fixes the mode of an existing file).
Standard library only."""
import hashlib
import http.server
import os
import re
import secrets
import sys
from pathlib import Path

MARK = "X-Ccbridge-Graph"
CODE = "X-Ccbridge-Code"
PID = "X-Ccbridge-Pid"        # the serving process: `boardserver._spawn` names only a child that answers itself
PKG = Path(__file__).resolve().parent


def plugin_files(dirs=None):
    """[(name, path)] of every `.py` of the plugin packages ext would load (`ext.plugin_dir`: the config's
    `plugins` or the default repositories); `dirs`: {plugin name: directory holding ccbridge_<name>/} instead."""
    if dirs is None:
        from . import ext
        dirs = {}
        for n in ext.NAMES:
            try:
                dirs[n] = ext.plugin_dir(n)[0]
            except (Exception, SystemExit):  # noqa: BLE001 - a bad config: no plugin code to cover
                pass
    out = []
    for n in sorted(dirs):
        pkg = Path(dirs[n]) / ("ccbridge_" + n)
        try:
            found = sorted(pkg.rglob("*.py")) if pkg.is_dir() else []
        except OSError:
            found = []
        out += [(f"ccbridge_{n}/" + f.relative_to(pkg).as_posix(), f) for f in found if "__pycache__" not in f.parts]
    return out


def fingerprint(pkg=PKG, plugin_dirs=None):
    """sha256 (16 hex) over every `ccbridge/*.py` and the `.py` files of the plugin packages ext loads
    (`plugin_files`) (name + bytes): any change in the package or a plugin changes it."""
    h = hashlib.sha256()
    files = [(f.name, f) for f in sorted(Path(pkg).glob("*.py"))] + plugin_files(plugin_dirs)
    for name, f in files:
        try:
            data = f.read_bytes()
        except OSError:
            continue
        h.update(name.encode() + b"\0" + data + b"\0")
    return h.hexdigest()[:16]


def current_code():
    """`fingerprint()` as a fresh process from this checkout computes it, i.e. what a board started now would
    answer with: a long-lived caller (the merge runner) holds ccbridge code imported before a fast-forward, whose
    `fingerprint` / `ext` / `config.DEFAULTS` may differ from the checkout's (a config key it does not know: its
    `config.load` refuses, the plugins drop out), so its own `fingerprint()` never matches a new board (stale
    launchd run, docs/LESSONS.md). The fresh process failing: this process's `fingerprint()`."""
    import subprocess
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(x for x in (str(PKG.parent), os.environ.get("PYTHONPATH")) if x))
    try:
        p = subprocess.run([sys.executable, "-c", "from ccbridge import graphserver as g; print(g.fingerprint())"],
                           capture_output=True, text=True, timeout=60, env=env, cwd=str(PKG.parent),
                           stdin=subprocess.DEVNULL)
        code = p.stdout.strip()
        if p.returncode == 0 and re.fullmatch(r"[0-9a-f]{16}", code):
            return code
    except (OSError, subprocess.SubprocessError):
        pass
    return fingerprint()


def pid_command(pidfile):
    """(the pid in graph-server.pid, its command line from `ps`) or (None, "")."""
    import subprocess
    try:
        pid = int(Path(pidfile).read_text().split()[0])
        cmd = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5).stdout           # -ww: never cut at the terminal's width (COLUMNS)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None, ""
    return pid, cmd.strip()


def own_server(pidfile, port):
    """The pid in graph-server.pid when that process runs `-m ccbridge.graphserver PORT ...` (ccbridge's own server,
    replaced by `ledgerio.ensure_server` when its code is stale), else None: a server the pid file does not name, or
    a pid now reused by another program, is never stopped."""
    pid, cmd = pid_command(pidfile)
    return pid if pid and f" -m ccbridge.graphserver {port} " in f" {cmd} " else None


def main_checkout(cfg, root=None):
    """True when this package runs from a main git checkout (`.git` is a directory: Ve's ~/ccbridge, the one
    `bin/ccbridge` runs) outside worktrees_dir; False for a linked worktree (`.git` is a file), a copy without git
    or a checkout under worktrees_dir. Only the main checkout replaces a running server (`ensure_server`), so a
    worker's or another checkout's code never takes over the live board."""
    import os
    root = os.path.realpath(root or PKG.parent)
    if not os.path.isdir(os.path.join(root, ".git")):
        return False
    wt = cfg.get("worktrees_dir") or ""
    wt = os.path.realpath(os.path.expanduser(wt)) if wt else ""
    return not (wt and (root == wt or root.startswith(wt + os.sep)))


CONTROL = {c: f"\\x{c:02x}" for c in (*range(32), 127)}       # a request line cannot forge log lines
QUERY_RE = re.compile(r"\?[^\s\"']*")


def scrub(text):
    """text without any query string: `GET /api/term/ws?repo=a&x=T HTTP/1.1` -> `GET /api/term/ws?- HTTP/1.1`."""
    return QUERY_RE.sub("?-", str(text))


def open_log(path):
    """The server's log file for appending, created 0600; an existing file's mode is set to 0600 too."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, "ab")


def allowed_hosts(port):
    return {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}


class Handler(http.server.BaseHTTPRequestHandler):
    """Only the run board: `/`, `/web/<name>`, `/api/...` (`webapi.route`); every other path answers 404 with
    nosniff, so no run file, no directory listing and no symlink under the runs root is ever served."""
    port = 0
    code = ""
    web_dir = None
    directory = ""                                # the runs root (`webapi.route` reads it)
    timeout = 30                                  # R1 F9: a request that stalls (half sent, never read) ends
    term_token = ""                               # the Terminal tab's token (`make_server`: random per start)
    remote = False                                # this request came over Tailscale Serve (`host_ok`, webremote)

    def host_ok(self):
        from . import webremote
        kind = webremote.classify(self)               # loopback, or the configured Tailscale Host (G-16)
        self.remote = kind == "remote"
        return kind is not None

    def end_headers(self):
        self.send_header(MARK, "1")
        if self.code:
            self.send_header(CODE, self.code)
        self.send_header(PID, str(os.getpid()))
        super().end_headers()

    def log_message(self, format, *args):  # noqa: A002 - BaseHTTPRequestHandler's signature
        # never a query string (it may hold a secret): the request line, an error's text, anything
        sys.stderr.write(scrub("%s - - [%s] %s" % (self.address_string(), self.log_date_time_string(),
                                                    format % args)).translate(CONTROL) + "\n")

    def log_request(self, code="-", size="-"):
        from . import webapi
        if str(getattr(code, "value", code)) not in ("200", "304") or self.path.split("?", 1)[0] != webapi.LIVE:
            super().log_request(code, size)              # a page's question of every second fills no log

    def refuse(self):
        self.send_error(403, "Forbidden: unknown Host")

    def not_found(self, head):
        body = b"not found\n"
        self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def answer(self, head):
        from . import webapi, webremote, webterm
        if not self.host_ok():
            return self.refuse()
        if webremote.route(self, "HEAD" if head else "GET", head):   # remote: approved devices only (webremote)
            return None
        if webterm.route(self, "HEAD" if head else "GET", head=head):
            return None
        if not webapi.route(self, head=head):
            self.not_found(head)
        return None

    def do_GET(self):
        return self.answer(False)

    def do_HEAD(self):
        return self.answer(True)

    def do_POST(self):
        from . import webremote, webterm
        if self.host_ok() and (webremote.route(self, "POST") or webterm.route(self, "POST")):
            return None
        return self.not_allowed()

    def not_allowed(self):
        if not self.host_ok():
            return self.refuse()
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "19")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b"method not allowed\n")
        return None

    def __getattr__(self, name):
        # BaseHTTPRequestHandler dispatches to do_<METHOD>: every method but GET / HEAD answers 405 (not 501)
        if name.startswith("do_"):
            return self.not_allowed
        raise AttributeError(name)


def make_server(port, root, bind="127.0.0.1", web_dir=None):
    """The server object (tests run it on a thread with a temp web dir); `serve` runs it forever."""
    cls = type("H", (Handler,), {"port": int(port), "code": fingerprint(), "directory": str(root),
                                 "web_dir": str(web_dir) if web_dir else None,
                                 "term_token": secrets.token_hex(32)})
    return http.server.ThreadingHTTPServer((bind, int(port)), cls)


def serve(port, root, bind="127.0.0.1", web_dir=None):
    with make_server(port, root, bind, web_dir) as srv:
        from . import recover, termnotify, termrestart, termrestore
        termrestart.start_loop()              # stale Claude panes restart once idle (its round every EVERY s)
        termrestore.start_once()              # after a Mac restart: the panes that ran come back (restore_panes)
        recover.spawn_boot()                  # ... and the jobs it lost resume, once (a detached `recover` process)
        termnotify.start_loop()               # a macOS notification when a pane waits for Ve (term_notify)
        srv.serve_forever()


if __name__ == "__main__":
    serve(sys.argv[1], sys.argv[2], web_dir=sys.argv[3] if len(sys.argv) > 3 else None)
