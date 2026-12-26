---
paths:
  - "ccbridge/web*.py"
  - "ccbridge/web/**"
  - "ccbridge/termauth.py"
  - "ccbridge/termws.py"
  - "ccbridge/boardserver.py"
  - "ccbridge/boardsock.py"
  - "ccbridge/boarddial.py"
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
# Board server, terminal server, their sockets and the app (docs/design/APP-ONLY.md)
- **The board server writes only via `/api/term/*`**, else it is read-only. Scripts `'self'` (CSP).
- **No network port.** Each server listens on a private socket of its home alone (`boardsock`). Clients call `boardsock.request` /
  `connect` (`tests/test_no_tcp.py`). The app's window is the only way for a person.
- What acts in a person's home is the terminal server's (`term_server`); the board forwards to the caller's (`boardforward`).
- **Who calls: `person(uid)` of `boardsock`, once, never from a request;** it answers only this account. Hand the person on as an
  argument; never ask `orch_ident.person()` below a handler. A kept answer has the person in its key and a row in APP-ONLY.md.
- `/api/term/*` but the public repo list needs a login in the header `X-CCB-Login`: a worker outside the box has the same uid. Only
  the window, `eureka_pane` and `app dial` make one, each behind `refuse_inside_worker()`; the page never sees it.
- A login renews on use; closing its window or `term logout` ends it. In full: ARCHITECTURE, "Invariants in full".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- Linux only: macOS has the command line and no board.
