# -*- coding: utf-8 -*-
"""ntfy push: the same short notices `termnotify` posts to macOS also go to `<ntfy_server>/<ntfy_topic>` (config; an
empty topic is off). Only what the caller built leaves the Mac: a title, a text made of the repo folder's name, a pane
number and a fixed phrase (never Claude's output, task text, code or secrets), and a deep link `https://<remote_host>/#/r/<repo key>`
when config `remote_host` is set. The POST runs in a daemon thread (timeout `TIMEOUT` s): a slow or dead network never
holds a round; a failure is printed at most once per `LOG_EVERY` s, never raised. Standard library only."""
import atexit
import os
import secrets
import ssl
import sys
import threading
import time
import urllib.request

from . import config

TIMEOUT = 5.0
LOG_EVERY = 60.0
FALLBACK_CA = "/etc/ssl/cert.pem"       # macOS's CA list, for a Python (python.org build) that has none of its own
_verify_paths = ssl.get_default_verify_paths    # tests replace it
_last_log = [float("-inf")]
_threads = []


def _drain():
    """A short-lived process (the merge runner) lets its pending POSTs finish before it exits (<= TIMEOUT + 1 s each)."""
    for t in list(_threads):
        t.join(TIMEOUT + 1)


drain = _drain
atexit.register(_drain)


def _has_entries(d):
    try:
        return bool(os.listdir(d))
    except OSError:
        return False


def ca_source():
    """Where certificates are verified from: "default" (Python's own CA file / folder exists), `FALLBACK_CA`, or None
    (no CA list found: every POST would fail)."""
    vp = _verify_paths()
    if (vp.cafile and os.path.isfile(vp.cafile)) or (vp.capath and _has_entries(vp.capath)):
        return "default"
    return FALLBACK_CA if os.path.isfile(FALLBACK_CA) else None


def ssl_context():
    """A context that always verifies (CERT_REQUIRED, check_hostname); loads `FALLBACK_CA` when Python has no CA list."""
    ctx = ssl.create_default_context()
    if ca_source() == FALLBACK_CA:
        ctx.load_verify_locations(cafile=FALLBACK_CA)
    return ctx


def _open(req, timeout=None):
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())     # tests replace it


def doctor_row():
    """-> (level, text) for `ccbridge doctor`, or None without a topic. No network call; never names the topic."""
    if not str(_cfg().get("ntfy_topic") or "").strip().strip("/"):
        return None
    src = ca_source()
    if src is None:
        return "WARN", "phone notices cannot leave the Mac: no CA list found (Python has none, " + FALLBACK_CA + " is missing)"
    return "OK", "phone notices verify against " + ("Python's CA list" if src == "default" else FALLBACK_CA)


def random_topic():
    return "ccb-" + secrets.token_urlsafe(18)


def _cfg():
    try:
        return config.load()
    except (SystemExit, Exception):  # noqa: BLE001 - a broken config.json: ntfy stays off
        return {}


def click_for(repo_key):
    """`https://<remote_host>/#/r/<repo key>`, or None without a configured `remote_host`."""
    host = str(_cfg().get("remote_host") or "").strip().strip("/")
    return f"https://{host}/#/r/{repo_key}" if host and repo_key else (f"https://{host}/" if host else None)


def _header(v):
    return " ".join(str(v).split()).encode("latin-1", "replace").decode("latin-1")


def _post(url, title, body, click, tags):
    h = {"Title": _header(title), "Content-Type": "text/plain; charset=utf-8"}
    if tags:
        h["Tags"] = ",".join(_header(t) for t in tags)
    if click:
        h["Click"] = _header(click)
    try:
        with _open(urllib.request.Request(url, data=str(body).encode("utf-8"), headers=h, method="POST"),
                   timeout=TIMEOUT):
            pass
    except Exception as e:  # noqa: BLE001 - never raised
        now = time.monotonic()
        if now - _last_log[0] >= LOG_EVERY:
            _last_log[0] = now
            print(f"ntfy: {type(e).__name__}: {e}", file=sys.stderr)


def send(title, body, click=None, tags=(), wait=False):
    """POST a notice when `ntfy_topic` is set; -> the thread (None when off). `wait`: join it (a test, `send_test`)."""
    cfg = _cfg()
    topic = str(cfg.get("ntfy_topic") or "").strip().strip("/")
    if not topic:
        return None
    url = str(cfg.get("ntfy_server") or "https://ntfy.sh").rstrip("/") + "/" + topic
    t = threading.Thread(target=_post, args=(url, title, body, click, tuple(tags)), name="ntfy", daemon=True)
    _threads[:] = [x for x in _threads if x.is_alive()] + [t]
    t.start()
    if wait:
        t.join(TIMEOUT + 1)
    return t


def send_test():
    return send("ccbridge", "test notification from ccbridge", click_for(None), ("white_check_mark",), wait=True)


def notify(msg, repo_key=None, tags=()):
    """A `termnotify` text, also to ntfy: title "ccbridge", the link to the repo's page."""
    return send("ccbridge", msg, click_for(repo_key), tags)
