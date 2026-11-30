# -*- coding: utf-8 -*-
"""POST /api/term/eureka {"repo": key, "op": "open" | "close"} (docs/design/EUREKA.md "Pane plan"): ccbridge opens
and closes a repo's Eureka pane (pane `termsess.EUREKA_PANE` = 7) through the board server, so the pane's PTY host is
the board's child (launchd attribution), never the caller's. `webterm.route` calls `post` only after the same checks
as the pane POSTs: loopback Host (graphserver), an own or no Origin, the login cookie, `X-CCB-Token`. The key must be
in the repo list (`webterm.repo_path`, else 404). open -> `eureka_pane.server_open` (idempotent: one host per repo),
close -> `eureka_pane.server_close` (stop + forget; `"if_idle": true` (reap) -> "kept" while the repo has an open
REQ, checked under the pane's lock). Answers {"pane": 7, "state"}; errors JSON {"error"} 400 / 404 /
500. Standard library only."""
from . import eureka_pane, termsess

OPS = ("open", "close")


def post(h, doc):
    from . import webterm
    op, key = doc.get("op"), doc.get("repo")
    if op not in OPS or not isinstance(key, str) or not key:
        webterm.send_json(h, 400, {"error": "repo (string) and op (open | close) required"})
        return True
    rp = webterm.repo_path(h, key)
    if rp is None:
        webterm.send_json(h, 404, {"error": "unknown repo"})
        return True
    try:
        state = eureka_pane.server_open(key, rp) if op == "open" else eureka_pane.server_close(key, rp, doc.get("if_idle") is True)
    except (termsess.TermError, OSError, ValueError) as e:
        webterm.send_json(h, 500, {"error": f"{type(e).__name__}: {e}"[:300]})
        return True
    webterm.send_json(h, 200, {"pane": termsess.EUREKA_PANE, "state": state})
    return True
