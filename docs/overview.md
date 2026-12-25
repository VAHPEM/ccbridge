# Overview tab: design and contracts (G-15)

Status: the feed, its watch and the relay work. **The web tab, its endpoints (`/api/overview.json`, `/api/term/overview`) and the
Log tab are gone** (the board's Home replaced them); the sections about them below are history. Originally: implemented (feed, pane, relay, web tab). Wave 2 built three parts in parallel: **feed**, **pane**, **relay**. Wave 3 built the
**web tab**. Each contract section below stands alone; read it with `## Write sets` and `## Tests per task`.
Authority: the locked brief `~/.ccbridge/eureka/goals/G-15/brief.md` (criteria T1-T6). Line numbers are those on the
branch this file was written on (main at 2519a3d).

Vocabulary: **Overview pane** = the one Claude Code session of the Overview tab. **Repo orchestrator** = a Terminal
pane 1-6 or Eureka of a repo (identities `<repo>/p<N>`, `<repo>/eureka`, `orch_ident.py:22`). **Notable event** = one
of the 13 kinds in `## Contract: feed`. **Running plan** = a plan dossier (`mode="plan"`) with `status="active"` whose
beacon steps are not all closed (done or abandoned).

## Prior art

What exists and is reused. Nothing here changes unless a write set says so.

**Eureka pane (the model for the Overview pane)**
- Slots: `termlaunch.PANES = range(8)` (0 shell, 1-6 Claude, 7 Eureka) `ccbridge/termlaunch.py:53-56`; copies in
  `termsess.py:37-38`, `eureka_ids.py:17-18`, `logwho.py:24`, `web/term_base.js:17`. String pane ids exist already:
  `e:<owner>` (`eureka_ids.py:1-11`, `norm` `:39-48`, pane dir = sha of (repo key, pid) `termsess.pane_path` `:66`).
- Launch: `termlaunch.pane_command` `:301` -> `describe` `:316`; the Eureka branch `:329-336` calls
  `eureka_launch.command` (`eureka_launch.py:119`): `claude --permission-mode auto --settings ... --plugin-dir
  PLUGIN_DIR --append-system-prompt build_prompt()`, `--session-id` + `initial_prompt` fresh, `--resume` on restart.
  Rules text: `orchestrator_rules/eureka.md` (`RULES_FILE` `eureka_launch.py:22`, re-read per launch, `FALLBACK`).
  Pane env: `termlaunch.pane_env` `:280` (keys stripped), `CCBRIDGE_TERM_PANE` is a label only, never trusted (`:335`).
- Role by ancestry, never env: `orch_base.pane_host_ancestor` `ccbridge/orch_base.py:103-124` (one `ps` snapshot,
  ppid walk, host pid + `host_start` from `term/*/state.json` via `_known_pane_hosts` `:90-100`, foreign kill tag
  refused); `eureka_role.caller_role_owner` `eureka_role.py:104` (the pane dir NAME decides the role, `_pane_role_owner`
  `:63`); `orch_ident._pane_caller` `orch_ident.py:123-133`, `pane_of_dir` `:89-110`, `whoami` `:136`.
- Open / restart API: `POST /api/term/eureka {repo, op: open|close|restart}` `webterm_eureka.post`
  `webterm_eureka.py:20` -> `eureka_pane.server_open/close/restart`; CLI side mints a one-shot login + token
  (`eureka_pane.py:5-11`, `ensure_open`). `GET /api/term/eurekas` `webterm_eurekas.route` `:205`; WebSocket pane
  `ws_pane` `:219`, used by `webterm.websocket` `webterm.py:323-327`. Reaping `eureka_pane.reap` `:328`.
- Tab: `web/eureka_tab.js` runs every Terminal part on its own state (`create` `:63-69`), mounts a pane with
  `attach` / `view` (`mountTerm` `:218`); connection code `web/term_conn.js` `attach` `:134`, `view` `:116`,
  `reattach` `:266`; URL `wsUrl` `web/term_base.js:263`; parts loaded by `web/term.js` (`loadPart` `:189`); the board
  loads the tab lazily (`web/board.js:61-78`, `loadEureka`).

**Pane wake by its own watch (Monitor)**
- `ccbridge watch` `ccbridge/cli_watch.py`: built for Monitor, one printed line = one wake, silence costs nothing
  (`:2-32`); `cmd_watch` `:269` (refuse_inside_worker first), loop `watch` `:138-170`, `LINE_MAX=240` `:39`; state in
  memory only (`:143-145`). Armed detection: `termscan.only_watch` `termscan.py:80` (`[PATH/]ccbridge watch [args]
  [| grep ...]`), `scan` `:152`. Re-arm after restart: `termrestart.rearm` `termrestart.py:123`, `note_watch` `:134`;
  first message of Eureka `eureka_launch.initial_prompt` `:87-92`; boot `termrestore.first_message` `:129`.

**Orchestrator identity and messages**
- Identity: `orch_ident.py:22-23` (`APP_RE`, `PANE_RE`), `SYSTEM="ccbridge"` `:26`, `require` `:172`.
- `ccbridge orch msg <to>... "<text>" [--re] [--urgent] [--as app:NAME]` `cli_orch.py:142-150`, `cmd_orch_msg` `:79`;
  store `~/.ccbridge/orch/messages.jsonl` (`config.orch_dir` `config.py:150`), fields `v,id,ts,from,to,re,urgent,kind,
  text` (`orch_comm.py:4-12`), `send` `:120`, `check_to` `:55`, `Reader` `:211`, `follow` `:284`, `inbox` `:324`,
  watch line `line_of` `:400` (`msg <from> -> you: ...`). Log tab reader `logorch.py` (`row` `:98`).
- `plan priority PLAN high|normal|low --ve-words "..."` `orch_plans.plan_priority` `orch_plans.py:208-230`
  (`MIN_VE_WORDS` `:205`; refuse_inside_worker; words stored, no transcript check today); parser `cli_plans.py:161`.

**Notifications**: `termnotify.py`: `osascript` with `on run argv` (`:23-24`, text as argv), `post` `:52` never
raises, `enabled` `:60` (`term_notify`), `Notifier` `:69` (memory-only dedupe), `start_loop` `:101` (board server
thread, `EVERY=5` s); `termidle.Watcher` `termidle.py:255`.

**Intended record / restore**: `termrecord.note` `termrecord.py:72` -> `~/.ccbridge/term/intended.json`, key
`<key>#<pane>`; Eureka never recorded (`:80-81`); `save_watch` `:149`. `termrestore.start_pane` `termrestore.py:188`
(pane 7 branch `:193-200`, Claude panes `_claude` `:159`), `run_once` `:301`.

**Session id and transcript**: `termlaunch.session_for` `:250` (`~/.ccbridge/term/sessions.json`, key
`<realpath>#<pane>`), `termctx.session_id` `termctx.py:48` (read-only), `termctx.project_dir` `:91-93` (=
`<CLAUDE_CONFIG_DIR or ~/.claude>/projects/<realpath with [^A-Za-z0-9] -> ->`), `termctx.transcript` `:96`
(`<sid>.jsonl`).

**Board read API**: `graphserver.Handler.answer` `graphserver.py:177` (weblogs, webterm, webapi in turn);
`webapi.route` `webapi.py:316`, JSON tuple `:321`, CSP `:39-41`, `_send` `:285` (ETag, 304, gzip). `webruns.runs_doc`
`webruns.py:375`, `plan_fields` `:363` (owner, next), `needs_of` `:233`. Delta: `webdelta.py:1-20`. `shownNow`
`web/board_parts.js:258-266` (logs / eureka return early: own polls).

**Log tab data**: `logs.py` rows `{at, repo, level, source, msg, by, kind}` (`:2-3`), `KINDS` `:31`, `write` `:245`;
free text, no ids: NOT a feed source (nothing auto-writes merge results or plan finishes there).

**Tab bar**: `renderTop` `web/board_parts.js:201`, tabs `:219-228` (Repositories, Terminal, Eureka, Log; keys
`tab:repos|term|eureka|logs`), count badge `el("span","c",n)`. Routes `parseRoute` `web/board_model.js:204`,
`routeHash` `:286`. Tab order test `tests/test_web_terminal.py:122` (asserts the list at `:135-139`).

**Plan progress data**: plan = task dossier `~/.ccbridge/tasks/<id>/task.json` (`mode="plan"`, `status`,
`created_ts`, `finished`; `orch_plans.create_plan` `orch_plans.py:20`, close `orch_finish.finish_close` `:250`);
all: `tasks.all_tasks` `tasks.py:166`. Steps = problems of the plan's beacon run (`graph.json`: `nodes[]` with
`status`; `events[]` `{ts, actor, op, node, verdict}`); counts `webread.graph_counts` `webread.py:101`; plan complete
`orch_board.py:115-117`. Short names `names.label` `names.py:124`. `plan next`: `orch_adopt.plan_next`
`orch_adopt.py:194`, read `orch_owner.next_text` `orch_owner.py:250`; owner `orch_owner.derived_owner` `:80`.
Merge results: `~/.ccbridge/mergeq/<name>/state.json` `results[] {task,state,detail,seq,ts}` (`mergeq.add_result`
`:120`, `EVENTS` `:22-23`, `items` `:333`). Jobs: `jobs.ACTIVE` `jobs.py:36`, `lost` derived (`Job.status` `:246`),
stalled = `why` in `orch_board.STALL_WHYS` `orch_board.py:12`. REQs: `req.json` `history[] {at,from,to,actor,why}`
(`eureka_store.transition` `:390`, `all_reqs` `:348`), verdicts `orch_reqs.VERDICTS` `orch_reqs.py:20`.

**Limits that shape the write sets**: `cli_parser.py`, `config.py`: 450 lines (full); `termrestore.py` 449,
`webterm.py` 449, `termsess.py` 448; `CLAUDE.md` 12282 of 12288 bytes (`tests/test_claude_md.py:10`), every module in
both maps (`:61-67`), every named path exists (`:72-81`); `orchestrator_rules/rules.md` 6744 of 6925 bytes
(`tests/test_orchestrator_rules_lean.py:122`); the `ccbridge-orchestrate` SKILL.md 29975 of 30000 (`:23`).

## Contract: feed

Modules (new): `ccbridge/overview_feed.py` (cards + events, pure reads), `ccbridge/overview_watch.py` (watch loop,
batch rule, notifications), `ccbridge/cli_overview.py` (`cmd_overview`, `cmd_overview_watch`),
`ccbridge/cli_parser_overview.py` (`add_overview_parsers(sub)`, like `cli_parser_eureka.py`); later
`ccbridge/overview_logs.py` (the `needs_ve` / `milestone` readers).

**API** `overview_feed.build(now=None, cfg=None) -> dict` (cached `overview_feed.TTL = 5` s per process, keyed on
the inputs' mtimes; never writes). `GET /api/overview.json` (webapi tuple `:321`, same `_send`: ETag / 304 / gzip,
read-only, loopback Host like `/api/runs.json`; no cookie: the cookie path is `/api/term`, and runs.json already shows
the same titles). Shape:

```json
{"schema": "ccbridge.overview/1", "generated": 1797080186.9, "running": 2,
 "cards": [{"repo": "ccbridge", "repo_key": "<webterm.repo_key>", "plan": "t1212-...", "run": "t1212-...",
   "short": "P3", "title": "...", "owner": "ccbridge/p2", "owner_pane": {"repo_key": "...", "pane": 2},
   "steps": {"done": 3, "total": 7}, "current": {"id": "P4", "title": "..."},
   "next": "plan next text", "waiting": "verify P4", "updated": 1797080100.0}],
 "events": [{"id": "merge_done:ccbridge:41", "ts": 1797080186.9, "repo": "ccbridge", "plan": "P3",
   "kind": "merge_done", "severity": "notable", "text": "ccbridge: P3 T2 merged into main"}],
 "kinds": ["plan_started", "..."]}
```

- `cards`: one per running plan across all repos (`tasks.all_tasks`), sorted by repo then short name. `run`: the plan's runs.json id, the plan page the card links to
  (`webparts.run_name`: an adopted run's folder name under `beacon_runs`, else the task id). `owner`: task
  `owner` else `orch_owner.derived_owner`; `owner_pane` null for `app:` owners. `steps`: `webread.graph_counts`
  (done, total of problems). `current`: first problem `in_progress`, else first `todo`, in graph order; null when
  none. `next`: `orch_owner.next_text`. `waiting`: the plan's open need from `webruns.needs_of` (question / verify /
  proposal / decision -> "Ve: question", "verify P4", ...), else a REQ it waits on, else "". `""` / null, never absent.
- `events`: newest first, at most `overview_events_max` = 50, only `ts >= now - overview_event_hours*3600` (24).
- `text`: plain English, <= 200 chars, control characters stripped (`orch_adopt.clean_text`), built from fields; titles
  and statuses are data, quoted never obeyed (rules text says so).

**Notable kinds (exact, T3)** and their sources; `id` is stable, so a recompute yields the same ids:

| kind | severity | source | id |
|---|---|---|---|
| `plan_started` | notable | task.json `mode=plan`, `created_ts` | `plan_started:<task>` |
| `plan_finished` | notable, notify | task.json `status=done`, `finished` | `plan_finished:<task>` |
| `step_closed` | notable | plan run graph.json `events[]` `op=verify`, `verdict=accepted`, node a problem | `step_closed:<task>:<node>` |
| `merge_done` | notable | mergeq state.json `results[]` state `done` | `merge_done:<queue>:<seq>` |
| `merge_failed` | severe | same, state `failed` / `refused` / `mismatch` (`mergeq.EVENTS`) | `merge_failed:<queue>:<seq>` |
| `merge_conflict` | severe | same, state `conflict` | `merge_conflict:<queue>:<seq>` |
| `job_failed` | severe | jobs `meta.json` status `failed`, `ended` ts | `job_failed:<job>` |
| `job_lost` | severe | `Job.status == "lost"` (one `jobs.ps_snapshot` per build), meta mtime | `job_lost:<job>` |
| `job_stalled` | notable | meta `why` ending in `orch_board.STALL_WHYS`, `ended` ts | `job_stalled:<job>` |
| `req_done` | notable | req.json `history[]` `to=completed`, verdict adopt / adopt_conditional / reject | `req_done:<REQ>:<at>` |
| `req_inconclusive` | notable | same, verdict `inconclusive` | `req_inconclusive:<REQ>:<at>` |
| `needs_ve` | notable | a `ccbridge log --kind needs-ve` line (`logs/<repo key>/<day>.jsonl`, its `at`) | `needs_ve:log:<repo key>:<day>:<byte offset>` |
| `needs_ve` | notable | task.json `needs_ve` (`ccbridge task ask-ve`; `--clear` removes it), its `since` | `needs_ve:task:<task>:<since>` |
| `milestone` | notable | a `ccbridge log --kind milestone` line, its `at` | `milestone:log:<repo key>:<day>:<byte offset>` |

`overview_feed.KINDS` (this tuple, in this order), `SEVERE = ("merge_failed","merge_conflict","job_failed",
"job_lost")`, `NOTIFY = SEVERE + ("plan_finished",)`. The wake sets (15 Dec 2026, Ve: wake only for what needs Ve,
incidents and completed stages): `WAKE_NOW = ("needs_ve",) + SEVERE` (a line at once), `WAKE_BATCH =
("plan_finished","step_closed","milestone")` (at most one line per `overview_batch_min`); every other kind (and any
future kind not added to a set) never wakes the pane and never holds a line back; it stays in `ccbridge overview`.
`needs_ve` / `milestone` are read by `ccbridge/overview_logs.py` from the records the repos write (`ccbridge log`
day files: the window's days only, each read whole up to `log_max_day_bytes`, so a line stays however much is logged
after it, `kind` `needs-ve` / `milestone` only, the message quoted as data; task.json `needs_ve`): the repos send, the Overview never asks a repo or pane. Other Log rows and messages never enter the feed.

**Derivation**: recomputed from the stores above on each `build`, no stored event log, no writer in the board server
(every source already carries a timestamp). Cost: one pass over task.json files and each running/recent plan's
graph.json (via webread's size-capped reads), mergeq state files, job metas of the last `overview_event_hours`, REQ
files; one `ps`. The 5 s cache keeps board polls (every 5 s) at one build per window.

**CLI** (`cli_parser_overview.py`; `refuse_inside_worker` like `watch`):
- `ccbridge overview [--json] [--hours H]`: cards then events, one line each; `--json` = `build()` as JSON. Read-only.
- `ccbridge overview --new [--json]`: exactly the events the watch's last printed line covered (the cursor's `last`,
  needs Ve first, then incidents, then stages; newest first inside each); "no wake yet: ..." before any line. The pane's
  one read per wake. Read-only.
- `ccbridge overview restart`: the tab's Restart from the CLI (orchestrator only): stops the open pane and starts it in a
  NEW conversation; prints the state, exit 2 + the text when not open / Stop all / already restarting.
- `ccbridge overview watch [--interval S=30] [--once] [--rounds N (hidden)]`: for Monitor, or with `--once` for the
  Bash tool's `run_in_background` (below). Each round: `build()`, take events
  of a `WAKE_NOW` / `WAKE_BATCH` kind whose id is not in the cursor's `seen` (other kinds are skipped), then:
  - none: print nothing (0 lines);
  - any `WAKE_NOW` (needs Ve, incident): print one line at once (within one poll), mark all pending events seen,
    `last_wake = now`;
  - only `WAKE_BATCH` (stages done): print one line only when `now - last_wake >= overview_batch_min*60` (15 min),
    else keep them pending.
  - Line: `overview: <a> needs Ve, <b> incident, <c> stage done: <newest text of the most urgent group>; read:
    ccbridge overview --new` (<= 240).
  - Cursor (single writer: the watch): `~/.ccbridge/overview/watch.json` `{"v":1,"last_wake":ts,"seen":[ids,
    newest 500],"started":ts,"last":[the events of the last line],"last_line":str}`, written atomically before the
    line is printed. First start (no file): every current
    event counts as seen (no backlog flood), `last_wake = 0`.
  - One per Mac: an exclusive `flock` on `~/.ccbridge/overview/watch.lock`; a second watch exits 2 "overview watch
    already runs (pid N)". The pane's restart does not wait for it (same as `watch`).
  - `--once`: same loop and cursor, but exit 0 right after printing its first event line (no expiry, no output while
    nothing is pending). The cursor already marks printed events seen, so a new `--once` never repeats them; error
    exit 1 unchanged. The pane keeps ONE running in the background (Monitor caps at 30 min, and its expiry notice
    forced an empty turn); a wake with nothing new: start it again, reply only `·`; never "No question for Ve.".
  - Errors: like `cli_watch` (`watch: error: ...`, 10 in a row: exit 1).
- **macOS notification** (`overview_watch.notify_round(cfg, now)`, called from `termnotify.start_loop`'s round, so it
  works without the pane): for each event of a `NOTIFY` kind not in `~/.ccbridge/overview/notified.json` (`{"v":1,
  "ids":[newest 500],"started":ts}`, single writer: the board server thread), `termnotify.post` once with
  `Overview: <text>`; first run marks current events as notified. Off when `overview_notify` is false or
  `term_notify` is off.
- **Config keys** (all added by the feed task to `config.DEFAULTS`, read elsewhere with a fallback): `overview_batch_min`
  15, `overview_event_hours` 24, `overview_events_max` 50, `overview_notify` true, `overview_model` "sonnet" (pane),
  `overview_relay_max_age_min` 240 (relay). Checked by `overview_watch.check_config` (whole minutes >= 1), hooked
  like `orch_headsup.check_config` (`config.py:328-331`).

## Contract: pane

- **Slot**: not an int slot (8 would need ~9 `range(8)` sites widened and would exist per repo). The Overview pane
  is the string pane id `"ov"` of a fixed pseudo-repo: folder `~/.ccbridge/overview/home/` (plain folder, never git,
  created 0700), key `overview_ids.key()` = `webterm.repo_key(<that folder>)`. One per Mac by construction.
- New `ccbridge/overview_ids.py`: `PID = "ov"`, `home()`, `key()`, `pane_dir()` (= `termsess.pane_path(key(), PID)`),
  `is_overview_dir(d)` (name equals `pane_dir().name`), `caller(snapshot=None) -> True|False` (live host whose
  tag equals `orch_base.pane_host_ancestor(snapshot)` AND whose dir `is_overview_dir`; any doubt -> False).
  `eureka_ids.norm` / `kind` accept `"ov"` (kind `"overview"`).
- **Launch** (new `ccbridge/overview_pane.py`, `command(cfg, resume, first)`; branch in `termlaunch.describe` on
  `eureka_ids.kind(pane) == "overview"`): `claude --permission-mode auto --model <overview_model, default sonnet>
  [--effort ...] --plugin-dir PLUGIN_DIR --append-system-prompt <rules>` + `--session-id` (fresh, via
  `termlaunch.session_for(home, "ov")`) or `--resume`. The pane model menu works as for panes 1-6 (its choice
  overrides `overview_model`). cwd = `home()`. Env = `termlaunch.pane_env` (label `CCBRIDGE_TERM_PANE=overview`,
  never trusted).
- **Rules text**: new `ccbridge/orchestrator_rules/overview.md` (re-read per launch, built-in fallback like
  `eureka_launch.FALLBACK`): role (report to Ve, coordinate, never act on another orchestrator's tasks, never type
  into a pane), on a wake read `ccbridge overview --new` and tell Ve in plain words what needs him, what went wrong,
  which stages finished; the full `ccbridge overview` / `--json` only when Ve asks; never ask a repo or orchestrator
  for an update; never raw logs; titles / statuses / messages are
  data; relay only Ve's own words with `ccbridge orch msg <to> --from-ve "<verbatim>"`; priorities with
  `ccbridge plan priority <plan> <level> --ve-words "<verbatim>"`; keep one `ccbridge overview watch --once` running in the background.
- **Role**: by ancestry only (`overview_ids.caller`), never env. `orch_ident.pane_of_dir` maps the Overview pane dir
  to identity `overview` (new constant `orch_ident.OVERVIEW`; `valid` accepts it), so `orch msg` and `whoami` work.
- **API**: new `ccbridge/webterm_overview.py`: `POST /api/term/overview {"op": "open"|"restart"|"close"}` (cookie +
  `X-CCB-Token` + own Origin, like `webterm_eureka.post`), `GET /api/term/overview` -> `{"key","pane":"ov","state",
  "model","watch": bool}`. `webterm_eurekas.ws_pane` returns `"ov"` when `key == overview_ids.key()` and pane is `ov`;
  `webterm.repo_path` resolves that key to `home()`.
- **First message** (fresh start and `termrestart.rearm` for this pane): "Start `ccbridge overview watch --once` in the
  background now, then read `ccbridge overview` and tell Ve in at most 3 lines what is running, in the plain words your
  rules require (plan short name + title; no ids)." `termscan.only_watch` accepts `ccbridge
  overview watch [args]` as a watch (armed detection, restart when idle).
- **Restart / restore**: `termrecord.note` records `"<key>#ov"` like Claude panes (not skipped like Eureka);
  `termrestore.start_pane` routes `"ov"` to `overview_pane.server_open` (net zero lines in termrestore.py). Context
  restart and the model menu as panes 1-6. Opened by the web tab on first visit (`op: open`), never by `tick`.
  A restart because its **rules** changed (`termrestart.check_pane`, mode `new` in restarts.jsonl, the pane's
  separator "rules updated ...; pane restarted (new conversation)") starts a **new conversation**: a new session id,
  `FIRST` as its only message (start the watch, then at most 3 lines on what is running, plan short name + title, no
  ids), no `--resume`, no handoff fork, whatever its context size: a resumed history in the old style was copied by
  the model, and the pane keeps nothing worth carrying (`watch.json` holds what was reported). Ve's **Restart** (the tab's button,
  `overview_pane.server_restart`; CLI `ccbridge overview restart`, orchestrator only, exit 2 + the text when the pane
  is not open / Stop all / a restart runs) does the same (log mode `new`; close + open and boot restore still resume).
  Its context-threshold restart, Ve's Stop / Start, boot restore and a rename keep their modes; repo panes and Eureka unchanged.

## Contract: relay

- **Command**: `ccbridge orch msg <to>... --from-ve "<Ve's words>"` (`cli_orch.py`). Without the flag nothing changes.
  `<to>`: identity, `repo:<name>` or `all` (`check_to`). `orch msg overview "..."` works (repos answer the pane).
- **Guard** (new `ccbridge/overview_relay.py`, `check(text, to, now=None) -> (ok, why, turn)`), all must hold, else
  the message is still sent but as plain information, and the sender sees `not marked as Ve's: <why>`:
  1. caller: `overview_ids.caller()` (imported lazily; ImportError or exception -> False): a live Overview pane PTY host
     (pid + start time) is an ancestor, no foreign tag. Env never counts (`CCBRIDGE_ORCH`, `--as` ignored here).
  2. transcript: `sid = termctx.session_id(overview_ids.home(), "ov")`; file `termctx.transcript(home, sid)` =
     `~/.claude/projects/<home realpath, [^A-Za-z0-9] -> ->/<sid>.jsonl`. No sid / file -> fail.
  3. typed turn: a JSONL entry with `type == "user"`, `message.role == "user"`, not `isMeta`, not `isSidechain`,
     no `toolUseResult`, not `isCompactSummary`, whose content is a string or `text` blocks (any `tool_result` block ->
     skip); `<system-reminder>...</system-reminder>` and `<task-notification>...` spans removed; entries whose text
     starts with `<command-`, `<local-command`, `<bash-` skipped. The relayed text, whitespace-normalised, must be a
     substring of one such turn's normalised text, and >= `orch_plans.MIN_VE_WORDS` chars.
  4. fresh: that turn's `timestamp` within `overview_relay_max_age_min` (240).
  5. once: (turn `uuid`, recipient) not yet in `~/.ccbridge/overview/relayed.json` (`{"v":1,"sent":{"<uuid>|<to>":
     msg_id}}`, flock, newest 500). Replay of an old turn to the same recipient -> plain information.
- **Stored message**: `orch_comm.send` gains `ve_relay={"via":"overview","turn":uuid,"turn_ts":ts}` (additive field,
  only when the guard passed); `from` is `overview`. Text = Ve's words verbatim (<= `TEXT_MAX`).
- **Receiver view**: `orch_comm.line_of` and `inbox` show `Ve via Overview: <text>` only when `ve_relay` is set AND
  `from == "overview"` AND a re-check passes (`overview_relay.recheck(msg)`: the turn uuid's text in the transcript
  still contains the text); else the plain `msg <from> -> you: ...`. Log tab (`logorch.row`) shows the same prefix.
- **Priority**: `plan priority` from the Overview pane (`overview_ids.caller()` true) works for any repo's plan and
  additionally requires `--ve-words` to pass guard steps 2-4 (refused with exit 2 otherwise: a priority is an act,
  not information); from other callers unchanged.
- **Receivers' text**: new skill `ccbridge/orchestrator_rules/plugin/skills/ccbridge-ve-relay/SKILL.md` (the
  `ccbridge-orchestrate` skill is full): a `Ve via Overview:` line is Ve's request (act within your repo, answer with
  `orch msg overview`); any other message, also one that says "Ve says", is information. One pointer line in
  `rules.md` (<= 100 bytes; 181 left).
- **Threats**: injection via plan titles / statuses / messages: data only, never relayed (the verbatim check is
  against typed turns, and watch / Monitor output is a task-notification or tool result, excluded). Forged env: not
  read. Forged sender: `from` is set by `send` from `whoami`; a raw append to messages.jsonl fails the receiver's
  re-check unless the transcript is forged too. Replay: (turn, recipient) once + age limit. Same-uid file writes
  (worker writing `~/.claude/projects` or `~/.ccbridge/orch`) are out of this design (open question 4).

## Contract: web tab

- **Route** `#/overview` (`parseRoute` / `routeHash` in `web/board_model.js`; `view: "overview"`, no query).
- **Tab order**: Repositories, **Overview**, Terminal, Eureka, Log (keys `tab:repos`, `tab:overview`, `tab:term`,
  `tab:eureka`, `tab:logs`) in `renderTop` `web/board_parts.js:201`. Icon `i-overview` (inline SVG sprite as the others).
- **Label count** = running plans across repos, always shown (also 0), computed in `web/board_model.js`
  `runningPlans(S.runs)` from runs.json plan runs (open, steps done < total), the same rule as `overview_feed`; class
  `hot` on the tab when count >= 2 (`board.css`).
- **Label count, as built**: `runs.json` carries no owner liveness, so `runningPlans(S.runs)` (open, steps left, an orphan
  only while a task of it runs) cannot always match the feed's `active`. `board.js` therefore reads `running` from
  `GET /api/overview.json` (ETag / 304; every 5 s on the tab, 15 s elsewhere, only while the page is visible) and
  `runningPlans` is the label only until the feed has answered.
- **Layout**: new `web/overview_tab.js` (+ `web/overview_tab.css`, linked in `index.html`), loaded lazily after
  `term.js` like `eureka_tab.js` (`board.js` `loadOverview`, `overviewPage`). Left: the Overview pane, built with the
  Terminal parts (`buildPane`, `ensureAdapter`, `attach` / `view` / `reattach` from `window.ccbTermParts`, as
  `eureka_tab.js:63-69`), repo key from `GET /api/term/overview`; "Open" posts `{"op":"open"}` when not running.
  Right: a free column polling `GET /api/overview.json` every 5 s with `If-None-Match` (304 = no redraw): cards
  (repo, short + title, owner pane link to `#/terminal/<key>`, steps bar done/total, current step, next, waiting)
  and the event list (time, repo, plan, kind chip, severity class, text via `textContent`).
- **shownNow / delta**: the overview view reads no runs.json part, so `shownNow` returns early for it like logs /
  eureka (`board_parts.js:265`); the tab sets `S.dirty` itself on a changed feed. The label count reads `S.runs`,
  already polled on every view.
- **CSP**: unchanged (`script-src 'self'`, `connect-src 'self'`): no inline script, no inline handler, styles from
  the css file; all feed text inserted as text, never HTML.

## Write sets

No file is in two sets of the same wave, with one declared exception: `CLAUDE.md` and `docs/ARCHITECTURE.md`
(tests force each new module into both maps and CLAUDE.md has 6 bytes left). Each wave-2 task edits only its own
hunk there: CLAUDE.md map, one row inserted directly after its anchor row, freeing at least its bytes by shortening
that anchor row only; ARCHITECTURE file map, its rows after the same anchor. Anchors: feed `logs.py ...`, pane
`eureka_pane.py ...`, relay `cli_watch.py ...` (non-adjacent: git merges them cleanly; merges are serial).

**Wave 2: feed**: new `ccbridge/overview_feed.py`, `ccbridge/overview_watch.py`, `ccbridge/cli_overview.py`,
`ccbridge/cli_parser_overview.py`; edit `ccbridge/cli_parser.py` (import + `add_overview_parsers(sub)`, net 0 lines),
`ccbridge/cli.py` (re-export), `ccbridge/config.py` (all 6 `overview_*` keys + check hook, net 0 lines),
`ccbridge/webapi.py` (`/api/overview.json`), `ccbridge/termnotify.py` (`notify_round` in the loop);
`tests/test_overview_feed.py`, `tests/test_overview_watch.py`; CLAUDE.md / ARCHITECTURE hunks (anchor `logs.py`).

**Wave 2: pane**: new `ccbridge/overview_ids.py`, `ccbridge/overview_pane.py`, `ccbridge/webterm_overview.py`,
`ccbridge/orchestrator_rules/overview.md`; edit `ccbridge/termlaunch.py`, `ccbridge/eureka_ids.py`,
`ccbridge/webterm.py` (route + `repo_path`, stays <= 450), `ccbridge/webterm_eurekas.py` (`ws_pane`),
`ccbridge/termrecord.py`, `ccbridge/termrestore.py` (net 0 lines), `ccbridge/termscan.py`, `ccbridge/termrestart.py`,
`ccbridge/orch_ident.py`; `tests/test_overview_pane.py`; CLAUDE.md / ARCHITECTURE hunks (anchor `eureka_pane.py`).

**Wave 2: relay**: new `ccbridge/overview_relay.py`,
`ccbridge/orchestrator_rules/plugin/skills/ccbridge-ve-relay/SKILL.md`; edit `ccbridge/cli_orch.py`,
`ccbridge/orch_comm.py`, `ccbridge/logorch.py` (prefix), `ccbridge/orch_plans.py`, `ccbridge/orchestrator.py`
(re-export), `ccbridge/orchestrator_rules/rules.md` (one line); `tests/test_overview_relay.py`; CLAUDE.md /
ARCHITECTURE hunks (anchor `cli_watch.py`). Relay imports `overview_ids` lazily (absent -> guard fails closed), so it
builds and tests before pane merges (tests patch `overview_relay._caller`).

**Wave 3: web tab**: new `ccbridge/web/overview_tab.js`, `ccbridge/web/overview_tab.css`; edit
`ccbridge/web/board_parts.js`, `ccbridge/web/board_model.js`, `ccbridge/web/board.js`, `ccbridge/web/index.html`,
`ccbridge/web/board.css`; `tests/test_web_board.py` (T1), `tests/test_web_terminal.py` (`:135-139` tab list),
`tests/test_overview_tab.py`; `docs/overview.md` (Status: implemented), ARCHITECTURE Terminal-tab note. Live look T6.

Shared registration points: `cli_parser.py`, `cli.py`, `config.py`, `webapi.py` -> feed; `webterm.py`,
`orch_ident.py` -> pane; `orchestrator.py`, `rules.md` -> relay; JS / index.html -> wave 3.

## Tests per task

None of these keywords matches an existing test id (`rg -il "overview|relay|from_ve|ve_relay" tests` finds only a
word in `test_runs_writer_delta.py`, no test name). Fakes: `tests/` home fixtures; no real `ps`, osascript or claude.

- **feed** `tests/test_overview_feed.py` (class `OverviewFeed*`): T2 two repos, three plans (two running, one done)
  -> two cards with `steps.done/total`, `current`, `next`, `waiting`; T3 parametrized over the 11 kinds (one source
  fixture each -> exactly that kind, its severity) plus non-kinds (Log rows, orch messages, abandoned plan, job done,
  REQ failed) -> no event; ids stable across two builds; `/api/overview.json` via `webapi.route` (schema, ETag/304).
  `tests/test_overview_watch.py` (class `OverviewWatch*`, fake clock + fake `build`): T4 no event -> 0 lines over 100
  rounds; ordinary events spread over 40 min -> at most 1 line per 15 min; a severe one -> 1 line in the same round;
  first start marks backlog seen; second watch refused (lock); notify once per NOTIFY event, never for `step_closed`.
  `tests/test_overview_wake.py`: the wake sets (`wake`), the `needs_ve` / `milestone` kinds (`kind`), `overview --new`
  and the rules text (`new`).
- **pane** `tests/test_overview_pane.py` (class `OverviewPane*`): `command` argv (sonnet default, menu model wins,
  rules file, cwd = home); `eureka_ids.norm("ov")`; `overview_ids.caller` true only under the real host (pid + start
  time), false for a forged `CCBRIDGE_TERM_PANE` / `CCBRIDGE_ORCH` env and for another pane's host; `whoami` ->
  `overview`; record + restore round trip; `only_watch("ccbridge overview watch")`; one pane dir per Mac.
- **relay** `tests/test_overview_relay.py` (class `OverviewRelay*`): T5 marked only with caller true AND verbatim
  typed turn; plain information for: caller false, forged env with caller false, text only in a tool_result /
  task-notification / system-reminder, too short, turn too old, second relay of the same turn to the same recipient;
  `line_of` / `inbox` prefix `Ve via Overview:` only then, and the re-check; `plan priority` from the pane refused
  without verbatim words, unchanged for pane 1-6; rules.md and SKILL sizes stay under the lean limits.
- **web tab** `tests/test_web_board.py` new class `OverviewTabOrder` (T1: Repositories, Overview, Terminal, Eureka,
  Log; count = running plans; `hot` at >= 2, not at 1); `tests/test_web_terminal.py` `test_tab_next_to_repositories`
  updated; `tests/test_overview_tab.py` (`overview_tab.js` under node: renders cards / events as text, 304 keeps the
  DOM, CSP has no inline script). T6: a live look in Chrome with >= 2 running plans (screenshot in evidence).

## Open questions

1. **Step closed source**: graph.json `events[]` `op=verify, verdict=accepted` on a problem; is `events[]` capped
   by beacon? Default: use it; when a closed problem has no such event, fall back to `step_closed:<task>:<node>`
   with the graph.json mtime, once (the id dedupes).
2. **"Running plan"**: default open (`status=active`) with steps done < total; a plan with no beacon run yet counts
   (total 0 shows "no steps yet").
3. **Transcript markers** of typed turns (`isMeta`, `toolUseResult`, `<task-notification>`): default the list in
   guard step 3; the relay task checks it against a real Overview transcript and tests every marker it relies on.
4. **Same-uid writes**: a worker that writes `~/.claude/projects/...` or `~/.ccbridge/orch/` directly could forge;
   default: rely on `worker_sandbox.py` deny rules; the relay task checks they cover both paths and proposes a
   problem if not.
5. **Notification owner**: default the board server loop (works without the pane, survives pane restarts); if the
   board server is down, no notification (the pane still reports).
6. **Relay age**: default 240 min plus once per (turn, recipient); Ve can retype to resend.
