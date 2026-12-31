# merge

git and the merge queue.

## `ccbridge/worktree.py`

git: worktree create, `link` (symlinks of untracked essentials), commit as Ve, `can_merge` / merge into the base branch, remove, `own_commits` / `remove_clean` (`--no-commit`), `untracked_backups`
(untracked + ignored `*.beacon-bak*`), `untracked_droppings` (`finish_exclude` patterns present untracked: a file git does not track, a `dir/` with untracked files and no tracked one; root-relative,
`..` / absolute ignored), `changed_paths` (`git status -z --untracked-files=all`, both sides of a rename)

## `ccbridge/mergeq.py`

- the merge queue's state (section "Merge queue"): `<CCBRIDGE_HOME>/mergeq/<repo name>/state.json` (`read` / `update`: read-modify-write under `state.json.lock`, `write_json`), `folder_of(repo)` (its
  folder, one for all clones: `repoid.queue_folder`), `queue_on(cfg, repo)` / `suite_command` (config `merge_queue` / `merge_suite`, by repo name or id: `repoid.setting`), `add_result` (newest last,
  `RESULTS_KEEP`; every kept result capped by `_capped`: at most `FAILING_KEEP` (50) failing ids plus `failing_total`, detail at most `DETAIL_MAX` characters), `prune_runs` (a batch's start: deletes
  `runs/b<N>-*.out` of batches neither running nor named by a kept result's `out` / detail, except the `RUNS_KEEP` newest), `events.log`;
- the runner: `runner_free` / `hold_runner_lock` (`runner.lock` flock, held for the runner's life), `runner_alive` (pid + start time), `spawn` (detached `python -m ccbridge.mergeq_run <name>`, new
  session, double fork, no session markers / kill tag / pane vars in its env), `ensure_runner` / `ensure_all`;
- `items()`: one tick / watch item per task, its newest result (by `seq`) if within the last `EVENT_HOURS` (a superseded result is no item; id = task, signal `merge:<state>:<repo>:<seq>`, so a watch
  running while results land prints each; its line in `lines`);
- `event_line`: `<n> test(s) failed; suite output: <path>;` before the detail

## `ccbridge/mergeq_store.py`

- the queue's two settings: `db()` = `store_merge`, or None with files;
- `update` + `later` (the pushes of a change go out after it was saved, never from a try that was undone);
- what only the runner needs: `runner_waits`, `steady`, `release`, `about_to` (store on: what is about to be merged, written before main moves), `log_tail` (`merge status --log`)

## `ccbridge/mergeq_patch.py`

- the queue's git and suite steps: `build` (fresh detached temp worktree at a base; each task's prepared branch commit merged in order like `worktree.merge_into`: `--ff-only`, else `--no-ff` with
  finish's merge message and identity; one that does not merge is aborted and named; -> the resulting commit), `tree_of` (the index's tree, taken before the suite), `rev`, `drop_worktree`;
- `changed_tests` (the `tests/` test files changed base..head, present, path order) / `together_ids` (failing ids + those files in path order; an id of a changed file runs with its file);
- `run_suite` (shlex argv, its own process group killed whole at `merge_timeout`; failing ids from `FAILED` / `ERROR` lines; `rerun_argv`: trailing relative paths that exist in the tree replaced by
  the ids);
- `short_then_suite` / `shortlist` / `clean` (the short list, then the whole suite), `culprits` / `sample` (who is at fault in a red batch, by small runs), `ff_gone`

## `ccbridge/mergeq_run.py`

- the runner (`main(name)`: exits when another holds the lock or the queue is empty): `take` (a running batch whose runner is gone back to the front; done / abandoned tasks dropped; up to
  `merge_batch` in `_arbiter` order (`resources.arbiter_order`; the lost batch first; fifo: enqueue order), one base branch), `run_batch` (`_prepare`: `orchestrator.finish_prepare(queued=True)` per
  task, a refusal or error = that task `refused`, main untouched; conflicts out, suite once on the merge of the prepared commits (the short list first), `Run.test`'s flake check (alone, then
  `_together`: order-dependence), `_red`: fail / `mergeq_patch.culprits` / `_isolate` bisection, `_merge`: the gate, then main fast-forwarded once to the tested commit and `finish_close` per task;
  `RETESTS` re-tests, then `failed`);
- one batch = one repo path and base branch;
- after releasing the lock `main` re-checks the queue (an enqueue in that instant);
- a runner error fails only the batch's tasks with no result (`_fail_pending`);
- `Run.test` writes `runs/<batch>-<n>.out` and the running batch's base / tasks / output

## `ccbridge/mergeq_take.py`

- `take`: which queued tasks become the next batch (a lost batch first, else `resources.arbiter_order`), under the queue's lock;
- store on: the tasks are read before that lock, two questions for all

## `ccbridge/mergeq_guards.py`

`GUARDS`, the one list of guard tests (default of config `merge_shortlist`), and what of it a tree has: `present` (files, `file::test` ids, a plugin checkout's tests as absolute ids; missing ones left
out), `checkout` (the plugin checkout the suite command, the environment or the folders name)

## `ccbridge/joinmerge.py`

- `task join-main TASK`: `bring` under the start lock: the work committed as a finish commits it, `git merge --no-commit --no-ff` of the exact main commit, the worker started only on a conflict;
- restartable at every step (`task.json` `join`, `refs/ccbridge/join/<task>` keeps what a merge cut off half way left);
- `refusal` (every finish check: left markers by name, counted against both sides, and half a conflict block), `stage` (`merge enqueue`), `for_back` (`next_back`, box on);
- an ignored file where main brings one is refused by name before the commit;
- files the merge wrote without main's filter are named

## `ccbridge/gitsafe.py`

- the command line of every git that `worktree`, `review_need`, `mergetry`, `mergeq_patch`, `mergeq_outside`, `joinmerge` run on a task's tree or a queue's worktree while the box is on (`joinmerge`:
  always): no hooks, fsmonitor, filter, merge driver, external diff or textconv;
- Unsafe: git config inside the tree, a repository inside the tree;
- a filter in config `trusted_filters` (`["lfs"]`) stays on everywhere, every other is off, also for `worktree add`, so its files lie raw and an unchanged one is no change;
- `changed_raw`: a commit of a changed one is refused (`worktree.commit_all`);
- box off, `join-main` may refuse also an untouched one in a brand new worktree: list the filter in `trusted_filters`;
- `left_raw` names what lies raw.
- In the main checkout all of the person's filters run: its status (`worktree.checkout_status`) and the merges into it (`filters=True`)

## `ccbridge/mergetry.py`

would a task merge now, tried with `git merge-tree --write-tree` on a throwaway commit of what finish would commit: `commit_of` / `commits_of`, `attempt` (-> the result's tree, the files in conflict),
`conflict` (for `merge enqueue` and `next_back`: with the queue's own options of git, `approvals.merge_args`; None whenever that is not sure)

## `ccbridge/merge_rule.py`

- may a task merge by rule (section "Merge by rule"): `why_not(cfg, t, entry=None)` -> None or one plain sentence;
- `MERGE_RISK` (the risk paths the config cannot shorten), `last_review`, `rule_of` (an entry's `rule`)

## `ccbridge/merge_own.py`

the task's own patch as finish would commit it: `look` -> `Work`, `fingerprint`, `unseen` (the files a review did not see like this), `hidden` (what a fix round's patch did not show), `same_tree`

## `ccbridge/merge_checks.py`

- `run_all` (the check of every done problem once more on this tree -> the record), `verify_all_text` (that for the command);
- `run_again` (that for a rule -> the entry's `rule`, or why not);
- `whose_red` (named tests alone: red with the task and green on main? yes / no / not clear);
- minutes long, never inside a lock

## `ccbridge/verify_all.py`

- the record of the checks run again (section "Checks run again"): `row` / `read`;
- `why` (red, missing or old: no merge), `by_hand` (`merge enqueue`);
- `to_read` / `report` (what the orchestrator opens itself)

## `ccbridge/merge_gate.py`

a rule's entry in the queue: `staying` (the look before the teardown), `why` (the one before the fast-forward), `locking` / `last_call` (the step locks from there until main moved), `mark` (its
results carry `rule`), `take_over` / `hold` (`merge enqueue` / `merge dequeue` by hand)

## `ccbridge/mergeq_outside.py`

the tests that the box hides, after the merge (section "Merge queue", "Outside the box, after the merge"): `seen` / `after` (the queue's runner), `ensure` (a tick), `main`
(`python -m ccbridge.mergeq_outside <queue>`, holds `outside.lock`), `listed` (the list's format), `lines` (`merge status`), `add_items` (events), `live` / `stopped` (Stop all)

## `ccbridge/mergeq_yield.py`

- the queue lets a boot's pane restore go first (W5-T8): `wait(name, cfg)`, called by `mergeq_run._work` just before `take` (never inside a running batch): queued work or a runner-less batch, and
  `termrestore.status()` showing panes `pending` / `starting` for this boot, not `held` -> it waits, re-checking every `POLL_S` (30 s), at most `mergeq_restore_wait_max_min` (`cfg.get`, 20) from the
  boot's first wait;
- past it the batch starts, logged, and that boot never waits again (a clock going back ends the wait too);
- restore off, status unreadable or any error -> no wait;
- panes only `go` can start (`termrestore.status()` `loop`: crash-loop guard, no `go`) -> no wait, like `held`;
- the wait's boot is compared with `bootinfo.same_boot`;
- Stop all (`stopall.stopped()`, checked first and on every re-check) -> no wait and nothing taken, the runner exits (`test_stopped_refuses_merge_restore_wait_*`).
- After a wait it returns `take`'s "nothing taken", so `_work` goes round again (`code_changed` re-checked).
- State `restore_wait` {boot_ts, since, over, text}: `merge status` shows `text` ("waiting for pane restore (N pending, up to M min)") while the runner lives;
- tests `tests/test_mergeq_restore_yield.py` (`test_restore_yield_*`)

## `ccbridge/approvals.py`

- `hold(run, entries)`: who touches a risk path and lacks the row for exactly its prepared commit goes back to the queue (`approval` in the entry);
- `waiting` / `ready`: whom the queue leaves there; `direct`: the same for `task finish` without it;
- `merge_args`: git's options for a merge in such a repository: no rename is followed (`mergeq_patch.build`, `worktree.merge_into`);
- `pending`, `item`, `patch`: what the window and `ccbridge approval` show; `hosts_new`: a host's commit that nobody was told of. All off without config `approvals` and `approvals_host`.
- Tests `tests/test_approvals_queue.py`

## `ccbridge/approval_paths.py`

- `GUARDS`: the files that decide about approvals, added by `approvals.risk_files` whatever `review_risk_paths` says; no review reads it.
- `FILES` of it exist; `SHADOWS` and `ROOT_NAME` are what Python would load instead of them.
- `NOT_GUARDS`: an import that is none, with its reason.
- Tests `tests/test_approvals_guard.py`

## `ccbridge/orch_merge.py`

`merge enqueue` (`enqueue`: `refuse_inside_worker`, plan / `--req` / queue off / no worktree / no suite command refused, then `merge_refusal` = `orch_finish.finish_checks(queued=True)` and
`refuse_conflict` (a sure conflict with the base branch), no side effect, nothing built; already queued refused; starts the runner), `dequeue` (a queued task out again: owner only, before its batch
begins), `merge_status`, `merge_tick` (tick / watch: `mergeq.ensure_all`, never raises), `merge_items`, `merge_pending` (watch holds a queued task's end until its line)

## `ccbridge/cli_merge.py`

- `merge enqueue <task> [--trailer T ...] [--message M | --message-file F]`, `merge dequeue <task> [--why W]`, `merge hold <task> --why W | --clear`, `merge shadow`, `merge status [--repo R]`;
- `add_parser(sub)`

## `ccbridge/commit_author.py`

- the author of a commit ccbridge makes for a task (`identity` for `orch_finish` and `joinmerge`, `batch` for the queue's merge commits): the task's person, when a git name and an address are on
  record (config `people`; store on: `people.git_name`, `git_mail`), else (also when the task's or the person's record is missing or unreadable: it never stops a merge) exactly the identity of before;
- only a store that is away is raised, to be asked again;
- the committer never changes.
- The address goes to git by the environment (`worktree.author_env`), never into argv (every git with an `identity` gets it in `worktree._run`), an event or a message;
- `config` prints it masked.
- Tests `tests/test_commit_author.py`

## `ccbridge/mergeq_bare.py` / `mergeq_hand.py`

- a merge when the core has an account of its own (`docs/design/STORE.md` 3.2, "Repositories"): `mergeq_hand` makes the finish commit in the person's home and hands a bundle over;
  `mergeq_bare` takes it in, tests, moves the bare copy's branch and pushes; the person's program closes the task;
- `mergeq_bare.split` puts the core's functions in the place of `mergeq_run`'s; nothing that was handed over is believed.
- Tests `tests/test_factory_merge.py`
