"""The product: a small web service that answers questions with the model and the prompt in prompt.txt.

GET /healthz -> ok (the program runs; the model is not asked)
POST /ask    {"question": "..."} -> {"answer": ..., "prompt_version": ..., "model": ..., "trace_id": ...}
             or {"error": ...} with 4xx (the request), 502/504 (the model) or 503 (too many at once)

HOST (127.0.0.1: this machine only; the Dockerfile sets 0.0.0.0), PORT (8080), MAX_AT_ONCE (4 model calls), and what
model.py and tracing.py read."""
import http.server
import json
import os
import signal
import sys
import threading

import model
import tracing

MAX_BODY = 16384
MAX_QUESTION = 2000
AT_ONCE = threading.BoundedSemaphore(int(os.environ.get("MAX_AT_ONCE") or 4))     # the model server is shared
HELP = ('Ask a question:\n  curl -H "Content-Type: application/json" -d \'{"question": "Are you open on Sunday?"}\' '
        'ADDRESS/ask\n')


class Page(http.server.BaseHTTPRequestHandler):
    timeout = 30                  # a caller who sends nothing does not hold a thread for ever

    def reply(self, code, body, kind="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            self.reply(200, "ok\n", "text/plain")
        elif self.path == "/":
            self.reply(200, HELP, "text/plain")
        else:
            self.reply(404, {"error": "there is no such page"})

    def do_POST(self):
        if self.path != "/ask":
            return self.reply(404, {"error": "there is no such page"})
        # Only JSON: a page elsewhere cannot make a visitor's browser send that without being asked first.
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "send Content-Type: application/json"})
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reply(411, {"error": "send Content-Length"})
        if not 0 <= length <= MAX_BODY:
            return self.reply(413, {"error": "the request is too long"})
        try:
            question = json.loads(self.rfile.read(length))["question"].strip()
            question.encode("utf-8")
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            question = ""
        if not 0 < len(question) <= MAX_QUESTION:
            return self.reply(400, {"error": 'send {"question": "..."}, at most %d characters' % MAX_QUESTION})
        if not AT_ONCE.acquire(blocking=False):
            return self.reply(503, {"error": "busy, ask again in a moment"})
        try:
            code, body = 200, model.ask(question)
        except model.ModelError as error:
            tracing.log("error", str(error), trace_id=error.trace_id)
            code, body = error.status, {"error": str(error), "trace_id": error.trace_id}
        finally:
            AT_ONCE.release()
        self.reply(code, body)

    def log_request(self, code="-", size="-"):
        path = getattr(self, "path", "-")             # not set when the request line is refused
        if path != "/healthz":                        # asked every few seconds
            tracing.log("info", "%s %s %s" % (self.command or "-", path, getattr(code, "value", code)))

    def log_message(self, format, *args):             # what http.server says itself: one line of JSON too
        tracing.log("warning", (format % args)[:300])


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # the first process of a container ignores it otherwise
    address = (os.environ.get("HOST") or "127.0.0.1", int(os.environ.get("PORT") or 8080))    # there is no sign-in
    server = http.server.ThreadingHTTPServer(address, Page)
    server.daemon_threads = False                              # at the end, wait for the answers that are under way
    try:
        server.serve_forever()
    finally:
        server.server_close()
        tracing.flush()


if __name__ == "__main__":
    main()
