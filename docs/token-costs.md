# Token costs of worker sessions and the session rotation default

Measured 2026-11-29 from Claude Code's local transcripts of past worker sessions on Ve's Mac. Aggregate numbers
only; no transcript text, no project names. Result: `beacon_defaults.max_session_context_tokens = 150000`
(config default; beacon's own default is 300000).

## Data

- Source: the transcripts Claude Code keeps per session (one JSONL file per session), read-only. Per assistant
  turn, `message.usage`: `input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`,
  `output_tokens`. A turn split over several JSONL lines (one per content block) counts once (by message id);
  subagent (sidechain) turns are left out.
- Worker sessions: the first user message starts with "A beacon run supervises this session". 443 sessions with
  at least 3 turns (no plain ccbridge `run` brief session qualified in this sample).
- Context of a turn = input + cache creation + cache read (what the model read for that turn); tokens processed
  by a turn = context + output.

| measure | value |
|---|---|
| sessions | 443 |
| turns per session | median 42, p90 114 |
| first-turn context (fresh session) | median 40.4k (p10 34.3k, p90 47.1k) |
| largest context per session | median 119k, p90 224k, max 658k; 32 sessions reached 250k |
| tokens processed per session | median 3.7M, p90 16.1M; 3.17G in all |
| output per turn | median 393, mean 805 |
| context growth per turn | per-session slope median 1.70k; per-turn delta mean 2.06k, median 1.04k |

Growth per turn by context band (mean / median of the next turn's increase): 0-60k 5.1k / 1.7k (the first
reads), 60-100k 1.8k / 1.1k, 100-150k 1.6k / 1.0k, 150-200k 1.4k / 0.9k, 200-300k 1.3k / 0.9k, >300k
1.5k / 1.0k. Growth is close to constant past the first reads, so the context grows about linearly with the turn
number and the tokens one turn costs grow linearly with it too: a turn at 300k costs about 3.5 times a turn at
85k.

Share of all processed tokens spent in turns above a context of 150k: 51.7% (146 sessions passed it); above
200k: 31.6% (70 sessions); above 300k: 11.0% (20 sessions).

## Cost of a fresh session (ledger resume)

A rotated session starts fresh and resumes from the ledger: it re-reads the ledger, the map and the files it works
on before it changes anything. Measured as the turns before the session's first Edit / Write (310 sessions that
wrote something): median 16 turns, median 1.07M tokens processed (mean 1.74M), context at the first write median
85.4k. Price-weighted (input 1, cache write 1.25, cache read 0.1, output 5) that start costs a median 258k
input-token units.

## Model and the chosen value

After the start (context `c_r` = 85.4k, cost `R` = 1.07M tokens) every working turn adds `g` = 1.70k context. With
the rotation cap `C`, a session works `M = (C - c_r) / g` turns, each costing on average `(c_r + C) / 2`, and pays
`R` once. Tokens per working turn:

    f(C) = R / M + (c_r + C) / 2        minimum at  C* = c_r + sqrt(2 R g)

`C* = 85.4k + sqrt(2 x 1.07M x 1.70k) = 146k` (151.7k with the mean per-turn delta instead of the median slope).

| cap | tokens per working turn |
|---|---|
| 120k | 155k |
| 150k | 146k (minimum, grid of 5k: 145k) |
| 200k | 159k |
| 250k | 179k |
| 300k (beacon's default) | 201k |

The curve is flat between 120k and 200k; 150k is the rounded optimum and spends about 27% fewer tokens per working
turn than 300k. Weighted by price instead (cache reads are cheap, a fresh session's cache writes are not) the
optimum moves to about 180k, and 150k costs only 2.7% more than that (24.7k vs 24.1k units per working turn) while
300k costs 14% more. The task asked for the token minimum: **150000**.

Caveats: "turns before the first write" is a proxy for the resume cost (a session that only reads, or a first
session that also explores, is counted the same); a rotated session is assumed to work as fast per turn as the old
one. Re-measure with more data and adjust `beacon_defaults` in `~/.ccbridge/config.json`; a run's own
`--set max_session_context_tokens=N` always wins.

## Where it applies

`config.json` key `beacon_defaults` (a dict of beacon config keys) goes into every new run's `beacon init` (tasks,
bare `ccbridge beacon` jobs, plans) as `--set KEY=VALUE`, before the run's own `--set` items, and a `--set` of the
same key replaces the default. `beacon_defaults: {}` adds nothing (beacon's own defaults). Runs that already exist
keep their config (`ccbridge config TASK` shows it).

## MCP tools in worker sessions

Measured 2026-12-06 on Claude Code 2.1.337 (G-9 T4). Every MCP tool a session loads is listed in every turn's
prefix; a worker loaded servers its task never used (the user-scope `labhand`, plugin servers, the claude.ai
connectors of Ve's login).

**What a worker loads now** (`runner.mcp_args` / `mcp_env`; single jobs and `beacon watch --extra` alike), with config
`worker_mcp_trim` (default true):

| job | MCP servers |
|---|---|
| plain (beacon run) | `--strict-mcp-config --mcp-config <JSON>`: the project's `.mcp.json` servers the project enabled locally (`.claude/settings.local.json`, the `~/.claude.json` project entry or `~/.claude/settings.json`: `enabledMcpjsonServers` / `enableAllProjectMcpServers`; a committed `.claude/settings.json` may only disable): `beacon` |
| `--allow-labhand` | the same plus the user-scope `labhand` entry, read (never written) from `~/.claude.json` |
| `--mast` | the project's `mast` server (wired by ccbridge), no direct `labhand` (Mast starts its own upstream) |
| `--allow-desktop` | the same plus `labhand-desktop` (`ccbridge/desk.py`), never from the project's file |
| `--allow-mac` / hold `mac-desktop` | not strict (`--strict-mcp-config` connects no plugin server, and these jobs keep the desktop plugin); servers as before |
| `--chrome` | strict; Claude in Chrome stays (its config joins the dynamic MCP config that strict keeps; measured below) |
| token audit (`strict_mcp`), handoff fork | unchanged (no MCP server) |

Environment of every trimmed job: `ENABLE_CLAUDEAI_MCP_SERVERS=false` (no claude.ai connector; config
`worker_claudeai_connectors: true` drops this and the strictness) and `ENABLE_TOOL_SEARCH=true`.
`worker_mcp_trim: false` gives the old command and environment.
Config `worker_bash_max_output` (per repo, default `{}` = off): `ccbridge config 'worker_bash_max_output={"work-ai-guard": 8000}'` puts `bashOutputMaxChars` (Claude Code's inline cap for Bash output; 4000..128000, anything else is refused) into the `--settings` of every worker job of that repo, trimmed or not; other repos get none.

**Probe**: 6 short `-p` sessions (`"reply OK" --max-turns 1 --output-format stream-json --verbose --model haiku`) in
a temporary folder with a copy of a worktree's `.mcp.json` (beacon enabled), flags and environment built by the
runner itself. Tools and servers from the `system`/`init` event; tokens from the `result` event (first and only
turn). The prompt cache was warm for some sessions, so the comparable figure is the turn's whole context
(input + cache creation + cache read).

| session | tools (MCP) | MCP servers | input + cache creation | whole context |
|---|---|---|---|---|
| plain, before | 129 (101) | 16: beacon, labhand, desktop-commander, 7 plugin servers, 6 claude.ai connectors | 18,565 | 30,515 |
| `--allow-labhand`, before | 129 (101) | the same 16 | 2 (cache warm) | 30,515 |
| plain, after | 40 (12) | beacon | 10,871 | 26,093 |
| `--allow-labhand`, after | 73 (45) | beacon, labhand | 11,349 | 26,571 |
| plain, after, no `ENABLE_TOOL_SEARCH` | 40 (12) | beacon | 2 (cache warm) | 26,093 |
| `--chrome`, after | 60 (32) | beacon, claude-in-chrome | 15,134 | 28,491 |

All 12 `mcp__beacon__*` tools are listed in every session. Saving: 4,422 tokens (14.5 %) of a plain worker's
first-turn context, 3,944 (12.9 %) of a lab worker's, carried by every later turn (mostly as cache reads).

**Tool search**: already on by default in 2.1.337, also in `-p`: the old command's 101 MCP tools cost about 4.4k
tokens, about 44 per tool, so names, not schemas (an inference from the numbers). `ENABLE_TOOL_SEARCH=true`
changed nothing in the probe (26,093 both ways); it is set to pin the deferral (the binary turns tool search off
for a conversation that ran without it, and `true` overrides that).

**For a later docs task** (out of this task's scope): README's worker / config sections (`worker_mcp_trim`,
`worker_claudeai_connectors`), `docs/ARCHITECTURE.md`'s worker command line, the `runner.py` row of the file map (now `docs/MAP.md`).

## Lean starts of orchestrator panes

With config `lean_starts` (default true), Terminal panes 1-6 and Eureka start with `syncClaudeAiSkills: false`,
`syncClaudeAiPlugins: false`, `disableBundledSkills: true` and these tools denied: Workflow, NotebookEdit, CronCreate,
CronDelete, CronList, ScheduleWakeup, RemoteTrigger, SavePlugin, EnterWorktree, ExitWorktree, PushNotification
(`ccbridge/leanstart.py`).

Before, read from the transcript of a real pane started 2026-12-25 at 15:12 with only the two sync settings (sizes in
characters before its first answer): list of bundled skills 11,357, list of agents 5,144, CLAUDE.md 12,219 (another
task shrinks it). First request: **50,937 tokens**.

A real pane's first request after this change: measured by the orchestrator.

## The desktop tools

Measured 2026-12-30 in one worker job (`--allow-desktop --hold desktop`, Sonnet 5.6) from its transcript's usage records: a
note saved, `12*34` in the calculator, a window moved and resized, the run saved as a workflow and run again.

| what | tokens | how |
|---|---|---|
| deferred names: 20 of `labhand-desktop`, 12 of `labhand-real` | ~370 (~240 the first 20) | computed: 996 characters at 2.7 |
| schemas of 18 tools loaded by `ToolSearch` (17 and 1) | ~4,000 | the next request grew 5,851, less two other results computed at 2.7 |
| all 32 in every request, were they not deferred | ~7,000 | extrapolated from the 18 |
| 40 results: 15,435 characters and 3 pictures | ~9,900 | counts measured; 1.7 characters per token from requests that added only these |
| of them the 3 pictures (360x616 twice, 640x400) | ~930 | computed, width x height / 750; one measured request agrees |

| largest five results | characters | tokens, computed |
|---|---|---|
| `labhand-real` `desktop_status` (13 windows of the real screen) | 1,978 | ~1,150 |
| `workflow_run`, all 13 steps | 1,326 | ~780 |
| `ui_tree`, the calculator | 1,076 | ~630 |
| `ui_tree`, the calculator before any input | 1,014 | ~600 |
| `workflow_run`, stopped at step 3 | 918 | ~540 |

Not separated: the output tokens of the calls themselves. A pane's first request was not measured: its cost is the names
of the tools it lists (a pane with `--system` lists six `sys_*` names more, about 90 tokens, computed). A server whose
tools are deferred adds only names, so every pane and worker gets `ENABLE_TOOL_SEARCH=true` unless the user set that variable.

## Characters per token of the rule texts

About 2.7, not 4. Measured 2026-12-25 in a sonnet session: the usage of the request after reading a whole rule file, minus
the request before and its output. `80-eureka.md` (9,045 characters) added 3,539 tokens (2.6), `30-supervise.md` (6,634)
added 2,421 (2.7). Both sums hold the message framing, and the first a path rule of about 500 characters (2.7 with it).

## Short command outputs in panes

A pane's conversation keeps every output, so `ccbridge/brief.py` shortens what an orchestrator reads. Measured
31 December 2026 by passing outputs recorded in a worker's box through the same filters (one call each, not a week's
average):

| command | characters before | after |
|---|---:|---:|
| `task show` (running task, one open question) | 6,573 | 768 |
| `merge status` (one repository's queue) | 2,688 | 914 |
| `board` (nothing open) | 290 | 160 |

The same nine commands by replay: each runs once with `--full` and once as a pane gets it, on made-up boards of three
sizes (`python3 -m pytest tests/test_brief.py -k replayed -s`; the script is `tests/tools/brief_replay.py`). `rules
step` is the second call in a conversation, after the card was printed. The replay makes its tasks within seconds, so
some share a time stamp and keep their whole id.

| command | 3 tasks: `--full` → short | 12 tasks | 40 tasks |
|---|---:|---:|---:|
| `task show` | 4,683 → 793 | 6,303 → 793 | 8,643 → 794 |
| `board` | 629 → 415 | 1,797 → 938 | 5,288 → 1,986 |
| `tick` | 283 → 282 | 2,145 → 737 | 3,312 → 1,904 |
| `questions` | 2,704 → 383 | 4,067 → 1,174 | 8,127 → 3,295 |
| `orch inbox` | 1,382 → 277 | 3,420 → 2,315 | 8,225 → 7,120 |
| `merge status` | 576 → 121 | 2,073 → 319 | 6,821 → 711 |
| `req show` | 1,124 → 467 | 1,124 → 467 | 1,124 → 467 |
| `digest` | 1,110 → 820 | 1,759 → 821 | 3,777 → 823 |
| `rules step` | 1,460 → 83 | 1,460 → 83 | 1,460 → 83 |

`orch inbox` shows every message that `orch msg` accepts whole (a cut one cost a second call), so it saves mostly the
rule card and grows with the unread messages. Lines that need action are never cut, so an output with many failures, questions or messages stays above 800. The
week's average per call from the panes' own transcripts after the change is not measured yet.

## Wakes of the orchestrator panes

Each wake of a pane re-reads its whole conversation. Measured in the 7 days to 31 December 2026: about 1,440 USD, 20,400 model
requests, 99 % on Opus, median context about 100k tokens per request, 3,460 wakes by a background `ccbridge watch --once`.
Since then a line that needs nobody does not wake (`ccbridge/watch_sort.py`); it comes in a digest.

Count: `python3 tests/tools/pane_wakes.py --days 3 --repo <name>`. `wakes` is what happened, `without` an upper bound of what the same
days would have cost without the sorting. Pane tokens per merged task: the goal's baseline script.

| 3 days, one repository's pane | wakes per merged task | pane tokens per merged task |
|---|---|---|
| before | not measured yet | not measured yet |
| after | not measured yet | not measured yet |

## The model of builder tasks

Measured in the 7 days to 31 December 2026 (list prices of `ccbridge/jobscan.py`, one count per message): worker sessions about 4,270 USD,
97 % of it on Opus. About two thirds of the Opus builder cost had a reason that names no design, security, risk file or judgement by eye.
Sonnet costs half of Opus per token. Since then the closed list decides (`--opus-for`, README "Token use").

**The comparison has not run yet: there are no numbers and no verdict.** It is one week of the experiment in
[ab-experiment.md](ab-experiment.md), "The model of a builder task"; `ccbridge ab report` prints what belongs here:

| arm | merged | rounds | findings above low | hours to the merge | USD per merged task |
|---|---|---|---|---|---|
| `control` (opus) | - | - | - | - | - |
| `sonnet` | - | - | - | - | - |
