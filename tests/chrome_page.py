# -*- coding: utf-8 -*-
"""A page in headless Chrome for the web tests: `measure(html)` gives what the page wrote (JSON) into <pre id="out">."""
import contextlib
import fcntl
import html as htmllib
import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "ccbridge" / "web"
MAC = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME = MAC if os.access(MAC, os.X_OK) else shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")


@contextlib.contextmanager
def _folder():
    d = tempfile.mkdtemp(prefix="ccbridge-chrome-")
    try:
        yield d
    finally:
        shutil.rmtree(d, True)                            # Chrome may still write its profile


def measure(html, timeout=60):
    """`html`: a whole page, opened as a file (WEB's files by their file:// address); scripts may take up to 8 s."""
    with _folder() as d:
        page = Path(d) / "page.html"
        page.write_text(html, encoding="utf-8")
        p = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                            f"--user-data-dir={d}/profile", "--virtual-time-budget=8000", "--dump-dom", page.as_uri()],
                           capture_output=True, text=True, timeout=timeout)
    m = re.search(r'<pre id="out">([^<]*)</pre>', p.stdout)
    if not m or m.group(1) == "pending":
        raise AssertionError("the page wrote nothing: " + p.stderr[-1500:])
    return json.loads(htmllib.unescape(m.group(1)))


@contextlib.contextmanager
def live(html, timeout=30):
    """`html` in a running Chrome with real input (a real key, paste or composition has the browser's own default action, a
    synthetic event has none): gives `call(method, **params)` of the DevTools protocol and `js(expression)`, its value."""
    with _folder() as d:
        page = Path(d) / "page.html"
        page.write_text(html, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}     # never the desktop's clipboard
        (cmd_r, cmd_w), (ans_r, ans_w) = os.pipe(), os.pipe()
        low = cmd_r, ans_w                                # Chrome wants them as 3 and 4: from 10 on, neither is in the way
        cmd_r, ans_w = (fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in low)
        for fd in low:
            os.close(fd)
        p = subprocess.Popen(["/bin/bash", "-c", 'r=$1 w=$2; shift 2; exec 3<&"$r" 4>&"$w" "$@"', "chrome", str(cmd_r), str(ans_w),
                              CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                              "--remote-debugging-pipe", f"--user-data-dir={d}/profile", "about:blank"], pass_fds=(cmd_r, ans_w),
                             env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(cmd_r)
        os.close(ans_w)
        end, state = time.monotonic() + timeout, {"id": 0, "buf": b"", "session": None}

        def call(method, **params):
            state["id"] += 1
            msg = {"id": state["id"], "method": method, "params": params}
            if state["session"]:
                msg["sessionId"] = state["session"]
            os.write(cmd_w, json.dumps(msg).encode() + b"\0")
            while True:
                while b"\0" not in state["buf"]:
                    if not select.select([ans_r], [], [], max(0, end - time.monotonic()))[0]:
                        raise AssertionError("Chrome gave no answer to " + method)
                    data = os.read(ans_r, 65536)
                    if not data:
                        raise AssertionError("Chrome ended at " + method)
                    state["buf"] += data
                one, state["buf"] = state["buf"].split(b"\0", 1)
                got = json.loads(one.decode("utf-8"))
                if got.get("id") == state["id"]:
                    if "error" in got:
                        raise AssertionError("%s: %s" % (method, got["error"]))
                    return got["result"]

        def js(expression):
            r = call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
            if "exceptionDetails" in r:
                raise AssertionError(json.dumps(r["exceptionDetails"]))
            return r["result"].get("value")

        try:
            target = call("Target.createTarget", url=page.as_uri())["targetId"]
            state["session"] = call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            while not js("document.readyState === 'complete' && location.protocol === 'file:'"):
                time.sleep(0.05)
            yield call, js
        finally:
            p.terminate()
            p.wait(10)
            os.close(cmd_w)
            os.close(ans_r)
