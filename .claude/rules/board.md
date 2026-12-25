---
paths:
  - "ccbridge/web*.py"
  - "ccbridge/web/**"
  - "ccbridge/termauth.py"
  - "ccbridge/termdevice.py"
  - "ccbridge/termws.py"
  - "ccbridge/boardserver.py"
  - "ccbridge/graphserver.py"
  - "ccbridge/boardfacts.py"
  - "ccbridge/map*.py"
  - "ccbridge/machine_*.py"
  - "ccbridge/autostart_linux.py"
  - "ccbridge/cli_autostart.py"
  - "ccbridge/cli_remote.py"
  - "ccbridge/cli_board.py"
  - "ccbridge/cli_term.py"
  - "ccbridge/deskapp*.py"
  - "ccbridge/eureka_pane.py"
---
# Board server and remote access
- **The board server writes only via `/api/term/*`**, else it is read-only. Scripts `'self'` (CSP).
- Host: a loopback `Host`, or the configured Tailscale Host with an approved device.
- All but login (secret + own `Origin`) and the public repo list need the login cookie, with own or no `Origin`; panes
  and POSTs also need `X-CCB-Token`; a WebSocket needs its own `Origin`.
- A login renews on use; only `term logout` / `--rotate` end it. In full: ARCHITECTURE, "Invariants in full".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- **The board LaunchAgent runs `ProcessType` Interactive** (macOS).
