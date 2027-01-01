# board

The run board's server and page.

## `ccbridge/boardsock.py`

- the board's private Unix socket (docs/design/APP-ONLY.md, section 1), Linux only: `H/run/` (0700) with `<name>.sock`, `.lock`, `.json` (0600 each).
- `listen` takes the lock (`Busy`), removes a stale file and binds through `/proc/self/fd/<folder>` (any home length);
- `write_record`;
- `connect` proves the board before a byte is sent (the peer's uid is ours, its pid is the record's), else `Stopped` / `NotOwn`;
- `state`, `wait`;
- `request`: one HTTP request, never sent twice, no time limit unless named; when the core has its own account, a person's waits up to `CORE_WAIT` (30 s)
  while nobody listens (`_reach`: nothing was sent yet); `connect`, `state` and `wait` stay as quick as they were;
- `graphserver._heed` / `_serve` / `BoardServer.finish`: told to end (SIGTERM, from before its record is written; `factory update` sends it too)
  while the core has its own account, a server takes its socket away, answers what it has taken (`LAST`, 10 s; a WebSocket holds nobody up) and ends; with one account it ends at once, as ever;
- `Stopped` / `NotOwn` = nothing was sent (also when `connect` itself fails with an `OSError`: a dial line that is down), `ConnectionError` / `TimeoutError` = it may have been done;
- `person(uid)`: the one place that decides who calls.
- A worker gains nothing: `run` is in `box.SECRET_H` and `worker_sandbox.CCB_NAMES`, `/api/term/*` asks for the login.
- Tests: `tests/test_boardsock.py`, `tests/board_http.py`

## `ccbridge/boarddial.py`

- `ccbridge app dial`: the board for a client on another machine, over SSH's one standard input and output (section 6 there: frames `!IBI`, credit of 262144 bytes per stream and direction, at most 256
  streams).
- `Mux`: a reader that only fills queues, a selector thread for the local sockets, one writer that takes one chunk per stream in turn.
- `main` (board's side) makes a login, sends it in `hello` and revokes it at the end, also after a signal;
- `Client`, `ssh_argv`, `start` = the other end.
- Tests: `tests/test_boarddial.py`

## `ccbridge/boardserver.py`

- the board server start (`ensure_server`, re-exported by `ledgerio`), Linux only, all under the flock `graph-server.lock` so two callers never both start or stop one.
- `running()` (`boardsock.state()`) names pid, code and starter of this home's board: the same code as `graphserver.current_code()` is kept, other code is stopped (`_stop`: SIGTERM, then the wait for
  the home's lock) and started anew by the main checkout only, else left alone and reported.
- The start goes through the systemd user service when it is installed for this checkout and this home (`agent_target`, `agent_board`: the service's own runs folder, never the caller's) and
  `cli_autostart.loaded()`: a restart by `autostart_linux`, noted in `H/run/kick.json` so that a second caller waits for it instead of a second restart;
- `ensure_server` waits outside the lock up to `service_wait()`.
- Else, or when that fails: `_spawn`, `started (directly: <why>)`;
- a child that ends or does not answer in `SPAWN_WAIT` gives `not started ...`.
- The starter tells the server who it is and why (`boardsock.BY_VAR`, `WHY_VAR`), the server writes it into its record.
- `service_row(cfg)` = doctor's row.
- Tests `tests/test_boardsock.py` (`Starter`), `tests/test_graph_restart.py`, `tests/test_linux_autostart.py`

## `ccbridge/graphserver.py`

- the run board's server (`python -m ccbridge.graphserver [PORT] ROOT [WEB_DIR]`, `arguments`: a PORT is taken and ignored, a starter may have the code of an earlier step; started by
  `ledgerio.ensure_server`).
- It listens on this home's private socket alone (`boardsock`), on no TCP or UDP port (`tests/test_no_tcp.py`).
- `BoardServer` asks `boardsock.person` once per connection, before any handler, and closes a stranger's unread;
- a full disk: `_socket_loop` tries again, meanwhile it takes each connection out of the queue (`_hold`) and serves the ones still open once the record is written.
- `Handler` (`make_handler(root, web_dir)`; no static file serving at all): GET / HEAD (`answer`) go to `webapi.route` (`/`, `/web/<name>`, `/api/...`), every other path answers `not_found`: 404 text
  with nosniff (no `<run>/graph.html` or other run file, no directory listing, no symlink followed; tests `test_webapi.test_no_static_*`);
- POST only for the Terminal tab (`do_POST` -> `webterm.route`);
- every other method answers 405 with `Allow: GET, HEAD` (`__getattr__` maps any `do_<METHOD>` to `not_allowed`, so no 501).
- `fingerprint()` (sha256 over every `ccbridge/*.py` and the `.py` files of the plugin packages `ext` would load, `plugin_files`), taken at start, is the `code` in the socket's record: `ensure_server`
  compares it with the checkout's;
- no request log: `log_request` writes an answer of 500 or above alone (`test_board_no_request_log.py`);
- `log_message` (R1 F2) writes `scrub(...)` (every `?...` up to whitespace / quote replaced by `?-`, so no query string, which may hold a secret, ever reaches the log) with control
  characters escaped (`CONTROL`);
- `open_log(path)` (used by `boardserver._spawn` for `graph-server.log`): `O_APPEND|O_CREAT` 0600 + `fchmod` 0600 (an existing file's mode fixed too);
- tests `tests/test_term_auth.py` `test_log_query_*`;
- `main_checkout(cfg, root)`: the package runs from a main git checkout (`.git` is a directory) outside `worktrees_dir`: only then does `ensure_server` stop a server running other code (a task
  worktree, a copy or another clone leaves it alone; `cli_plans.cmd_graph` is also guarded by `refuse_inside_worker`)

## `ccbridge/boardforward.py`

- the board's side of `/api/term/*`: `webterm.FACTORY` (Stop all, Pause, the machine) is answered here, for the administrator only (403);
- another person's Stop all and Pause go to their own terminal server; none known: 403 (`NONE`), one of an earlier version: 503 (`OLD`), each a plain sentence;
- the rest goes byte for byte, WebSocket too, to the socket of the caller's person, never to one named in a request;
- away: 503 `{"terminal": "down"}`, at once unless it is just starting or being replaced (`term_start.reach`)

## `ccbridge/boardvouch.py`

- for a core with an account of its own: it has no logins and sees no process of a person, so `refused` asks the caller's own terminal server (`/api/term/vouch`, `here`);
- `order` / `send`: what the core alone can do for the administrator ("pause this person", `ccbridge share`), brought through the board;
- the administrator's Stop all, Pause and machine go to their terminal server then (`boardforward`).
- Tests `tests/test_factory_board.py`

## `ccbridge/boardpeople.py`

the people of a board: `own` (whose home; the last known one while the store is away), `terminals` (person -> socket, one row today), `admin` (while the store is away: the first person only), `me`
(None with one person), `waiting` / `quiet` of a person's panes

## `ccbridge/webpeople.py`

what of the pages depends on the reader: `viewing(person)` (the store reads as that person), `refused` (a private repository of somebody else: 403 for its plan, task and run; while the store cannot
say: a page it let this person see in the last minute stays open as long as it keeps asking, every other one is closed, 503 with the reason and the red bar), `viewer` (who `viewing` named, for another
thread), `plan_views`, `mark` (`me` and each run's `person` in runs.json, with more than one person only)

## `ccbridge/webterm.py`

- the Terminal tab's endpoints (Contract A), mounted on the terminal server (`term_server.Handler` calls `route(h, method, person, head)`; the board itself only for `FACTORY`, through `boardforward`;
  the server is threaded so a long-lived WebSocket never blocks `/api/` reads): repos (the board's repo keys only, key = `sha256(realpath)[:12]` per distinct path (R1 F3); public), panes, start / stop
  (POST), the WebSocket bridge to a pane's host;
- every endpoint but repos needs the header `X-CCB-Login` of a live login (`termauth.still_valid`, else 401 `{"error": "locked"}`);
- an open WebSocket re-checks its login every `REVOKE_CHECK` s in a watcher thread and before each forwarded message, closing 1008 when revoked (R2 A05: logout);
- pane only 0..7 (7 = Eureka: WebSocket only), unknown repo key 404, no CORS headers;
- tests `tests/test_term_security.py`, `tests/test_term_api.py`, `tests/test_term_auth.py`.
- `PAGE_MAX` = 3: `POST /api/term/start` refuses a pane above it with 400 (review R3 F8; stop / close still take 0..6).

## `ccbridge/webapi.py`

- the run board's HTTP layer, called by `graphserver.Handler` (`route(h, person, head)` -> handled or not).
- `/api/runs.json` (`runs_body`): `webruns.runs_doc` plus `generated`, which changes only when the content does (`_last`), so an unchanged board keeps its ETag (open runs' `duration_s` /
  `job.elapsed_s` are whole minutes, `webruns.secs`, so it changes at most once a minute).
- `/api/run/<id>.json` (`run_graph`): `RUN_ID` regex + `contained` (realpath inside realpath(root); the run dir and `graph.json` both, no symlink out) -> the bytes unchanged (read at most
  `webread.JSON_MAX` + 1 bytes; larger: 413 with a JSON error), else 404 (`no graph.json yet`).
- `/` and `/web/<name>` (`web_file`, `WEB_NAME`, flat names only, `TYPES`, `DEFAULT_WEB` = the package's `web/`);
- `/web/vendor/xterm/<f>` (`vendor_file`, `VENDOR`: exactly `xterm.js`, `addon-fit.js`, `xterm.css`; realpath must be a file directly in realpath(`web/vendor/xterm`); every other path under
  `/web/vendor/` 404; tests `test_term_vendor.py`).
- `_send`: Content-Type, `ETag` (quoted sha256 prefix of the body; the gzip form's ends in `-gz`; either one in `If-None-Match` is a 304), JSON gzipped when `Accept-Encoding` allows and it has
  `webcache.GZIP_MIN`..`GZIP_MAX` bytes (`Vary: Accept-Encoding` on all JSON), `Cache-Control: no-cache`, nosniff, 304 on a matching `If-None-Match`, `CSP` on `/` and `/web/` (see "Terminal tab" for
  its style directives), no CORS header;
- an exception in runs.json answers a JSON 500, never a traceback.
- Re-exports `read_json` / `runs_doc` `/api/eureka.json` answers like runs.json (`_stable_body`, so the ETag holds; a failure is a JSON 500 naming only the exception type).

## `ccbridge/boardrows.py`

- where the page builders get tasks, jobs, books, queues' logs and Eureka's records: files (store off) or rows (`store_board`), the same documents, read only.
- A loop over many takes `task_reader()` / `meta_reader(ids, folder)`: where they are is asked once, not for each.
- `page()` stands around one page: nothing with files;
- else one look for all questions, and `store.StoreError` at its end when the store did not answer, whoever swallowed it on the way (`watch_round.page`)

## `ccbridge/boardpages.py`

- how the server makes a page with the store on (off: `make()` and nothing else): `run` on one long-lived thread that keeps connection and rows (`PAGES`; the Terminal's lists `PANES`), `answer` with
  the outage: the last body of that address (`KEPT` = 32) with the headers `X-Ccbridge-Store` and `X-Ccbridge-As-Of`, never a 304;
- none yet: 503, also when the store closed the page since (403, 404: `drop`).
- `LANES`: `PAGES` (made by the clock), `PANES`, and `CLICKS`, `LOOKS` and `MAP` of `webclicks`; none waits for another.
- The lane reads for the person of the request (`webpeople.viewing`), who is in every key.
- Both servers have their own: the terminal server marks its repository and Eureka lists the same way (its panes are live and stay);
- the board passes the headers on.
- `web/transport.js` reads them, `board_core.js` shows the red bar

## `ccbridge/boardfacts.py`

- what the pages read about the work, four functions whose return shapes (module docstring) stay when a database fills them: `plans()`, `needs_you()`, `just_finished()` (24 h, newest first),
  `map_counts(since, until)` (`mapfacts.map_counts`);
- `home()` adds working, merges, repositories, slots, tokens and is `GET /api/home.json` (`webapi.home_body`: `_stable_body`, so ETag / 304 / gzip; read-only).
- `Facts` is one look: the runs.json body the board polls anyway (parsed once per body), the dossiers behind it (`webparts.records`), the merge queues (`mergeq.read`).
- Task states `STATES`;
- a plan is running / needs_you / waiting / paused.
- Estimate (`_eta`): only a running plan, from the median duration of the repository's finished tasks, with at least `ETA_MIN` = 3 of them;
- none when a task is overdue.
- A question is `ccbridge task ask-ve`'s `needs_ve`;
- the first `` `command` `` in it is the one to copy.
- Names (`Facts.who`, `termpoll.pane_name`): as the Terminal, a pane carries the plan it works on, an Eureka its REQ;
- repository and pane number only without a plan;
- a task names its plan.
- With two or more open plans `Facts.who` keeps "P3 + P4";
- `pane_name` (a waiting pane's title) names the one worked on now.
- Tests `tests/test_boardfacts.py`

## `ccbridge/webruns.py`

- runs.json's data, Contract B v2 (`runs_doc(root, now)` -> schema `ccbridge.runs/2`: `slots`, `repos`, `runs`, `needs`, `usage`, `terminal_waiting`: how many repos wait in a Terminal pane,
  `terminal_quiet`: how many others are quiet).
- Plain file reads only, through `webread`: `read_json(path, derive)` caches `derive(parsed)` by the `fstat` (mtime_ns, size) under a lock, never reads a file above `JSON_MAX` (16 MB: null), never
  caches a partial / malformed / non-object file (null instead), catches `RecursionError`;
- graph.json goes through `read_graph` = `slim_graph` (problem nodes id / kind / status / title and questions id / node / question, texts cut to 200), so no whole graph dict stays cached;
- `problems` / `graph_counts` live there too;
- `webparts.records` gives every task's kept part (copied into each document, never handed out), and each build adds what depends on the time, a process or another run;
- job status from `meta.json` with the runner's liveness by `os.kill(pid, 0)` (`job_state`; dead -> `lost`, also `starting` with no runner after `STARTING_GRACE` = 20 s and its starter's pid gone, as
  `jobs.Job.status`; in a closed run such a job without `ended_ts` ends at `_last_activity`, its files' newest mtime, never at `now`) and `task_status` mirroring `Task.status`;
- `queued_reasons` from `resources.blockers` / `reason` fed with holders computed from those statuses and the live jobs of no task, which `slots` finds while it counts (no `ps`);
- `graph_counts` reads `done` / `total` / `q` / `v` / `p` from `graph.json` (problem nodes; `pending_verification`, `proposed`), null without one.
- `webparts._static` makes a RUN's fields that need only its task.json (id = its run's directory name via `run_name`, `kind_of`: plan / review (`REVIEW_PREFIX`) / task, `labels`, project =
  `project_of`: basename of `repo`, "other" without one; `graph` = `route_of(project, kind, id)`, the board's hash route `#/r/<project>/plan|run/<id>`, also behind `board_route(d, tid, root)`, which
  `app open` uses);
- a task whose fields have shapes no ccbridge writes is skipped;
- runs sorted by created (`created_ts`, else the `created` ISO via `parse_ts`; never file mtimes), one per run dir, at most `RUNS_MAX`.
- `plan` = the task's field, else a plan whose `links` name it;
- else `infer_plan` (the single plan on the same real repo path (`webparts.Reals`: looked up once per build) created before the task and not finished before it).
- `needs_of` (open runs only): open questions, `pending_verification` / `proposed` problems, `finish` (status review, or a plan / ended job with every problem done or abandoned), `job_ended`
  (needs_orchestrator with `result.json`'s why; failed_to_start), `audit_followup` (a `held` token-audit follow-up);
- every one of these carries `who` "orchestrator", and a `decision` (`who` "ve", first) comes only from task.json `needs_ve` (`ccbridge task ask-ve`; a blank or non-dict value is ignored);
- a `finish` is still offered next to a `decision`.
- `repos_of`: `needs` counts only `who == "ve"`, `waiting_on_orchestrator` the rest.
- `repos_of`: per project, `updated` = newest of updated / finished / created, `activity` = runs created per local day over `ACTIVITY_DAYS` (14).
- `slots`: live jobs under `jobs_dir` and config `max_parallel`;
- `duration_s` / `job.elapsed_s` via `secs` (rounded down to whole minutes for an open run, exact for a finished one) Run rows carry `req` / `after_req`;
- status `waiting_req` passes through;
- problem status `inconclusive` counts as settled, never as done.
- `repos_of` rows carry `listable` / `unlisted` ("missing" / "home") / `term_key` (`termguard`; no row hidden; `tests/test_runs_repo_fields.py`).
- `listed_repos(projects, registered)` is THE list both tabs show (`repos_of` and `webterm.repos`): per project its newest listable path, else a registered path of its name (a moved repo: one row, the
  project's runs), else missing;
- then its other listable folders and the registry's (`registry()` = `termrepos.registered`, stat-cached, read every build) unheld repos as 0-run rows;
- a missing row is the only one on Repositories alone;
- one stat per distinct path (`tests/test_term_repos_listing.py` `TestTabsMatch`).
- A plan's run also carries `owner` (task.json `owner`, else `orch_owner.derived_owner`), `next` (`orch_owner.next_text`: one line, control characters stripped, <= 300 chars; null when none) and
  `orphan` (bool: `orch_owner.orphans` lists it);
- `plan_views` finds orphans and derived owners at most once per `PLAN_TTL` (15 s) per home (measured on 907 tasks: 0.1 s, one `ps` at most), never per poll or per plan;
- the board reads them in `shownNow` (`tests/test_next_action_views.py`).

## `ccbridge/webusage.py`

- runs.json's token usage, called once by `webruns.runs_doc` (`annotate(root, runs, repos, now)`): every `sessions/*.jsonl` under a run dir is one session;
- its counters (input, cache_write = `cache_creation_input_tokens`, cache_read, output; total = sum) come from the final `result` event's `modelUsage` summed over models (`jobscan.model_usage`: every
  turn and subagent; its `usage` only without one, which is the last turn alone) (+ `total_cost_usd`), else (killed) the assistant messages' `message.usage` (subagents' too) once per `message.id`
  (last wins; no id: skipped).
- Windows (`tokens_1h`, `tokens_24h`, `tokens_7d`, top-level `total_1h` / `total_24h` / `total_7d`, the burn window) go by each assistant message's own `timestamp` (none: the file name's
  `YYYYMMDD-HHMMSS`, local; never the mtime).
- A `result`'s counters (and usd) are spread over time by per-message weights: each input / cache counter by the messages' same counter;
- output (a message's `output_tokens` is a stream-start value) and a counter no message carries by their input + cache, by message count when none has any;
- no message with a counter: all at the file-name time (`_Series`).
- Interactive sessions: transcripts in a repo's Claude Code project folder (`termctx.project_dir`) with `entrypoint` `cli` (`termctx.entrypoint`, first lines only), plus the Terminal tab's pane
  session ids wherever their transcript is (unless `sdk-cli`), each with its subagents' files, are added to the repo's figures and to `panes` / `panes_7d` (the dialog's "Interactive" line), usd 0.
- Headless `sdk-cli` transcripts (the workers) are skipped: they are counted from the run dirs.
- A `message.id` counts once across a repo's conversations, and not at all when one of its run sessions has it (a forked worker history).
- Repos the Terminal tab knows (`termctx.known_repos`) with interactive usage but no runs go to `usage.other_repos` (and the totals), not to `repos`;
- one named like a run repo adds to it.
- `session(path)` caches a `_Sess` per path by (inode, size, mtime_ns) under a lock and reads a grown file on from its last line boundary (`offset`; a complete last line without newline is fed and
  re-read later, feeding twice is a no-op; a shrunk or replaced file is re-parsed, and so is a grown one whose last `CHECK` (256 KiB) bytes read have another hash: rewritten in place to a longer
  text);
- only lines containing `"usage"` (at most `LINE_MAX`) are JSON-parsed, malformed ones skipped;
- the first read of an interactive transcript starts at most `PANE_TAIL` (64 MiB) from its end;
- entries of files no longer listed, and the listings of folders no longer looked at (`_dirs`), are dropped.
- Adds `tokens` {input, cache_write, cache_read, output, total, usd, sessions} to each run, `tokens` / `tokens_7d` / `tokens_24h` / `tokens_1h` / `panes` / `panes_7d` / `alerts` to each repo, returns
  top-level `usage` {total_7d, total_24h, total_1h, by_repo, other_repos}.
- `alerts_of`: `cache` (7 d total >= `usage_min_tokens` and hit = cache_read / (input + cache_write + cache_read) < `usage_cache_hit_min`, or cache_write share > `usage_cache_write_max`), `burn` (the
  tokens of the last `usage_burn_hours` (default 3) >= `usage_burn_min` and >= `usage_burn_factor` x the same length's average over the 7 days before that window; or a running run's newest session's
  mean context per turn over the last `CTX_TURNS` (20) messages > `usage_ctx_max`);
- thresholds from `config` (`USAGE_KEYS`, numbers; `usage_burn_hours` above 0, at most 168), a broken config.json falls back to the defaults.
- `compact` = the page's `fmtTokens` (k / M / B).
- The suite runs with a temporary `CLAUDE_CONFIG_DIR` (`tests/conftest.py`), so no test reads the real transcripts.
- Tests `tests/test_webusage.py`, `tests/test_webapi.py -k usage`, `tests/test_usage_windows.py` (`-k usage_rate`, `usage_burn_window`, `usage_panes`, `usage_interactive`, `usage_fork_dedup`,
  `usage_registry_repos`), `tests/test_env_hermetic.py -k hermetic_claude_config`, `tests/test_job_usage_complete.py -k board`

## `ccbridge/usage_people.py`

- the same sums per person and, per person, per repository id: `annotate` adds `people` to runs.json's `usage` only when more than one person is known (`known`), `look` is what `ccbridge usage`
  prints.
- Folds `webusage._sums`, reads no transcript;
- what it folded is kept while the runs' sums are the same objects.
- Cost of a build with 760 runs (18-25 ms): 0.3 ms with one person, 2.5 ms with two (3 ms with 76 jobs without a task).
- A run: its task's person (`orch_person.known`, kept while the task's, its implementer's and its plan's task.json are the same objects);
- this home's interactive conversations and its jobs without a task (stored usage, whole at the job's end; in no total of the board; not a bare beacon job whose run a task or plan has: the run's
  sessions count it): the home's person (`home`, from the board `boardpeople.own`: never the reader), with config `store` on the person in the job's row (`store_jobs.bare`, one question a build,
  without those that ran in a private repository of somebody else than the reader: by the id its row kept at the start, `repo_id`, and by `repoid` for its folder, so a linked worktree is its
  repository and a path which that one had before, or has on another machine, is not; no answer: no `people` in that build);
- a job in a subfolder counts for the repository above it;
- nobody to name: `unknown`.
- Folders of one name that `webusage` keeps as one have no id.
- Tests `tests/test_usage_person.py`

## `ccbridge/people_doc.py`

The People page: `GET /api/people.json?days=1|7|30`, `web/people.js` / `people.css` (`#/people`).
Rules and numbers in full: docs/design/APP-ONLY.md, "The People page". With one person, or config `people_page` off: 404 and no link.

- `build(root, person, days)`: the administrator gets everybody, any other person their own row; made ahead and kept per reader as Home is (`webapi._page`).
- `_machines`: the slices, cards and Prometheus on a thread of their own (`machine_local.Kept`), `{"why"}` until the first reading is there.
- Tests: `tests/test_people_who.py` (who, through the socket, store away), `tests/test_people_page.py` (speed, Chrome).

## `ccbridge/people_tokens.py` / `ccbridge/usage_split.py`

- `gather`: `webusage.annotate` and `usage_people.people` with `into`: the parts themselves; `tokens`, `hours` (the alerts' base), `jobs_of`.
- `usage_split.Split` hangs on each `webusage._Series`: its parts by model are made when first asked for. A model without a list price: None.
- Tests: `tests/test_people_numbers.py` (against a count of its own).

## `ccbridge/people_machine.py`

- `began`: when the slice became active, from systemd; its folder's times move.
- `once`: disk traffic of stacked devices (LVM, encryption, RAID, loop) one time, by `/sys`: the lowest devices listed, less a mirror's copies (a hot spare has none); `MIXED` where it cannot be told.
- `cgroup`, `cores` (the difference of two looks), `queries` / `ask` (Prometheus, 2 s for all), `use`, `cards`. Every figure is `{"v"}` or `{"v": null, "why"}`.
- Tests: `tests/test_people_machine.py`, `tests/test_people_scope.py` (a real unit; outside the box), `tests/test_people_edges.py`.

## `ccbridge/people_events.py` / `ccbridge/people_config.py`

- `names`: whose a name in the file is, accounts before ids.
- `read`: the host's file of sign-ins and grants, as foreign data. `check_config`: the keys `people_*` and `person_*`; apart, because every command reads the config.

## `ccbridge/people_card.py`

- `cards`: the result card per person, repository and goal; what a change was is kept per task by the documents it was made of.
- `_book`: `reject`, `reopen` and the questions still standing in a decisions book; `_steps_in`: only questions that the administrator answers.
- Tests: `tests/test_people_results.py`.

## `ccbridge/people_act.py`

- `POST /api/term/people`: worker slots, pause, continue; the board's alone, the administrator's own window alone (`webapproval._refused`).
- Tests: `tests/test_people_act.py`.

## `ccbridge/people_alerts.py`

- `spikes`, `limits`, `Cards`, `disks`: the four rules; `fresh`: one notice per occurrence; `Round.round` each 60 s, `met` (from `webpeople.mark`) is the gate. Tests: `tests/test_people_alerts.py`.
- In the core: `find_told` (over `store_sums.read`), `bounded`, `_core`; the notices are kept in the store and shown by each person's program.

## `ccbridge/people_sums.py` / `ccbridge/store_sums.py` / `ccbridge/store_schema_sums.py`

- `people_sums`: a thread of `person_runner`: `now_` each minute, `use` every 5; `show`: the core's notices, once each.
- `store_sums`: `hand_in` (through the door, the caller's own row, `clean` first), `notices`, and the core's `read` and `tell`. Schema version 7.
- docs/design/STORE.md 3.2, "Sums". Tests: `tests/test_people_sums_*.py`.

## `ccbridge/webread.py`

the run board's file reads (split from `webruns` for the 450-line rule): `JSON_MAX`, `read_json(path, derive)`, `slim_graph` / `read_graph` (a problem's `handed_in`: when its last candidate came, for
`termwait`), `problems`, `graph_counts` (see `webruns`)

## `ccbridge/webdelta.py`

- `GET /api/runs-delta.json[?since=<version>]`: what changed in `runs.json` since a kept version, else the full document;
- read only.
- The version is `webcache.Encoded.tag`, also the ETag (`webapi._send` makes the 304).
- Delta: `{version, since, runs, parts, gone, order?}`;
- full: `{version, doc}` (no or unknown `since`, e.g. after a restart; a delta not smaller; run ids not distinct strings).
- Kept: per runs root, hashes and run ids (never texts) of the `KEPT` = 8 newest versions plus the versions pages hold (`_held`: a version given to a page, counted per page; a page asking from `since`
  and given another lets `since` go, so about one per tab, at most `HELD_MAX` = 64, each for `HOLD` = 120 s: a late or backed-off tab still gets a delta), `MADE` = `KEPT` + 1 encoded answers of the
  current one;
- `prepare(full)` (the runs writer, after each build) makes the answers from the held versions asked in the last `PREP` = 8 s, so a warm poll makes none and no answer is made for a version every tab
  has left;
- the version answered is always put back among the kept (one `prepare` made first and a prune dropped is still a delta base once given: `tests/test_runs_writer_delta.py`).
- Page: `board_core.pollRuns` -> `board_data.applyDelta` (throws before changing anything; then one full fetch);
- it polls every `POLL_MS` = 2.5 s from a poll's start, `LIVE_POLL_MS` = 1 s on board views (not Terminal / Log) while a run runs, until `LIVE_QUIET` = 5 runs polls in a row found nothing new
  (`board_core.pace`: page freshness <= 2.5 s with the writer's snapshot age; a stale "running" ends it), eureka.json and the run's graph still at most every 2.5 s, the full backoff after a failure
  (`tests/test_board_live_poll.py`);
- unchanged runs stay the same objects.
- `board_parts.shownNow` lists everything from runs.json and the clock that the current view renders: a view reading more must list it there, else it goes stale.
- Tests `tests/test_delta_page.py`

## `ccbridge/webwriter.py`

- the runs writer: one daemon thread per (runs root, home) keeps runs.json and the runs-delta answers warm, so `/api/runs.json` and `/api/runs-delta.json` only serve.
- Every `EVERY` = 0.4 s (start to start, `REST` after a longer build; a build that gives the same body doubles the period up to `CALM` = 1.2 s, a changed one sets it back) it builds through the same
  `webcache.Flight` as a request (never two builds at once) and calls `webdelta.prepare`.
- No request for `IDLE` = 60 s: it drops its body and ends (no tab, no CPU);
- the next request builds in place, is answered at once and starts it again.
- A build / prepare that raises, a thread that dies or cannot start: no snapshot, requests build themselves (500 only when that fails too, as before);
- logged once per failing streak to the server's stderr.
- Freshness: a change waits at most one period + one build, then the next poll.
- **A page made ahead** (`lead`; eureka.json, home.json, plans.json through `boardpages.ahead`): a request orders one build, `boardpages.AHEAD` s later at the earliest
  and ready just before the kept version ends: never more builds than when each request built, none by the clock; a version whose build began over 3 s ago is not served.
- `ENABLED` False in the test suite (`tests/conftest.py`: tests change a file and ask at once).
- Tests `tests/test_runs_writer.py`, `tests/test_page_last_version.py`

## `ccbridge/webclicks.py`

- the answer to a click: `/api/task|plan|run/<id>.json` (`answer`) and `/api/map.json` (`map_page`). Store off: each request makes its page itself.
- `Look`: `webplans.Facts` with the jobs' records and decisions books they need, one per person, made with that person's runs.json (`look_with`), so about once a second while a
  window asks. Any thread reads it, no one changes it. Not used when older than `LIMIT` (2.8 s) or when the person's lists hold other tasks now: then one new look for all
  clicks that wait (`_fresh`), with a runs.json built for it.
- At each click the store says, in one question (`webpeople.place`), where the id is for this person (403, 404), and a fingerprint
  (`store_people.sight_of`): the ids on their lists and the repositories closed to them (`CLOSED`; the Map counts jobs of no task).
- Read at the click: the run's graph.json, findings.json, the last writes of a job that died; each by its time and size.
- git comes after the answer (`webplans_git.soon`): `changes: {pending}`, the page shows its still bars and asks again after 0.3 s.
  A page kept for an outage gets the list git made since (`since`), never one that `soon` had refused as too old, and is asked for at the usual pace.
- The Map of today is made again behind a look when it is older than `RENEW` (1.4 s) and given under the look's two conditions; other ranges are made at the click.

## `ccbridge/webplans.py` / `webplans_git.py`

the Plans page's facts, read only: `/api/plans.json`, `/api/plan/<id>.json`, `/api/task/<id>.json` (`plans.js` gets runs.json and eureka.json from the shell, `mount(el, feed)`, never by a second poll;
its filters live in the address; a running job's tokens are its live figure or "–": `Facts.used`; the "Trace in Langfuse" link stands beside the task's title) / the files a task changed (`git diff`,
no lock, never a write)
A plan with waves has `waves` ({step: wave}) in plans.json: the page draws the Waves panel from it before the plan's own answer.

- `plans.js` keeps what its last 20 views read (in memory; `remember`) and draws it in the turn of the next visit; before a plan's answer came it draws what the runs say (`sketch`),
  the chosen task's panel with it (`rowOf`, `criteriaGap`; it stays on that task until its state changes, `S.first`), and
  bars (`.pl-gapbar`) for the numbers still to come. A 403 or 404 forgets that address. `patch` puts in only what differs.
- `eureka.js` keeps the questions and panes it read last; a first visit draws the shell's copy (`feed.eurekaAnswer`). Tests `tests/test_page_last_version.py`

## `ccbridge/webapproval.py`

- `GET /api/term/approvals`: what waits (for others: what and whose), or with `what` and `version` the whole change; `POST`: the administrator's click, the one way to `store_approvals.put`;
- `_refused`: a pane, job or worker above the sender, another person, a login that is not this very window's
  (`termauth.may_approve`; the core asks the administrator's terminal server, `boardvouch`).
- `web/approvals.js` (`window.ccbApprovals.create(env)` -> `place(column or null)`): the panel on Home and the dialog with the change, only while home.json says `approvals`.
- Tests `tests/test_approvals_who.py`, `tests/test_approvals_page.py`

## `ccbridge/webask.py`

- the queue on the board: `Asks(person)`, the one list behind Home, the Plans page, runs.json's `needs` and every count;
- `goes_on`: does anything of a plan with an open question still go on?
- `POST /api/term/ask`, answered by the board itself; where the core has its own account, by the caller's own terminal server, in the caller's queue alone
  (each person's questions have their own numbers: a number never reaches another person's question);
- `refusal(pid)`: may this process act for Ve (also `app dial`)?
- `term_key(path, repos)`: the Terminal's key of a question's repository, a field of runs.json's `needs` (`Asks.place`, only `who` "ve") and of `needs_you`;
- Section "Questions during a run" in `docs/ARCHITECTURE.md`. Tests `tests/test_askq_ui.py`, `tests/test_ask_repo.py`

## `ccbridge/webcache.py`

- what the board keeps between two builds.
- `Parts.get(name, made_from, make)`: a derived value, made again only when one of the objects it was made from is another one (`read_json` returns the same object while a file's (mtime_ns, size,
  inode) hold; `same` does it for values made anew);
- parts a build did not use are dropped at its `end`.
- `listing(dir)`: the `*.jsonl` names, listed again when the directory's mtime changed or is younger than `LIST_SETTLED`;
- it never stands for the files' content (a rewrite inside leaves the directory's mtime alone): every file has its own `stat`.
- `Flight`: one build at a time;
- a request only takes a build that began after it came, so a change shows at the next request.
- `Encoded`: body, ETag and gzip form, each made once.
- `accepts_gzip` (q=0 refuses).
- Tests `tests/test_webruns_incremental.py`, `tests/test_webapi.py -k gzip`

## `ccbridge/mapfacts.py` / `ccbridge/mapread.py`

the Map page: `map_counts(since, until, root, plan)` (shape: module docstring; None = not measured, 0 = none) and GET `/api/map.json` (`body`: `web/map.json` plus the counts) / its cached file reads
- A job is worked out again when its record, its result, its role or a session file changed; the files of one that ended over 10 min ago are looked at once a minute.

## `ccbridge/webparts.py`

- a task's part of runs.json from its task.json alone (`_static`, `_record`), kept per board (`board_of`: ccbridge home + runs root) while the task.json, the renames, its repo's real path (with
  renames) and the time zone are the same.
- `records`: all parts;
- `newest`: what the board shows, newest first.
- `webruns.repo_paths` = the repo list of `/api/term/repos` from these alone: no job, graph or session file is looked at (before, every Terminal request built the whole runs.json for it).
- Tests `tests/test_termrepos.py -k repos_cache`

## `ccbridge/websums.py`

- usage sums kept between builds.
- `resumed` / `less`: a run's file resuming a session of an earlier file there counts its `result` (a running total: `--resume` restores `modelUsage` and `total_cost_usd`) less the largest earlier
  one.
- `spans`: a session's share of each window plus the interval of `now` in which it holds (until a message's time passes an edge);
- `Run` / `Repo`: one run's / project's sums, made again when a session changed or that interval ended;
- `Claims`: which message ids the interactive conversations count for (only new ids are taken in; started over when an id is taken away)

## `ccbridge/webterm_control.py` / `ccbridge/web/control.js`

- Stop all / Restart all (the restore banner and `/api/term/restore` are gone; `ccbridge term restore` stays).
- `route(h, method)`, auth as the pane endpoints on GET too (it reveals plans and panes): `GET /api/term/control` -> `{**stopall.status(), orphans: orch_handoff.orphans()}`, `?preview=stop|restart`
  adds `preview` (`stop_all` / `restart_all` with `dry_run=True`);
- `POST {"action": "stop"}` -> `stop_all("board")`;
- `{"action": "restart", "adopt": [plan]}` -> `restart_all("board")` then `handoff(p, "board")` per plan (answer `handoffs`; a failing one is its own row). 400: unknown action / preview, an adopt id
  `orphans()` does not list (checked first, nothing runs);
- POST refused inside a worker (`refuse_inside_worker`, 403);
- `stopall` / `orch_handoff` imported per request (absent: 503).
- `control_people.js`: the administrator's "pause this person" in those dialogs; without the file the rest works.
- Page: `control.js` (window.ccbControl, index.html's `#ctl` right of the tabs on every tab): Stop all / Restart all (N waiting, list in the title), "Stopped since HH:MM" / stopping / restarting
  disable them;
- read on board_core's tick at most every 5 s (no own timer, nothing while hidden);
- in-page modal dialogs (Cancel focused, Esc, Tab trap; never `window.confirm`): stop counts, restart list + orphan checkboxes (checked when `suggest`), results in the dialog;
- calls via `board_repo_dialog.makeApi`.
- Tests `tests/test_web_control.py` (`-k control_`).

## `ccbridge/webmachine.py`

- `GET /api/machine.json?range=30m|2h|today|7d` (another range: 400), the numbers of the Machine page (section "Machine page").
- Fixed queries `NOW` (instant), `SERIES`, `GPU_SERIES` (range) against config `prometheus_url`;
- `fetch` (one bounded request, no proxy or redirect), `in_time` (8 readers, everything within `LIMIT` 2 s), `check_config` (both URLs).
- Tests `tests/test_web_machine.py`

## `ccbridge/machine_local.py`

- what Prometheus does not know or cannot say while it is away: memory by program (`/proc/<pid>/status` `RssAnon`; grouped by `GROUPS`, else the short name's first word), RAM, disk, the
  cards by `nvidia-smi` (power limit, whose memory), the next backup's time (`systemctl show`).
- `Kept`: a command's last value, renewed by one background run;
- older than 3 x its `ttl` it is not served.
- Only names leave it: no command line, path, user or pid

## `ccbridge/machine_live.py`

`GET /api/machine-live.json[?since=T]`: the numbers of the last second, read from this machine by one thread for all pages (section "Machine page", "The last second").

## `ccbridge/webterm_machine.py`

- `POST /api/term/machine {"op": "sleep" | "wake"}` behind `webterm.route`'s checks: vLLM's `/sleep?level=1` / `/wake_up` at config `support_model_url`.
- `state(base)` for the Services block. 409 with the reason: no sleep mode, no model set up, requests under way or their number unknown (sleep), another change running, no effect; 502: no answer

## `ccbridge/webterm_accounts.py` / `ccbridge/web/accounts.js`

- `/api/term/accounts` (shapes: the module docstring; "Claude accounts" in ARCHITECTURE.md): GET for any login, POST (`preview`, `change`) only for the window's (`termauth.may_switch`).
- The change is `cli_account.switch`, the body of `ccbridge account use`; each repository answers for itself.
- `accounts.js` (window.ccbAccounts): `ask` (the one question, from the preview), `asker` (the buttons of "Needs you", a tick box per repository), `table` (the Machine page's list).
- `term_accounts.js`: the account's name on a repository's row and its menu; nothing with one account.
- Tests `tests/test_web_accounts.py`

## `ccbridge/web/board*.js`

- the board's scripts, each <= 500 lines: classic deferred `<script>` tags in `index.html`'s order (no ES modules: the node tests `require` the same files, and `term*.js` are classic too), sharing
  `window.ccbBoard` (`B`).
- Pure: `board_base.js` (constants, checks, formats), `board_data.js` (server JSON normalised), `board_model.js` (waves, needs, filters, routes).
- `board_ask.js`: Ve's questions (`createAsks(env)` -> `A.asks`): the one answer form, its drafts, sending and "sent",
  for Home and the plans dialog (`view(v)`), and the counts per repository (`byRepo`).
- App parts, `B.parts.push((A) => ...)`, run in order by `createApp`: `board_core.js` (state `S`, elements, polling, navigation), `board_parts.js` (the plans dialog's rows, top bar),
  `board_plan.js` (the plans dialog's wave board), `board_dialog.js` (token details of a run, plans dialog).
- Entry, last: `board.js` (the router of all six pages: a page whose script or `mount` fails shows one sentence with "Try again", `render`, keys, boot).
- A name from an earlier file is destructured from `B` / `A` at the top and published by `Object.assign` at the end;
- one from a later part is called as `A.name()`.
- A new file: `index.html`, `board.js`'s node list, `BOARD_JS` in `tests/test_web_board.py`.
- Tests `tests/test_board_split.py`

## `ccbridge/webversion.py`

- The version of the page's files: a hash of the names and contents of what `webapi` serves from `web/` (and the vendored xterm). A file is read again only when its stat changed.
- `webapi` puts it into `index.html` (`stamp`, meta `ccb-version`) and on every runs.json / runs-delta.json answer, a 304 too (header `X-Ccbridge-Web`).

## `ccbridge/web/newversion.js`

- The button "New version. Click to reload" in `#newver` (foot of the rail):
  shown while the board names another version than the page's own; no version, nothing. Only its click reloads (`transport.reload`).
- Tests `tests/test_page_version.py`.

## `ccbridge/web/redraw.js`

- What a redraw must not take from the person. WebKit makes a click only when the pressed node still stands where it was: none after it was replaced, taken out and put back, or got a new `textContent`
  (its `nodeValue` may change).
- `holdOf(env)` -> the document's one `hold(boxes, draw)`: true while the main button is down in one of `boxes`; the caller returns, and `draw` runs once right after the press. `draw` is the key: the
  same function each time. Every part that a poll or a timer draws and that holds something clickable begins with it (`if (hold(box, render)) return;`).
- A press ends with its click (the click's own drawing is not held), the release, `pointercancel` (touch scroll), `dragstart`, `contextmenu`, a move without a button (released outside), the window's
  `blur`, a hidden page, and after `MAX_MS` (2 s). It listens to the pointer only while a button is down.
- `morphKids` / `place` / `setText`: patch a list in place. The board's dialog and the Terminal's repository rows (`term_repos.js` `renderList`) keep their elements, so hover, tooltip and focus stay.
- Tests `tests/test_click_counts.py` (mouse: `tests/fixtures/clicks.js`); in the real engine `python3 tests/tools/click_trial.py`

## `ccbridge/web/`

- the run board page (`index.html`, `board*.js` (shared `board_repo_dialog.js`: repo delete / Remove from list), `board.css`; routes for `app open` and a notice's click: `#/r/<repo>/plan/<id>`,
  `#/terminal/<repo key>` and `#/terminal/<repo key>/<pane 0-3>` (that pane shown alone, Maximize, once its card exists; no card: nothing changes); textContent only, strict CSP: `webapi.CSP`).
- The plans dialog's wave board: `planLayout(plan, g, runs)` -> `{grid, cols, loose}`: no step with a `P<n>: wave <k>:` label -> `grid` = every step in plan order (`waveGraph` draws `div.graph.sgrid`,
  the same `stepBox` cards);
- with waves -> `cols` (one `div.col` per wave, cut by `chunk(boxes, COL_MAX)` = 6) and `loose` = the unlabeled steps, `div.nowave` below the graph;
- no graph.json -> one "Tasks" column.
- "Not linked to a step" (`unlinkedTasks`): the first 20 rows and a link to the plan page;
- tests `NoWaveGrid` (`test_nowave_grid_*`).
- `normalizeRuns` splits runs.json's `needs` by `who`: `needs` (only "ve"; no `who` = the orchestrator's, never an alarm) feed every "Needs you" count (header, tab title `tabTitle`, sidebar, badges, a
  plan's summary), `handling` (the orchestrator's) feeds the neutral side: Home, the Plans page's "Waiting on Claude" (`side=claude`, `sideCounts(...).claude`, `repoRuns(..., handling)`) and a run
  row's neutral chip (`handlingChip`);
- tests `tests/test_web_board.py` (`NeedsSplit`: `test_needs_split_*`).
- A run row's token count is `<button type=button aria-haspopup=dialog>` (`dlgButton`, class `tokb`, keyed `tk:run:<id>`, no `title`);
- a click / Enter / Space opens ONE dialog (`openDlg`: `div.dlgbk` > `div.dlg[role=dialog][aria-modal]` appended to `body`, outside `#page`) whose content `dlgContent` (total, `tokenParts` counters
  with bars, `cacheHit`, sessions, ≈ $) is patched in place by every `render` (`renderDlg`);
- `S.dlg` = {src, btn, from};
- Esc / × / a backdrop click close it and refocus the opener by its `data-k`, `onKey` keeps Tab inside it (`trapTab`, `.dfoc`), `applyRoute` closes it on another page (`pageOfRoute`);
- tests `TokenDetails` (`test_token_details_*`).
- `renderTop` draws the rail on every page;
- Plans carries the number of running plans, the Terminal none for its repos;
- tests `TerminalTabNoCount` (`test_terminal_tab_no_count_*`).
- Repo rows without runs share a project name with other rows: `board_data.js` / `plans.js` key them by project + `@term_key`.
- The Terminal plans dialog: `term_repos.js` draws a plans button on each repo row from `env.plans` {count, open, names}, and `plansChanged()` redraws the list when the counts change;
- a click opens it in the same turn from `S.runs` (`openPlans`); the names "P<n>: title" come with the panes answer (`planNames`), on the same rows. The order is that of
  the last answer for the repo, kept in `term_repos.js`, and stands until the next opening; a number still to come is a still bar (`.dph`), ended by the newest answer, an error or 10 s;
- the one motion is in `shell.css` (`m-in`, `.m-list`): a section carries `.m-list` for 0.6 s from the opening, and loses it at once when a poll changes the rows;
- a repository with questions (`env.plans.asks`, from runs.json's `needs`): the box is `.tplans.need` with their number, the row has a line and comes first
  (`ordered`; not while `inHand`);
- its dialog has the section `askSection`, whose rows are home.json's, polled only while it is open;
- the route `#/terminal/<key>/plans` opens that dialog alone (`S.askFor`, `openPlansOf`). Tests `tests/test_ask_repo.py`;
- `S.dlg` kind "plans" reuses the token dialog's machinery (`openDlg` / `closeDlg` / `trapTab`);
- `termProject` (a Terminal repo -> board project) and `repoPlans` (open / running, then `DONE_PLANS` = 10 finished) are pure;
- `planBoard(plan, g)` draws the dialog's board;
- `graphIds` asks only for the dialog's plan so its graph.json is polled;
- tests `TermPlansList`, `TermPlanWaves` (`tests/test_web_terminal.py`)

## `ccbridge/web/` Eureka

- `term_base.js` pure `cards(panes)`: [0] when open + claude panes 1..3 + [7] while <= 4 cards, else [1, 2, 3, 7] (the shell card steps aside page-side only, never stopped);
- the Eureka card has no model selector, close or "+", only Restart (`restartEureka`; `rules.busy` of pane 7 = `termrestart.eureka_busy`, its REQs first).
- `statusWord` (`chờ REQ-<n>`), textContent only.
- Tests: `test_term_eureka_layout.py`, `test_web_eureka.py`

## `ccbridge/web/` shell and Home

- the shell: `index.html` (`nav.rail`, header, `#page`), `shell.css` (every colour and size token, `--p-*` / `--c-*`, in rem: 15 px, 20 px from 3200 px on; one dark theme, whatever the system asks
  for; rail, header, Home's grid; from 1701x1100 on Home is exactly the window and long lists scroll inside their panel), the rail Home `#/`, Plans `#/plans` (the former Repositories page), Terminal,
  Eureka, Map, Machine (`board_parts.js`).
- Old links `#/overview`, `#/log`, `#/logs/...` parse to Home.
- Plans (`#/plans`, `#/r/...`), Eureka, Map and Machine: `board.js` (`PG`, `ownView`) loads `/web/<name>.js` and `/web/<name>.css` on the first visit, `window.<Name>Page.mount(el)` when the page
  opens, `.unmount()` when it closes, one at a time;
- a file missing or a `mount()` that throws: one sentence with the error and "Try again" (the half-built page is unmounted; leaving and returning tries again).
- On every page but Home the header's filter is hidden;
- the board asks for a `graph.json` only for the plans dialog.
- `finder.js` (Ctrl K, `window.Finder`) is loaded at boot.
- Home: `home_model.js` (pure: tiles, lanes, SVG paths, rows on the axis, words, search) and `home.js` (`createHome(env)` -> `host`, `show`, `hide`; polls `/api/home.json` every 3 s and
  `/api/machine.json?range=30m|2h|today|7d` every 10 / 30 s with ETags, only while Home is shown and the page visible; either may fail alone: dashes and one sentence).
- One marker (`--x` on the host) crosses every lane: pointer, or arrow keys and Escape on the focused panel.
- Every text via textContent, links via `safeHref`;
- `createElementNS` and `.style` only in `home.js`.
- Tests `tests/test_web_home.py`, `tests/test_web_board.py` (rail).
