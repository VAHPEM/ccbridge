# -*- coding: utf-8 -*-
"""GET / POST /api/term/overview: the Overview pane (`overview_pane`, pid "ov" of `overview_ids.key()`), one per Mac.
`webterm.route` calls `route` only after the checks every pane endpoint has: loopback Host (graphserver), an own or
no Origin, the login cookie, `X-CCB-Token` (GET too).

GET  -> {"key", "pane": "ov", "state", "model", "watch": bool} (`overview_pane.status`; no-store).
POST {"op": "open" | "restart" | "close", "by"?: "page" | "cli", "model"?, "effort"?}: open -> `server_open`
(idempotent: one host), restart -> `server_restart` (an open pane only; refused -> 409), close -> `server_close`.
"model" / "effort" (either key present; null = default): the pane's menu choice (`termsess.set_prefs`, validated:
400), remembered before the op, used by its next start (it overrides config `overview_model`). The page opens the
pane on its first visit; `tick` never does. Answers {"pane": "ov", "state"}; errors JSON {"error"} 400 / 409 / 500.
Standard library only."""
from . import overview_ids, overview_pane, termsess

OPS = ("open", "restart", "close")


def route(h, method):
    from . import webterm
    if method == "GET":
        try:
            webterm.send_json(h, 200, overview_pane.status(), store=True)
        except Exception as e:  # noqa: BLE001 - never a traceback page
            webterm.send_json(h, 500, {"error": f"overview failed: {type(e).__name__}"}, store=True)
        return True
    doc = webterm.read_body(h)
    if isinstance(doc, tuple):
        webterm.send_json(h, doc[0], {"error": doc[1]})
        return True
    return post(h, doc)


def post(h, doc):
    from . import webterm
    op, by = doc.get("op"), doc.get("by", "page")
    if op not in OPS or not isinstance(by, str) or by not in overview_pane.BY:
        webterm.send_json(h, 400, {"error": "op (open | restart | close) required; by: page | cli"})
        return True
    key, pane = overview_ids.key(), overview_ids.PID
    try:
        if "model" in doc or "effort" in doc:
            choice = {k: doc.get(k) for k in ("model", "effort")}
            if not all(v is None or isinstance(v, str) for v in choice.values()):
                raise ValueError("model / effort: string or null")
            termsess.set_prefs(key, pane, **choice)
    except ValueError as e:
        webterm.send_json(h, 400, {"error": f"{e}"[:300]})
        return True
    try:
        state = overview_pane.server_open() if op == "open" else \
            overview_pane.server_restart(by) if op == "restart" else overview_pane.server_close()
    except overview_pane.PaneError as e:
        webterm.send_json(h, 409, {"error": str(e)[:300]})
        return True
    except (termsess.TermError, OSError, ValueError) as e:
        webterm.send_json(h, 500, {"error": f"{type(e).__name__}: {e}"[:300]})
        return True
    webterm.send_json(h, 200, {"pane": pane, "state": state})
    return True
