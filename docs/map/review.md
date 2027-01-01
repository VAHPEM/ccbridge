# review

Reviews, beacon's ledger, what comes next after a task.

## `ccbridge/cli_ledger.py`

the orchestrator's ledger commands: `questions`, `answer`, `verify`, `problems`, `accept`, `reject`, `problem add` / `problem set-verify`, `pick`, `reopen`, `lead`

## `ccbridge/orch_problems.py`

the ledger review: `questions_text`, `problems_text` / `review_problem` (`MIN_REASON`), `add_problem` / `set_verify` (`ccbridge problem add|set-verify`: `check_verify_fails` first, `_check_where` =
the run's workdir + verify_timeout (`ledgerio.check_context`), `check_env` = the environment beacon's verify gets (task: worker + MCP env block; plan: helper), `_norm` = beacon's `_norm_title`,
set-verify refuses done / abandoned first; partial failure -> what exists + `_finish_hint`)

## `ccbridge/workercheck.py`

- a checklist line `check: worker`: `split` turns it into a note for the worker and an id in task.json `worker_checks`;
- the worker proposes with `ask(kind="need_info", node_id="P<n>", question="CHECK: <command>")`;
- `problem set-verify TASK P<n> QID --proposed --why WHY` takes that exact question's command through the normal gate (one that passes on the unchanged code is refused); an own CMD changes it.
  Refused: a problem that has a check, one not left to the worker, untrusted or lab work.
- Tests `tests/test_workercheck.py`

## `ccbridge/orch_review.py`

- the independent review loop (section "Review loop"): `review_new` (`review_spec` / `review_checklist`, `create_task(worktree_mode="yes", no_ab=True, plan=, extra={"review_of": ...})`),
  `review_apply` (`review_check.check`, the copy in the dossier's `reviews/<review id>/`, `run_demo` via `ledgerio.run_check`, `add_problem` with `verify_cmd`, `## Round N`, `continue_task`,
  `finish_task(commit=False)`);
- tests `tests/test_review_loop.py` (`test_rl_*`)

## `ccbridge/demo_room.py`

- where a demonstration runs and what it said: `on_copy` (the copy with every tracked file; refuses a tree that cannot be a candidate), `run_demo` (`defect` / `fixed` / `undecided`), the folder
  below `~/.ccbridge/demo/` (`held`, `Room`; `testenv.folders` removes a dead owner's);
- tests `tests/test_review_demo_room.py` (`test_dr_*`), `tests/test_review_undecided.py` (`test_ud_*`)

## `ccbridge/task_kinds.py`

- the kind of a task: `KINDS` (the one table), `asked` (`task new`, before anything exists: missing or unknown refused with the list; `measure` / `compare` need `--req`, `--no-req`
  (`orch_decisions.check_reason`) or a plan step decided `REQ-<n>` / `no-req`), `fields` (task.json `kind`, `no_req`; what ccbridge starts itself), `hint` (one line on words, never a
  refusal), `of` / `shown` ("" / None for an older task);
- tests `tests/test_task_kinds.py`, `tests/test_eureka_tasks.py`

## `ccbridge/small_path.py`

- `task new --small` (section "Short path"): `add_args` / `check_args`, `prepare` (dossier, model), `fallback` (the one second try), `over` / `own_rows` (its size limits, asked by `review_need`),
  `mark` / `show`;
- tests `tests/test_small_path.py`

## `ccbridge/review_need.py`

- the review threshold (section "Review loop"): `measure` / `meets` (numstat lines, risk globs, docs-only), `exempt`, `tree_of` / `now_tree` (cached in `review_need.json`), `pre_tree`, `check` /
  `warning` (the attention line), `skip`;
- tests `tests/test_review_need.py`, `tests/test_review_need_late.py`, `tests/test_review_base.py`

## `ccbridge/workflow_file.py`

- a repository's `WORKFLOW.md` (section "WORKFLOW.md"): `parse` / `front` (a small part of YAML, else `Refused`), `KEYS` (every key and its check),
  `of(repo)` -> `File` (the committed file of the first clone, kept by HEAD's commit), `get(repo, key)`;
- asked by `mergeq.queue_on` / `suite_command` (`suite`; `Boxed`: started in the box or not at all, `mergeq_patch._suite`), `orch_trigger.repo_on`,
  `review_need` (`by_eye`, `eye_note`, `rounds_note`), `model_table.pick`, `next_step._ask` (`rounds_over`, `rounds_ask` -> `askq_text.rounds_question`), `merge_rule` (rounds),
  `orch_board` (`board_items`);
- tests `tests/test_workflow_file.py`, `tests/test_workflow_refused.py`, `tests/test_workflow_reviews.py`, `tests/test_rounds_question.py`

## `ccbridge/review_delta.py`

- the task's own change when main was merged in (section "Review loop"): `own_base`, `ref_base` (`pre/BASE`), `files` (`git diff -U0` by file), `interdiff` / `rows` / `patch`;
- tests `tests/test_review_delta_main.py`

## `ccbridge/cli_review.py`

- `review new` / `review apply` (`cmd_review_new`, `cmd_review_apply`; `add_review_parsers`, called by `build_parser`);
- `task round` (`cmd_task_round`, `add_round`)

## `ccbridge/review_check.py`

- the findings contract's checker, standard library only, no ccbridge import: `check(review_dir)` -> (findings, errors);
- `listed(review_dir)` -> a taken review's findings, None when unreadable (`review_need.left_severe`, the review-cap question);
- run as a script by the review checklist's P3 (`python3 <path> review`), imported by `orch_review` (one rule set)

## `ccbridge/review_snap.py`

- `review new`'s pre-review snapshot (Eureka REQ-20), taken before the review task exists: `take(impl, rid, review_spec, droppings)` -> `<impl dossier>/reviews/<rid>/pre/` (`diff.patch` =
  `git diff <base_commit> -- .` of the implementer's workdir, `untracked/` = `git ls-files -o --exclude-standard` minus wiring (`WIRING`) and `finish_exclude` droppings, `spec.md`, `review-spec.md`,
  `TAKEN`);
- `drop` when no review task was created.
- Section "Automatic round".

## `ccbridge/orch_auto.py`

- REQ-16's automatic round (section "Automatic round"): `auto_round(cfg, window)` -> (tick lines, watch items), called by the Factory `tick`;
- `_review` (a settled review -> `orchestrator.review_apply`, claim `auto_review`), `continue_ready` / `_continue` (only `continue` left -> `orchestrator.continue_task`, claim `auto_continue` = the
  job id).

## `ccbridge/review_trees.py`

a finished review's worktree and branch go (`docs/ARCHITECTURE.md`, "Finished review worktrees"): `closed` (end of `finish_close` and `abandon_task`), `listing` (`cleanup --worktrees`),
`take` (one tree), `stays` (why one stays), `keep` / `unkept` (review/ in the dossier), `used_by`, `changed`, `own_commits`

## `ccbridge/review_steps.py`

steps without a check command, judged by the independent review (section "Automatic round", "Steps without a check command"): `steps` / `without` / `asked` (which), `ask` (the review's spec), `read`
(task.json `step_verdicts`), `settle` (only with `next_step=all`), `say` / `show`

## `ccbridge/next_step.py`

the next step by rule (section "Automatic round", "The next step by rule"): `run(cfg)` -> tick lines, `next_of` (the one step now), `by_hand` / `_rule_lock` (flocks), `items` / `say` (board),
`low_left`

## `ccbridge/next_merge.py`

into the merge queue by rule (section "Automatic round", "Into the queue by rule"): `turn` (one task in a round), `main` / `work` (the detached process: checks, then the queue), `said` / `say` /
`signals` / `show` (what comes next, or why it waits), `by_hand` (the decisions that are no rule's)

## `ccbridge/next_back.py`

back to the worker by rule (section "Automatic round", "Back to the worker by rule"): `turn` (one task in a round), `work` (in the process of `next_merge`: whose red is it), `stuck` (no rule queues it
again meanwhile), `need` / `unreviewed` (the fix wants a new review), `said` (board)

## `ccbridge/next_shadow.py`

`next_step` = `shadow`: `add` (a case), `edited` / `before_queue` (what its orchestrator did), `report` (`merge shadow`)

## `ccbridge/merge_marks.py`

task.json `hold_merge` (`hold`) and `allow_passing` (`adding` / `setting`, around the writes of `problem add` / `set-verify`)

## `ccbridge/cli_next.py`

`task new --review-focus / --review-focus-file / --hold-merge`, `hand` (rules held off a task while a command by hand runs)

## `ccbridge/orch_trigger.py`

- the logged `continue` (REQ-16 C1): `capture(t)` before the start -> `Logger.log(job, lines)` after it writes `## <time> · continue <id>` + one `key=value; ...` line;
- `trigger(t, since)` (the last `TRIGGERS` op since the job end), `last_decision`, `pane()` (pane number / dir from the PTY-host ancestry), `auto_mode()` (a thread-local: continues inside are
  `mode=auto`), `repo_on(cfg, t)` (config `auto_round`).

## `ccbridge/orch_vlint.py`

`task new`'s verify lint (REQ-16 C3): `parse` (beacon's checklist numbering, `orch_decisions._ITEM` / `_INNER`), `allowed` (`--allow-passing P<n>[,P<n>]`, an id without a verify refused), `timeout_of`
(`--set verify_timeout=`, `beacon_defaults`, beacon's 100 s), `lint` (scratch detached worktree at `--base` / HEAD with `worktree_links` / `--link`, or the checkout for `--worktree no` / no git; each
verify through `ledgerio.run_check`; a pass not allowed -> `OrchestratorError`, nothing created).

## `ccbridge/ledgerio.py`

- the orchestrator's channel into beacon's ledger: a helper run by beacon's python, every write as actor `orchestrator`, `state` (incl. `proposed`, `last_change_ts`: the events.ts of the problems'
  highest `updated_seq`), `accept_problem` (beacon's `Ledger.accept_problem`), `add_problem` (one call: `propose_problem` + `accept_problem` when it comes back proposed + `set_verify_cmd`; a step that
  fails after the problem exists is returned as `failed_step` / `error`, never lost), `set_verify` (`set_verify_cmd`), `run_check` (a verify pre-check: `sh -c` in a cwd with a given env, own session,
  `_kill_group` on timeout, which returns the output so far), `check_context` (the `config` op also returns `Ledger.workdir()`), `helper_env` (the helper's env: ours minus a Terminal pane's
  `PANE_VARS`, `termlaunch.SESSION_MARKERS` and `API_KEYS`, + PYTHONPATH = beacon_home; `run_check` strips them too), `config` (effective + what the run set itself) / `set_config` (beacon's coercion
  and validation);
- every op but `state` / `config` / `set_config` rewrites the run's `graph.json` (beacon's `write_board`, which the run board reads; a failure never blocks the write);
- the helper runs in its own session with a fresh kill tag in its environment (`_popen_tagged`: `CCBRIDGE_KILL_TAG`, appended to an inherited one) and a timeout or any exception kills it through
  `_kill_group` → `ccbridge/proctree.py` `kill_tree` (`_ps_table` = `proctree.ps_table`, the tests' seam): members = the helper's descendants by ppid, also in a session / process group of their own
  (beacon's verify child runs with `start_new_session`), plus this user's processes whose environment carries the tag (`ps -A -E -ww -o pid=,ppid=,pgid=,lstart=,command=`; re-parented ones) and their
  descendants;
- frozen by SIGSTOP in rounds of fresh snapshots, then one snapshot after every stop decides: identity = pid + `lstart`, a changed / unknown one is resumed (SIGCONT) and never killed;
- then SIGKILL to the groups members lead, each member and the helper's group;
- a helper already reaped (`returncode` set) is never signalled;
- without ps the helper's group only) and reaps it;
- `run_check` the same;
- `op_timeout`: `propose` (runs the verify command) gets the run's `verify_timeout` + `VERIFY_MARGIN`, every other op `SHORT_TIMEOUT`;
- `timeout_message` (op, limit;
- for every propose timeout: verify may still have been running, probably `pending_verification`, `ccbridge verify` / `ccbridge config TASK verify_timeout=`);
- `ensure_server` re-exported from `boardserver` (callers and tests use `ledgerio.X`)

## `ccbridge/ab_experiment.py` / `cli_ab.py`

- the A/B experiment on new tasks (`docs/ab-experiment.md`; config `ab_experiment`, OFF by default, checked by `config.check_ab`, merged key by key by `config._merge`): `eligible` (called by
  `create_task` with the caller's own `model` / `sets`, before defaults), `assign` -> `draw` (permuted blocks, `<home>/ab/<name>.json` under `<name>.lock`, innermost lock) after every refusal, right
  before `tasks.new_task` writes task.json `ab` (contract with agent-usage-coach), `line` (`task new` / `task show`), `counts` ([assigned, finished, never ran]: a final task without a session file in
  its run never ran, as the analyzer has it) / `ab status|on|off` (`on` / `off`: `refuse_inside_worker`, `config.save(defaults=False)` writes only the switch);
- tests `tests/test_ab_experiment.py`

## `ccbridge/ab_report.py`

- `ccbridge ab report`: `collect` / `row` / `lines`, per arm: rounds, findings above low, hours to the merge, USD
- tests `tests/test_model_routing_ab.py`
