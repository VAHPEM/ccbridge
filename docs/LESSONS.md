# Lessons: traps that cost a run, and what prevents them now

Read before writing tests or verifies, safety or path checks, PTY / Terminal code, board start or macOS privacy work,
or splitting a run into parallel tasks. One section per trap.
A new lesson goes into the section of the same subject in `docs/LESSONS.md`; a new section only when none fits; old lessons are not rewritten. Add one only when it changes how the next worker works (a one-off bug belongs in its test).

## Tests must be hermetic
- **Trap:** a test or demo reaches the real `~/.ccbridge`, `~/.claude` or HOME.
- **Showed up:** a test left 12 live PTY hosts in the real `~/.ccbridge/term/`; a running pane is left alone by
  `start`, so Ve saw shells instead of Claude Code.
- **Rule:** set a scratch `CCBRIDGE_HOME` and `CLAUDE_CONFIG_DIR` (and `HOME` when code expands `~`). Under pytest,
  `tests/conftest.py` sets `CCBRIDGE_TEST_FORBID_HOME` to the real ccbridge home(s) (`tests/term_guard.py`), fails a
  test that leaves a pane host or a new real pane entry, shims `osascript` / `open` and scrubs inherited variables
  (`tests/hermetic_env.py`). A script outside pytest sets `CCBRIDGE_TEST_FORBID_HOME` to the real `~/.ccbridge`
  itself. It only guards `termsess.term_dir()` (pane state, repo registry): it does not replace a scratch home.
- **Showed up:** with the board's service installed, a test failed that passed without it: an in-process patch of
  `unit_path` does not reach a child (`ccbridge doctor`). The suite now has a HOME of its own (`hermetic_env.user_home`);
  code that needs the real one asks the password database.
- **Showed up:** a `mock.patch.dict(os.environ, ...)` started in a test and stopped with `addCleanup`, inside a base
  class that patches `os.environ` in `setUp` and restores it in `tearDown`, leaks: cleanups run AFTER `tearDown`, so the
  patch's stop re-applies its snapshot (the base's fake HOME). Later tests' subprocesses lost the user site-packages
  ("No module named pytest": 10 failures in `tests/test_run_parallel.py` in the whole suite, invisible in targeted runs).
- **Rule:** set extra env inside the base's patch (`os.environ[...] = ...` after `super().setUp()`, as
  `tests/test_repo_delete_scratch.py` `TestScratchReviewR2.nested_home` does) or use a `with` block. Cheap detector: run
  the new test file followed by `tests/test_run_parallel.py`.
- **Showed up:** a test that starts a stray process was red in every worker and green in the merge suite: a worker lives in its job's systemd unit,
  so all it starts is in that unit, and the sweep leaves it there. It looked unsteady; it was the place.
- **Rule:** red in every round is not a load flake: run it alone first. A test about strays sets its own unit aside (`tests/test_board_ratelimit.py`, `NO_UNIT`).
- **Trap:** a test that listens on a fixed port inside the kernel's range for outgoing connections
  (`net.ipv4.ip_local_port_range`) fails by chance with "Address already in use".
- **Rule:** reserve the port in the test machine (`net.ipv4.ip_local_reserved_ports`) or let the kernel choose (port 0).
  Do not repeat the case until it passes.

## Timing tests under CPU load
- **Rule: `python3 tests/steady.py FILE...` on every test file you add or change that waits, starts processes or counts.** It runs
  them again and again on 2 crowded CPUs, together in changed order and side by side, and names what turned red.
- **Trap:** a sleep or a tight wall-clock bound that passes alone and fails when the suite runs in parallel.
- **Showed up:** load-sensitive timeout tests; a PTY stop that took 0.7-3 s alone took 5.5 s at a load average around 40.
- **Rule:** wait on an event (`tests/timing_gate/`: `gate` / `gate_env`, `mark_env`), never on a sleep; assert on what
  happened (an exit code, a file), keeping a wall bound only to catch a hang. Re-run a suspected load flake once
  before treating it as a bug.
  Example (10 Dec): `test_log_orch_api_page_of_10000_under_50ms` failed at load ~16, passed alone.
- **Trap:** a test repaired against load can become too weak. A longer wait must stay below every other end of the same thing (a pane's
  own `sleep 60`, a shipped limit of 30 s); CPU time misses work that waits (a sleep, a lock, a query): `tests/ownclock.py` counts it.
- **Showed up:** `tests/test_term_ptyhost.py::TestPtyHost::test_exit_code_reported` failed once in a whole suite under
  load (status `('running', None)` instead of `('exited', 7)`) and passed 5 of 5 alone: a candidate for
  `tests/timing_gate/`. Not fixed in the 5-6 Dec run.
- **Trap: a "load flake" that was a real fault (25 Dec).** A listener closed while its own thread waits in `accept()`: the
  thread goes by the descriptor's number, so it takes the connections of the next socket that gets it. **Rule:** `shutdown`,
  join the thread, then `close` (`tests/tools/model_bakeoff/relay.py`; the moment forced: `tests/test_load_robust_relay.py`).
- **Trap: another program's mount goes while bwrap starts (25 Dec).** bwrap takes over every mount under `/` one by one; Docker
  makes and drops a `/tmp/containerd-mount<n>` per container, and bwrap ends: `Unable to apply mount flags ... Invalid
  argument`. Not only a test: `req bg start` was refused and a box did not stand (10 of 1,257 starts beside 355 containers).
  **Now:** both sandboxes say when they stand; a start that ended before that is made again (`reqbg_bwrap.STARTS`), one that
  has begun never (`tests/test_load_robust_mount.py`). The log keeps the failed start's words, then a line that it was made again.
- **Trap: a last step of one's own in front of the program (its review).** Python in place of bwrap's exec: SIGPIPE at a sign nobody
  read any more, no `/bin/sh` for a script without `#!`, `LC_CTYPE` rewritten; and a program that ended between the look at
  the pipe and the look at the process counted as "never began". **Rule:** compare with what C's `execvp` did; once a
  process has ended, read its pipe once more.
- **Trap: a stop by the clock (`signal.alarm(4)`), a mark that counts for 1 s, a 10 s socket limit in a stand-in.** All are guesses
  at how fast the machine is (batch b202). **Rule:** stop at the moment meant (`stop_when` in
  `tests/test_model_bakeoff_runner.py`), hold the clock still when age is what is tested, and show the child's error output.
- **Trap: a sign that is given before what the test then uses.** The worker's file is there, the runner's `child.pid` not yet; a
  state file rewritten by `write_text` is empty for a moment; a detached child still has its starter as parent. **Rule:** wait
  for the very thing you use, rewrite with `write_json`, let a detached script begin once its starter is gone.
- **Trap: a test kills two processes of which one ends with the other** (a pane's host and its child, a runner and its child):
  under load the second is gone before its kill, `ProcessLookupError` (batch b206). **Rule:** first kill the one that must die
  uncleanly, and let only the other be gone already.
- **Trap: a bound for a hang that the work itself reaches.** 57 to 80 cases one after the other, each with several `ps`, took 11 to
  40 s per pane at a load of 60, a whole test 115 s and more at 100; the bound is 120 s. **Rule:** cases that do not depend on
  each other run side by side (`cases` in `tests/test_load_robust_gate.py`), the bound stays.
- **Trap: a gate that read a failed `ps` as "no pane above".** Under load `ps` may fail or be late. **Rule:** in a gate unknown
  is not "none": refuse and say so (`orch_base.perhaps_above`, `tests/test_load_robust_gate.py`). A long-lived process
  never keeps the unsure answer: `watch` asks again each round.
- **Trap: "no deadline yet" read as "deadline over" (25 Dec).** A TERM that came while `ccbridge read` looked at the process
  table, and that look failed, met `until or 0`: KILL at once. **Rule:** whoever knows how far a signal got passes it on when
  the look fails (`helper_stop.Stop.step`); a test sends the signal inside the look, not after a time.
- **Trap: a recorded end that waits for the process to go (25 Dec).** A pane host writes its end, closes its socket, then goes;
  a viewer reset in between asked `termsess.status`, heard "running" and got no exit frame. **Rule:** who only tells the end
  reads the record (`termsess.status(recorded=True)`); who starts or deletes something waits until the process is gone (`status`).
- **Trap: a short limit in a test that expects a success.** **Showed up:** `tests/test_term_stop.py` gave every stuck-host
  test `KILL_WAIT` 1.0 s; on a loaded machine one look at the process table took longer and a good stop was reported as
  failed. **Now:** 30 s for a success (it returns at once when done), 1.0 s only where the test expects the failure.
- **Trap: a fake job that ends by itself races the test that looks at it while it runs.** **Showed up:** the plugin
  ccbridge-mast's `tests/test_mast_wiring.py` read the job after it had ended. **Now:** the fake is held with
  `FAKE_BEACON_WAIT_FILE` until the test has looked, and let go in a `finally`.
- **Trap: a red test under load can be a real fault: find the cause before any limit is raised.** **Showed up:** a signal
  that came just before `ccbridge/boarddial.py` `main()` blocked in its wait, or that another thread received, only set a
  flag: the Python handler never ran, the process hung and its login stayed valid (6 of 3000 runs). **Now:** `while not
  mux.done.wait(1)`; `tests/test_boarddial.py` makes the case certain with `signal.pthread_sigmask`, not by hoping for the race.
- **Trap: more test files at a time is not faster.** **Showed up:** 24 instead of 16 (`CCBRIDGE_SUITE_JOBS`) took 1387 s
  against 617 s, on a machine under other load (not a strict comparison), and turned timing tests red. **Now:** the default stays at most 16.
- **Trap: a process in the middle of its exec shows an empty `/proc/<pid>/environ` and `cmdline` (27/28 Dec).** Who looks
  for a mark at that moment misses it (`tests/tools/ui_latency_parts/session.py` `marked`).
  **Rule:** an empty `environ` is no answer until it has settled: `procenv.environ` / `_settle`; a process that truly has
  none is still judged by its arguments.
- **Trap: a fake writes its log while the test reads it (27/28 Dec).** The last line may be a half-written line
  (`tests/test_accounts.py` `World.starts`).
  **Rule:** count only lines that end in a newline.
- **Trap: a meeting point for two threads on "ids <= {..}" is also met by an empty set (27/28 Dec).** An unrelated
  `lock([])` used it up and the race was never run (`tests/test_store_tasks_race.py` `opposite`).
  **Rule:** name what must meet, and demand it is not empty.
- **Trap: two rounds that are compared must share every clock (27/28 Dec).** `jobs.now_iso` and `time.time` were frozen,
  but `ask_ve` reads `ccbridge.askq_file.now_iso` (`tests/test_store_tasks_core.py`).
  **Rule:** freeze each clock the compared rounds use, not just the first ones found.
- **Common rule:** do not repeat an unsteady test until it is red; make the suspected moment certain (hold the fake
  back, move the clock at each call, look only at the moment of exec), see it red on main and green after the repair.

- **Trap: places learned in one window hold only for a window with the same content.** **Showed up:** `ui_latency.py --real`
  learned a plan list of 14 rows in the test window; the app's board had 8, so it also read the dimmed, printing panes below the
  list. It reported a list that took seconds to become clear or never came to rest, while the saved frames showed all 8 rows
  whole at once. **Now:** only the rows the measured list has are looked at, and a picture that does not rest says where it
  still changes. Look at saved frames before you blame the page.

## A faked environment can hide that the real path never works
- **Trap:** testing an identity or permission rule with a hand-made environment.
- **Showed up:** the pane exemption never fired in a real pane (the pane's own kill tag looked like a job's); a demo
  run inside a ccbridge job read the job's tag as "not a pane".
- **Rule:** test such rules under a real PTY host too (`tests/test_term_pane_exemption.py`). A script that simulates a
  pane from inside a job removes `CCBRIDGE_KILL_TAG` first.
- **Trap:** a check that says "the new test file passes" fails on the old code only because the file is missing there.
- **Rule:** to know that a test catches the fault, run it against the old code. A shared test helper that makes a folder takes it from
  `tests/tmp_owner.py` (`tests/test_tmp_leaks.py` refused a merge over one): run that test when you add a helper.

## One recording of a program does not say how the running ones behave (26 Dec 2026)
- **Trap:** Claude Code, started once for a recording, came up in its fullscreen renderer. We took that for every pane and
  looked for the moving input box in the page.
- **Showed up:** a read-only probe of the running panes: 2 of 14 were in the classic renderer, where the input box scrolls
  away. The first idea had been right.
- **Rule:** when a program chooses its own mode, look at the instances that show the fault, and set the mode instead of
  relying on the choice.
- **Trap:** a fullscreen program draws nothing on a SIGWINCH at an unchanged size, nor when the size changes and is back at
  once. A redraw needs a size that differs for about 0.1 s (`termframe.Redraw` waits 0.25 s).

## Secrets leak through channels nobody thinks of
- **Trap:** a secret in an env variable, argv, URL query, log or printed output.
- **Showed up:** `ps -Eww` showed the pane token to any worker; the token reached a 0644 server log; `term open` in a
  pane printed the login secret into the transcript; worker deny rules missed Bash.
- **Rule:** prove identity by process ancestry, not a secret in the environment; never put a secret in argv or a URL
  query; deny rules cover Read / Edit and Bash (`mast_protect`; best effort, only `--mast` is an OS boundary).

## Identify things by real identity, from one source
- **Trap:** keying by a basename or a lossy slug; two copies of a constant.
- **Showed up:** two repos with one name shared panes; rename took a namesake's files; rename skipped panes 4-6
  because it had its own `range(4)`.
- **Rule:** key by the real path; per-name files move only when no other repo has the name; derive limits from the
  owning module (`termrepos.PANES` is `termsess.PANES`).
- **Showed up:** a row name that is unique in the whole table and can be worked out in advance could be taken first by
  another account, and the mark was undone. Half of it is random now (`store_plans.ask_ref`).
- **Showed up:** an import that closed "the row of this task" would close all of them, and a task can wait with several
  questions. Name the question (`store_plans.ask_start`).
- **Showed up:** a carve-out in a guard must lift only the entry the match belongs to. The scratch exception of
  `termguard.path_refusal` lifts a "ccbridge's home" entry only for a git repo strictly inside THAT home's own
  `scratch/` (`termguard.scratch_repo`; `SCRATCH_OWN` = orchestrator, eureka, are excluded). Review F1 showed a single
  boolean let a nested `CCBRIDGE_HOME` open the other home's state.
- **Rule:** the Terminal tab never lists `/`, the home folder or its parents (`termguard.never_listed`): old tasks
  with `repo` = ~ had listed the home folder as a repo.

## macOS file identity (APFS) and Finder
- **Trap:** comparing path strings in a safety check; trusting a check made a moment ago.
- **Showed up:** a protected path typed in another letter case passed the delete checks (APFS ignores case and normalisation, `realpath` keeps
  what was typed); a folder swapped for a symlink after the check would have had its **target** trashed, because
  Finder's AppleScript alias coercion follows symlinks.
- **Rule:** compare `(st_dev, st_ino)` of the path and its ancestors (`termguard`); re-check identity right before a
  destructive move (`termguard.same_folder`). A timeout does not mean nothing happens: after a Finder timeout there
  is no fallback move. Tests `tests/test_repo_delete_r3.py`.
- **Rule:** names too: APFS ignores case, so compare repo / file names case-insensitively or by `(st_dev, st_ino)`,
  per-name files (notes, overrides) included.

## `~/.Trash` cannot be listed (macOS): `docs/macos/LESSONS.md`

## The board server is one process with many requests
- **Trap:** using the pid to say who owns an operation.
- **Showed up:** `graphserver` is a `ThreadingHTTPServer`, so every request has the same pid: two deletes both ran
  and the loser restored a "deleting" mark for ever.
- **Rule:** a per-call token proves ownership; pid + start time only tells whether the owner process lives
  (`termguard.owner_fields` / `owner_alive`).
- **Trap:** leaving a failed connection to be closed when its object goes. An error, its traceback, a frame and the connection can form a
  reference cycle: then only the garbage collector closes the socket, and a server that allocates little runs it rarely.
- **Showed up:** a slow store; the Terminal tab without repositories, `[Errno 24] Too many open files`, about 1,000 dead client sockets.
- **Rule:** close what fails where it fails (`store_limit.install`: a new connection, however it fails), and test it with the collector off
  (`tests/test_store_fd_leak.py`). A page whose waiting time is used up opens nothing more (`store_limit.spent`, asked by
  `store.open_connection`): the pane list asks for each Claude pane's name in turn and swallows the error.
- **Trap:** taking a server that can be connected to for one that serves. `connect` to a Unix socket succeeds while the listener's queue has
  room, even when nobody calls `accept`. And an `accept` without a free descriptor leaves the socket readable, so the server's loop spins.
- **Rule:** a health look asks for an answer (`term_start._state`); `accept` waits a moment after running out (`boardsock.accept`).

## PTY handling
- **Trap:** waiting for a killed child without reading its PTY.
- **Showed up:** on macOS a child whose output fills the PTY stays stuck in exit (state `Es`).
- **Rule:** keep draining the master fd (close it on EOF / EIO) while polling `waitpid(WNOHANG)`, never a blocking
  `waitpid` first (`ptyhost.reap` / `drain`; test `test_stop_flood_child_exits_promptly_with_exit_code`).

## Merge-conflict hotspots
- **Trap:** two parallel tasks that each add a module.
- **Showed up:** repeated conflicts in the CLAUDE.md map and the per-module rows of `docs/ARCHITECTURE.md`.
- **Rule:** give docs edits to one task or batch them at the end of the run; resolve by keeping both rows.

## Integration gaps between parallel slices
- **Trap:** each slice passes its own tests against its own idea of the contract.
- **Showed up:** the page sorted by `created_ts`, which the server did not send.
- **Rule:** every contract lists every field; an integration task checks the page against the real API
  (`tests/test_term_repos_listing.py`).

## Token cost
- **Rule:** sessions rotate at 150k context (`beacon_defaults.max_session_context_tokens`; measurements in
  `docs/token-costs.md`). Use `--model sonnet` for mechanical tasks (docs, integration, small fixes); the default
  model for design, security and review.
- The A/B experiment (`ccbridge/ab_experiment.py`, `docs/ab-experiment.md`) can give a new task an arm (a task showed
  "A/B g5-1: arm sonnet"); `task new --model` or `--set` of an arm's key means no arm, but a task that must run on the
  default model (security, design, review, research, docs) takes `--no-ab`.
- A review of a diff that touches no invariant, security check or design question is mechanical: run it on Sonnet. Opus only for security / design reviews.
- **Trap:** taking `--autocompact` for the point where Claude Code compacts. It is the window: the compaction comes about 33,000 tokens below the number
  (`ccbridge/autocompact.py`).
- **Showed up:** old panes (window 400,000) compacted at 366,000 to 368,000; panes started with `183k` compact at 150,000 to 155,000 (8 seen on 27 Dec).
- **Now:** config `pane_autocompact` is `183k`, for compaction at about 150,000.
- **Rule:** measure where it happens (the `compact_boundary` lines of a real transcript) before a number goes into a config key.

## Checklist verifies
- **Trap:** a verify that already passes proves nothing; a suite-running verify that is cut off.
- **Rule:** every verify must fail on the base code (`problem add --verify` / `set-verify` run it first; nothing runs
  the ones written into a task's checklist, so try them). A task keeps beacon's default `verify_timeout` (100 s): verifies
  run targeted tests, never the whole suite.
- **Trap:** a verify script that only works on a candidate, or that reads a crash as the expected exit code.
- **Showed up:** the pre-run of `problem add --verify` / `set-verify` has `BEACON_CANDIDATE` empty
  (`ledgerio.run_check`: there is no candidate yet). A demo-based check (`REVIEW_CODE="$BEACON_CANDIDATE"`) crashed on
  the empty path, the crash exited 1, the check read that as "fixed", and the verify was refused as already passing.
- **Rule:** take the tree as `${1:-$PWD}` / `${BEACON_CANDIDATE:-$PWD}`; a crash (Traceback, missing file) is a
  failure, never the expected exit code.
- **Showed up:** a review demo copied without its helper module (`review/demo_lib/`) crashed with exit 1, which
  `test $? -eq 1` read as "fixed" (a worker caught it).
- **Rule:** copy the reviewer's whole `review/` folder; the verify requires the demo's own FIXED line, not only its
  exit code.
- **Trap:** `pytest ... | tail -n 3 && next-step` in a verify.
- **Showed up:** a pipeline's status is the last command's, so the pipe hides pytest's exit code: the verify passed
  while pytest failed.
- **Rule:** run pytest with `-q -rN` and no pipe, or redirect to a file and test `$?`.
- **Trap:** `rg` in a verify. **Showed up:** the beacon verifier's PATH has no `rg` (exit 127, "rg: command not found"; a
  worker asked on 6 Dec). **Rule:** verifies use `grep` / python, never `rg`.
- **Trap:** a fix round renames a file a review demo reads. **Showed up:** 6 Dec: the shared dialog moved from
  `ccbridge/web/repo_dialog.js` to `board_repo_dialog.js`; the demo printed "demo could not run" and the problem's verify
  failed on the finished code. **Rule:** when a round renames a file, update each demo that reads it and the problem's
  verify (`ccbridge problem set-verify`) in the same round.

- **Trap:** a list of test files in one zsh variable. **Showed up:** in a zsh pane, `L="a.py b.py"; pytest $L` is NOT
  split into words: pytest got one long path and ran 0 tests (exit 4). **Rule:** use an array,
  `L=(a.py b.py); pytest "${L[@]}"`.
## Headless vs interactive transcripts
- **Trap:** counting every transcript in a repo's Claude Code project folder as interactive use (or as a worker's).
- **Showed up:** Claude Code writes `entrypoint` `sdk-cli` for `claude -p` (workers) and `cli` for interactive
  sessions (Terminal panes); measured on Ve's Mac on 29 Nov: 722 vs 14 transcripts.
- **Rule:** count each kind from one source only: workers from beacon's run dirs, interactive sessions from the `cli`
  transcripts, a repeated `message.id` once (`webusage`; `-k usage_interactive`, `usage_fork_dedup`).

## Concurrent live Terminal activity and the real-home guard
- **Trap:** reading real-home guard errors as bugs while the Terminal tab is in use.
- **Showed up:** `tests/conftest.py` fails a test when the real `~/.ccbridge/term/` has gained entries since the suite
  started; the live board and Ve's panes write there, so a suite run during Terminal use showed dozens of errors
  (21 and 31 on 29 Nov).
- **Rule (fixed 9 Dec):** `termsess.pane_dir` writes `owner.json` (its maker's ancestry, `proctree.ancestry`) into a
  pane dir of the real home before the dir appears; the guard skips a new dir only on positive evidence: a chain
  without this pytest (pid + start) that holds the board server (graph-server.pid, running `-m ccbridge.graphserver`)
  or a board pane's host (state.json). A chain read by ppid stops at a double fork, so "this run absent" alone would
  pass a detached test child (review F1). One moved by a repo rename (same inode) is not counted; an unreadable owner,
  a chain with neither, or any other name still fails (`tests/term_guard.py`, `tests/test_term_guard_live.py`). The
  fix needs the board restarted onto the merged code (the merge queue does it; a hand merge needs `ccbridge serve`):
  until then a board pane still trips it, so re-run then, as before.
- **Showed up:** 25 Dec: the Terminal tab opened during a batch made `sessions.json` / `sessions.lock`, which had no
  owner record: 2728 teardown errors, one per remaining test.
- **Rule (fixed 25 Dec):** `termlaunch` records who made them (`sessions.owner.json`, for exactly that file). A second
  sure sign beside the board: the nearest ancestor that ran before the suite started is not above the suite
  (`term_guard.outsiders`); an orphan of the suite can only be adopted by pid 1 or by a process above the suite. It
  counts only when known to start programs for its own user alone (`starts_for_user`: ccbridge, Claude Code, a shell
  somebody types in); any other (`systemd --user`, tmux, a terminal application, an unknown one) may have been asked by
  the suite. So a command typed in a terminal window opened during the run still fails a test. What
  the user made is one line at the end; what the suite made, or nobody can tell, fails one test, once
  (`term_guard.Watch`, `tests/test_suite_guard_owner.py`).
- **Showed up:** 25 Dec: a chat of the desktop app opened a pane during two runs, both red. Its maker is a child of Desktop
  Commander, a node server older than the suite, which the guard did not know: it runs what others ask.
- **Rule:** ask the kernel who can ask it. It counts only while the other end of its stdin is held by the Claude app above it
  and by no other process, and it listens nowhere (`term_guard.asked_by_claude_only`, `tests/test_term_guard_app.py`). Still
  blamed: an app or server started during the run, a suite run below that server, macOS (no `/proc`).
- **Showed up:** a real Eureka pane (pane 7) that another orchestrator's REQ started during a targeted verify tripped
  the L1 guard (19 teardown errors "new entries in the real ~/.ccbridge/term"). Re-run when it settles.

## Brief file names are reused at your peril
- **Trap:** writing a task brief to a path that an earlier run already used.
- **Showed up:** on 29 Nov the new write of `term-fd-spec.md` was refused and the task started from that path ran with
  the old text.
- **Rule:** an orchestrator checks that the brief's name is unused, writes it with an explicit rewrite, and starts
  the task only once the write succeeded.

## A Mac restart loses running jobs
- **Trap:** taking jobs that a reboot killed for lost work.
- **Showed up:** after a restart on 29 Nov the jobs read `lost` on the board; the worktrees kept their edits.
- **Rule:** resume from the ledger with `ccbridge task continue <task> --note ...`. The board comes back by itself
  through the login LaunchAgent (`ccbridge autostart install`), tested across a real reboot on 29 Nov.
- **Second trap:** a normal restart is not a crash: macOS signals the runners, they record `stopped` / `interrupted`
  seconds before the boot, and a "recorded end wins" rule took them for stopped on purpose (14 Dec, two tasks).
  Only `stop.requested` tells a wanted stop apart; the recover pass now resumes the rest (`interrupted_before`).

## The fake DOM is not a browser
- **Trap:** taking a green web test as proof that a UI change works in Chrome.
- **Showed up:** the harnesses' `querySelectorAll` (`tests/fixtures/webboard/harness.js`, also used by the webterm
  one) accepts class selectors only and throws on anything else, so the plans dialog's focus marking (`focusables`)
  walks `findAll` there and `querySelectorAll("*")` in the browser: the browser branch never runs in a test. Layout
  and CSS are never run either.
- **Rule:** every UI change gets a live look in Chrome by the orchestrator; a new selector or DOM call is checked
  against what the harness really implements.
- **Trap:** `element.click()` in a test always reaches the handler; a person's click is a press and a release.
- **Showed up:** lists rebuilt by a poll between the two lost the click in WebKit, for months, with green tests (28 Dec 2026).
- **Rule:** a part that a timer or the server's news draws asks `hold` of `web/redraw.js` first; test it with the mouse of
  `tests/fixtures/clicks.js` (press, news, release), and once with `tests/tools/click_trial.py` in the real engine.

## A resumed Claude Code session keeps its model
- **Trap:** taking "no `--model`" to mean the default model.
- **Showed up:** measured: `claude -p --resume` without `--model` answered with the session's old model (haiku), so a
  pane switched back to "default" stayed on the old choice.
- **Rule:** on a resume say the model: `--model default` switched back to the default (`termlaunch.pane_command`). A
  new session needs no flag. Show what a session was started with, not only what the menu says.

## Server-side changes need a board restart
- **Trap:** seeing a page change after a merge and taking the whole board for updated.
- **Showed up:** on 29 Nov the board server ran the code of 12:49 for six hours across several merges: `web/*` is read
  per request, Python is not, so the pane list had no `started` and the new "runs:" label stayed hidden.
- **Rule:** `task finish` now restarts the board after a merge into ccbridge's checkout or a
  checkout-mode finish commit there (`orch_finish.restart_board`).
  A change that arrives another way (`git pull`, a hand merge or commit) still needs `ccbridge serve`.
- **Second trap:** that restart runs in the finishing process, with the code it had loaded before the merge.
- **Showed up:** the merge that made the board start through launchd restarted it the old way (direct spawn;
  `doctor`: "board started by launchd" no).
- **Rule:** after a merge that changes how the board starts (`boardserver`), check `ccbridge doctor` and run
  `launchctl kickstart -k gui/$(id -u)/com.vahpem.ccbridge.board`. Pane hosts live through a board restart, so a pane
  keeps what it inherited until it is started again.

## A stale merge runner merges with the code it replaced
- **Trap:** the merge runner is one long-lived process per repo; after a batch fast-forwards ccbridge's own checkout,
  every later batch in that process ran the old in-memory code (config defaults, mergeq, finish, worktree logic).
- **Showed up:** 11 Dec: `runner.log` warned "unknown key(s) in config.json" (old `config` against new keys); the next
  batch started the same second in the same runner and restarted the board against stale code.
- **Rule:** after a batch whose fast-forward moved the runner's own checkout (`mergeq.own_code`), `mergeq_run.main`
  releases the runner lock and re-execs itself (`mergeq.exec_runner`, same pid): the next batch runs on the new code.
  The lock decides who runs, so a concurrent `ensure_runner` never makes two; exec failing carries on as before.
  "Own code" includes the plugin repos `ext` loads in-process (Mast's `strip_task` at teardown), as for the board.
  Before each batch it also compares its code fingerprint (`graphserver.fingerprint`: ccbridge + loaded plugins,
  read now) with the one taken at its start: a plugin moved by another repo's runner or by hand re-execs it too; the
  fresh process takes its own start, and a failed exec adopts the current one (no restart loop).

## Claude in Chrome needs a /login sign-in
Gone since 26 Dec 2026: the board in Chrome and its login cookie. The rules stay: Chrome is signed in to Ve's other accounts.
- **Trap:** moving panes to an API key or a `claude setup-token` token (the CLI suggests it for unattended jobs when
  a sign-in is about to end) and losing the browser without an error to point at.
- **Showed up:** from the Claude Code docs (`code.claude.com/docs/en/chrome.md`, read 29 Nov), not measured here:
  with either one Chrome integration stays off even with `--chrome`; and a project's `.claude/settings*.json` cannot
  turn it on, only the flag or the user's own "Enabled by default" setting.
- **Rule:** renew the sign-in with `/login`. Panes get `--chrome` from `termlaunch.pane_command` (config
  `term_chrome`, `-k pane_chrome_flag`). Worker jobs: `runner.chrome_fields`, always `--chrome` or `--no-chrome`
  on the argv, never `--chrome` for lab / Mast work (`tests/test_worker_chrome.py`).
- **Rule:** workers are browserless unless asked (`task new --chrome` / `worker_chrome`): Ve's Chrome holds the board
  login cookie, so a browser-using worker could type into the Terminal tab's shell pane. Read from the code, not
  tried live; prompt text is the only limit once a worker has Chrome (`-k worker_chrome_default_off`).

## A job inherits the session that started it
- **Trap:** passing the caller's environment to a job, assuming the caller is a plain shell.
- **Showed up:** `task new` from an orchestrator pane (an interactive Claude Code session) started jobs that failed in
  0 s: beacon refuses to start its watcher with `CLAUDECODE` set. The worker would also have got the pane's
  messaging socket and token.
- **Rule:** `runner.child_env()` drops `termlaunch.SESSION_MARKERS`; add a new session variable there. Not every
  `CLAUDE_*`: the login token and the user's own settings must stay. Beacon steps use `runner.beacon_env`, never a
  hand-built copy of `os.environ`, and `jobs.spawn_runner` strips too (a worker can `ps -E` its parent). API keys (`termlaunch.API_KEYS`) go
  the same way, from `helper_env` as well: a plan's verify runs repo code.
- **Second trap (found by review):** the worker guard looked at kill tags only after seeing `CLAUDECODE`, so
  stripping that marker from a verify's environment opened `task finish` to it. Before dropping a variable, find
  every check that reads it. The guard now refuses any kill tag that is not the pane host's own, with or without
  `CLAUDECODE` (`orch_base.refuse_inside_worker`; `-k guard_without_claudecode` in `tests/test_ccbridge.py`, pane
  cases in `tests/test_term_pane_exemption.py`).

## "It answers" is not "it is recorded"

- **Seen:** the suite failed now and then: the caller of a launchd board start read the previous
  `graph-server.start.json`, because `_spawn` writes the record only after the board answers.
- **Rule:** a wait for a process another one starts must cover everything the caller reads next (here
  `graph-server.pid` and the start mark naming the pid the board answers with in `X-Ccbridge-Pid`:
  `boardserver._wait_current`, `-k start_record`), not just the first sign of life.
- **Again** with the private socket: its record names the pid, so the wait returned before the files were written. The
  files now get 2 s more (`FILES_WAIT`), then the proven board is taken without them (`-k start_files`).

## A stale launchd run: the caller's code is older than the checkout
Gone since 26 Dec 2026: the board on a Mac, its LaunchAgent and the port. The rule holds for the systemd service too.

- **Seen (10-11 Dec):** 2 of 8 merge-queue batches (b114, b137) ended "replaced the graph server running other code"
  twice, then "started (directly: launchd's run did not answer with this code within 20s)": doctor WARN. launchd's
  run had answered in time, but the merge runner (one long-lived process for many batches) compared it with its own
  `graphserver.fingerprint()`, run by code imported before the fast-forward. b114 merged a new `fingerprint` itself;
  in b137 config.json held keys the runner's old `config.DEFAULTS` did not know (`config.save` writes every default),
  so its `config.load` refused and `plugin_files` dropped the plugins from its hash (runner.log: "unknown key(s)").
- **Rule:** "this checkout's code" is what a fresh process computes (`graphserver.current_code()`), never a
  long-lived caller's in-memory functions.

## macOS privacy (TCC) charges the responsible process: `docs/macos/LESSONS.md`

## A worker's uncommitted tree after main moved
- **Trap:** finishing a worktree whose files other tasks changed on main meanwhile.
- **Showed up:** one task's docs conflicted with two tasks merged while it ran.
- **Rule:** the worker runs `git merge --no-commit --no-ff main` in its worktree, resolves, re-tests and leaves the
  merge staged; `task finish` completes the merge commit. If main moves again, finish commits the branch and refuses
  the merge: the worker merges main again (never reset, abort or `git stash -u`).
- **Trap:** a merge already staged cannot take main again (`fatal: You have not concluded your merge`). On 6 Dec a
  worker applied main's diff by hand over it: the tree was right but `MERGE_HEAD` stayed the older main.
  **Rule:** ask for the main merge only in the task's last round (after reviews / fix rounds); with a staged merge and
  main moved again, finish the task (it commits the branch; its merge succeeds or is refused, then the worker merges
  main again on the committed branch); never apply main's diff by hand, never edit `MERGE_HEAD`.
- At finish, when main changed `CLAUDE.md`, teardown keeps `CLAUDE.md.beacon-bak` (it holds the old text, so it
  differs): compare it with `git show <old base>:CLAUDE.md` before deleting it.

## Main moved files: stale verifies, stale test copies (Log tab run, 10 Dec)
- **Trap:** a merge of main that MOVES files. **Showed up:** W3-T4 moved Mast's Log code to `plugins/mast/`; the task's
  verifies and review demos still imported `logread.logmast` / `tests/test_log_mast_stream.py`; the worker could not
  pass them and asked. **Rule:** after merging such a main, re-run every verify and demo yourself and adapt them
  (`problem set-verify ... --allow-passing` with a why) before the worker proposes.
- **Trap:** the same merge leaves stale test copies. **Showed up:** 12 `tests/test_mast_*.py` beside
  `plugins/mast/tests/`: `pytest --collect-only tests plugins` stopped with "import file mismatch", so the queue's
  suite ran nothing (review 4 caught it). **Rule:** after a merge that moves tests run
  `python3 -m pytest --collect-only -q tests plugins | tail -n 2` (0 errors).
- **Trap:** a core test importing a plugin test module (`from test_log_mast_stream import ...`). **Showed up:** it
  passes only when collected with the plugin tests; alone, or on 3.9, it fails at collection. **Rule:** run each new
  test file alone; shared fixtures live in a helper (`tests/log_mast_fixture.py`), never in a plugin test module.
- **Trap:** main moves a second time while the first merge is staged (`git merge` is impossible). **Showed up:** the
  recipe that worked: drop `MERGE_HEAD` / `MERGE_MSG` / `MERGE_MODE` (`git rev-parse --git-path`), `git reset --soft
  main`, `git checkout main -- <files main changed outside the task's set>`, hand-merge overlapping docs; check that
  `git diff --name-only main` lists only the task's files. (reference.md section 5 has the short form.)
- **Trap:** fix-round review thresholds count a hand-made main merge as changed lines (2971, 2654 lines): with
  `MERGE_HEAD` gone, `review_delta` falls back to the merge-base. **Rule:** `review skip --why` for pure deletions /
  test moves; a real review for a hand port of code onto main's new layout (review 4 found the stale tests there).
- **Trap:** SKILL.md edited by two orchestrators at once (`SKILL_MAX` forces trims on both sides). **Showed up:** a
  `merge_conflict`. **Rule:** a task that edits SKILL.md merges main right before `merge enqueue`.
- **Trap:** `plan` ids. **Showed up:** `ccbridge plan evidence` prints `evidence #N`; `plan propose --evidence` takes
  that N, not an E-id; beacon refused `plan start` on a problem node (start its solution node). `plan --help`
  lists the arguments only.

## A pane whose watch ends in the middle of a turn falls asleep
- **Trap:** a rule text alone keeps the watch armed. The notice of its end comes once; in the middle of a turn that Ve
  began it is easily answered over.
- **Showed up:** 25 Dec 2026: a pane answered Ve and ended its turn with no watch; seven tasks waited up to 78 minutes.
- **Rule:** the Stop hook refuses such an end once, and a pane that slept in spite of it is restarted once per episode
  (`termasleep`; tests `turn_end_unwatched`, `asleep_restart`).

## A "once" spent while it cannot help is lost
- **Trap:** a pane asleep over its own work was restarted once per episode, also with no usage left: its first turn failed
  at once, the episode counted as handled, and nothing started it when usage was back.
- **Trap:** a list kept by start and stop events alone. No SubagentStop came for four killed or failed subagents, so their
  pane was "busy" for ever.
- **Trap:** advice nobody can follow: at the limit Claude Code opens a menu, so there is no input line to type into, and a
  pane with current rules has no Restart button.
- **Trap:** a proof kept for ever. A pane held by a draft was started on it an hour later, when usage was gone again (review).
- **Trap:** two steps that belong together, and the one that makes the command a no-op runs first: after a failure
  between them, running it again does nothing. Do first the one that leaves the command repeatable (`store_intake.done`).
- **Showed up:** 27 Dec 2026: usage came back at 01:24, before the reset time in the message; nine panes stood on.
- **Rule:** spend a single try only once its condition is proven by a later success, never by a named time, and until the next failure only; check an event
  list against the program's own record, in doubt "busy" (`termlimit`, `termagents`; `tests/test_usage_back.py`).

## A re-armed `ccbridge watch` repeats what was already handled
- **Trap:** treating each line of a new watch as news.
- **Showed up:** re-arming it printed task done / job ended events that had already been handled.
- **Rule:** a pane's watch remembers what it printed per pane and conversation (`watch_cursor`, 15 Dec 2026: a
  `watch --once` re-armed after each wake prints only new events). A new conversation, an app chat (no cursor) or a
  key kept only in memory still replays what is pending: check `task show` and your notes before acting. A key that
  persists must name the occurrence (question id, job id, merge seq), never just task + kind.

## A contract field must live where it persists
- **Trap:** putting a field another module reads into a file that is consumed.
- **Showed up:** the role gate read the Eureka role from spec.json, which the PTY host deletes once read.
- **Rule:** name the writer, the file and its lifetime in the contract (the role is in the pane dir's `role.json`,
  kept for the pane's life; the dir name decides, so a missing record fails closed). Rename and delete must carry it.

## A security gate cannot depend on the caller's environment
- **Trap:** "no-op unless `CLAUDECODE` or a kill tag is set", to keep a gate cheap.
- **Showed up:** an Eureka pane could lift its own limits by unsetting the variable.
- **Rule:** decide by process ancestry (pane host pid + start time) whenever such a pane is alive; the env may widen
  the checks, never lift them. Keep it cheap with a first test the caller cannot steer (any live pane state).

## Experiment analysis: pair the cut, stop only at declared looks
- **Trap:** analysing "all runs so far", or the first N lines of each arm.
- **Showed up:** arms compared on different tasks; peeking at every batch raises false positives.
- **Rule:** cut runs per task, both arms on the same (task, run) cells, never by line order; judge only at the rule's
  `looks`; between them the answer is `continue`.

## `claude -p --max-budget-usd` is not a hard cap
- **Trap:** treating the cap as the cost and a finished run as having a result.
- **Showed up:** the run ends with subtype `error_max_budget_usd`, `result` null, having overshot by up to one turn
  (0.15 USD spent on a 0.01 cap).
- **Rule:** handle that subtype; count cost from the results, never from the cap.

## Tests that pin counts, key sets or paths belong to the changing task
- **Trap:** a write set that holds the code but not the tests pinning it.
- **Showed up:** pane ranges, run-row keys and fetched paths were pinned by tests of other areas; deleting a docs
  folder broke a test that read it.
- **Rule:** before splitting work, `rg` the tests for the names, counts and paths that change (and files to be
  deleted) and put those tests in that task's write set.

## `--mast` blocks writes through a `--link` symlink: moved with the plugin to `~/ccbridge-mast` docs/LESSONS.md

## An answer alone gives no work once every problem is settled
- **Trap:** answering a question and then `task continue`, expecting the worker to act on the answer.
- **Showed up:** `task continue` refused with "nothing left for the worker".
- **Rule:** add a problem (`ccbridge problem add`) to give the worker the work.
- **Trap:** remaining problems that are all `blocked` (not `todo`): `task continue` starts a job that ends at once with
  `no_open_problems`, and the digest line says "all problems settled; check the work, then `ccbridge task finish`"
  although a problem is blocked.
- **Rule:** `ccbridge reopen <task> <node> --why ...`, then `task continue`; a new defect: `ccbridge problem add` first.
  Nothing prevents the trap yet.

## Whoever reads a plan's links knows that a step may have several tasks
- **Trap:** reading `links[step]` as one task id; it is text for one task and a list for several.
- **Showed up:** two readers (a plan's token sum, the notice "needs you") were missed in the first pass: one skipped the list, one
  would have crashed on it.
- **Rule:** read `links` through `plan_links` only; `test_plan_step_every_reader_knows_several_tasks` names the readers.

## Panes ccbridge opens meet Claude Code's own prompts
- **Trap:** taking an auto-opened pane (Eureka's) for working because it runs.
- **Showed up:** folder trust on a repo never opened interactively; "New MCP server found" when the checkout held a
  worker's MCP config file. Only Ve may answer those prompts.
- **Rule:** ccbridge warns, never answers (`req_untaken` after 5 min; `req_wiring`); a task on a repo whose Eureka
  pane runs gets a worktree (`eureka_guard`), so the pane never sees worker wiring.

### A session that started is not a session that runs
- **Trap:** taking a pane for working because its host lives and its first message was on the command line.
- **Showed up:** a pane went over to a new account and stood at Claude Code's one-time notice about Chrome. The handoff was never sent and no hook ran; nobody was
  told, and the pane did not go back with its repository for hours, as each check waited for "no hook signal yet" to end.
- **Rule:** only a hook signal proves that a session runs. A wait for the first one needs an end and a word to Ve (`termsilent`; `tests/test_account_notice.py`).

## A warning must know the other work of the one it watches
- **Trap:** judging a REQ alone: `submitted` for 5 min with a live pane was taken as "the pane waits on a prompt".
- **Showed up:** `req_untaken` for REQ-21 / REQ-22 for a day while Eureka, which takes REQs one at a time and oldest
  first, worked REQ-20; every new `watch` replayed it and the orchestrator read the pane's screen twice for nothing.
- **Rule:** no `req_untaken` while a REQ of the same repo is `working` / `input_required` AND the pane has run a turn
  since its host started: a REQ left `working` by an earlier pane says nothing about a new one at a startup prompt
  (`orch_reqtasks.eureka_items`; tests `untaken_busy`, `untaken_fresh_pane`). Waiting only for REQ events is `watch --req REQ-<n>`, not a polling loop over `req show`.

## `tick` and `watch` must carry the same signals
- **Trap:** adding a signal or a filter to `watch` only; the Factory polls with `tick`.
- **Showed up:** `req_untaken` / `req_nopane` were in `watch` only; `tick` told the Factory to finish an Eureka `--req`
  task.
- **Rule:** every signal must reach both: the Factory's `tick` lists every `orch_reqtasks.eureka_items` signal
  `watch` does, and `tick --wait` returns for a new one. Hide a `--req` task's items only while its REQ is open and
  not `req:nopane`; a terminal REQ's task is visible again.

## Python 3.9 and elapsed-time signals
- **Trap:** `datetime.fromisoformat` rejects `+0700` (`jobs.now_iso`'s format) before Python 3.11.
- **Showed up:** a time-based signal was dead under 3.9 while its tests, which wrote their own timestamp format,
  passed.
- **Rule:** run the tests a change touches under `/usr/bin/python3` (3.9) too; parse with `%z`
  (`orch_reqtasks._age`); test time-based signals with the real format.

## A REQ's session budget counts lost and continued jobs
- **Trap:** planning one session per arm or step.
- **Showed up:** REQ-4 ran out before measuring: a job lost in a Mac crash and the resumes after a question counted
  too (`tasks.run_usage` leaves out only sessions ended on a usage / rate limit).
- **Rule:** an Eureka plan leaves spare sessions.

## A locked rule cannot absorb a changed requirement
- **Trap:** answering a REQ whose locked rule no longer fits what is wanted.
- **Showed up:** Ve delegated the human review that the rule demanded.
- **Rule:** Eureka cancels and the Factory opens a new REQ; past `eureka_followups_max` follow-ups in a chain, Ve's
  approval in his words.

## An answer given while a job is ending may never be read
- **Trap:** taking "answered" for "applied".
- **Showed up:** a question's decision showed up unapplied once.
- **Rule:** after `answer`, check that the next job saw it; add a problem when it matters.

## Review the fix rounds too
- **Trap:** reviewing a change once and merging its fixes unreviewed.
- **Showed up:** independent reviews with demos found 10 real defects in the Eureka run (lost releases, python 3.9,
  APFS case, terminal-REQ visibility, path identity, leftover wiring), several in fixes of earlier findings. The
  2 Dec run: high-severity ones in every round (AppleScript injection through a folder name, lost orchestrator rules,
  forged log provenance, a running turn killed after a compact).
- **Showed up:** 3 Dec, the fix-round reviews found 3 new defects (Trash) and 6 (board).
- **Rule:** review every important change, and keep reviewing its fix rounds.

## Run whole suites serially while jobs run
- **Trap:** the parallel whole suite (`tests/run_parallel.py`) next to worker jobs: three Mac reboots happened then.
- **Rule:** while jobs run, `python3 -m pytest -q tests`.

## A problem marked done can be broken by a later edit
- **Trap:** trusting the ledger's "done" at finish.
- **Showed up:** workers closed problems, then later edits broke what those verifies had checked.
- **Rule:** the orchestrator re-runs every verify itself before `task finish`.

## New modules and board API fields have tests elsewhere
- **Trap:** a verify that runs only the task's own tests.
- **Showed up:** both of these broke main or a merge in one run.
- **Rule:** a task that adds a module or a board API field puts `tests/test_claude_md.py` and `tests/test_webapi.py`
  in its verify.

## Claude Code permission rules under `--permission-mode dontAsk`
- **Trap:** guessing what an allow rule covers (live-checked with Claude Code 2.1.334).
- **Showed up:** `Write(//f)` did not let the Write tool write `f`.
- **Rule:** use `Edit(//f)` (Edit rules cover every file-editing tool). `//` = absolute path; a single leading `/` is
  relative to the settings source. `--setting-sources ""` keeps user / project / local settings out. `--max-turns` is
  accepted though hidden from `--help`. A prompt right after the variadic `--tools <list>` is swallowed.

## zsh: `$?` after a command substitution
- **Trap:** `echo "$(cmd) rc=$?"`: `$?` is the substitution's status.
- **Showed up:** the orchestrator misread demo results.
- **Rule:** capture `rc=$?` on its own line first.

## Long Desktop Commander waits drop the bridge
- **Trap:** one orchestrator wait longer than about 140 s.
- **Showed up:** the bridge dropped.
- **Rule:** keep each wait under 120 s and poll output files.

## `pkill -f` hits other workers' suites
- **Trap:** stopping a test suite with `pkill -f <pattern>`: workers run suites too.
- **Rule:** find the pid with `lsof` on the suite's output file and kill that one.

## A repo rename leaves auto memory behind
- **Trap:** expecting Claude Code's auto memory to follow a renamed repo.
- **Showed up:** it stayed under the old path key (`~/.claude/projects/-<old path>/memory`).
- **Rule:** rename with `ccbridge repo rename` (`termproject.follow` carries it; `rename.log` says what happened);
  after a rename by hand, carry the folder to the new path key yourself. A folder two repos share stays.

## An automatic follow-up can break the repo's docs tests: moved with the plugin to `~/ccbridge-tokaudit` docs/LESSONS.md

## A live Terminal check during a whole suite breaks every later test
- **Trap:** adding entries to the real `~/.ccbridge/term/` (repo new / rename, a pane started from the board) while a
  whole suite runs on the same Mac. `tests/conftest.py`'s L1 guard compares that folder to its snapshot from the
  suite's start, so every later test errors at teardown.
- **Showed up:** 3 Dec, 475 errors; the suite was re-run.
- **Rule:** since 9 Dec a pane the board makes is not counted (owner.json, section above); only a board server not yet
  restarted onto that code still trips it, so run live checks outside a suite until it is.

## Split a lazily loaded page script behind its own loader
- **Trap:** splitting a lazily loaded file (`term.js`) and listing the parts in `index.html`: every page loaded them,
  one failed part left a dead tab, and pages opened before the upgrade broke (review F01 / F02 of the split).
- **Rule:** the board loads only the entry file. The entry loads its parts (`<script>` with `async = false`, a promise
  `board.js` awaits) and rejects when a part is missing, so the existing fallback note shows.

## A review demo can outlive a decision
- **Trap:** a reviewer's demo encodes the defect as the reviewer saw it; a different fix decided by the orchestrator
  can make a demo impossible to pass.
- **Showed up:** 3 Dec, F03 decided as "rename the old project folder aside"; F05's demo could no longer pass.
- **Rule:** check the demos against the decision, fix the demo (keep the original as `.orig`) and record it; do not
  bend the product.

## Timing tests right after a reboot
- **Trap:** reading a timing failure in the first minutes after the Mac restarts (load average ~40) as a regression.
- **Showed up:** `test_board_subprocess_count` and similar timing tests can fail once then.
- **Rule:** re-run the file before concluding.

## A main merged mid-suite invalidates the suite
- **Trap:** reading a whole suite's failures when main moved while it ran.
- **Showed up:** 3 Dec 13:37, another orchestrator merged into main the minute a suite started; 108 failures came
  from mixed code (an old module rejected a config key written by new code).
- **Rule:** note `git rev-parse HEAD` when a suite starts and ends; if it moved, discard and re-run.

## One home per demo case
- **Trap:** a review demo that runs several cases in one temporary home.
- **Showed up:** three cases shared one, so the first case's repo covered the later ones and the demo could never
  report "fixed" (F12 of the board fix-round review).
- **Rule:** give each case its own fresh home; the orchestrator checks a demo that cannot pass before bending the
  product.

## Review specs exclude the worker wiring from the copy
- **Trap:** a reviewer's copy of the implementer's tree that takes the worker wiring along.
- **Showed up:** a reviewer rsynced the tree with `.claude/` and `.mcp.json`, then could not delete its copy
  (beacon's guard).
- **Rule:** review specs copy with `--exclude .git --exclude .claude --exclude .mcp.json`.

## The whole suite runs once, by the orchestrator, before merge
- **Trap:** every worker ending with its own whole suite, reviewers and task verifies running it too, and several
  orchestrators doing it in parallel.
- **Showed up:** 3 Dec, the Mac ran very hot: one orchestrator ran 7 whole suites in a day (~13 min each, many git /
  python children), every worker ran one at its end, a reviewer ran one, other orchestrators ran theirs beside them.
- **Rule:** workers run only the tests related to their change, reviewers only their demos and related tests, verifies
  are targeted. The orchestrator runs the whole suite once, serially, on current main (or the merged result) before
  `task finish`, and notes `git rev-parse HEAD` at its start and end.

## The board's LaunchAgent class decides its speed (macOS): `docs/macos/LESSONS.md`

## Incremental builds: key on what was read, keep time and liveness out
- **Trap:** trusting a directory's mtime (it changes when entries are added or removed, not when a file inside is
  rewritten), or caching a part that depends on `now` or on a process being alive.
- **Showed up:** 3-4 Dec, incremental `runs.json` (88fffcd): a closed run with a lost job counted up to `now`, so the
  document changed every poll and the ETag never matched.
- **Rule:** key each part on every file it read (path, mtime_ns, size; `webread` adds the inode); never
  cache `now` or liveness in a part; a closed run's lost job ends at its last activity; deleted conversations leave the
  cache. Compare with a fresh build at the same `now`.

## Match whole paths in tests, never bare fragments
- **Trap:** asserting on a short substring of full paths: `mkdtemp`'s random folder name can contain it.
- **Showed up:** 4 Dec, a test that matched "c4" in whole paths failed about once in 200 runs (f91b59f); it looked
  order-dependent.
- **Rule:** compare the whole path (or an exact component), never a bare fragment.

## Tests pin text in files you did not think they read
- **Trap:** rewording rules or skill text (to stay under a byte limit) and running only the tests of the edited files.
- **Showed up:** 3 Dec, the shortening dropped two phrases that `tests/test_termlaunch.py` pins.
- **Rule:** related tests are every test file that reads a changed text: `rg -l` the changed file names in `tests/`.

## Jobs started from a pane must outlive it
- **Trap:** the runner kept the pane host's kill tag and ppid, so stopping or restarting the pane killed its jobs.
- **Showed up:** 3-4 Dec, jobs started from a Terminal pane died with the pane.
- **Rule:** `jobs.spawn_runner` double forks (the runner is launchd's child) and swaps the host's tag for a fresh one;
  `refuse_inside_worker` still refuses the runner and the worker (bf3352b).

## A pane's own watch must not block its restart
- **Trap:** counting every background command as work: the `ccbridge watch` the rules require (Monitor) is one.
- **Showed up:** 3-4 Dec, panes never restarted by themselves. Seen working live 4 Dec 04:13 (Eureka pane, summary mode
  with handoff).
- **Rule:** a watch-only background command does not block. Every restart path (automatic, the page's Restart, a repo
  rename) starts the new session with a first message that re-arms the watch, built only from validated values.

## Re-score a detector after every fix round
- **Trap:** judging a heuristic's fix by the case it fixes. A round regressed one real case.
- **Rule:** re-score it on the real samples after every fix round.

## Measurement and check files do not live in `/tmp`
- **Trap / showed up:** a reboot wiped them.
- **Rule:** keep them under `~/.ccbridge/scratch/`.

## Finish a task from outside its worktree
- **Trap:** a cwd inside the worktree that `ccbridge task finish` removes breaks the board restart.
- **Rule:** run `ccbridge task finish` from `~`.

## Big VMs starve the bridge
- **Trap / showed up:** UTM VMs of ~14 GB on a 16 GB Mac push swap full and the bridge drops.
- **Rule:** keep the VMs' memory well below the Mac's.

## Tests wait for stopped processes
- **Trap:** asserting at once that a stopped process is gone.
- **Rule:** wait for it, bounded.

## Beacon wiring can block a merge of main
- **Trap:** the `CLAUDE.md` wiring blocks `git merge main` in a worktree, so the merged result goes untested.
- **Rule:** run the whole suite on a temp worktree = main + the task's patch.

## A failed `ps` is "could not look", never "gone"
- **Trap:** reading a failed, timed-out or tagless `ps` as proof that nothing runs.
- **Rule:** three answers (alive / gone / unknown); act on "gone" only (`proctree.lives`, `kill_orphans`).

## `/api/term/*` has two routers
- **Trap:** `graphserver.answer` dispatches `weblogs.route` before `webterm.route`, so an auth side effect added only in `webterm.route` (sliding cookie renewal) skips the Log tab's answers. The independent review caught it (F1) with a demo.
- **Rule:** an auth side effect goes into both routes (or one shared helper); test it through `graphserver.answer` on a `weblogs` path too.

## The lock pages show the checkout's own command
- **Trap:** telling Ve to run `ccbridge term open`, but `ccbridge` is not on Ve's PATH.
- **Rule:** the lock pages print the serving checkout's `bin/ccbridge term open`.

## A new file under `ccbridge/web/` needs two more related tests
- **Trap:** a task adding a board file runs only its own tests.
- **Showed up:** on 6 Dec both workers' related lists missed `tests/test_board_split.py` (it pins the board's file list
  and checks each file is needed at boot); only the whole suite caught it (2 failures).
- **Rule:** adding a file under `ccbridge/web/` puts both `tests/test_board_split.py` and `tests/test_webapi.py` (it
  checks served files / CSP) in the task's related tests.

## Known limit: Repositories rows share a project by folder basename
- `webparts.project_of` groups runs.json rows by the repo folder's basename: two repos with the same basename (two
  `app` folders) share one row whose `repo` is one of them. Remove from list acts on that path; the row then shows the
  other repo.

## A board timing p95 from one run is noise
- **Trap / showed up:** a p95 from ~40 polls rests on 2-3 polls and swings 3-4x with load. The 5 Dec re-measure showed a 31.8 ms "regression" that 3-run grids found was noise (page code byte-identical).
- **Rule:** decide on >= 3 runs per cell, gate on >= 5 runs, pooled p95; compare against the same grid, never one earlier number.

## Measure the board with the runs writer ON
- **Trap:** `tests/conftest.py` turns `ccbridge/webwriter.py` (the background runs writer) OFF so a change shows at once; only `tests/test_runs_writer.py` turns it on. A harness copied from the suite times request builds, not what Ve's board does.
- **Rule:** a harness measuring the board runs the server with the runs writer ON (the default).

## A new module: the file map and the size caps
- **Trap:** a new `ccbridge/*.py` missing from CLAUDE.md's map, or CLAUDE.md over its byte limit (`tests/test_claude_md.py`). The whole suite caught both, twice, because main's CLAUDE.md grew between the task's base and the merge.
- **Rule (since 2026-12-25):** the map is `docs/MAP.md`, without a cap: add the module's row there and a heading in its area's file in `docs/map/` in the same change. CLAUDE.md holds at most 3,800 characters, only what every session needs; a rule for one area goes to `.claude/rules/<area>.md` (`paths:`, at most 2,500 characters). Older entries here that speak of the CLAUDE.md map or its 12288 bytes describe the time before that.
- **Trap:** the full file map was one table with rows of up to 9,900 characters: `rg` for one name put a whole row into the context.
- **Rule:** the table is now `docs/map/<area>.md`, one `##` heading per module; `docs/ARCHITECTURE.md` gets no row.

## Parallel-runner load flakes
- **Trap:** under `tests/run_parallel.py` (10 workers, load ~20-27) three tests fail intermittently and pass alone: `test_term_ptyhost.py::TestPtyHost`, `test_term_api.py::TestLauncher`, `test_eureka_pane.py::Endpoint::test_eureka_restart_new_host_alone_has_the_role`.
- **Rule:** re-run a `run_parallel` failure alone on the same tree before calling it a regression or a flake; do not "fix" these by loosening them.

## A delta / cache optimisation: gate the bytes of CHANGED answers too
- **Trap / showed up:** fix A's gates (unchanged polls) passed while every changed job poll sent the whole document (71-74 KB vs 5-8 KB in its own data); fix A2 (6 Dec) keeps a version the writer builds as a valid `since` base.
- **Rule:** gate on the bytes of changed answers, not only unchanged ones.

## Freshness is bounded by the poll interval
- **Trap:** with 2.5 s polls p95 is ~2.4 s before any server staleness, so a server-side cache alone cannot meet a 2.5 s target.
- **Rule:** the board polls 1 s while a run runs (cheap now: ~0.5 ms server, ~4 KB delta or a 300 B 304).

## A faster poll multiplies every per-poll cost
- **Rule:** tie only the needed request to the fast pace (live pace: board views, not Terminal / Log), end the fast pace on its own (a stale "running" must not keep the 1 s pace), and re-check the writer's per-build work and memory at the new pace.

## Home-view main-thread p95 is load-sensitive
- **Trap:** per-run p95 is 4-28 ms at load 1-14.
- **Rule:** judge a miss against the main arm measured interleaved at the same load before calling it a regression.

## G-9 (2026-12-06): workers, A/B features, verification

### A trimmed worker lost its beacon tools
- **Trap / showed up:** `worker_mcp_trim` passed `--strict-mcp-config` with a config that lacked the beacon server, so
  workers could not propose. The flags looked right; the ledger showed no `propose_done`.
- **Rule:** a live check of a worker change must see a ledger `propose_done`, not only the command line.
  `mast_sandbox.worker_mcp_servers` and `runner.watch_mcp` fall back to the untrimmed command (no `--strict-mcp-config`)
  when beacon is missing, with a runner-log line (`mcp: trimmed MCP config lacks beacon: ...`).

### A candidate that is a text summary fails every verify
- **Showed up:** 41 of 84 rejecting verifies (26 tasks) failed only because the candidate was a text summary, not the
  tree's path.
- **Rule:** the contract says the candidate is the tree's absolute path, nothing else (`contract.py`, propose_done's
  candidate; a summary goes into evidence). Verifies start with
  `T="${BEACON_CANDIDATE:-$PWD}"; [ -d "$T" ] || T="$PWD"; cd "$T"`.

### An A/B arm's prompt section loses to the repo's CLAUDE.md
- **Showed up:** the log filter section (`LOGFILTER_TEXT`, `contract.py`) told p1 workers to run tests plainly; they
  still redirected output to files as the coach repo's CLAUDE.md says, so the hook saw 1 of 6 test calls.
- **Rule:** do not expect a prompt section to override the repo's CLAUDE.md; check what the arm's workers did (the hook's
  count), and change the repo's rule too, or measure an arm only where they agree.

### Several experiments at once
- **Rule:** `ab_experiments` (`config.py`, `ab_experiment.py`): g9-2 (logfilter, handoff) and g9-3 (advice) ran side by
  side. Each task gets one arm per experiment (independent draws). Turning one on needs Ve's approval.

### Feature `advice`: the coach's pre-task advice
- **Rule:** `ab_experiment.pretask_advice` runs the coach's `pretask advise` at task start with a 20 s timeout
  (`ADVICE_TIMEOUT`). An empty result or a failure gives no section and one `advice:` runner-log line; the task still
  starts. The first real run put 6 lines into the prompt.

### A worker shortened other rows of a shared CLAUDE.md
- **Showed up:** a worker shortened 9 unrelated rows of CLAUDE.md to fit one new row while other orchestrators' tasks
  were open on it; the orchestrator had it restored.
- **Rule:** with others' tasks open on CLAUDE.md, add no row (or exactly one) and leave other rows byte for byte.

### Orchestrator-written JSON of the wrong shape
- **Showed up:** a `decisions.json` holding a list where a dict was expected (valid JSON, wrong-shape) raised
  AttributeError / TypeError through the board: `board` and `tick` ended in a traceback for every plan and `watch`
  stopped after 10 rounds.
- **Rule:** readers of orchestrator-written JSON (board / tick / watch) keep only well-formed entries; a board guard
  never lets one plan's file break the board.

### Word heuristics: glued units and command names
- **Rule:** units glued to numbers ("50ms", "64KB") never match a whole-word pattern: allow a digit before unit words
  only. Command names in a step title (`plan decide`) also match decision words: silence with `decision: build`.

### Trimming a size-capped rules file dropped three rules
- **Showed up:** a worker trimmed a size-capped rules file to fit a new rule and dropped three unrelated rules (full
  term first; the pane's own dirs; the ccbridge path + doctor).
- **Rule:** when condensing, compare a phrase list of every rule before and after; raise a cap only with the
  orchestrator's agreement.

## A parent's end must close its children
- **Showed up:** a REQ was canceled on 5 Dec, but its `--req` task stayed open in `review`. Eureka does not work on a
  canceled REQ and the Factory's rules forbid finishing `--req` tasks, so nobody would ever close it: the repo showed
  "waiting for you (1 open task)" for days (`termidle`: kind `waiting` = an open task from `tasks.open_tasks_on`, an
  open REQ (`eureka_store.OPEN`) or a pane's open question).
- Since 19 Dec 2026 "waiting for you" is said only for a question or dialog of Ve's (`asks`); open tasks / REQs read
  "the orchestrator has not continued" (a REQ in `input_required` waits for the orchestrator, not for Ve).
- **Diagnose a stale mark** in this order: `tasks.open_tasks_on(repo)`, then open REQs
  (`eureka_store.OPEN`), then the panes' asks.
- **Rule:** when a parent ends, its own open children end with it, by code. `req cancel` abandons the
  REQ's own open tasks (`orch_reqclose.abandon_req_tasks`; work kept in their worktrees); the Factory's `tick` / `watch`
  catch up on REQs already canceled (`abandon_canceled`). Only tasks whose `task.json` `req` is that REQ, never
  `--after` tasks.

## Automatic actions race with manual ones
- **Trap:** a tick-driven action and a manual command on the same item. Every orchestrator's `watch` round ticks, so
  `abandon_canceled` runs while someone's `req cancel` is in its slow part (`jobs.stop` up to ~40 s, then teardown).
  **Showed up:** the review found a double abandon: two stops and two teardowns of one worktree.
- **Rule:** claim the item once under its flock (a conditional `t.update`) before the slow steps. Never hold that flock
  across a call that takes it again (`abandon_task` updates `task.json`: deadlock). Release the claim on failure so the
  next round retries; expire a stale claim (dead pid, or older than `CLAIM_MAX_AGE`). See `orch_reqclose._claim` and
  `test_concurrent_cancel_and_tick_abandon_once`.
- **Trap:** "put the old value back" computed instead of read. `localmodel.fit` changes a run's session limit to fit another model, and later put back what
  the config would give, not what the run had.
- **Showed up:** a limit set by hand was lost, silently.
- **Now:** it reads the run's own value first (`test_model_table_lost_claim_keeps_a_limit_set_by_hand`).
- **Rule:** what will be put back is read from the place that will be changed, before the change.

## Mast repo-test mode (G-9b, 2026-12-07): moved with the plugin to `~/ccbridge-mast` docs/LESSONS.md

## G-11 (2026-12-07): the merge queue and the review commands

### G-11 merge queue: tested one tree, landed another
- **Trap:** the queue built the tree it tested from a patch with its own drop rules, not finish's commit, and compared
  the two trees only after main had moved. **Showed up:** review finding F1 (high) of the queue: an untested tree could
  land on main.
- **Rule:** one rule for both (`finish_prepare` makes finish's own commit, `mergeq_patch.build` merges as finish does)
  and a gate before main moves: `mergeq_run._merge` fast-forwards only to the tested commit holding the tested tree
  (`test_mq_tree_of_main_equals_the_tested_tree`,
  `test_mq_tree_mismatch_leaves_main_unchanged_and_the_task_finishable`).

### G-11 merge queue: a partial batch left an untested main
- **Trap:** tasks of a batch merged one by one. **Showed up:** review finding F2 (high): task 2's finish failing after
  task 1 merged left on main a tree the suite never ran.
- **Rule:** batches are all-or-nothing: main moves once, after every task passed prepare and the gate; a refused task
  leaves and the rest are re-tested (`test_mq_tree_failed_finish_commit_of_one_task_main_holds_only_tested_trees`,
  `test_mq_tree_refused_at_the_gate_no_task_merges_untested`).

### G-11 merge queue: a re-enqueue while its batch ran was dropped
- **Trap:** "already queued" counted every entry of the running batch, those already told their result too.
  **Showed up:** the fix-round review's F1: after a conflict / failed / refused line, enqueueing again was refused and
  the task left the queue for good.
- **Rule:** an entry with a result since the batch began has left it (`mergeq.in_batch`;
  `test_mq_reenqueue_after_its_result_while_the_batch_runs`). Review fix rounds too: this one came from the second
  review.

### G-11 `review new` from a worktree bound the checklist to that worktree
- **Trap:** the review checklist's verify named `review_check.py` where the running code lived. **Showed up:** two
  reviews started by `review new` run from the worktree of the task that was building the command called that
  worktree's file; finishing that task would have broken their verifies.
- **Rule:** the verify runs a content-hashed copy under `~/.ccbridge/review_check/` (`orch_review.stable_checker`;
  `test_rl_stable_checker_outlives_the_code`). A path written into a ledger must outlive the checkout that wrote it.

### G-11 a staged merge is invisible to `git diff`
- **Trap:** a hand merge check built the task's patch with `git diff` (unstaged only). After the worker's
  `git merge --no-commit` the work is staged, so that patch is empty or holds only later edits, and the suite would
  test main without the task. **Showed up:** the second merge check of `review new` / `apply`, whose worktree held a
  staged merge, needed another script.
- **Rule:** diff the working tree against main (`git diff main`, plus untracked files): skill `reference.md`,
  section 5. The merge queue commits the branch itself and needs no patch.

### G-11 main moved under a 27-minute serial suite
- **Trap:** each orchestrator ran the whole suite itself, then merged. **Showed up:** one serial run took 26:48; other
  orchestrators moved main once during it and once more before the finish, each time forcing targeted re-checks.
- **Rule:** the shared merge queue (`ccbridge merge enqueue`, on per repo by config `merge_queue`): one runner per
  repo, and main moved by anything else means a re-test (`mergeq_run._merge`).

### G-11 two tasks that each fit CLAUDE.md overflow it together
- **Trap:** parallel tasks each kept CLAUDE.md under its 12288 bytes on their own base. **Showed up:** the merge check
  of one failed `tests/test_claude_md.py` (1 of 2679) because main had grown meanwhile. In the next G-11 task the
  re-fit by compaction then dropped a pinned phrase (`tests/test_log_docs.py`, 1 failure in the full suite).
- **Rule:** the second task merges main and re-fits, then runs every test that reads CLAUDE.md (`rg -l CLAUDE.md
  tests/`), not only the size test.

### G-11 historical reviews cannot be replayed
- **Trap:** planning an experiment on the code past reviews saw. **Showed up:** REQ-17 was canceled: replaying the
  workers' Edit / Write calls rebuilt 0 of 61 defect tasks, because workers write files mostly via Bash.
- **Rule:** snapshot the pre-review diff (`git diff` plus untracked files) when the review is created (REQ-20, the
  prospective redesign): `review new` saves it before the review job starts (`review_snap.take`;
  `test_g11c_snapshot_taken_before_the_review_job_starts`).

### G-11 `watch` says "candidate to verify" while the automatic verify runs
- **Trap:** beacon records a candidate as `pending_verification` before it runs the verify, and the board counts every
  pending one. **Showed up:** a "candidate to verify" line about 10 s before the verifier accepted the problems itself.
- **Rule:** a candidate whose problem has a verify is not reported until the run's `verify_timeout` plus a margin has
  passed since it was proposed (`orch_board.verifying`; the board says `verifying P<n>`).

### G-11 a Monitor filter held events back
- **Trap:** piping `ccbridge watch` into `grep --line-buffered` in a Monitor. In Claude Code's shell `grep` is a
  function wrapping ugrep, which can hold the last line until the next one (or EOF) despite the flag.
- **Showed up:** 4 events missed over about 3 h on 7 Dec (job ends, a review's end, a `merge_conflict`), while a fresh
  `watch` printed them at once and a probe calling the watch round directly got the last on time. Re-measured 8 Dec:
  of two matching lines 3 s apart, the second came out only at EOF (4 s late); with `command grep`, at once.
- **Rule:** `command grep --line-buffered` in a Monitor pipeline, or no filter (`watch` prints only what needs the
  orchestrator): the skill, section 4. Suspect the pipeline before `watch`.

### G-11 an empty glob started the whole suite
- **Trap:** a test list built from a shell glob. In zsh a pattern with no match aborts the substitution, the list is
  empty, and pytest given no files runs everything.
- **Showed up:** the whole suite started on both pythons in a task's worktree beside live jobs; stopped within 10 min.
- **Rule:** `setopt nullglob` and refuse an empty list before calling pytest: the skill, section 7.

### G-11 the queue's `merge_conflict` on its first G-11 task
- **Showed up:** the REQ-16 task (`auto_round`, verify lint) got `merge_conflict` because main had moved
  (`orch_tasks.py`, `docs/ARCHITECTURE.md`); main stayed unchanged.
- **What prevents a bad merge:** the queue merges or refuses, never resolves. The worker ran
  `git merge --no-commit --no-ff main`, resolved, left it staged; the task was enqueued again and merged after the
  suite passed on exactly that tree (`test_g11c_threeway_true_overlap_is_still_a_conflict`).

### G-11 the automatic review apply skipped the checks of the automatic continue
- **Trap:** two automatic routes to the same `continue`, each with its own idea of "ready".
- **Showed up:** the `auto_round` review: F1, the review apply continued an implementer waiting for Ve or with a
  candidate or question open; F2, the round started jobs while a live job waited for the usage limit.
- **Rule:** both routes share `orch_auto.held_back` and `_quiet`, and the round starts nothing during a usage wait
  (`test_g11c_auto_review_leaves_an_implementer_continue_ready_refuses`,
  `test_g11c_auto_continue_none_during_a_usage_limit_wait`). A new automatic route reuses the same check.

### G-11 an approved design's premise was already outdated
- **Trap:** building an approved item from the analysis' description of the code.
- **Showed up:** REQ-16 (b) asked for a 3-way apply retry in the queue; the merged queue had no `git apply` step and
  already merged each prepared commit 3-way (`mergeq_patch.build`). The worker asked before building; the answer was
  no code, two tests pinning the behaviour (`test_g11c_threeway_*`).
- **Rule:** re-check a spec's code pointers against current main before building (feasibility first), above all when
  other tasks merged since the analysis.

### G-11 order-dependent test failures look like flakes to the merge queue
- **Trap:** the queue re-runs a red suite's failing tests alone; if they pass there it notes a flake and re-runs the
  batch once. A test that leaves state behind for later tests passes that check and fails the re-run the same way.
- **Showed up:** task F (t1208-005244) in batch b21: 4 failures (`tests/test_term_v2.py` `TestContextMeter` x3,
  `tests/test_usage_windows.py` `TestPanes` x1) passed alone, b21-2 (about 17 min more) failed on the same 4:
  `merge_failed`. Cause: in `tests/test_g11f.py` a patcher started inside a `with mock.patch` of the same attribute
  (`self.fork` patches `termctx.session_id` until cleanup) restored the `with`'s fake after the test; fixed in the
  task (`git show 68df1ac -- tests/test_g11f.py`).
- **Rule:** on a `merge_failed` after a "flake" note, suspect order dependence first
  (`~/.ccbridge/mergeq/ccbridge/events.log`, `runs/b21-1.out`, `runs/b21-2.out`). Reproduce: the task's test files and
  the failing files in ONE pytest session. The skill says it at `merge_failed`.

### G-11 the queue caught a CLAUDE.md overflow before main moved
- **Showed up:** batch b27: `tests/test_claude_md.py` failed, CLAUDE.md 12307 > 12288 bytes on main d301fbd (two other
  tasks' map rows) plus task F. Main stayed unchanged; the task merged main, moved detail to `docs/ARCHITECTURE.md`
  and merged in b29 (21470e1). Before the queue the same trap left main red: the 28 Nov merge f919445 holds 12612
  bytes, its parents 12142 and 12078.
- **What prevents it:** the queue runs the whole suite on main plus the batch and moves main only to a green tree. The
  re-fit stays the task's work (the rule in "two tasks that each fit CLAUDE.md overflow it together", above).

### G-11 pane attribution read the wrong file
- **Trap:** G-11 C took the pane number from the pane dir's `state.json` (`termsess.read_state`), which holds none;
  `termsess` writes it to a Claude pane's `started.json`.
- **Showed up:** a real pane was logged as `pane=-; pane_id=<dir>` (8 Dec 01:34, `decisions.md` of t1208-005244).
- **Fix:** G-11 F (`orch_trigger._caller`) finds the number by which of the repo's pane paths the dir is, else from
  `started.json` / `state.json`, and logs `pane=<repo>:<n>` (live check 8 Dec: `pane=ccbridge:1`).
- **Rule:** test attribution against a pane dir laid out like a real one
  (`test_g11f_pane_attr_task_ops_from_a_pane`: its `state.json` has no pane number).

### G-11 a pane sat at "Resend your message" for two hours
- **Trap:** `termhook` mapped Stop and StopFailure (a turn cut by an API error) to the same `stop`, so activity.json
  said `{"state": "idle", "event": "stop"}` for both and nothing told a failed turn from a finished one.
- **Showed up:** 8 Dec, after the Mac slept: the rules restart of the Eureka pane (13:13) failed its first turn
  ("API Error: Can't reach the API server (ENOTFOUND)", network not back); REQ-20 / REQ-22 stalled ~2 h, no item in
  `board` / `tick` / `watch`.
- **Fix:** G-11 I: StopFailure keeps `failed` (+ a short `failed_error`) until the next start / prompt / Stop; a live
  pane idle `termidle.STUCK_AFTER` s after one is an attention item ("last turn cut by an API error"), once per failed
  turn; `ccbridge eureka restart --repo R` restarts the Eureka pane (the page's op, logged as from the CLI). Panes 1-6:
  Ve types, or Stop then Start (ccbridge never types). Nothing retries by itself, but a turn cut by the usage limit
  (`termlimit`, 27 Dec).
- **Rule:** a hook event that ends a turn badly needs its own trace in the state file; "idle" alone hides it.

## Cutting `race` and `refresh-graphs` (2026-12-07)

### A stored status had users outside the removed feature
- **Trap:** removing a status with the feature that seemed to own it. **Showed up:** `lost` is also a token-audit
  follow-up status (`tokaudit_tick.FINAL_TASK` / `FAILED_TASK`); the whole suite found it, the targeted tests did not.
- **Rule:** before removing a status or a feature, grep every reader and writer (`tests/test_legacy_race.py`).

### A feature's test file held other coverage
- **Trap:** deleting a feature's tests with the feature. **Showed up:** a reviewer found non-race coverage gone with
  them. **Rule:** for each deleted test, check what else it covered and move that (`test_abandon_finished_task_refused`).

### The queue needs a branch that contains main
- **Trap:** with the queue on (`task finish` refuses; use `ccbridge merge enqueue`), preparing "main + my change" by
  copying files. **Showed up:** `merge_conflict`: the branch's history lacked main. Main moved about every 20 minutes.
- **Rule:** bring main in with git right before enqueueing (skill `reference.md`, section 5).

### `Terminal guard (L1)` errors in a queue batch
- **Showed up:** hundreds of teardown errors (`new entries in the real ~/.ccbridge/term`) after a Terminal-tab pane was
  created during the ~16 minute suite. Not a code failure: enqueue again ("A live Terminal check during a whole suite").
  Since 9 Dec only a board server on older code causes it; errors with the board on current code mean a test leaked.
  Since 25 Dec each entry is told once: look at the test the one error names (or a detached child of one before it).

### A check script that fails at once
- **Trap:** waiting out a long check unread. **Showed up:** a patch that did not apply cost a 17 minute wait.
- **Rule:** read the head of the output about 60 s after the start.

### A test took its clock from the machine
- **Trap:** building a test's clock from `time.time()`, then stepping it an hour or more, where the code counts per local
  day. **Showed up:** the queue's suite failed at 23:25 local, on a clean main too: +3600 s crossed midnight (1097d70).
- **Rule:** a test stepping time that far (or across a day, week or month boundary) uses a fixed instant at noon local,
  not the wall clock; a separate test forces the awkward time
  (`test_incremental_lost_job_when_the_machine_is_close_to_midnight`).

## Short handoff verify (I-5, 2026-12-08)

### The worker can write its own task dossier
- **Trap:** a verify that reads a file from `~/.ccbridge/tasks/<id>/`: without `--mast`, no worker deny covers it.
  **Showed up:** the independent review t1208-192151 (F3) planted a FIFO at the wrapper script's path, and a passing
  verify hung until `verify_timeout`.
- **Rule:** a verify that reads a file from the dossier reads it once, only if it is a regular file (`[ -f ]`), and
  runs that text only while its sha256 (the first 80 bits) matches; else the original command runs
  (`handoff_wrap.coach_verify`; `test_handoff_short_verify_tamper_script_never_changes_the_outcome`,
  `test_handoff_short_verify_non_regular_script_runs_original`). A swap between the test and the read can still time
  out the worker's own verify.

### A rewrite of a shared file changed older ledger entries
- **Trap:** one wrapper script per task, named by every verify and rewritten on each wrap. **Showed up:** review F1:
  once the coach's config resolved differently (another python on PATH, a `coach_root` edit), the new text failed the
  older verifies' sha256, so they silently ran without the coach while `shown_verify` still said they ran through it.
- **Rule:** a file that several ledger entries name is content-addressed: one file per text, so older entries keep the
  text they pinned. A task's first script is `handoff-verify.sh`, a later text `handoff-<12 hex>.sh`, the names kept in
  task.json `handoff_scripts` (`handoff_wrap.wrap`; `test_handoff_short_verify_coach_change_keeps_older_verifies`).

## 2026-12-09/10 factory flow fixes

Plan t1209-224737; merge queue batches b47-b62 (`~/.ccbridge/mergeq/ccbridge/events.log`).

### auto_round re-added a decision the orchestrator had taken
- **Trap:** `auto_round` applies every reproduced review finding (`orch_auto._review`, via `review_apply`), also one the
  orchestrator rejected as a worker proposal. **Showed up:** t1209-224838: proposal P6 rejected, review finding F2
  re-added it.
- **Rule:** to keep a decision, `review apply --skip F<n> --why "..."` (`cli_review`: one `--why` per `--skip`), or
  accept that a review may re-add it.

### auto_round leaves a review whose task needs the orchestrator
- **Trap:** `_review` applies only a review that ended with every problem settled and nothing waiting (no question,
  candidate, proposal). **Showed up:** t1210-004822: the review task ended `needs_orchestrator` after a reviewer
  proposal the orchestrator rejected; nothing applied it.
- **Rule:** `review apply` by hand for such a review.

### Fix-round reviews by threshold found real defects
- **Showed up:** t1209-224850 round 2 and round 3 each found a medium defect (a detached descendant leaked; the board
  restarted mid-suite). Both passed the task's own checks.
- **Rule:** keep the threshold policy (100 changed lines or a risk path) with `auto_round` on: a small fix round can
  still carry a real defect.

### The CLAUDE.md byte cap broke a batch of three
- **Trap:** each of three tasks met the cap (12288) alone; together they did not. **Showed up:** merge queue b49; main
  then sat at 12283 of 12288 bytes, so every task adding a module failed the queue.
- **Rule:** a task that touches CLAUDE.md merges current main and runs `tests/test_claude_md.py` on the merged tree
  before `merge enqueue`. On 2026-12-10 CLAUDE.md was trimmed once to 11881 bytes (detail moved to
  `docs/ARCHITECTURE.md`) to leave headroom; whether to keep a standing headroom rule is REQ-27's open question, not a
  rule yet.

### Bisection blamed a flaky test that was already flaky on main
- **Trap:** blaming a branch for a failing test. **Showed up:** b52-2: `tests/test_term_ptyhost.py::TestPtyHost::
  test_exit_code_reported` failed 2-8 of 12 runs on main before the fix, and was blamed on a branch.
- **Rule:** measure a failing test on main (several runs) before blaming. The queue's order-dependence detection
  worked: b52-1 and b54-1 named `tests/test_webruns_incremental.py` (`mergeq_run`: `order_dep`).

### review_need counted code a merge of main brought in
- **Trap:** the fix-round delta counted a staged merge of main: 1373 lines for a 3-line round, so the threshold fired.
  **Showed up:** before t1210-021407.
- **Rule:** the own-change delta (`ccbridge/review_delta.py`, used by `review_need`;
  `tests/test_review_delta_main.py`). On an older ccbridge: `review skip --why`.

### Job usage was undercounted, and the board double counted
- **Trap:** `ccbridge job usage` missed subagent transcripts and extra sessions, priced stopped jobs at 0, and priced
  1-hour cache writes at the 5-minute rate; the board counted a resumed session's cumulative `modelUsage` again.
  **Showed up:** the agent-usage-coach trial on this run's jobs.
- **Rule:** fixed in t1209-234652: `ccbridge/jobscan.py` (`PRICES` with a 1-hour write column, every session and
  subagent, stopped jobs priced from the transcript or stream; the table matches the coach's `prices.py`, checked
  2026-12-10). Tests: `tests/test_job_usage_complete.py` (`test_usage_stopped_job_priced_from_transcript`,
  `test_usage_sessions_resumed_session_split_by_job_time`).

### Orchestrator shell traps
- **Trap:** zsh aborts the whole command line on an argument starting with `=` (`echo ====`); a scratch folder under
  `~/.ccbridge/scratch` was reused (an old `guard-base` existed); `git add -N .` in a worker's tree marks beacon's
  wiring files intent-to-add.
- **Rule:** no argument starting with `=`; a new scratch folder name every time; never `git add -N .` in a worker's tree.

### The agent-usage-coach handoff verify is transparent
- **Checked:** the handoff verify wrapper (`handoff_wrap`) keeps the exit code, so the orchestrator's re-verifies
  through it agree with a direct run (`test_g9fix_verify_failing_coach_never_changes_the_exit_code`). Nothing to change: the wrapper is
  transparent, so no new rule is needed.

## Orchestrators talk: the job-runner gate (P10-P12, 2026-12-10)
- **Trap:** `refuse_inside_worker` refuses any process under a job runner of ANY home (a scrubbed child picks its own
  `CCBRIDGE_HOME`), and a worker job runs tests (its verifies too): a test's `python -m ccbridge <guarded command>`
  child descends from that job and is refused; a test that expects a refusal then passes for the wrong reason.
- **Rule:** start such children as `[*DETACH, sys.executable, "-m", "ccbridge", ...]` (`tests/detach.py`: double
  fork + setsid, Popen semantics kept); in-process the suite's own ancestors are `orch_base.OUTSIDE` (conftest).
  Check a gate test detached too (`oc1210-detached-pytest.py`).

## Terminal windows (2026-12-10)

How Terminal.app starts, keeps and names windows (macOS): `docs/macos/LESSONS.md`.

### After `merge_failed` the branch cannot fast-forward to main
- **Trap:** the task branch holds the queue's finish commit, so `git merge --ff-only main` cannot work (the branch and
  main diverged). **Rule:** the staged merge: `git merge --no-commit --no-ff main`, resolve, leave staged; the next
  enqueue makes the merge commit. A "branch contains main" verify must accept a staged merge (`MERGE_HEAD` contains
  main, nothing unresolved), not only HEAD ancestry.

### A test pinned the launch string
- **Trap:** `tests/test_no_real_terminal.py` asserted `open -a Terminal `. **Rule:** a test that pins a launch string
  belongs to the write set of any task that changes that launch: `rg` `tests/` for the old string before the merge queue.

## The real config was overwritten by a plugin repo's test (Mast / token audit split, 10 Dec)
- **Trap:** a test that calls `config.save()` without a temporary `CCBRIDGE_HOME`. **Showed up:** 10 Dec 19:21 a plugin
  repo test (`test_worktree_refusal_kept`) rewrote the REAL `~/.ccbridge/config.json` (`worktrees_dir` -> a pytest temp
  dir, `plugins.mast` dropped); another orchestrator's task got a temporary worktree.
- **Rule:** every plugin-repo test runs under its own temporary `CCBRIDGE_HOME` (`tests/conftest.py` of
  `~/ccbridge-mast` and `~/ccbridge-tokaudit`), and both repos export `CCBRIDGE_TEST_FORBID_HOME` (the suite's real
  homes; `real_config_guard.install_forbid`, Mast's `ccb_env.forbid_value`). A guard only fails, it never writes the real
  file back (other orchestrators change it legitimately). A core-side refusal in `config.save` is not on main yet.
- **Rule:** a verify that runs a worker's tests runs them under a fake `HOME` and compares the real config's bytes
  (sha256) before and after.

## A failing session guard must name a test id
- **Trap:** a guard that fails in `pytest_sessionfinish` (it sets the exit status). **Showed up:** pytest prints no
  `FAILED` / `ERROR <id>` line for it; the merge queue re-runs only the ids it finds (`mergeq_patch.FAIL_RE`), so it
  re-ran nothing useful and the whole batch failed, e.g. when another orchestrator changed the config during the batch.
- **Rule:** a session-scoped autouse fixture whose teardown fails: pytest reports `ERROR <last test id>`, a re-runnable
  id (`make_fixtures` in `~/ccbridge-tokaudit/tests/real_config_guard.py`; Mast's `_real_config_guard` in its
  `tests/conftest.py`).

## The queue's re-run drops a suite command's trailing script
- **Trap:** `mergeq_patch.rerun_argv` drops trailing relative arguments that exist in the tree (pytest's `tests`).
  **Showed up:** the suite command `tests/run_suite.sh` lost its script on the re-run of failing ids.
- **Rule:** the command ends in `--`: `config.DEFAULTS["merge_suite"]` is `tests/run_suite.sh --`; a new suite command
  is checked against `rerun_argv`. `tests/run_suite.sh` prints plugin test ids absolute so they re-run from the core tree.

## Plugin repos are code the running board loads
- **Trap:** treating `~/ccbridge-mast` / `~/ccbridge-tokaudit` as ordinary repos. **Rule:** tasks on them use
  `--worktree yes`; `task finish` restarts the board after a merge there (`orch_finish.restart_board` checks
  `ext.plugin_dirs`); `termguard` refuses to delete or rename them; `doctor` rows say "from <dir>". The board
  fingerprint covers the plugin files (`graphserver.plugin_files` / `fingerprint`), so a change of config `plugins`
  needs a board restart. After the 14a9f53 merge `doctor` said "board started by launchd: no"; the kickstart in "Server-side
  changes need a board restart" fixed it.
- **Trap:** a state asked from a file that the store has replaced. With the PostgreSQL store on, a job's `meta.json` is no longer written, and the
  token-audit plugin still asked whether that file exists.
- **Showed up:** it called every finished audit job lost and dropped its result. Its tests ran with the store off.
- **Now:** it asks the job (`job.known`).
- **Rule:** a plugin asks `jobs.Job`, never for a file of the job's folder. When a storage changes, search the plugin repositories for the old file
  names too, and test them with the store on.

## A test that rebuilds a child's environment must keep the plugin checkouts
- **Trap:** the fake launchctl in `tests/test_board_launchd.py` starts the board with only the plist's environment.
  **Showed up:** without `PYTHONUSERBASE` (the suite's `tests/childshim` usercustomize, set up in `tests/conftest.py`)
  the child loaded no plugin and its fingerprint differed ("graph server runs other code").
- **Rule:** such a test passes `PYTHONUSERBASE` on; a change to the board fingerprint runs every test that starts a
  board (`rg -l fingerprint tests/`).

## Moving files out while others edit them
- **Trap:** splitting files into another repo from a copy. **Showed up:** main changed `plugins/mast/tests/...`
  (ec07d2a) after the copy, and the copy failed on 3.9. **Rule:** re-sync moved files against main right before the
  merge (a verify that compares them), and run them on `/usr/bin/python3` too.
- **Trap:** moving a big table (the file map) while other tasks still write into it.
- **Showed up:** the move waited behind other merges, and each brought new rows into the old table. What still failed the merge batch: a temp folder
  without an owner. The new test took a base class from another test file, which made its folder shared code; `tests/test_tmp_leaks.py` refuses that,
  and `tests/premerge.py` does not run that file.
- **Now:** a script does the whole move and can run again (`tests/tools/filemap_split.py`, `--carry` for a branch's own rows), with a check that compares
  the words row by row (`--check REV`). Each join was a new run, no repair by hand.
- **Rule:** a move that has to wait is such a script, not a hand edit. A test that makes a temp folder uses `tests/tmp_owner.py`; who writes one, or takes
  a base class or helper from another test file, runs `tests/test_tmp_leaks.py` before the last candidate. A class that another test file imports
  is a shared helper: the folder it makes needs an owner (`tmp_owner.folder`), also when its own file never needed one.

## Bringing main into a worktree with no commit of its own
- **Rule:** the worker runs `git stash; git merge --ff-only main; git stash pop --index`. `task continue` refuses
  "nothing left for the worker" (`orch_tasks`) when no problem is open: `problem add` a catch-up problem whose verify
  checks `git merge-base --is-ancestor <main sha> HEAD` plus the touched tests. Main can move again while the task
  waits in the queue (`merge_conflict`): repeat, and enqueue right after the catch-up. `review_delta.own_base` keeps
  main's commits out of a fix round's changed-line count after such a catch-up.

## Verifies: timeout and anchoring (Mast / token audit split run)
- **Showed up:** two tasks' verifies (several test files, a plugin suite) took 144-180 s under load and hit the
  100 s `verify_timeout`. **Rule:** create such a task with `config <task> verify_timeout=600 --why ...`.
- **Showed up:** an over-broad `grep` in a verify made a worker contort its imports to satisfy it. **Rule:** verify
  behaviour, or an anchored pattern on the exact line.

## Orchestrator comms and arbiter run (10-11 Dec): ancestry tests pass only inside a job
- **Trap:** a security test about process ancestry or identity passes inside a worker job and fails outside.
- **Showed up:** `ps` fails in the worker sandbox (the gate fails closed), or the worker's own tagged Claude Code / beacon
  process sits above the test, so an ancestry check looked right. The orchestrator re-ran the tests outside any job and
  they failed.
- **Rule:** run ancestry / identity tests detached as well (`tests/detach.py`; the merge queue runs detached).
- **Trap (the opposite direction):** a CLI test that runs `cli.main` for `orch` commands passes in a worker job and is
  refused (exit 2) from a pane: identity comes from process ancestry, and from a pane `eureka_role.gate` answered
  UNSURE; `--as` alone did not help. **Rule:** such a test isolates HOME / `CCBRIDGE_HOME` like the `home` fixture in
  `tests/test_orch_msg.py` (the orchestrator re-runs verifies from its pane: that is where it showed up).

## Orchestrator comms: finding a job by environment or path string
- **Trap:** macOS `ps -E` shows no environment for platform binaries such as `/bin/sh`.
- **Showed up:** an ancestor's env was used to find a job; the shell in the chain showed none.
- **Rule:** find a job by the runner's command line or the job's session, never an ancestor's env; call `/bin/ps` by
  absolute path; never take a security root from the caller's env (`CCBRIDGE_HOME`); compare paths by (st_dev, st_ino),
  not strings.

## Orchestrator comms: a new board route needs a round-trip test
- **Trap:** fake-DOM tests pass while the real board drops a route.
- **Showed up:** the Log routes `all` / `app` were dropped by `board_model.js` `LOG_KEY_RE`; only a live board showed it.
- **Rule:** a new board route gets a `parseRoute` / `routeHash` round-trip test and a live check after merge.

## Orchestrator comms: a store contract shared by two parallel tasks
- **Trap:** producer and consumer tasks each guess the file layout.
- **Showed up:** the rotated message files were named `messages-<date>-N.jsonl` by one task and read differently by the other.
- **Rule:** a spec that splits producer and consumer states the full naming; the reviewer checks both sides.

## Parallel tasks adding to capped files and shared registries
- **Trap:** several tasks each add to a capped file (CLAUDE.md 12288 bytes, `config.py` 450 lines) and to the shared
  registries (`cli_parser.py`, `cli.py`, `config.py`).
- **Showed up:** conflicts at merge; every task was inside its own budget but not the sum.
- **Rule:** each spec gets its byte / line budget; expect a merge-main round (a staged `git merge --no-commit --no-ff main`
  checked by a verify).
- **Showed up (G-13, 11 Dec):** W3-T5's merge took `ccbridge/orch_board.py` to 453 lines (cap 450); the waiting W2-T5
  then failed its own line checks on main and needed a catch-up round. **Rule:** a task waiting in the queue re-checks
  the caps after main moves, before it merges.

## A Mac restart in the middle of a merge batch
- **Showed up:** the Mac restarted mid-batch; the next `tick` re-ran the batch, and interrupted review jobs were lost.
- **Rule:** let `tick` re-run the batch; resume interrupted review jobs with `task continue`.

## A change on a path every orchestrator command runs through
- **Trap:** `refuse_inside_worker` now runs `/bin/ps`; tests that mock `subprocess.run` (test_term_auth) broke, and only the
  merge queue's whole suite caught it.
- **Rule:** such a change also runs the tests that mock subprocess near it
  (`rg -l "subprocess\.(run|Popen)" tests/ | xargs rg -l "patch|Mock"`).

## A failed merge batch
- **Rule:** the queue's finish commit stays on the task branch; the worker merges main on top of it (no reset).

## Eureka chain REQ-33 -> REQ-37 -> REQ-38
- **Showed up:** REQ-33 (inconclusive) -> follow-up REQ-37 (reject) -> new REQ-38. The follow-up rule worked.
- **Rule:** a reject that still lists `next_arms` needs a new REQ: a follow-up of a reject is refused. REQ-38 changed the
  arbiter default on evidence (round-robin inside a level is the cost under load): `arbiter=priority` is aging 30 min +
  FIFO inside a level; `priority_rr` and `fifo` are opt-ins.

## Pane restore (10-11 Dec 2026)
- **A read path created state.** `termrecord`'s read and seed made `~/.ccbridge/term`, which broke
  `tests/test_eureka_tasks.py::EurekaPaneForcesWorktree` in the merge queue's whole suite (only the queue caught it).
  **Rule:** create the dir / lock only when writing; `test_pane_restore_record_reads_and_noop_edits_create_nothing`
  in `tests/test_pane_restore.py`.
- **Server-side fix, page never asked.** `termframe.last_frame` trimmed a stopped pane's replay, but the page opened
  no socket to a stopped pane, so the screen stayed empty; only a live look in Chrome caught it. **Rule:** `view()` in
  `ccbridge/web/term_conn.js` asks for the frame; `tests/test_term_stopped_view.py` (`test_stopped_view_frame_shown_without_start`).
  A UI fix gets a live look before its plan step closes.
- **Claude Code draws on the alternate screen.** A clean exit (SIGTERM at shutdown) leaves it, so a faithful replay
  ends on an empty main screen. `termframe.last_frame` therefore ends the replay on the last alternate-screen frame
  when only control follows the leave. **Limit:** a ring that lost the enter (262144 bytes, 256 KiB) is still
  trimmed at a trailing leave; a replay whose last leave is followed by printed text (a shell prompt, the restart
  separator) is left as is.
- **A pane test socket path must fit macOS's 103 bytes.** Long pytest tmp paths broke `tests/test_pane_restore.py`;
  it makes a short home (`tmp_owner.folder("ccbpr-", dir="/tmp")`).
  `tests/test_tmp_leaks.py` is red under a long `TMPDIR` for the same reason: run it with a short one before you look for a leak.
- **A filtered watch is still the pane's own watch.** After the 11 Dec 2026 restart pane 3 sat idle 40 min with its
  plan's job cut: its Monitor ran the skill's form `cd ~; ccbridge watch ... | grep --line-buffered -vE "..."; echo
  "watch ended"`, which `termscan.only_watch` called background work, so `intended.json` said `watch: false` and the
  restore sent no first message. **Rule:** `only_watch` accepts `cd DIR` with `&&` or `;`, one `[command ]grep
  --line-buffered` stage (one bare or double-quoted pattern, no `$`/backtick) and a trailing `; echo TEXT`, nothing
  else; an idle restored pane owning open tasks / plans (`termrecord.owns_open`) gets a wake-up message.
  `tests/test_watch_filtered_restore.py` (`filtered_watch`, `restore_owner_wake`).

## A task that edits `orchestrator_rules/` runs every test that reads those texts (G-13, 11 Dec)
- **Trap:** trimming `eureka.md` to its 8192-byte cap dropped text that tests pin word for word: the shared token rule
  (`tokens.md`, "or weaken review"; `tests/test_tokens_rule.py`, 2 tests) and "plain English for a reader who knows no
  internal ids" (`tests/test_log_rule_plain.py`).
- **Showed up:** W3-T8's verify ran only 3 rules test files; the orchestrator's own check caught the break.
- **Rule:** such a task runs every test that reads the texts:
  `grep -l 'eureka.md\|reference.md\|SKILL.md\|orchestrator_rules\|tokens.md' tests/*.py`; a trim keeps the token rule
  and the plain-log rule verbatim. Same rule as for CLAUDE.md: every test that reads its text.

## A tab or pane change breaks tests that pin the old layout (G-13, 11 Dec)
- **Trap:** W3-T7 added a board tab "Eureka" and removed Eureka from the Terminal tab.
- **Showed up:** merge batch b175 failed on two tab-order pins
  (`test_board_home_render.py::HomeRender::test_registry_only_repo_row_renders`,
  `test_log_tab_ui.py::test_log_tab_ui_board_tab_streams_and_text_only`); round 1 had broken pane-7 pins in
  `test_eureka_integration.py` and `test_term_layout_menu_restart.py`.
- **Rule:** a task that adds, moves or removes a tab or pane `rg`s `tests/` for the old tab list and pane strings and
  puts those tests in its write set and its verify.
- **Recurred** (12 Dec, the Overview tab): see "Overview tab run (plan P57" below.

## Check a limit live without changing the shared config (G-13, 11 Dec)
- **Trap:** lowering the global `eureka_max` to see the Eureka limit wait also holds back other orchestrators' Eurekas.
- **Rule:** call the read-only `eureka_sched.why(cfg, repo, owner)` in-process with a changed `cfg` and a fake owner;
  live pids stay as they are. With `eureka_max=2` it returned "limit (2/2 Eurekas of ccbridge)".

## Restart recovery run (10-11 Dec 2026)
- **A task that edits CLAUDE.md conflicts with every concurrent merge that touches it.** W2-T2 (t1211-001841) needed two
  extra merge rounds (main 0e6b88c, then 8ce993c). **Rule:** a CLAUDE.md change is one map-row edit, byte-neutral at the
  12288-byte cap; detail goes to `docs/ARCHITECTURE.md`; bring main in right before `merge enqueue`.
- **Check scripts count the wrong bytes.** `wc -c CLAUDE.md` in a wired worktree includes beacon's worker-rules block
  (16 KB) and fails. **Rule:** use `tests/test_claude_md.py` (size without the beacon block). Globbing every test that
  mentions CLAUDE.md (12 files) takes minutes and passes `verify_timeout` (100 s); the files that read CLAUDE.md are
  `test_claude_md`, `test_log_docs`, `test_log_orch_docs`, `test_orchestrator_rules_lean`.
- **A hook added to `tick` must not spawn a process.** W3-T5's recover hook read the boot time with `sysctl`; that broke
  `tests/test_board_subprocess_count.py` (11 > 10 calls), and only the merge queue's whole suite caught it.
  **Rule:** `bootinfo.boot_ts` reads `kern.boottime` with ctypes `sysctlbyname` (`bootinfo._ctypes_boottime`), the
  `sysctl` command only as a fallback; cached 60 s.
- **Recovery facts** (checked on main):
  - Lost jobs resume once per boot (`recover.py`, `recover_jobs.py`), trigger `auto: lost-after-restart`, capped by
    `recover_max_in_row`.
  - Recover and pane restore (`termrestore`) share one boot hold: boot.json `hold_until` / `held` / `go`.
  - The orphan rule (`orch_owner.orphaned`): app owner silent 60 min (`orphan_app_silence_min`); pane owner: host gone
    and slot silent 120 min (`orphan_pane_silence_min`); an owner last seen before this boot gets a grace of 45 min
    (`orphan_boot_grace_min`). These are REQ-35's interim values; re-measure planned ~18 Dec (idea I-7).
  - `plan adopt` works only inside the same repo, and the old owner's writes are then refused (`orch_adopt.py`).
    `plan next` sets the plan's next action.
- **An app-chat orchestrator needs an identity on every command.** One that ran ccbridge commands without
  `CCBRIDGE_ORCH` for 90 min saw its own plan listed as orphaned in boot.json's recover record (app 60 min, boot
  grace 45). **Rule:** `CCBRIDGE_ORCH=app:<name>` on EVERY command, and refresh `plan next` and `orch status --repo` at
  every check-in.
- **Observed on the real restart of 11 Dec 08:22:**
  - The merge queue re-ran the interrupted batch b172 from the start as b173 (the runner was gone after boot). The
    W2-T3 ff-gap path was not needed: the batch had not fast-forwarded.
  - Pane restore brought panes back one at a time and held the rest while the queue's whole suite ran ("a whole test
    suite runs"). The queue ran batch after batch, so at 09:31 (over an hour after the 08:22 restart) 7 of 9 panes
    were still pending. W5-T8 (merged, 2f98bf5, 11 Dec) makes the queue wait up to `mergeq_restore_wait_max_min` (20) before a
    new batch while a restore is pending. Eureka REQ-40 adopted the same rule (a 40 min cap gave the same numbers).
    Open: whether a fallback is needed (restore ignores the suite guard once the cap runs out), measured at the next
    real boots; and `term restore --go` does not lift the suite guard (handed to the stop-all / restart-all plan).
  - The interrupted job of t1211-062645 was continued by its restored owner pane at 09:12, before the recover pass was
    on main (merged 09:28). `ccbridge recover --dry-run` on main then said "nothing lost by the restart".
  - A real orphan showed on the board at once: plan t1206-162318 (mast G-10, owner `legacy-unknown`, silent 3 days).
- **A spec-overriding answer goes into spec.md too.** An independent reviewer sees only the spec and the diff, not the
  orchestrator's answer to a worker question. 11 Dec, W5-T8: the review flagged the `mergeq_restore_wait_max_min`
  DEFAULTS entry the orchestrator had asked for, an automatic round reverted it, and without it `config._load_user`
  refuses the key (every command exits). **Rule:** add a Round note (`ccbridge task round`) whenever an answer overrides the spec.

## Short names, Log tab Orchestrators, heads-ups (plan P49, 11 Dec 2026)
- **Heads-up false positives seen live.** A worktree holding a staged `git merge main` was reported as changing main's
  files (20 files, 3 real); a merged task kept being announced (55 files); two review copies "both change 423 files".
  **Rule:** a task's files are its own change against current main; closed tasks and review copies never collide.
- **`orch inbox` after `tick` in one shell call printed nothing useful** (the unread count was consumed with no visible
  text). **Rule:** run `orch inbox` alone (orchestrator skill, reference.md).
- **`task continue` on a task whose remaining problems are all `blocked`** starts a job that ends in 0 s.
  **Rule:** `ccbridge reopen <task> P<n> --why ...` first.
- **The merge queue reported a CLAUDE.md content conflict twice for one task** while parallel tasks added map rows
  (CLAUDE.md near its 12288-byte cap). **Rule:** new detail goes to `docs/ARCHITECTURE.md`; resolve by merging main.
- **A worker's merge of main kept a stale CLAUDE.md map row and appended duplicates** (12912 > 12288 bytes): the
  orchestrator's merged-main check passed, the merge queue failed. **Rule:** every merged-main verify includes
  `tests/test_claude_md.py`; a task that needs no CLAUDE.md change keeps main's file exactly.
- **Two tasks of one plan in one merge batch edited `web/board_dialog.js`:** the queue merged the first, reported a
  conflict for the second, which then merged main again keeping both. **Rule:** expect it, or give the file to one task.
- **Names.** Run `ccbridge names backfill` once after a store change (951 dossiers numbered in 0.27 s; a second run
  numbers 0). Never type "T5:" or "P3:" into a title (labels add the number). Settle a short plan title with
  `ccbridge rename` once the plan is settled (the pane is named after it).
- **A worker rewrote a machine-read line** (`<id>: all problems settled` became `T1 (no plan) [<id>] ...`) to lead with
  the short name: 10 tests broke, and orchestrators grep that phrase. **Rule:** machine-read phrases stay as they are;
  add names around them (a line prefix, or in parentheses after the phrase).
- **A table of free text in the Log tab broke short columns letter by letter** on a wide screen. **Rule:** short
  columns `nowrap`, long ones clamped with the full text on hover. A fake DOM cannot measure layout: a UI layout change
  gets a live look in Chrome.
- **Review rounds.** A later fix can legitimately change output a previous review demo pinned (the demo then prints
  DEFECT though the behaviour is right): note it and rely on the test that replaced it. A small low-severity fix on a
  risk path after two reviews: `ccbridge review skip <task> --why "..."`, not a third review. A demo drives the public
  entry point, not an internal function (a fix that stops using it turns the demo stale); a demo that must change is shown
  to print DEFECT on the review's snapshot and FIXED on the new code.
- **Orchestrators negotiated for real once the rule asked for replies:** another pane answered a collision heads-up
  first, proposed an order and messaged when its task merged.
- **Stop all / Restart all (P51, 11 Dec): five traps.**
  - A new web file broke the queue's whole suite: `web/control.js` was not in `tests/test_board_split.py`'s pinned file
    list (batch b204). **Rule:** an add-on file the board boots without goes in `ADDON_JS` (`tests/test_web_board.py`),
    with a test that the board still boots without it; a real board file keeps "boot needs every file".
  - `utmctl list` exits 0 even when macOS refuses Automation (OSStatus -1743); the error is on stderr, the VM list on
    stdout. **Rule:** match the error on stderr only, so a VM whose name holds the phrase is still listed and stopped
    (`stopall_vms.py`, `tests/test_stopall_tcc.py`). The line is non-fatal and names System Settings > Privacy &
    Security > Automation.
  - A warning the server computes must reach the page: the -1743 line was in the API result but `web/control.js`
    dropped it, so Ve would not see why the VMs did not stop (`test_control_dialog_warnings_shown`).
  - An integration test must fail when the real check is removed: the pane-start refusal under Stop all came from the
    test's own fake `termsess.start`, not the real lock check (`test_control_integration_stop_locks_restart_unlocks`).
  - Orphan handoff suggests only pane owners whose host is gone: an app chat survives a Mac restart
    (app:restart-recovery was listed orphaned at 09:28 while working), so app-chat and legacy owners are never
    suggested (`orch_handoff.py`, `tests/test_plan_handoff.py`).
- **Eureka pane names and short REQ titles (12 Dec 2026): five traps.**
  - Text derived from stored free text must be sanitized like the stored field. A REQ's title derives from its
    question (`req_titles.req_title`): a lone surrogate broke `/api/eureka.json`, a non-string question raised (500 in
    the panes API). **Rule:** a derived value accepts only a `str` and is made UTF-8 safe where it is built
    (`test_webeureka.py::TestDoc::test_garbled_fields_stay_valid_json`,
    `test_req_titles.py::test_req_title_old_non_string_question`).
  - `rename REQ-0` / `REQ-007` matched the REQ-id pattern in `cli_names.cmd_rename` but reached `update_req(None)`.
    **Rule:** a pattern that routes a command must be followed by the same validity check as the lookup
    (`req_titles.find_req` refuses "not a REQ id"; `test_req_title_old_rename_bad_number_refused`).
  - A new field on API objects (REQ `title`) broke tests that pin exact field sets
    (`test_webeureka.py` `assertEqual(set(r), {...})`, `test_web_eureka_tab.py`). **Rule:** before adding a field,
    `rg -n 'set\(' tests/test_webeureka.py tests/test_web_eureka_tab.py` and put the pinned sets in the write set.
  - Two parallel tasks with a fixed contract (here `derive_title`, `req_title`, `req_label`): the later task used a
    try-import of the first's module with a local fallback of the same shape; after the first merged, a round merged
    main (staged), dropped the fallback, and its verify checked: MERGE_HEAD contains the merged commit, no conflict
    markers, no fallback left. A fix round touching a risk path triggers a `--since-review` review.
  - An app chat named like its repo got the same Eureka name as the repo's shared Eureka
    (`eureka_names.owner_part`). **Rule:** two Eureka panes of one repo never share a name; a colliding app chat gets
    " (app)". Test every owner kind against the shared one.
- **End of the stopped-screens + safe Stop all run (12 Dec 2026): five traps.**
  - **A stopped pane's screen came out scattered:** Claude Code draws cursor-addressed frames for the pane's own size,
    and the replay ring was drawn into an xterm of another size. The ring now records the pane size with it
    (`termframe.Sizes`, state.json "sizes"; `ptyhost.py`) and the page resizes before writing on (`web/term_conn.js`
    `view()`). **Rule:** every path that draws a replay uses the recorded size, including a live attach that reaches
    the stopped branch (`webterm.bridge`), and a restart that seeds the new ring with the old replay keeps the old
    sizes, shifted by the cut (`Sizes.prelude`; review findings F1/F2 of that task). A new draw path needs a test with
    a size other than 80x24.
  - **Detached background work cannot be found by a tag or a path scan.** An env tag never reaches platform binaries
    (`ps -E` hides their env), `env -i` daemons or anything `launchctl submit` starts, and a path scan cannot tell
    ccbridge's launchd jobs from Ve's (REQ-44..46). Stop all now stops only labels a pane or worker newly loaded during
    a Bash call, known from a Pre/Post hook pair (`launchlog.py`: the label set before, the new ones after), and
    only those under a ccbridge path, submitted, or from a plist outside `~/Library/LaunchAgents`; path-only matches
    are listed, never stopped. **Rule:** recording at PreToolUse alone was forgeable (a command that never ran
    launchctl): record only what the PostToolUse diff shows. Known miss: a `submit` inside a script.
  - **A failed `ps` read as "gone".** `stopall_bg` must treat it as "could not look" (a process never ends because
    the look failed); recorded env for a restart is an allowlist (`ENV_KEEP`), stored 0600 and never served raw to the
    board; ccbridge's own processes are recognised exactly (`CCB_CMD`: `-m ccbridge`, or the command as program or
    script), never by a path argument that ends in `/ccbridge`.
  - **Safe Stop all:** locks at once, stops at the end of a turn, forced at `stopall_grace_min`; an expired deadline
    is acted on by status / tick / board poll, so no timer is needed. Tests must never kill, `launchctl` or start a
    detached driver: conftest's autouse fakes `_NoBackgroundOS` (for `stopall_bg.osl`) and `spawn_driver` (None) cover
    it. A new test file that reaches `stopall_*` without them is a bug; a test that wants real behaviour patches its
    own fake.
  - **Orchestrator.** A `ccbridge watch` piped through anything but the plain form `only_watch` accepts
    (`termscan._WATCH`: at most `| [command ]grep --line-buffered PATTERN` and `; echo TEXT`) counts as the watch to the
    pane-restart logic only when its text runs only helpers and its live subtree is the watch (`_tree_watch`, see the
    P56 group below); otherwise it is background work, blocks the restart and is not re-armed. Arm it unfiltered (skill
    section 4): a just-started watch whose python is not up yet is counted only by the text rule. An Eureka
    REQ chain that stays inconclusive twice, with next arms that need Ve's manual setup, may adopt the arm that settles
    the safety guardrail deterministically (0 false hits on Ve's own work), saying why in `req ack` (skill section 14).
- **Eureka panes after a Mac restart (P55, 12 Dec 2026): two traps.**
  - **A listed pane is not a live pane.** After the Mac restarts of 12 Dec (09:08, 09:21) ccbridge's shared Eureka
    (pane 7) stayed down about 3 h: the scheduler counted any Eureka with role.json and state.json
    (`eureka_ids.open_pids`) as live and never checked its host, and pane restore (`termrestore`, `intended.json`)
    covers panes 1-6 only. **Rule:** `eureka_sched._panes` asks `termsess.host_alive`; a dead one takes no slot and is
    reopened, but only after this boot's pane restore gates (`_restore_hold`: held, the hold window, or waiting, such as
    a boot loop until `term restore --go`); `ps` unsure (None) counts as running. Tests `*eureka_dead_host*`,
    `*eureka_boot_hold*` in `tests/test_eureka_sched.py`.
  - **`host_alive` is False for a recorded end too.** The first fix reopened any pane whose `host_alive` was False,
    which includes state `exited` / `stopped` (the agent exited at once, `/exit`, Stop all): a Eureka that exits at
    start was reopened every tick, a fresh session each time (review finding F1). **Rule:** only `state ==
    "running"` with the host gone (an unrecorded death: reboot, crash) is dead; a recorded end keeps its slot and is
    never retried. Test `test_eureka_exited_not_reopened_every_round`. Any new code that restarts panes from
    state.json must make the same split.
- **Running marker: a pane's watch by its process tree (P56, 12 Dec 2026): seven traps.**
  - **A text grammar for watch forms kept escaping.** The `only_watch` text grammar missed a new form of a pane's watch
    three times (the filtered Monitor form, the grouped `{ watch; echo; } | grep` form of the Eureka pane, then an
    until-loop that writes the watch to a file and greps it), each time the repo showed "running: pane in background".
    **Rule:** `scan` also counts a shell as the watch by its live process subtree (`_tree_watch`); forks of a shell
    (`/shell-snapshots/` under another) are part of it, never extra shells. Tests `-k watch_tree_counts`.
  - **The tree alone passed sleep-gapped work.** A loop that runs `make` between sleeps, next to a watch, looked like a
    watch while it slept (review finding). **Rule:** the shell text must also name no program but `ccbridge watch`, the
    short helpers and shell words (`_runs_only_helpers`), lexed quote-aware (`shlex`, `posix=False`) so a quoted `>` or
    a glued `;>` cannot hide the next command word (second review's finding). Tests `-k watch_tree_not`.
  - **The real watch has children.** The first tree rule called a watch with any child background work; the live watch
    runs short helpers of its own (beacon ledger reader `python -P -c ...`, a `(Python)` fork; 5 of 150 samples at 0.2 s
    on 12 Dec), so the marker still blinked after the merge. **Rule:** a watcher (`_WATCHER`, or `_LAUNCHER`: the
    `sh .../ccbridge watch` launcher before exec) owns its whole subtree, as the text rule always did (CLAUDE.md
    invariant: a pane's own watch never blocks its restart). Tests `-k watch_tree_counts_watch_children`,
    `-k watch_tree_not_launcher`.
  - **One live look is not a live check of a blinking state.** A single `scan` of the live panes passed while 3% of
    samples failed. **Rule:** check such a verdict live by sampling many times (e.g. 150 samples at 0.2 s) and count the
    bad ones; a checker run from a pane's Bash tool is itself a shell of that pane: leave its own ancestors out.
  - **A test stand-in that looks like the launcher races the new rule.** After `_LAUNCHER` counted
    `sh .../ccbridge watch` as the watch, `tests/test_term_restart.py` `test_auto_restart_watch_with_other_work_waits`
    failed 1 run in 3: its stand-in `bin/ccbridge` (`#!/bin/sh`, then `exec /bin/sleep 60`) IS that launcher for a few
    ms before its exec, so a check in that window saw the watch. Found by re-running touched tests three times, not by
    the review. **Rule:** a test that judges a pane holding a stand-in waits until every stand-in has exec'd
    (`start_with` waits on `watch.pids` and `ps`); widen such a window on purpose (a pause before the exec) to turn a
    rare race into a sure failure when checking a fix.
  - **An unreaped helper shows as `(name)`.** After the watch's children counted, live sampling still saw the Eureka
    pane's shell as background in 5 of 150 samples: its until-loop's `sleep 5` had exited but was not yet reaped, and
    macOS `ps` lists such a zombie with its argv replaced by `(sleep)`, which no helper pattern matched. **Rule:**
    `_tree_watch` judges a `(name)` entry by its bare name against the same helper list; an unknown `(name)` stays
    background work (fail closed). Tests `-k watch_tree_zombie`.
  - **Claude Code's own shell tools look like other programs.** After the zombie fix, live sampling still saw the
    Eureka pane as background in 3 of 300 samples: its until-loop's `grep ... | grep -q .` runs in forks of the shell,
    and Claude Code's shell snapshot defines `grep` as the Claude Code binary run with `ARGV0=ugrep`
    (`~/.local/share/claude/versions/<x.y.z>`); caught mid-exec, `ps` showed `(zsh)` -> `(2.1.346)`. **Rule:** a bare
    `(<the shell's own program>)` is a fork of the shell, its subtree judged by the same rule; a bare `(x.y.z)` with no
    child and `ugrep` are short helpers; a readable Claude Code command line stays background work. Review finding: that
    ugrep runs other programs with `--filter=EXT:CMD` (one per file, so between two runs it has no child), `-Q` /
    `--query`, `--view`, `--pager`: such a grep is background work in both the tree rule and the text rule
    (`_RUNS_PROG` in `termscan.py`). Tests `-k watch_tree_fork`.

## Token cost (P58, Dec 2026)
- **Where the money is** (API-equivalent, 28 Nov-12 Dec, 3,478 USD): implementation workers 50% (88% of it on opus; 73%
  of tasks were created without `--model`), orchestrator panes 28% (an average turn re-reads ~183k tokens; 38% of turns
  are above 200k), reviews 9%, 1-hour cache writes 33% of all USD. Always-loaded text is paid mostly at the cache-read
  price (~0.20 USD per million on opus): cutting it saves little. **Levers: model choice and pane context size.**
  Reports: `~/.ccbridge/reports/ccbridge/token-waste-1212/`.
- **Idle pane wakes** are spread over every `watch` line kind (907 notifications measured): filtering lines does not cut
  them, context size does (REQ-30). 23% were mechanics noise: "watch end" (114), usage text from bad `watch` arguments
  (53), "monitor expired" (44). Arm `watch` with valid arguments.
- **Prompt-cache TTL:** Claude Code on the subscription writes 1-hour cache; 5 minutes pays only for review jobs (REQ-50
  inconclusive for workers; REQ-51 adopted for reviews as config `review_prompt_cache_ttl`).
- **`review_need` counts the untracked outputs** of a read-only task (a 39 MB cache dir read as 126,564 changed lines):
  a read-only measurement task gets `review skip --why` and finishes `--no-commit`.
- **Repo notes longer than `termlaunch.OVERRIDE_MAX` are cut silently** at pane start (the end of the notes, the newest
  part, was never seen by panes). `ccbridge doctor` has a "repo notes" row: keep notes short.
- **No module-level `assert` in `ccbridge/contract.py`:** an edit of `orchestrator_rules/tokens.md` would make every
  ccbridge command fail at import. Pin text with tests instead.

## Overview tab run (plan P57, 12-13 Dec 2026)
- **Tab pins recurred.** The 11 Dec lesson ("A tab or pane change breaks tests that pin the old layout") existed, yet
  the new top-row tab "Overview" (T5) failed merge batch b279 on
  `test_board_home_render.py::HomeRender::test_registry_only_repo_row_renders` and
  `test_term_delete_dialog.py::TestDeleteDialogPage::test_delete_leaves_top_row_terminal_tab_without_count` (it reads
  `nav` child `[2]`). Four tests pin the nav list or a tab index in total (also `test_web_board.py`,
  `test_web_terminal.py`). **Rule:** before adding a top-row tab, run
  `rg -l '\$\("nav"\)|\["nav"\]' tests/` (finds those four plus `test_web_eureka_tab.py`, `test_log_tab_ui.py`,
  `test_overview_tab.py`), read each hit, and put them in the write set and the verify.
- **Merges are serial; each catch-up is a staged merge.** Main moved twice under T5 (the P60 batch merged first).
  **Rule:** `git merge --no-commit --no-ff main` in the worktree, re-test, check it with the catch-up script, only then
  re-enqueue (see "Bringing main into a worktree" above).
- **`| tail` in a verify masks the exit code** (the pipeline's status is `tail`'s). **Rule:** `set -o pipefail`, or write
  the output to a file and `tail` it after the command's own status check.
- **Relay security** (`overview_relay.py`): a relay counts as Ve's words only when it matches a verbatim whole turn,
  line or quote of Ve in the pane's transcript, once per turn. Residual risk: a same-uid script can forge a transcript
  or store line; `worker_sandbox.relay_rules` is the best-effort guard, `--mast` the OS boundary.
- **Claude Code Bash deny rules deny writes, never reads** of the dirs they guard: `worker_sandbox.relay_rules` lists
  write ops before a dir name, and its docstring says "writes only, reads stay allowed". A read-only protection needs
  `Read(...)` rules (as for the Terminal secrets dir) or `--mast`. **Rule:** state in a sandbox change which of read
  and write it denies.
- **A Mac restart leaves jobs `lost`;** `task continue` resumes them (see "A Mac restart in the middle of a merge
  batch").
- **CLAUDE.md byte budget:** a new module row is paid for by shortening neighbouring rows, never by deleting facts
  (`tests/test_claude_md.py`, cap 12,288 bytes).
- **`auto_round` applies finished reviews by itself** (`orch_auto._review`): the orchestrator does not also run
  `review apply` (exception: a review that ended `needs_orchestrator`, see above).
- **A review finding may need a file outside the write set.** The reviewer sees only spec + diff: answer the worker
  and add a Round note (`ccbridge task round`) naming the extra file.

## Orchestrators log readable (P60, 13 Dec 2026)
- **Trap:** names in a log change over time.
- **Showed up:** the Orchestrators view named senders with `names.owner_label`, the owner's CURRENT plan title, so old
  messages were relabelled whenever a pane started a new plan.
- **Rule:** senders and recipients use `logwho.stable_label` ("<repo> · pane N", "app chat · <name>", "Eureka · <repo>",
  "System" for automatic notices). The plan is the one owned AT SENDING time (`logwho.plan_at` / `_spans`: created..finished,
  split at the last `plan adopt`; a plan adopted twice leaves the middle owner blank, never a wrong plan).
- **Trap:** automatic notices drown the conversation.
- **Showed up:** 284 of 403 stored messages were `kind: "system"`; 207 of 270 threads held no message an orchestrator wrote.
- **Rule:** the default list shows only threads with at least one `kind: "msg"` (`logorch.query`); `notices=1` (API
  parameter) / the page toggle shows the rest; notices inside a thread are small grey "System:" lines (`logs.js`).
- **Trap:** a "plain words" lint matched the repo's own name.
- **Showed up:** `cli_orch.plain_warnings` flagged "the ccbridge repo ..." as a command line.
- **Rule:** match real subcommand names only; test plain sentences that contain the word ccbridge.
- **Trap:** a word cut on an already-cut title is dead code.
- **Showed up:** `names.label` cuts titles at `names.TITLE_MAX` (60) mid-word, so the heads-up word cut never ran.
- **Rule:** cut the raw title (`orch_headsup.Round.label`); test a title over 60 characters whose cut falls inside a word.
- **Trap:** re-running a task's verifies by hand from the digest.
- **Showed up:** `ccbridge digest --full` shows long verify commands shortened (a review's demo verify is ~600
  characters).
- **Rule:** read the full commands from the run's `ledger.db` (`nodes.verify_cmd`, opened read-only) and run each
  with `BEACON_CANDIDATE` set to the worktree.
- **Also from this run:** a CLI test for `orch` commands needs the isolated home of `tests/test_orch_msg.py` (the `home`
  fixture); see "Orchestrator comms and arbiter run" above.

## API billing (P59, Dec 2026)
- **Trap:** the API key in a child's environment.
- **Showed up:** `ANTHROPIC_API_KEY` in the env together with `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` made Claude Code print
  "Permission mode forced to default": a `-p` job could use no tool (an interactive pane would prompt).
- **Rule:** a key or token reaches Claude Code only as `apiKeyHelper` in the `--settings` the child already gets (a job on Linux:
  `cat` of its relay's token; an Eureka pane, macOS: the read command, `billing.key_helper`); no env var holds it (`billing.SCRUB_VAR` notes it). Tests
  `test_api_billing_bare_job_uses_helper`, `test_api_billing_eureka_pane_uses_helper`.
- **Trap:** the key somewhere it can leak.
- **Rule:** it lives only in the macOS Keychain (service `ccbridge-anthropic-api`), on Linux only encrypted by
  `systemd-creds --user` in one 0600 file (`apikey.py`; no systemd-creds of 256 or newer: no key); never in a plain file,
  argv, log, env, error text or board field. beacon's lighthouse reads `ANTHROPIC_API_KEY`, so a beacon job's supervisor must never hold it
  (beacon's own API roles stay off).
- **Trap:** untrusted work billed to the API.
- **Rule:** untrusted / Mast / lab / `--chrome` work never bills the API (`billing.check`, `Refused`). The worker Bash
  deny of the key's read commands (`worker_sandbox`) goes by command text: best effort; the OS boundaries are the box and Mast's sandbox.
- **Trap:** an internal `argparse.Namespace` built without a new CLI field.
- **Showed up:** `recover_jobs.py` and `stopall_parts.py` build the `Namespace` for `cmd_resume`; without `billing`
  the resume crashed. Only the whole suite caught it.
- **Rule:** every new CLI field goes into those Namespaces too (now `billing=None`); `test_stopall_bare_resume_billing`.
- **Trap:** a test that starts `runner.spawn_child` leaves its `ps` watch thread running.
- **Showed up:** `test_board_subprocess_count` failed or passed depending on test order (extra `ps` calls).
- **Rule:** stop the watch thread in a `finally` / cleanup (see the `finally` in `tests/test_api_billing.py`).
- **Trap:** a second `--settings` replaces the pane's deny rules (review F1).
- **Rule:** `billing.with_helper` finds `--settings VALUE` and `--settings=VALUE`, edits the last one, and returns None
  (the caller refuses) for a non-inline (file) or valueless one; test both forms.

### Orchestrator mechanics (P59)
- **zsh:** it does not word-split `$VAR`; a test list in a variable passes as one word. Use an array (`T=(a b); pytest "${T[@]}"`).
- **Bisecting batch:** `merge enqueue` is refused while the task is still in a bisecting batch; wait for its `merge_failed`, then enqueue.
- **Both pythons:** a check that runs `python3` and `/usr/bin/python3` needs `verify_timeout` of about 900.
- **`review new`** has no `--no-ab`; do not pass it.

## Overview tab fixes (P62, Dec 2026)
- **Trap:** a tab grid with `min-height:calc(100vh - ...)` grows with its content.
- **Showed up:** the Overview tab's 50 events stretched the grid to 3622 px and the pane's xterm with it (prompt 3500 px down).
- **Rule:** fixed `height:calc(100vh - 140px)` like `.term` in `ccbridge/web/board.css`, `min-height:0` on grid / flex
  children, side columns `overflow-y:auto`. Test: `tests/test_overview_tab.py` `OverviewLayout`. `.eureka` in
  `ccbridge/web/eureka_tab.css` still uses `min-height` (not changed).
- **Trap:** a new pane kind the role gate does not know.
- **Showed up:** `eureka_role._pane_role_owner` took the Overview pane dir for an unknown pane = UNSURE Eureka, so
  `overview watch` was refused (exit 2) and the refusal text told the pane to delete pane dirs.
- **Rule:** recognise it by dir name with its own allow-list `OVERVIEW_OK` (reads, log, overview, orch talk, plan
  priority); `require` / `own` refuse it. The first fix made it a full Factory; the independent review caught it (F1).
  Tests: `tests/test_overview_pane_host.py`.
- **Orchestrator, zsh:** an unquoted `$T` holding several test files is ONE argument: pytest "no tests ran", silently.
  Pass the files literally or `${=T}`.
- **Orchestrator, stuck pane:** a live pane stuck on its own question after a fix: restart it with the board's pane Restart
  button (in-page question, no JS dialog); it resumes and re-arms its watch. Never answer its question for Ve.

## Phone remote (P64, 14 Dec 2026)
Gone since 26 Dec 2026: the board on a phone, and with it every way to the board but the app. The traps stay true.
- **Trap:** `ccbridge/config.py` sits at its 450-line cap.
- **Showed up:** two parallel tasks each added config keys (`remote_host`; `ntfy_topic` / `ntfy_server` / `keep_awake`),
  pushed it to 455 lines and the merge queue went red (batch b308).
- **Rule:** a task adding config keys keeps `config.py` net zero lines (pack keys onto existing lines) and merges main in
  before queueing. Test: `tests/test_orch_headsup.py::test_hook_config_py_line_cap_and_env_table_unchanged`.
- **Trap:** a background push outliving the merge runner.
- **Showed up:** ntfy posts run in a daemon thread; the runner's `execv` onto new code runs no `atexit`, so a pending
  push was lost (review finding on T3).
- **Rule:** `ntfy.drain()` before the runner exits or `execv`s (`ccbridge/mergeq.py`, the restart branch; `ntfy.py`
  also registers it with `atexit`). Any new thread or push in `mergeq*.py` is drained the same way.
- **Trap:** a test running a real loop or a real `caffeinate`.
- **Showed up:** a test through `termnotify.start_loop` with real collaborators, or a real spawn, left processes behind
  (review finding F3 on T3).
- **Rule:** inject fakes: `start_loop(every=0.01, notifier=, idle=, awake=, closed=)` as in `tests/test_termidle.py`;
  `keepawake.Round(popen=, is_busy=, want=, clock=, pid=)` with a fake popen and clock as in `tests/macos/test_keepawake.py`;
  `ntfy._open` patched in `tests/test_ntfy.py`.
- **Trap:** Tailscale Serve and the `Host` header.
- **Showed up:** `Host` (config `remote_host`) is the only signal telling a remote request from a loopback one
  (`webremote.classify`). If Serve ever stops preserving it, every remote request is refused (403, fails closed).
- **Rule:** keep it fail-closed; never loosen `classify` to "no Host match = loopback". The Devices panel and
  `/api/term/devices` are loopback only (`webremote.devices_api`), so a phone can never approve itself.
- **Trap:** a list read started before an action repaints the old state.
- **Showed up:** in the Devices panel, a GET begun before Approve / Revoke could answer last and bring the old list back
  (review F1 on T4).
- **Rule:** guard reads with a sequence number (`seq` in `ccbridge/web/devices.js`; only the newest answer paints).
  Test: `tests/test_web_devices.py::test_stale_read_after_action_ignored`.
- **Trap:** live checks at phone width.
- **Showed up:** Claude in Chrome's `resize_window` did not shrink a window (innerWidth stayed 1680), and the board
  cannot be put in an iframe (frame blocked).
- **Rule:** from the page, `window.open(url, name, "popup,width=390,height=844")` gives a phone-width viewport for JS checks.
- **Trap:** the WebSocket `101` status line.
- **Showed up:** `http.server`'s `BaseHTTPRequestHandler` writes its `protocol_version` ("HTTP/1.0") into the status
  line. Chrome on loopback accepted "HTTP/1.0 101"; iPhone Safari through Tailscale Serve (which relays the status line)
  refused it, so phone panes showed "connection lost, reconnecting in 15s".
- **Rule:** the 101 goes out as HTTP/1.1 (`ccbridge/webterm.py` `websocket`; test `tests/test_remote_ws.py`). Loopback
  Chrome is no proof for the phone path: check a WebSocket change through Serve on a real phone.
- **Trap:** `tailscale serve --bg` blocks.
- **Showed up:** while the tailnet admin has not enabled Serve / HTTPS it prints a login.tailscale.com link and waits;
  `ccbridge remote setup` used to wait 60 s and swallow the link.
- **Rule:** `cli_remote.run_serve` reads output as it arrives, prints the link and kills the child (tests named
  `enable_link` in `tests/test_remote_cli.py`).
- **Trap:** a phone layout judged from a desktop window.
- **Showed up:** feedback from the real device: tabs collapse into one dropdown button beside the title on narrow
  screens; the Terminal repo list is never a small inner scroll box (Ve thought repos were missing); the special keys sit
  behind a "⌨" toggle, closed by default.
- **Rule:** keep those three. Tests `phone_nav_menu`, `phone_repo_list`, `phone_keys_toggle` in `tests/test_web_mobile.py`.
- **Trap:** a design change mid-task that a running job never sees.
- **Showed up:** a job gets `spec.md` in its prompt when it starts (`orch_tasks.py`, `beacon_prompt(..., t.read("spec.md"))`);
  editing the file later changes nothing for the running job.
- **Rule:** add a Round note (`ccbridge task round`) and restart the job (stop, then `task continue --note`).


## REQ background runs (P63, Dec 2026)
- **Trap:** asking another agent to unblock a pane's approval.
- **Showed up:** Claude Code's auto-mode check in a Eureka pane blocked `launchctl submit` (a persistence action); a
  Factory's message "Ve allows it" never counted, because only the user's own typing in THAT session approves.
- **Rule:** long runs go through `ccbridge req bg start|list|pause|resume|stop` (`orch_reqbg.py`); the REQ's owner pauses /
  resumes them from its own pane on Ve's word (skill ccbridge-orchestrate, reference.md 14). Never relay an approval.
- **Trap:** a detached process escapes every ancestry gate.
- **Showed up:** `refuse_inside_worker` and `eureka_role.caller_role_owner` judge by ancestry; a double fork + `setsid`
  + `env -i` leaves no link, and the child read as "factory".
- **Rule:** what ccbridge starts detached for an agent is CONFINED, not only marked: `reqbg_proc` runs ARGV under
  `sandbox-exec`, and `confined()` makes `refuse_inside_worker` refuse inside it. Tests: `test_escape_*` in `tests/test_req_bg.py`.
- **Trap:** closing a macOS sandbox with a deny-list.
- **Showed up:** review found escapes through LaunchServices (`open` of an app the run wrote) and planted startup code
  (`~/.zshrc`, Python `usercustomize`). Also `connect()` to a unix socket is `network-outbound`, not `file-read*`, so a
  run could type into a pane through its PTY host socket.
- **Rule:** an allow-list for writes; deny app launch, AppleEvents, cron, `launchctl`, and `(remote unix-socket)`
  except DNS / syslog (`reqbg_proc` profile, `UNIX_OK`). A new sandbox rule states which of read / write / network it covers.
- **Trap:** a read-only or hidden folder taken for a closed unix socket on Linux (bubblewrap).
- **Showed up:** `connect()` works on a read-only mount; IBus listens in `~/.cache`; abstract names belong to the network
  namespace, which a run shares; a datagram `socketpair()` can be pointed at another socket; io_uring passes seccomp.
- **Rule:** refuse the socket family by seccomp (`reqbg_bwrap.bpf`), hide `/run` as the second lock. bwrap covers only what
  exists at the start: make a missing secret folder first. Tests: `test_bwrap_escape_*`.
- **Trap:** a pid-reuse test or demo that starts the stand-in process at once.
- **Showed up:** `ps` start times have 1-second resolution; a stand-in started within the same second matched the
  original's pid + start identity (review demo F3 flaked 4 of 5).
- **Rule:** start the stand-in more than 1 s after the original (or set a different start, as `tests/test_req_bg.py` does for
  pid reuse).
- **Trap (not fixed):** `tests/test_exit_code.py::TestExitCodeMapping::test_exit_code_operation_failed_is_1` fails (2 != 1)
  only when pytest runs inside an orchestrator pane; it passes detached and in the merge queue. No single env var
  causes it. Run it detached (`~/.ccbridge/briefs/checks/oc1210-detached-pytest.py`).

## Overview report-only run (P65, 14 Dec 2026)

- **Trap:** a shared Stop hook that checks "did the message ask Ve something" in a pane that cannot ask.
- **Showed up:** the Overview pane runs with `--disallowedTools AskUserQuestion` (`overview_pane.NO_TOOLS`), yet the shared
  Stop hook's ask check forced a "No question for Ve." trailer on every message.
- **Now:** per-pane hook exceptions key on started.json "pane" (`"ov"`, `eureka_ids.OVERVIEW`) in `termhook.py`: the
  Overview never asks, so the hook never blocks it. Test: `tests/test_termhook_ask.py::test_overview_stop_hook_never_blocks`.
- **Trap:** a rule "end the turn with no text at all".
- **Showed up:** Claude Code cannot end a turn silently: after a turn with no text it injects "Your previous response had
  no visible output. Please continue...", which produced junk messages.
- **Now:** the Overview pane keeps ONE `ccbridge overview watch --once` running with the Bash tool's `run_in_background`
  (not Monitor: no 30-minute expiry wakes). When that command exits, Claude Code re-invokes the session, so the exit
  wakes the pane; a wake with nothing new replies only `·`. Tests: `test_watch_once_*` in `tests/test_overview_watch.py`
  and `test_watch_once_rules` in `tests/test_overview_pane.py` (no "no text at all" in any rules text).
- **Trap:** a resumed session copies habits from its own history.
- **Showed up:** the old "No question for Ve." trailer and plan ids came back after the rules changed (live, 14 Dec
  20:23), even with the old text banned explicitly, because they were in the resumed conversation's history.
- **Now:** a rules-change restart of the Overview pane starts a NEW conversation (`termrestart.restart` mode "new": no
  handoff, no fork), plus the explicit ban (`Never write "No question for Ve."` in `overview_pane.py` and `overview.md`;
  `test_watch_once_rules`). Tests: `test_rules_restart_fresh_*` in `tests/test_term_restart.py`,
  `test_rules_restart_fresh_argv` in `tests/test_overview_pane.py`.
- **Trap:** the orchestrators' own notes reaching Ve.
- **Showed up:** a plan's `next:` note (ids, queue positions) is orchestrator-internal, yet the feed still carries it
  (`next` in the plans' cards, `orch_owner.next_text`); copied into an update it reads as junk.
- **Now:** the rule is in the pane's rules text (`overview_pane.py`): never copy a plan's `next:`
  note, ids, queue positions or hashes into an update; the feed is NOT filtered for it.
- **Trap:** growing files at their cap.
- **Showed up:** `orch_comm.py` and `termhook.py` are both at the 450-line cap.
- **Now:** a change there must be line-neutral (check `wc -l` before and after).
- **Trap:** reading a failed merge batch after a Mac reboot as a bug.
- **Showed up:** a reboot (14 Dec 15:33) killed merge batch b307; the queue runner restarted by itself and re-ran it.
- **Now:** after a reboot, look at the queue (`ccbridge merge status`) before re-enqueueing; the rerun needs nothing from you.
- **Trap:** a fix that applies only on the next rules change.
- **Showed up:** after the new-conversation restart merged, the running Overview conversation kept its old style, and the tab
  Restart and close + open both resumed it, so nothing could give it a new conversation.
- **Now:** the Restart (page and `ccbridge overview restart`) starts a new conversation; tests named
  `restart_new_conversation` in `tests/test_overview_pane.py`.

## Cheaper wakes (P66, 15 Dec 2026)

- **Trap:** waking panes with a Claude Code Monitor around `ccbridge watch`.
- **Showed up:** about 563 Monitor expiry notices across panes since 14 Dec (the 30-minute cap), each a paid turn. The
  old watch also kept "already printed" only in memory, so every re-arm replayed handled events.
- **Now:** ONE `ccbridge watch --once` in the Bash tool's `run_in_background`, re-run after each wake. The cursor is kept
  per pane and conversation in `ccbridge/watch_cursor.py` (`~/.ccbridge/watch/<sha>.json`). Tests:
  `tests/test_watch_cursor.py`. The orchestrator rules, the orchestrate skill, Eureka's rules and the `termrestart`
  re-arm text say so (`rg -n "watch --once"`).
- **Trap:** a cursor key that does not name the occurrence.
- **Showed up:** a candidate rejected and proposed again while no watch ran was never printed again.
- **Now:** the key names the occurrence; the general rule is in "A re-armed `ccbridge watch` repeats what was already
  handled". Pinned by `test_cursor_candidate_proposed_again_while_no_watch_runs_prints` and
  `test_cursor_candidate_gone_then_proposed_again_prints`.
- **Trap:** keying the cursor on the pane host alone.
- **Showed up:** `/clear` starts a new conversation on the same host, which then inherited the old one's cursor.
- **Now:** the cursor keys on the Claude Code session id (`sid`) that the SessionStart hook records
  (`ccbridge/termhook.py`). Test: `TestRestart::test_restart_clear_in_same_host_is_a_new_conversation`.
- **Rule:** the Overview wakes only on Ve's three kinds ("việc cần mình, sự cố, update giai đoạn đã hoàn thành gì"):
  needs-Ve and SEVERE items wake at once; completed stages (plan finished, step closed, milestone) are batched (config
  `overview_batch_min`); every other update stays in the feed for when Ve asks. The Overview never asks the repos; they
  send. New log kinds `needs-ve` and `milestone`; `ccbridge overview --new` prints exactly the events the
  watch's last wake covered. Tests:
  `tests/test_overview_wake.py`.
- **Trap:** log text reaching a pane unquoted.
- **Showed up:** needs-ve / milestone messages first reached the Overview raw.
- **Now:** quoted, capped and stripped like every other free text in the feed (`test_kind_log_message_quoted`).
- **Trap:** reading only the tail of a day's log for wake lines.
- **Showed up:** a needs-ve line inside the 24 h window dropped out once 256 KiB more was logged that day.
- **Now:** the whole day is read (each day file of the window, up to config `log_max_day_bytes`; `ccbridge/overview_logs.py`), so it is kept (`test_kind_log_line_kept_behind_large_tail`).
- **Trap:** growing a module at the 450-line cap.
- **Showed up:** `overview_feed.py` was at the cap.
- **Now:** the log kinds went into the new sibling `overview_logs.py`; the CLAUDE.md row was paid byte-neutral by
  trimming its "## Test" line.
- **Trap:** reading the first watch of a new conversation as a replay.
- **Showed up:** live check 15 Dec 03:10 after a rules-change restart: 5 lines, all still open (a task waiting for its
  merge, repo-wide REQ / goal items), no done history.
- **Now:** that is correct. Repo-wide REQ / goal items go to every Factory pane of that repo by design
  (`ccbridge/cli_watch.py`, the function documented as "Which REQ / goal items a `watch --task / --plan` prints"): act
  only on those you own.

## Eureka asks its orchestrator, iPhone swipe, cheaper watch (P67, 15 Dec 2026)

- **Rule (Ve):** Eureka talks only to its orchestrator. Panes that never ask Ve start with `--disallowedTools`
  `termlaunch.NO_TOOLS` (Eureka, Overview). The Stop hook sends a turn that asks back once to `req ask`
  (`termhook.EUREKA_REASON`). Tests: `tests/test_eureka_asks_orch.py`.
- **Trap:** hiding a state from one reader only.
- **Showed up:** a Eureka question no longer notified Ve but still counted in the board's tab title.
- **Now:** one predicate, `termwait.for_ve`, decides for every reader (the tab count, the notification, the idle check).
- **Trap:** the permission prompts of per-owner Eureka panes (`e:<owner>`) never reached Ve.
- **Showed up:** a filter accepted only numeric pane ids.
- **Now:** a filter over panes handles both id forms (an int, or `e:<owner>`; see `termwait.all_waiting`).
- **Trap:** trimming a rules file to fit its byte cap lost a rule ("Only the arm differs." in `eureka.md`).
- **Showed up:** the independent review caught it, not the trim.
- **Now:** after a trim, compare old and new text sentence by sentence.
- **Trap:** xterm.js 6 gives no touch scroll while the program has mouse tracking on.
- **Now:** `ccbridge/web/term_touch.js` turns a vertical swipe into `wheel` events on xterm's own path, so there is no
  second encoder of mouse reports. Test: `tests/test_web_touch_scroll.py` (fake DOM, headless). Checked in desktop
  Chrome with synthetic touch only; iOS Safari was not tested by us.
- **Trap:** a `ccbridge watch` started by a script outlived it.
- **Showed up:** 8 orphans at about 17 % of a core each (measured then, not re-measured for this note).
- **Now:** a watch ends when its starter died (`watch_round.Starter`). Not detected: a starter already gone before
  Python is up (parent 1 from the start).
- **Trap:** the cost of one watch round grew with panes x tasks.
- **Showed up:** `ps` calls fell from 373 to 4 a round and JSON reads from 43,261 to 3,478 (measured live, old code against new, same home); CPU per round about 3.4 s to 1.5-1.9 s.
- **Now:** `ccbridge/watch_round.py`: a few `ps` calls (4 measured) and one read per changed file a round. Whatever DECIDES (worker guard,
  locks, kills) looks afresh (`anew()` / `fresh()`). `tests/test_watch_round_cost.py` pins the counts.
- **Trap:** a test run cut off from outside (timeout, stop) can leave its detached test board server running (idle,
  about 0 % CPU).
- **Now:** find it with `ps -E`: it shows `PYTEST_CURRENT_TEST` and a `ccbridge-test-*` home; stop only that one.

## Eureka panes live like workers (P68, 16 Dec 2026)

- **Rule (Ve):** one REQ, one conversation. A pane is released when its REQ ends (`ccbridge/eureka_release.py`) or
  sleeps (`ccbridge/eureka_sleep.py`) and closes once its turn has ended and nothing else runs there, after 600 s
  (`IDLE_CLOSE`) even if something does. The next REQ gets a fresh Eureka.
- **Trap:** taking "the newest REQ that ended" as the sign that a pane is done.
- **Showed up:** in review, not in a test: a pane still working another REQ counted as released, right after the upgrade
  (an old pane had worked REQ after REQ) or after it rejected a queued REQ.
- **Now:** never released while its owner has a REQ in work (one that sleeps does not count;
  `test_not_released_while_another_req_is_working`). Rule: a change of who closes what is tested with the state the OLD
  version leaves behind.
- **Trap:** an alarm's quiet period renewed by every failed attempt hides the alarm for ever.
- **Showed up:** in review: while a close kept failing, `req:nopane` and `req:untaken` never came.
- **Now:** both quiet periods end by themselves: `note_close` stops renewing once the pane's host is gone,
  `handing_over` has a time limit (`test_alarms_return_when_the_close_keeps_failing`).
- **Trap:** waking on events only. A background run that dies (reboot, SIGKILL) writes no event.
- **Showed up:** in review: a sleeping REQ was not woken by such a run.
- **Now:** `present` also looks for runs that are gone (`test_a_run_that_is_gone_wakes`). A failed `ps` is "could not
  look" and does not count as gone. Without `--until` a REQ wakes after 24 h at the latest; with it, at that time.
- **Trap:** taking the list of what was "seen" when the REQ falls asleep.
- **Showed up:** in review: an event between the question and the sleep was swallowed.
- **Now:** for `req ask --handoff-file` it is taken when the question is asked (`test_an_event_after_the_ask_wakes`).
- **Trap:** counting a job that waits for the usage limit as an event.
- **Showed up:** in review: it would open a fresh Eureka with nothing to do.
- **Now:** `usage:` signals wake nothing; the job resumes by itself (`test_a_usage_limit_wait_wakes_nothing`).
- **Trap:** keeping a byte cap by blurring rules.
- **Showed up:** `eureka.md` lost or blurred sentences three times in a row to stay under 8,192 bytes.
- **Now:** its cap is 9,216 (`EUREKA_MAX`). Rule: when a trim costs meaning, raise the cap and say why; about 250 cached
  tokens are cheaper than a lost rule.
- **Trap:** a background loop of your own (`sleep 60` in a script) makes a pane look busy for as long as it runs.
- **Showed up:** live on 15 Dec all three open Eureka panes kept such a waiting loop.
- **Now:** meanwhile the pane gets no rules restart, and released it closes only by the 600 s fallback
  (`test_a_leftover_loop_holds_the_pane_at_most_idle_close`). Rule: end own loops before `req sleep` / `req result`;
  what must go on runs as `req bg`.
  Cause: an owner's Eureka (no `whoami` address) got no on-disk `watch --once` memory, so watches repeated old lines
  and agents wrote filter loops. On 16 Dec REQ-53's pane closed only by the fallback, ~600 s after its result.
  Cured twice: `watch_cursor.owner_eureka` gives it a cursor
  (`test_owner_eureka_prints_only_new_lines_until_a_new_conversation`), and `req result|fail|reject|sleep` name the
  leftover commands (`test_leftover_command_named_when_its_req_ends`). Rule: when agents build the same
  workaround twice, look for what the tool does not give them.
- **Trap:** a memory of what was said that fails together with its file.
- **Showed up:** in review: with a full disk the watch printed an error line instead of the event.
- **Now:** `File.claim` answers that round from memory (`test_owner_eureka_cursor_write_failure_still_prints`): a repeat
  is cheaper than a lost event.
- **Trap:** a generated check that fails because of its interpreter looks like a good "fails on the base" check:
  `review apply` ran named tests with the system `python3`, which cannot collect them in a repo with its own venv, so
  no candidate could pass. Now the check picks the interpreter when it runs (`test_rl_repo_python_own_environment`).

## The board says what a REQ is doing (P70, 17 Dec 2026)
- **Trap:** a view the board polls, measured only on the tests' small home.
- **Showed up:** the Eureka tab's new marks called `tasks.all_tasks()`: fine in tests, but 75 -> about 1,200 ms per poll
  on the real home (over 1,000 task dirs). The orchestrator's timing found it before the merge, not a test.
- **Now:** `req_live.py` reads only the tasks a sleeping REQ lists; `test_live_cost_no_all_tasks_one_scan_for_several_owners`
  fails if `all_tasks` is called. Rule: time a polled view on the real home (read only), old code against new, before merge.
- **Trap:** `id(obj)` as a cache stamp: a freed object's address can come back for a new one, so a changed file could
  look unchanged.
- **Now:** `req_plan.py` numbers each read (`_serial`); `test_req_plan_kept_markers_do_not_depend_on_addresses`.
- **Trap:** one state word for two facts: "waiting" meant "asleep on purpose until a date" and "waiting for a pane",
  even while a worker ran. Ve asked about it three times in one day.
- **Now:** four marks (working / queued / waiting / asleep); "could not look" is never shown as asleep. Rule: a status
  word says what happens next and when.
- **Trap:** a changed output line of a command. The new `req new` output broke `tests/test_eureka_cli.py`, which was not
  among the touched files. Rule: run every test that calls the command (`rg -l`), not only the touched files.
- **Review demos:** a demo that patches an internal function goes stale; see "Review rounds." above.

## Pause, and work held while a game is open (P72, 17 Dec 2026)
- **Trap:** work that a restart brings back by itself, without asking why it stopped. After a reset the recovery and
  the merge queue started again while Ve was playing: they knew only Stop all.
- **Now:** every start path asks `pause.line()`; the table in `docs/ARCHITECTURE.md` "Pause" lists each one
  (`test_start_paths_recover_waits_also_by_hand`, `test_start_paths_merge_queues_but_no_batch`).
- **Trap:** a switch with two directions, tested only one click at a time.
- **Showed up:** `pause off` during a `pause on` lost a job for good. The first review found it; 45 green tests had not.
- **Now:** `pause-on.lock`: `off`, Restart all and a second `on` wait for a whole `on`
  (`test_pause_off_while_pause_on_still_stops`, `test_restart_all_waits_for_a_pause_under_way`).
- **Trap:** a list of things to bring back, with no decision for a kill at each line between "listed", "stopped",
  "started" and "dropped". Two reviews found five such cases.
- **Now:** each has a test: `test_pause_off_after_a_cut_off_pause_on`, `test_pause_off_req_run_whose_stop_was_cut_off`,
  `test_pause_off_before_the_merge_runner_looked_again`, `test_pause_off_crash_after_a_detached_start`,
  `test_restart_all_cut_off_leaves_one_list`. Rule: for a list, ask "killed here, what happens?" at every line.
- **Trap:** "everything that starts work" forgot the button that restarts everything.
- **Showed up:** Restart all during the hold started background work.
- **Now:** under a hold it starts panes and VMs only; the rest joins the pause's list
  (`test_restart_all_under_an_app_hold_starts_no_background_work`).
- **Trap:** a stand-in program for a live test, copied from a system binary (`/bin/sleep`): macOS kills the copy
  (exit 137), so the test "showed" that detection failed.
- **Now:** compile a three-line C program instead (a loop that sleeps) and run that.
- **Trap:** queueing several tasks for one merge run and expecting one batch.
- **Now:** the first `merge enqueue` starts the repo's runner at once, and `take` fills a batch from what is queued at
  that moment: the first task runs alone, the ones enqueued after it wait for the next batch (up to `merge_batch`).
  While paused or held no runner starts, so tasks queued then do go into one batch afterwards.
- **Trap:** text of the rules, the skill and the docs is also pinned by tests in the plugin repos, which only the merge run
  executes. **Now:** when such text changes, run them: `CCBRIDGE_SRC=<tree> python3 -m pytest -q tests` in `~/ccbridge-tokaudit` (and `~/ccbridge-mast`).

## A start that nobody told
- **Showed up (18 Dec 2026):** after a Mac restart Ve opened a repo inside the restore's hold window; the page's start
  resumed the pane with no message (only a stop writes `rearm.json`), the restore then found it "already running", and
  the orchestrator slept 20 hours with no `ccbridge watch`.
- **Rule:** every path that starts a pane which the Mac's restart ended asks `termrecord.catch_up`, before
  `termsess.start` deletes the pane's files. Two paths that can win the same race need one rule, not two.
- **Trap:** a message handed to a start that fails is lost with the files that start deleted: it stays owed
  (`termrecord.start_owing`) until a host runs. That host may come up after the start gave up: compare its times.
- **Trap:** a file in the pane's dir is the pane's to write: a named pipe hangs a plain `open`, deep JSON raises
  `RecursionError`. Read it as `termrecord._left` does (regular file, no block, a few KB, any parsing error = {}).
- **Trap:** an armed `watch --once` ends as it prints a message: look for it before `orch msg` sends, not after.

## Linux: an empty `/proc/<pid>/environ` is not yet "no environment"
- **Showed up (20 Dec 2026):** one failure in a whole container run: no kill tag for a child that had one. `Popen`
  returns before the kernel has recorded where the new program's environment lies; until then (under 1 ms, about 1 read
  in 100 right after `Popen`) the file is empty without an error, and the directory rule would have killed the process.
- **Rule:** `procenv` believes an empty file only when it stays empty; `env_start` / `env_end` in `/proc/<pid>/stat` are 0
  in the middle of an exec, equal and not 0 for a program without an environment. A test's fake process needs a `stat`.

## Linux: two looks that come too early in a test
- **Showed up (20 Dec 2026):** whole container runs beside other work failed now and then; `ccbridge/` was right both times.
- **Trap:** `Popen` is a vfork: on a busy machine it returns while the child is still the parent's program, with the
  parent's environment. **Now:** `started(pid, program)` (`tests/test_linux_real.py`, by `/proc/<pid>/exe`), then look.
- **Trap:** a file rewritten in place with the same size within one tick of Linux's file clock (1-10 ms) keeps its mtime, so
  a cache rightly sees no change. **Now:** write as ccbridge does (new file, `os.replace`), or `term_helpers.rewrite`.
- **Trap:** "this GET creates no file": the first `ps` of a boot writes `boot.json` there. Call `bootinfo.clock_shift()` first.

## Linux: what a throw-away container hides about the suite
- **Showed up (20 Dec 2026):** the first suite runs on a Kali machine in use left `~/.ccbridge/boot.json` and a history folder
  in the user's Trash, and built an image with the docker installed there.
- **Trap:** a test without a home of its own writes to the user's: any `ps` may record the boot, a delete moves the repo's
  history to the Trash, and a child without HOME takes the home of the password file. **Now:** conftest's
  `_no_real_boot_json`; a test that deletes sets HOME and `XDG_DATA_HOME`; `TestSuite` (`tests/test_linux_real.py`).
- **Trap:** that guard's first version compared with the wrong value and refused nothing. **Rule:** see a guard refuse (its
  test fails with the guard off), and look at the real home after a run.
- **Trap:** a fake first on PATH does not hide the real program from a test that leaves the fake out. **Now:** `system_path`
  (`tests/test_run_linux_script.py`), a PATH without docker.
- **Trap:** a test that runs `watch --plan` (it starts the board) on the default port finds Ve's own board on the Mac; where
  none runs it leaves one there. **Now:** `tests/board_http.py`'s `allow_board` (the last entry of this file).

## Containers, a loaded model and a game (P73, P75, Dec 2026)
- **Trap: a test container without a network.** Every board a test starts runs `recover`, which waits up to 10 minutes for
  the network (`recover_net_wait_s`); these processes pile up, fill the memory, and the suite looks hung. **Now:**
  `tests/run_linux.sh` keeps `--network none` and adds `--add-host api.anthropic.com:127.0.0.1`: the check
  (`bootinfo.net_ok`) is only a DNS lookup, so it says yes at once. Nothing listens there.
- **Trap: `colima start` starts more than your container.** Containers with a restart policy such as `unless-stopped` come
  up with it: on 20 Dec another project's did. **Rule:** after `colima start` look at `docker ps` and at
  `curl -s localhost:11434/api/ps` (is a model loaded in Ollama?). `colima stop` ends those containers too: ask their owner.
- **Trap: a loaded model plus a game is too much for 16 GB.** 20 Dec: 5-8 % memory free when the game opened beside an idle
  12B model; 3 minutes later the Mac was reset with the power button. The model is the SUSPECTED cause, not a proven one.
  **Now:** `pause_ollama.py` unloads the models when a game opens or a pause begins (config `pause_unload_models`); tests:
  `test_begin_game_unloads_every_model_once_one_line_each`, `test_begin_pause_on_starts_a_round_and_waits_for_nothing`.
- **Trap: a limit that counts what ccbridge itself cut off.** A pause used up a REQ's session budget, and its job could not
  start again (P74). **Now:** `jobtokens.mark_cut` notes the cut session in the job's `meta.json` (a pause, Stop all, a Mac
  restart), `jobtokens.tally` leaves it out of the sessions; its dollars still count. Any other end counts as before
  (`tests/test_req_cut_sessions.py`: `test_pause_cut_session_not_counted_its_dollars_are`).
- **Trap: no way out of the merge queue.** `ccbridge merge` had `enqueue` and `status`, nothing that takes a task out; on
  20 Dec an entry was removed by hand under the queue's lock. **Now:** `merge dequeue <task>` (its owner, before its batch
  begins). **Rule:** still `merge enqueue` only when the suite may start at once: the first one starts the runner.
- **Trap: a check that says no without saying why.** A `verify:` made of `grep -q` ended a candidate with exit 1 and no
  output; the worker could only ask. **Rule:** every part of a verify prints what it misses. The skill
  `ccbridge-orchestrate` says it where it shows the form: "print why it fails".

## "Each role loads only its own rules" (plan P6, 25 Dec 2026)
- **Trap:** a finding about `.claude/rules/*` under `review apply`: its demo gets a copy of the tree without `.claude`
  (`orch_review.RSYNC`), so it cannot be reproduced there. **Rule:** check such a finding by hand.
- **Trap:** a new state file: three merges were stopped by it. **Rule:** a new state file needs a row in the store inventory
  (`docs/design/STORE.md` section 1) and, with fate `table`, its module in a step of the migration (section 5):
  `tests/test_store_inventory.py`, `tests/test_store_schema.py`.
- **Trap:** a changed rule or worker text, or a deleted name, with only the touched test files run.
- **Showed up:** the queue's whole suite caught seven such tests.
- **Rule:** run every test that names the sentence, file or function (`rg -l` in `tests/`).
- **Showed up again (26 Dec 2026):** a new mark on every task (`allow_passing`) broke a test that compares the exact
  `extra` of `task new` (`test_api_billing_choice_task_new_stores_the_choice`): the named tests were green, the queue's whole
  suite was red. So after a change to a CLI module, run every test file that names it, not only those of its area.
- **Trap:** a verify by the orchestrator that guesses: `ccbridge rules step X` without `--node` asks for the caller's own
  role (`cli_rules._own_node`), so a correct tree failed it.
- **Rule:** use only words, files and options that the spec names, and run it once in thought on the author's tree.
- **Trap:** `task new --small` for a change to a file at its line cap (`config.py`: 449 of 450 lines).
- **Rule:** say so in `--do`.
- **Measured:** with lean starts (config `lean_starts`) a worker's first request fell from 43,756 to about 30,000 tokens.
  Our rule texts run at about 2.7 characters per token, not 4 (`docs/token-costs.md`): do not size them by 4.
- **Trap:** a shell command that greps without a file reads standard input and can hang. **Rule:** add `< /dev/null`.
- **Trap:** a script a non-interactive shell starts with `&` (also under `nohup`) ignores SIGINT, so a test of that signal
  fails in it. **Rule:** start it with `setsid -f`.
- **Trap:** this repository is public, and the machine's name got into `CLAUDE.md` through a task's own spec.
- **Showed up:** only the scan before the push caught it.
- **Now:** `test_public_text_names_no_machine` fails on this machine's name or home path in a tracked text file; the scan
  of outgoing commits stays the orchestrator's. **Rule:** a spec names no machine.

## A red batch that the worker could have seen (25 Dec 2026)
- **Trap:** a worker runs only the tests related to its change, and a guard that looks at the whole repository (a table of
  files, a line cap, a size limit of a document, a quoted rule text) is not one of them. Main moves on meanwhile.
- **Showed up:** 13 of 42 batches merged nothing: 4 conflicts with main, 9 red suites; at least 5 of the 9 were such
  guards, 2 were tests that fail under load. A batch takes about 3 minutes, but each miss also costs a round:
  orchestrator, worker, verify, queue again.
- **Now:** `tests/premerge.py` tries the merge and runs the guards on its result in seconds; `merge enqueue` refuses a sure
  conflict at once. Both and the queue's short run read one list, `mergeq_guards.GUARDS`.
- **Rule:** a new test that looks at the whole repository goes into that list, if it is fast and stable. Not for a test
  that fails only under load: no such check finds it.

## Typing through an input method, and a held Backspace (25 Dec 2026)

- **Trap:** xterm.js (6.0.0 and 6.1.0-beta.340) reads input-method text back from its hidden textarea in a timer, as
  `newValue.replace(oldValue, "")`. A rewritten word ("tiêng" -> "tiếng,") sends the whole textarea.
- **Showed up:** a long line pasted at a comma. Also, on Linux xterm puts a mouse selection into that textarea: the next
  composed word was lost; and on a busy page a space overtook its word.
- **Now:** `imeInput` in `term_base.js` keeps what the program has and sends the difference at once.
- **Trap:** synthetic events were not what the browser does. ibus-unikey sends no keydown 229 on Wayland, only compositions;
  a selection put into the textarea ends a composition with no `compositionend`. The first fix passed the synthetic cases
  and sent a flood of DELs with the real input method.
- **Trap:** xterm sends the clipboard at `paste` but does not cancel the event, so Chrome then puts the text into the
  textarea too (`input`, `insertFromPaste`). `imeInput` sent that as typed: every paste went out twice, the second time
  outside the paste brackets, where a shell runs the lines. The test's synthetic `ClipboardEvent` has no default action.
- **Now:** such an `input` counts as sent; `test_term_ime_real_paste_arrives_once` pastes with a real key
  (`chrome_page.live`). **Rule:** a listener on browser events is tested with real input, not only with synthetic events.
- **Trap:** the fix took `insertFromDrop` for the same case, but xterm has no drop handling: the text was lost, and the next
  composed word sent a DEL for each dropped character. **Now:** `imeInput` takes the drop itself and sends it as a paste.
  **Rule:** measure each event kind on its own before it joins a rule ("xterm sends this itself").
- **Rule:** record the real events first: `gnome-shell --headless` with its own HOME, XDG_RUNTIME_DIR and session bus (also
  as the system bus, or it follows the desktop's login session), keys through mutter's RemoteDesktop D-Bus interface.
- **Not reproduced in Chrome:** deleting that goes on after Backspace is released. Chrome, the WebSocket and the PTY host
  keep no backlog, and an idle Claude Code (one DEL per 30 ms for 2 s, up to 3000 characters, long history) did 68 of 68 and was
  quiet 3 to 14 ms after the release. Not measured: Claude Code while it answers, or with its event loop blocked.
- **Trap:** a made-up program that needs 50 ms per key did go on for 1.0 s, and was taken for the cause. The fix counted one
  output as the answer to one key; Claude Code draws once for several, so it lost up to two thirds of the repeats.
- **Now:** `holdBack` in `term_keys.js` is only a guard against a stalled pane: with no output at all, at most 16 repeats in
  2 s. A program that draws each key slower than the repeat still keeps its backlog.
- **Rule:** a stand-in shows what could happen, not what did: measure the program of the report before you name the cause.
- **Trap:** all of the above was measured in Chrome, but the report came from the desktop app, which is WebKitGTK. **Rule:**
  ask which window the user has, and reproduce there first.
- **Trap (WebKitGTK):** it writes a space at the end of the textarea as U+00A0 and makes it a space again when text follows.
  xterm's `replace(oldValue, "")` then finds nothing: part of the line again at nearly every comma or full stop, all of it
  for a comma after a space. The first fix sent that U+00A0 to the program, and a DEL before each next word.
  **Now:** `val` in `imeInput`.
- **Trap:** turning every U+00A0 of the textarea into a space also changed the ones an input method really commits ("10 km"
  with a fixed space). **Rule:** the event's own text says which one it is.
- **Trap (WebKitGTK):** its window process hands the page one key at a time and keeps the rest. GTK had the release after
  1 ms, but a busy page (load, 4K) still got up to 27 Backspaces in the next 1.6 s. No script can see those keys, so
  `holdBack` could not help. **Now:** the window (`too_fast` in `deskapp_win.py`) drops a repeat while two are on their way.
- **Trap:** a script sent after a key (`evaluate_javascript`) is not queued behind the keys that wait: as an answer it came
  too early after fast typing (1.7 s again). The page must answer from its own keydown (`TAKEN_JS`).
- **Trap:** mouse events made by a script do not end a composition as a real click does: text seemed lost in WebKitGTK only
  because of that. The lab moves a real pointer (mutter's `NotifyPointerMotionRelative`).
- **Trap (WebKitGTK, 26 Dec 2026):** after a held Backspace the next space was lost. xterm's textarea is `white-space: nowrap`: a
  space at its end that a script wrote ("là " after a deletion) goes when text is put after it. The next word then sent a DEL
  that no key asked for, and a typed space was never sent. **Now:** `imeInput` sets `white-space: pre`.
- **Trap (Wayland):** Space pressed before Backspace is up: the input method takes the Space, GTK does not see it and goes on
  repeating Backspace, which deleted that space. **Now:** `holdBack` drops repeats once another key or its text came.
- **Trap:** two listeners on one element: `stopPropagation` does not keep an event from the second. `imeInput` took a dropped repeat
  for the end of the word: "việt " typed over the hold came out as "v". **Now:** `mount` puts `holdBack` on before the adapter,
  and it calls `stopImmediatePropagation`. Only a key pressed while Backspace is down ends a hold: in Chrome a hold that starts in
  an open word has no keydown for its press, only repeats.
- **Rule:** let the hold end inside a word, after a word and after a space, and overlap the keys as fast hands do, with a
  space and with a letter: 24 of 24 runs passed without the last two.

## A page load that starts may never arrive (26 Dec 2026)
- **Trap:** the app's window ended the panes' streams at WebKit's `STARTED`. A load that is given up (an outside link clicked, or
  `window.stop()`, while the board is slow) sends `STARTED` and `FINISHED` but no `COMMITTED`: the old page stays.
- **Showed up:** its panes were dead and still said "open", so nothing connected again and typed text was lost without a word.
- **Rule:** what belongs to a page ends at `COMMITTED` or at a crash; test each reload also with a slow answer and given up.

## A fake answered what WebKit does not (26 Dec 2026)
- **Trap:** the window put the reason of a failed load into a response header and read it back in the policy handler. WebKitGTK
  2.52 returns `None` from `get_http_headers()` for its own schemes, so the failure page never named the reason. The tests were green: their
  fake had headers.
- **Rule:** a fake of WebKit gives back only what the real one was seen to give; look once in the real window (a private
  Broadway display is enough) before a value goes through WebKit and back.
- **Trap:** a path that is not UTF-8 is a text with lone surrogates in Python. `quote()` and GTK's `set_text` raise on it, and an
  error raised while an error is reported leaves the user without either.

## "No connection", checked before the click that makes one (26 Dec 2026)
- **What happened:** the app's window was recorded as holding no TCP connection. The same record held one, in a later check: WebKit
  connects to the host of a link as it is clicked, also when the policy handler then sends the link to the browser.
- **Rule:** take a "never" check after every step that could break it, print the rows of each check, and read them before you write
  the sentence. Sampling misses short ones: a preloaded library that logs `connect`, `sendto` and `getaddrinfo` does not.
- **Trap:** a headless GNOME session used for an hour of test windows had changed its input method (`ibus-engine-simple`), so
  Vietnamese typing failed there with the old code too. Compare with the old code in the same session, then with a new session.
  The failure looks the same (raw Telex keys, no composition, in any window) when the session's `ibus` engine is `xkb:us::eng`,
  when the engine or `ibus-daemon` has died; GNOME does not put it back. Write down `ibus engine` before and after each phrase;
  `ibus engine Unikey` mends the session. Not found: what had switched it there. Holding the engine
  or `ibus-daemon` still for 6 to 30 s at the session's start does not,
  nor does age: a second session was right in 56 of 56 phrases up to 68 minutes, old and new window in turn.

## Main moves on while its merge is still staged (26 Dec 2026)
- **Trap:** a worker's worktree holds a staged merge of main that nobody has committed, and main gets a commit the work needs.
  `git merge main` refuses ("You have not concluded your merge"), and a worker may neither commit nor abort.
- **Rule:** write the working state as a tree through an index of its own (`GIT_INDEX_FILE`), merge the trees with
  `git merge-tree --write-tree --merge-base=<the main merged before> TREE main`, put the result into the worktree and the index, and
  let the worktree's `MERGE_HEAD` name the new main. Keep the old index and a patch until `git diff --cached main` shows your work alone.

## A real finding recorded as not reproduced (25 Dec 2026)
- **Trap:** `review apply` ran a reviewer's demo with ccbridge's own checkout on `PYTHONPATH`
  (`bin/ccbridge` puts it there), while the demo sets `PYTHONPATH` only when none is set: it found
  no pytest and printed no `DEFECT`; it could also have imported main's code instead of the tree
  under review.
- **Showed up:** two real findings of medium severity were recorded as `not reproduced`; run by
  hand on the same tree both printed `DEFECT`.
- **Now:** `orch_review.run_demo` runs a demo in `runner.child_env()`; test
  `test_review_demo_env_without_ccbridges_checkout`.
- **Again (1 Jan 2027):** a full `/tmp` (the copy failed) and a copy without the tracked `.claude/` files lost findings the same
  way. **Now:** only a `FIXED` line says "no defect", everything else is `undecided`; the copy lies on the disk (`demo_room`).
- **Rule:** a finding that was not reproduced is run once by hand before it is dropped.

## A clean-up that must outlive its job cannot run in the job's unit (26 Dec 2026)
- **Trap:** a hard kill of a job's systemd unit takes every process in it along, also the one that was to remove the job's containers.
- **Now:** the server of the broker of `ccbridge test` gets a scope of its own.
- **Rule:** what cleans up after a job runs outside the job's unit; test it by killing the whole unit.

## A test id with a space cannot be run again alone (26 Dec 2026)
- **Trap:** a reader of pytest's `FAILED` lines that stops at the first space cuts an id like `x[unit stopped]`, and the re-run finds no test (the merge queue's did, 26 Dec 2026).
- **Rule:** parameter values with spaces get `ids=` without any.

## A broker's socket in the box, and its server's data (2026-12-25)
- **What happened:** the socket was a mount of its own in the box, so nobody could remove it. The folder around it was no mount: a job renamed
  the folder and could have put its own socket at the old path. **Now:** the folder is the mount, read-only, and its parent is one, too.
  **Rule:** for "cannot be replaced" try to rename every folder of the path, not only the file.
- **Trap:** `os.memfd_create` is missing in a Python built against an old glibc (uv's 3.9), also on a new Linux. A child's stdin carries data as well.
- **Trap:** a name used only in a `finally` (`_unlink`, defined in another module) failed there without a word, as the server's stderr is
  /dev/null; only the tests that count what is left saw it.
- **What happened:** the broker's server ignored SIGTERM while it cleaned up; a run it was just starting inherited that through exec, could not
  be ended, and its container outlived the job. **Now:** a handler that does nothing, which exec resets to the default.
  **Rule:** `SIG_IGN` is inherited by every program started after it, by any thread: use an empty handler where a child may still start.

## A lock file that is unlinked guards nothing for who opened it before (25 Dec 2026)
- **Trap:** a runner opened `<job>.lock`, then locked it. In between another runner's sweep found the lock free, removed
  the folder and unlinked the file: the first one held a lock on a file without a name, and later sweeps could not see it.
- **Showed up:** `bwrap: Can't find source path .../ccbridge-box/<job>`, now and then, when test files ran side by side.
- **Rule:** after the lock compare the open file with the one at the path (`box_login._locked`), in the starter and in the
  sweeper; touch what the lock guards only after that. Simplest: never unlink a lock file.

## A stand-in package without `__init__.py` loses to PYTHONPATH (26 Dec 2026)
- **Trap:** a test ran `python -m ccbridge` in a folder with a fake `ccbridge/__main__.py` only. That is a namespace
  package: a real `ccbridge` anywhere later on the path wins over it, though the folder comes first.
- **Showed up:** green by hand; in the merge queue, which sets PYTHONPATH, the real `watch --once` started, never printed
  the awaited line, and the read without a limit held the queue for 900 s.
- **Rule:** a stand-in package has an `__init__.py` and an environment without `PYTHON*`; a wait for a child's output has a
  bound that ends the child. Run such a test once with PYTHONPATH naming a checkout.

## Merge by rule: from hand-out to merge in under an hour (26 Dec 2026)
- **Trap:** a faked ledger state had a shape the real one never has. `merge_rule` took `integrity` for a fault text; the real
  one is a list, `[True, "ok (n events)"]`, so every task was refused while the tests were green.
- **Now:** `test_merge_rule_reads_the_ledgers_real_integrity_answer` takes the answer from the fake beacon's ledger code.
  **Rule:** before a gate is switched on, ask it about real tasks, read only.
- **Trap:** `HOME=$tmp PATH=$HOME/venvs/... cmd` on one line: bash has replaced `HOME` when it expands `PATH`, so the venv is
  gone ("No module named pytest"). **Rule:** put the path into a variable first.
- **Trap:** a test helper that took "the latest" task (`tasks.resolve()` without an id). Ids begin with the second, so two
  of one second sort by their title.
- **Showed up:** green alone, red in a queue batch: another task's work did not merge.
- **Now:** `only_new_task(before)`, defined in `tests/test_tasks.py` and used by `tests/test_problem_cmds.py`.
  **Rule:** compare the ids before and after.
- **Trap:** a task was enqueued before its review. A batch that has begun cannot be dequeued (`orch_merge.dequeue`), and
  `merge enqueue` by hand only warns about a missing review.
- **Showed up:** only the fix round that had begun kept the work off main: the queue refuses a running task.
- **Rule:** before every `merge enqueue`, look in `tick` for `review needed` or `fix round needs review`.
- **Trap:** a step was recorded as done by an effect that somebody else can cause too: the way back to the worker took any
  newer job for its own start.
- **Now:** it asks for its own mark, `pid` or its problem in the ledger (`next_back._go`, `_found`;
  `test_queue_sends_back_by_hand_continue_before_the_problem`). **Rule:** after a crash or a wait, know your own act by
  your own mark, never by "something has changed".
- **Trap:** a merge without a conflict can still be wrong. Main gave the queue's folder its own function (`mergeq.folder_of`;
  `name_of` is the config's name) and added `orch_person.mine`; a module that only the branch had still did it the old way.
- **Now:** `test_queue_sends_back_in_a_second_clone`, `test_queue_sends_back_never_another_persons_task`. **Rule:** after
  merging main, look in the files that only your branch has for callers of what main changed.

## A refusal before the body was read, over a Unix socket (26 Dec 2026)
- **Trap:** a server that answers 401 or 413 without reading the body closes at once. Over TCP the client's write mostly still
  succeeds; over a Unix socket it breaks (`BrokenPipeError`), though the answer already waits to be read.
- **Showed up:** one test of 1,700, once in several runs, after the tests' HTTP client moved from the port to the socket.
- **Rule:** a client of the socket ignores a broken write and reads the answer (`boardsock.request`,
  `board_http.BoardConnection.send`); no answer there is the error. Test it with a body larger than the socket's buffer.

## A relay that holds the API key for a worker (26 Dec 2026)
- **Trap:** a copy of a secret in the box, as the login has one. That copy ends by itself; an API key does not, and a worker with a
  network could carry it away. **Rule:** a lasting key stays with a process outside the box; the worker gets a token of its job.
- **Trap:** another base address alone makes Claude Code treat the server as a foreign gateway and leave features out. **Rule:** compare
  its requests at a fake API, direct and through the new way, before you build on it, and again after its updates.
- **Trap:** the process that holds the key belongs to the same user, so `/proc/<pid>/mem` is open to the worker without a box.
  **Rule:** `PR_SET_DUMPABLE` 0 before the key is read; refuse to start when that fails.
- **Trap:** an answer that broke off has no last usage count, so a worker that hangs up would hide its cost. **Rule:** price it by its
  length, and by the request's when no count came; end the request at the API as well.
- **Trap:** a money limit that looks only at what has been spent: 60 requests sent at once all passed under $10 and cost $134. **Rule:**
  what is under way holds the most it can cost, and a new request passes only while there is room for it (`Meter`). The refusal for want
  of room is one that is tried again; only the reached ceiling is final.
- **Trap:** whoever fits at the moment passes: three subagents with small requests kept a large one of the main session out for all its
  tries. **Rule:** a wait for a shared amount is a line, oldest first, and one who is told to try again keeps its place for a short time.
- **Trap:** the counts on top of a `usage` are not all that is billed: an advisor's and a compaction's tokens stand only in `iterations`.
  **Rule:** read the billing part of the documentation for each field, and price what the request may switch on, not only what is usual.
- **Trap:** a server that answers with an error and closes before it read the body: the client loses the answer. **Rule:** half close, read
  the rest for a bounded time, then close (`Handler.refuse`).
- **Rule:** a process that must not outlive its starter reads a pipe from it: the pipe's end comes also after SIGKILL.

## Tests that started a board without asking (26 Dec 2026)
- **Trap:** `req new`, `plan new`, `graph`, a task's start and the watch make sure that this home's board runs. In a test home
  with the default port, the user's own board answered there ("other code: left alone"), so no test ever started one.
- **Showed up:** when each home got its own socket, the merge queue's suite ended with "a process left running" for 11
  tests that had passed. On the old code with the default port free, one board is left as well.
- **Now:** the suite's shim (`tests/childshim/usercustomize.py`) refuses the start in the test process and in every child;
  a test that wants a board calls `board_http.allow_board`, which also ends it.
  **Rule:** a suite that is green only while the user's own program runs is not hermetic: run it once without that program.

## A selection in xterm.js that vanished by itself (26 Dec 2026)
- **Trap:** xterm.js counts a mouse report as the user's input, and input ends the selection. With mode 1003 on, the first
  hover after a drag cleared the highlight. It also clears it, and ends a drag under way, at every DECSET of a mouse mode,
  even one that is already on; a program may send those at any time.
- **Trap:** the selection is a place, not a text: after the program printed there, the copy was the new text.
- **Trap:** the first repair played the press again after every `CSI ? h/l`, also for a hidden cursor. xterm starts an
  interval timer at each press, so every frame during a drag left one running, and after a scroll the press hit other text.
- **Now:** `web/term_select.js` keeps the text of the release, puts the highlight back after a hover, and keeps xterm from
  ending a drag at a mouse mode, so nothing is played again.
- **Rule:** a test of a selection moves the mouse, prints over it and sets the modes again before it copies, and prints
  whole frames (cursor, synchronized output, a scroll) while the button is down. In
  `Input.dispatchMouseEvent` a `mouseMoved` with `button="left"` is a drag; a hover needs `button="none"`.

## A test that passed only while its process was dying (26 Dec 2026)
- **Trap:** a detached process of a test had no way to the store's client. It gave up a moment after its start, and the test was
  green when it looked before that. It read like a race of `ps`, and so did "gone", "0 rows" and "started twice".
- **Showed up:** 11 of 64 runs red under load, with four different errors; the reason stood in the process's own `err.log`.
- **Now:** `store_both.runs_find_the_client`. **Rule:** when a process is "gone", read its own log first; a test waits for the first
  output of what it started before it takes something away from it.
- **Trap:** a time limit on a real stop (4 s) to prove "the server is not waited for". **Rule:** count the waits in the process itself
  (`sitecustomize.WAITS_ENV`); a clock measures the machine's load.

## A long task and its own texts (26 Dec 2026)
- **Trap:** an answer that changed the task was given to the worker only as a message. **Showed up:** its context was compacted, the
  answer was gone, and it went on by the old text. **Rule:** an answer that changes the specification goes into `spec.md` as well.
- **Trap:** a design got a new round at its end, while a sentence of an old round still said the opposite; the next worker read the
  old one. **Rule:** correct or delete the sentence that is no longer true, do not only add the new one.
- **Trap:** a task that touches many files keeps losing its place in the merge queue: each time main has moved, and it merges and
  tests again. **Rule:** it asks the orchestrator for a slot, and the others wait for that one merge.

## A shared /tmp runs out of inodes, not of bytes (26 Dec 2026)
- **Trap:** clean-up in an exit handler only. SIGTERM and SIGKILL skip it, and a stopped job is an everyday thing here.
- **Showed up:** /tmp (a tmpfs) had no inode left, and a merge suite failed with 148 "No space left on device"; folders of
  killed test runs, of pytest and hand-named scratch folders held them. pytest frees a killed run's folder only after 3 days.
- **Rule:** a temporary folder records its owner (pid, start time, pid namespace), and the next run removes a dead owner's
  (`tests/tmp_owner.py`: `folder`, `remove`). From another pid namespace every owner looks dead: that means "unknown", keep.
- **Rule:** remove a folder only after the processes that write into it have ended: a stopped server can write into a folder
  that `rmtree` is just emptying. A command that outlived its killed test even made the swept folder again, without its record,
  so it stayed for good: the sweep ends what carries the dead run's marker, and a folder still in use is emptied and keeps its record.
- **Trap:** `tempfile.gettempdir()` to ask how full /tmp is: it writes a trial file, and on a full /tmp it answers /var/tmp.

## A new known hold has a second place (26 Dec 2026)
- **Trap:** a hold added to `resources.WELL_KNOWN` only. `health.unchecked` then lists it as a hold without a check, and `doctor`
  shows a line for it. **Rule:** a hold that needs no check (this machine's own screen) also goes into `NO_CHECK_NEEDED` in
  `ccbridge/health.py`; any other one gets a check there. `tests/test_hold_health.py` has the list.

## A default in the tree is what an older running program uses (26 Dec 2026)
- **Trap:** a new mode was made the default in the tree's script, and the merge queue was to say "the old way" itself. But the queue's
  runner is main's code: it did not know the switch yet, started the script of the new tree, and the new default took effect at once.
- **Showed up:** the queue ran in a mode that nobody had switched on.
- **Now:** `CCBRIDGE_SUITE_TMP` unset or empty means `shared` in `tests/run_suite.sh`, and the queue says `shared` too
  (`mergeq_patch.run_suite`); tests `test_suite_tmp_switch_unset_means_shared`, `test_suite_tmp_switch_of_the_merge_queue_is_shared`.
- **Rule:** a new mode is off by default until the code that starts it is on main; the default changes in a later task.

## Containers and a private /tmp: other files, other pids (26 Dec 2026)
Beside "A shared /tmp runs out of inodes, not of bytes" (above); the private one: `docs/ARCHITECTURE.md`, "The suite's private /tmp".
- **Trap:** a made-up small process number in a test. It met a real process inside the suite's own pid namespace: a fake
  `sshd` had the number 30, and the unfaked `procenv.hidden(30)` asked about whoever had it. **Rule:** made-up numbers
  lie above 2**22 (`N` in `tests/test_askq_ui.py`), and what is not faked is never asked about them.
- **Trap:** a test mounts a folder of `tmp_path` into a real container. The Docker daemon looks a bind path up in the machine's own /tmp,
  not in the suite's: the mount fails, or the daemon makes an empty folder there, as root.
- **Rule:** a folder for a real container comes from `tests/disk_dir.py` (`folder`, in /var/tmp, with a sweep of its own).
- **Trap:** a container's label names its owner by pid. In another pid namespace that number means nothing or somebody else, so a sweep
  takes a live run's container for a dead one's, or the other way round.
- **Rule:** the label names the namespace too (`proctree.pid_space`, `store_cluster.owner_label`), and a sweep judges only its own
  namespace's (`testenv.sweep`, `store_cluster.owner_gone`). Then nobody inside is left to clean when the namespace ends: something outside
  does it (`suite_tmp.cleaner`).
- **Trap:** tests that skip without Docker (`tests/test_testenv_live.py`, `test_store_bench.py`, `test_store_bench_leftover.py`,
  `test_store_schema.py`). The worker and two reviewers had no Docker and saw "skipped"; only the merge queue saw the failed mounts.
- **Rule:** when a change touches where tests keep files, the orchestrator runs these live tests before it enqueues, with
  `CCBRIDGE_SUITE_TMP=private` and with `shared`, and looks at `-rs`: a skipped test has shown nothing.

## A stop that bash forgets (26 Dec 2026)
- **Trap:** `wait` in a trap. A stop to the whole group ended a part of the suite while the script stood in `wait PID`. bash 5.3 had
  fetched the part's end from the kernel and jumped out of that `wait` for the trap before it noted it (`waitchld`), so its job
  table said "running" for ever. The trap's bare `wait` asked for that part again and again: "pid N is not a child of this shell".
- **Showed up:** `tests/run_suite.sh` now and then hung after a stop, bash at 100% of a CPU, every part gone. With parts that end at
  once: 50 of 60 stops.
- **Trap:** an INT that comes before the trap is set, while bash waits for a program in the foreground that ends normally (`mkdir`): bash takes it
  as that program's affair and goes on. **Showed up:** an early Ctrl-C did nothing, the whole suite ran, exit code 0.
- **Trap:** a trap alone is not enough. bash (5.3 and 3.2) forgets an INT also with the trap set, when it comes while bash waits for the end of a command
  substitution (`x=$(...)`; `trap ''` inside it changes nothing). TERM and HUP are not forgotten. **Showed up:** in a review, after the
  traps had become the first lines: of 1500 INTs in the first 20 ms the suite still ran on after 22 (before 20, with the rule below 0;
  bash 3.2: 11, then 0).
- **Trap:** the same, but rare (bash 5.3): an INT in the moment a program in the foreground starts or ends (4 of 20,000), or in which `read` takes a line
  from a process substitution on a descriptor that stays open (`exec 3< <(...)`, a loop with `3< <(...)`: 23 and 46 of 20,000). One
  `read -r x < <(...)`: 0 of 20,000. **Showed up:** 1 or 2 of 1500 early INTs, in a try to make the pool folder with a plain `mkdir`. With the
  rules below: 5.3 none of 6000; 3.2 still 1 of 12,000, by a cause not found.
- **Trap:** `trap '' INT` in a `< <(...)` of a script that traps INT itself: bash 5.3 ignores INT in that subshell, but not in the programs it
  starts (`SigIgn` in `/proc/self/status`; TERM and HUP are passed on). **Showed up:** `mktemp` made the pool folder, died of the INT before
  it said the name, and about 4 of 1500 early INTs left an empty `ccb-suite-*` folder, under a comment that said this cannot happen.
  `trap - INT` before it cures that on 5.3; on 3.2 the subshell itself could still die of an INT after the `mkdir` (24 of 3000).
- **Trap:** a child that has just been forked still has the shell's trap handler: a TERM in that moment is lost. One `kill` is not enough.
- **Rule:** traps are the script's first lines; they only note the stop and pass it on, with no `wait` in them. The script looks at the note after each step
  (`halt`), and there ends the parts: TERM again until each is gone by the job table or by the kernel. What must not be cut short
  (`mkdir` and its exit code) runs in one fresh process that ignores the stops and gives the answer itself: `exec sh -c 'trap "" ...'`
  in the `< <(...)` (`own_dir`), never under a subshell's own `trap ''`.
- **Rule:** the script chooses a folder's name itself, before the folder is made: plain `mkdir -m 700`, which fails when it exists (then another
  name). Only the exit code 0 of that `mkdir` makes it the script's own, to be removed (`make_pool`).
- **Rule:** short programs before the parts have ended run by `step` (one `read < <(...)` for the exit code), not in the foreground.
- **Rule:** no `$(...)` in the script itself before a stop is noted: `IFS= read -r x < <(program) || quit 2`. bash does not wait for the end of that
  program, `read` goes on after the trap, and an empty answer stands for the program's exit code. A `$(...)` inside the `< <(...)` does no
  harm: only that subshell forgets.
- **Trap (testing):** a stand-in that sends the INT before it closes its output does not show it: the test must close the output first (`exec >&-`).
- **Rule:** `trap - INT TERM HUP` before `exec`: a stop that bash has only noted is gone with it.
- **Trap (measuring):** a program started with `&` by a script has INT ignored, and so has all it starts; bash cannot trap it then. A test of
  Ctrl-C sets it back first (`signal.signal(SIGINT, SIG_DFL)` in the child), or it measures that.

## A pid namespace makes `ps` fast, and that shows races (26 Dec 2026)
- **What happened:** a killed merge suite left the servers its tests had detached, and with them its private /tmp in memory: a signal to a
  process group does not reach a session of its own. **Now:** the suite's box has a pid namespace (`--unshare-pid`;
  `tests/test_box_suite_end.py`). **Rule:** "nothing is left" is the kernel's
  work (a namespace, a cgroup); a list of pids or groups misses what detached itself.
- **Measured before building on it** (each file 100 times each way, same private /tmp, at most 6 at a time): `test_term_ws.py`,
  `test_term_ptyhost.py`, `test_stopall_race.py`, `test_restart_sim.py`: 0 red of 100 with the namespace, 0 of 100 without. One test of
  `test_term_stop.py`: 7 of 100 with it, 0 of 100 without. After the repair
  below, in the real box of a suite: `test_term_ws.py`, `test_term_stop.py`, `test_stop_orphans.py`, `test_ledger_orphan.py`: 0 red of 100 each
  with the namespace, 0 of 100 each without.
- **Cause:** one `ps` took 3 ms among the namespace's few processes and 48 ms among the machine's 1,300. A killed process loses its command line up to
  1.4 ms before the kernel closes its sockets, and only then is it a zombie. The fast `ps` landed in that gap, and `proctree.lives` took
  "no command line" for "gone". **Now:** such a process is "cannot tell yet", and every caller waits.
  **Rule:** "red only in the sandbox" can be a race of the product that the slow machine hid. Look for what became faster, before
  you blame the sandbox or repeat the test.
- **Trap:** the first repair waited for the symptom (the socket "still served") and passed every single test run; 100 runs showed 3 red with another
  message ("the host lives"). **Rule:** repair where the wrong answer is made, and measure again with as many runs as found the fault.
- **Trap:** in such a namespace pid 1 is bwrap with the starter's environment, kill tags too, not a stranger; and the first program is in
  session and process group 0, until it calls `setsid`. **Rule:** a test that needs a stranger starts one.
- **Trap:** a pid that a process in a namespace says about itself is not the machine's. **Rule:** let the kernel translate it (`SO_PASSCRED`,
  `SO_PEERCRED`), or pass a pidfd.
- **Trap:** the number in `/proc/<pid>/ns/mnt` goes to the next namespace as soon as the old one is gone. "Nobody is in it" met a parallel test's
  new box: 17 of 180 runs red, six at a time, then 0 of 180. **Rule:** hold the namespace's file open for as long as you compare its number.
- **Trap:** a test file started with `&` in a shell script has SIGINT ignored: a Ctrl-C test is red there, and nowhere else.

## A command that only its inner function's tests knew (27 Dec 2026)
- **What happened:** the first real `ccbridge store import` stopped with an AttributeError before its first row: `cmd_import` took a constant from the
  wrong module, and dropped `--take` and `--keep`. Every test and rehearsal had called `store_import.run`.
- **Now:** `tests/test_store_import_command.py` runs the command with a stand-in `docker`, and checks that every `module.NAME` a store module takes from
  another exists. **Rule:** a command needs a test through `cli.main`, and a rehearsal types the command a person will type.
- **Rule:** asking `ps` for one pid on Linux, use `-q`, not `-p`: procps reads every process of the machine for `-p` (63 ms CPU vs 2 ms), same columns; macOS has no `-q`, so the flag follows `sys.platform`.

## A bind onto a path that is itself a link (27 Dec 2026)
- **Trap:** bwrap cannot mount on a link that is already in the box.
- **Showed up:** a repository whose `.venv` is a link did not start in the box.
- **Now:** `ccbridge/box_bind.py` says where a bind lands (`places`) and passes bwrap's last words on (`last_words`); `tests/test_box_venv_link.py`.
- **Rule:** a path that goes into the box may be a link: take where to bind it from `box_bind.places`.

## A merge suite that started its longest files last (27 Dec 2026)
- **What happened:** the suite orders its files longest first, by the times of the run before. In the merge queue's box the folder with those times was
  read-only, so they stayed those of the last run before the box, and a file that was newer had no time and started LAST. No error said so.
  **Now:** the box shows that one folder writable (`box_bind.suite_times`, `tests/test_box_suite_times.py`), and a file without a known time starts first.
  **Rule:** what a program keeps from run to run is part of what a new sandbox must let through; "cannot be written costs only the order" needs
  somebody who looks at the order.
- **Trap:** a loop over 24 cases in one test, each with a new task in the same home: every look goes over all tasks, so the last case costs many times
  the first (62 s; the same cases in three tests: 15 s). **Rule:** a loop over cases that each leave something behind gets a fresh home for every few.
- **Trap:** a set-up helper that saves the config in the test's process instead of `ccbridge config` also dropped what every command leaves
  (`boot.json`), and a test that compares "before" with "after" turned red. **Rule:** a cheaper way to a state gives the same files; list them.
- **Trap:** times measured outside the queue's box mislead: `ps` looks at every process of the machine (27 ms among 1,600, 3 ms in the box).
  **Rule:** measure a test in a pid namespace and a /tmp of its own, as the queue runs it.

## Two versions measured always in the same order (28 Dec 2026)
- **What happened:** the latency tool measured the old tree first and the new one second in every round. On a busy machine the new tree looked four
  times slower at a hover (101 against 26 ms, 24 samples each); with the order swapped every second run it was faster (23 against 39 ms, 64 each).
  And one long run that fails at its start or its end loses everything.
- **Now:** `tests/tools/ui_latency.py` takes old first in odd rounds and new first in even ones; `tests/test_ui_latency.py` (`Turns`). At the start it
  waits up to 30 s for a pane that is not yet fitted to the window.
- **Rule:** swap the order; make many short runs and pool their samples; show median, p90 and maximum; measure again before you believe a surprise,
  in either direction.

## A wait has two shapes (30 Dec 2026)
- **What happened:** a task at a Claude account's weekly limit had no "Needs you" item, and changing the account did not let it go on. beacon waits only for a reset
  within 6 hours; otherwise it ends the job. The code and its fakes knew only the job that stands and waits.
- **Rule:** a wait stands, or it ended. Test both (`tests/test_account_ended.py`; the fake beacon's scenario `usage_limit` ends by itself).
- The fake named the reset in the `end` event; the real beacon does not, it is in the `session` event right before.
