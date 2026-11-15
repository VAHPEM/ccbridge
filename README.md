# ccbridge — let a Claude session in the Claude app drive Claude Code on this Mac

You talk to Claude in the Claude app (Cowork). It asks you what it needs, writes a brief, and hands
the work to **Claude Code** running headless on your Mac. When Claude Code is done, the app session
reads the result back, checks it, reports to you and proposes the next step. You only prompt and
read.

```
you ── prompt ──▶ Claude (app) ── ccbridge run ──▶ claude -p … (stream-json, detached)
                      ▲                                   │
                      └── ccbridge wait / digest ◀── ~/.ccbridge/jobs/<id>/
```

Standard library only (Python ≥ 3.10). No daemon: the app session reaches the Mac's shell through
Desktop Commander and calls this CLI.

## How a job runs

`ccbridge run` creates `~/.ccbridge/jobs/<id>/`, writes the brief, and starts a **runner** in a new
session (`start_new_session`), so it survives the CLI, Desktop Commander and a restart of the Claude
app. The runner starts:

```
claude -p <brief> --output-format stream-json --verbose --permission-prompts none \
       --permission-mode auto --session-id <uuid> --append-system-prompt <report contract>
```

in its own process group, copies every event to `stream.jsonl` as it arrives, and writes
`result.json` when Claude Code exits (plus a macOS notification). A Terminal window follows the job
live (`view.command` opened with `open -a Terminal`, so no Automation permission is needed; closing
the window does not touch the job).

- **Permission mode `auto`** by default: Claude Code's own classifier reviews each action, and there
  are no prompts (`--permission-prompts none`, so nothing waits for an answer that never comes).
  Change it per job (`--permission-mode`) or in `~/.ccbridge/config.json`.
- **Report contract.** Every session is told it runs unattended, must not end on a question, must
  follow the project's CLAUDE.md, and must end with a `## CCBRIDGE REPORT` block (STATUS, SUMMARY,
  CHANGES, VERIFICATION, DECISIONS, OPEN, NEXT). `result.json` carries it parsed. `--no-contract`
  leaves it out.
- **Follow-ups keep the context.** `ccbridge resume <job>` starts a new job on the same Claude Code
  session (`--resume <session-id>`).
- **Subscription, not API.** The CLI uses your Claude Code login; `doctor` warns when
  `ANTHROPIC_API_KEY` is set (Claude Code would bill the API). Never `--bare` (it skips the login
  and the project's hooks).

## Commands

| command | does |
|---|---|
| `run --cwd DIR (--brief FILE \| --prompt TEXT) [--title] [--model] [--permission-mode] [--max-budget-usd] [--add-dir D] [--no-window] [--wait S]` | start Claude Code on a brief |
| `resume JOB (--brief \| --prompt) [...]` | follow-up on a finished job's session |
| `beacon --cwd PROJECT (--checklist FILE \| --run RUN) [--set K=V] [--no-setup] [--allow-labhand] [--wait S]` | run the work under a beacon run (below) |
| `wait [JOB] [--timeout 170]` | block until the job ends; exit 3 = still running |
| `status [JOB] [--json]` | one line: status, time, tool calls, cost, last activity |
| `digest [JOB] [--full] [--max-chars N]` | what the orchestrator reads: summary, timeline, final message / beacon ledger + REPORT.md |
| `result [JOB]` | `result.json` |
| `tail [JOB] [-n 30]` / `view [JOB] [-f]` | timeline / the Terminal window's view |
| `window [JOB]` | open a Terminal window following the job |
| `stop [JOB]` | SIGINT (Claude Code ends its turn; beacon writes its report), then SIGTERM, then SIGKILL |
| `list [-n 15]` / `doctor` | recent jobs / check claude, login, paths, beacon |

`JOB` is an id, a unique prefix or substring; omitted, the newest job. Exit codes: 0 ok, 1 error,
2 usage, 3 still running.

## beacon mode

`ccbridge beacon --cwd PROJECT --checklist ck.md` does what the beacon README describes, unattended:
`beacon init RUN --checklist … --workdir PROJECT --set permission_mode=auto`, `beacon setup-project
PROJECT` (hooks, MCP server, worker rules; backups as `*.beacon-bak`), then `beacon watch --run RUN
--cwd PROJECT --permission-mode auto --no-prompts` as the job. The digest shows `beacon status`, the
watch log, the latest session and `REPORT.md`; the result maps beacon's ending to `done`
(no open problems), `needs_human` (awaiting you: answer with `beacon: #N …` / `beacon answer`),
`stopped`, `failed` (fatal, hooks off, integrity) or `ended` (a budget, the lighthouse ran dry:
read REPORT.md). `--run RUN` on an existing run continues it (no init).

beacon is run from `beacon_home` with `beacon_python` (defaults `~/beacon-frozen` and
`~/beacon-frozen/py`, the frozen copy the beacon README recommends). ccbridge refuses a project that
contains that copy. Removing beacon from a project (`beacon teardown-project`) needs a terminal and
stays yours. beacon's lighthouse, decider and classifier need `BEACON_API_KEY` in the environment
ccbridge is started from; without it they fall back (`doctor` says so).

## Configuration — `~/.ccbridge/config.json` (all optional)

```json
{"permission_mode": "auto", "model": "", "window": true, "notify": true, "claude": "",
 "beacon_home": "~/beacon-frozen", "beacon_python": "~/beacon-frozen/py", "beacon_runs": "~/beacon-runs"}
```

Environment overrides: `CCBRIDGE_HOME`, `CCBRIDGE_CLAUDE`, `CCBRIDGE_PERMISSION_MODE`,
`CCBRIDGE_MODEL`, `CCBRIDGE_BEACON_HOME`, `CCBRIDGE_BEACON_PYTHON`, `CCBRIDGE_BEACON_RUNS`,
`CCBRIDGE_NO_WINDOW`, `CCBRIDGE_NO_NOTIFY`.

## Install

```bash
ln -s ~/ccbridge/bin/ccbridge ~/bin/ccbridge     # or call ~/ccbridge/bin/ccbridge directly
ccbridge doctor
```

## Notes and limits

- The brief is passed as an argument, so it is visible in `ps` to other users of the Mac.
- A job killed with SIGKILL (or a reboot) shows as `lost`; the session can still be resumed.
- Tests: `python3 -m pytest tests -q` (a fake `claude` and a fake `beacon`; ~25 s, no model).
