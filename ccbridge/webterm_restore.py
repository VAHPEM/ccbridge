# -*- coding: utf-8 -*-
"""GET / POST /api/term/restore: the Terminal tab's banner for this boot's pane restore (`termrestore`). `webterm.route`
calls `route` only after the checks every pane endpoint has: loopback Host (graphserver), an own or no Origin, the
login cookie, `X-CCB-Token`. GET -> `termrestore.status()` as is (nothing else read); POST {"action": "hold" | "go"}
-> `termrestore.hold(BY)` / `termrestore.go(BY)` -> the new status. Any other body: 400, nothing written (body size:
`webterm.read_body`). A failing status / hold / go: 500 {"error"}, never a traceback. Standard library only."""
from . import termrestore

BY = "board"
ACTIONS = ("hold", "go")


def route(h, method):
    from . import webterm
    fn = termrestore.status
    if method == "POST":
        doc = webterm.read_body(h)
        if isinstance(doc, tuple):
            webterm.send_json(h, doc[0], {"error": doc[1]})
            return True
        act = doc.get("action")
        if not isinstance(act, str) or act not in ACTIONS:
            webterm.send_json(h, 400, {"error": "action: hold | go"})
            return True
        fn = lambda: (termrestore.hold if act == "hold" else termrestore.go)(BY)   # noqa: E731
    try:
        st = fn()
    except Exception as e:  # noqa: BLE001 - never a traceback page
        webterm.send_json(h, 500, {"error": f"pane restore: {type(e).__name__}"})
        return True
    webterm.send_json(h, 200, st if isinstance(st, dict) else {}, store=True)
    return True
