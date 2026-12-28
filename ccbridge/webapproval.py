# -*- coding: utf-8 -*-
"""The administrator's click (docs/design/STORE.md 3.2, "Approvals, as built"): the one way in to `store_approvals.put`. Answered by the board alone
(`boardforward`), never by a terminal server.

GET  /api/term/approvals                    -> {"admin", "rows": [row], "error"?}: `approvals.pending`; who is not the administrator sees of each only what and whose
GET  /api/term/approvals?what=W&version=V   -> {"what", "version", "patch", "cut"}: the whole change, for the administrator
POST /api/term/approvals {"what", "version"} -> 200 {"what", "version", "state"}; 409: that very version does not wait (any more), nothing was written

A POST is taken only when all of this holds, else 401 or 403 and nothing is written: the page is the window's own; the login lives; no pane, job, background
run or Claude Code is above the process that sends it (`webask.refusal`); its person is the administrator; and the login is the one that the administrator's own window
made for itself, sent from that window's process (`termauth.may_approve`: a copy, a dialled client's or another window's login is refused).
What the window cannot show (`approvals.patch` fails) cannot be approved either: 409.
**This keeps order, it is no wall**, until the core has its own account (STORE.md, step 11). A program of the same Linux account that is under no pane or job can add a
login record of its own to `term/logins.json`, for its own process, and is taken for the window; or it reads the store's password and does the INSERT into `approvals`
itself. Step 11 ends both. A program that takes over the window's process is not told from it, then neither."""
from urllib.parse import parse_qs, urlsplit

from . import approvals, boardsock, orch_ident, store, store_approvals, termauth, webask, webpeople

PATH = "/api/term/approvals"
KEYS = ("kind", "what", "version", "task", "whose", "repo", "more", "since")


def _row(x, admin):
    if not admin:
        return {k: x[k] for k in ("kind", "what", "task", "whose", "repo")}
    return {**{k: x[k] for k in KEYS}, **{k: webask.shown(x[k]) for k in ("title", "review", "why")}, "files": [webask.shown(f) for f in x["files"]]}


def _refused(h, person, login):
    """Why this request may not approve, None: it may."""
    try:
        pid = boardsock.peer(h.connection)[0]
        why = webask.refusal(pid)
    except OSError:
        pid, why = 0, webask.UNKNOWN
    if why:
        return why.replace("only Ve answers a question", "only the administrator approves, in their own window")
    if person != orch_ident.FIRST:
        return "only the administrator approves"
    if not termauth.may_approve(login, pid):
        return "only the window that the administrator opened themselves approves (not one from a pane, another machine or a copied login)"
    return None


def route(h, method, person, head=False):
    """Answer `person`'s request to PATH -> True."""
    from . import webterm
    h.close_connection = True

    def say(status, doc):
        webterm.send_json(h, status, doc, head, store=True)
        return True
    if method not in ("GET", "POST"):
        return say(405, {"error": "method not allowed"})
    if not webask._own_page(h):
        return say(403, {"error": "refused: this request comes from another page"})
    login = h.headers.get(boardsock.LOGIN)
    if not termauth.still_valid(login):
        return say(401, {"error": "locked"})
    if method == "GET":
        return _get(h, person, say)
    if why := _refused(h, person, login):
        return say(403, {"error": f"refused: {why}. Nothing was approved."})
    doc = webask._json(h)
    if isinstance(doc, tuple):
        return say(doc[0], {"error": doc[1]})
    what, version = doc.get("what"), doc.get("version")
    if not isinstance(what, str) or not store_approvals.whole(version):
        return say(400, {"error": "what (string) and version (a whole commit) required"})
    termauth.renew(login)
    try:
        x = approvals.item(what, version)
        if x is None:
            return say(409, {"error": f"{webask.shown(what)[:200]} at {version[:12]} does not wait for an approval now: the list changed. Nothing was approved."})
        try:
            approvals.patch(x)
        except Exception as e:  # noqa: BLE001 - nobody can have read it here
            return say(409, {"error": f"the change cannot be shown ({type(e).__name__}), so it cannot be approved. Nothing was approved."})
        new = store_approvals.put(what, version, person)
    except store.StoreError as e:
        return say(409, {"error": f"{e}. Nothing was approved."})
    except Exception as e:  # noqa: BLE001 - said on the page
        return say(500, {"error": f"nothing was approved: {type(e).__name__}"})
    say(200, {"what": what, "version": version, "state": "approved" if new else "approved before"})
    _go_on()
    return True


def _go_on():
    """The queue goes on at once; if this fails the next tick starts it."""
    from . import mergeq
    try:
        mergeq.ensure_all()
    except Exception as e:  # noqa: BLE001
        print(f"approvals: the queue goes on at the next tick: {type(e).__name__}: {e}", flush=True)


def _get(h, person, say):
    q, admin = parse_qs(urlsplit(h.path).query), person == orch_ident.FIRST
    try:
        with webpeople.viewing(person):                         # of nobody else's private repository
            rows = approvals.pending()
        if not q:
            return say(200, {"admin": admin, "rows": [_row(x, admin) for x in rows]})
        if not admin:
            return say(403, {"error": "only the administrator sees the change here"})
        what, version = (q.get("what") or [""])[0], (q.get("version") or [""])[0]
        x = approvals.item(what, version, rows)
        if x is None:
            return say(409, {"error": "this version does not wait any more: the list changed"})
        text, cut = approvals.patch(x)
        return say(200, {"what": what, "version": version, "patch": webask.shown(text), "cut": cut})
    except store.StoreError as e:
        return say(200 if not q else 409, {"admin": admin, "rows": [], "error": str(e)})
    except Exception as e:  # noqa: BLE001
        return say(500, {"error": f"what waits cannot be read: {type(e).__name__}"})
