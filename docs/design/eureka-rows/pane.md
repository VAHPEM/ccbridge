# Rows of the `pane` task (Eureka pane in the Terminal tab), for the integration task

## CLAUDE.md map rows
| `ccbridge/eureka_pane.py` | Eureka pane (pane 7) of a repo: `ensure_open` / `close` / `reap` (IDLE_CLOSE 600 s, idle from req.json) through the board server with a one-shot login revoked in a `finally`; board side `server_open` / `server_close`; `PaneError` |
| `ccbridge/eureka_launch.py` | Eureka pane argv: `command(repo, cfg)` (auto mode, Edit denied under `eureka/` + `term/`, allowed under `scratch/eureka/`, plugin dir, `orchestrator_rules/eureka.md` + facts or a built-in fallback, fresh session, initial prompt positional) |
| `ccbridge/webterm_eureka.py` | `POST /api/term/eureka {"repo","op": open\|close}` behind the pane-POST checks (cookie, `X-CCB-Token`, own Origin, loopback Host) |

Changed rows: `termsess.py` / `termctx.py`: "(repo key, pane 0..7; 7 = Eureka, kind `eureka`, role record role.json)";
`termlaunch.py`: "`pane_command(repo, pane, fresh=)` (0 login shell, 1-6 claude, 7 `eureka_launch.command`)";
`termauth.py`: "... rotate / revoke, one-shot `new_login(ttl=)` + `revoke(value)`".
Invariant line "The board server writes only via `/api/term/*`": add "(panes, Eureka pane open / close, repo new / delete)".

## docs/ARCHITECTURE.md rows
- `eureka_pane.py`: CLI side `ensure_open(cfg, repo)` -> `termrepos.register(real)`, `boardserver.ensure_server(cfg)`,
  `termauth.new_login(port, secret, ttl=LOGIN_TTL)` (drops no other record, so it never evicts a browser login),
  `GET /api/term/token`, `POST /api/term/eureka` (cookie, `X-CCB-Token`, `Origin: http://127.0.0.1:<port>`), then
  `termauth.revoke(value)` in a `finally`. `close` = same with op close ("not open" when pane 7 is not listed).
  `reap(cfg, now=)` closes panes whose repo has no open REQ (submitted / working / input_required) and whose newest REQ
  `updated` (or the pane's launch = role.json mtime, when later) is older than `IDLE_CLOSE` = 600 s. REQs read only
  from `~/.ccbridge/eureka/reqs/*/req.json` (malformed skipped). Board side: `server_open(key, rp)` =
  `termsess.start(key, rp, 7, fresh=True)` ("already running" when it ran), `server_close(key)` = `termsess.forget`.
  Seams tests patch: `boardserver.ensure_server`, `config.home`. Tests: `tests/test_eureka_pane.py`.
- `eureka_launch.py`: `command`, `build_prompt`, `initial_prompt`, `settings`, `rules` (`FALLBACK` when
  `orchestrator_rules/eureka.md` is missing or empty; the prompt and the initial prompt say so), notes file
  `~/.ccbridge/scratch/eureka/<name>/notes.md`. No `--resume`, `--model`, `--chrome`.
- `webterm_eureka.py`: `post(h, doc)`: op / repo checked (400), key from the repo list (404), TermError / OSError
  -> 500. `webterm.pane_post` answers 403 for pane 7 (start / stop / close / prefs); the WebSocket may attach to 7.
- `termsess.py`: `PANES = range(8)`, `EUREKA_PANE = 7`, `kind(7) == "eureka"`; start of pane 7 writes the role
  record `role.json {"role": "eureka", "repo"}` (C1: kept for the pane's life, rewritten by rename, removed by
  forget; spec.json's `"role"` key is kept but nothing relies on it, the host unlinks spec.json).
- `termlaunch.py`: `PANES = range(8)`, `SESSION_PANES = range(1, 8)`; `describe` of pane 7 uses
  `eureka_launch.command`, env `CCBRIDGE_TERM_PANE=<name>:eureka`, refuses a model / effort.
- `termrepos.py`: `register(real)` adds a registry row unless one names the repo; `in_use(real)` names open REQs, so
  rename / delete refuse while one is open.
- `termrename.py` (F01): the pane-dir migration also rewrites pane 7's `role.json` to the new path (its mtime, the
  pane's launch time, kept; undo restores it), and the per-name files include `scratch/eureka/<name>/` (moved, or
  copied when another repo shares the name). Tests: `test_rename_*_eureka_role_record_f01`.
- `web/term.js`: pure `cards(panes)`: [0] + claude panes 1..3 + [7] while <= 4 cards, else [1, 2, 3, 7] (the shell
  is hidden page-side only: never stopped or POSTed; shown again when pane 7 goes). `hiddenPanes` never stops 0 or 7.
  Eureka card: title "Eureka", no model selector, no close x, no "+"; "+" enabled while claude panes < 3.
  Tests: `tests/test_term_eureka_layout.py`.

## README paragraph
**Eureka pane.** When the Factory hands a request to Eureka, ccbridge opens the repo's Eureka orchestrator in the
Terminal tab as a fifth kind of pane (pane 7, card "Eureka"): it starts through the board server (so it runs under the
board, like the other panes) with a one-shot login that is revoked right after, and it closes by itself 10 minutes after
the repo's last open REQ ended. The page cannot start, stop or close it. When the tab already shows three Claude panes,
the shell card steps aside for it (the shell keeps running) and comes back when the Eureka pane closes. The Eureka
orchestrator's rules come from `orchestrator_rules/eureka.md`; it may write only its notes under
`~/.ccbridge/scratch/eureka/`, never the REQ store or the Terminal state.
