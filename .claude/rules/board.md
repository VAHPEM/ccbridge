---
paths:
  - "ccbridge/web*.py"
  - "ccbridge/web/**"
  - "ccbridge/termauth.py"
  - "ccbridge/termws.py"
  - "ccbridge/boardserver.py"
  - "ccbridge/graphserver.py"
  - "ccbridge/boardfacts.py"
  - "ccbridge/map*.py"
  - "ccbridge/machine_*.py"
  - "ccbridge/autostart_linux.py"
  - "ccbridge/cli_autostart.py"
  - "ccbridge/cli_board.py"
  - "ccbridge/cli_term.py"
  - "ccbridge/deskapp*.py"
  - "ccbridge/eureka_pane.py"
---
# Board server and terminal server (docs/design/APP-ONLY.md)
- **The board server writes only via `/api/term/*`**, else it is read-only. Scripts `'self'` (CSP).
- Host: a loopback `Host`, or the configured Tailscale Host with an approved device.
- All but login (secret + own `Origin`) and the public repo list need the login cookie, with own or no `Origin`; panes
  and POSTs also need `X-CCB-Token`; a WebSocket needs its own `Origin`.
- A login renews on use; only `term logout` / `--rotate` end it. In full: ARCHITECTURE, "Invariants in full".
- **Where APP-ONLY.md differs, it wins**: Unix sockets only; no port, `Host`, cookie or token any more.
- What acts in a person's home is the terminal server's (`term_server`); the board forwards to the caller's (`boardforward`).
- **Who calls: `boardsock.person(uid)`, once, never from a request.** Hand the person on as an argument; never ask
  `orch_ident.person()` below a handler. A kept answer has the person in its key and a row in APP-ONLY.md.
- `/api/term/*` needs the login `X-CCB-Login`: a worker has the same user id.
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- **The board LaunchAgent runs `ProcessType` Interactive** (macOS).
