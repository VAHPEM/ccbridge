# -*- coding: utf-8 -*-
"""For the tests of `ccbridge find` (test_find_*.py): a scratch repository and a fake model server on loopback, never the real model."""
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import tmp_owner  # noqa: E402
from ccbridge import find  # noqa: E402

NAME = "acme/Test-30B"
CODE = '''"""Brakes of the cart."""


def pull_brake(wheel):
    """Stops the wheel at once."""
    wheel.speed = 0
    return wheel


def other(wheel):
    return wheel
'''


def seats(at):
    """Four folders of the test's own in place of the machine's real places (`find.SEATS`): a test never takes one of those."""
    for i in range(4):
        (Path(at) / ("seat%d" % i)).mkdir(parents=True, exist_ok=True)
    return tuple(str(Path(at) / ("seat%d" % i)) for i in range(4))


find.SEATS = seats(tmp_owner.folder("ccbt-"))             # for `cli.main` in the test's own process


def command(places, limit=None):
    """`ccbridge find` as a process of its own with these `places` (and `limit` seconds). Only code can set them, no variable of the environment."""
    code = "import sys; sys.path.insert(0, %r); from ccbridge import cli, cli_find, find; find.SEATS = %r; cli_find.LIMIT_S = %r or cli_find.LIMIT_S; "
    return [sys.executable, "-c", (code + "sys.exit(cli.main())") % (str(ROOT), tuple(places), limit), "find"]


def git(cwd, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null", *a], cwd=str(cwd), check=True,
                   capture_output=True)


def put(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text if isinstance(text, bytes) else text.encode())
    return p


def repo(at, **files):
    """A repository with cart.py and `files` (name with `__` for `/`) committed."""
    put(at / "cart.py", CODE)
    for name, text in files.items():
        put(at / name.replace("__", "/"), text)
    git(at, "init", "-q")
    git(at, "add", "-f", ".")
    git(at, "commit", "-q", "-m", "x")
    return at


def place(file="cart.py", line=4, quote="def pull_brake(wheel):"):
    return {"file": file, "line": line, "quote": quote}


def rows(places, prompt):
    """The model's form of `places`: `passage:line:quote`; a file that is in no passage gets a number that no passage has."""
    files = re.findall(r'^<passage \d+ file="(.*)">$', prompt, re.M)
    return "\n".join("%s:%s:%s" % (files.index(p["file"]) + 1 if p["file"] in files else 999, p["line"], p["quote"]) for p in places or []) or "none"


class Model:
    """vLLM's routes that find uses. `say`: the places, or a function of the prompt that gives them, or the raw text; `quick`: the same for the
    request without thinking. `hang`: "all", "answer" (says nothing), "drip" (thinks and never ends), "cut" (writes its rows and never ends),
    "broken" (ends the connection in the middle)."""

    def __init__(self, say=None, delay=0, asleep=False, hang="", status=200, quick=None):
        self.say, self.delay, self.asleep, self.hang, self.status, self.seen = say, delay, asleep, hang, status, []
        self.quick = say if quick is None else quick
        self.gone, self.gets = threading.Event(), 0
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def reply(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def piece(self, **delta):
                d = {"choices": [{"delta": delta}], "usage": {"prompt_tokens": 100, "completion_tokens": 9}}
                self.wfile.write(b"data: " + json.dumps(d).encode() + b"\n\n")
                self.wfile.flush()

            def stream(self, said):
                self.send_response(200)
                self.end_headers()
                self.piece(role="assistant", content="")
                self.piece(reasoning="hm, the brake")
                while outer.hang == "drip" and not outer.gone.wait(0.2):
                    self.piece(reasoning=" ...")
                for i in range(0, len(said), 7):
                    self.piece(content=said[i:i + 7])
                if outer.hang == "cut":
                    outer.gone.wait(60)
                if outer.hang != "broken":
                    self.wfile.write(b"data: [DONE]\n\n")

            def do_GET(self):
                outer.gets += 1
                if outer.hang == "all":
                    outer.gone.wait(60)
                if self.path == "/is_sleeping" and outer.asleep is None:
                    self.reply(404, {})
                else:
                    self.reply(200, {"is_sleeping": bool(outer.asleep)} if self.path == "/is_sleeping" else {"data": [{"id": NAME}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append(body)
                if outer.hang == "answer":
                    outer.gone.wait(60)
                time.sleep(outer.delay)
                prompt = body["messages"][1]["content"]
                said = outer.say if body.get("stream") else outer.quick
                said = said(prompt) if callable(said) else said
                said = said if isinstance(said, str) else rows(said, prompt)
                if body.get("stream") and outer.status == 200:
                    self.stream(said)
                else:
                    self.reply(outer.status, {"choices": [{"message": {"content": said}}], "usage": {"prompt_tokens": 100, "completion_tokens": 9}})

            def log_message(self, *a):
                pass

        class S(http.server.ThreadingHTTPServer):
            daemon_threads, request_queue_size = True, 64

            def handle_error(self, *a):                 # a client that went at its limit
                pass
        self.http = S(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.http.server_port
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.gone.set()
        self.http.shutdown()
        self.http.server_close()

    def prompts(self):
        return [b["messages"][1]["content"] for b in self.seen]


def shown(prompt):
    """{(file, line): text} of a prompt's passages."""
    out, file = {}, None
    for row in prompt.split("\n"):
        m = re.match(r'<passage \d+ file="(.*)">$', row)
        file = m.group(1) if m else file
        m = re.match(r"(\d+)\| (.*)$", row)
        if m:
            out[file, int(m.group(1))] = m.group(2)
    return out


def address(model, tree, own=None, links=(), url=None):
    return json.dumps({"url": url or model.url, "name": NAME, "tree": str(tree), "own": str(own or tree), "links": list(links)})


def start(tmp, model, tree, *args, cwd=None, var=None, limit=None, **env):
    """`ccbridge find ...` as a process of its own, with an empty ccbridge home and places for four askers under `tmp`."""
    home = tmp / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ, CCBRIDGE_HOME=str(home), CCBRIDGE_FIND=var or address(model, tree), PYTHONDONTWRITEBYTECODE="1", **env)
    return subprocess.Popen(command(seats(tmp / "seats"), limit) + list(args), cwd=str(cwd or tree), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def ask(*a, **kw):
    """-> (exit code, stdout, stderr, seconds)"""
    t = time.monotonic()
    p = start(*a, **kw)
    out, err = p.communicate(timeout=60)
    return p.returncode, out, err, time.monotonic() - t
