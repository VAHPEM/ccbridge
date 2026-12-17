# -*- coding: utf-8 -*-
"""The Terminal tab's endpoints (Contract A), mounted on the board server (`graphserver.Handler` calls `route` for
every `/api/term/...` path after its loopback-Host check).

GET  /api/term/repos                     public: {"repos": [{"key", "name", "path"}]}: board repos (`webruns.repo_paths`
                                         order), then `termrepos.extra_repos()`; existing directories only; key =
                                         sha256 of the real path [:12] (one per path, F3), name = basename; plus
                                         `created_ts` (registry) and `rename` (any repo): `termrepos.page_fields`
POST /api/term/login {"secret"}          Origin REQUIRED and own: the secret of `termauth` (from the page's URL
                                         fragment) -> 200 + Set-Cookie `ccb_term_<port>` (64 random hex, never
                                         derived from the secret); wrong: 403
GET  /api/term/token                     cookie + token rule: {"token"}; no-store
GET  /api/term/panes?repo=K              cookie + Origin rule + X-CCB-Token: `termsess.listed` panes (0-6 until
                                         forgotten; else pane 1): kind / state / exit code; a claude pane also
                                         model / effort (`termsess.prefs`), context_tokens / tokens_today (usage);
                                         + `repos_version` (also on its 404): `termpoll`
POST /api/term/start {"repo","pane","fresh"}   cookie + Origin rule + X-CCB-Token: `termsess.start` (idempotent);
                                         pane above PAGE_MAX (3): 400 (stop / close 0..6); pane 7: 403
POST /api/term/stop|close {"repo","pane"} same rules: `termsess.stop` (whole tree) | `termsess.forget`
                                         (the repo's last Claude pane: 400, `termclose`)
POST /api/term/prefs {"repo","pane","model","effort"}  same rules; claude pane: `termsess.set_prefs` (null = default)
POST /api/term/eureka {"repo","op"}      same rules: open / close / restart pane 7 / e:<owner>; GET /api/term/eurekas
GET|POST /api/term/control {"action"}    same rules: Stop all / Restart all, ?preview=, orphans (`webterm_control`)
GET|POST /api/term/overview {"op"}       same rules: the Overview pane "ov" (`webterm_overview`)
POST /api/term/repos/new {}              same rules: `termrepos.create()` -> {"key","name","path"}; 501 without it
POST /api/term/repos/delete {"repo", "confirm"?}  same rules: `termdelete.web_delete`: no confirm -> preview
                                         {name, path, dirty, refusal, history}; confirm (the folder's name) -> to the Trash
POST /api/term/repos/forget {"path", "confirm"?}  same rules: `termforget.web_forget`: the task history of a gone
                                         folder to the Trash (preview {name, path, unlisted, history, refusal})
GET  /api/term/ws?repo=K&pane=N          WebSocket; cookie + Origin REQUIRED and own (no token in the URL: a URL
                                         is logged); size in force, replay, live output, exit; pane also a live e:<owner>

Cookie (review R1 F1, R2 A02): every endpoint but repos / login answers 401 {"error": "locked"} without the cookie of
a live login on this port (`termauth.session`, re-read per request: rotate / logout lock every cookie out at once;
an open WebSocket re-checks its login every REVOKE_CHECK s and before each input, closing 1008: R2 A05), on top of the
header rules, which stop only browsers. Origin rule: no Origin header, or exactly `http://127.0.0.1:<port>` /
`http://localhost:<port>` (remote: `webremote`); and Sec-Fetch-Site absent, `same-origin` or `none`. Token rule: the Origin rule, but
without an Origin header Sec-Fetch-Site must be present and `same-origin` (a same-origin GET fetch sends no Origin).
Secrets, cookies and tokens compared in constant time (`hmac.compare_digest`). No CORS header is ever sent, so a
page on another site can neither read the token nor send the token header (a custom header needs a preflight it
never gets). Repo keys only from the repo list (else 404), pane only 0..7 (else 400; 7 / e: = Eureka: WebSocket only).
Timeouts (R1 F9): `graphserver.Handler.timeout` ends a stalled request; an upgraded socket gets `ws_io_timeout()` (>=
2 pings) and the `termws` keepalive (ping every PING_EVERY s, close 1001 after IDLE_TIMEOUT s without a frame).
Errors: JSON {"error"} with 400 / 401 / 403 / 404 / 405 / 413."""
import hmac
import json
import os
import threading
from urllib.parse import parse_qs, urlsplit

from . import (termauth, termclose, termframe, termpoll, termsess, termguard, termws, webremote, webruns,
               webterm_eurekas)

JSON_TYPE = "application/json; charset=utf-8"
BODY_MAX = 4096
REVOKE_CHECK = 1.0                # s between an open WebSocket's login re-checks (R2 A05)
ENDPOINTS = {"/api/term/ws": "GET", "/api/term/prefs": "POST", "/api/term/panes": "GET", "/api/term/repos/new": "POST",
             "/api/term/start": "POST", "/api/term/login": "POST", "/api/term/token": "GET", "/api/term/close": "POST",
             "/api/term/repos/delete": "POST", "/api/term/repos/forget": "POST", "/api/term/control": "GET, POST",
             "/api/term/repos": "GET", "/api/term/stop": "POST", "/api/term/eureka": "POST", "/api/term/eurekas": "GET",
             "/api/term/overview": "GET, POST"}
PAGE_MAX = 3                      # the page's highest pane (term.js MAX_SHOWN): start refuses above it


def ws_io_timeout():
    """Per blocking operation on an upgraded socket: >= two ping intervals (a live browser never times out)."""
    return max(termws.SEND_TIMEOUT, 2 * termws.PING_EVERY)


def termrepos_mod():
    """`ccbridge.termrepos` (Contract C, a parallel task), or None while it is missing or does not import."""
    try:
        return __import__("ccbridge.termrepos", fromlist=["x"])
    except Exception:  # noqa: BLE001 - ImportError, SyntaxError, ...: all mean "not there yet"
        return None


def repo_key(path):
    return termguard.repo_key(path)


def send_json(h, status, doc, head=False, store=False, cookie=None):
    body = json.dumps(doc).encode("utf-8")
    cookie = cookie or h.__dict__.pop("term_renew", None)    # a due sliding renewal rides on this answer (route)
    h.send_response(status)
    if cookie:
        h.send_header("Set-Cookie", cookie)
    h.send_header("Content-Type", JSON_TYPE)
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store" if store else "no-cache")
    h.send_header("X-Content-Type-Options", "nosniff")
    if status == 405:
        h.send_header("Allow", ENDPOINTS.get(h.path.split("?", 1)[0], "GET"))
    h.end_headers()
    if not head:
        h.wfile.write(body)


def origin_ok(h, required=False):
    origin = h.headers.get("Origin")
    if origin is None:
        if required:
            return False
    elif origin not in webremote.origins(h):           # remote (Tailscale Serve): https://<remote_host> only
        return False
    return h.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")


def token_origin_ok(h):
    """The token's rule: the Origin rule, and no "no Origin, no Sec-Fetch-Site = allowed" shortcut."""
    if h.headers.get("Origin") is None and h.headers.get("Sec-Fetch-Site") != "same-origin":
        return False
    return origin_ok(h)


def token_ok(h, given):
    want = getattr(h, "term_token", "") or ""
    return bool(want) and isinstance(given, str) and hmac.compare_digest(given.encode(), want.encode())


def repos(root):
    """The board's repositories whose path is an existing directory (`webruns.listed_repos`: a project's newest
    listable path or its moved repo's registered one, then the registry's other repos), one entry per distinct real
    path: key = sha256(real path)[:12] (opaque, R1 F3: two repos named alike never share panes), name =
    the basename (display only), plus its `termrepos.page_fields`. Every Terminal request looks its repo up here
    (`repo_path`), so it must be cheap: `webruns.repo_paths` reads only the task.json files that changed."""
    out, extra, mod = {}, [], termrepos_mod()
    if mod is not None:
        try:
            extra = [x for x in mod.extra_repos() if isinstance(x, dict) and isinstance(x.get("path"), str)]
        except Exception:  # noqa: BLE001 - a broken extra list never hides the board's repos
            extra = []
    rows = {}                                                 # key -> its registry rows, board-listed repos too
    for x in extra:
        rows.setdefault(repo_key(x["path"]), []).append(x)
    for _, path, ok, _ in webruns.listed_repos(webruns.repo_paths(root), extra):   # the Repositories tab's list too
        if not ok:                                            # folder gone: on the Repositories tab alone
            continue
        key = repo_key(path)
        if key not in out:
            out[key] = {"key": key, "name": os.path.basename(os.path.normpath(path)) or path, "path": path}
    for key, e in out.items() if mod is not None else ():
        e.update(mod.page_fields(e["path"], rows.get(key, [])))
    return list(out.values())


def repo_path(h, key):
    if not isinstance(key, str):
        return None
    return next((r["path"] for r in repos(h.directory) if r["key"] == key), None)


def pane_of(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, str) and v.isdigit() and len(v) == 1:
        v = int(v)
    return v if isinstance(v, int) and v in termsess.PANES else None


def read_body(h):
    """-> the JSON object in the request body, or (status, reason) when it is not one."""
    try:
        n = int(h.headers.get("Content-Length") or "")
    except ValueError:
        return 400, "Content-Length required"
    if n < 0:
        return 400, "bad Content-Length"
    if n > BODY_MAX:
        return 413, "body too large"
    try:
        doc = json.loads(h.rfile.read(n).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 400, "body is not JSON"
    return doc if isinstance(doc, dict) else (400, "body must be a JSON object")


def route(h, method, head=False):
    """Answer an `/api/term/...` request -> True; False for any other path (the caller goes on as before)."""
    url = urlsplit(h.path)
    path = url.path
    if not path.startswith("/api/term/"):
        return False
    h.term_renew = None                                # per request (keep-alive reuses the handler)
    if method == "POST":
        h.close_connection = True
    if path not in ENDPOINTS:
        if method == "POST":
            return False                               # 405 like every other POST
        send_json(h, 404, {"error": "unknown endpoint"}, head)
        return True
    if method not in ENDPOINTS[path].split(", ") or head:
        send_json(h, 405, {"error": "method not allowed"}, head)
        return True
    q = parse_qs(url.query)
    one = lambda k: (q.get(k) or [None])[-1]   # noqa: E731
    if path == "/api/term/repos":
        try:
            send_json(h, 200, {"repos": repos(h.directory)})
        except Exception as e:  # noqa: BLE001 - never a traceback page
            send_json(h, 500, {"error": f"repos failed: {type(e).__name__}"})
        return True
    if path == "/api/term/login":
        return login(h)
    ok = token_origin_ok(h) if path == "/api/term/token" else origin_ok(h, required=path == "/api/term/ws")
    if not ok:
        send_json(h, 403, {"error": "forbidden origin"}, store=True)
        return True
    sess = termauth.session(h.headers.get("Cookie"), h.port)
    if sess is None:
        send_json(h, 401, {"error": "locked", "open": termauth.open_cmd()}, store=True)
        return True
    h.term_renew = termauth.renew(sess, h.port) if path != "/api/term/ws" else None   # sliding renewal (termauth)
    if path == "/api/term/token":
        if not getattr(h, "term_token", ""):
            send_json(h, 403, {"error": "terminal disabled"}, store=True)
        else:
            send_json(h, 200, {"token": h.term_token}, store=True)
        return True
    if path == "/api/term/ws":                      # cookie + own Origin; the token never in a URL
        return websocket(h, one("repo"), one("pane"), sess)
    if not token_ok(h, h.headers.get("X-CCB-Token")):
        send_json(h, 403, {"error": "bad token"})
        return True
    if path == "/api/term/panes":                      # + repos_version (the page's live repo list): termpoll
        rows = repos(h.directory)
        send_json(h, *(termpoll.markers_answer(rows) if one("markers") == "1" and not one("repo") else
                       termpoll.panes_answer(one("repo"), {r["key"]: r["path"] for r in rows}.get, rows)))
        return True
    if path in ("/api/term/control", "/api/term/eurekas", "/api/term/overview"):   # webterm_<name> (Stop all, ...)
        return __import__("ccbridge.webterm_" + path[len("/api/term/"):], fromlist=["x"]).route(h, method)
    doc = read_body(h)
    if isinstance(doc, tuple):
        send_json(h, doc[0], {"error": doc[1]})
        return True
    if path == "/api/term/repos/new":
        return new_repo(h)
    if path == "/api/term/repos/delete":            # the handler lives in termdelete (this file's 450-line cap)
        return __import__("ccbridge.termdelete", fromlist=["x"]).web_delete(h, doc, repo_path(h, doc.get("repo")))
    if path == "/api/term/repos/forget":            # history of a gone folder (termforget)
        return __import__("ccbridge.termforget", fromlist=["x"]).web_forget(h, doc)
    if path == "/api/term/eureka":                  # ccbridge opens / closes / restarts pane 7 (webterm_eureka)
        return __import__("ccbridge.webterm_eureka", fromlist=["x"]).post(h, doc)
    return pane_post(h, path, doc)


def pane_post(h, path, doc):
    """POST start / stop / close / prefs {"repo", "pane", ...}."""
    pane, key = pane_of(doc.get("pane")), doc.get("repo")
    if not isinstance(key, str) or not key or pane is None or not isinstance(doc.get("fresh", False), bool):
        send_json(h, 400, {"error": "repo (string) and pane (0..7) required"})
        return True
    if pane == termsess.EUREKA_PANE:                       # opened and closed by ccbridge only (/api/term/eureka)
        send_json(h, 403, {"error": f"pane {pane} is the Eureka pane: opened and closed by ccbridge"})
        return True
    if path == "/api/term/start" and pane > PAGE_MAX:     # review R3 F8: the page shows panes 0..3 only
        send_json(h, 400, {"error": f"pane {pane}: the Terminal tab starts panes 0..{PAGE_MAX} only"})
        return True
    choice = {k: doc.get(k) for k in ("model", "effort")}
    if path == "/api/term/prefs" and (termsess.kind(pane) != "claude" or
                                      not all(v is None or isinstance(v, str) for v in choice.values())):
        send_json(h, 400, {"error": "a Claude Code pane and model / effort (string or null) required"})
        return True
    rp = repo_path(h, key)
    if rp is None:
        send_json(h, 404, {"error": "unknown repo"})
        return True
    from . import termrestart                              # (it imports the launcher)
    try:
        if path == "/api/term/prefs":
            send_json(h, 200, dict(termsess.set_prefs(key, pane, **choice), pane=pane))
            return True
        if path == "/api/term/start":
            state = termrestart.page_start(key, rp, pane, fresh=doc.get("fresh", False))
        elif path == "/api/term/close":
            state = termsess.forget(key, pane)
        else:
            state = termrestart.page_stop(key, pane)
    except termclose.LastPane as e:                        # nothing changed
        send_json(h, 400, {"error": str(e)})
        return True
    except ValueError as e:
        send_json(h, 400 if path == "/api/term/prefs" else 500, {"error": f"{type(e).__name__}: {e}"[:300]})
        return True
    except (termsess.TermError, OSError) as e:
        send_json(h, 500, {"error": f"{type(e).__name__}: {e}"[:300]})
        return True
    send_json(h, 200, {"pane": pane, "state": state})
    return True


def new_repo(h):
    """POST /api/term/repos/new: `termrepos.create()` -> 200 {"key", "name", "path"}; 501 while it is missing."""
    mod = termrepos_mod()
    if mod is None:
        send_json(h, 501, {"error": "termrepos missing"})
        return True
    try:
        made = mod.create()
        path = made["path"]
        if not isinstance(path, str) or not os.path.isdir(path):
            raise ValueError(f"created repository is not a directory: {path!r}")
    except (ValueError, KeyError, TypeError, OSError) as e:
        send_json(h, 400 if isinstance(e, ValueError) else 500, {"error": f"{type(e).__name__}: {e}"[:300]})
        return True
    send_json(h, 200, {"key": repo_key(path), "name": str(made.get("name") or os.path.basename(path)), "path": path})
    return True


def login(h):
    """POST /api/term/login {"secret"}: own Origin required (no login CSRF), the secret -> the cookie."""
    if not origin_ok(h, required=True):
        send_json(h, 403, {"error": "forbidden origin"}, store=True)
        return True
    doc = read_body(h)
    if isinstance(doc, tuple):
        send_json(h, doc[0], {"error": doc[1]}, store=True)
        return True
    cookie = termauth.login_cookie(doc.get("secret"), h.port)
    if not cookie:
        send_json(h, 403, {"error": "bad secret"}, store=True)
        return True
    send_json(h, 200, {"ok": True}, store=True, cookie=cookie)
    return True


def websocket(h, key, pane_s, sess=None):
    pane = webterm_eurekas.ws_pane(h, key, pane_s)          # 0..7, a live `e:<owner>` of this repo, or "ov"
    if not key or pane is None:
        send_json(h, 400, {"error": "repo and pane (0..7, a live e:<owner> or ov) required"})
        return True
    if pane != "ov" and repo_path(h, key) is None:          # "ov": its own key only (ws_pane), no repo of the list
        send_json(h, 404, {"error": "unknown repo"})
        return True
    err = termws.handshake_error(h.headers)
    if err:
        send_json(h, err[0], {"error": err[1]})
        return True
    h.close_connection, h.protocol_version = True, "HTTP/1.1"   # RFC 6455: WebKit refuses "HTTP/1.0 101" (Serve relays it)
    h.send_response(101, "Switching Protocols")
    h.send_header("Upgrade", "websocket")
    h.send_header("Connection", "Upgrade")
    h.send_header("Sec-WebSocket-Accept", termws.accept_key(h.headers["Sec-WebSocket-Key"].strip()))
    h.end_headers()
    h.wfile.flush()
    termws.set_timeouts(h.connection, ws_io_timeout())       # R1 F9: no blocking op on it waits forever
    ws = termws.WebSocket(h.rfile, h.wfile)
    ws.start_keepalive(h.connection, every=termws.PING_EVERY, idle=termws.IDLE_TIMEOUT)
    try:
        bridge(h, ws, key, pane, lambda: termauth.still_valid(sess, h.port))
    finally:
        ws.close(1000)                                       # ends the keepalive thread too
    return True


def _exit_frame(ws, st):
    try:
        ws.send_text(json.dumps({"type": "exit", "code": st.get("exit_code")}))
    except termws.Closed:
        pass


def bridge(h, ws, key, pane, logged_in=lambda: True):
    """Pump the pane's host <-> the WebSocket until either side ends, or the login ends (`logged_in()` false: close
    1008, checked every REVOKE_CHECK s and before each input)."""
    from . import ptyhost
    conn = termsess.attach(key, pane)
    if conn is None:                                  # not running: what it left, its end, then close
        try:          # its last screen, input modes off, at the size it was drawn (size text frames between)
            for part in termframe.stopped_view(key, pane):
                ws.send_text(part) if isinstance(part, str) else ws.send_binary(part)
        except termws.Closed:
            pass
        _exit_frame(ws, termsess.status(key, pane))
        ws.close(1000)
        return
    done = threading.Event()

    def host_to_ws():
        rd, ended = ptyhost.MsgReader(), False
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                for kind, payload in rd.feed(data):
                    if kind == b"o":
                        ws.send_binary(payload)
                    elif kind == b"s":            # the PTY size in force (ptyhost, G-16 J): every viewer follows it
                        ws.send_text(payload.decode())
                    elif kind == b"x":
                        try:
                            code = json.loads(payload).get("code")
                        except ValueError:
                            code = None
                        ws.send_text(json.dumps({"type": "exit", "code": code}))
                        ended = True
            st = {} if ended else termsess.status(key, pane)
            if st and st["state"] != "running":   # the host ended before its exit message reached us
                _exit_frame(ws, st)               # (still running: this client was dropped, no exit)
        except (OSError, ValueError, termws.Closed):
            pass
        finally:
            done.set()
            ws.close(1000)
            _shutdown(h.connection)               # wakes the reader below

    def revoked():
        if logged_in():
            return False
        ws.close(1008, "logged out")
        done.set()
        _shutdown(h.connection)
        _shutdown(conn)
        return True

    def watch():
        while not done.wait(REVOKE_CHECK) and not revoked():
            pass
    t = threading.Thread(target=host_to_ws, daemon=True)
    t.start()
    threading.Thread(target=watch, daemon=True).start()
    try:
        while not done.is_set():
            msg = ws.recv()
            if msg is None or revoked():
                break
            if msg[0] != "text":
                continue
            try:
                d = json.loads(msg[1])
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if d.get("type") == "input" and isinstance(d.get("data"), str):
                ptyhost.send_msg(conn, b"i", d["data"].encode("utf-8", "replace"))
            elif d.get("type") == "resize":
                c, r = d.get("cols"), d.get("rows")
                if all(isinstance(x, int) and not isinstance(x, bool) and 2 <= x <= 1000 for x in (c, r)):
                    ptyhost.send_msg(conn, b"r", json.dumps({"cols": c, "rows": r}).encode())
    except OSError:
        pass
    finally:
        _shutdown(conn)
        t.join(5)
        conn.close()


_shutdown = termws._shutdown
