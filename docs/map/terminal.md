# terminal

Terminal panes, ptys, pane restart and sleep, notifications.

## `ccbridge/ptyhost.py`

- the Terminal tab's PTY host of one pane (`python -m ccbridge.ptyhost PANE_DIR`, started by `termsess.start`): detached (`start_new_session`, no inherited pipes, double fork), reads and deletes
  PANE_DIR/spec.json (argv, cwd, complete env, cols, rows, sock), spawns the child in a new PTY (own session, kill tag `proctree.TAG_VAR`), serves clients on the Unix socket (0600, pane dir 0700,
  short hashed names for the 104-byte limit), 256 KiB replay ring buffer sent on attach (each part after the size it was drawn at, `b"s"`, G-16 K), resize = TIOCSWINSZ + SIGWINCH + `b"s"` to every
  client (G-16 J), exit code recorded in state.json, stop kills the child's whole tree (`proctree`), then `reap(block=True)` polls `waitpid(WNOHANG)` up to 5 s while `drain()` reads the master
  (bounded per round; test `test_stop_flood_*`);
- survives the board server's restart;
- tests `tests/test_term_ptyhost.py`

## `ccbridge/pane_scope.py`

- config `front_weight` (ARCHITECTURE "The board and the panes first on the CPU"): `put(pid, cut)` (from `ptyhost`: the held program into a scope of its own; "" or why not, never raises),
  `slice_text` (the file of `ccb-panes.slice`, written by `autostart_linux.install`), `doctor_row`, `check_config`;
- tests `tests/test_front_weight.py`, a real scope `tests/test_front_weight_unit.py` (outside the box); what it brings: `tests/tools/front_weight_bench.py` (by hand)

## `ccbridge/termsess.py`

- the Terminal tab's session manager: (repo key, pane 0..7, 7 = Eureka, kind `eureka`; `start` refuses a repo `termrepos.renaming` (review R2 B04); `listed` / `forget` (removes a pane dir):
  `termclose`, `prefs` / `set_prefs` = the pane's prefs.json model / effort passed to `start`; `started` = the pane's started.json `{model, effort}`: the `--model` / `--effort` values in the argv a
  Claude pane's host was started with (`_flag`; null = no flag), replaced by every start (kept when one fails: `termclose`), None for a host started before the record) -> PTY host under
  `~/.ccbridge/term/` (`config.home()`, 0700; one dir per pane: `s`, state.json, replay.bin, host.log);
- nothing kept in memory: a pane whose socket accepts is running (re-attached after a server restart), else its state.json, a host gone without recording an end reads `exited` with exit code null, but
  a host that still lives, or that `ps` cannot tell about, reads `running` whatever state.json says;
- `stop` answers "stopped" only once the host process is gone (else `TermError`; see "Terminal tab");
- `start` idempotent (`fresh` passed through to the command), the command always from `ccbridge.termlaunch.pane_command` (`termsess.pane_command`: a launcher that does not import is a `TermError`, the
  start endpoint answers 500 naming it, never a fallback shell; test `TestLauncher` in `test_term_api.py`);
- tests `tests/test_term_ptyhost.py`, `tests/test_term_api.py` Pane 7's start also writes the role record `role.json` `{"role": "eureka", "repo"}`, kept for the pane's life and removed by forget (the
  host unlinks spec.json).

## `ccbridge/termclose.py`

- `termsess.listed` / `termsess.forget`.
- A Claude pane (1-6) exists while its dir has a state.json or a started.json (`closed` = neither): running, stopped, mid start, or its last start failed;
- any of them, pane 1 too, closes while ANOTHER one of the repo exists, the last Claude pane never (`LastPane`, a 400, nothing changed);
- pane 1 is listed while it exists or when no Claude pane does.
- The shell, Eureka and Overview panes neither count nor are held back.
- Check and removal hold the repo's close lock (`<home>/term/close-<hash>.lock`, flock), taken before any pane lock (order: close lock -> `termsess._lock` -> the pane dir's flock);
- nothing holding a pane lock may close a Claude pane.
- `exists` takes no lock: the panes read never waits for a slow start.
- A start-again (`prelude`) of a pane `closed` since its stop is refused.
- Tests `tests/test_term_first_pane.py`.

## `ccbridge/termws.py`

- RFC 6455 WebSocket, server side, stdlib only: `handshake_error(headers)`, `accept_key`, `WebSocket(rfile, wfile)`: client masking required (else 1002), RSV / unknown opcode / bad control frame / bad
  continuation: 1002, text and binary reassembled from fragments, ping -> pong, close handshake, a message over `MAX_MESSAGE` (1 MiB) closes with 1009;
- keepalive helpers `set_timeouts` / `start_keepalive` (F9);
- tests `tests/test_term_ws.py`, `tests/test_term_ws_idle.py`

## `ccbridge/termctx.py`

- the Terminal tab's context meter: `usage(repo, pane)` -> `{context_tokens, tokens_today}` from the Claude pane's conversation transcript (session id from `~/.ccbridge/term/sessions.json`; last
  assistant usage input + cache creation + cache read, skipping `<synthetic>` / all-zero usage lines and never taking ctx from `isSidechain` lines, review R2 D02; today's tokens deduplicated by
  message id; tail read cached by size / mtime / inode, first read capped to 4 MiB);
- used by `/api/term/panes`;
- tests `context_meter` in `tests/test_term_v2.py` `pane_entry(key, rp, p)`: one entry of `GET /api/term/panes` (`termsess.status` + prefs + `usage` for a claude pane; moved out of webterm for its
  450-line limit).

## `ccbridge/termrestart.py`

- a Claude pane (1-6, Eureka 7; never 0) restarts by itself when its rules change: `fingerprint(repo, pane)` (its role's pack, repo override) recorded in started.json by `termsess.start`;
- `stale`, `marker` (the pane entry's `rules`; its `busy` = what a restart would cut off: hook records, unsent input, then one `ps` for a background command, not the last round's first reason; the
  page's Restart button `onRulesRestart`: GET panes, confirm if busy / waiting and GET again after the answer (no longer stale: nothing is stopped; another reason: asked again), POST stop, POST
  start);
- `idle` (termhook's activity.json, the PTY host's input.json; `_scan`: no `shell-snapshots` descendant but the pane's own `ccbridge watch` (`only_watch`, strict; `exec ccbridge watch` leaves no
  shell: the bare watch process counts, `termscan._bare_watches`), no other command started with `exec` (a direct child of the session that leads its own process group, `termscan._execd`; an MCP
  server stays in the session's), no job runner the pane's stop would kill (ppid or inherited kill tag));
- `rearm` = the start-up message of a pane that had its watch armed or owns an open plan or task (`note_watch`; `termrecord.open_work`: the owner decides, not only the process list)
  (`restart={"message"}` -> positional prompt; `termrecord.go_on`: `tick --wait 0`, one `watch --once` over its own `--plan` / `--task` ids (`watch_args`: ids of ccbridge's own form only, at most
  `IDS_MAX`, else the watch over all), continue; in a pause: only look; a pane that owns nothing and had no watch gets none; else fixed text only, and of started.json's `rules` only a 16-hex
  fingerprint is used, else "unknown": the pane can write that file);
- `page_stop` / `page_start` (POST stop / start) do the same for a manual restart: `note_watch` leaves `rearm.json` in the pane dir before a stop, the next start that keeps the conversation carries
  the message, any start removes the file;
- `check_all` every `EVERY` s from `term_server` (`start_loop`), waits while the checkout is wired;
- below `pane_resume_max_tokens` `--resume`, above it a handoff written by a headless fork of its conversation (`termhandoff`) then a new conversation with it;
- old replay as `prelude` + separator;
- `restarts.jsonl` (an entry with `kept` is no restart: `termaccount`);
- off with `pane_auto_restart=false`.
- Tests `tests/test_pane_goes_on.py` (`-k pane_goes_on`), `tests/test_term_restart.py` (`-k pane_rules_stale`, `pane_restart_waits`, `pane_restart_context`, `auto_restart_watch`, `page_restart`,
  `restart_record`)

## `ccbridge/termasleep.py`

- a repo's Claude pane (1-6) does not fall asleep over its own open work.
- `unwatched(d, payload)`, called by `termhook` at a Stop (loaded by its path, `-I`; it makes the package importable itself): the turn's end is refused once, with what to do, when the pane owns an
  open task (no plan alone, none held without a start) and `termscan.armed` is False;
- never with `stop_hook_active`, for StopFailure, in another kind of pane, in a pause / Stop all, nor in doubt (every failure, a look over `LOOK_S` = 0.22 s: it runs in a forked child that is killed
  then; Linux: the process list from /proc, a sample over `SAMPLE_MAX` = 90 s).
- Refused for the watch alone the pane stays busy (`askdone`), and a plain-text question in that message stays open (`blocked`).
- What it owns: `term/open_work.json`, written by `sample` at each round of `termrestart.check_all` (every 15 s, later while a round restarts panes), so work begun since is not seen;
- a task closed since is (looked at again before a refusal; with the store on only at the next sample).
- `slept` (for `termrestart.check_pane`): the tasks `termwait.no_watch` names, unless a question is open or a pause / Stop all: a pane with current rules passes `_blocked` too, every other guard and
  the handoff are the restart's;
- logged as trigger `asleep` with `slept`.
- Once per episode: `note` keeps in intended.json `woken` what each task waited with ({task id: [events]}, `termwait.waiting_events`: the question's number, the proposed problem, a verification's node
  and when it was handed in, else kind and job);
- a task that waits with none of these any more is a new episode, an event on top of one of them is not;
- `termrecord.save_watch` drops what no longer waits (`marked`, `still`; not in a pause).
- Two repos with one folder name share an identity: each one's pane counts as owner of its tasks.
- Tests `tests/test_pane_asleep.py` (`-k turn_end_unwatched`, `asleep_restart`)

## `ccbridge/termlimit.py`

- a Claude pane (1-6, Eureka 7, `e:<owner>`; not one billed to the API) whose last turn the usage limit cut (activity.json `failed`, `rate_limit`) goes on by itself when usage is back.
- `look` (asked first by `termrestart.check_pane`): until then no restart of any kind ("waits for usage"), and an episode marked by a start whose first turn was cut is forgotten (`termasleep.forget`).
- `step` (each round): the proof, always later than the failure, is a pane's turn that began after it and ended well, or the probe: the smallest Claude model, one word, through `termhandoff.spawn` (no
  API key) with no tool, MCP server, setting or hook, only while a pane stands there, at most one per `EVERY` = 300 s and one at a time, killed after `PROBE_S` = 60 s, none in a pause, off with
  `pane_usage_probe=false`.
- A proof counts only while it is later than `gone`, the latest failure at the limit of any pane or probe: a pane held by a draft meanwhile waits for a new one.
- Then one start per failure through the usual restart and its guards, `APART` s apart, trigger `usage`;
- a start cut again within `QUICK` s needs a proof 15 min later than that failure, doubled each time up to 4 h.
- With a second Claude account the proof, `gone` and the probe's time are kept per account (`accounts` in the state file; main's stay on top): `accountlimit.pane_on` says whose limit a pane is at, the
  probe runs on that account, one at a time over all. An account on which no pane stands is not asked.
- State `term/usage_limit.json`.
- Board line: `termidle.stuck`.
- Tests `tests/test_usage_back.py` (`-k waits_for_usage`, `starts_once`, `probe`, `board_line`)

## `ccbridge/termagents.py`

- which subagents of a pane still run: `running(d, act)` = activity.json's `agents` without those whose end Claude Code wrote into the conversation (`<task-notification>` with `<status>` killed /
  stopped / failed / completed, as a message of its own, never quoted): no SubagentStop comes for every killed or failed one.
- In doubt it runs (no record, another form, its own transcript grew after that end).
- Used by `termrestart._turn`, `termidle`.
- Tests `tests/test_usage_back.py -k subagent`

## `ccbridge/termnext.py`

- a repo's Claude pane (1-6) whose last plan ended goes on with the next one.
- `<pane dir>/next_plan.json` {ended, sid, at, told, start}, under the flock `next_plan.lock`: `note` (by `task finish` / `abandon`, `plan refuse`), `forget` (by `plan take`; also when the pane is
  seen with an open plan).
- `pushed(d, payload)`, called by `termhook` at a Stop (loaded by its path, `-I`): no file, one failed look and nothing imported;
- else a forked child (`LOOK_S` = 4 s, killed then) asks `orch_nextplan.first`, and the Stop is refused once per ended plan and candidate (`told` is written before the refusal).
- Only in the conversation (`sid`) in which the plan ended, or the one ccbridge began for it with a hand-over (started.json `own_turn`);
- never for StopFailure, after a refusal for a question, in another kind of pane or in doubt.
- `event`: one line of `ccbridge watch`.
- Config `pane_next_plan`.
- Tests `tests/test_nextplan_trigger.py`

## `ccbridge/termrecord.py` / `ccbridge/termrestore.py`

- after a restart of the machine every pane that was running comes back: `termrecord` = `intended.json` (added by `termsess.start`, dropped by Stop / close / repo delete / forget, moved by rename,
  seeded at board start);
- `termrestore` = one pass per boot (boot.json `panes`; guards: hold window, `held`, loop, memory, spacing; no suite wait since 11 Dec 2026; Stop all: nothing until Restart all; `status()` /
  `--dry-run` list only panes not running) from `term_server` (`restore_panes`), `term restore --dry-run/--status/--hold/--go`.
- Tests `tests/test_pane_restore.py` (`-k pane_restore`) `termrecord.catch_up`: the first message, shared with the page's Start (`page_catch_up`, from `termrestart.page_start`: a pane `classify` calls
  pending), so a pane is told once per boot whichever path starts it;
- `start_owing`: a start that failed after its files went (or exited at once) leaves the facts in `rearm.json` (`owed`: times and yes / no only), the next Start says the same (also after a rules
  restart or Restart all that failed);
- `_left`: the file's one reader.
- `save_watch` (every 2 min in the board server, in its own thread `start_sampling`: also while the restore is held or `restore_panes` is off) keeps per pane `watch` and `unwatched` = since when no
  watch of it runs while its own task has ended or waits for it (for `termwait.no_watch`).
- Tests `tests/test_missed_wake.py`

## `ccbridge/ctxsched.py`

`pane_ctx_restart` schedule helpers: `pane_day` (local date minus `config.CTX_DAY_START_HOUR` = 6 h), `bad_key` (config validation)

## `ccbridge/termctxrestart.py`

- REQ-22's context-threshold restart (config `pane_ctx_restart`, off): `threshold(cfg, repo, pane, now=None)` (panes 1-6; `<repo>:<pane>` before `<repo>`; Overview pane "ov": key `overview` only; a
  value may be a schedule `{"YYYY-MM-DD": tokens | false}` by pane-day, 06:00 local boundary, a missing date = off), `due`, the no-loop mark `mark` / `marked` / `started` (`term/ctx_marks.json`),
  floor `MIN`;
- `termrestart.check_pane` runs it (section "Context-threshold restart and pane attribution")

## `ccbridge/termscan.py`

- what runs under a pane (`termrestart._scan` = `scan`): its Claude Code shells, which of them are only its `ccbridge watch` (the Overview pane's: `ccbridge overview watch`; by text, `only_watch`, or
  by live subtree, `_tree_watch`: a python `-m ccbridge watch` or its `sh .../ccbridge watch` launcher, whose own whole subtree is the watch's, plus only short helpers like `sleep`/`grep`/`tail` (an
  unreaped one shown as `(name)`: by that name; Claude Code's `grep` as `ugrep` or a bare `(x.y.z)`, unless it runs programs: `--filter`, `-Q`) and forks of the shell (also a bare `(zsh)`), only when
  its text names no other program, `_runs_only_helpers`), the job runners its stop would kill (in its tree, or its host's kill tag in their environment: `proctree.env_tags`, a sysctl per runner, no
  `ps`).
- `one_table()`: one `ps` per rules round and per panes poll of the thread;
- `renew()` before a stop

## `ccbridge/termhook.py`

- run by a claude / Eureka pane's Claude Code hooks (`termlaunch.hooks`, `-I`; the pane dir on its command line, `DIR_SLOT` filled by `termsess.start`: no env var): records start (not compact) /
  prompt / stop (Stop, StopFailure) / idle (idle_prompt: Esc-interrupted turn) / wait / subagent events in the pane dir's activity.json, plus `ask` / `ask_at` (askq / askdone: PreToolUse / PostToolUse
  AskUserQuestion, perm: permission_prompt, elicit: elicitation dialogs, stop: "asked" when the turn's last assistant text asks Ve something in plain text (`plain_question`, in `termask.py`), read
  from `last_assistant_message` or a bounded tail of `transcript_path`, only the boolean kept; a `perm` while a question is open stays that question; the first `start` after an automatic restart takes
  over started.json's `asked_at`; `sid`: the session id of the last start (startup / resume / clear, a UUID only), the watch cursor's conversation);
- `refuse` of `askq_file` comes first at askq: section "Questions during a run".
- `blocks`: a Stop whose text asks in plain text prints `{"decision": "block", "reason"}` (its only output) and stays busy, so Claude asks with AskUserQuestion;
- not when `stop_hook_active`, for StopFailure, after an AskUserQuestion in the same turn (`used_dialog`: `dialog` in activity.json, set at askq until the turn's end, else the transcript's tail), or
  twice in a row;
- a Eureka pane (role.json; it has no AskUserQuestion) is refused with `EUREKA_REASON` (`req ask` to its orchestrator, then one status line) and its next Stop is judged by its text alone ("asked" only
  if it still asks);
- never in the Overview pane (started.json `pane` "ov", by its dir: it never asks, its waits for Ve are facts: no block, no "asked"; state still recorded, `test_overview_stop_hook_never_blocks`).
- `blocked` in activity.json = this hook refused a Stop of the current turn (until the next prompt / start / askq): the next Stop of that turn (`stop_hook_active`, or StopFailure) is "asked" whatever
  its text says, unless its last line is `NO_QUESTION` (the reason asks for it when Claude was not asking);
- a Stop another hook kept going is judged by its text.
- `_load` drops fields of a wrong type, the next event writes the file whole.
- Tests `tests/test_termhook_ask.py`, `tests/test_eureka_asks_orch.py`, `tests/test_term_restart.py -k pane_restart_waits`, `tests/test_term_restart_r2.py`

## `ccbridge/termtyped.py`

- `typed`: what Ve types in a pane, for the PTY host: input.json {"at", "draft", "sent", "esc", "digit"}, without what the terminal sends by itself (`NOISE`: focus, mouse, xterm's replies to queries
  in the replay).
- Tests `tests/test_term_restart_r3.py`, `tests/test_term_review_r3.py`

## `ccbridge/askq.py`

- the queue of questions for Ve: `add`, `note`, `answer`, `board_answer` (the board's), `record_answer`, `withdraw`, `take`, `untaken`;
- `holds` (such a pane is not free: `orch_take`, `termnext`);
- who may do what (section "Questions during a run").
- Tests `tests/test_askq.py`

## `ccbridge/askq_file.py`

- its files, and what `termhook` does with them: `refuse`, `opened`, `stop_reason`, `stored_since`, `waiting`;
- loaded by its path, imports nothing of ccbridge

## `ccbridge/askq_text.py`

- `without_queued`: a turn's last message without the sentences that only name waiting questions (`only_names`: one with any other word stays);
- `rounds_question`: text, options and `parks` of the question at the review cap (`workflow_file.rounds_ask`);
- loaded by `termhook` by its path, imports nothing of ccbridge

## `ccbridge/askq_phase.py`

- `phase.json`, from which the hook tells whether a plan runs: `refresh`, `handed`, `plan_made`, `closed`;
- `check_config` of `ask_queue`

## `ccbridge/cli_ask.py`

`ask new, list, show, note, answer, withdraw, take`

## `ccbridge/askq_wait.py`

- how an answer reaches the pane that owns the question: `entries` (watch), `keeps` (a watch goes on), `lines` (`tick`, `board`), `first` (first message after a restart),
  `whole` (a turn that begins), `waiting` / `events` / `pane_waits` / `plans_of` (open work of a pane);
- reads only
- Tests `tests/test_askq_answer.py`, `tests/test_askq_wake.py`

## `ccbridge/askq_hook.py`

- `told(d, payload)`: what `termhook` prints for a turn that begins (UserPromptSubmit) and after a compaction (SessionStart `compact`);
- loaded by its path, asks `askq_wait.whole` in a forked child with a time limit
- Tests `tests/test_askq_prompt.py`

## `ccbridge/askq_mark.py`

- `needs_ve`, derived from the queue (`mark`, `renew`, `after`, `settle`), its rows and copies with the store on;
- `ask` (`Task.ask_ve`; `more`: `options`, `parks`, `rounds`, the last keeping the question of that round that waits), `line_done` (`log --done`)
- Tests `tests/test_askq_answer.py`

## `ccbridge/termask.py`

- `plain_question(text)`: does a turn's last message ask Ve something in plain text? Regex rules, vi + en, over its last two prose paragraphs and the lists around them;
- code, quotes, tables, URLs out;
- precision first (negated, conditional, past, future and only described asks are no; a question with something after it must be a request not answered there; in a list its intro counts).
- Loaded by `termhook` by its path, only at a turn's end (`-I` keeps ccbridge's folder off sys.path);
- not loadable: no question.
- Tests `tests/test_termhook_ask.py`

## `ccbridge/termaccount.py`

- a changed Claude account as a restart reason of its own (panes 1-6 and Eureka, not one billed to the API): `look` (asked by `termrestart.check_pane` before the usage wait) -> the account the pane
  goes over to, or why it is held (`unready`: folder, sign-in, setup, trust; the reason once in `restarts.jsonl` with `kept`, remembered in `term/account_waits.json`);
- `waits` (Pause, Stop all, an open question), `due` / `says` (the state in the marker's `waiting`; page: `term_poll.paintRules`);
- `fork` (the handoff on the old account, `fork_on`; on the new one at the limit), `again` (once more on the new one when the limit cut it), `has_talk`.
- Tests `tests/test_account_panes.py`

## `ccbridge/termsilent.py`

- a pane without a hook signal since its host's start: it stands at a question or notice of Claude Code itself;
- `idle` (`termrestart.idle`, and for a due account move alone also a pane whose conversation certainly never began, `_holds`), `handoff` / `instead` (the handoff of exactly
  that start, by started.json `first`);
- `items` (with `termidle.stuck`: board, tick, watch) and `needs` (Home's "Needs you", `boardfacts.needs_you`) from `standing`, `TOLD_S` after a start with `own_turn`.
- Tests `tests/test_account_notice.py`

## `ccbridge/termrefused.py`

- a tool call that auto mode, a deny rule or a hook refused in a pane (ARCHITECTURE "A refused call of a pane");
- `hooks` (added by `termlaunch.hooks`), `note` (the script's side: `denied` / `batch` / `ran` into `refused.json`), `refusal` (known by its text), `masked` (no secret kept);
- `needs` (Home's "Needs you", `boardfacts.needs_you`), `dismiss` / `web` (`POST /api/term/refused`).
- Tests `tests/test_pane_refused.py`, `tests/test_pane_refused_clears.py`

## `ccbridge/termhandoff.py`

- the handoff of a long pane conversation: a headless `-p --resume <sid> --fork-session` run in the pane's cwd (only Write, one `Edit(//file)` allow rule, `dontAsk`, no MCP / hooks / skills),
  `TIMEOUT` then its tree killed (`proctree`);
- the file in the pane dir (worker-denied) accepted only with this request's nonce and a later mtime (`read`).
- Tests `tests/test_term_restart_r2.py -k pane_handoff_trusted`

## `ccbridge/ptymodes.py`

- `Modes.feed(data)` (called by `ptyhost.output`, returns data) folds DECSET / DECRST of `KEEP` (alt screen 47/1047/1049, mouse 1000/1002/1003/1005/1006/1015/1016, focus 1004, paste 2004; RIS clears;
  parameters looked up as bytes, never `int()`; an unfinished sequence kept up to `CUT` bytes) with the output offset each was set at;
- `prefix(len(ring))` = the modes on now whose sequence lies before the ring's first byte, sent by `ptyhost.accept` ahead of the replay (P4: a fresh page of a long fullscreen Claude session keeps
  mouse tracking);
- the page adds no mode of its own;
- `RESET` starts termrestart's separator.
- Tests `tests/test_term_pty_modes.py`, `tests/test_term_review_r3.py -k term_modes`

## `ccbridge/termframe.py`

- `_cut(data)` (the last alternate-screen frame): applied only by `webterm.bridge` to a STOPPED pane's replay.
- When the stream's last leave of the alternate screen (1049/1047/47) follows its last enter and only control bytes follow it (an exit sequence, e.g. Claude Code's on SIGTERM at shutdown), the stream
  is cut before the leave and `INPUT_OFF` appended (mouse, focus, paste, kitty keyboard off, cursor on): the page shows the last frame, not the empty main screen.
- Else, a running pane's stream and the restart prelude (`termsess.replay`): unchanged.
- Size (T1): the host records the PTY size over the ring (`Sizes`; state.json `sizes` = [[offset, cols, rows]], first at 0);
- `stopped_view` / `view_parts` send a text frame {"type": "size"} before the bytes drawn at that size (a ring that overflowed starts at its frame's last alternate-screen enter);
- `term_conn.view` (and `attach`, when its socket finds the host gone) resizes the xterm in order with its writes and no fit reflows it until a start (the card scrolls).
- A restart's prelude keeps the old state's sizes (`termsess.start` -> spec.json `prelude_sizes` -> `Sizes.prelude`, shifted by the ring cut);
- the spawn size starts where the new output does.
- Tests `tests/test_stopped_frame.py`, `tests/test_stopped_view_size.py`

## `ccbridge/termwait.py`

- `pane_ask(dir)` -> (kind, at): activity.json's `ask` (question / permission / elicitation / asked, written by `termhook`) while its host lives (`alive`: pid + `host_start`, one `ps` a minute per
  waiting pane) and no answering key came since (`ANSWERS`: question none, its hooks end it; permission Enter / digit / Esc; elicitation Enter / Esc; asked Enter);
- `open_ask` the same without the host (termrestart carries "asked" over a restart: `termsess.start(asked=)`);
- `all_waiting(names=, ps=)` over every pane dir's started.json (key, pane: an int or `e:<owner>`), only what waits for Ve: `for_ve(pane, kind)` is false for a Eureka's "question" / "asked" (its
  orchestrator answers), so no notification, title count or repo marker shows one;
- its permission / MCP prompts count and notify.
- Carried by the panes poll (`termpoll`, ~1.3 ms for 30 panes).
- `no_watch()`: the panes 1-6 with an ended or waiting task of their own (`waiting_events`: with what each waits for; runs.json `needs` of the orchestrator; no plan, held follow-up or
  queued merge) and no watch for more than `NO_WATCH_S` (5 min, from intended.json `unwatched`, the pane's start or its watch's last line, whichever is latest), looked at again before it is said: the
  pane entry's `no_watch` ("no watch armed" in the card's rules line, `term_poll.paintRules`) and one line in `ccbridge board` (`no_watch_lines`);
- no "Needs you" item, no notification.
- Tests `tests/test_pane_goes_on.py` (`-k no_watch_armed`), `tests/test_term_waiting.py`, `tests/test_term_waiting_badge.py`, `tests/test_term_review_r3.py`

## `ccbridge/termnotify.py`

- `Notifier.round()` (thread `start_loop`, every 5 s, started by `term_server`): one `notify-send` (`notify_send`, see "Linux") per waiting episode (pane + `ask_at`), the text only "<repo
  folder>: pane
  N (or: Eureka of <owner>) is waiting for you (question|permission)" as an argv item after `--` (no shell), none for a Eureka's question
  (`termwait.for_ve`), at most one per repo per 60 s, episodes waiting at the first round are seen, `term_notify` false: off.
- The thread then runs `termidle`'s round;
- `clean` / `post` / `enabled(*keys)` are shared with it.
- Tests `tests/test_term_waiting.py -k notify`

## `ccbridge/plan_notice.py`

- `Round` (last round of `termnotify.start_loop`, a look every 10 s, no board tab needed): one notice when a plan begins to need Ve (it or an open task of it carries a question; a second question
  while a told one is open is no new beginning) and one when it finishes, through `termnotify.post` (the desktop, whose click opens the app there, and `ntfy`).
- Told ids in `~/.ccbridge/plan-notices.json`, written before the post, so no reload, restart or crash repeats one;
- the first round ever and rounds while `term_notify` is off only mark.
- A click on the first opens the plans dialog of the question's repository (`question_route`; Home when the Terminal does not list it), on the second the plan;
- Text: repository, short plan name, a fixed phrase;
- no task text.
- Tests `tests/test_plan_notice.py`

## `ccbridge/ntfy.py`

- `send(title, body, tags=())` POSTs to `<ntfy_server>/<ntfy_topic>` (empty topic: off) from a daemon thread, 5 s timeout, failures printed once per 60 s;
- `notify(msg, tags)` (called by `termnotify.post` and `mergeq.add_result`: merge done / failed / conflict, text = fixed phrase + repo folder name) carries no link: only the app shows the board;
- The POST always verifies (`ssl_context`: CERT_REQUIRED + hostname);
- a Python without a CA file or folder loads `/etc/ssl/cert.pem`, never an unverified connection;
- `ccbridge doctor` shows a `phone notices` row only when a topic is set (no network call, no topic printed).
- Tests `tests/test_ntfy.py`, `tests/test_ntfy_ca.py`

## `termnotify.Closed`

- 5th round: "pane N of <repo> closed" when a pane in `termrecord`'s intended-running record (panes 1-6) was seen running and `termsess.status` says gone for 20 s;
- never during Stop all, after Ve's Stop / Close (they drop the entry), for panes stopped at board start, or on a failed `ps`.

## `ccbridge/termidle.py`

- a repo gone quiet.
- `Watcher.round()` (called by `termnotify`'s thread, looks every `EVERY` = 15 s): each look also replaces `_running`, read by `running(listing)` (no process started): per repo folder the counts
  `COUNTS` = `turns`, `background` (subagent / background command, no turn), `jobs`, `queued`, `reqs`, also for repos without a pane;
- unknown counts as nothing.
- Per repo with a running Claude pane (1-7, `e:<owner>`) ACTIVE / UNKNOWN / QUIET from the panes (`termrestart._turn` / `_background`, both also behind an open dialog; `_dialog` = `termwait.pane_ask`
  or activity.json `wait_at`, an `agent_needs_input` not answered yet), then from `Work` (task.json, last jobs, task-less jobs by cwd, REQs; read once per look, ~50 ms for 490 tasks + 780 jobs, only
  when some repo's panes are quiet).
- Quiet for `QUIET_FOR` = 120 s (monotonic) -> its state in `states()`, {key: null | {kind done | waiting, since, open_tasks, open_reqs, asks}};
- "waiting" = an open task (no plan), an open REQ or an unanswered question (`asks`; not a Eureka's: `termwait.for_ve`).
- `words`: "waiting for you" only with `asks`, else the orchestrator has not continued + counts + what Ve types;
- `quietText` on the page says the same.
- **Armed**: only activity seen (ACTIVE, or a hook `turn` / job id that is new since the last look) arms a repo, its notification disarms it;
- first seen quiet (board restart, new pane), UNKNOWN (no hook record, `ps` failed) and a pane restart never arm.
- `_own`: the first turn (activity.json `first`) of a session started with ccbridge's own message (started.json `own_turn`, written by `termsess.start`) does not arm unless a job, or a task's / REQ's
  status, changed or agents / background work ran.
- Turns seen are kept per watcher as (pane, time), so no clock change or folder swap makes an old one new.
- Repos are keyed by the folder's (st_dev, st_ino): a rename keeps the episode;
- without a running pane for `FORGET` = 120 s a repo is forgotten (stopped, not restarted), but not while a running pane names its missing folder.
- `_background` (one `ps`) is not asked again for a pane until its hook record changes.
- `term_notify` / `term_notify_idle` false: disarmed, the states go on.
- Tests `tests/test_termidle.py`

## `ccbridge/termpoll.py`

- `GET /api/term/panes` answers, called by `webterm.route`: `?repo=K` (`panes_answer(key, repo_path, listing)`) and `?markers=1` (`markers_answer(listing)`, same login / token rules; the page asks it
  while no repo is open: `repos_version`, `waiting`, `quiet`, `running`; page: `term_poll.pollMarkers`, `term_base.runningText`, `.trunning` in the repo list): the panes' entries plus
  `repos_version()` = sha1 of (st_ino, st_size, st_mtime_ns) of `term/repos.json` and `term/rename_status.json` (two stats, ~45 µs), also on the 404 of a gone repo;
- the page re-reads the repo list only when it changes;
- `waiting` (`termwait`), `quiet` (`termidle.states()`, + the asked repo) and `running` (`termidle.running`).
- Each Claude pane 1-6 of `?repo=K` (and of `names`, the repo list's lines) gets its title `name` and `plans` from `pane_title(rp, pane)`: `<n> · <plan's title>`, of several open plans the one it
  works on now and ` +<how many more>`, with none `<n> · free`;
- `plans` = number and whole title of every open plan (the tooltip; where one is of another repo, each names its repo);
- control and direction characters are removed;
- one look at `names.owned_live`;
- a names failure, or a names.json or plan's task.json that is there but cannot be read (`_unread`, from what `names` cached): no name, never "free".
- Eureka's panes, and all panes on the Home page (`boardfacts`), have `pane_name(rp, pane)` (P49 · T5): `names.owner_label` of the identity `orch_ident` gives it
  (`<basename of the repo's realpath>/p<N>`, 7: `/eureka`): `<repo> · pane N`, `P1: <title>`, `✓ P1: <title>`, `<repo> · Eureka`, and where `owner_label` joins open plans (`P3 + P4`), not that but the
  one the pane works on now with how many more: `P2: <title> +2` (`_several`; a plan of another repo keeps its repo's name before it).
- Works on now (`_works_on`): the open plan whose task or review has the latest started job that still runs;
- none runs: the one whose task or review changed last (task.json `updated`, or its job's end);
- nothing known: the lowest P.
- The last answer stays until another plan is strictly ahead (kept in the server's memory, `_shown`).
- A task is a plan's by its task.json `plan` (a review: its task's), not by its number: a `--req` task counts, a released one does not (`names.works_of`).
- Read for it: the index's plan -> possible tasks and reviews map (every plan a task was numbered in; a `--req` task's by its `plan` when the index is built), their task.json and each open one's last
  job's meta.json, all cached by stat;
- a runner is looked for by pid (`proctree.probe`), never `ps`, no ledger (a pid the system gave to another process still counts).
- `plans` = the full labels of all its open plans (where repos mix, every label names its repo: `beacon P1: …`), else [];
- a name over 200 UTF-16 units has its title cut with `…` so the page's cut leaves the `+n` (`_fit`), and the header keeps `+n` whole when it cuts the title (`.tmore`);
- the shell none;
- a names failure: no name, the poll goes on.
- Cost: the names index (four stats) and a stat per plan dossier, plus, for a pane with two or more open plans, one per task and review of those plans;
- a task.json re-read only when it changed;
- `?markers=1` never calls `names`.
- The page (`term_card.paintName`, from `apply`) shows `name` as the card's title, as text, and `plans` as its hover;
- dialogs and the buttons' names (`def.title`) say `pane <n> · <title>` (`term_base.spoken`);
- no or a bad name keeps "Claude Code N".
- Tests `tests/test_term_repos_live.py`, `tests/test_term_pane_names.py`, `tests/test_web_term_names.py`

## `ccbridge/term_server.py`

- the terminal server of one person (`python -m ccbridge.term_server ROOT`; docs/design/APP-ONLY.md, "The terminal server"): `/api/term/*` through `webterm.route` on `H/run/term.sock` (0600, no port)
  and the loops of the panes (`termrestart`, `termrestore`, `termnotify`); with config `door` on it tells the core its pane hosts (`store_door_panes.start_loop`).
- `caller(uid)`: only the board's user id;
- `boardsock.PERSON` must be there once and name this home's person, else 403.
- `/api/term/waiting` answers the board alone.
- Tests: `tests/test_term_server.py`, two people: `tests/test_two_persons.py`

## `ccbridge/term_start.py`

- the board starts and watches it (`watch`, from `graphserver.serve`; a look every 2 s): ended = started again, ever later when it ends at once;
- replaced at a board's start, from the main checkout only: other code, and by the systemd service's board one that no board of the service started (`by`, handed on from the board).
- a server that lives but answers no request for `DEAF` = 60 s is ended and another started, by the main checkout's board or the one that started it; the panes' hosts go on.
- `reach(at)`: a connection to somebody's terminal server for the board, which waits for one that is just coming up; in the core also for another
  person's within `GONE` s of its last answer or of the core's own start (`BACK_WAIT`): `factory update` replaces those programs too. Nothing was sent.
- `doctor_row`.
- No unit, no command

## `ccbridge/person_runner.py`

- `python -m ccbridge.person_runner`: the terminal server as the one program of a person, with their pause round, `recover`, `card_slot.start_loop`, `queue_round.start_loop` and `people_sums.start`
  after a restart (docs/design/STORE.md 5.1, "What runs for a person, as built");
- for a home whose own board does not run there; a second one: exit status 3. The unit's template: `deploy/person/factory-runner.service`; nothing installs it.
- Tests: `tests/test_store_person_service.py`

## `ccbridge/termauth.py`

- the Terminal tab's logins.
- A login is 64 random hex (`new_login`), sent as the header `X-CCB-Login` (`boardsock.LOGIN`);
- three processes make one, each behind `refuse_inside_worker()`: the app's window (`deskapp.mint`), `eureka_pane`, `boarddial`.
- `logins.json` (0600 in the 0700 `term/`, flock `logins.lock`, `_logins`) maps sha256(value) -> {exp, `fixed` for a `ttl` login}, so reading it gives no login;
- expired ones are pruned, at most `MAX_LOGINS` kept, a record with `port` (a browser's, from before the app) is dropped when read.
- `still_valid(value)`: the digest compared to every record in constant time, re-read per request.
- `renew(value)` (called by `webterm.route`): a live login whose expiry is <= now + `MAX_AGE` (30 days) - `RENEW_EVERY` (24 h) gets exp = now + `MAX_AGE` under the flock;
- never a `fixed`, expired or revoked one, never creates a record.
- `revoke(value)` drops one (a closed window, the end of `eureka_pane`'s call or of `app dial`), `revoke_all` (`ccbridge term logout`) every one.
- Tests `tests/test_term_auth.py`, `tests/test_term_renew.py`

## `ccbridge/termlaunch.py`

- run board Terminal tab launcher (Contract B).
- `pane_command(repo, pane, *, fresh)` / `describe` (+ env keys removed / added): pane 0 `$SHELL -l` (`login_shell`: one that exists);
- panes 1-6 (`CLAUDE_PANES`; `model` / `effort` -> `--model` / `EFFORT_FLAG`, validated by `check_choice`; a resumed conversation with no model choice gets `--model default`, else it keeps its old
  model; a new one gets no `--model`) `find_claude` + `--permission-mode auto` + `--settings` (`settings()`: allow Edit / Write under `~/.ccbridge/briefs|scratch|reports/` in `//`-absolute and
  realpath forms, glob chars escaped, no edit deny: the rules say when the panes edit) + `--append-system-prompt build_prompt(repo, pane)` (the `orchestrator` pack of `rulepack`, without one its
  `FALLBACK`, + `facts`: repo name / path, pane and siblings, standard check from `orchestrator_rules/repos.json` else CLAUDE.md, the command that shows the repo in the app (`board_open`), notes /
  reports paths; + `~/.ccbridge/term/overrides/<name>.md` capped at `OVERRIDE_MAX`, appended last as "Repo notes from Ve" with lower precedence: the rules win on any conflict, notes cannot relax stop
  conditions, the no-API rule or the delegation rule) + `--session-id` / `--resume` (`session_for`: `~/.ccbridge/term/sessions.json` under `sessions.lock`, atomic, resume only when Claude Code stored
  the conversation, corrupt state = new id) + `--chrome` (Claude in Chrome) unless config `term_chrome` is false: panes 1-6 only, never pane 0 (`-k pane_chrome_flag`; workers: see `runner`; browser
  rules: `orchestrator_rules/src/`);
- `ValueError` for a pane outside 0..7 / a non-directory.
- `pane_env`: minus `API_KEYS`, `MARKERS` (beacon / job kill tag / parent Claude Code session vars), beacon_home and ccbridge's checkout on PYTHONPATH;
- claude panes get `CCBRIDGE_TERM_PANE` (a label; no secret in any pane env, R2 A01: `TOKEN_VAR` is only stripped, the retired `orchestrator.token` is neither written nor read);
- `orch_base.refuse_inside_worker` lets `CLAUDECODE` pass only by process ancestry (`orch_base.pane_host_ancestor`, see the invariants).
- Tests `tests/test_termlaunch.py`, `tests/test_termlaunch_review.py` (R2 A01 no token, N1 `override_precedence`) Pane 7 = `eureka_launch.command` (env `CCBRIDGE_TERM_PANE=<name>:eureka`, no model /
  effort).

## `ccbridge/termnotes.py`

- `part(repo)`: Ve's notes for the repository in a pane's prompt, by `termlaunch.files_name`, cut at `OVERRIDE_MAX`;
- notes that only another repository of the same name has are named, not loaded

## `ccbridge/autocompact.py`

when an orchestrator or Eureka pane compacts: `check_config` (`pane_autocompact`), `known` (does this program's `--help` name `--autocompact`: asked once per program file and process; no answer = no
flag), `pane_args` (for `termlaunch.describe` and `eureka_launch.command`, new and resumed; not pane 0, no worker)

## `ccbridge/termscroll.py`

- the wheel's speed in a Claude or Eureka pane: `check_config` (`pane_scroll_speed`), `saved` (did the user save one with `/scroll-speed`), `screen` (what `termlaunch.screen_env` sets);
- section "Scrolling: the input box stays in place"

## `ccbridge/web/transport.js`

- the page's one way to the board, first in `index.html`: `ccbTransport.request` (as `fetch`), `openPane` (a pane's stream), `deliver` (called by the window).
- `reload()`: asks the window (`{op: "reload"}`, its Reload button's way, `deskapp_panes.message`)
  when `ccbShell.reloads`, else reloads the page. The runs polls' `X-Ccbridge-Web` header goes to `newversion.js`.
- With `window.ccbShell` messages, else `fetch` and a `WebSocket`;
- no other page file names those (`test_transport.py`)

## `ccbridge/web/term*.js`

- the Terminal tab's scripts, split like the board's (<= 500 lines each, classic, sharing `window.ccbTermParts` = `L`; none in `index.html`: `board.js` loads the entry `term.js` on the first visit
  through the board's one loader (`window.ccbLoadAsset`, fixed list, each file once; `eureka.js` asks the same one), which loads its parts and sets `window.ccbTerm` to a promise, rejected when one is
  missing or broken: `board.js` shows its note).
- Pure: `term_base.js` (with the xterm adapter: `imeInput` there takes input-method text, keydown 229 / compositions / bare `input` events, away from xterm's own handling and sends each change of the
  hidden textarea once, as DELs and new text (WebKit's U+00A0 for a space at the end counts as a space, one in the event's own text stays); text dropped on the terminal goes out as a paste).
- View parts, `L.parts.push((A) => ...)`, run in order by `createTerm`: `term_select.js` (`termSelect(t, elem)`, called by the adapter: a plain drag selects also where the program tracks the mouse,
  the copy key takes the text of the release; see "Scrolling"; `tests/test_term_select.py`), `term_core.js` (state `S`, elements, skeleton, API calls, adapter, theme), `term_menu.js` (confirm, "+"
  menu, keys), `term_accounts.js` (the Claude account on a repository's row),
  `term_repos.js` (repo list, new, delete), `term_conn.js` (the pane's stream (`openPane`), fit, start / stop), `term_keys.js` (`fontSize`; `holdBack`, put on before the adapter, drops
  the repeats of a held Backspace once another key came, and guards against a stalled pane: once 8 Backspaces got no output, a held one repeats only every 250 ms until there is output; any output lets
  all through, so a program that needs e.g. 50 ms for each key and draws each one keeps a backlog; a separate press always passes; `tests/test_term_ime.py`), `term_pace.js` (output in step: while the
  page's panes print much, held briefly and written joined, order and callbacks kept; a `reset` drops what is held; an echo, a replay and a new pane's first 2 s never held; `firstScreen`: the other
  cards' terminals are built once Claude Code 1's text is drawn; a synchronized redraw, mode 2026, written once its end is here), `term_card.js` (pane cards, layout, model / effort), `term_poll.js`
  (poll: waiting, rules Restart, Eureka card; Restart asks at once from the page's state, `reread` follows).
- While `document.hidden` the runs, Terminal and Log polls fetch nothing;
- visible again: at once (`tests/test_web_visibility.py`).
- `term_keep.js` (the last two repositories left stay alive off the page: sockets, terminals and output go on, no size is sent; back again, `term_poll.settleWoke` gives each pane without a live socket
  the state in the server's first list, and its socket or last screen; going back never starts a pane, Claude Code 1 included (only a first opening does); back on the page at once, then the server's
  list; ended when the tab is left; `tests/test_term_keep.py`).
- Opening a repository for the first time (`term.js` `openRepo`, `drawFrames`; the parts are in `term_keep.js`): in the turn of the click a card for each pane the last poll's `slots` name, with its
  name (`names`) and state and still bars in its body (`addFrame`); it starts, connects and sends nothing and its buttons are off. The server's list goes onto the same cards (`framesTo`: one more, one
  less); then `connect` as before. A new terminal stays under the bars until its first output, 0.4 s at most (`cover`): Claude Code 1's text is there at once, the others fade in in order. The fade
  is `shell.css`'s `.m-list`, taken off after 0.3 s and at leaving or Maximize, so it plays once. Nothing known: an empty area, "Loading…" after 0.4 s. A read that failed is said above the frames; an
  unknown repository (404) has none (`tests/test_term_keep.py`, `Opening`).
- Entry: open / close a repo, `show` / `hide`.
- A new file: `index.html`, `term.js`'s node list, `TERM_PARTS` in `tests/test_web_board.py`.
- Tests `tests/test_term_split.py`
