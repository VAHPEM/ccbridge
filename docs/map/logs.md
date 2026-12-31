# logs

`ccbridge log`, `read` and `find`, the watch, the Overview feed, the quiet mark.

## `ccbridge/helper_quiet.py`

- the mark `quiet for 34 min at: <step>` on a running beacon job without a record for `helpers_quiet_min` minutes (config, 20; 0 = off; a plain rule, no model).
- `last_record(g)`: when graph.json last got evidence, a candidate (`propose_done`), a verdict (`verify`, `verify_forced`) or a closed step (`status`), the title of the step it is at, and whether it
  waits (open question, pending candidate, paused, only proposed / blocked problems left);
- `webread.slim_graph` keeps it as `last`.
- `mark(cfg, job, meta, run, graph, now)` -> `{min, step}` or None, counted from that record or the job's start, the later one.
- None: another kind of job, a usage-limit wait, graph.json missing or broken, or a command's output grew in the last 5 min (`grew`: a background command's
  `<tmp>/claude-<uid>/<cwd>/<session>/tasks/<id>.output`, or a file in the job's folder, at any depth, that is not in `OWN`; `FILES_MAX` = 500 entries looked at, level by level).
- Session files do not count: they grow with every message, and every 30 s while a foreground command runs, printing or not.
- Not seen, so the mark stands: a foreground command's output, a file elsewhere, a temporary folder only the job sees, a file in the job's folder behind `FILES_MAX` others.
- Shown on the row of `board` / `tick --rows` (`orch_board._line`, after the usage limit) and on the Plans page (runs.json's `quiet` by `annotate`, absent without a mark; a row's `quiet` in
  `/api/plan|task/<id>.json`);
- never an item, a signal, a notice or a watch line.
- Nothing is stored.
- With 10 running jobs (small test files) a page poll went from 1.3 to about 1.5 ms, 1.9 ms with all ten marked;
- the text of `board` from 3.4 to 3.6 ms, 4.1 ms.
- Tests `tests/test_helper_quiet.py`

## `ccbridge/cli_watch.py`

- `cmd_watch` / `watch(cfg, task_ids, plan_ids, interval, rounds, once, cursor)`: `refuse_inside_worker`;
- every round `orchestrator.tick_items` (starts queued tasks like `tick`), each item's `signals` not in the caller's cursor -> one `event_line` (`<task>: <event>: <what to do>`, at most `LINE_MAX`;
  question, candidate, proposed problem, job ended, stall, done = waits for finish, started, usage; `state:queued` is no event);
- `--task` / `--plan` (a plan's tasks via `task.json` `plan`) filter;
- a watched task reaching done / abandoned prints once, all of them -> exit 0 (a plan item itself never counts, review R2 C01).
- Each round runs in `_round`;
- an exception prints `watch: error: <type>: <msg>` and the loop goes on (R2 C02);
- `ERROR_MAX` (10) failing rounds in a row -> exit 1.
- Tests `tests/test_cli_watch.py` The caller's role picks the REQ / goal events (`orch_reqtasks.eureka_items`);
- asked at the start, and again each round while it is `eureka?` (a failed `ps`).
- `--once`: exit 0 after the first round that printed (a pane runs it with Bash `run_in_background`, no 30-min Monitor cap, and starts it again per wake).

## `ccbridge/watch_own.py`

- `filter_for(me, cfg, all_t)`: what a factory pane's bare `watch` prints, None for a caller that is no pane;
- used by `cli_watch._round`, not with `--all` or `--task` / `--plan` / `--req`;
- task and merge items by `orch_quiet.Owners.whose` (mine / other / free; free: the task's repository);
- others by the tasks they name, else their `repo` (a REQ or goal also its opener); orphan plans and whatever cannot be read: shown;
- an owner that runs only in another repository of the same folder name (`orch_owner.pane_repos`): free
  (the caller's own only while a pane of the task's repository is live).
- Tests `tests/test_watch_own.py`.

## `ccbridge/watch_cursor.py`

- what a watch printed: `Memory` (per process: app chats, no pane) or `File` per pane identity (ancestry, never env; an owner's Eureka has no address, so its identity here is real repo path +
  `e:<owner>`, `owner_eureka`) at `<home>/watch/<sha>.json` {v, conv, keys}: `claim(entries, present)` reads, filters, writes (`jobs.write_json`) under `<sha>.lock` before printing (two watches of a
  caller: no double line, no lost update);
- a file that cannot be locked, read or written: that round answers from memory, the events still print;
- `KEEP_MAX` newest keys;
- a `s` (board signal) key absent from the board `GONE_S` s is dropped (the signal returning prints again);
- a candidate's key (`item_key`) also names its proposal (`pending_ts` of the board item's `pending`, `orch_board`): proposed again after a rejection it prints even when no watch ran in between.
- `conv` = the session id the pane's own SessionStart hook kept (activity.json `sid`: `/clear` is a new conversation), else the pane's sessions.json id (started.json repo + pane), else its host (an
  owner's Eureka: the id and its host, so a `--resume` restart prints its standing lines once more): another conversation drops the `sig` / `msg` keys, so after a restart into a new conversation open
  items and unread messages print again, done lines (`d`) and merge results not.
- `Row` (config `store` on): the same keys in `cursors`, printed first, then moved (`tell`), the flock held in between.
- Tests `tests/test_watch_cursor.py`, `tests/test_store_cursors.py`.

## `ccbridge/watch_sort.py`

- `TABLE`: each line of `watch` is ACT (wakes the pane) or INFORM (nobody has a next action); first row that fits; no row, or one that raises: ACT;
- `sort(look, item, sig)`; `Look`: one round's view (`rule_did`, `goes_on`, `sent_back`, `later`, `review_over`), by records and task state, not by the words of a line;
- `way` / `asked` (`orch_board`: item `asked`): the four ways of a question (docs/design/DISPATCH.md section 5), `MARKS` in its line;
- sorted anew each round: `later` ends after `LATER_S`, "a rule has it" after `GOES_S`; `quiet_key`: the INFORM line's own cursor key, so the ACT line still prints;
- `key_of`: a task's state line names the last review that a rule closed, so it prints again after a clean review (the close itself is INFORM);
- `landing`: the tasks of a batch whose results are not all written: their lines wait (`LAND_S` at most), so a batch is one wake.
- Tests `tests/test_watch_sorting.py`: a new row needs a case there.

## `ccbridge/watch_digest.py`

- `of(cursor, me)`: the INFORM lines of a pane beside its cursor (`<sha>.held.json`); None without a cursor on disk (app chats: every line at once);
- `keep` (written before the cursor has the key), `due` (`WAIT_S`), `show` (printed, then taken out): a kill may repeat a line, never lose one; what cannot be kept is printed;
- `_printed`: a kept line that was printed since under any of its keys (a state line has one per closed review) is left out of the digest;
- `count`: `wakes.jsonl`, a line per round, counted per merged task by `tests/tools/pane_wakes.py`.
- Tests `tests/test_watch_digest.py`, `tests/test_pane_wakes.py`.

## `ccbridge/watch_round.py`

- what one `watch` / `tick` / `board` / `overview watch` round looks at once: `one()` (this thread, this block; nested: the outer one): `load` (a JSON file, reached by `jobs.read_json` and the pane
  readers) opens a file again only when its `stat` changed, so a write in the round is seen;
- `host_info` (`termsess.host_alive`) answers from one `ps -A` (`jobs.ps_snapshot`), `table` (`orch_base.pane_host_ancestor`) from one `ps` tree.
- A row counts only while the kernel (`proc_pidinfo`) says the pid is still that process (`same`), else the pid gets its own `ps`;
- a failed `ps` stays None.
- `fresh()` / `anew()`: decisions that must look themselves (`refuse_inside_worker`'s pane check, a task's start, pane start / stop, every `jobs.locked` block);
- kills never read a round.
- `Snap`: `ps_snapshot`'s state, per thread.
- `Starter`: the parent pid at import;
- a changed `os.getppid()` ends the watch before its next round, one line, exit 0 (parent 1 from the start: never)

## `ccbridge/overview_relay.py`

- Overview relay (G-15): `orch msg <to>... --from-ve "<Ve's words>"` from the Overview pane.
- `check(text, to)` -> (ok, why, turn), all must hold, else the message goes out as plain information and the sender reads `not marked as Ve's: <why>`: (1) `_caller()`: `overview_ids.caller()`
  imported lazily (absent / raising -> False; env and `--as` never count);
- (2) the pane conversation `termctx.session_id(overview_ids.home(), "ov")` in that home's own project folder only (`_transcript`);
- (3) a typed turn (`typed_text`: `type` user, role user, not `isMeta` / `isSidechain` / `isCompactSummary`, no `toolUseResult`, no `tool_result` block, `<system-reminder>` / `<task-notification>`
  spans removed (Monitor / watch output arrives as a task-notification user turn, checked on real transcripts), `<command-` / `<local-command` / `<bash-` skipped; ccbridge's own argv first messages
  too: a turn naming `[ccbridge]` (handoffs, plan titles) or holding `overview_pane.FIRST`) of which the normalised words (>= `orch_plans.MIN_VE_WORDS`) equal, punctuation kept as typed, the whole
  turn, one whole line of it or the inside of a matching quote pair (`"..."`, `'...'` not inside a word, `“...”`) (`units` / `whole`; no sentence, `:` or `;` edges, so no cut-out "do not" or condition
  and no dropped `?`; `recheck` too);
- (4) its `timestamp` within `overview_relay_max_age_min` (240), not in the future;
- (5) the turn uuid not in `<home>/overview/relayed.json` nor a stored message's `ve_relay.turn` (`relayed_turns`): one marked relay per turn, every recipient in it (`all` / `repo:` / identities alias
  each other);
- a store unreadable or invalid refuses the mark and stays as it is;
- the marker `<home>/overview-relay.used` (outside the folder) keeps the newest relayed turn, and a store missing after first use is recreated with it as `floor` (`_recreate`; no valid marker: now):
  no turn at or before the floor is marked, newer turns are (`relay` checks, sends and records under `relayed.lock`, newest 500).
- Passed: `orch_comm.send` stores `from: overview` and `ve_relay {via, turn, turn_ts}`.
- Receivers: `marked(m)` = from overview + `ve_relay` + `recheck` (the turn uuid still holds the text) -> `Ve via Overview:` in `orch_comm.line_of`, `orch inbox` (`ve_marked`, recomputed, a stored
  value overwritten; `cli_orch._show`).
- `priority_words`: `plan priority` from the pane needs steps 2-4 (refused, exit 2);
- other callers unchanged.
- Receivers' text: the blocks on messages in `orchestrator_rules/src/`.
- Limit: a same-uid writer of the transcript or the stores could forge;
- workers get `worker_sandbox.relay_rules` (Edit / Write deny of `<home>/orch`, `<home>/overview`, `projects/**/*.jsonl`; Bash best effort, never complete, writes only (reads stay): a write op
  (`WRITE_OPS`) before a dir of theirs, or after `.ccbridge` before `orch/messages.jsonl` / `overview/relayed.json` (a repo's own files of those names stay writable), or a dir, `&&` / `;`, then a
  write op), `--mast` the OS boundary.
- Config `store` on: step 5 is the unique `messages.relay_turn` (`_relay_once`), the marker stays a file and keeps the floor of a lost store (`_base`).
- Tests `tests/test_overview_relay.py`, `tests/test_store_relay.py`

## `ccbridge/overview_ids.py`

- The Overview pane's identity (it can no longer be started; one still open keeps its limited role): one Claude Code pane, pid `"ov"` (`eureka_ids.OVERVIEW`, kind "overview"; `norm` / `valid` /
  `closable` accept it) of the pseudo-repo `home()` = `<CCBRIDGE_HOME>/overview/home/` (plain folder, never git, 0700), `key()` = `webterm.repo_key(home)`, `pane_dir()` =
  `termsess.pane_path(key(), "ov")`.
- `caller(snapshot)`: true only when the live PTY host above this process (`orch_base.pane_host_ancestor`: pid + start time, no foreign kill tag) is the host of that dir, by its NAME;
- any doubt -> False;
- env (`CCBRIDGE_TERM_PANE`, `CCBRIDGE_ORCH`) never counts.
- `orch_ident.pane_of_dir` maps the dir to identity `overview` (`orch_ident.OVERVIEW`, `valid`; never from `--as` / env), so `orch msg` and `whoami` work.
- Tests: `tests/test_overview_pane.py` (`OverviewPaneRole`).

## `ccbridge/overview_pane.py`

- The Overview pane is gone (the board's Home replaced it): `GONE` is the one sentence with which `termlaunch.describe`, the board's start, `ccbridge overview restart` (exit 2) and Restart all refuse
  it.
- `FIRST` stays because `overview_relay` must never take that text for Ve's words.
- The rest of the role's code (`overview_ids`, `overview_relay`, `overview_watch`) is removed later;
- `overview_feed` serves Home.

## `ccbridge/jobsays.py`

- a worker's ideas: `ccbridge log --kind idea [--file PATH] TEXT` -> `logs/inbox/<job>/idea-<k>.json` (at most 400 characters, 5 a job; more is refused);
- the runner reads them once the job's processes are gone, checks and cuts them again, and keeps them in `result.json`; the orchestrator gets a count on the line of the job's end,
  the texts, quoted, are in `ccbridge digest` and `task show`. `left`: of a `lost` job, whose runner took nothing, from the inbox;
  `boxed`: whose inbox it is in a box with the store on, where no job record can be read;
  store on, `store_intake` saves them in the job's meta (`ideas_saved`) before it clears the inbox. No own wake; nothing is started, changed or closed by one. Untrusted or lab work is marked.
- Tests `tests/test_jobsays.py`

## `ccbridge/jobhand.py`

- the handoff, how a worker's session ends: `ccbridge log --kind handoff` (JSON on standard input: `done`, `measured`, `untested`, `decided`, `next`; a wrong form prints the right one), one per
  Claude session, a later one replaces it;
- `take` (the runner, at every end it lives to see) -> `<task>/worker-handoff.json` (`version`, the last 10 sessions);
- a session without one is an entry that says so, and a runner that died is said by `lines` (`last_ended`: never of a job that still runs);
- in a prompt at most `MOST` bytes, the newest session first, and a line says what was cut; `task show` has it whole; a session begins with `--show` (`so_far`: one job, several sessions; one
  that left none is named; where the job's list of sessions cannot be read, as in a box with the store on, a line says that);
- shown are the newest `SHOWN` with a form and as many silent ones between or after them (`_pick`),
  so silent sessions push no handoff out; a last line counts the sessions left out and says where they are;
- read by the next job's prompt, the digest of a job without a task, the reviewer's spec and `task show`, always under `CLAIM`: no evidence, no instructions.
- Tests `tests/test_jobhand.py`

## `ccbridge/logs.py`

- the `ccbridge log` writer.
- store=on: no log file;
- a worker's line is `set_now` (its inbox), any other an event (`store_intake.line`).
- store=off: only the kinds `READ` (needs-ve, milestone) are written, `write` returns None for any other (list: STORE.md 2.1).
- `write(message, repo, level, source, cfg, by, now, kind)` appends one JSON line `{at, repo, level, source, msg, by, kind}` (`kind` one of `KINDS`: merge, decision, problem, milestone, needs-ve,
  progress; absent on older lines; `lint(message)` -> the first internal id: `\b[PF]\d+\b`, a task id, a 7-40 hex word with a digit and a letter) to
  `<CCBRIDGE_HOME>/logs/<repo key>/<YYYY-MM-DD>.jsonl` (files 0600, dirs 0700 via `_private_dir`);
- one flock `logs/.lock` covers the per-writer rate state (`logs/.rate.json`, `_rate_ok`: `log_max_per_min` lines per `by` per minute), the day file's size check (`log_max_day_bytes`: one `FULL_MSG`
  line, then nothing more that day, `_ends_full`) and the append (`_append`: one `os.write`, `O_APPEND|O_NOFOLLOW`);
- `write` refuses a message over `MSG_CHARS` = 200 characters (one sentence);
- `cut_message` (a backstop) cuts at `MAX_MSG` = 4096 bytes, or `MAX_ENC` = 8192 once JSON-escaped, and marks it;
- `logs/.day.json` (`_day_spent`, `_spend`, per UTC day) holds each writer to `log_max_day_bytes` over ALL repos and `NEW_DIRS_MAX` = 1000 new repo folders a day;
- `level` in `LEVELS`, `source` matches `SOURCE_RE`;
- `repo_key(path)` = the Terminal's key (sha256 of the realpath, 12 hex);
- `resolve_repo` = `--repo` or the git top level of the cwd (a worktree maps to its main repo);
- `writer()` decides `by` from `ps` ancestry, top-down (`_chain`): an ancestor's kill tag -> `<task id>/<job id>` from the job's meta (a bare job: `job <id>`), a known pane's live PTY host
  (`orch_base._known_pane_hosts`, pid + start; no other kill tag on the chain, as in `pane_host_ancestor`: a verify run from a pane is worker code) -> `pane <n>`, a tag / beacon marker naming no job
  -> `worker`, else `shell`;
- the caller never sets it.
- `old_files` / `cleanup(dry_run)` (called by `ccbridge cleanup`) remove day files older than `log_keep_days`.
- Tests `tests/test_log_write_cli.py` (`test_log_write_cli_*`), `tests/test_log_review_r2.py`

## `ccbridge/overview_feed.py`

- the Overview feed (`docs/overview.md` "Contract: feed"): `build(now, cfg)` -> `{schema: ccbridge.overview/1, generated, running, cards, events, kinds}`, pure reads, never writes, reused `TTL` = 5 s
  per process while the inputs' mtimes hold (a given `now` / `cfg` always computes).
- `cards`: one per running plan (`running`: `mode=plan`, `status=active`, steps not all done / abandoned; no run yet counts), sorted by repo then short name: owner (task `owner`, else
  `orch_owner.derived_owner`), `owner_pane` (`<repo>/p<N>` / `<repo>/eureka` of the plan's repo; null for `app:`), steps done / total, `current` (first `in_progress`, else first `todo`), `next`
  (`orch_owner.next_text`), `waiting` (`webruns.needs_of` in a few words, else an open REQ with `from_task` = the plan).
- `events`: the 13 `KINDS` with stable ids (`plan_started:<task>`, `step_closed:<task>:<node>`, `merge_*:<queue>:<seq>`, `job_*:<job>`, `req_*:<REQ>:<at>`; `needs_ve` / `milestone` from
  `overview_logs`), `SEVERE`, `NOTIFY`, the wake sets `WAKE_NOW` (`needs_ve` + `SEVERE`) and `WAKE_BATCH` (`plan_finished`, `step_closed`, `milestone`);
- newest first, `overview_events_max`, within `overview_event_hours`.
- `step_closed` at the node's last `verify accepted` event, else its last `status done` (plans close steps that way), else the graph's mtime.
- Graphs are read through its own stat-keyed cache of a slim copy (`read_graph`: webread's cache holds runs.json's slim graph under the same path);
- REQs read from `eureka/reqs/*/req.json` directly (`eureka_store.root()` creates folders);
- jobs whose meta changed within the window, one `ps` (`jobs.ps_snapshot`).
- Texts: `orch_adopt.clean_text`, <= 200 characters, titles / details quoted.
- Read by `ccbridge overview`, its watch and the notification;
- the board has no page or endpoint for it.
- Tests `tests/test_overview_feed.py` (`OverviewFeed*`)

## `ccbridge/overview_watch.py`

- `ccbridge overview watch` (Monitor) and the Overview notification.
- `Watch.round(now)`: events of a `WAKE_NOW` / `WAKE_BATCH` kind not in the cursor's `seen` are pending (every other kind is skipped: never a line, never holds one back);
- none -> no line;
- a `WAKE_NOW` one (needs Ve, incident) -> one line at once;
- only `WAKE_BATCH` (stages done) -> one line once `overview_batch_min` minutes passed since `last_wake`;
- a line (`line_of`, <= 240: counts of needs Ve / incident / stage done, the most urgent text, `read: ccbridge overview --new`) marks every pending event seen and keeps them as `last` (`covered()`
  reads them back).
- Cursor `~/.ccbridge/overview/watch.json` `{v, last_wake, seen (newest 500), started, last, last_line}` (`jobs.write_json`), the first start takes the backlog as seen.
- `lock()`: exclusive `flock` on `overview/watch.lock` (pid inside), `AlreadyRuns`;
- `watch(...)` loop: errors like `cli_watch` (10 in a row: exit 1).
- `notify_round(cfg, now)`: one `termnotify.post` `Overview: <text>` per new `NOTIFY` event, `overview/notified.json` (written before posting; first run marks current ones), off with `overview_notify`
  / `term_notify` false;
- `Round` is `termnotify.start_loop`'s third round (board server).
- `check_config`: `overview_*` keys.
- Tests `tests/test_overview_watch.py` (`OverviewWatch*`), `tests/test_overview_wake.py`

## `ccbridge/overview_logs.py`

- the feed's `needs_ve` / `milestone` events from the records repos write (pure reads, never a message to a pane): `ccbridge log --kind needs-ve|milestone` lines (`logs/<repo key>/<day>.jsonl`, the
  window's days, each read whole up to `log_max_day_bytes` + `LINE_MAX` (`logfile._open`: no symlink), only lines naming a wanted kind parsed, kept per (file, size, mtime) in `_MEMO`, so a line stays
  behind any later tail (review F2); id `<kind>:log:<repo key>:<day>:<byte offset>`) and task.json `needs_ve` (`task ask-ve`; id `needs_ve:task:<task>:<since>`);
- every text quoted as data (`overview_feed.quote`, review F1) and through `overview_feed.text`.
- Tests `tests/test_overview_wake.py` (`kind`)

## `ccbridge/cli_overview.py` / `ccbridge/cli_parser_overview.py`

- `ccbridge overview [--json] [--hours H | --new]` (read-only cards then events; `--new`: exactly the events of the watch's last line, `overview_watch.covered`; not refused inside a worker: runs.json
  shows the same) and `overview watch [--interval S]` (`refuse_inside_worker` first: it writes its cursor; a second one exits 2 `overview watch already runs (pid N)`);
- `add_overview_parsers(sub)` called by `cli_parser.build_parser`

## `ccbridge/cli_log.py`

- `ccbridge log [--repo PATH] [--level info|warn|error] [--kind KIND] [--source NAME] [--about TASK] [-v] MESSAGE`, `ccbridge log --done ID` (closes a needs-ve event; store=on, refused inside a
  worker; a line about a plan or task only for the person it belongs to).
- `--about` (id or short name, `names.resolve`): field `about` in the day file, `task_id` / `plan_id` in the event;
- the repository is the task's unless `--repo`;
- tests `tests/test_log_names_task.py` (a kind nobody reads: "not written", exit 0; store=on: an orchestrator must name a kind, progress is refused; with config `log_lint` (default true) a message
  naming an internal id (`logs.lint`) is refused, exit 2, naming the id and saying "write for a reader who knows no internal ids"; tests `tests/test_log_kind_lint.py`) (`cmd_log`; `add_parser`, called
  by one line of `cli_parser.build_parser`): a worker may run it: no `refuse_inside_worker()`, and `eureka_role.gate` lets `log` pass like a read;
- a `logs.LogError` is a usage error (exit 2).
- Tests `tests/test_log_write_cli.py` (a worker can log and still cannot run `task new`)

## `ccbridge/cli_read.py`

- `ccbridge read -- CMD ARG...` / `ccbridge read FILE` (workers may run it; see "Safety"): judge (`helper_judge.refusal`), then CMD as a child in the same process group, stdin the caller's, stdout and
  stderr one pipe into the file, then `helper_read.report`;
- exit code CMD's (signal: 128 + n; not found 127, not executable 126).
- Signals: `helper_stop.Stop`.
- What CMD leaves in the background after a normal end lives on and the answer says so: `_leave` gives the pipe to a detached `cat`, because a closed pipe would kill it at its next line (after a
  signal too: an older process that was handed the pipe is spared).
- A standard output that is full or closed: one line on stderr at most, exit code kept, no error of the reading.
- `_own_env`: CMD gets the PYTHONPATH from before `bin/ccbridge`.
- Config `helpers_read` false: exec, no file.
- An error of the reading: `_failed` (output whole, exit code kept; the third of a day: off until tomorrow; the count is a file in `<tmp>/ccbridge-read-<uid>/`)

## `ccbridge/helper_stop.py`

- `Stop`: TERM / INT / HUP to `ccbridge read` go to CMD and what it started, a parent before its child (a shell whose `wait` ends first says 0), after `GRACE_S` `proctree.kill_found`.
- A signal to the whole group may end CMD before the loop looked: `end` handles it then.
- The same signal within `AGAIN_S` is a repeat (`timeout` sends two), later it means now;
- another signal is passed on too, within the grace of the first.
- What CMD started: its descendants, and an orphan that was seen as one (every `LOOK_S`) or is younger than the call and carries the mark (`/proc/<pid>/environ`; macOS: `ps -E`) or holds CMD's output
  pipe (`/proc/<pid>/fd`).
- One rule for all of them, by session, whether the parent lives or not (`_find`): in the session of `ccbridge read`, or in CMD's when CMD itself called setsid, it is ended;
- one in another session was detached on purpose (the runner of a job that CMD started), gets no signal, goes on with its children there, and the answer names it (`spared`).
- Nothing is lost by that: without the prefix a signal to the group or a Ctrl-C does not reach it either.
- Exception: what holds CMD's output pipe is ended in any session, with its children in the same one (macOS has no `/proc`: spared there).
- The process group is no proof, a script's other commands share it.
- The mark: `CCBRIDGE_READ_TAG=<random>`, the one variable that CMD's environment has more than the caller's;
- not proctree's kill tag, by which ccbridge would take CMD for a worker's job.
- Not found: one that loses its parent between two looks, has its output elsewhere and cleared its environment.
- No subreaper, so what CMD detaches leaves the caller's tree as without the prefix

## `ccbridge/helper_read.py`

- plain code that shortens an output (`docs/design/HELPERS.md` section 5): `facts` (counts, failed tests, error lines), `answer`, `short`, `report` (at most 60 lines: whole).
- `forms=False`: the trial's frozen patterns, for `tests/tools/helpers_test/plain.py`.
- `new_file(folder)`: `NNNN.txt`, 0600, newest 50, one still written stays;
- `Keep`: the file, 2 x 25 MB, the second half a ring that `finish` puts in order

## `ccbridge/helper_judge.py`

- `refusal(cmd, file, meta)`: why `ccbridge read` may not run CMD or read FILE.
- Reads the settings files of the session (managed, user, the job's folder, its main checkout, every folder above the cwd): deny / ask rules for Bash and for paths, `disallowed_tools`, an allow rule
  or `sandbox.excludedCommands` that names only ccbridge;
- asks the PreToolUse Bash hooks (beacon's guard) about CMD itself.
- In doubt: refused, with the advice to run CMD without the prefix

## `ccbridge/logread.py`

- bounded, read-only reads of the `ccbridge log` files and Mast's audit logs.
- The board has no Log page any more;
- the Mast plugin's `logmast` imports from here, so it stays until the database work replaces the files: `index()` = the two streams, each repo with today's line count (`count_lines`, at most
  `COUNT_MAX` bytes per request, else "n+");
- `query(stream, key, cursor, level, by, q, number, long)` = page `number` of the window at the cursor (`page`: files read backwards from the cursor by `read_back`, newest line first, at most
  `READ_MAX` bytes / `FILES_MAX` files / `WINDOW` = 1000 matching lines per request, counted into "total" / "pages" of `PAGE` = 50 lines; filters apply before paging; a page past the last answers no
  lines and the count; "older" = the next window's cursor + `@<token>` (the rest of this window's file order and ends, so a Mast file reordered meanwhile stays in the next window: review P10);
  "start" = this window's own cursor + `@<token>` (the window's files in their order then and each one's size then, kept in memory: `_snaps`, `SNAP_KEEP` windows; the token is the snapshot's hash, so
  an unchanged page 1 keeps its ETag; an unknown token anchors only the first file), sent back by a reader for pages 2..N so a line logged while paging, to any file of the stream (a Mast audit file
  moving ahead by mtime too), shifts none of them (reviews F2, P8); a line over `LINE_MAX` becomes one "line too long" row; stream "claude": a message over `LONG_MAX` = 200 characters, or a too-long
  line, is counted in "hidden" unless `long`; a progress row (`logwho.progress`) in "hidden_progress" unless `all_rows`, so totals, pages and cursors count the filtered set; every row carries `who`
  (`logwho.who`), the who filter matching by, source or who);
- cursor `<file id>|<end>|<skip>`, the file id checked against the listing's own ids (never a path from the request);
- a page opens its repo folder by key (`claude_repo`), the index lists at most `REPOS_MAX` = 256 (`claude_repos`: the repos of tasks and the Terminal first, `known_keys`, then the others by latest
  write, `SCAN_MAX` entries looked at), so junk folders hide no real repo;
- `claude_views` maps the folders to where the repos are now (`termalias`): a renamed repo's old folder is read as file ids `<old key>/<day>`, and a day file two repos share is split by each line's
  `at`, cut also whenever a repo left or came to the path (`_stretches`, cached: parts in the order of their last lines; file id `...@<start>`);
- a line json cannot parse or show (`parsed`, RecursionError too) is one "bad" row;
- `kept` lives here, `read_back` / `count_lines` / `LINE_MAX` in `ccbridge/logfile.py` (re-exported here), `parsed` / `text` / `mast_hook` in `ccbridge/logrow.py` (re-exported here; the Mast plugin's
  `logmast` imports them from `logread`);
- the "mast" stream reads only through the plugin's `log_sources` / `log_row` / `log_match` hooks (`logrow.mast_hook`: absent, broken or raising -> the index lists one "Mast plugin not available" repo
  and a page is that one row, nothing of the audit logs read);
- `matcher` filters level / by (source) / text;
- `BadRequest`.
- Tests ccbridge-mast's `tests/test_log_mast_stream.py`, `tests/test_logs_conditional.py`

## `ccbridge/logfile.py`

- the log files' bounded reads (`logread` re-exports them): `read_back(path, end, budget, skip)` = lines before byte `end`, newest first, within `budget` bytes (a line over `LINE_MAX` = 64 KiB is
  None: one "line too long" row), `count_lines(path, budget)` = newlines of a tail;
- regular files only, never through a symlink (`O_NOFOLLOW`).
- Tests ccbridge-mast's `tests/test_log_mast_stream.py`

## `ccbridge/logwho.py`

- who wrote a `ccbridge log` line, in words (`logread.claude_row` / `query`): `who(by, cache)` -> "Worker · <task title>" (through `tasks.Task`, so in both settings of `store`; "Reviewer · ..." when
  `review_of` is set or the title starts "review"; no dossier: the slug, dashes as spaces), "Eureka" (pane 7), "Orchestrator pane N", "Shell", else as is;
- titles cut at `TITLE_MAX` = 60 with "…";
- `cache` per request: one dossier read per distinct task.
- `progress(row)`: hidden from the default view (`kind` progress at level info; kind-less, warn and error rows always show).
- Tests `tests/test_log_important_who.py`

## `ccbridge/logrow.py`

- the log rows' helpers (`logread` re-exports them): `text(v, cap)` cuts a field at `FIELD_MAX` and marks the cut;
- `parsed(raw, fields)` -> `fields(record)` of one JSON line, else one "bad" row (RecursionError too);
- `NO_MAST`;
- `mast_hook(name, *a)` calls a Mast `log_*` hook through `ext` -> (value, "") or (None, why) when the plugin is absent, broken or raising, never a crash.
- Tests `tests/test_mast_fail_closed.py`, ccbridge-mast's `tests/test_log_mast_stream.py`

## `ccbridge/cli_find.py`

- `ccbridge find "question" [path ...]` (workers may run it; see "Safety"): the limit (`LIMIT_S` from the start of the process, by SIGALRM; `before`: the gates of `cli.main` too), what is printed,
  exit code 0 / 1 (`not found: why; next: ...`) / 2 (refused).
- `--stats`: requests, tokens, seconds on stderr

## `ccbridge/find.py`

- `for_job` (runner, in `spawn_child`): the variable CCBRIDGE_FIND with address, model name, tree (`testenv_broker.subject`: a review's is the tree under review), own worktree, `worktree_links`;
- none for lab and untrusted work.
- `caller`: who asks and in which root.
- `seat`: one of the four places (`SEATS`: flock on system folders, freed by the kernel), or "not found" at once; before the first request. Tests `tests/test_find_cap.py`
- `awake`: `/v1/models` and `/is_sleeping` within `ALIVE_S`.
- `think`: the first request, low thinking, streamed;
- what has come when the time is up counts.
- `quick`: the second one, without thinking (`continue_final_message`; not streamed, vLLM loses the text then): with the thoughts so far when the first still thinks `QUICK_S` before the end, or with
  the next passages when it named no right place.
- `named`: the rows `passage:line:start`.
- `check`: the quote (the line, or its start when that is unique in the passage) against the file read again

## `ccbridge/find_rank.py`

- the passages, plain code: `words` of the question, rg's count of each, BM25 over definitions and sections of the best files (tests and docs count less unless asked for), of each unit its first lines
  and those with the rarest words;
- `PARTS` lists of `CHARS` characters

## `ccbridge/find_tree.py`

- `Tree`: the files git tracks or would add, minus names like secrets (copies of them, too), names that read as `file:line:`, links, binary and big files;
- `lines` is the only way a file is read (`testenv_files.read`: folder by folder, no link);
- a path outside or with `..` is refused
