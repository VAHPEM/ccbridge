# -*- coding: utf-8 -*-
"""The board's Log tab endpoints (read-only; `graphserver.Handler.answer` routes `/api/term/logs*` here after its
loopback `Host` check, before `webterm`). They sit under `/api/term/` because the Terminal login cookie they need
is set with `Path=/api/term` (termauth): a browser sends it nowhere else.

- `GET /api/term/logs`: the three streams ("claude", "mast", "orch": messages between orchestrators, logorch.py),
  each with its repos and today's line counts;
- `GET /api/term/logs/orch/<key>?level=&by=&q=&page=&notices=` pages conversations (50 per page, with the "who is
  doing what" table; only those an orchestrator wrote in unless `notices=1`) and `?thread=<root id>` sends one conversation whole (logorch.query);
- `GET /api/term/logs/<stream>/<repo key>?cursor=&level=&by=&q=&page=&long=&all=`: page `page` (1..20, 50 lines) of
  the window at `cursor`, newest first, with "page", "pages", "total", "hidden" (Claude lines over 200 characters, left
  out unless `long=1`), "hidden_progress" (Claude progress lines, out unless `all=1`; rows carry `who`), "older"
  (the next window's cursor + `@<token>`) and "start" (this window's own cursor + `@<token>`, for pages 2..N)
  (`logread.query`).

Like the Terminal endpoints that read: the Terminal login cookie (`termauth.session`) and an own or no `Origin`
(`webterm.origin_ok`, with its `Sec-Fetch-Site` rule) are required, and a due sliding renewal of that cookie
(`termauth.renew`) rides on the answer as on the Terminal tab; any other method answers 405 (do_POST and the
rest never reach this module), so nothing is writable through HTTP: the log files are written only by `ccbridge log`
(logs.py) and by Mast. Stream and key are matched against fixed patterns and file ids against the listing
(logread), never joined to a path from the request. Answers are JSON, `no-store`; the page renders them as text.

A 200 answer carries a strong `ETag` (`send`): a hash of the request's path and query and of the body, so one stream /
key / page never answers another's; `If-None-Match` with it -> 304 without a body (checked only after the cookie and
`Origin` checks above: a request without them never learns or matches a tag); weak comparison (RFC 9110 13.1.2:
a `W/` prefix is ignored) and `*` matches. A body of `webcache.GZIP_MIN` bytes or
more goes out gzipped when `Accept-Encoding` allows it (its own tag, `-gz`; either tag matches)."""
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

from . import logread, termauth, webcache, webterm

PREFIX = "/api/term/logs"
PAGE_RE = re.compile(r"/api/term/logs/(claude|mast|orch)/([0-9a-f]{12}|standalone|all|app)")
PARAMS = {"cursor": 400, "level": 16, "by": 120, "q": 200, "page": 2, "long": 1, "all": 1, "thread": 200, "notices": 1}
PAGE_NO = re.compile(r"[1-9][0-9]?")


def route(h, head=False):
    """Answer a GET / HEAD of `/api/term/logs...` -> True; False for any other path."""
    url = urlsplit(h.path)
    path = url.path
    if path != PREFIX and not path.startswith(PREFIX + "/"):
        return False
    h.term_renew = None                                # per request (keep-alive reuses the handler)
    if not webterm.origin_ok(h):
        webterm.send_json(h, 403, {"error": "forbidden origin"}, head, store=True)
        return True
    sess = termauth.session(h.headers.get("Cookie"), h.port)
    if sess is None:
        webterm.send_json(h, 401, {"error": "locked", "open": termauth.open_cmd()}, head, store=True)
        return True
    h.term_renew = termauth.renew(sess, h.port)        # sliding renewal, as on the Terminal tab (termauth.renew)
    try:
        if path == PREFIX:
            doc = logread.index()
        else:
            m = PAGE_RE.fullmatch(path)
            if not m:
                webterm.send_json(h, 404, {"error": "unknown log"}, head, store=True)
                return True
            try:
                q = parse_qs(url.query, max_num_fields=len(PARAMS) * 2)
            except ValueError:
                q = None
            args = {k: (q.get(k) or [""])[-1] for k in PARAMS} if q is not None else None
            if args is None or set(q) - set(PARAMS) or any(len(v) > PARAMS[k] for k, v in args.items()):
                webterm.send_json(h, 400, {"error": "bad query"}, head, store=True)
                return True
            if not PAGE_NO.fullmatch(args["page"] or "1") or args["long"] not in ("", "0", "1") \
                    or args["all"] not in ("", "0", "1") or args["notices"] not in ("", "0", "1"):
                webterm.send_json(h, 400, {"error": "bad query"}, head, store=True)
                return True
            doc = logread.query(m.group(1), m.group(2), args["cursor"] or None, args["level"], args["by"], args["q"],
                                number=int(args["page"] or 1), long=args["long"] == "1",
                                all_rows=args["all"] == "1", thread=args["thread"],
                                notices=args["notices"] == "1")
    except logread.BadRequest as e:
        webterm.send_json(h, 400 if str(e) in ("bad cursor", "bad level", "bad page", "bad thread") else 404, {"error": str(e)}, head, store=True)
        return True
    except Exception as e:  # noqa: BLE001 - never a traceback page
        webterm.send_json(h, 500, {"error": f"log read failed: {type(e).__name__}"}, head, store=True)
        return True
    send(h, doc, head, url)
    return True


def send(h, doc, head, url):
    """A 200 JSON answer with its strong ETag, 304 on a matching If-None-Match, gzipped when accepted and worth it."""
    raw = json.dumps(doc).encode("utf-8")
    where = f"{url.path}?{url.query}".encode("utf-8", "surrogateescape")
    enc = webcache.Encoded(raw, hashlib.sha256(len(where).to_bytes(4, "big") + where + raw).hexdigest()[:32])
    gz = enc.worth_gzip() and webcache.accepts_gzip(h.headers.get("Accept-Encoding"))
    given = {x.strip().removeprefix("W/") for x in (h.headers.get("If-None-Match") or "").split(",")}
    status = 304 if "*" in given or enc.etag() in given or enc.etag(True) in given else 200
    h.send_response(status)
    if status == 200:
        body = enc.gz() if gz else raw
        h.send_header("Content-Type", webterm.JSON_TYPE)
        h.send_header("Content-Length", str(len(body)))
        if gz:
            h.send_header("Content-Encoding", "gzip")
    h.send_header("ETag", enc.etag(gz))
    h.send_header("Vary", "Accept-Encoding")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    cookie = h.__dict__.pop("term_renew", None)        # a due renewal rides on 200, gzip and 304 alike (route)
    if cookie:
        h.send_header("Set-Cookie", cookie)
    h.end_headers()
    if status == 200 and not head:
        h.wfile.write(body)
