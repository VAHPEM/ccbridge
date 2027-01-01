# -*- coding: utf-8 -*-
"""The run board's read-only API and web files, served by the graph server (`graphserver.Handler` calls `route`).

GET /api/runs.json       Contract B v2 (`webruns.runs_doc`): slots, repos, every run with a task dossier, needs
GET /api/runs-delta.json what changed in runs.json since the version the page holds (`webdelta`)
GET /api/run/<id>.json   <beacon_runs>/<id>/graph.json unchanged (beacon writes it; 404 when it has none yet,
                         413 with a JSON error above `webread.JSON_MAX`); a plan with decision markers: plus
                         `ccbridge_decisions` (`plan_graph`)
GET /api/eureka.json     goals, REQs, ideas (`webeureka.eureka_doc`, docs/design/EUREKA.md Board plan)
GET /api/home.json       what Home shows: plans, needs you, just finished, lanes, queue (`boardfacts.home`)
GET /api/plans.json, /api/plan/<id>.json, /api/task/<id>.json   the Plans page's own facts (`webplans`)
GET /api/map.json        the Map page: web/map.json and its counts, ?range=today|7d|plan&plan=ID (`mapfacts`)
GET /api/machine.json    this machine's numbers, ?range=30m|2h|today|7d (`webmachine`)
GET /api/people.json     per person what they used and got done, ?days=1|7|30 (`people_doc`)
GET /api/machine-live.json   its numbers of the last second, ?since=T (`machine_live`)
GET /                  <web_dir>/index.html          GET /web/<name>   <web_dir>/<name> (html / js / css / svg)
GET /web/vendor/xterm/<f>  <web_dir>/vendor/xterm/<f>, f exactly one of `VENDOR` (the vendored xterm.js build);
                         every other path under /web/vendor/ is 404

runs.json comes from plain file reads only (`webruns`: incremental, no subprocess per request; a file being rewritten
reads as missing: null fields, never a 500). While a tab polls, one background thread builds it (`webwriter`) and a
runs.json or runs-delta request only serves what that thread made; with no poll for a minute the thread stops.
Every /api answer: JSON, no-cache, nosniff, strong ETag (304 on If-None-Match), gzipped when Accept-Encoding allows it
and it is worth it (`webcache.GZIP_MIN`..`GZIP_MAX`), so `Vary: Accept-Encoding`; / and /web/: CSP + nosniff. The runs
answers and index.html say the version of the page's files (`webversion`)."""
import json
import os
import re
import threading
import time
import urllib.parse
from pathlib import Path

from . import (boardpages, boardpeople, boardrows, config, eureka_store, orch_decisions, tasks, webcache, webclicks, webdelta, webeureka, webmachine,
               webparts, webpeople, webplans, webread, webruns, webversion, webwriter)
from .webruns import RUN_ID, read_json, runs_doc  # noqa: F401 - re-exported for callers and tests

WEB_NAME = re.compile(r"[a-z0-9_-]+\.(html|js|css|svg|png)")
TYPES = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
         "css": "text/css; charset=utf-8", "svg": "image/svg+xml", "png": "image/png"}
VENDOR_PREFIX = "/web/vendor/xterm/"
LIVE = "/api/machine-live.json"                    # asked once a second by every open page: never in the log
VENDOR = {"xterm.js": TYPES["js"], "addon-fit.js": TYPES["js"], "xterm.css": TYPES["css"]}
JSON_TYPE = "application/json; charset=utf-8"
# xterm.js (Terminal tab) injects <style> elements (theme, cell size) and sets style="" on cells for 24-bit
# colours: style-src-elem / style-src-attr allow exactly those inline styles, everything else stays 'self';
# scripts stay 'self' only (no inline, no eval). Measured in Chrome, reasons in docs/ARCHITECTURE.md (webapi).
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self' 'unsafe-inline'; "
       "style-src-attr 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
DEFAULT_WEB = Path(__file__).resolve().parent / "web"

ONE = re.compile(r"/api/(?:plan|task|run)/([A-Za-z0-9][A-Za-z0-9._-]{0,127})\.json")
_lock = threading.Lock()
_last = {}                               # (endpoint, person or None: the same for all) -> (its JSON text without "generated", webcache.Encoded)
_runs = {}                               # (runs root, person) -> webcache.Flight


def _stable_body(name, doc, generated):
    """`doc` as JSON with "generated" (its last key) = when its content last changed, so an unchanged board keeps its
    ETag. -> webcache.Encoded, the same one while nothing changed."""
    doc.pop("generated", None)
    text = json.dumps(doc, ensure_ascii=False)
    with _lock:
        last = _last.get(name)
        if last and last[0] == text:
            return last[1]
    sep, at = ", " if doc else "", generated()
    body = webcache.Encoded(f'{text[:-1]}{sep}"generated": {json.dumps(at)}}}'.encode("utf-8"), doc=dict(doc, generated=at) if name[0] == "runs" else None)
    with _lock:
        _last[name] = (text, body)
    return body


def build_runs(root, person):
    """runs.json for `person` built now, encoded. Requests that came while a build ran share the next one (`webcache.Flight`)."""
    with _lock:
        flight = _runs.setdefault((str(root), person), webcache.Flight())

    def build():                              # on the writer's thread too
        with webpeople.viewing(person):
            return _stable_body(("runs", person), webruns.runs_doc(root, person=person), time.time)
    return flight.get(build)


def runs_body(root, person):
    """runs.json for `person`, encoded: the runs writer's last build while it is warm, else built now (`webwriter`)."""
    def now():
        return boardpages.run(lambda: webclicks.look_with(root, person, lambda: build_runs(root, person)), ("runs", str(root), person), boardpages.LOOKS)
    if not webwriter.ENABLED:
        return now()
    return webwriter.writer(root, person, now, lambda body: webdelta.prepare(root, person, body)).body()


def delta_body(root, person, query, full=None):
    """runs-delta.json for a request's query string, encoded; `full`: from this runs.json, not from the one of now."""
    return webdelta.body(root, person, full or runs_body(root, person), urllib.parse.parse_qs(query).get("since", [""])[0])


def _runs_page(root, person, make):
    """`make(body of runs.json)` with `boardpages.answer`: both addresses of runs.json fall back to this person's last body."""
    key = ("runs", str(root), person)

    def now():
        body = runs_body(root, person)
        if tasks.on():
            boardpages.remember(key, body)
        return 200, make(body)

    def off():
        got = boardpages.last(key)
        return got and (make(got[0]), got[1])
    return boardpages.answer(None, now, off)


def eureka_body(root, person=None):
    """eureka.json, encoded: from files the same for every person; the tables leave out what `person` may not see."""
    doc = webeureka.eureka_doc(root)
    now = doc["generated"]
    return _stable_body(("eureka", person if tasks.on() else None), doc, lambda: now)


def home_body(root, person):
    """home.json (`boardfacts.home`) for `person`, encoded; the same bytes (ETag) while its content holds."""
    from . import boardfacts              # late: it reads the runs.json document this module builds
    doc = boardfacts.home(root, person=person)
    now = doc["generated"]
    return _stable_body(("home", person), doc, lambda: now)


def contained(root, *parts):
    """realpath of root/parts when it lies inside realpath(root) (no `..`, no symlink out), else None."""
    base = os.path.realpath(root)
    p = os.path.realpath(os.path.join(base, *parts))
    return p if p.startswith(base + os.sep) else None


def run_graph(root, rid, known=None):
    """-> (status, body bytes) for /api/run/<rid>.json. `known`: its task's document, for a run that this person may see (None: the store is asked)."""
    if not RUN_ID.fullmatch(rid) or rid in (".", ".."):
        return 404, b'{"error": "no such run"}'
    run_dir = contained(config.expand(root), rid)
    if run_dir is None or not os.path.isdir(run_dir):
        return 404, b'{"error": "no such run"}'
    if known is None and boardrows.away(rid):                            # a run of a task on nobody's list here: its graph is a file all the same
        return 404, b'{"error": "no such run"}'
    p = contained(config.expand(root), rid, "graph.json")
    if p is None or os.path.dirname(p) != run_dir or not os.path.isfile(p):
        return 404, b'{"error": "no graph.json yet"}'
    plan = plan_graph(rid, config.expand(root), p, known)     # a plan with markers: graph.json + its badges
    if plan is not None:
        return 200, plan
    try:
        with open(p, "rb") as fh:
            body = fh.read(webread.JSON_MAX + 1)     # never more than the cap in memory per request
    except OSError:
        return 404, b'{"error": "no graph.json yet"}'
    if len(body) > webread.JSON_MAX:
        return 413, json.dumps({"error": f"graph.json is larger than {webread.JSON_MAX} bytes"}).encode()
    return 200, body


# --- decision badges (README "Decision markers"): /api/run/<plan>.json is the plan's graph.json with one more top-level
# key, `ccbridge_decisions`, made from `orch_decisions` (never a second reading of its store):
#   {"steps": {"P3": {"kind": "req"|"no_req"|"build", "req", "state", "verdict", "reason"}},   # done steps too
#    "warnings": {"P5": [{"code": "unmarked"|"req_canceled"|"req_failed", "text"}]},           # open steps only
#    "count": <warnings>}
# No new request per poll (the page already polls this URL). What `tick` shows: a missing or broken decisions.json is
# no markers, and an open plan's not-done steps still get `unmarked` warnings; a run that is no plan, or a plan with
# neither markers nor warnings, gets graph.json unchanged. Cached per run by the (mtime_ns, size, inode) of graph.json,
# decisions.json and the req.json of each REQ the markers name, and the plan being open: an unchanged poll only stats
# them, and the body keeps its ETag (304). Any failure falls back to graph.json unchanged: the plan still renders.
DECISIONS = "ccbridge_decisions"
DEC_CACHE_MAX = 4                       # plans kept (the page shows one, the plans dialog another)
_dec_cache, _dec_lock = {}, threading.Lock()   # run id -> {"dec": stat, "reqs": (REQ ids), "key": full key, "body": Encoded}


def _stat_key(p):
    try:
        st = os.stat(p)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def plan_task(rid, root, known=None):
    """The plan dossier whose beacon run is <root>/<rid> (a plan's run dir is named after its task), else None. `known`: its document."""
    d = known or boardrows.task(rid)
    if not d or d.get("mode") != "plan" or webparts.run_name(d, root) != rid:
        return None
    return tasks.Task(config.tasks_dir() / rid), webparts.task_status(d, None) not in tasks.FINAL


GRAPH_CUT = 1500                        # beacon writes graph.json with each node's rationale cut to this many chars


def full_notes(t):
    """{step: note} from plan `t`'s checklist.md (the notes beacon's graph.json cuts), {} when unreadable."""
    try:
        return {s["id"]: s["note"] for s in
                orch_decisions.split_checklist(t.read("checklist.md"))[1]}
    except Exception:  # noqa: BLE001 - a missing or odd checklist: the cut text stays
        return {}


def _rationale(q, notes):
    """A node's rationale for the warnings: the cut graph text plus, when cut, the step's full checklist note (a step
    added mid-run has none: the cut text stays)."""
    r = q.get("rationale")
    if isinstance(r, str) and len(r) == GRAPH_CUT:
        if notes.get("_") is None:
            notes["_"] = full_notes(notes["t"])
        full = notes["_"].get(q["id"])
        return r + "\n" + full if full else r
    return r


def decisions_field(t, problems, is_open=True):
    """The `ccbridge_decisions` value of plan `t` (`problems`: graph.json's problem nodes; warnings only while the
    plan `is_open`, as `tick`), None with neither markers nor warnings. A rationale graph.json cut at GRAPH_CUT gets
    the step's full note from the plan's checklist.md, read at most once."""
    marks = orch_decisions.read(t)
    cache = {}
    reqs = orch_decisions.load_reqs(cache) if any(e["kind"] == "req" for e in marks.values()) else {}
    steps = {}
    for sid, e in marks.items():
        r = reqs.get(e.get("req")) if e["kind"] == "req" else None
        steps[sid] = {"kind": e["kind"], "req": e.get("req") if e["kind"] == "req" else None,
                      "state": (r.get("state") or "") if r else ("not found" if e["kind"] == "req" else ""),
                      "verdict": (r.get("verdict") or "") if r else "", "reason": e.get("reason") or ""}
    warns = {}
    notes = {"t": t}
    rows = [{"id": q["id"], "title": q.get("title"), "rationale": _rationale(q, notes), "status": q.get("status")}
            for q in problems if isinstance(q.get("id"), str)]
    for sig, line in orch_decisions.plan_warnings(t, rows, cache) if is_open else ():
        _d, _plan, sid, code = sig.rsplit(":", 3)
        warns.setdefault(sid, []).append({"code": code, "text": line})
    if not steps and not warns:
        return None
    return {"steps": steps, "warnings": warns, "count": sum(len(v) for v in warns.values())}


def splice_decisions(raw, value):
    """graph.json bytes (a JSON object) with `DECISIONS: value` first in it."""
    s = raw.lstrip()
    head = json.dumps({DECISIONS: value}, separators=(",", ":")).encode("ascii")[:-1]
    rest = s[1:]
    return head + (rest if rest.lstrip().startswith(b"}") else b"," + rest)


def _req_ids(t):
    return tuple(sorted({e["req"] for e in orch_decisions.read(t).values() if e["kind"] == "req" and e.get("req")}))


def plan_graph(rid, root, path, known=None):
    """-> a `webcache.Encoded` for /api/run/<rid>.json when `rid` is a plan with markers, else None (the caller
    serves graph.json as it is, its size cap and errors included)."""
    try:
        return _plan_graph(rid, root, path, known)
    except Exception:  # noqa: BLE001 - a badge never breaks the plan view
        return None


def _plan_graph(rid, root, path, known=None):
    pt = plan_task(rid, root, known)
    if pt is None:
        return None
    t, is_open = pt
    # None: no markers (tick's rule), warnings still made; store on: one stamp for the row, its markers and its texts
    dec = t.stamp() if tasks.on() else _stat_key(t.p("decisions.json"))
    gst = _stat_key(path)
    if gst is None or gst[1] > webread.JSON_MAX:
        return None
    with _dec_lock:
        hit = _dec_cache.get(rid)
    ids = hit["reqs"] if hit and hit["dec"] == dec else (_req_ids(t) if dec else ())
    key = (gst, dec, t.read("checklist.md") if tasks.on() else _stat_key(t.p("checklist.md")), is_open,
           eureka_store.stamps(ids) if tasks.on() else tuple(_stat_key(eureka_store.req_dir(i) / "req.json") for i in ids))
    if hit and hit["key"] == key:
        return hit["body"]
    with open(path, "rb") as fh:
        st = os.fstat(fh.fileno())               # the key of the bytes read, even when the file was replaced since
        raw = fh.read(webread.JSON_MAX + 1)
    if len(raw) > webread.JSON_MAX:
        return None
    g = json.loads(raw.decode("utf-8"))
    if not isinstance(g, dict):
        return None
    value = decisions_field(t, webread.problems(g), is_open)
    body = webcache.Encoded(splice_decisions(raw, value) if value else raw)
    key = ((st.st_mtime_ns, st.st_size, st.st_ino),) + key[1:]
    with _dec_lock:
        _dec_cache.pop(rid, None)
        _dec_cache[rid] = {"dec": dec, "reqs": ids, "key": key, "body": body}
        while len(_dec_cache) > DEC_CACHE_MAX:
            _dec_cache.pop(next(iter(_dec_cache)))
    return body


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


def _version(web):
    return webversion.of(web, WEB_NAME.fullmatch, VENDOR)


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
    if status == 200 and not dict(headers).get(boardpages.AS_OF) and (inm.strip() == "*" or enc.etag() in given or enc.etag(True) in given):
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
    if "Cache-Control" not in dict(headers):
        h.send_header("Cache-Control", "no-cache")
    h.send_header("X-Content-Type-Options", "nosniff")
    for k, v in headers:
        h.send_header(k, v)
    h.end_headers()
    if not head and status != 304:
        h.wfile.write(body)


def _page(root, address, make, ahead=None):
    """(status, body, more headers) of a page that asks the store: made on the page thread, kept for an outage; `ahead`: for this person before it asks."""
    key = (str(root), address)
    return boardpages.answer(key, lambda: boardpages.ahead(root, address, ahead, make) if ahead else boardpages.run(make, key))


def route(h, person, head=False):
    """`_route`, with the store's answers for `person`."""
    with webpeople.viewing(person):
        return _route(h, person, head)


def _route(h, person, head):
    """Answer `person` on `h` (a graphserver.Handler) when its path is the API, `/` or `/web/...`.
    -> True when answered, False for every other path (served as static beacon_runs)."""
    path, query = h.path.split("?", 1)[0].split("#", 1)[0], h.path.partition("?")[2].partition("#")[0]
    root, web = h.directory, getattr(h, "web_dir", None) or str(DEFAULT_WEB)
    if path in ("/api/runs.json", "/api/runs-delta.json", "/api/eureka.json", "/api/home.json"):
        try:
            if path == "/api/runs-delta.json":
                st, body, more = _runs_page(root, person, lambda full: delta_body(root, person, query, full))
            elif path == "/api/runs.json":
                st, body, more = _runs_page(root, person, lambda full: full)
            else:
                st, body, more = _page(root, path, lambda: (200, (eureka_body if path == "/api/eureka.json" else home_body)(root, person)), person)
        except Exception as e:  # noqa: BLE001 - never a traceback page: the board shows the error
            body, st, more = json.dumps({"error": f"{path[5:]} failed: {type(e).__name__}"}).encode(), 500, ()
        if path.startswith("/api/runs"):             # every page polls it: is what it was loaded from still served?
            more = (*more, (webversion.HEADER, _version(web)))
        _send(h, st, body, JSON_TYPE, more, head)
        return True
    one = ONE.fullmatch(path)
    if one or webplans.PATH.fullmatch(path):       # one task's, plan's or run's page: a click
        st, body, more = webclicks.answer(root, path, person, one.group(1)) if one else _page(root, path, lambda: webplans.answer(root, path, person), person)
        _send(h, st, body, JSON_TYPE, more, head)
        return True
    if path == "/api/map.json":                    # the Map page (mapfacts)
        try:
            st, body, more = webclicks.map_page(root, path, query, web, person)
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a broken config too: the page shows the error
            st, body, more = 500, json.dumps({"error": f"map.json failed: {type(e).__name__}"}).encode(), ()
        _send(h, st, body, JSON_TYPE, more, head)
        return True
    if path == "/api/machine.json":                # the Machine page's numbers (webmachine)
        try:
            st, body = webmachine.body(h.path.partition("?")[2].partition("#")[0])
            body = body if st != 200 or boardpeople.admin(person) else webmachine.only_seen(body)
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a broken config too: the page shows the error
            st, body = 500, json.dumps({"error": f"machine.json failed: {type(e).__name__}"}).encode()
        _send(h, st, body, JSON_TYPE, (), head)
        return True
    if path == "/api/people.json":                 # the People page (people_doc): who sees whom is decided there
        from . import people_doc
        try:
            st, body, more = people_doc.page(root, person, query, _page)
        except (Exception, SystemExit) as e:  # noqa: BLE001 - as above
            st, body, more = 500, json.dumps({"error": f"people.json failed: {type(e).__name__}"}).encode(), ()
        _send(h, st, body, JSON_TYPE, more, head)
        return True
    if path == LIVE:                               # the numbers of the last second (machine_live)
        from . import machine_live                # late: it imports webmachine
        try:
            st, body = machine_live.body(h.path.partition("?")[2].partition("#")[0])
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the page then says that nothing is live
            st, body = 500, json.dumps({"error": f"machine-live.json failed: {type(e).__name__}"}).encode()
        _send(h, st, body, JSON_TYPE, (), head)
        return True
    if path.startswith("/api/run/") and path.endswith(".json"):       # `ONE` has every name a run can have
        _send(h, 404, b'{"error": "no such run"}', JSON_TYPE, ((boardpages.STATE, "ok"),) if tasks.on() else (), head)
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
        name = "index.html" if path == "/" else path[len("/web/"):]
        stamp = _version(web) if name == "index.html" else ""    # before the read: a change in between is then noticed
        st, body, ctype = web_file(web, name)
        if st == 200:
            body = webversion.stamp(body, stamp)
        _send(h, st, body, ctype, (("Content-Security-Policy", CSP),), head)
        return True
    return False
