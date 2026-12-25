# -*- coding: utf-8 -*-
"""A page in headless Chrome for the web tests: `measure(html)` gives what the page wrote (JSON) into <pre id="out">."""
import contextlib
import html as htmllib
import json
import os
import re
import shutil
import subprocess
import tempfile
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
