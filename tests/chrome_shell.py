# -*- coding: utf-8 -*-
"""The app's shell for the board's pages in headless Chrome (docs/design/APP-ONLY.md, section 8): `Shell(port, login)` holds the
only TCP listener, on 127.0.0.1 for the time of a test, and is otherwise the window: requests go through `deskapp_scheme.Scheme`,
panes through `deskapp_panes.Panes`, both over the board's socket. `JS` gives the page `window.ccbShell` before `transport.js`:
its messages come as POST /__shell, one at a time and in order; the calls of `ccbTransport.deliver` go out as the lines of
one streamed answer (GET /__shell/out), each reported back as done, as the window hears of the end of its call."""
import contextlib
import http.server
import json
import queue
import threading

from chrome_page import live
from ccbridge import deskapp, deskapp_panes, deskapp_scheme

JS = """
(() => {
  const waiting = []; let busy = false;
  async function next() {
    if (busy) return;
    busy = true;
    while (waiting.length) await fetch("/__shell", { method: "POST", body: JSON.stringify(waiting.splice(0)) });
    busy = false;
  }
  const say = (kind, text) => { waiting.push([kind, text]); next(); };
  Object.defineProperty(window, "ccbShell", { value: Object.freeze({ post: (text) => say("message", text) }) });
  window.ccbErrors = [];
  addEventListener("error", (e) => ccbErrors.push(String(e.message)));
  addEventListener("unhandledrejection", (e) => ccbErrors.push(String(e.reason)));
  addEventListener("securitypolicyviolation", (e) => ccbErrors.push(e.violatedDirective + " " + e.blockedURI));
  window.WebSocket = function () { ccbErrors.push("a WebSocket"); throw new Error("no WebSocket in the app"); };
  addEventListener("DOMContentLoaded", async () => {
    const lines = (await fetch("/__shell/out")).body.pipeThrough(new TextDecoderStream()).getReader();
    let text = "";
    for (;;) {
      const { done, value } = await lines.read();
      if (done) return;
      const parts = (text + value).split("\\n");
      text = parts.pop();
      for (const line of parts) { ccbTransport.deliver(JSON.parse(line)); say("done", ""); }
    }
  });
})();
"""
TAG = b'<script src="/__shell.js"></script>'
CALL = "ccbTransport.deliver("


class Shell:
    """port: the board's own, for the login's name; connect: to the board's socket."""

    def __init__(self, port, login, connect=None):
        from ccbridge import boardsock
        self.connect = connect or boardsock.connect
        head = lambda: deskapp.headers(port, login)  # noqa: E731
        self.scheme = deskapp_scheme.Scheme(None, head, None, self.request)
        self.panes = deskapp_panes.Panes(self.connect, head, self.run, self.call)
        self.asked = []                                   # (method, path) of every request that went to the board
        self.said = []                                    # every message of the page's streams
        self.todo, self.lines, self.under_way = queue.Queue(), queue.Queue(), queue.Queue()
        shell = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def do_GET(self):
                shell.answer(self)
            do_POST = do_DELETE = do_PUT = do_HEAD = do_GET

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *_a: None       # Chrome ends its connections as it likes
        self.url = "http://127.0.0.1:%d/" % self.server.server_address[1]
        for work in (self.server.serve_forever, self.loop):
            threading.Thread(target=work, daemon=True).start()

    def close(self):
        self.panes.reset()
        self.lines.put(None)
        self.todo.put(None)
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, headers, body, timeout):
        from ccbridge import boardsock
        self.asked.append((method, path))
        return boardsock.request(method, path, headers=headers, body=body, timeout=timeout, connect=self.connect)

    # ---- GTK's main loop and the calls into the page
    def loop(self):
        for fn in iter(self.todo.get, None):
            fn()

    def run(self, fn):
        self.todo.put(fn)

    def call(self, script, done):
        self.under_way.put(done)
        self.lines.put(script[len(CALL):-1].encode() + b"\n")

    def new_page(self):
        """The window's `on_load_changed`."""
        self.panes.reset()
        self.lines.put(None)                              # ends the old page's /__shell/out
        self.lines, self.under_way = queue.Queue(), queue.Queue()

    # ---- the listener
    def answer(self, h):
        body = h.rfile.read(int(h.headers.get("Content-Length") or 0))
        if h.path == "/__shell.js":
            return self.send(h, 200, [("Content-Type", "text/javascript")], JS.encode())
        if h.path == "/__shell/out":
            return self.stream(h)
        if h.path == "/__shell":
            for kind, text in json.loads(body):
                if kind == "message":
                    self.said.append(text)
                    self.panes.message(text)
                else:
                    self.run(self.under_way.get())
            return self.send(h, 200, [], b"")
        if h.path == "/":
            self.new_page()
        status, headers, data, _why = self.scheme.ask(h.command, h.path, dict(h.headers.items()), body)
        if h.path == "/":
            data = data.replace(b"<script ", TAG + b"\n<script ", 1)
        self.send(h, status, [x for x in headers if x[0].lower() not in deskapp_scheme.KEEP_BACK | {"etag"}], data)

    @staticmethod
    def send(h, status, headers, data):
        h.send_response(status)
        for k, v in headers:
            h.send_header(k, v)
        if status != 304:
            h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        if h.command != "HEAD" and status != 304:
            h.wfile.write(data)

    def stream(self, h):
        h.close_connection = True
        h.send_response(200)
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Connection", "close")
        h.end_headers()
        with contextlib.suppress(OSError):                # the page went away
            for line in iter(self.lines.get, None):
                h.wfile.write(line)


@contextlib.contextmanager
def page(port, login, path="/", timeout=90, connect=None):
    """The board's page `path` in a running Chrome -> (shell, call, js): `chrome_page.live`'s two and the `Shell`."""
    shell = Shell(port, login, connect)
    try:
        with live("<!doctype html><title>start</title>", timeout) as (call, js):
            call("Page.navigate", url=shell.url.rstrip("/") + path)
            yield shell, call, js
    finally:
        shell.close()
