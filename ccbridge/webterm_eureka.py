# -*- coding: utf-8 -*-
"""POST /api/term/eureka {"repo": key, "op": "open" | "close" | "restart"} (docs/design/EUREKA.md "Pane plan"): ccbridge opens
and closes a repo's Eureka pane (pane `termsess.EUREKA_PANE` = 7) through the board server, so the pane's PTY host is
the board's child (launchd attribution), never the caller's. `webterm.route` calls `post` only after the same checks
as the pane POSTs: loopback Host (graphserver), an own or no Origin, the login cookie, `X-CCB-Token`. The key must be
in the repo list (`webterm.repo_path`, else 404). open -> `eureka_pane.server_open` (idempotent: one host per repo),
close -> `eureka_pane.server_close` (stop + forget; `"if_idle": true` (reap) -> "kept" while the repo has an open
REQ, checked under the pane's lock), restart -> `eureka_pane.server_restart` (the page's button: an open pane only,
never opens one; refused -> 409; "by": "page" (default) | "cli" (`ccbridge eureka restart`: its log line and first
message say so, `eureka_pane.BY`), else 400).
"owner" (optional): null / absent = the shared Eureka (pane 7), else an owner value (`<repo-name>/p<1-6>` or
`app:<name>`, validated by `eureka_ids.of_owner` before any path use, 400 otherwise) = that owner's Eureka `e:<owner>`.
Its open / restart -> 409 until the role gate knows owners (`eureka_ids.gate_ready`); close always works.
Answers {"pane": pid, "state"}; errors JSON {"error"} 400 / 404 / 409 / 500. Standard library only."""
from . import eureka_ids, eureka_pane, termsess

OPS = ("open", "close", "restart")


def post(h, doc):
    from . import webterm
    op, key, by = doc.get("op"), doc.get("repo"), doc.get("by", "page")
    if op not in OPS or not isinstance(key, str) or not key or not isinstance(by, str) or by not in eureka_pane.BY:
        webterm.send_json(h, 400, {"error": "repo (string) and op (open | close | restart) required; by: page | cli"})
        return True
    try:
        pid = eureka_ids.of_owner(doc.get("owner"))
    except ValueError:
        webterm.send_json(h, 400, {"error": "owner: null, <repo-name>/p<1-6> or app:<name>"})
        return True
    rp = webterm.repo_path(h, key)
    if rp is None:
        webterm.send_json(h, 404, {"error": "unknown repo"})
        return True
    try:
        state = eureka_pane.server_open(key, rp, pid) if op == "open" else \
            eureka_pane.server_restart(key, rp, by, pid) if op == "restart" else \
            eureka_pane.server_close(key, rp, doc.get("if_idle") is True, pid)
    except eureka_pane.PaneError as e:
        webterm.send_json(h, 409, {"error": str(e)[:300]})
        return True
    except (termsess.TermError, OSError, ValueError) as e:
        webterm.send_json(h, 500, {"error": f"{type(e).__name__}: {e}"[:300]})
        return True
    webterm.send_json(h, 200, {"pane": pid, "state": state})
    return True
