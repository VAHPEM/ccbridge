# eureka

Eureka, goals, requests (REQ), ideas and their background runs.

## `ccbridge/eureka_store.py`

- `root()` (0700, refuses the suite's real homes), `goal_dir` / `req_dir` / `idea_dir`, `next_id(kind)` (ids.json under ids.lock, never below an existing dir's number), `resolve_goal/req/idea`,
  `write_file` (temp + `os.replace`, makes a missing parent 0700), `_append` (O_APPEND under the file's flock), `read_only` (0444), `create_*` / `update_*` (RMW under `<kind>.lock`), `reqs_lock` +
  `find_by_key` (canceled ignored) + `create_req`, `transition` (`TRANSITIONS`, history {at, from, to, actor, why}), `check_rule` / `rule_defaults` (method stats|judgment, max_runs_per_arm, looks,
  hypotheses).
- Lock order: reqs.lock -> ids.lock -> req.lock.
- Texts by name: `text`, `put_text`, `add_text`, `lock_text`, `observe`, `where` (how a message names one), `shown_text` (`goal show` / `req show --file NAME`).
- Config `store` on: the same functions through `store_eureka`.
- Tests: `test_eureka_store.py`

## `ccbridge/eureka_rule.py`

- the schema of a REQ's decision rule, pure: `check_rule`, `rule_defaults`, `METHODS`, `RULE_KEYS`;
- `eureka_store` re-exports them.
- Tests: `test_eureka_store.py`

## `ccbridge/eureka_owner.py`

- G-13 REQ owner: `owner_of(r)` (null = shared, also for REQs older than the field), `owner_for_new(claimed)` (the caller's `orch_ident` identity, `<repo>/p<N>` or `app:<name>`, else null; `--owner` /
  `--as` under a pane refused), `normalise` (bare name -> `app:<name>`), `of_owner` (7 / `e:<owner>`, until W1-T2's `eureka_ids`), `mine`.
- Written once by `req new` under `reqs_lock`;
- `transition` refuses `owner`;
- no Factory privilege.
- Tests: `test_eureka_owner.py`

## `ccbridge/eureka_names.py`

- THE Eureka pane name (Ve, 11 Dec 2026): `name(repo, owner)` = "Eureka P21: REQ-<n>: <title>" (working / input_required, the REQ's plan in front: `req_plan`), "...
- (asleep)" (none in hand, one sleeps), "Eureka P18: ✓ REQ-<n>: <title>" (the last REQ it took that ended);
- a REQ with no plan or goal keeps "Eureka <owner> · REQ-<n>: <title>";
- never had one: "Eureka <owner>";
- owner: the pane's open plans (`names.open_plans`: "P17", "P3 + P4") else "pane N", an app chat's name, the repo's name (shared).
- `req_label`: `req_titles.req_label`.
- REQs re-read only when a req.json's stat changed.
- Used by `termpoll` (pane API, repo-list waiting marker), `logwho.orch_display`, `stopall_parts.public` (`display`), `webterm_eurekas` (`name`, `current_label`).
- Tests: `test_eureka_pane_names.py`, `test_web_eureka_names.py`

## `ccbridge/req_fast.py`

- `req new --fast` (req.json `fast`): the normal REQ path with steps taken away. `budget` (config `eureka_fast_*`, also the limit),
  `open_normal` (the open normal REQ of the same question is returned instead), `no_rule` (`req rule` refused), `check_result` (the lines
  `Measured`, `On`, `Runs`, `Unknown`; `Next request` when `inconclusive`).
- Tests: `tests/test_eureka_cli.py`, `tests/test_eureka_tasks.py`

## `ccbridge/req_titles.py`

- short REQ titles (<= 60 characters): `derive_title(question)` (first sentence / clause, cut at a word boundary, no model), `req_title(req)` (stored `title`, else derived), `req_label(req)`
  (`REQ-<n>: <title>`);
- `check_title`, `new_title` (`req new --title`; a follow-up is named "Follow-up of REQ-<n>: ..."), `backfill` (`names backfill`), `find_req` (`rename REQ-<n>`).
- Reading never writes.
- Tests: `test_req_titles.py`

## `ccbridge/req_plan.py`

- the plan of a REQ (Ve, 17 Dec 2026: "P21: REQ-57: <title>"): `Plans(reqs).name(req)` / `label(req)`;
- first hit: req.json `plan` (`req new --plan`, a follow-up inherits it), the plan whose decisions.json marks the REQ (earliest `at`), `from_task`'s plan, the follow-up chain (back, then forward;
  cycles guarded), the goal id;
- decisions.json re-read only when its stat changed.
- `for_new` / `hint` serve `req new`.
- Used by `eureka_names`, `webterm_eurekas` (`current_label`, req row `plan`), `webeureka` (`plan` per REQ), `cli_reqs` (list / show).
- Tests: `tests/test_req_plan.py`

## `ccbridge/req_live.py`

- what a sleeping REQ's worker does while its Eureka sleeps (Ve, 17 Dec 2026): `scan(reqs)` (one task listing, at most one `ps`), `mark` / `owner_mark`: working (a `--req` task or `req bg` run runs) >
  queued > waiting (awake, or could not look) > asleep;
- the Eureka tab row's `mark` / `running`, eureka.json `sleep.live`, the pane name's `(asleep)` only for asleep

## `ccbridge/orch_goals.py`

- `BRIEF_SECTIONS` (+ Exit), `COVERAGE`, `brief_problems(text, exit=None)` (pure), `brief_exit`, `testable(line)` (SHALL AND a number, a standalone comparison, a word comparison or a named check /
  test), `_sections` (a section runs to the next heading of its level or higher: sub-headings' text belongs to it), `goal_new` (supersedes a goal of the same repo only), `goal_note`, `goal_brief`,
  `goal_lock(goal_id, approved_by, words, exit)` (0444 brief + clarifications after the state is written), `goal_show`, `goal_list`.
- Tests: `test_eureka_store.py`, `test_eureka_cli.py`

## `ccbridge/orch_reqs.py`

- `req_new` (validation, base = HEAD default, `req_key` idempotency, `existing REQ-<n>`, discovery needs a goal locked with exit research, `orch_reqchain.follow_up` + `approve` under reqs.lock:
  terminal + inconclusive, the chain limit, a budget above default needs Ve's approval), `req_take/ask/reply/fail/reject/cancel`, `req_rule` (once, 0444; experiment or discovery), `req_analyze` (seam
  `_analyze`), `req_result` (a stats rule of either kind: analysis against the locked rule's sha, verdict == suggested or `--override --why`, inconclusive accepted while it says `continue`; a
  discovery without a rule completes with its spec; judgment: `--evidence` -> evidence/judgment.md), `req_ack` (once), `req_observe`, `eureka_open/close` (seam `_open_pane`).
- Tests: `test_eureka_cli.py`

## `ccbridge/orch_reqchain.py`

REQ chains (root + every REQ reachable through `follow_up_of`, canceled ones not counted): `follow_up` / `approve` (up to config `eureka_followups_max`, default 3, follow-ups per chain without Ve's
words; siblings count inside it; the refusal names chain, count, limit), `next_arms` (result.json's optional list, checked by `req_result`, stored on req.json), `no_follow_up_reason`
(`req ack --none --no-follow-up WHY`), `followup_line` / `lines` (the warning: inconclusive, next arms, follow-ups left, no follow-up, no reason; in `orch_reqtasks.eureka_items`' REQ item and
`orch_decisions.step_warnings`)

## `ccbridge/orch_ideas.py`

- `idea_park` (repo, from_task resolved), `idea_promote` (same repo's REQ), `idea_drop` (why >= MIN_REASON), `idea_show`, `idea_list`;
- parked -> promoted|dropped.
- Tests: `test_eureka_cli.py`

## `ccbridge/eureka_role.py`

- `active()` (CLAUDECODE or a kill tag: the Factory side applies), `_pane_role(dir)` (repo from role.json / state.json / spec.json; eureka iff the dir name == `pane_path(repo_key(repo), EUREKA_PANE)`,
  role.json missing or not; another pane's dir -> factory; else unknown), `eureka_alive()` (glob of pane states, no snapshot), `caller_role` (`orch_base.pane_host_ancestor` -> the pane dir ->
  `_pane_role`);
- the Eureka side is checked whatever the env while an Eureka (or unknown) pane host is alive (F01), `command(args)` (top-level dest `command`: `problem set-verify` owns `cmd`), `gate` (Factory
  refused Eureka's REQ steps and a `--req` task's commit finish; Eureka: reads, its repo's REQs, `--req` tasks, else refused), `require`.
- Tests: `test_eureka_roles.py`

## `ccbridge/cli_parser_eureka.py`

`add_eureka_parsers(sub)` (goal, req, eureka, idea), `add_task_req_args(p)` (parsed only this wave).

## `ccbridge/orch_reqtasks.py`

- `on_create(cfg, req, after, base, sets, worktree_mode, repo)` (refusals before the task exists: `--req` needs an open REQ of the same repo, a locked rule for an experiment, budget left;
  `--req`/`--base` refuse `--worktree no`; `--base` resolved to a commit -> `base_req_commit`; `--req`/`--base` force a worktree; `--after` on a REQ the Factory has not acked -> `waiting`),
  `link_task` (req.json `tasks` / `blocks`; the first `--req` task takes a submitted REQ; req.lock after create_task's task.lock writes), `start_refusal(d)` (under the start lock from
  `orch_tasks._new_task_job`, also first in `continue_task`; reads req.json, writes only `mark_lost`'s cut marks), `finish_refusal` (a `--req` task commits never), `SETTLED_EXTRA = ("inconclusive",)`
  (finish_task), `release_waiting` (waiting_req -> queued once the REQ is terminal AND the Factory has acked it, conditional under task.lock: an abandoned task is left alone), `usage` (sum of
  `tasks.run_usage` over the `--req` tasks, counted like beacon's budget and the board's `webeureka._run_usage`: session files minus those that ended on a usage / rate limit and the cut sessions
  (section "Pause"); usd per session id its largest `total_cost_usd`, at least the largest job `cost_usd`), `remaining`, `exhausted`, `req_sets` (experiment_mode=true, budget_sessions / budget_usd =
  min(given, remaining), budget_tokens=0; the user's given values kept as task.json `req_given`), `start_caps` / `apply_caps` (at every job start of a `--req` task, under the start lock before the
  meta: caps = min(given, the run's own use + the REQ's remaining less what other running arms still hold via their `req_caps`), written into `beacon init`'s sets or, once the run exists, the ledger
  config via `set_config` (logged in decisions.md); nothing left -> refused), `caller` (`eureka_role.caller_role` when an Eureka host lives), `req_task_filter(repo)` (the Eureka pane's `only=`),
  `reap_panes` (lazy `eureka_pane.reap`, Factory tick only; error -> one line), `pane_alive`, `nopane_reqs` (open REQ, no pane for `NOPANE_AFTER` = 300 s since its last change),
  `eureka_items(cfg, role, repo)` (items with `lines` per signal: Factory req:input:<k>, req:done:<state>:<verdict> until acked (`_done_line`: verdict, default, waiting tasks, next step by verdict, <=
  240 chars), req:budget, req:nopane, goal:locked (`GOAL_FRESH` = 1 day; research goals until their first REQ, build goals "plan directly"); Eureka req:new, req:reply:<k>, req:budget; nothing read or
  created while `~/.ccbridge/eureka` is absent).
- Tests: `test_eureka_tasks.py`, `test_eureka_watch.py`, `test_eureka_flows.py`

## `ccbridge/orch_reqitems.py`

- Watch / board items of REQs and goals, split from `orch_reqtasks.py` (re-exported there): `_age`, `_q`, `pane_alive`, `nopane_reqs` (5 min also since the round closed a released pane), `_next_step`,
  `_done_line`, `_waiting`, `eureka_items`, `_goal_items`;
- calls `pane_alive` / `exhausted` / `_budget_text` through `orch_reqtasks` at call time (`_rt()`), so a patch of `orch_reqtasks.X` still reaches it.

## `ccbridge/orch_reqclose.py`

- a canceled REQ's own open `--req` tasks (`task.json` `req`, status not in `tasks.FINAL`) abandoned: `abandon_req_tasks(cfg, rid, why)` (`req cancel`, after the REQ's transition: each through
  `orchestrator.abandon_task` with `<rid> canceled: <why>`, which stops a running job and keeps the worktree; a task that raises -> a `NOT abandoned` line, the others go on, the cancel stands, exit
  0), `abandon_canceled(cfg)` (Factory `tick` / `watch`, after `release_waiting`: open `--req` tasks whose REQ is `canceled` -> abandoned with the REQ's recorded cancel reason; idempotent; an
  unreadable REQ (`req_gone`) and every other state skipped; `--after` tasks are `release_waiting`'s).
- Each task is first claimed once under its `task.lock` (`task.json` `reqclose_claim` = {pid, ts}, set only when not final and no live claim), never holding the flock across `abandon_task`;
- a concurrent cancel / tick round skips a claimed task, a failed abandon releases the claim for the next tick, a claim whose pid is dead or older than `CLAIM_MAX_AGE` (600 s, above the ~40 s
  worst-case stop) is ignored.
- Tests: `test_eureka_cancel.py`

## `ccbridge/cli_goals.py` / `cli_reqs.py` / `cli_ideas.py`

- `cmd_goal_*`, `cmd_req_*` / `cmd_eureka_*`, `cmd_idea_*`: argparse results to `orchestrator.X`, one line per answer;
- writing handlers call `refuse_inside_worker` first.
- Tests: `test_eureka_cli.py`

## `ccbridge/orch_reqbg.py` / `reqbg_proc.py` / `reqbg_bwrap.py` / `reqbg_stopall.py` / `cli_reqbg.py`

- REQ background runs (section "REQ background runs"): `orch_reqbg` the record (`bg.json`), gates, `start` / `control` / `listing`, history / log / watch lines (`lines`, `req:bg:<run>:<seq>` via
  `orch_reqitems`);
- `reqbg_proc` the detached spawn, the wrapper (`python -m ccbridge.reqbg_proc`) that records the exit, `look`, `stop_tree`;
- `reqbg_bwrap` the Linux sandbox (bubblewrap);
- `reqbg_stopall` Stop all / Restart all's `bg` kind (runs by record, never as anonymous `proc` items);
- `cli_reqbg` `cmd_req_bg_*`.
- Tests: `tests/test_req_bg.py`, `tests/test_reqbg_bwrap.py` (Linux)

## `ccbridge/eureka_analyze.py`

- Pure analysis (no file I/O, no clock): `parse_runs(text)` (ValueError "runs line N: ..."), `analyze(rule, runs)` -> the analysis.json dict (`rule_sha256` / `runs_sha256` = sha256 of canonical JSON,
  `canonical_sha256`; a caller hashing file bytes overwrites them), `bootstrap_ci(diffs, confidence, seed, n_boot=2000)` (percentile, `random.Random(seed)`), `suggest(primary, guardrails, n_ok, rule)`
  (one arm's verdict).
- Paired per-task means over shared tasks, sign-normalised by `direction`;
- `"<n>%"` min_effect / max_regression relative to the baseline arm's mean;
- guardrail with no paired data -> never adopt;
- runs of arms outside `rule.arms` ignored (named in `reasons`);
- duplicate (arm, task, run) -> ValueError;
- A/A (identical per-task primary values, or `rule.arms` casefold-equal) -> `aa: true`, never adopt.
- Sequential looks: `max_runs_per_arm` (default min_runs_per_arm) and `looks` (default `[max]`) validated;
- a rule with neither key has one final look at all data (no cut);
- else analysed at the largest look <= the smallest per-arm run count (lines), each arm cut to the same (task, run) cells (tasks every arm ran first, then run index; never line order), extras named in
  `reasons`;
- before the first look no per-arm verdict is reported;
- relative amounts against |baseline mean|, a zero baseline mean -> undefined (`min_effect` / guardrail `limit` null), never adopt;
- overflowing values -> ValueError (strict JSON out);
- `parse_runs` splits on `\n` / `\r\n` only;
- `look: {index (1-based, 0 = before the first look -> inconclusive), runs_per_arm, final}`;
- undecided at a non-final look -> `continue`;
- `method` other than "stats" -> ValueError.
- Extra per-arm keys in `primary.vs`: `min_effect` (absolute), `aa`.
- Tests: `tests/test_eureka_analyze.py` (A/A tests named `*aa*`, AST import guard `*stdlib*`, looks `*analysis_looks*`).

## `ccbridge/eureka_guard.py`

- Worker wiring never in the Eureka pane's checkout (re-exported by `eureka_pane`).
- `guard_lock()` (<home>/eureka_guard.lock) around `create_task`'s `decide_worktree` + `tasks.new_task`, around `ensure_open`'s `wait_reason` + open, and over a bare `ccbridge beacon` job's wiring
  (`refuse_wiring`, `cli_jobs.cmd_beacon`).
- Checkouts compared by identity ((st_dev, st_ino)) of their git toplevel (`checkout_of` / `checkout_id`): `pane_listed(top)` = pane 7 listed under `top`, any `open_panes()` role.json repo, or a
  registered / open-REQ / waiting path of the same checkout;
- `wiring_blocker` = newest open `worktree: False` task of the checkout;
- `leftover_wiring` = `orch_finish.is_wired` files with no such task.
- Waiting marker <home>/eureka/pane_wait/<hash>.json {repo, task ("" = leftover), since};
- the scheduler's round (`eureka_sched`) opens once neither holds (`retry_waiting`: direct callers);
- it and `wiring_items` (the Factory's `req:wiring`) drop a marker whose repo is gone or has no open REQ.
- Never edits wiring.
- Tests: `tests/test_eureka_pane.py` (`PaneGuardRound2`), `test_eureka_tasks.py`, `test_eureka_watch.py`.

## `ccbridge/eureka_ids.py`

- Pane ids (G-13 "Sessions"): an int 0-7 as before or `e:<owner>` (owner `<repo-name>/p<1-6>` or `app:<name>`), the Eureka of one owner;
- several per repo.
- `norm` validates a pid before any path use (ints keep their dir names), `kind` ("eureka": 7 and every `e:`), `of_owner` (None -> `SHARED` = 7) / `owner_of_pid`, `closable` (the ids `termsess.forget`
  takes), `slug` (the owner's notes file `scratch/eureka/<name>/<slug>.md`, injective: readable part + 12 hex of its sha256), `label` (`CCBRIDGE_TERM_PANE` `<name>:eureka[:<owner>]`, a label only),
  `session_split` (sessions.json `<path>#<pid>`).
- role.json {"role", "repo", "owner" (absent = shared)} is trusted only in the dir named by its repo key and owner: `live(key, rp)`, `open_pids()` (listed: state.json), `pids_of(key)` (0-7 + each `e:`
  pid named by a role.json, started.json or sessions.json key whose dir (key, pid) exists, also stopped: rename / delete; a pane deleting its role.json still moves).
- No owner holds "#" (the sessions.json key separator).
- `eureka_pane` / `webterm_eureka` (`"owner"`) / `eureka_guard` (marker per pid) / `termrestart` take a pid;
- pane 7 is unchanged.
- An `e:` pane opens / restarts only once `gate_ready()` (wave 2 sets `eureka_role.KNOWS_OWNERS`; until then it would count as Factory), else 409;
- close always.
- Tests: `tests/test_eureka_ids.py`, `*owner*` in `tests/test_eureka_pane.py`.

## `ccbridge/eureka_sched.py`

- Which Eurekas run (G-13 "Scheduler and memory guard").
- `round(cfg, repo=None, now=None, owner=...)` (tick via `eureka_pane.reap`; `req new` via `orch_reqs._open_pane`, outside `reqs_lock`) under `lock()` (<home>/eureka/sched.lock; order sched ->
  `guard_lock` -> pane lock): per repo the owners with open REQs, FIFO by their oldest open REQ (ties by REQ number);
- a released Eureka (its REQ ended, `eureka_release`) closes once idle and its owner's next open REQ opens a fresh one in the same round;
- another live Eureka whose owner has none closes at once when another owner waits for a slot, else after `IDLE_CLOSE`;
- opens wait on `limit (N/M Eurekas of <repo>)` (`max_of`: config `eureka_max` 1..6, else 6), `memory (<why>)` (`bootinfo.memory_ok` not True, read before each open) or wiring (`ensure_open`);
- at most `OPEN_PER_ROUND` = 2 opens a round;
- running Eurekas never close for memory.
- A listed Eureka whose host is gone while its state.json still says `running` (`termsess.host_alive` False: a reboot or crash; None, `ps` could not look, counts as running; a recorded end, `exited` /
  `stopped`, counts as live and is never retried, so a Claude that exits at once does not loop) takes no slot and is reopened through the same checks, after this boot's pane restore
  (`termrestore.status()` held, hold window or waiting -> `pane restore (<why>)`);
- a first open and `eureka open` do not wait for restore.
- Wiring: the first owner past those checks gets the repo's one marker (`ensure_open`), nobody opens;
- once the wiring is gone the marked Eurekas open through the same checks (the round, not `retry_waiting`, decides; a marker whose owner has no open REQ is dropped).
- One `logs.write` line per (repo, owner) reason kind change (`memory`, `memory: could not look`, the limit text; <home>/eureka/sched.json), not per tick.
- Owners count only once `eureka_ids.gate_ready()`;
- until then every REQ is the shared Eureka's.
- `why(cfg, repo, owner)` read-only (watch's `req:eureka_wait`, the Eureka tab).
- Tests: `tests/test_eureka_sched.py`.
- Factory item `req_eureka_wait` (`orch_reqitems.py`): the owner waits on `limit` or `memory`;
- `req_nopane` only without a wait reason.

## `ccbridge/eureka_docs.py`

- Eureka's single documents, as files or (config `store` on) rows of `kv`: `note_waits`, `ended` / `save_ended`, `closes` / `note_close` / `closed_at`, the markers of waiting panes (`mark`, `clear`,
  `waiting`), a pane's own billing.
- Entries begin with a person, repositories stand by id;
- nothing is written when nothing changed

## `ccbridge/eureka_release.py`

- One REQ, one conversation: a pane is **released** when the REQ it worked ends.
- `released(rp, pid)` -> {"req", "why", "at"} or None, derived from req.json `history` and `sleep` (a REQ that fell asleep, `eureka_sleep`; a taken REQ of the owner, or one Eureka ended itself, whose
  end is later than `opened(d)`: opened.json of the pane's dir, written by `eureka_pane.server_open` only, so a `--resume` / handoff restart keeps it and a fresh start clears it; missing: role.json's
  mtime);
- None while the owner has a REQ in `working` / `input_required`.
- `ready` (idle by `termrestart.idle`, host gone, or `IDLE_CLOSE` since the release), `keep` (the recheck in the CLI and in `server_close` under the pane's lock, with the rules rounds' lock held),
  `refuse` (`eureka_role._own_req`: a released pane starts no submitted REQ), `note_close` / `closed_at` (<home>/eureka/sched_closed.json, written by the round before each attempt while the host
  lives, else only at the first per release, and once closed) and `handing_over` (no false `req:nopane` / `req:untaken`; ends `IDLE_CLOSE` + 5 min after the release, so a close that keeps failing
  raises them).
- Tests: `tests/test_eureka_close_done.py`.

## `ccbridge/eureka_sleep.py`

- A REQ that only waits gives its Eureka pane back (EUREKA.md "Sleep and wake").
- req.json `sleep` (record; `eureka_store.put_handoff` writes `handoffs/<n>.md`): `raw` / `waits` (put to sleep, no pane opened since) / `asleep` / `woke` (when, what; also by time alone: `until`,
  else `NET` = 24 h) / `wants` (an open REQ that needs a pane) / `text` (the "asleep since .., wakes on .." of `req list`, `req show`, the Eureka tab), all pure reads;
- an unreadable record = awake.
- `req_sleep` (the command), `asking` (`req ask --handoff-file`, with the items there then), `wake` (`req reply`), `settle` (each `eureka_sched.round`, under sched.lock: new keys of `present` = the
  builders of Eureka's own watch, so no second list of events; plus a run `orch_reqbg.listing` calls gone, minus `usage:` waits), `resume` (`eureka_pane.server_open`: the REQ a fresh pane is for, in
  opened.json `req`), `first_message` (`eureka_launch.initial_prompt`), `refuse` (`eureka_role._own_req`: another pane's sleeping REQ).
- Readers: `eureka_release.released` ("asleep", "awake again"), `eureka_sched._want` / `_when`, `orch_reqitems`, `orch_board._eurekas`, `cli_watch`, `webterm_eurekas`.
- Tests: `tests/test_eureka_sleep.py`.

## `ccbridge/eureka_pane.py`

- CLI side `ensure_open(cfg, repo)` -> `termrepos.register(real)`, `boardserver.ensure_server(cfg)`, `_prove` (own board: `boardsock.state`), `termauth.new_login(ttl=LOGIN_TTL)` (drops no other
  record, so it never evicts the window's login), `POST /api/term/eureka` with it over the socket (`_http`: `boardsock.request`, 60 s, sent once), then `termauth.revoke(value)` in a `finally`.
- `close` = same with op close ("not open" when pane 7 is not listed).
- `reap(cfg, now=)` closes released panes once idle (`eureka_release`) and panes whose repo has no open REQ (submitted / working / input_required) and whose newest REQ `updated` (or the pane's
  launch = role.json mtime, when later) is older than `IDLE_CLOSE` = 600 s.
- REQs read only from `~/.ccbridge/eureka/reqs/*/req.json` (malformed skipped).
- Board side: `server_open(key, rp)` = `termsess.start(key, rp, 7, fresh=True)` ("already running" when it ran, else opened.json = the new conversation's start), `server_restart(key, rp)` = the page's
  Restart: stop + start with `--resume` of a listed pane under guard lock, rules-round lock, pane lock;
- a refusal changes nothing, `server_close(key)` = `termsess.forget`.
- Seams tests patch: `boardserver.ensure_server`, `config.home`.
- Tests: `tests/test_eureka_pane.py`.

## `ccbridge/eureka_launch.py`

- `command`, `build_prompt`, `initial_prompt`, `settings`, the rules = the `eureka` pack (`rulepack.FALLBACK` without one; the prompt and the initial prompt say so), notes file
  `~/.ccbridge/scratch/eureka/<name>/notes.md`.
- `--disallowedTools AskUserQuestion` (`termlaunch.NO_TOOLS`, every start and restart): Eureka asks only its orchestrator, with `req ask`.
- No `--model`, `--chrome`;
- `--resume` only on a restart.
- Tests `tests/test_eureka_pane.py`, `tests/test_eureka_asks_orch.py`

## `ccbridge/webterm_eureka.py`

- `post(h, doc)`: op (open / close / restart) / repo checked (400), key from the repo list (404), `PaneError` (a refused restart) -> 409, TermError / OSError -> 500.
- `webterm.pane_post` answers 403 for pane 7 (start / stop / close / prefs);
- the WebSocket may attach to 7.

## `ccbridge/webterm_eurekas.py`

- G-13 Eureka tab, server half: `GET /api/term/eurekas[?repo=K]` (auth as `/api/term/panes`; routed by `webterm.route`) -> {repo, max, memory {ok, why} (`bootinfo.memory_ok`), eurekas [{repo, pid,
  owner, label, state running / exited / stopped / waiting, waiting (reason), launched, turn, reqs (open, oldest first, question 60 chars), current}], v (hash of the rows)}.
- Rows: every live pid (`eureka_ids.live`) + every owner with open REQs and no live pid (waiting; reason `eureka_sched.why(cfg, repo, owner)`, null until that module exists);
- no `repo`: every Terminal repo + repos with a live Eureka or open REQs.
- Strictly read-only (no open / close, no dir: REQs read from `<home>/eureka/reqs` directly).
- `ws_pane`: the WebSocket takes `pane_of` (0..7) or an `e:<owner>` listed by `live(key, rp)`;
- `pane_of` (Terminal POSTs) stays digits-only.
- Tests: `tests/test_web_eureka_tab.py`.

## `ccbridge/webeureka.py`

- `GET /api/eureka.json`'s data (`eureka_doc(root)` -> `{generated, goals, reqs, ideas}`, fields in `docs/design/EUREKA.md` Board plan), newest id first.
- A goal also has `exit` (`research` / `build` / null);
- `ideas` (from `eureka/ideas/I-<n>/idea.json`, written elsewhere) are `{id, repo, project, text (cut 200), state parked/promoted/dropped, created, from_task, req}`.
- Plain reads of `~/.ccbridge/eureka/{goals,reqs,ideas}/*/*.json` and `tasks/*/task.json` (`webread`, cached per (mtime_ns, size));
- no subprocess;
- a malformed, half-written or misnamed file (its `id` is not its folder's name) is skipped;
- non-finite numbers and lone surrogates never reach the answer.
- `needs_ack` = terminal state and no `ack`;
- `waiting_tasks` = `after_req` the REQ and status `waiting_req`;
- usage over the `req` tasks, counted like beacon's budget: sessions = their runs' session files except those whose result is a usage / rate-limit error and the cut sessions (section "Pause");
- usd per run = its finished sessions' `total_cost_usd`, the largest per session id (a resume reports the running total), or its largest single job's `result.json` `cost_usd` when that is more (the
  jobs' sum only when no session file has a cost);
- session files are read on as they grow.
- Tests `tests/test_webeureka.py`
