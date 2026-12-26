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
# Board server, its socket and the app
- **The board server writes only via `/api/term/*`**, else it is read-only. Scripts `'self'` (CSP).
- **No network port.** It listens on this home's private socket alone (`boardsock`); `person(uid)` answers only this account.
  Clients call `boardsock.request` / `connect` (`tests/test_no_tcp.py`). The app's window is the only way for a person.
- All but the public repo list needs a login in the header `X-CCB-Login`: a worker outside the box has the same uid. Only the
  window, `eureka_pane` and `app dial` make one, each behind `refuse_inside_worker()`; the page never sees it.
- A login renews on use; closing its window or `term logout` ends it. In full: ARCHITECTURE, "Invariants in full".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- Linux only: macOS has the command line and no board.
