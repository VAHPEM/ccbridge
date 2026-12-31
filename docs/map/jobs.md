# jobs

Jobs, the start lock, holds, billing, traces, the test environment.

## `ccbridge/cli_jobs.py`

single jobs (`run`, `resume`, `beacon`; `launch`; `_model` (`--model`, else for `resume` the parent job's stored model, else `config.worker_model`; a bad name a `UsageError`); bare `beacon`'s init
gets `defaults=config.beacon_default_sets(cfg)`; `_new_job`: every single-job start (`run`, `resume`, bare `beacon`) checks one job per working tree (and with `beacon --allow-mac` the hold
`mac-desktop`: refused, no queue, while taken) and writes its meta (with `starter_pid` / `starter_start`) under the start lock `resources.lock()`; `_refuse_mac_leak`: `run` / `resume` /
`beacon --no-setup` without `--allow-mac` in a directory whose MCP config names `labhand-mac` are refused before a job exists, `beacon` with setup checks again after it (`orchestrator.mac_leak`)) and
the job readers (`status`, `wait`, `digest`, `result`, `tail`, `view`, `window`, `stop`, `list`)

## `ccbridge/resources.py`

- exclusive lab resources (`--hold`, scheduling only): `parse` (`NAME_RE`, `WELL_KNOWN` incl. `mac-desktop` and `desktop`, the user's real screen; `MAC` = `mac-desktop`, implied by `--allow-mac`),
  `lock()` (exclusive `fcntl.flock` on `<home>/resources.lock`: THE start lock, taken by every job start, task (`orch_tasks.start_task`) or single (`cli_jobs._new_job`), from its checks until the
  job's meta is written; `_race_hook` = the race tests' FIFO seam, "checked" called by every start), `reach` (THE place for what a name stands for, files and rows), `holders` (from live jobs:
  `jobs.holds_now`; store on: the rows of `holds`), `blockers` (live holders + reservations by queued tasks ahead in `arbiter_order`) / `reason` ("waiting for R (held by TASK, job JOB)" / "waiting for
  R: behind TASK (high)"; fifo: "TASK queued earlier"), the arbiter (`arbiter_order`, `effective_level`, `lift`, `task_priority`, `owner_last_starts`, `queued_view` / `queued_ordered`, `explain`,
  `check_config`; section "Arbiter"), `report` (`ccbridge resources`, under one `jobs.ps_snapshot()`), `queued_oldest_first(ts=, statuses=)`;
- `orchestrator.set_holds` = `task hold`;
- tests `tests/test_resources.py` (`test_resource_lock_*`, `test_resource_cli_*`, `test_resource_race_*`, `test_resource_fifo_*`), `tests/test_arbiter_{order,slots_holds,mergeq}.py`,
  `tests/test_start_lock.py` (`test_start_lock_*`)

## `ccbridge/arbiter.py`

- the pure order of all waiters (section "Arbiter"): `arbiter_order`, `effective_level`, `lift`, `LEVELS`;
- called as `resources.X`

## `ccbridge/jobs.py`

- job dir layout (docstring), `Job`: the one place that knows whether a job is files or, with config `store` on, a row (`store_jobs`): `meta`, `update`, `change(fn)`, `result`, `end`, `ask_stop`,
  `stop_asked`, `child_pid`;
- files: `meta.json` under the flock `meta.lock` (`locked(path)`: the per-file flock, innermost), `spawn_runner` (the runner's env drops `termlaunch.SESSION_MARKERS`, `API_KEYS` and
  `ledgerio.PANE_VARS`: a worker can `ps -E` its parent; double fork through `_DETACH`, which writes runner.pid, and a fresh tag in place of the pane host's kill tag, so a pane's stop or restart never
  kills a job started from it while `refuse_inside_worker` still refuses the runner, tests `tests/test_job_survives_pane.py`), `resolve()`, liveness (`pid_alive(pid, expect=job id, fresh=)`),
  `ps_snapshot()` (one lazy `ps -A -ww -o pid,stat,lstart,command` (LC_ALL=C) per command / tick round serves `pid_alive` / `proc_start` / `_runner_in_ps`, only for pids `os.kill(pid, 0)` finds; a pid
  it lacks or whose row does not match `expect` gets its own `ps` (`_row`); only a row whose arguments ps could read is memoised (`fresh`: a readable mismatch = pid reused), a `(name)` row
  (`_unreadable`: macOS right after exec) is asked again up to `UNREADABLE_TRIES`, then "cannot say" (alive by `os.kill`), never stored; with `expect`, another user's process (EPERM) is no job's;
  `_runner_in_ps` falls back to a fresh `ps -A`; `stop` / `_wait_gone` never use it (`fresh=True`)), `Job.status(m=)` (a runner found gone: the meta is read once more, so a job whose runner recorded
  its end and exited after `m` was read is never `lost`, tests `tests/test_status_lost_race.py`; `starting` while younger than 20 s, or while it has no runner and its starter lives: `starter_alive` =
  `starter_pid` + `starter_start` (`proc_start` = lstart, blanks normalised)), `holds_now` (a job's `holds` while it is live: runner alive, or starting while its starter lives (`starter_alive`,
  against pid reuse), or a runner the dead starter spawned found by `_runner_in_ps`), `recorded_live` (recorded as running, dead ones too; raises without an answer), `active_jobs` (one meta read; an
  ended job is skipped without a liveness check), `active_job_in(cwd)`, `stop()` (`_kill`: a process gone meanwhile is not an error)

## `ccbridge/jobtokens.py`

- token usage per job, task and plan, and the Factory's token alert.
- A job's files (`_files`): a `claude` job's `stream.jsonl`;
- a `beacon` job's sessions = the run's `sessions/*.jsonl` not in `token_sessions_before` (the names `runner.run_beacon` records in the meta before spawning; a job without it: none), an ended job's
  only those whose file-name time is before its `ended_ts` (later jobs add to the same folder);
- a job without `ended_ts` (lost) is bounded by the next job on its run / Claude session (`_next`, not asked by the runner that ends: that job's `token_sessions_before`, else its `started_ts`; also
  the transcript window's end).
- `measure(job)` (via `jobscan`) groups them by `session_id`;
- per session (`_session`): with Claude Code transcripts (`jobscan.transcripts`: `<CLAUDE_CONFIG_DIR>/projects/<cwd>/<sid>.jsonl`, else that name in any project folder, plus
  `<sid>/subagents/*.jsonl`), every message id of the job's stream files plus the transcripts' timed within the job (from its start to its end, no margin: a resumed session splits by job, also one
  resumed a second later) once, counted and priced as the transcript records it, usd = max(priced, the session's largest `total_cost_usd`);
- without transcripts, the last `result`'s `modelUsage` (summed: all turns and subagents; a running total that `--resume` restores, measured on 50 of 50 resumed files, so less the session's total
  before the job: `_prior` = the run's earlier session files / a resume job's parent stream) or, without it, each file's `usage` (the last turn's), plus the messages after it, priced. -> {input,
  output, cache_read, cache_write, total, usd (None when no session had a `result` and no message a priced model), usd_note (why usd is None or leaves a model out), usd_by_session (the session's
  running total), usd_own_by_session (this job's own spend), sessions, ctx (largest main-thread last-turn context)} or None;
- `runner.main` stores `stored(job)` in `result.json`: `usage`, or `usage_note` (why none) at every end (done, stopped, failed; a failure never costs the job its end);
- a stored usage is never recomputed;
- `of_job` = stored (`clean`ed) or, for a live job, measured now;
- an ended job without it: None (shown as nothing).
- `add` sums two usages: a session in both once, usd = max(largest running total, sum of own spend), counters add;
- `of_task` sums jobs, `of_plan` the linked tasks (`links`, each once, exact ids only), `of_view` picks.
- `short` = the board line's `tok 1.2M $3.40`, `line` = `digest` / `task show`.
- `alerts(cfg, tid, last job, its status, task usage)` -> [(signal, text)]: `tokens:job:<id>` (usd > `usage_job_usd_max` or ctx > `usage_job_ctx_max`), `tokens:task` (task usd > `usage_task_usd_max`);
- `orch_board.task_view` puts them in `token_alerts`, `attention` adds the texts (no `;`), `signals` the signals, `cli_watch.event_line` prints kind `tokens`.
- Tests `tests/test_tokens_usage.py` (`-k task_token_usage`), `tests/test_tokens_alert.py` (`-k token_alert`), `tests/test_job_usage_complete.py` (`-k usage`)

## `ccbridge/jobscan.py`

- a job's session files and transcripts read for `jobtokens.measure`: `scan(path)` -> `Rec` (first `session_id`; assistant messages by `message.id`, last line wins, first-seen `seq`, model, counters,
  1-hour cache-write part, `speed`, main thread or subagent, time; the last `result`: cost, `modelUsage` sums (`model_usage(e)`, also the board's), `usage`, ids before it), cached per (inode, size,
  mtime), a grown file read on from its last full line unless the `MARK` bytes before it changed;
- `transcripts(sid, cwd)`;
- `PRICES` (USD per M: input, output, cache read, 5-minute and 1-hour cache write; source and date in the module text) and `price(msg)` (None: model not in the table; fast mode 2x; `LONG`: Haiku 5.5's
  5x card above a 100K prompt).
- Tests `tests/test_job_usage_complete.py`

## `ccbridge/jobversion.py`

- what a job ran with, kept in `meta.json` whether traces are on or not: `instructions(job, cwd)` (sha256 over the contract / template without the task's own spec, id, notes, plus the CLAUDE.md and
  rules files Claude Code loads, imports followed; set by `runner.spawn_child`), `ran(job)` -> `claude_version`, `model_ran` (the model with most main-thread output), written by `Noting` (a thread of
  the runner, every `NOTE_S` until the model is known, then every `AGAIN_S`, writing only a change, so a job whose runner dies has them too) and once more at the end.
- No text at all: None (shown as "-").
- A failure gives None / {}, never a failed job

## `ccbridge/traceon.py`

- the switch of Claude Code's own telemetry: metrics (config `metrics_otlp_url`) and traces (`traces_otlp_url`), each "" = off;
- both off: `otlp*` / `tracetree` are never imported and `start` leaves the environment unchanged.
- `clean(env)` + `NAMES`: the one list of what a job (`runner.child_env`, receivers on or off) and the merge runner (`mergeq.spawn`) never inherit (`OTEL_*`, the switches, a parent trace);
- panes keep theirs.
- `start(env, job=None, argv, metered)`, `end_job`, `end_pane`, called by `runner` and `ptyhost`;
- `annotate`: runs.json's `live` and `trace`.
- A job on the local model is traced but not metered (`metered=False`: its price is made up)

## `ccbridge/otlp.py`

- `Relay`: the ONE receiver of a job or pane, a server on a free loopback port with a secret path for each signal that is on (`Sums`, `Spans`), answers 200 at once;
- `close` ends both within a few seconds whatever the receivers do.
- `start` is the only place that sets a session's variables (`environment`: logs, all `OTEL_LOG_*` and a signal that is off are off, inherited `OTEL_*` removed, `TRACEPARENT`);
- one signal failing leaves the other.
- Addresses: loopback http only (`split`).
- A pane's relay binds before the host's fork, its threads start after it

## `ccbridge/otlp_metrics.py`

`Sums`: a session's metrics, an allow-list of names and label values, added up over the job's sessions and passed on to Prometheus (`metrics_otlp_url`)

## `ccbridge/otlp_usage.py`

those sums read back: `annotate` (runs.json's `live`, only while a job runs), `doctor_rows` (against the transcripts' count; over 2 % is a row)

## `ccbridge/otlp_traces.py`

- `Spans`: Claude Code's spans, translated and sent to `traces_otlp_url`.
- At most `QUEUE_MAX` wait, the rest is dropped and counted, like every span in a part or body of an export that cannot be read (`rows`; at least 1 each) (`trace_dropped`, `trace_unknown` in the meta
  / pane state);
- `close` takes `END_TIMEOUT` at most.
- A job's meta `traced`: `no` at the start, `yes` once the receiver has taken a span.
- `doctor_rows`

## `ccbridge/otlp_spans.py`

- the fixed list `SPANS` (Claude Code's span -> type, allowed attributes, the check each value must pass) and Langfuse's names.
- `translate` builds every span anew: tokens as `usage_details`, cost 0 on a model step;
- an unknown span passes with name and times only.
- A new Claude Code span or attribute is added here and nowhere else

## `ccbridge/tracetree.py`

- plan (session) > task (trace) > job (span) > Claude Code's spans.
- Ids are hashes of ccbridge's ids (`trace_id("task:" + id)`), so a link needs no lookup and an end sent twice is there once;
- `of_job` (a review: the reviewed task's trace; a job without a task: the first of its resume chain), `of_pane`, `end_spans` (the job and one `cost` entry per model, summing to the job's own `usd`),
  `annotate` (runs.json's `trace`, only with `traces_page_url` and a job with `traced` yes, whatever came after it).
- Tests of these five: `tests/test_traces_out.py`, `tests/test_traces_link.py`;
- a real job: `tests/tools/trace_trial.py`

## `ccbridge/rustpath.py`

- `add(env)`, used by `runner.child_env` (every job, its verifies, a `propose`, a demo) and `ledgerio.helper_env` (the verify of `plan propose`): no `cargo` on PATH -> the `stable` toolchain's `bin`,
  then `~/.cargo/bin`, at its END; why this order: the module's docstring, `core/README.md`.
- Tests `tests/test_rustpath.py`; the suite's own search: `tests/test_suite_core.py`.

## `ccbridge/runner.py`

- the detached runner: builds `claude -p` / `beacon watch` (+ `--extra --settings <deny-only JSON> --append-system-prompt`; both commands get
  `--settings mast_sandbox.worker_settings(mcp_opt_in(meta))`: Read / Edit / Bash denies of `<CCBRIDGE_HOME>/term` (`mast_protect.term_bash_rules`, R2 A03, best effort) and the desktop / file MCP
  servers' tools (`mast_protect.worker_mcp_rules`, R2 N1: `WORKER_MCP_DENY` or config `worker_mcp_deny`, minus config `worker_mcp_allow`; none for a job holding `mac-desktop`), tests
  `tests/test_term_secret_deny.py` (`test_worker_mcp_deny_*`)), runs it in its own process group (`spawn_child`), writes `result.json`;
- a stop before the child exists wins (`stop.requested` or the runner signalled: `state["stop"]`): checked before the spawn (no child; `result.json` `stopped`, `stopped_before_start`) and right after
  `child.pid` is written (the child's group SIGKILLed at once; `jobs.stop` writes `stop.requested` then reads `child.pid`, the runner the reverse, so one sees the other; tests
  `tests/test_stop_before_spawn.py`);
- `child_env()` strips ccbridge from PYTHONPATH, the `API_KEYS`, the pane variables and `termlaunch.SESSION_MARKERS` (a parent Claude Code session's variables, one list with the pane env's `MARKERS`;
  job markers added afterwards stay; `beacon_env()` is the one env for every beacon step: init / setup, teardown, plan init, graph, digest's status; tests `test_child_env_strips_session_markers*`).
- Claude in Chrome: every job start records `chrome_fields(cfg, source)` in meta (`orch_tasks._new_task_job` from task.json, `cli_jobs._new_job` from its fields): off for `mast`, `allow_labhand`, a
  `LAB_HOLDS` hold or a run whose earlier job was any of these (whatever the config says), for `task new --no-chrome` (task.json `want_chrome` false) and, by default, whenever nothing asked: on only
  with `task new --chrome` (`want_chrome` true) or config `worker_chrome` true;
- the argv always says `chrome_flag(meta)`: `--chrome` or `--no-chrome` (a meta without the decision: `--no-chrome`);
- `task show` prints `browser on / off` with the reason;
- the contract adds three lines (`contract.BROWSER_RULES`).
- Prompt rules are the only limit on what a worker does in the browser;
- the board is no page there.
- Tests `tests/test_worker_chrome.py` (`-k worker_chrome_flag`, `worker_no_chrome`).
- `claude_command` also passes a meta's `max_turns`, `strict_mcp` and `allowed_tools` / `disallowed_tools` (the token audit worker's only)

## `ccbridge/stream.py`

stream-json parsing: `render()`, `summarize()` (incl. `context_tokens`), `parse_report()`

## `ccbridge/digest.py` / `view.py`

status line and digest / live viewer and the Terminal window (`window_script`: view, then `_window close`)

## `ccbridge/leanstart.py`

- lean starts: what each role's session leaves out, the one place with the sets;
- `--supervised` for beacon's setup (section "Lean starts")

## `ccbridge/suite_scope.py`

- config `suite_weight` (section "Merge queue", "First on the CPU"): `of(cfg, wt)` (None with 0) -> `Scope`: `popen` (in place of `subprocess.Popen`; falls back to it), `end`;
- `end_left(wt)` (what a killed runner left; Stop all), `still(wt)` (does it run?), `check_config`

## `ccbridge/billing.py`

- API billing (Ve, 12 Dec 2026): `api_billing` (config, default false: `ccbridge config api_billing=true|false`, the one switch) is the default billing of new worker jobs and Eureka panes (at
  `api_share` 100; below, `apiday` picks);
- a task's `billing` (`task new` / `task continue` / `review new --billing`, task.json) or a single job's (`run` / `resume --billing`) wins.
- `with_chrome(cfg, src)` -> the job meta's `chrome*` fields plus `billing` api|subscription and `billing_why` (config / task / job, `untrusted: subscription` for lab / Mast work,
  `chrome: subscription`);
- `check` refuses `--billing api` for `--mast` / `--untrusted` / `--allow-labhand` / a lab hold / `--chrome` before anything exists (`Refused`, exit 2).
- The key: on Linux `apikey` (next row; `read_key` / `key_helper` branch on `keychain()`);
- macOS login Keychain, generic password `ccbridge-anthropic-api` (Ve: `security add-generic-password -U -a "$USER" -s ccbridge-anthropic-api -w`), checked by `read_key`
  (`/usr/bin/security find-generic-password -s ... -w`; tests: `CCBRIDGE_TEST_SECURITY`, a fake).
- **A job on Linux gets no read command: `helper_meta` starts its relay (`api_relay`), whose token is its `apiKeyHelper`.** What follows is macOS, and Eureka panes on both.
- Checked only when the child starts: the runner (`helper_meta`: bare jobs in `run_claude`, beacon jobs in `run_beacon`) and the PTY host (`ptyhost.Host.start` via `pane_argv`, Eureka specs only:
  `termlaunch.describe` puts just `billing` into spec.json).
- No env ever gets the key (P59 T2: ANTHROPIC_API_KEY with CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1 made Claude Code force permission mode default, so a `-p` job could use no tool and an Eureka pane would
  prompt): that child's Claude Code gets `apiKeyHelper` = the `security find-generic-password` command (`key_helper`) in the `--settings` it already receives (bare job: `worker_settings(api_helper=)`
  in `claude_command`; beacon job: the same after `--extra`, or its 0600 settings file; Eureka pane: `with_helper` adds it to the inline `--settings` JSON of its argv), and runs it itself, so beacon's
  `watch` supervisor (beacon's own API roles stay off, review F1), hooks, MCP servers and the worker's Bash never hold it;
- never a file, argv, log or board field.
- An inherited ANTHROPIC_API_KEY is stripped as before.
- No key / a failed read: the subscription, meta / pane state `billing_why` = `api requested, key missing: subscription`.
- `eureka open --billing api|subscription|config`: `~/.ccbridge/eureka_billing.json` per pane, read at its next start.
- Spend: `apiday.spend` / `summary`: what the API jobs cost per day, live ones included, on the day they started;
- `board` prints `line`, runs.json `usage.api` (the usage box), `_job` rows carry `billing`;
- `doctor_row`: on/off, key present yes/no (never the key), today's API jobs.
- Residual: a worker's Bash running the Keychain read itself is denied by command text only (`worker_sandbox`).
- Tests `tests/test_api_billing.py`

## `ccbridge/apikey.py`

- the API key on Linux and `ccbridge apikey set|status|remove` (refused inside a worker).
- `store`: `systemd-creds --user --name=ccbridge-anthropic-api encrypt - -` (systemd 256 and newer), the key by standard input, read back once, then written atomically to
  `<CCBRIDGE_HOME>/ccbridge-anthropic-api.cred` (0600).
- `read`: the decrypt command;
- `helper`: that command as `apiKeyHelper`.
- `stamp`: which file holds the key now;
- a relay notes it, so that a late refusal of the key before never rests a new one (`api_rest`), whatever the clock does.
- `trouble`: no or too old systemd-creds, in one sentence: nothing is stored, jobs use the subscription (`billing.NO_CREDS`), never a plain file.
- `wrong`: what `set` refuses, without the value.
- `deny_bash` / `paths`: what `worker_sandbox` refuses every worker (the name, the path, `systemd-creds ... decrypt`; Read / Edit of the file).
- Residual: that goes by text, so best effort;
- any process of the same user outside a box can decrypt;
- the OS boundaries are the box, which does not show the file, and Mast's sandbox.
- `helper` serves Eureka panes only;
- a job has its relay (next row).
- Tests `tests/test_api_key_linux.py` with a fake (`CCBRIDGE_TEST_CREDS`)

## `ccbridge/api_relay.py` / `ccbridge/api_relay_server.py` / `ccbridge/api_relay_bill.py`

- a job's way to the Anthropic API on Linux ("The relay of an API job" below).
- In the runner: `Relay` (`start`, `helper`, `env`, `shut`, `alive`, `usd`, `stop`), `Trouble` (it did not start: the subscription), `sweep` (folders of killed runners).
- The server process: `Handler` (token, method, path, headers, stream), `Meter` (the ceiling, and the room that requests under way hold), `upstream_of` (the one host).
- What it costs: `Asked` (the most a request can come to), `Bill` / `usd_of` (an answer, `usage.iterations` included).
- Tests `tests/test_api_relay.py` (fake API and box job, `tests/api_relay_world.py`)

## `ccbridge/apiday.py`

- API billing's share and limits ("API billing: share and limit" below): `with_share` (config `api_share`, chosen once in `create_task`), `reserve` / `held` / `closing` (config `api_day_usd_max`,
  `api_job_usd_max`), `Guard` / `finish` / `go_on` (a job at its ceiling), `bound` / `end_orphans` (its runner died), `spend`.
- Tests `tests/test_api_share_limit.py`

## `ccbridge/api_rest.py`

- the API refused the account or its key ("When the API refuses the account" in "API billing: share and limit" below): `heard` (asked by `apiday.Guard`), `begin` / `over` / `closed` (the record
  `api_rest.json`), `line` / `known` (what people read);
- `Walls` (who waits for which usage limit).
- Tests `tests/test_api_refused.py`

## `ccbridge/localmodel.py`

- `--model local`: a worker on this machine's model server (vLLM's Anthropic Messages API).
- `checked` / `server`: config `support_model_url` + `support_model_name` (empty: `NotSet`, only not ready; not loopback (127.0.0.1, ::1, localhost), a login or query in the address, a name holding
  "claude": `Refused`, one sentence, before anything exists);
- `check_config`: never a default (`worker_model`, `model`, A/B arms);
- `not_for_review`;
- `change` (`task continue --model / --billing`: checks the resulting pair and writes nothing; its function is `continue_task(apply=)`, called after every refusal there, so a refused continue leaves
  model, billing and the run's session limit alone), `set_model`.
- `down`: `/v1/models`, then a one-token message: away before the start: the job starts on the fallback (`model_table.away`);
- `require_up` in `start_task` ends a task with a refused address `failed_to_start`;
- `prepare` in the runner looks again.
- `child_env` (in `runner.spawn_child`, last): on top of `API_KEYS` it drops every `ANTHROPIC_*`, `CLAUDE_CODE_USE_*` / `_OAUTH_*` / `_SKIP_*` and the Bedrock token, then sets the address, the fixed
  token `local`, the model names, the context limits and the switches for telemetry, updates, betas and connectors;
- `with_settings` puts the same values into the job's `--settings` (they outrank other settings files' `env`), names `EMPTY` (provider switches, custom headers, socket, keys, login token) as "" there
  (that the real CLI takes an empty switch as off is assumed, not yet measured) and denies WebSearch / WebFetch on top of the worker's own deny rules.
- Session limit 70 % of `support_model_context` (`sets`).
- Ends: `Guard` (`local_max_minutes`; the server gone for three looks, 15 s apart), `--max-turns` = `local_max_turns` per session, beacon's own limits.
- Usage: `usage` moves the job's counters under `local`, the plan's stay 0, cost 0;
- `local_event` keeps its messages out of the usage box (`webusage`).
- Weaker than with Claude: auto mode's classifier asks the model named by ANTHROPIC_DEFAULT_SONNET_MODEL, so the local model reviews its own actions (deny rules and hooks do not depend on it);
- from 16 Feb 2027 Claude Code's auto mode refuses actions that need a check on a server without its server-side review (its own notice), so `local` needs another answer by then.
- Tests `tests/test_local_model.py` (a fake server)

## `ccbridge/model_table.py`

- every hand-out names its model and why (section "The model table"): `ROWS` / `text()`, `required` / `new_job` / `new_task` (before anything exists and before an A/B draw), `family` / `restricted` /
  `forbidden` / `hold` / `gave_back`, `stored` (`create_task`), `continuing`, `OPUS_FOR` (the closed list), `away` / `instead` / `fallen` / `fitted` / `fall_back` (`local` not ready), `marks`
  (haiku's session limit), `scope` / `pick` / `for_review` / `on_review` / `review_cmd` (a review's model);
- tests `tests/test_model_table.py`, `tests/test_model_table_review.py`

## `ccbridge/model_route.py`

- opus for a task: `checked` (`--opus-for`), `open_model` (an experiment may take it), `failed` / `escalated` / `by_itself` (two failed rounds on sonnet)
- tests `tests/test_model_routing.py`, `tests/test_model_routing_ab.py`

## `ccbridge/testenv.py` / `ccbridge/testenv_setup.py` / `ccbridge/testenv_files.py` / `ccbridge/cli_test.py`

- `ccbridge test` (section "Tests in a container"): image, container, sweep, doctor rows / `locate`, `main_commit`, `parse` (env.json), `Setup` (git objects of one commit, hash, build context) / the
  one snapshot filter, also run as a script by `tests/run_linux.sh` / the command.
- Tests `tests/test_testenv_run.py`, `tests/test_testenv_files.py`, `tests/test_testenv_gone.py` (fake docker: `tests/testenv_world.py`), `tests/test_testenv_live.py` (the real one)

## `ccbridge/testenv_broker.py` / `ccbridge/testenv_server.py` / `ccbridge/testenv_wire.py`

- `ccbridge test` for a job and for a verify (same section, "Broker"): `Broker` (`start`, `ready`, `stop`), `for_job` (runner), `beside` (verify lint, `problem add --verify`, `propose`, merge suite),
  `give` (environment, box) / the server process and its children `prepare`, `tests` / the protocol, `Cut` (first 1 MB, last 4 MB), the client `ask`.
- Tests `tests/test_broker_ask.py`, `tests/test_broker_guard.py`, `tests/test_broker_end.py`, `tests/test_broker_check.py` (fake docker, `tests/broker_world.py`), `tests/test_testenv_live.py` (the
  real one)

## `ccbridge/harness.py`

- the files the harness puts into a worktree (`WIRED_FILES`, re-exported by `orch_base`; `SETUP_RECORD`) and the repo-test snapshot's filter, run as a script by `mast_repotest.snapshot_cmd` (the
  plugin passes this core file's path; stdlib only, no package imports): `paths` drops them, their `*.beacon-bak*` and paths whose lstat the sandbox refuses;
- `rules <base>` takes the worker-rules block out of `CLAUDE.md` (and the file it links to) in the snapshot's index.
- The command names none of these files: beacon's guard refuses a Bash command that does

## `ccbridge/jobfind.py` / `ccbridge/jobstop.py`

- behind `jobs`: `resolve`, `shown` (the jobs on this person's lists: every command that lists or picks jobs uses it),
  `spawn_runner` (`jobs.spawn_runner`), `state(jid)` (`webruns.job_state`, from the row when config `store` is on), `changed(since)` for the news;
- `give_up` (store on: a start that broke while the server was away; the file `start.failed`, which ends `starter_alive`), `chain` (the jobs a resumed one goes on from);
- `jobstop.stop` (`jobs.stop`): the request in the job's record first, then the signals

## `ccbridge/jobbrake.py`

- config `store` on and its server away: Stop all and `pause on` end the running jobs all the same.
- `listed()` is `stopall_parts.live_jobs`: the store's answer, else `live()` (by `runner.pid`: a living process with that job's runner command line and the start time in `runner.lock`; a young folder
  without a runner too);
- `stop(job)`: the file `stop.requested`, SIGINT through the runner, SIGTERM, SIGKILL to the tree, the unit;
- the runner spools its end.
- `item(x)`: Restart all / Continue ask the row for the task then;
- `ended(x)`: `pause on` drops it from its list only when the store says it ended by itself.
- Nobody else may use it: an outage is "not known" (tests: `test_store_jobs_brake.py`)

## `ccbridge/jobkill.py`

- G1, a job's whole process tree: the runner sets `kill_tag` in meta and `CCBRIDGE_KILL_TAG` in the child env;
- `Watch` records the child's descendants (pid, start, pgid) every `WATCH_EVERY` s;
- `snapshot_tree` (before `jobs.stop`'s SIGINT);
- `find` = tagged + seen with the same start time + roots' descendants + process-group mates (`_group_mates`, never ccbridge's own);
- `sweep` freezes and kills them identity-checked through `proctree.kill_found` and `log`s each to `runner.log`;
- called at the runner's end and by `jobs.stop`.
- `alone` (around `runner.main`): `runner.lock` in the job's folder, held while its runner lives and never unlinked;
- a second runner of the job prints one line and returns 1 before it writes, signals or sweeps anything (`tests/test_box_login.py`).
- The tag counts from the ENVIRONMENT only (`proctree.ps_table` takes the `ps -E` text past the plain command line of the same process, pol-rev5 F6).
- `Watch.start` records the child's cwd and start (`Seen.dirs` / `.since`) and `sweep` adds `jobstray.strays` (pol-rev5 F4).
- Tests `tests/test_stop_orphans.py` (`test_stop_orphans_*`), ccbridge-mast's `tests/test_mast_rev5.py` (`_f4_*`, `_f6_*`)

## `ccbridge/jobstray.py`

- pol-rev5 F4, processes that shed the job (env cleared, own session, re-parented to pid 1 before a watch tick): `orphans(since)` (this uid, ppid 1, `lstart` >= since via `epoch`), `cwds`
  (`lsof -d cwd`), `strays(dirs, since, spare)` -> ({pid: start} to kill: cwd inside the job's dirs, never `-m ccbridge` helpers) / [(pid, start, command)] to list (outside system / app paths);
- `sweep` stores the list in meta `stray` and logs `LEFT pid ... (<attribution>)` (`jobkill._left_lines`);
- `alive` (same pid AND start);
- `leftovers(last, starts)` -> one entry `{pid, start, cmd, jobs}` per process (key pid + start) over the last 50 ended jobs (a running job is skipped, its meta read once);
- `environments()` (`ps -E` text past the plain line, same start; "" = hidden / empty) and `attribute(entries, envs, tags)` -> `attr` `("job", id|"?")` / `("none",)` / `("hidden",)` / `("unknown",)`
  (ps failed, gone or pid reused since the listing);
- `attr_text`, `entry_line`;
- acks: `acks()` reads `CCBRIDGE_HOME/stray_ack.json` (missing: none; unreadable / malformed: none + a problem text), `unacked`, `acknowledge(pids, every, force)` (fresh `ps -A` + attribution; `job` /
  `unknown` refused without `force`; under the flock `stray_ack.lock`, drops acks whose pid + start no longer runs, a corrupt file moved to `.corrupt`, `jobs.write_json`; writes nothing when nothing
  is acked), `summary()` = the board's one line (count not acked + `ccbridge stray list`; the board's own ps snapshot, no `ps -E`).
- Kill rules unchanged.
- Residual (needs root): a daemon that also leaves the job's dir is listed, not killed.
- Tests ccbridge-mast's `tests/test_mast_rev5.py` (`test_mast_rev5_f4_*`), `tests/test_stray_noise.py` (`test_stray_noise_list_*`, `_attr_*`, `_ack_*`)

## `ccbridge/jobunit.py`

- config `job_units` (default off): a job in `ccb-job-<job id>.service` of the user's systemd;
- see "Linux", "A job's own unit".
- `start` (`jobs.spawn_runner`; False = the old way), `fields` (the runner's meta `unit`, `unit_cgroup`), `pids` / `left_behind` (`jobkill.sweep`), `in_unit` (`jobstray.strays`), `finish` (the last
  step of `jobs.stop`), `doctor_rows`.
- Tests `tests/test_job_units.py`, on a private `systemd --user` (`tests/private_systemd.py`)
