# recovery

Stop, pause, restart recovery, processes and the machine.

## `ccbridge/proctree.py`

- killing a child and everything it started (`ledgerio._kill_group`: the ledger helper, a verify pre-check): `new_tag` / `tagged_env` (`TAG_VAR` = `CCBRIDGE_KILL_TAG`), `ps_table` (`PS_CMD` =
  `ps -A -E -ww -o pid=,ppid=,pgid=,lstart=,command=`, `PS_NOENV` without `-E`; `ps_table(until)` bounds each `ps` by `ps_timeout` (`PS_LIMIT` 10 s, at least `PS_FLOOR` 2 s), and is a `Tagless` dict
  when the tags could not be read), `lives(host, tail, info_of)` (True / False / None = `ps` cannot tell, or the process is just ending: a killed one loses its command line about 1 ms before its
  sockets, `_ending`), `kill_host` / `kill_rooted` (processes that are not our children, start-time checked), `kill_orphans` (a dead host's leftovers; False = they could not all be looked for),
  `wait_for`, `members` (descendants by ppid + tagged processes and theirs), `freeze` (SIGSTOP in rounds), `kill_tree(p, tag, snapshot=)` (identity = pid + `lstart`; a changed one SIGCONT, never
  killed; a reaped root never signalled);
- the tests patch `ledgerio._ps_table`, which calls `proctree.ps_table` at call time;
- the module docstring holds the residual

## `ccbridge/bootinfo.py`

- restart recovery facts (`termrestore`, `recover`): `boot_ts` (ctypes `sysctlbyname` `kern.boottime`, no process; else `sysctl -n kern.boottime`, 5 s; cached 60 s; None = could not look), `read` /
  `update` / `same_boot(a, b)` (two boot times < 60 s apart are one boot: macOS moves `kern.boottime` by fractions of a second when it adjusts the clock; every identity check in `termrestore`,
  `recover`, `mergeq_yield`, `record_boot` uses it, never `==`), `record_boot` (`<home>/boot.json` under `boot.lock`, `jobs.write_json`, last 5 `boots`), `net_ok` (DNS of the API host only),
  `suite_running` (None = `ps` failed), `loop_guard` (G1: boot gap, `clean_stop.json`, `last reboot shutdown`, DiagnosticReports names; unreadable = no information), `memory_ok` (G2: `vm.swapusage` +
  `kern.memorystatus_level`; None = wait);
- tests `tests/test_bootinfo.py`

## `ccbridge/procenv.py`

- Linux only: the environments of processes from `/proc/<pid>/environ`, read between two plain `ps` listings (same start time in both): the one reader behind `proctree._ps(PS_CMD)` (`rows`, the shape
  of `ps -E`), `ps_table` (`listed`), `env_tags` (`environ`) and Stop all's argv / env (`args`).
- An empty file is read again for at most 0.25 s a table (`_settle`): a process in the middle of an exec shows one;
- `env_start` / `env_end` in its `stat` tell it from a process that has no environment, and `whole` (the rule that kills) gives None when that is not certain.
- Hidden (EACCES / EPERM), gone, another user's: no environment;
- any other failure: "could not look" (`unread`).
- A process that is only just starting: next paragraph of "REQ background runs" (`named`, `between`, `over`, `plain`)

## `ccbridge/tmpspace.py`

- how full the temp folder's file system is, one `statvfs`: `usage` (percent of inodes and bytes as `df` counts them; a file system that reports 0 inodes has none), `warning` above `LIMIT` (80),
  `board_lines` (NEEDS YOU of `board` / `tick`: text, no item, so no watch wakes), `doctor_row`;
- section "Temporary folders"

## `ccbridge/health.py`

- hold health checks before a resume (`recover`; `unchecked`: `doctor`): `check(hold, cfg)` (config `hold_health`: argv / `{"http"}` / `{"tcp"}`, 10 s, no shell, a timeout kills the tree via
  `proctree.kill_tree`; defaults `utmctl status <hold_health_vm>` for VM holds, ollama `/api/tags`; none = `(True, "no check")`), `unchecked(cfg)` (for `doctor`);
- docstring: `utmctl` -1743 risk, `tcp` fallback;
- tests `tests/test_hold_health.py`

## `ccbridge/recover.py` / `ccbridge/recover_jobs.py`

- after a Mac restart the jobs it lost resume, once per boot (README "After a restart"): `recover.run(cfg, source, dry_run)` one idempotent pass under `<home>/recover.lock` (non-blocking; a second
  caller: `recover: running`, exit 3);
- `boot_ts` None -> nothing decided.
- `recover_jobs.collect` (lost = last job starting / running, `Job.status()` lost, `started_ts` < `bootinfo.boot_ts()`; or `interrupted_before`: the job's end counts only when recorded `stopped`, why
  `interrupted` (result.json, else watch.out's summary), or `failed` without a why and with the exit code of a SIGTERM
  (-15, 143: an orderly shutdown ends the box before its worker can say anything), no `stop.requested`
  (`ccbridge stop`; Stop all stops through `jobs.stop` too), not in `stopall.json`'s stopped jobs, `ended_ts` in [boot -
  `recover_interrupt_window_s` (600 s: shutdown signals land seconds before the boot, 13 s on 14 Dec; a long power-off stays by hand), boot]; every other recorded end (done, failed, ended,
  needs_human, fatal_*) is never resumed; skipped: waiting for Ve, held, plans, FINAL, race losers), `claim_task` (under the task's flock:
  `task.json.recover = {job, boot, ts, pid, n, started, capped, result}`; the same lost job never twice; lost again after its resume: `n + 1`, past `recover_max_in_row` -> `capped`), `resume_task`
  (`orchestrator.continue_task` with a note, trigger `auto: lost-after-restart` via `orch_trigger`; queues when `max_parallel` is full; a refused continue, e.g. a closed or out-of-budget REQ:
  `refused`, one attention line), `resume_bare` (a bare job's own session, `--resume <sid>`), `health_wait` (`health.check` fails: waits).
- `_gate`: the boot hold shared with `termrestore` (boot.json `hold_until` / `held` / `go`, never a second hold), G1 `loop_guard` (`boot_crash_resume_max`), G2 `memory_ok` + `boot_start_spacing_s`;
- order `resources.arbiter_order`.
- State: boot.json `recover` (`boot_ts`, `jobs`, `orphans`, `summary_done`, `last_start`) via `bootinfo.update`;
- one Log line + notification (`summary`).
- Callers: `spawn_boot` (from `graphserver.serve`, next to `restore_panes`), `tick_run` (tick / watch: one boot.json read once settled, at most once per 60 s),
  `ccbridge recover [--dry-run] [--hold|--go]` (`cli_board`; --hold / --go call `termrestore.hold` / `go`);
- `board_items` -> `recover:capped|refused|waits|held:<task>` attention lines.
- Tests `tests/test_recover_pass.py`, `tests/test_restart_sim.py` (`-k restart_sim`), `tests/test_recover_interrupted.py`

## `ccbridge/stopall.py` / `ccbridge/stopall_parts.py` / `ccbridge/stopall_vms.py` / `ccbridge/cli_stopall.py`

- Stop all / Restart all (plan stopall-1211 T1; pm2's stop vs delete, resurrect): `<home>/stopall.json` {state running|stopping|stopped|restarting, since, by, stopped {jobs, panes, merge, vms}} (one
  writer, `write_json` under `stopall.lock`).
- `stopped()` / `line()` / `refuse()`: the lock every start path checks (`jobs.new_job` = every job kind incl. review, `run`/`resume`, token audit; `create_task`, `continue_task`, `start_task`;
  `tick_items` / `watch` / `board` show one line and start nothing; `auto_round`; `mergeq.ensure_runner`, `mergeq_run._work` / `halting` (a killed suite -> `Halt`, batch `requeue_front`, main
  unchanged); `termsess.start` (not pane 0), `termrestart.restart`, `eureka_pane.server_restart`, `eureka_sched.round` / `open_one`; `termrestore._gate` / `go`; `recover.run`, `ccbridge recover`).
- `stop_all(by, dry_run)`: lock under `resources.lock()`, then in threads: live jobs (`jobs.stop`), Claude Code / Eureka panes (`termsess.stop`: kept in `intended.json`, sessions kept, mid-turn /
  armed noted), the running merge batch (only the suite `mergeq_patch.run_suite` records in `<queue>/suite.json` is killed, pid + start time checked; every re-run of a red batch goes through `halting`
  too), started UTM VMs (`stopall_vms`: `utmctl stop --request`, 60 s, `--force`; a macOS Automation refusal, OSStatus -1743 with exit 0, is one `warnings` line naming the permission, never an error:
  the rest stops, a VM Restart all cannot start stays listed);
- errors recorded.
- `restart_all(by, dry_run)`: lock cleared first;
- one start at a time `restart_all_spacing_s` (10 s) apart, `bootinfo.memory_ok` before each (waits `restart_all_mem_wait_s`, then skips the rest);
- with more people each start also waits for its turn (`startturn`), without that limit, until a new Stop all or pause;
- order VMs, panes (resume + the boot restore's first message), jobs (`task continue --note`, trigger `Restart all` in `decisions.md`; a bare claude job resumes its session), merge runners with work
  (preview: queue, repo, `queued`), then recorded panes not running (`termrestore.start_pane`) and lost jobs (`recover_jobs`);
- what failed stays listed;
- an item a Stop all during the restart stopped again stays listed (`seq` / `marks`).
- `ccbridge stop-all --yes [--dry-run]`, `restart-all [--dry-run] [--adopt PLAN ...]` (refused inside a worker; `--adopt`: after the restart, `orch_handoff.handoff` for each plan `orphans()` lists,
  others refused, exit 2; its dry run previews with `after_restart=True`, the only way past Stop all's refusal, never for a real start).
- Tests `tests/test_stopall.py` (`-k stop_all`, `stopped_refuses`, `restart_all`), `tests/test_stopall_tcc.py` (`-k stopall_vm_tcc`), `tests/test_restart_all_adopt.py` (`-k restart_all_adopt`)

## `ccbridge/stopall_merge.py`

- Stop all and the merge queue while the store does not answer: `live` / `stop` wrap `stopall_parts`' own;
- `runner(name)` reads pid and start time from `mergeq/<repo>/runner.lock` (written by `mergeq_store.sign`), `end` freezes the runner, lets its git step end, freezes its process tree in rounds
  (`proctree.kill_found`) and kills it;
- the open batch is taken up again (`docs/design/STORE.md` 5, step 6b)

## `ccbridge/stopall_items.py`

- the items of these lists: what makes two records one thing (`_ident`), joined, counted;
- `mine(kind, x)`: whose an item is (config `store` on: a person stops and starts only the work of their own tasks and this home's)

## `ccbridge/pause.py` / `ccbridge/pause_back.py` / `ccbridge/pause_step.py` / `ccbridge/pause_ollama.py` / `ccbridge/cli_pause.py`

- `ccbridge pause` and the hold while an app of `pause_apps` is open (section "Pause"): `pause` the state (`pause.json`), `line()` every start path asks, `pause` / `resume` / `status` (the board calls
  these three);
- `pause_back` starts the list again (`bring_back`, Restart all's `begin`);
- `pause_step` the detached step after a hold (and the merge batch / REQ runs during one);
- `pause_ollama` unloads the local Ollama's models;
- `cli_pause` the command and `doctor`'s row

## `ccbridge/queue_round.py`

- waiting tasks start when there is room, without an orchestrator (docs/design/STORE.md 5.1, "The round of the queue"; config `queue_round`);
- `start_queued` the one loop over the queue (`tick`, `watch`, the round); `still` / `Gone` the check under the start lock; `broke`: a start that failed takes its task out of the queue;
- `start_loop` the thread (`person_runner`; the board), `look` reads only, `step` the detached step (`queue-round.log`), `PASSES`, `brake`, the task's `round_why`
- Tests: `tests/test_queue_round.py`, `tests/test_queue_round_race.py`

## `ccbridge/stopall_safe.py` / `ccbridge/stopall_bg.py`

- Stop all's safe mode and detached background work (plan stopall-1211 T2): `stop_all(by, mode="safe")` (default; `mode="now"` = the immediate stop above) locks at once (state `stopping` with `safe`
  {mode, deadline, busy}), stops what is at rest and leaves busy panes (turn running), jobs (a tool call without result), a merge batch and background work until they rest or `stopall_grace_min` (5)
  passes, then stops the rest as `now`;
- stepped by a detached driver (`python -m ccbridge.stopall_safe`, no kill tag, drive flock) and by `status()` / `tick` (`expire`), so a dead driver never leaves it `stopping`;
- a second Stop all with `now` cuts the wait;
- Restart all during `stopping` cancels the stop (`cancelled`).
- `stopall_bg.find` (the one finder REQ-44 may swap): launchd user jobs whose program / args / cwd lie under a known repo or `~/.ccbridge` (never `com.vahpem.ccbridge.*`, Apple's) and kill-tagged
  process trees re-parented to launchd (never through a ccbridge process: `-m ccbridge...` or `ccbridge` as program / script, not a path argument);
- recorded (argv, cwd, allowlisted env, label, plist args) in `stopall.json` 0600, `status()` showing only label / pid, stopped by `launchctl remove` / TERM->KILL by tree and group (pid + start time
  checked; a failed ps is "could not look": no blind SIGKILL, no restart, reported), started again by Restart all (`submit` / `bootstrap` / detached spawn; a failure listed, never fatal).
- OS layer `osl` faked in tests.
- CLI `stop-all --yes [--now] [--dry-run]`;
- POST `{"action":"stop","mode":"safe"|"now"}`.
- Tests `test_stopall_safe_*`, `test_stopall_bg_*`, `test_control_dialog_safe_*`

## `ccbridge/brake_people.py` / `ccbridge/startturn.py`

- `brake_people`: whose work a pause, a game or Stop all touches when more than one person works here (`own_job`, `other_home`), what a reader's page shows (`view`),
  and the merge queue that all share (`ready`, `batch`, `cuts`) with the tests outside the box after it (`holds`, `works`). One person or store off: nobody asks it further.
- `startturn.turn(gap)`: seconds a spaced start waits for somebody else's; decided in the store (`store_starts`), waited for here.
- Tests `tests/test_store_person_brake.py`, `tests/test_store_person_starts.py`

## `ccbridge/launchlog.py`

- Stop all's launch log (plan stopall-1211 T3, REQ-46 `tag_launchlog`): a Bash hook in every pane (`termlaunch.hooks()`) and worker (`worker_sandbox`, beside logfilter's) notes each
  `launchctl submit -l` / `bootstrap` / `load` at PreToolUse (with the labels loaded then) and at PostToolUse / PostToolUseFailure appends only the labels the call newly loaded (a launchctl never run,
  denied or failed records nothing) to `~/.ccbridge/launchlog.jsonl` (0600, O_APPEND + flock, never blocks, silent);
- `stopall_bg.find_launchd` stops only recorded labels still loaded (one loaded from a plist only when plist, program, cwd or args lie under a ccbridge path: Ve's agent reloaded by a pane in two calls
  stays listed), lists path-only matches as `notrec` ("found, not started by ccbridge by record: not stopped": dry run, dialog, `status()`), prunes unloaded entries older than 7 days;
- Restart all re-records what it starts.
- Known miss: a submit inside a script (python subprocess) is not recorded: it shows as not by record.
- Tests `test_stopall_launchlog_*`
