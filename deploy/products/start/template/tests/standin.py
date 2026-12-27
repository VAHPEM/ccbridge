"""Stand-ins for the model server and the collector, and helpers that run the product against them. No network beyond
this machine, no model. The stand-in model answers from its system prompt: asked "colour?", it takes the line
`- colour: ...` of the prompt, and says "I do not know." without one."""
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PRODUCT = Path(__file__).resolve().parent.parent
PROMPT = "Use only these facts:\n- colour: The shop is green.\n- price: It costs 40 euros.\n"
QUESTIONS = {"limit": 0.8, "questions": [
    {"ask": "colour?", "pattern": "green"}, {"ask": "price?", "pattern": "\\b40\\b"},
    {"ask": "weather?", "exact": "I do not know"}]}


class Server:
    """A server on a free port; `do` gets (path, body) and returns (status, body)."""

    def __init__(self, do):
        outer = self
        self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(body) if body else None
                outer.seen.append((self.path, body))
                status, said = do(self.path, body)
                data = said if isinstance(said, bytes) else json.dumps(said).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:           # the caller stopped waiting
                    pass

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda *args: None
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def spans(self):
        """Every span received, its attributes as a plain dict."""
        found = []
        for path, body in list(self.seen):
            for resource in body["resourceSpans"]:
                service = resource["resource"]["attributes"][0]["value"]["stringValue"]
                for scope in resource["scopeSpans"]:
                    for span in scope["spans"]:
                        plain = {one["key"]: list(one["value"].values())[0] for one in span["attributes"]}
                        found.append(dict(span, attributes=plain, service=service, path=path))
        return found


def answers(path, body):
    """The stand-in model."""
    if path == "/v1/models":
        return 200, {"data": [{"id": "stand-in-1"}]}
    system, question = body["messages"][0]["content"], body["messages"][1]["content"]
    start = "- %s:" % question.rstrip("?")
    said = next((line[len(start):].strip() for line in system.splitlines() if line.startswith(start)), "I do not know.")
    return 200, {"choices": [{"message": {"content": said}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 31, "completion_tokens": 7}}


def free_port():
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


def fetch(url, question=None, data=None, kind="application/json"):
    """(status, body as a dict or text)."""
    if question is not None:
        data = json.dumps({"question": question}).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": kind} if data is not None else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=20) as reply:
            status, text = reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        with error:
            status, text = error.code, error.read().decode()
    return status, json.loads(text) if text.startswith("{") else text


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "prompt.txt").write_text(PROMPT, encoding="utf-8")
        (self.folder / "questions.json").write_text(json.dumps(QUESTIONS), encoding="utf-8")

    def stand_in(self, do):
        server = Server(do)
        self.addCleanup(server.close)
        return server

    def env(self, model_url, collector="", **more):
        env = {"PATH": os.environ.get("PATH", ""), "NO_PROXY": "*", "PYTHONDONTWRITEBYTECODE": "1",
               "MODELS_URL": model_url, "OTEL_EXPORTER_OTLP_ENDPOINT": collector, "OTEL_SERVICE_NAME": "demo",
               "PROMPT_FILE": str(self.folder / "prompt.txt")}
        env.update(more)
        return env

    def start(self, env):
        """Runs app.py and gives its address."""
        port = free_port()
        log = open(self.folder / "app.log", "w+")
        self.addCleanup(log.close)
        process = self.process = subprocess.Popen([sys.executable, str(PRODUCT / "app.py")], env=dict(env, PORT=str(port)),
                                   stdout=log, stderr=log)
        self.addCleanup(process.wait, 20)
        self.addCleanup(process.terminate)
        url, end = "http://127.0.0.1:%d" % port, time.monotonic() + 20
        while True:
            try:
                fetch(url + "/healthz")
                return url
            except OSError:
                self.assertIsNone(process.poll(), "app.py ended")
                self.assertLess(time.monotonic(), end, "app.py does not listen")
                time.sleep(0.05)

    def evaluate(self, env, *words):
        done = subprocess.run([sys.executable, str(PRODUCT / "evaluate.py"), "--set",
                               str(self.folder / "questions.json")] + list(words), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        return done.returncode, done.stdout

    def wait_for(self, condition):
        end = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), end, "waited in vain")
            time.sleep(0.02)
