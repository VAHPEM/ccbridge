# -*- coding: utf-8 -*-
"""What the board cannot judge itself when the core has an account of its own (docs/design/STORE.md 5.1): the logins lie in each person's home, and a
process of another account shows the core no environment. So the board asks the **caller's own** terminal server (`refused` -> `here`): is this login
good, and may the process at the other end of the board's socket act for its person (`webask.refusal`)? With one account the board looks itself.

And the other way round: what only the core can do for the administrator, whose account has no password of the store any more. `send` (a command of
theirs) brings it to the board, `order` does it there: "pause this person" and the worker slots. Everything else of `/api/term/control` acts in a home
and is that person's terminal server's (`boardforward`). Standard library only."""
import io
import json
from urllib.parse import parse_qs, urlsplit

from . import boardpeople, boardsock, corehome, orch_base, orch_ident, termauth

PATH = "/api/term/vouch"            # the board's question to a terminal server; no page's address
ORDERS = ("person-pause", "person-continue", "share")
LIMIT = 20.0                        # s for one answer
NOT_WINDOW = "only the window that the administrator opened themselves approves (not one from a pane, another machine or a copied login)"
AWAY = "Your terminal server does not answer, and it alone knows whether this login is yours: nothing was changed."


# --- is it them? ----------------------------------------------------------------------------------------------------------
def _look(login, pid, approves=False):
    """None: good; else (status, why). `approves`: is it also the administrator's own window (`termauth.may_approve`)?"""
    from . import webask
    if not termauth.still_valid(login):
        return 401, "locked"
    if pid is not None and (why := webask.refusal(pid)):
        return 403, f"refused: {why}"
    if approves and not termauth.may_approve(login, pid):
        return 403, f"refused: {NOT_WINDOW}"
    termauth.renew(login)
    return None


def refused(person, login, pid=None, approves=False):
    """May the holder of `login` act for `person`; `pid`: and this process, too; `approves`: and is it the window that approves? None: yes; else (status, why)."""
    if not corehome.is_core():
        return _look(login, pid, approves)
    from . import term_start
    at = boardpeople.terminal(person)
    try:
        if at is None:
            return 503, AWAY
        ask = "" if pid is None else f"?pid={pid:d}" + ("&approves=1" if approves else "")
        st, _, body = boardsock.request("GET", PATH + ask, headers={boardsock.PERSON: person}, login=login,
                                        timeout=LIMIT, connect=lambda: term_start.reach(at, LIMIT))
        doc = json.loads(body)
        if st == 200 and doc == ({"good": person, "approves": True} if approves else {"good": person}):       # an earlier version does not know the question
            return None
        return (st, str(doc["error"])[:300]) if st in (401, 403) else (503, AWAY)
    except (OSError, ValueError, KeyError, TypeError, boardsock.NotOwn):
        return 503, AWAY


def answer(person, login, doc):
    """In the core: an answer to a question, whose sender `refused` let through, goes to `person`'s terminal server, which has the queue. -> (status, JSON)"""
    from . import term_start, webask
    at = boardpeople.terminal(person)
    try:
        if at is None:
            return 503, {"error": AWAY}
        st, _, body = boardsock.request("POST", webask.PATH, headers={boardsock.PERSON: person, "Content-Type": "application/json"}, login=login,
                                        body=json.dumps(doc).encode(), timeout=LIMIT, connect=lambda: term_start.reach(at, LIMIT))
        said = json.loads(body)
        return (st, said) if isinstance(said, dict) and st in (200, 400, 401, 409, 413, 500) else (503, {"error": AWAY})
    except (OSError, ValueError, boardsock.NotOwn):
        return 503, {"error": AWAY}


def take(h, person):
    """The terminal server's half of `answer`; it has checked that the board asks, and for its own person."""
    from . import webask, webterm
    bad, doc = _look(h.headers.get(boardsock.LOGIN), None), webask._body(h)
    st, said = (bad[0], {"error": bad[1]}) if bad else (doc[0], {"error": doc[1]}) if isinstance(doc, tuple) else webask.take(person, doc)
    h.close_connection = True
    webterm.send_json(h, st, said, store=True)


def here(h, person, head=False):
    """The terminal server's answer; it has checked that the board asks, and for its own person."""
    from . import webterm
    q = parse_qs(urlsplit(h.path).query)
    pid, approves = (q.get("pid") or [None])[-1], "approves" in q
    if pid is not None and not (pid.isascii() and pid.isdigit() and len(pid) < 12):
        bad = 403, "refused: no process"
    else:
        bad = _look(h.headers.get(boardsock.LOGIN), None if pid is None else int(pid), approves)
    good = {"good": person, **({"approves": True} if approves else {})}
    webterm.send_json(h, bad[0] if bad else 200, {"error": bad[1]} if bad else good, head, store=True)


# --- the administrator's orders ----------------------------------------------------------------------------------------------
def order(h, method, person):
    """In the core: do what is in `ORDERS`, for the administrator -> True. False: not ours; the request is as it came."""
    from . import webterm
    try:
        n = int(h.headers.get("Content-Length") or "")
    except ValueError:
        return False
    if method != "POST" or not 0 < n <= webterm.BODY_MAX:
        return False
    raw, was = h.rfile.read(n), h.rfile
    h.rfile = io.BytesIO(raw)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    if not isinstance(doc, dict) or doc.get("action") not in ORDERS:
        return False
    h.rfile = was
    try:
        bad = refused(person, h.headers.get(boardsock.LOGIN))
        st, out = (bad[0], {"error": bad[1]}) if bad else (200, _do(doc, person))
    except orch_base.OrchestratorError as e:                    # `store.StoreError` is one
        st, out = 400, {"error": str(e)[:300]}
    except Exception as e:  # noqa: BLE001 - never a dropped connection
        st, out = 500, {"error": f"{doc['action']}: {type(e).__name__}"}
    webterm.send_json(h, st, out, store=True)
    return True


def _do(doc, person):
    from . import store, store_paused, store_people, webterm_control
    if person != orch_ident.FIRST:
        raise orch_base.OrchestratorError("only the administrator may do this")
    if doc["action"] == "share":
        words = doc.get("slots")
        if set(doc) != {"action", "slots"} or not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            raise orch_base.OrchestratorError("share: slots, a list of PERSON=NUMBER")
        slots = store_people.parse_slots(words)
        with store.writer(person).transaction() as tx:
            return {"said": store_people.slots_text(store_people.set_slots(tx, slots, person))}
    if set(doc) != {"action", "person"} or not isinstance(doc["person"], str):
        raise orch_base.OrchestratorError("person: the id of one person")
    return {"said": store_paused.put(doc["person"], doc["action"] == "person-pause", by=person), "people": webterm_control._others(person)}


def send(**doc):
    """A command's half, in the administrator's account. -> what was done, in words"""
    from . import webterm
    orch_base.refuse_inside_worker()
    login = termauth.new_login(ttl=60)
    try:
        st, _, body = boardsock.request("POST", webterm.CONTROL, headers={"Content-Type": "application/json"}, body=json.dumps(doc).encode(), login=login,
                                        timeout=60)
        said = json.loads(body)
        text = str(said["said"] if st == 200 else said["error"])
    except (OSError, ValueError, KeyError, TypeError, boardsock.NotOwn) as e:
        raise orch_base.OrchestratorError(f"the core did not answer: {e or type(e).__name__}") from None
    finally:
        termauth.revoke(login)
    if st != 200:
        raise orch_base.OrchestratorError(text)
    return text
