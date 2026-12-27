# tests

The tests and their fakes.

## `tests/`

- Eureka: `test_eureka_{store,cli,analyze,pane,roles,tasks,watch,flows,rules,integration}.py`, `test_term_eureka_layout.py`, `test_webeureka.py`, `test_web_eureka.py`;
- `fake_claude.py`, `fake_beacon/` (JSON ledger incl. `config`; one writer at a time like beacon's sqlite transactions: `ledger.transaction` = a flock on `ledger.lock`, every writing op re-reads under
  it, `propose_done` pending and verdict in two, seam `FAKE_BEACON_TX_HOLD`; `propose_problem` / `accept_problem` / `proposed`; setup/teardown (setup adds the `labhand` / `labhand-mac` servers for
  `--allow-labhand` / `--allow-mac`; `FAKE_BEACON_LOG` records every argv; `graph --run RUN --no-open` and `board.write_board` write `<run>/graph.json` with `dir` = the run it read, like beacon's;
  `FAKE_BEACON_GRAPH_LS` records which files the graph command saw); scenarios incl. `propose`), `test_allow_mac.py` (`test_allow_mac_*`: flag on start / continue / queued start, independence from
  `--allow-labhand`, implied hold, `hold --clear`, bare `beacon` job, doctor (`test_allow_mac_doctor_*`: default present / missing / not executable, `--version` answer / timeout, override valid /
  malformed / relative), board / show; `test_allow_mac_prewired_*`: a workdir already wired with `labhand-mac` refuses starts without the flag; fake setup `FAKE_SETUP_KEEP_MAC` keeps a `labhand-mac`
  it finds), `test_ccbridge.py`, `test_tasks.py`, `test_review.py` (problem review, approval, contract, continue note, trailers, tick, `--no-commit`), `test_windows.py` (fake Terminal),
  `test_problem_cmds.py` (`problem add` / `set-verify`: `test_orch_problem_add_*`, `test_orch_set_verify_*`, round 2 `test_orch_check_dir_*` / `test_orch_check_env_*` (incl. a plan's env against the
  real beacon's verify) / `test_orch_check_refusals_*`; fake ledger `workdir()` (init's `--workdir`) and `_norm_title`; fake `set_verify_cmd` with `FAKE_SET_VERIFY_REFUSE` / `FAKE_SET_VERIFY_EXIT`; a
  real-beacon op test through `~/labhand`), `test_ledger_timeout.py` (per-op timeouts, plan `verify_timeout`, timeout messages; process-group kill, adopted-run `--set`, `ccbridge config TASK`, a
  real-beacon propose timeout through `~/labhand` (skipped without it); fake `propose_done` records pending first, then runs a real verify child: `FAKE_PROPOSE_SLEEP` / `FAKE_CHILD_PIDFILE`, plus
  `FAKE_ADD_SLEEP` / `FAKE_ADD_CRASH`), `test_contract_subagents.py` (contract text, runner adds no permission rule: its one `--settings` is deny-only), `test_term_secret_deny.py`
  (`test_term_secret_deny_*`: `--mast` denyRead / denyWrite / rules of `<CCBRIDGE_HOME>/term`, also before it exists and through a symlinked home; deny-only `--settings` in single and beacon jobs, end
  to end through the fakes), `test_autostart.py` (`test_autostart_*`), `test_stop_before_spawn.py` (`test_stop_before_spawn_*`: stop before the runner, in the spawn window (seam on `Popen`), runner
  signalled before the child), `test_start_lock.py` (`test_start_lock_*`: two real starts through the `_race_hook` FIFO seam: `max_parallel`, one job per working tree, a single job vs a task, a holder
  of `resources.lock()` sees no new meta; lost updates of `Task.update` / `add_job` / `Job.update` with a seam on `jobs.read_json`), `test_board_subprocess_count.py` (`test_board_subprocess_count_*`:
  subprocess launches of `board` / `tick` / `resources` counted on `Popen._execute_child`, bounded by a constant + one ledger helper per open task, unchanged by more ended / stale jobs; the snapshot's
  fallback for a newer pid; the two boards compared with durations masked), `test_snapshot_transient_row.py` (`test_snapshot_transient_row_*`: an unreadable `(name)` ps row is never memoised, one tick
  round starts one holder of a resource), `test_pending_note_race.py` (`test_pending_note_race_*`: a start clears only the note it delivered), `test_finish_droppings.py` (`test_finish_droppings_*`:
  `finish_exclude` in both modes, tracked same-name files, config; `as_worker` moves the job's `ended_ts` after the files it names), `test_refresh_frozen.py` (`test_refresh_frozen_*`: scratch source +
  beacon_home only; live / starting job, a lock holder, a fake `rsync` on PATH that checks the lock is held / fails), `test_graph_restart.py` (`test_graph_restart_*`: same code kept, changed code
  (patched `graphserver.fingerprint`) replaced, a server older than the code header replaced and `/api/runs.json` then answers, a server the pid file does not name / a pid reused by another program /
  a pid file naming another port left alone, three concurrent callers start one; R3 F2: another checkout (`main_checkout` False) leaves it alone, the `main_checkout` rule (main / linked worktree /
  copy / under worktrees_dir), `graph` refused inside a worker), `test_webapi.py` (a real `graphserver.make_server` on a thread, temp home / runs / web dir: `test_v2_*` runs.json v2 shape,
  newest-created order, labels, finished runs listed (no history), the `RUNS_MAX` cap, repos (activity, active plans, last run, needs count, order), every need kind, slots,
  `test_v2_runs_fast_under_load` (300 runs: a warm request re-reads no run / task / job file and starts no subprocess, `runs_doc` CPU time within `RUNS_RATIO` of a calibration loop: load-proof, no
  wall clock); `test_inferred_plan_*` single plan / ambiguous / finished before / spanning / explicit, kind review, times from task.json not mtimes; job state from meta + runner pid, queued reason,
  malformed / partial / wrong-type / deeply nested files skipped or null, concurrent requests while files change, no subprocess during a request; ETag / 304 / HEAD, stable ETag, 405 on every other
  method, Host check on every path and method; `/api/run/<id>.json` bytes, 404s, containment (symlinks, `..`, encoded, long ids); `/` and `/web/*` CSP, types, bad names; R3:
  `test_graph_cap_413_and_null_counts` / `test_graph_cache_keeps_only_derived_data` (F1), `test_open_run_times_whole_minutes_etag_stable` (F5); `test_no_static_*`: a run's graph.html / graph.json /
  any file, a directory, a symlinked file (out of or inside the runs root) all 404 with nosniff), `test_board_url.py` (`test_board_url_*`: plan / task / review links, by id, project naming (trailing
  slash, "other", quoting, run dir vs task id) equal to runs.json's, port; `write_graph` runs `beacon graph --run RUN --no-open` (fake beacon refuses it without `--no-open`) and answers the command
  that shows it in the app, None without a run), `test_plan_link.py` (`test_plan_link_*`: `task new --plan` stored + URLs, plan must be a plan, link / decisions / clear, task in another plan refused
  with files unchanged, bad arguments, refused inside a worker, runs.json gives a plan's tasks its id as `plan` and an unlinked task on its repo as `inferred_plan`, the plan's `--workdir` unresolved,
  R3 F3: a task losing its step leaves the plan unless another step links it), `test_plan_steps_ties.py` (hand-out, several tasks, every reader of `links`, `plan done`),
  `test_plan_steps_rule.py` (a step closes and opens by itself, and when it must not; steps without a task), `test_plan_steps_store.py` (both with the store on; world: `plan_steps_world.py`),
  `test_exit_code.py` (`test_exit_code_*`), `test_stray_noise.py` (`test_stray_noise_list_*` one entry per process across
  jobs, board summary, doctor lines, pid reuse; `_attr_*` job tag / none / hidden / unknown, also on real processes it starts; `_ack_*` pid + start, tagged needs --force, refused in a worker, missing
  / corrupt file, dead acks dropped; seams `jobs.all_jobs`, `jobs._ps_rows`, `jobstray.environments`), `test_exit_leftovers.py` (`test_exit_code_leftover_*`: a bare `beacon` job's failed step, a
  worktree that could not be created: exit 1; refusals before anything: 2), `timing_gate/` (test-only `sitecustomize`: `gate` / `gate_env`, `mark_env`, `slow_env`; the `test_load_robust_*` tests
  across the files reproduce a slow machine; a fake `beacon watch` held by `FAKE_BEACON_WAIT_FILE` writes `<file>.waiting`, so a test checks a started job's `running` while it is held, never against a
  short job's end: `test_resources.status_read_late` / `status_on_a_slow_machine`), `run_parallel.py` (the stdlib parallel runner: units = test classes, longest first by the last run's times, split
  when long, one `pytest -p no:cacheprovider --junitxml` per unit with its own TMPDIR, counts aggregated, exit 1 on a failure / crashed unit / missing test; `--serial` / `SERIAL` (empty) run alone at
  the end), `test_status_lost_race.py` (`test_status_lost_race_*`: a runner that ends inside `Job.status`'s check reads as its recorded end, a dead one stays `lost`), `test_run_parallel.py`
  (`test_run_parallel_*`: exit codes, aggregated counts, crash / missing tests, concurrency, TMPDIRs, serial phase, times file), `test_exit_callers.py` (`test_exit_code_callers_*`: exit 1 / 2 through
  `problem add` / `set-verify` / `plan new`; `test_exit_code_unknown_id_*`: an unknown id exits 2), `test_checkout_finish.py` (`test_checkout_finish_*`: wrong branch / detached, late untracked /
  tracked edit / deletion, droppings and backups, `work_end`), `test_token_discipline.py` (`test_token_discipline_*`: the rules in `CONTRACT` and `beacon_prompt()`, under 1 KB), `test_claude_md.py`
  (`test_claude_md_*`: CLAUDE.md <= 12 KB without beacon's block, every module in both maps, every named path exists), `test_ask_ve.py` (`test_ask_ve_*`: set / show / replace / clear and decisions.md,
  the board's `decision` item, usage errors, refused inside a worker, under task.lock), `test_webapi.py` / `test_web_board.py` `test_needs_split_*` (kinds -> who, the counts, only Ve's items in Needs
  you, the quiet panel, the empty state), `test_token_levers.py` (`test_worker_model_*`: `--model` on `run` / `task new`, config / env / legacy default, `resume` and `task continue` keep it, flag-like
  names refused, shown in `task show` / board / launch; `test_beacon_defaults_*`: applied to task runs, bare `beacon` jobs and plans, `--set` wins, config override / empty / invalid),
  `test_checkout_ctime.py` (`test_checkout_finish_ctime_*`: a file moved in / `cp -p` / `tar x` / `rsync -a` / `utime`-backdated after the job is refused)
