# CLAUDE.md — ccbridge

Bridge from an orchestrator (a Claude session in the Claude app, "Cowork") to Claude Code on Ve's
Mac. Read README.md for the user-facing picture; this file is the map for changing the code.

## Map
| file | role |
|---|---|
| `ccbridge/cli.py` | argparse front end; creates jobs (`run`, `resume`, `beacon`), reads them back (`wait`, `status`, `digest`, `result`, `tail`, `view`, `list`), `stop`, `doctor`, hidden `_runner` |
| `ccbridge/jobs.py` | job dir layout (docstring), `meta.json` I/O, `resolve()`, liveness (`pid_alive(pid, expect=job id)`), `stop()` |
| `ccbridge/runner.py` | the detached runner: builds the `claude -p` / `beacon watch` command, runs it in its own process group, writes `result.json`; `child_env()` strips ccbridge from PYTHONPATH |
| `ccbridge/stream.py` | stream-json parsing: `render()` (one event -> lines), `summarize()`, `parse_report()` |
| `ccbridge/digest.py` | `status_line`, `digest` (claude / beacon) |
| `ccbridge/view.py` | live viewer for the Terminal window, `open_window()` (`.command` + `open -a Terminal`) |
| `ccbridge/contract.py` | the report contract appended to every session's system prompt |
| `ccbridge/config.py` | defaults, `~/.ccbridge/config.json`, `CCBRIDGE_*` env |
| `tests/` | `fake_claude.py`, `fake_beacon/`, `test_ccbridge.py` (end to end through the CLI) |

## Invariants (do not break)
- **Standard library only.** It runs under the Mac's plain `python3`.
- **Single writer per file.** `meta.json`: the CLI at creation, then only the runner. `runner.pid`:
  the CLI. `child.pid`: the runner. `stop.requested`: `stop`. Writes are atomic (`write_json`).
- **Detached for real.** Runner and child each get `start_new_session=True`, `stdin=DEVNULL`,
  output to files: nothing may hold the caller's pipes (Desktop Commander waits on them).
- **Every job records an end.** The runner writes `result.json` + final status even when it fails;
  a runner that vanished is reported as `lost` (pid gone or reused: `expect=job id`).
- **Never `--bare`** (no subscription login, no project hooks = no beacon). Never add a permissive
  mode by default: `auto` is the default, anything else is the user's explicit choice.
- **Stop = SIGINT first** (Claude Code ends its turn cleanly; beacon watch writes its report).

## Test
`python3 -m pytest tests -q` (~25 s, fake claude/beacon, no network). After changing the stream
parsing, also run one real job (`ccbridge run --cwd <scratch> --prompt "..." --wait 170`) and read
its `digest`: Claude Code's stream-json gains fields between versions. Say which targets you ran
(macOS arm64 and/or Linux); never infer an untested one.

## Git
Author commits as **Ve (VAHPEM) `<ve0912084386@gmail.com>`**, Claude only as `Co-Authored-By`.
Ve pushes from his Mac. Never commit `~/.ccbridge` contents, keys or `.env`.
