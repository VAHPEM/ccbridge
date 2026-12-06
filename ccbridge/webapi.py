# -*- coding: utf-8 -*-
"""The run board's read-only API and web files, served by the graph server (`graphserver.Handler` calls `route`).

GET /api/runs.json       Contract B v2 (`webruns.runs_doc`): slots, repos, every run with a task dossier, needs
GET /api/runs-delta.json what changed in runs.json since the version the page holds (`webdelta`)
GET /api/run/<id>.json   <beacon_runs>/<id>/graph.json unchanged (beacon writes it; 404 when it has none yet,
                         413 with a JSON error above `webread.JSON_MAX`)
GET /api/eureka.json     goals, REQs, ideas (`webeureka.eureka_doc`, docs/design/EUREKA.md Board plan)
GET /                  <web_dir>/index.html          GET /web/<name>   <web_dir>/<name> (html / js / css / svg)
GET /web/vendor/xterm/<f>  <web_dir>/vendor/xterm/<f>, f exactly one of `VENDOR` (the vendored xterm.js build);
                         every other path under /web/vendor/ is 404

runs.json comes from plain file reads only (`webruns`: incremental, no subprocess per request; a file being rewritten
reads as missing: null fields, never a 500). While a tab polls, one background thread builds it (`webwriter`) and a
runs.json or runs-delta request only serves what that thread made; with no poll for a minute the thread stops.
Every /api answer: JSON, no-cache, nosniff, strong ETag (304 on If-None-Match), gzipped when Accept-Encoding allows it
and it is worth it (`webcache.GZIP_MIN`..`GZIP_MAX`), so `Vary: Accept-Encoding`; / and /web/: CSP + nosniff."""
import json
import os
import re
import threading
import time
import urllib.parse
from pathlib import Path

from . import config, webcache, webdelta, webeureka, webread, webruns, webwriter
from .webruns import RUN_ID, read_json, runs_doc  # noqa: F401 - re-exported for callers and tests

WEB_NAME = re.compile(r"[a-z0-9_-]+\.(html|js|css|svg)")
TYPES = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
         "css": "text/css; charset=utf-8", "svg": "image/svg+xml"}
VENDOR_PREFIX = "/web/vendor/xterm/"
VENDOR = {"xterm.js": TYPES["js"], "addon-fit.js": TYPES["js"], "xterm.css": TYPES["css"]}
JSON_TYPE = "application/json; charset=utf-8"
# xterm.js (Terminal tab) injects <style> elements (theme, cell size) and sets style="" on cells for 24-bit
# colours: style-src-elem / style-src-attr allow exactly those inline styles, everything else stays 'self';
# scripts stay 'self' only (no inline, no eval). Measured in Chrome, reasons in docs/ARCHITECTURE.md (webapi).
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self' 'unsafe-inline'; "
       "style-src-attr 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
DEFAULT_WEB = Path(__file__).resolve().parent / "web"

_lock = threading.Lock()
_last = {}                               # endpoint -> (its JSON text without "generated", webcache.Encoded)
_runs = {}                               # runs root -> webcache.Flight


def _stable_body(name, doc, generated):
    """`doc` as JSON with "generated" (its last key) = when its content last changed, so an unchanged board keeps its
    ETag. -> webcache.Encoded, the same one while nothing changed."""
    doc.pop("generated", None)
    text = json.dumps(doc, ensure_ascii=False)
    with _lock:
        last = _last.get(name)
        if last and last[0] == text:
            return last[1]
    sep = ", " if doc else ""
    body = webcache.Encoded(f'{text[:-1]}{sep}"generated": {json.dumps(generated())}}}'.encode("utf-8"))
    with _lock:
        _last[name] = (text, body)
    return body


def build_runs(root):
    """runs.json built now, encoded. Requests that came while a build ran share the next one (`webcache.Flight`)."""
    with _lock:
        flight = _runs.setdefault(str(root), webcache.Flight())
    return flight.get(lambda: _stable_body("runs", webruns.runs_doc(root), time.time))


def runs_body(root):
    """runs.json, encoded: the runs writer's last build while it is warm, else built now (`webwriter`)."""
    if not webwriter.ENABLED:
        return build_runs(root)
    return webwriter.writer(root, lambda: build_runs(root), lambda body: webdelta.prepare(root, body)).body()


def delta_body(root, query):
    """runs-delta.json for a request's query string, encoded."""
    return webdelta.body(root, runs_body(root), urllib.parse.parse_qs(query).get("since", [""])[0])


def eureka_body(root):
    """eureka.json, encoded."""
    doc = webeureka.eureka_doc(root)
    now = doc["generated"]
    return _stable_body("eureka", doc, lambda: now)


def contained(root, *parts):
    """realpath of root/parts when it lies inside realpath(root) (no `..`, no symlink out), else None."""
    base = os.path.realpath(root)
    p = os.path.realpath(os.path.join(base, *parts))
    return p if p.startswith(base + os.sep) else None


def run_graph(root, rid):
    """-> (status, body bytes) for /api/run/<rid>.json."""
    if not RUN_ID.fullmatch(rid) or rid in (".", ".."):
        return 404, b'{"error": "no such run"}'
    run_dir = contained(config.expand(root), rid)
    if run_dir is None or not os.path.isdir(run_dir):
        return 404, b'{"error": "no such run"}'
    p = contained(config.expand(root), rid, "graph.json")
    if p is None or os.path.dirname(p) != run_dir or not os.path.isfile(p):
        return 404, b'{"error": "no graph.json yet"}'
    try:
        with open(p, "rb") as fh:
            body = fh.read(webread.JSON_MAX + 1)     # never more than the cap in memory per request
    except OSError:
        return 404, b'{"error": "no graph.json yet"}'
    if len(body) > webread.JSON_MAX:
        return 413, json.dumps({"error": f"graph.json is larger than {webread.JSON_MAX} bytes"}).encode()
    return 200, body


def web_file(web_dir, name):
    """-> (status, body, content type) for a web file; only flat names of the allowed kinds."""
    if not WEB_NAME.fullmatch(name):
        return 404, b"not found\n", "text/plain; charset=utf-8"
    p = contained(web_dir, name)
    if p is None or os.path.dirname(p) != os.path.realpath(web_dir) or not os.path.isfile(p):
        return 404, b"not found\n", "text/plain; charset=utf-8"
    try:
        with open(p, "rb") as fh:
            return 200, fh.read(), TYPES[name.rsplit(".", 1)[1]]
    except OSError:
        return 404, b"not found\n", "text/plain; charset=utf-8"


def vendor_file(web_dir, name):
    """-> (status, body, content type) for one of the vendored xterm files (`VENDOR`, exact names only)."""
    ctype = VENDOR.get(name)
    d = contained(web_dir, "vendor", "xterm")
    p = contained(d, name) if ctype and d else None
    if p is None or os.path.dirname(p) != d or not os.path.isfile(p):
        return 404, b"not found\n", "text/plain; charset=utf-8"
    try:
        with open(p, "rb") as fh:
            return 200, fh.read(), ctype
    except OSError:
        return 404, b"not found\n", "text/plain; charset=utf-8"


def _send(h, status, body, ctype, headers, head):
    """`body`: bytes or a `webcache.Encoded`. JSON goes out gzipped when the request allows it and it is worth it; the
    two forms have their own ETag, and If-None-Match with either one means the client has this content."""
    enc = body if isinstance(body, webcache.Encoded) else webcache.Encoded(body)
    gz = False
    if ctype == JSON_TYPE:
        headers = (*headers, ("Vary", "Accept-Encoding"))
        gz = status == 200 and enc.worth_gzip() and webcache.accepts_gzip(h.headers.get("Accept-Encoding"))
    tag = enc.etag(gz)
    inm = h.headers.get("If-None-Match") or ""
    given = [x.strip() for x in inm.split(",")]
    if status == 200 and (inm.strip() == "*" or enc.etag() in given or enc.etag(True) in given):
        status, body = 304, b""
    elif gz:
        body, headers = enc.gz(), (*headers, ("Content-Encoding", "gzip"))
    else:
        body = enc.raw
    h.send_response(status)
    if status != 304:
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
    h.send_header("ETag", tag)
    h.send_header("Cache-Control", "no-cache")
    h.send_header("X-Content-Type-Options", "nosniff")
    for k, v in headers:
        h.send_header(k, v)
    h.end_headers()
    if not head and status != 304:
        h.wfile.write(body)


def route(h, head=False):
    """Answer `h` (a graphserver.Handler, Host already checked) when its path is the API, `/` or `/web/...`.
    -> True when answered, False for every other path (served as static beacon_runs)."""
    path = h.path.split("?", 1)[0].split("#", 1)[0]
    root, web = h.directory, getattr(h, "web_dir", None) or str(DEFAULT_WEB)
    if path in ("/api/runs.json", "/api/runs-delta.json", "/api/eureka.json"):
        try:
            if path == "/api/runs-delta.json":
                body, st = delta_body(root, h.path.partition("?")[2].partition("#")[0]), 200
            else:
                body, st = (runs_body if path == "/api/runs.json" else eureka_body)(root), 200
        except Exception as e:  # noqa: BLE001 - never a traceback page: the board shows the error
            body, st = json.dumps({"error": f"{path[5:]} failed: {type(e).__name__}"}).encode(), 500
        _send(h, st, body, JSON_TYPE, (), head)
        return True
    if path.startswith("/api/run/") and path.endswith(".json"):
        st, body = run_graph(root, path[len("/api/run/"):-len(".json")])
        _send(h, st, body, JSON_TYPE, (), head)
        return True
    if path.startswith("/api/"):
        _send(h, 404, b'{"error": "unknown endpoint"}', JSON_TYPE, (), head)
        return True
    if path.startswith("/web/vendor/"):
        name = path[len(VENDOR_PREFIX):] if path.startswith(VENDOR_PREFIX) else ""
        st, body, ctype = vendor_file(web, name)
        _send(h, st, body, ctype, (("Content-Security-Policy", CSP),), head)
        return True
    if path == "/" or path.startswith("/web/"):
        st, body, ctype = web_file(web, "index.html" if path == "/" else path[len("/web/"):])
        _send(h, st, body, ctype, (("Content-Security-Policy", CSP),), head)
        return True
    return False
