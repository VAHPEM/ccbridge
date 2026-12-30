# -*- coding: utf-8 -*-
"""POST /api/term/people: what the administrator does on the People page (docs/design/APP-ONLY.md, "The People page"). Answered by the board alone
(`boardforward`), never by a terminal server, and taken only from the administrator's own window, by the checks of an approval (`webapproval._refused`).

{"action": "slots", "person": id, "slots": n, "had": the number the page showed} -> `store_people.set_slots`, what `ccbridge share` does
{"action": "pause" | "continue", "person": id} -> `store_paused.put`, what `ccbridge person --pause` / `--continue` does
-> 200 {"said"}; 400 / 409: nothing was changed, and why. No disk limit: the host sets it."""
from . import boardsock, corehome, store, store_paused, store_people, webapproval, webask
from .orch_base import OrchestratorError

PATH = "/api/term/people"
SLOTS_MAX = 1000
FIELDS = {"slots": {"action", "person", "slots", "had"}, "pause": {"action", "person"}, "continue": {"action", "person"}}


def _wrong(doc):
    """What is wrong with the request, "" when nothing is."""
    act = doc.get("action")
    if not isinstance(act, str) or act not in FIELDS or set(doc) != FIELDS[act] or not isinstance(doc["person"], str):
        return "action: slots (person, slots, had) | pause (person) | continue (person)"
    if act == "slots" and not all(type(doc[k]) is int and 0 <= doc[k] <= SLOTS_MAX for k in ("slots", "had")):
        return f"slots and had: whole numbers from 0 to {SLOTS_MAX}"
    return ""


def _slots(pid, n, had, person):
    if corehome.is_core():                      # the core is nobody: the change is the administrator's who clicked
        w, me = store.writer(person), person
    else:
        w, me = store_people.writer("shares")
    with w.transaction() as tx:
        return store_people.slots_text(store_people.set_slots(tx, {pid: n}, me, {pid: had}))


def route(h, method, person, head=False):
    """Answer `person`'s request to PATH -> True."""
    from . import webterm
    h.close_connection = True

    def say(status, doc):
        webterm.send_json(h, status, doc, head, store=True)
        return True
    if method != "POST":
        return say(405, {"error": "method not allowed"})
    if not webask._own_page(h):
        return say(403, {"error": "refused: this request comes from another page"})
    if bad := webapproval._refused(h, person, h.headers.get(boardsock.LOGIN)):       # it has checked and renewed the login, too: a core has none
        return say(bad[0], {"error": bad[1] if bad[0] == 401 else f"{bad[1].rstrip('.').replace('approves', 'does this')}. Nothing was changed."})
    doc = webask._json(h)
    if isinstance(doc, tuple):
        return say(doc[0], {"error": doc[1]})
    if wrong := _wrong(doc):
        return say(400, {"error": wrong})
    try:
        if doc["action"] == "slots":
            return say(200, {"said": _slots(doc["person"], doc["slots"], doc["had"], person)})
        return say(200, {"said": store_paused.put(doc["person"], doc["action"] == "pause", by=person if corehome.is_core() else None)})
    except (OrchestratorError, store.StoreError) as e:
        return say(409, {"error": " ".join(str(e).split())[:300]})
    except Exception as e:  # noqa: BLE001 - said on the page
        return say(500, {"error": f"it cannot be told whether anything was changed: {type(e).__name__}"})
