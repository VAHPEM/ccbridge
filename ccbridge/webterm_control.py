# -*- coding: utf-8 -*-
"""GET / POST /api/term/control: the board header's Stop all / Restart all (`web/control.js`). `webterm.route` calls
`route` only after the checks every pane endpoint has: a live login
(GET too: it reveals plans and panes).
GET -> `{**stopall.status(), "orphans": orch_handoff.orphans()}`; `?preview=stop` adds `"preview":
stopall.stop_all(BY, dry_run=True)`, `?preview=restart` `stopall.restart_all(BY, dry_run=True)`; another preview: 400.
POST {"action": "stop", "mode": "safe" | "now"} -> `stop_all(BY, mode=...)` (default safe; while a safe stop waits,
GET's "stopping" has the deadline and what still runs); {"action": "restart", "adopt": [plan ids]} -> `restart_all(BY)`, then
`handoff(p, BY)` per adopted plan, answered as "handoffs". Every adopted id must be listed by `orphans()` (checked
before anything runs: else 400, nothing done); an unknown action or field: 400. POST is refused inside a worker
(`refuse_inside_worker`: 403). `stopall` (T1) and `orch_handoff` (T2) are imported inside the handler (they may not be
there yet: 503). A failing call: 500 {"error"}, never a traceback.
Pause / Continue (`ccbridge.pause`, imported inside the handler, optional): GET adds `"pause": pause.status()` (the key
is left out when the module is missing or fails: Stop all / Restart all go on), `?preview=pause` adds `"preview":
pause.pause(BY, dry_run=True)`; POST {"action": "pause"} -> `pause.pause(BY)`, {"action": "continue"} ->
`pause.resume(BY)` (no other field; same guards; no module: 503).
"Pause this person" (`store_paused`), on the administrator's board alone: GET adds `"people"` [{"id", "name", "paused"}] of the others while
there are any; POST {"action": "person-pause" | "person-continue", "person": id} -> {"said", "people"}. Standard library only."""
import importlib

BY = "board"
ACTIONS = ("stop", "restart", "pause", "continue")
PREVIEWS = ("stop", "restart", "pause")
PAUSE_ACTIONS = ("pause", "continue")
ADOPT_MAX = 100
PERSON_ACTIONS = ("person-pause", "person-continue")
FIELDS = ("action", "adopt", "mode", "person")
MODES = ("safe", "now")


def _mods():
    """(stopall, orch_handoff), imported now (tests patch `importlib.import_module` or the modules themselves)."""
    return importlib.import_module("ccbridge.stopall"), importlib.import_module("ccbridge.orch_handoff")


def _plan_ids(rows):
    return {r.get("plan") for r in rows if isinstance(r, dict) and isinstance(r.get("plan"), str)}


def route(h, method, person):
    from urllib.parse import parse_qs, urlsplit

    from . import webterm
    send = webterm.send_json
    doc = None
    if method == "POST":
        doc = webterm.read_body(h)
        if isinstance(doc, tuple):
            send(h, doc[0], {"error": doc[1]})
            return True
        extra = sorted(str(k) for k in doc if k not in FIELDS)
        if extra:
            send(h, 400, {"error": "unknown field: " + extra[0][:60]})
            return True
        act, adopt = doc.get("action"), doc.get("adopt", [])
        if not isinstance(act, str) or act not in ACTIONS + PERSON_ACTIONS:
            send(h, 400, {"error": "action: stop | restart | pause | continue"})
            return True
        if act in PAUSE_ACTIONS and set(doc) != {"action"}:
            send(h, 400, {"error": "pause / continue take no other field"})
            return True
        if (act in PERSON_ACTIONS) != ("person" in doc) or "person" in doc and (len(doc) != 2 or not isinstance(doc["person"], str)):
            send(h, 400, {"error": "person: the id of one person (person-pause / person-continue only)"})
            return True
        if act == "stop" and "adopt" in doc or not isinstance(adopt, list) or len(adopt) > ADOPT_MAX or \
                not all(isinstance(p, str) and p for p in adopt):
            send(h, 400, {"error": "adopt: a list of plan ids (restart only)"})
            return True
        if "mode" in doc and (act != "stop" or doc["mode"] not in MODES):
            send(h, 400, {"error": "mode: safe | now (stop only)"})
            return True
        from . import orch_base
        try:
            orch_base.refuse_inside_worker()
        except orch_base.OrchestratorError as e:
            send(h, 403, {"error": str(e)[:300]})
            return True
    else:
        q = parse_qs(urlsplit(h.path).query)
        preview = (q.get("preview") or [None])[-1]
        if preview is not None and preview not in PREVIEWS:
            send(h, 400, {"error": "preview: stop | restart | pause"})
            return True
    if doc is not None and doc["action"] in PERSON_ACTIONS:
        return _person_post(h, doc, person)
    if doc is not None and doc["action"] in PAUSE_ACTIONS:
        return _pause_post(h, doc["action"])
    try:
        stopall, handoffs = _mods()
    except ImportError as e:
        send(h, 503, {"error": f"Stop all / Restart all is not installed yet ({e.name or 'import'})"}, store=True)
        return True
    except Exception as e:  # noqa: BLE001 - a broken module: a clear answer, never a dropped connection
        send(h, 500, {"error": f"stop / restart all: cannot load ({type(e).__name__})"}, store=True)
        return True
    try:
        if doc is None:
            out = dict(stopall.status())
            out["orphans"] = list(handoffs.orphans())
            if preview == "stop":
                out["preview"] = stopall.stop_all(BY, dry_run=True)
            elif preview == "restart":
                out["preview"] = stopall.restart_all(BY, dry_run=True)
            _pause_get(out, preview == "pause")
            _people_get(out, person)
        elif doc["action"] == "stop":
            out = dict(stopall.stop_all(BY, **({"mode": doc["mode"]} if "mode" in doc else {})))   # default: safe
        else:
            adopt = list(dict.fromkeys(doc.get("adopt", [])))
            if adopt:
                known = _plan_ids(handoffs.orphans())
                unknown = [p for p in adopt if p not in known]
                if unknown:
                    send(h, 400, {"error": "not an orphan plan: " + unknown[0][:120]})
                    return True
            out = dict(stopall.restart_all(BY))
            out["handoffs"] = [_handoff(handoffs, p) for p in adopt]
    except Exception as e:  # noqa: BLE001 - never a traceback page
        send(h, 500, {"error": f"stop / restart all: {type(e).__name__}"}, store=True)
        return True
    send(h, 200, out, store=True)
    return True


def _pause_get(out, preview):
    """Adds "pause" (and the dry-run "preview" for ?preview=pause) to a GET answer; any failure leaves them out."""
    try:
        mod = importlib.import_module("ccbridge.pause")
        st = dict(mod.status())
    except Exception:  # noqa: BLE001 - the pause core is optional here: Stop all / Restart all go on
        return
    out["pause"] = st
    if preview:
        try:
            out["preview"] = mod.pause(BY, dry_run=True)
        except Exception as e:  # noqa: BLE001 - a failed look must not read as "nothing runs"
            out["preview"] = {"errors": [f"could not look: {type(e).__name__}"]}


def _others(person):
    """Those whom `person` may pause: everybody else, for the administrator on the board; else []."""
    from . import boardpeople, orch_ident, store, store_people, tasks
    if not tasks.on() or person != orch_ident.FIRST or not boardpeople.several(person):
        return []
    with store.reader() as r:
        return [{"id": p["id"], "name": p["name"], "paused": p["state"] == "paused"} for p in store_people.people(r) if p["state"] != "left" and p["id"] != person]


def _people_get(out, person):
    try:
        others = _others(person)
    except Exception:  # noqa: BLE001 - a view: Stop all and Pause go on without it
        return
    if others:
        out["people"] = others


def _person_post(h, doc, person):
    from . import orch_ident, store_paused, webterm
    from .orch_base import OrchestratorError
    if person != orch_ident.FIRST:                    # by name: another person's own terminal server may take them for alone
        webterm.send_json(h, 403, {"error": "only the administrator may do this"}, store=True)
        return True
    try:
        said = store_paused.put(doc["person"], doc["action"] == "person-pause")
        webterm.send_json(h, 200, {"said": said, "people": _others(person)}, store=True)
    except OrchestratorError as e:
        webterm.send_json(h, 400, {"error": str(e)[:300]}, store=True)
    except Exception as e:  # noqa: BLE001 - never a traceback page
        webterm.send_json(h, 500, {"error": f"{doc['action']}: {type(e).__name__}"}, store=True)
    return True


def _pause_post(h, action):
    from . import webterm
    send = webterm.send_json
    try:
        mod = importlib.import_module("ccbridge.pause")
    except ImportError as e:
        send(h, 503, {"error": f"Pause / Continue is not installed yet ({e.name or 'import'})"}, store=True)
        return True
    except Exception as e:  # noqa: BLE001
        send(h, 500, {"error": f"pause: cannot load ({type(e).__name__})"}, store=True)
        return True
    try:
        out = dict(mod.pause(BY) if action == "pause" else mod.resume(BY))
    except Exception as e:  # noqa: BLE001 - never a traceback page
        send(h, 500, {"error": f"{action}: {type(e).__name__}"}, store=True)
        return True
    send(h, 200, out, store=True)
    return True


def _handoff(mod, plan):
    """One adopted plan's handoff; a failing one is its own row (the others and the restart stand)."""
    try:
        r = mod.handoff(plan, BY)
        return r if isinstance(r, dict) else {"plan": plan, "ok": False, "why": "no answer"}
    except Exception as e:  # noqa: BLE001 - one plan's failure never hides the rest
        return {"plan": plan, "repo": None, "pane": None, "ok": False, "why": f"{type(e).__name__}: {str(e)[:200]}"}
