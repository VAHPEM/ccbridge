# ccbridge — let a Claude session in the Claude app drive Claude Code on this Mac

You talk to Claude in the Claude app (Cowork). It asks you everything it needs **once, at the start**,
writes the task's dossier, and hands the work to **Claude Code** running headless under **beacon** on
your Mac. From then on the app session is the decider: it answers every question Claude Code raises,
verifies candidates, merges the result, and tells you when the task is done. Several tasks run at once,
each with its own dossier, beacon run and (when needed) git worktree.

```
you ── request + answers ──▶ Claude (app) = orchestrator
                                │ ccbridge task new / answer / verify / continue / finish / tick
                                ▼
            ~/.ccbridge/tasks/<id>/  spec.md · checklist.md · decisions.md · progress.md
                                │
                                ▼
       beacon watch ──▶ claude -p (stream-json, auto mode) in the checkout or a worktree
```

Standard library only (Python ≥ 3.10). No daemon: the app session reaches the Mac's shell through
Desktop Commander and calls this CLI.

**No model API.** The orchestrator *is* beacon's judgement: tasks run with beacon's model budgets at 0
(`max_lighthouse_calls`, `max_decider_calls`, `max_classifier_calls`, `max_followup_calls`), so beacon
never calls the Anthropic API, and the runner strips `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
`BEACON_API_KEY` and `BEACON_API_KEY_FILE` from the worker's environment. Claude Code itself runs on
the subscription login, unless the orchestrator bills a worker job or an Eureka pane to the API (config
`api_billing`, `--billing api`; the key is in the macOS Keychain, `ccbridge-anthropic-api`, on Linux where `ccbridge apikey set` put it.
On Linux a relay beside the job's runner uses it and the worker never gets it; on a Mac, and in an Eureka pane, Claude Code reads
it itself; never through an env, never orchestrator panes or untrusted work; `ccbridge/billing.py`). What beacon's lighthouse / decider / classifier would have done reaches the
orchestrator instead: questions to answer, candidates to verify, and stalls where it adds the next lead.

## Tasks (the normal path)

```bash
ccbridge task new --repo ~/rust-deobf --spec spec.md --checklist ck.md \
    --model opus --opus-for unknown-cause --model-why "the parser drops a line, nobody knows why"   # start (or queue) under beacon
ccbridge tick --wait 170          # start queued tasks; return when something needs the orchestrator
ccbridge questions [TASK]         # open questions + candidates waiting for verification
ccbridge answer TASK 3 "use the arm64 build" --why "spec: Ve chose arm64"
ccbridge verify TASK P2 --accept --why "re-ran check.sh myself"     # or --reject REASON
ccbridge problems [TASK]          # problems the worker proposed, with their rationale
ccbridge accept TASK P4 --why "spec: the parser is in scope"        # it becomes part of the run
ccbridge reject TASK P5 --why "out of scope: the spec covers the CLI only"
ccbridge problem add TASK "blank lines survive the parser" --rationale "review R1 #2" \
    --verify "python3 -m pytest tests -q -k blank_lines" --why "review round 1"   # a new round's finding
ccbridge problem set-verify TASK P3 "sh check.sh --strict" --why "the old verify passes on round-1 code"
ccbridge review new TASK --focus "races, lost work" --tests "tests/test_x.py" \
    --model opus --model-why "the diff touches the start lock"   # an independent review task (the next two need both options too)
ccbridge review apply TASK --review REVIEW [--skip F2 --why "..."]   # its DEFECT demos -> problems, Round N, continue
ccbridge review new TASK --base WAVE_START          # one review of a wave's joined change (merged tasks + TASK)
ccbridge review new TASK --since-review REVIEW      # a fix round: only the delta since REVIEW's pre-review snapshot
ccbridge review skip TASK --why "generated fixtures only"   # no review for this tree: silences the warning
ccbridge task continue TASK --note "keep the old flag as an alias"   # relaunch; the note reaches the worker
ccbridge task finish TASK         # teardown beacon, commit, merge a worktree, close
ccbridge merge enqueue TASK       # a repo with the merge queue on: full suite per batch, then the finish
ccbridge merge dequeue TASK       # its owner takes it out again, while its batch has not begun (--why ...)
ccbridge merge hold TASK --why W  # no rule merges it until --clear (config next_step = all)
ccbridge merge shadow             # next_step = shadow: did the rule and the orchestrators agree?
ccbridge task join-main TASK      # main moved: merge it into the worktree; its worker resolves a conflict
ccbridge merge status             # queues, the running batch, last results (merge_done / _failed / _conflict)
ccbridge task finish TASK --no-queue --why "hotfix"   # a direct merge although the repo's queue is on
ccbridge board                    # every task and job, and what needs the orchestrator
```

- **Dossier.** `spec.md` holds the request, Ve's answers to the upfront questions, scope and done
  criteria. It is appended to every worker session's system prompt (`beacon watch --extra
  --append-system-prompt`), with a short contract: decide alone where possible, `ask(need_info)`
  only for what cannot be found, never commit or push, and **propose problems the checklist lacks**
  (below). It also says that `propose_done`'s candidate is the absolute path of the worker's working
  tree, nothing else (a summary goes into evidence), since verifies start `cd "${BEACON_CANDIDATE:-$PWD}"`. `decisions.md` records every answer, verification and problem review with its reason;
  `progress.md` the orchestrator's notes.
- **Problems the worker proposes.** A checklist needs at least two problems (probe / smoke tasks
  aside), and the worker may add more: the contract tells it that when it finds a done criterion the
  checklist lacks (a bug it found, a requirement the spec implies, an untested target) it proposes it
  with beacon's `propose_problem` (title, rationale, evidence), keeps working on the other problems
  meanwhile, and never turns a sub-step of an existing problem into a problem (that is an `add_node`).
  Tasks start with `problem_approval=human`, so a proposal waits as `proposed` until the orchestrator
  reviews it: `ccbridge problems` lists them with their rationale, `accept` makes one part of the run,
  `reject` turns it down (`--why` of at least 8 characters, beacon's `MIN_REASON`, checked before
  beacon is called). Both go through beacon's `accept_problem` as actor `orchestrator` and are logged in
  `decisions.md`. `board` counts them (`p`), they are listed under NEEDS YOU, `tick --wait` returns when
  a new one appears (one already undecided when the tick began is listed, not woken on), and `task continue` / `task finish` refuse while only proposed problems are left.
  `--set problem_approval=auto` of your own opens them at once instead.
- **A new round: findings become new problems.** When an independent review finds defects in work
  beacon already accepted, reopening the old problems is not enough: their verify commands already pass
  on the round-1 code, so beacon would accept the unchanged code again. Each finding becomes a NEW
  problem with a verify that fails today: findings -> `ccbridge problem add TASK TITLE --rationale TEXT
  --verify CMD --why WHY` (one per finding) -> `ccbridge task continue TASK --note "round 2: P4-P6 are
  the review's findings"`. `ccbridge review new TASK` / `ccbridge review apply TASK --review REVIEW` do
  this loop in two commands (the findings contract and every step: docs/ARCHITECTURE.md "Review loop"). `problem add` (a task or a plan) first runs CMD once on the current code, the
  way beacon will run it: through `/bin/sh -c`, from the run's own working directory (asked from the
  run: beacon's `Ledger.workdir()`, set at beacon init; for a task that is its worktree or the checkout,
  for an adopted plan wherever the run was initialised, not the directory `plan new` ran in),
  `BEACON_CANDIDATE` empty, limited by the run's `verify_timeout`, in its own process group (killed on
  timeout), with the environment beacon's verify gets. For a task that is the worker's (beacon's MCP
  server runs the verify): the runner's environment without ccbridge on `PYTHONPATH` and without API
  keys, plus `BEACON_RUN` / `BEACON_WATCHDOG=1` (beacon watch) and the MCP config's `PYTHONPATH` =
  beacon_home, `BEACON_API_KEY` / `BEACON_API_KEY_FILE` empty, `BEACON_API_URL`; whatever Claude Code
  itself adds to an MCP server's environment is not reproduced. For a plan it is ledgerio's helper's
  (`plan propose` runs the verify there): ccbridge's environment with `PYTHONPATH` = beacon_home, without API
  keys, a Terminal pane's variables or a parent Claude Code session's.
  Exit 0 is refused and nothing is added ("this verify already
  passes on the current code: it cannot tell done from not done"; `--allow-passing` when that is
  intended); a timeout counts as not passing and is reported with its output so far (beacon would time
  it out too: make it faster or raise `ccbridge config TASK verify_timeout=`). The output names the
  directory it ran in and the tail of its output. A title beacon would take for an existing problem
  (beacon's rule: lowercase, only letters and digits compared) is refused before CMD runs. Then one
  helper call adds the problem as actor `orchestrator`
  (`propose_problem`; under `problem_approval=human` it comes back `proposed` and is accepted at once,
  the orchestrator being the approver) and sets its verify (`set_verify_cmd`). If the problem was added
  but a later step failed, the error says what exists now and prints the command that finishes it.
  `ccbridge problem set-verify TASK P<n> CMD --why WHY` replaces one problem's verify with the same
  check (an unknown problem, and a done or abandoned one, which beacon would refuse ("reopen it first"),
  are refused before CMD runs; beacon's own refusals are shown). Both are logged in `decisions.md` and refused inside a worker.
- A checklist item with `check: worker` instead of `verify:` leaves the command to the worker: it proposes one as a question that starts with `CHECK:`.
  It counts once you take it (`ccbridge problem set-verify TASK P<n> <question id> --proposed --why WHY`) or set another; your own check is never replaced.
- **The orchestrator's answers** go into beacon's ledger as actor `orchestrator` (beacon's
  `HUMAN_ACTORS`): allowed what the human may do, recorded under its own name in the hash chain.
  The orchestrator's commands refuse to run when `BEACON_RUN`, `BEACON_WATCHDOG` or `CLAUDECODE` is
  set, i.e. from a worker's shell.
- **Worktrees.** `--worktree auto` (default) works in the checkout unless another task is open on the
  same repo, a job runs there, or the checkout has uncommitted or untracked changes; then the task
  gets `~/.ccbridge/worktrees/<id>` on branch `ccbridge/<id>`. Untracked essentials listed in
  `worktree_links` (`.env`, `.ssh_keys`, venvs) are symlinked in and never committed. `--worktree
  yes|no` forces it. One job per working tree, always.
- **Finish.** First checks that a worktree's branch can be merged (the checkout is on the base branch
  with no tracked changes); if not, it refuses and changes nothing, so the task can be continued or
  finished again. Then it removes the beacon wiring the task added (never wiring that was there
  before) and, of beacon's backups, only a `<file>.beacon-bak` that is byte for byte its file (an old
  beacon leaves such redundant ones). A backup that differs from its file (Ve edited the file during the
  run) or whose file is gone, a backup that was there before the task, and every `*.beacon-bak.old*`
  (an older run's backup) may hold the only copy of Ve's content: it is kept, named in the output with
  the reason ("kept: CLAUDE.md.beacon-bak: differs from CLAUDE.md; it may hold the only copy"), never
  committed, and a worktree that still holds one, or any `*.beacon-bak*` file even one the repo ignores
  (`git status` does not show ignored files, but removing a worktree deletes them), is never removed: it is
  kept with its branch after the merge or with `--no-commit`, and the output names the backups. `task abandon` names kept backups the same way. Then it commits with `git_name`/`git_email` and
  `commit_trailers` (plus `--trailer`; a trailer the message already holds as a line, ignoring case
  and spacing, also `Key:value` without a space, is not added again; new ones go into the message's own
  trailer block when it ends in one, else into a new last paragraph). Paths below the home folder are
  written `~/` in every message (and in `--no-commit`'s output): the repositories may be public. For a worktree it merges `ccbridge/<id>` into the branch the checkout was on
  (fast-forward, else a merge commit; a conflict aborts and keeps the branch). In checkout mode,
  changes that were already in the checkout when the task started are never swept into the task's
  commit (the task's changes are then left uncommitted). Before anything is torn down, a checkout-mode
  finish that would commit also refuses (changing nothing) when the checkout is no longer on the branch
  the task started on, and when a change it would commit was made after the task's last job ended (its
  mtime or its ctime, or for a deleted file its directory's, is later than the job's end: the worker had
  stopped, so it is Ve's or another tool's); it names those files: commit, move or revert them yourself, then
  finish again. The ctime is set by the kernel on every write, rename, chmod and new file, so a file moved in
  (`mv`) or restored with its old mtime (`cp -p`, `rsync -a`, `tar x`, `unzip`, `touch -t`) after the job
  still counts as late. Gaps: an edit Ve makes (or a file Ve moves in) while the job runs cannot be told from
  the worker's (give the task a worktree), nor one made with the system clock set back; and a chmod or xattr
  on a worker's file after the job makes the finish refuse it (the safe side).
  Untracked files other tools drop into a checkout (`finish_exclude`, default `.codex/`, `AGENTS.md`,
  `.agents/`: Codex and multi-agent tools) are never staged by a finish commit, in either mode, and are
  named ("not committed (finish_exclude, ...)"); they are left where they are (a worktree holding only
  such files besides its committed work is still removed after the merge). A tracked file of the same
  name, or a directory holding a tracked file, is committed as usual. `--no-commit --in COMMIT` (a commit on the base branch) records that the content came there inside that commit, and the board says "merged with ..." instead of "closed without a change". `--no-commit` never creates a commit in either
  mode, not even a merge commit: in the checkout the changes stay uncommitted; a worktree task is not
  merged and its symlinked links are removed; when nothing is left to lose (no uncommitted change,
  tracked or untracked, no commit of the branch's own, as after a read-only review, and no backup in it,
  ignored or not) the worktree
  is removed and the branch deleted, otherwise both are kept for Ve (the output says which, with the
  count of uncommitted changes and commits not yet in the base branch). Nothing is ever pushed.
- **Continue / abandon.** `task continue` re-creates the worktree's symlinks if they are gone.
  `--note TEXT` is written to `progress.md` and appended to the next session's system prompt under
  "# Note from the orchestrator for this session". It is part of the next job's appended prompt, so
  every session of that job gets it (beacon may rotate sessions within a job, and a rotated session
  still needs it); jobs after that do not. A queued task gets it when `tick` starts it; retrying
  `task continue --note` with the same note after a refused start keeps it once.
  `task abandon` stops the job and removes the beacon wiring from the working tree; a worktree and its
  branch stay for inspection.
- **Main moved and conflicts.** `ccbridge task join-main TASK [--note TEXT]` commits the worker's work on the task's branch,
  merges the current main into its worktree and leaves the merge staged. On a conflict it starts the worker, which edits the files;
  `merge enqueue` then stages them (a file that still has conflict markers is refused by name). Run it again after an
  interruption: it goes on from what it finds. It is the way with the box on, where a worker cannot run git's writing commands.
  A file of the worktree that `.gitignore` names and main changed or brings is refused by name first, so it is never overwritten.
- **Git filters and workers' files.** With the box on (and always in `join-main`) ccbridge runs no git filter on a tree that a worker wrote,
  because the filter's program may read that tree. Exception: the names in `trusted_filters` (default `["lfs"]`). Files kept through
  another filter lie in tasks' worktrees as git stores them (they are named); a task that changes one is refused. In the main checkout all of
  your filters run, also when ccbridge merges into it, as with your own `git pull`. When the filter's program does not come from the repository: `ccbridge config 'trusted_filters=["lfs", "NAME"]'`.
- **Parallel and queue.** At most `max_parallel` jobs run; further tasks wait as `queued` and `tick`
  starts them.
- **Priority (arbiter).** Several orchestrators share the job slots, holds and merge queue. `ccbridge plan
  priority PLAN high|normal|low --ve-words "<Ve's words>"` (priorities are Ve's: refused without Ve's words,
  8+ characters; recorded in the plan and its `decisions.md`) sets the level its tasks (and their
  review tasks) take when scheduled; no plan: normal. Queued tasks and merge-queue entries go high first, one
  level up per `arbiter_aging_min` (30) minutes waited (a low task is high after 60 min), then first come
  first served inside a level (default `arbiter=priority`; opt-in `arbiter=priority_rr`: equal levels
  round-robin across owners first; Eureka REQ-38 measured round-robin slower for high work under load).
  Nothing running is stopped. `board` shows `prio
  high|low` and, on a queued row, who is ahead and when aging lifts it (`behind t... (high); normal -> high in
  12 min`). `arbiter=fifo` restores plain FIFO. `board` shows each task's problems done, open questions (`q`), candidates to verify
  (`v`), proposed problems to review (`p`), the job, and the worker's context size (`ctx`, from the
  latest session's token usage).
- **Exclusive lab resources.** Some lab resources take one task at a time. A task names the ones its
  jobs hold: `ccbridge task new ... --hold windows-desktop` (comma lists, the flag may repeat; a name
  matches `[a-z0-9][a-z0-9-]*`, anything else is refused with exit 2). Well-known names:
  `windows-desktop` (the Windows interactive desktop: labhand `win_*` GUI tools, Frida with
  `desktop=True`), `utm` (the lab VMs' power control, `labhand.utm`), `kali` (a long job that occupies Kali),
  `ubuntu-desktop` (the Ubuntu machine with its GNOME desktop, labhand host `ubuntu`),
  `mac-desktop` (the Mac's own desktop: mouse, keyboard, screen; labhand-mac tools, implied by
  `--allow-mac`, below), `desktop` (the user's real screen on this machine: with `--allow-desktop`, below); any other name works the same. The lab's machines may be UTM machines on a Mac or libvirt domains on a Linux
  host (`virsh`, labhand's `docs/LIBVIRT.md`); the names of the holds are the same for both, `utm` too.
  Free lab mode needs the holds of all three machines, because they share one network: `--hold kali,windows-desktop` gets
  `ubuntu-desktop` added and says so. While such a task runs, no other task gets a lab machine or `utm`, and
  no task or `ccbridge beacon` job with `--allow-labhand` that names no lab hold starts; one that already runs is waited for
  ("waiting for lab tools"). A task with one or
  two of them (any but that pair) gets strict mode, with the reason in `task show`. With config `store` on, a
  resource set up in config `resources` can be shared: `--hold card=8000` takes that much of it, without a number the job takes the whole. More than there is beside a card's model, but not more than the card has, is a time slot if config `card_models` names that model: the job waits until nobody uses the card or its model, the model stops for this job and comes back by itself. Until it is back, a task on `--model local` waits, and a `run --model local` takes the fallback model. The holds are stored in `task.json` and shown by `task show` and `board`.
  A resource is held by a **live job** of a task that holds it (its runner alive, or a job still
  starting), never by a lock file: a job that ended however it ended (done, failed, stopped, lost, a
  killed runner, a reboot) holds nothing, and a job that ended needing the orchestrator holds nothing
  either (`task continue` takes the resources again). Starting a job (`task new`, `task continue`,
  `tick`) checks under an exclusive lock on `~/.ccbridge/resources.lock`, so two ccbridge processes
  never both start a holder of the same resource; if another task's live job holds one, the task is
  queued with "waiting for R (held by TASK, job JOB)". The queue goes in the arbiter's order per
  resource (below; first come, first served among equals): a task starts only when none of its resources is
  held by a live job **and** no task ahead of it waits for any of them (the first waiter reserves what it
  waits for, so neither a new `task new` / `task continue` nor a waiter behind overtakes it, and a task
  waiting for two resources is not starved by one-resource tasks); such a task is queued with "waiting for R:
  behind TASK (high)". `tick` starts waiting tasks as soon as they may start, in that order, within
  `max_parallel`; waiting alone does not end `tick --wait`,
  the start does. `ccbridge task hold TASK R [R ...]` / `--clear` changes a task's holds from its next
  job on (a running job keeps what it holds). With `--clear --no-lab --why W` a task made with
  `--allow-labhand --no-mast` also gives back its lab access: its next jobs get no lab tools and do not wait
  for the lab. Refused while a job of it runs, with Mast and for untrusted work; it stays barred from the
  API, and lab access again needs a new task. `ccbridge resources` lists each resource held or waited
  for: the holder (task, job, since when) and the queued tasks waiting for it. Plans hold nothing.
  **Scheduling only:** ccbridge cannot stop a worker from calling a lab tool its task did not declare;
  the spec names the resources the task holds, and `--hold` must match it.
- **This Mac's own desktop (`--allow-mac`, Mac only; refused on Linux):** `docs/macos/README.md`.
- **A hidden desktop of this machine (`--allow-desktop`, Linux only):** the worker of such a task or `beacon` job gets the MCP
  server `labhand-desktop` of the labhand you registered (`python -m labhand.desktop` of its virtual environment): a GNOME
  session of its own that your screen does not show, to open and use our own or the distribution's programs. Orchestrator panes
  always have it, beside your own servers; no other pane or worker does. In a pane it also has the system tools (`sys_*`:
  notifications, audio, services, processes, journal, GNOME settings; no sudo) when the installed labhand has them; a worker never has them. It needs no hold and no setting. It is no sandbox: a program in it runs as you.
  Refused, before anything is made, with `--untrusted`, `--mast`, `--allow-labhand`, a lab hold, `--req`, `--allow-mac`, with
  `worker_mcp_trim=false` or claude.ai connectors, and when labhand is not registered or has no hidden desktop;
  `ccbridge doctor`, row `labhand-desktop`, says which. Tested on x86-64; ARM64 is untested.
  **Your real screen** (labhand's `docs/DESKTOP-REAL.md`), when the installed labhand has it: panes get it in the same server
  (`--real`, `screen="real"`). A worker gets it only with `--allow-desktop --hold desktop` (one mouse and keyboard: one job at a
  time), as a second server, `labhand-real` (`--real-only`: no tool that starts a program or names a file); an older labhand is
  refused. It loses it at its next start once the hold is given back; the hold without the flag gives nothing, and `task new` says so.
  Every refusal above holds for it too. It is for work that needs an application or a login open there: the worker sees all that is on
  your screen and can use the programs open there. The box does not contain what it can click: give it to trusted work only. It stops when you touch mouse or keyboard, and a halt is
  ended only by you. With the box on this server runs outside the worker's box, which has one socket to it and none of your session's socket files
  (the box hides neither your process list nor abstract socket names, but refuses a connection to those sockets, see below). It has
  no box of its own, as labhand could not tell a password manager's window from another there: it has no network and no new privileges
  and ends with the job, but it runs as you and your files are not hidden from it. The doctor's row also says whether your shell
  extension is installed (`labhand-desktop-real install` is yours to run).
  **The shortest job that worked** (a `--allow-desktop` worker, x86-64 Linux; MCP tool calls, no shell):

  ```
  desktop_start()
  app_open(argv=["gnome-text-editor", "/full/path/note.txt"])
  ui_tree()                                   # the text box's ref, here a3
  ui_set_text(ref="a3", text="Xin chào")
  ui_key(keys="Ctrl+S")                       # answers "unverified": check the file
  desktop_stop()
  ```

  The file holds the text and the editor's final newline, byte for byte. A saved workflow (13 steps: the note, `12*34` in
  the calculator, a window moved and resized) ran again with another text in 7.9 s. Token costs: `docs/token-costs.md`.
  An orchestrator pane did the short example too (text saved byte for byte, nothing left behind), checked by the orchestrator on
  2026-12-30.
  **What did not work** (measured 2026-12-30):
  - OCR (`ui_read`) did not run in this job: `tesseract` was missing and the tool refused with "an administrator can install it:
    `sudo apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie`" (labhand's own tests cover OCR).
  - `ui_click` by ref was refused on all six calculator buttons tried (the program does not tell their place exactly);
    `ui_act` pressed them.
  - A saved step finds a window by its whole title, which held the file name: a run with another file name stopped at
    that step. Keep the name, change only the text.
  - With the box on, a worker still sees the host's process list with arguments and the names of abstract sockets, the X
    server's among them. A connection from the box to such a socket is refused (a Landlock scope, Linux 6.12; `ccbridge/box_seal.py`).
- **`tick --wait N`** returns when something needs the orchestrator, when nothing runs, or after N
  seconds (exit 3). What already needed the orchestrator before the tick began (a task waiting for
  `task finish`, an undecided proposed problem, an open question or candidate, a job that had ended) is
  listed but does not end the wait while another job runs: the tick returns when a job needs the
  orchestrator or ends during the tick, or a new question, candidate or proposed problem appears. The
  snapshot is taken before the first round, so nothing that changes during the tick counts as old. The
  Factory's `tick` also lists under NEEDS YOU every REQ and goal signal `watch` delivers (`req_input`, `req_done`
  until `req ack`, `req_budget_exhausted`, `req_nopane`, `req_untaken`, `req_wiring`, `goal_locked`), and
  `tick --wait` returns for a new one; an Eureka pane's `tick` and `board` list none of them.
- **Usage limit.** When the subscription's usage limit stops a session, beacon waits for the reset inside
  the job (its watch logs `{"event": "wait", "kind": "rate_limit", "seconds": N, "until": EPOCH, "reset":
  "12pm (Asia/Saigon)"}`; older beacons omit `until` and `reset`, and ccbridge takes the event's time +
  `seconds`). While a live job is in such a wait, `board` says so on the task's line ("waiting for the
  usage limit, resets HH:MM", local time, beacon's reset text in brackets), lists it once under NEEDS YOU
  (nothing to do: the job resumes by itself), and its header warns: "WARNING: N job(s) waiting for the
  usage limit (...): new jobs would hit the same limit, start none before then"; `ccbridge doctor`
  prints the same warning, and `digest` a `USAGE LIMIT:` line. `tick --wait` returns once when a job
  enters the wait (one signal per wait, keyed by its job and reset time), not while it lasts; a new wait
  after another failed attempt signals again. While any live job waits, `tick` starts no queued task (each
  stays queued: "still queued TASK: waiting for the usage limit, resets HH:MM"; no start signal) and starts
  them again, oldest first, once the wait is over. The wait is over when its reset time has passed or a
  session ended after it. A run that would wait more than 6 hours ends with the reason `usage_limit`:
  the task then needs the orchestrator, and `board` says "ended at the usage limit (resets HH:MM):
  `ccbridge task continue TASK` after the reset resumes it" (the same beacon run goes on).

### The short path (a typo, one line of configuration)

```bash
ccbridge task new --small --repo ~/myrepo --title "Fix the greeting" \
    --do "README.md says 'hello' in its first line; it must say 'hallo'. Nothing else changes." \
    --verify "head -n 1 README.md | grep -q hallo"      # [--plan PLAN] [--model NAME]
```

- **One check instead of a dossier.** ccbridge writes the short spec and a checklist with one problem itself and starts the
  task in a worktree of its own, with the short path's own rules instead of the builder's. The verify is run first and must
  fail on the code as it is. The normal path's options are refused with it (exit 2, nothing created): `--spec`,
  `--checklist`, `--allow-labhand`, `--untrusted`, `--mast`, `--chrome`, `--req`, `--allow-mac`, `--allow-desktop`, `--allow-passing`,
  `--review-focus`, `--review-focus-file`, `--worktree no`. No A/B arm applies.
- **The local model first.** Without `--model`: `local` when it is set up and its server answers now, else `sonnet`. A local
  run that ends without a candidate that passes the check (blocked, out of turns or minutes, server gone) goes on once, by
  itself, with `sonnet` at the next `tick` / `watch` round, from the unchanged base; the failed attempt's edits are kept as
  `local-attempt.patch` in the dossier and `decisions.md` says so. After that the orchestrator decides. Left to it from
  the start: a run that was stopped or lost, a candidate that waits for a verdict, and a task with work that was accepted
  already (a fix round that fails: nothing is reset). Stop all or a pause does not use the second try up.
- **It must stay small.** At most `small_max_lines` (40) changed lines in at most `small_max_files` (3) files, `*.md`
  counted, no binary file and no `review_risk_paths`. Below that no review is asked for; above it the board, `merge enqueue` and
  `task finish` say `review needed (small path: ...)`: a warning, like the normal path's. No review starts by itself for a small task
  (config `next_step` leaves it out): the orchestrator decides.
- The board line, `task show` and the run board mark the task `small` and name the model that made the change.

## Plans and graphs (every run starts here)

The orchestrator tracks its *own* work the same way beacon tracks a worker's: before it starts
anything, it writes a checklist (one `- [ ] P1 …` per step, `verify:` commands where a step can be
checked by a command), makes it a **plan**, and prints the plan's `run board:` line: the command that shows it in the app
(`ccbridge app open <plan>`; Ve opens it himself).

```bash
ccbridge plan new --checklist plan.md --workdir ~/repo   # ledger + graph; prints the command that shows it
ccbridge plan start PLAN S3        # a step's solution is in progress
ccbridge plan add PLAN P5 "fix F1-F4" --rationale "review findings"
ccbridge plan evidence PLAN S5 "35 tests pass" --content-file log.txt
ccbridge plan close PLAN S5 done --evidence 12
ccbridge plan propose PLAN P5 S5 --evidence 12   # P5's verify command runs now
ccbridge graph [TASK]              # rewrite any task's / plan's graph, start the run board, print the command that shows it
ccbridge task new ... --plan PLAN --step P3   # this task is for step P3 of PLAN, which closes when its tasks are finished
ccbridge plan link PLAN P3 TASK    # one more task for step P3; `plan link PLAN P3 [TASK] --clear` removes it
ccbridge plan done PLAN P8 --why "<what was checked>"   # close a step that no task closes
ccbridge plan decide PLAN P3 --req REQ-12 --why "..."   # or --no-req "<reason>" / --build: P3's decision marker
ccbridge plan decisions PLAN [--md] # each step's marker, its REQ's state / verdict, warnings (--md: for the report)
ccbridge plan priority PLAN high --ve-words "<Ve's words>"   # high|normal|low: the order its tasks get slots, holds, merges
```

- **Graph.** Every ledger write (plans and tasks, through `ledgerio`) rewrites the run's
  `graph.json` (beacon's `write_board`), which the run board reads. `graph` / `plan new` / `task new`
  run `beacon graph --run RUN --no-open`, start the board's server when it is not up (`python3 -m ccbridge.graphserver`,
  reading `beacon_runs`) and print the command that shows the run in the app; `task.json` keeps that text as `graph_url`.
  The server has no network port. It listens on a private Unix socket, `~/.ccbridge/run/board.sock` (0600 in a folder
  0700), and takes connections of your own account only. It serves only the run board (`/`, `/web/<name>`,
  `/api/...`); every other path answers 404 with `X-Content-Type-Options: nosniff`: no run file, no directory listing, no
  symlink under the runs directory. Only GET and HEAD (anything else: 405), but for the Terminal tab's own requests
  (`/api/term/*`, see "Security" there); nothing else on the server changes state. `~/.ccbridge/run/board.json` names the
  server's pid and the fingerprint of the code it started from: when the checkout's code differs (an update), the next
  `graph` / `plan new` / `task new` stops that server and starts the new one, but only when run from the main ccbridge
  checkout (a `.git` directory, as in `~/ccbridge`, which `bin/ccbridge` runs; never a task worktree, a copy or a checkout
  under `worktrees_dir`). Something else on the socket is left alone and reported. `graph` is refused inside a worker
  session, like every command that writes or starts.
- **The run board** (`ccbridge app`, see "The run board as a desktop app") has a rail on the left: Home, Plans, Terminal,
  Eureka, Map, Machine. **Home** shows the machine (memory, graphics cards, CPU, power, disk), the open plans
  with a cell per task, machine and tasks on one time axis (30 min, 2 hours, today, 7 days), what needs you, what just
  finished, who works, what merges next. An end time appears only when at least 3 finished tasks of that repository back
  it. One notice (screen, phone) comes when a plan begins to need you and one when it is finished. **Plans** (`#/plans`)
  lists the repositories with
  each repository's whole run history, plans with their tasks, tasks with their problems, live (the page
  is `ccbridge/web/`); `task new`, `plan new`, `task show` and `graph` print the command that shows a run in the app:
  `ccbridge app open <id>`. The page's own address of it is `#/r/<project>/plan/<id>` for a plan, `#/r/<project>/run/<id>` for
  a task (project and id as runs.json names them: the repo's basename, the run's directory). It is read-only: decisions still go through the ledger commands.
  A plan's Summary lays out its steps by their titles' `P<n>: wave <k>:` labels. With waves: one column per
  wave, and a wave of more than 6 boxes wraps into sub-columns (no column is taller than 6); steps without a
  wave label go into a wrapped row "Steps without a wave" below the graph, never a column. Without any wave
  label: the steps flow left to right in plan order (P1, P2, ...) in a wrapping grid of cards about 260 px
  wide, the same cards (status, the linked task's title or "waits", duration). A plan without `graph.json`
  shows one "Tasks" column of its tasks (wrapped the same way).
  The plan's tasks that no step links are listed under "Not linked to a step", 20 per page with the same
  numbered pager as the run lists.
  Every page keeps the rail (Plans selected on a repository's pages);
  a repository's views (All runs, Running, Needs you, Waiting on Claude, its plans, Tasks without a plan) are
  in its left column. The old `#/r/<project>/plans` and `#/r/<project>/needs` links still open the plans list
  and the repository's "Needs you" items.
  The page reads a JSON API, which you can also read yourself, over the socket
  (`curl --unix-socket ~/.ccbridge/run/board.sock http://board/api/runs.json`):
  - `GET /api/runs.json` (Contract B v2): `{"schema": "ccbridge.runs/2", "generated", "slots":
    {"running", "max"}, "repos": [...], "runs": [...], "needs": [...]}`.
    `runs`: every run with a task dossier (plans, tasks, reviews; open and finished), newest `created`
    first, at most 5000, each with `id`, `kind` (plan / task / review: a title starting "Independent
    review"), `title`, `status` (as `board` shows it), `open`, `project` (the repo's basename, "other"
    when unknown), `repo`, `worktree`, `labels` (worktree / checkout, labhand, mast, mac), `plan`,
    `inferred_plan` (without a `plan`: the one plan on the same repo created before the task and not
    finished before it, else null), `links`, `done` / `total` (checklist problems), `q` / `v` / `p`
    (open questions / candidates to verify / proposed problems), `job` (`id`, `state`, `elapsed_s`),
    `ctx` (null for now), `queued_reason`, `created` / `updated` / `finished` (from `task.json`, never
    file times), `duration_s` (finished, or now, minus created), `graph` (the run's board route,
    `#/r/<project>/plan|run/<id>`), `data`. For an open run
    `duration_s` and `job.elapsed_s` are rounded down to whole minutes, so the document (and its ETag)
    changes at most once a minute while nothing on disk changes; finished runs keep exact seconds (a job
    that died without recording its end, in a closed run, ended when it last wrote to its output, activity
    log or session files; one still live there counts in whole minutes). The counts are null for a run without `graph.json` (an
    older beacon). `repos`: the repos the Terminal tab lists too (`webruns.listed_repos`): one per project, a
    project whose folder moved shown on the registered repo of its name, plus one row (0 runs, no last run) per
    registered repo or other folder of a project's name without runs of its own; a folder gone with no registered match
    is the only row on this tab alone (marked missing). Newest activity first, with `listable` (the folder is an existing directory
    the Terminal tab lists), `unlisted` (`"missing"` or `"home"`, when not listable), `term_key` (the Terminal tab's repo
    key, when listable; `POST /api/term/repos/delete {repo: term_key}`; a missing folder's history goes with
    `POST /api/term/repos/forget {path, confirm?}`, same auth, a preview without `confirm`), its run / running counts,
    `needs` (items for you only: `who` "ve"), `waiting_on_orchestrator` (items for the orchestrator),
    open plans, last run and runs created per day over the last 14 days. `needs`: what waits on an open
    run, each with `run`, `project`, `kind`, `node`, a short `text` and `who`: `"orchestrator"` for
    `question`, `verify`, `proposal`, `finish` (all problems settled) and `job_ended` (the orchestrator
    answers, verifies and merges all of these) and for a `held` token-audit follow-up (kind `audit_followup`), `"ve"` only
    for the `decision` flagged by `ccbridge task ask-ve` (below) or asked with `ccbridge ask`; these also have `since` and `term_key` (the
    Terminal tab's key of the question's repository, null when that tab does not list it). A client that finds no `who` treats the item as the orchestrator's.
  - `GET /api/runs-delta.json[?since=<version>]` (what the page polls): only what changed in `runs.json` since a
    version the caller holds. The version is also the ETag (send it as `If-None-Match`; 304: still current). A delta is
    `{"version", "since", "runs" (new or changed runs, whole), "parts" (new or changed top-level parts, whole),
    "gone", "order" (all run ids; only when runs came, went or moved)}`. Without `since`, for a version the server no
    longer keeps (more than 8 versions ago, or another server process), or when a delta would not be smaller, it answers
    `{"version", "doc": <runs.json>}`. The page fetches everything again when a delta does not fit what it holds.
    `/api/runs.json` is unchanged. While a tab polls, one background thread of the server rebuilds runs.json every
    0.4 s (up to 1.2 s while nothing changes) and readies the deltas, so a poll only sends what is ready (a change shows within about one period plus the
    next poll); after a minute without a poll the thread stops and the next poll builds once and starts it again. If
    the thread fails, polls build the answer themselves, as before.
  - `GET /api/run/<id>.json`: the run's `graph.json` (beacon writes it in the run's directory) unchanged;
    404 `{"error": "no graph.json yet"}` without one; 413 with a JSON error when it is larger than
    16 MB (`webread.JSON_MAX`; runs.json then shows null counts for that run).
  - JSON answers are `no-cache` with a strong `ETag` (`If-None-Match` -> 304); no CORS headers. `/` and
    `/web/*` carry a strict `Content-Security-Policy`. Built from plain file reads, cached per file: no
    subprocess per request; of a `graph.json` only what runs.json uses (counts, open questions, problem
    statuses) stays in memory.
    Token usage (see **Token use**): in `runs.json` each run has `tokens`; each repo `tokens` (all time),
    `tokens_7d`, `tokens_24h`, `tokens_1h`, `panes`, `panes_7d` and `alerts`; the top level `usage` =
    `{"total_7d", "total_24h", "total_1h", "by_repo", "other_repos"}` (`other_repos`: known repos with interactive usage
    and no runs; they are in the totals and `by_repo`, not in `repos`); with more than one person known also `people`:
    `[{"person", "total_7d", "total_24h", "total_1h", "repos": [{"repo": id, "name", the same three}]}]`.
- **"Needs you" means you.** The page's "Needs you" (purple: its header count, the tab title
  "(N) ccbridge", a repository's "Needs you" sidebar entry, the "N needs you" badge on runs) counts
  and lists only `who == "ve"` items; with none it says "Nothing needs your decision." Everything the
  orchestrator (Claude, in its own session) is working through sits in a quiet panel under it on the home
  page, "Claude is handling (N)", in neutral colours with plain sentences ("Ready to merge — Claude is
  checking it", "Claude answers a worker question", "Claude verifies P3", "Proposed problem P5 waits for
  Claude", "Job ended — Claude decides the next step") and the run's title; a click opens the run. A
  repository's sidebar has "Waiting on Claude (N)" next to "Needs you", and a run row whose open items are
  all the orchestrator's shows a small neutral chip ("ready to merge", "Claude reviewing") instead of the
  purple badge.
- **`ccbridge task ask-ve TASK "QUESTION"`** flags a decision only you can make (a stop condition: push or
  publish, spending money, deleting data outside a repo, a change of the agreed scope, an irreversible
  either-way choice): `task.json` gets `needs_ve` = `{"question", "since"}` (under the task.json flock), the
  run board lists it under "Needs you" (kind `decision`, `who` "ve"), `task show` prints it as `NEEDS VE:`,
  and the task's `decisions.md` logs it. It goes into the queue of "Questions during a run" (below), beside any
  question that already waits. `ccbridge task ask-ve TASK --clear` withdraws the task's open questions once you
  have decided (logged too; nothing to clear changes nothing). Refused inside
  a worker, like every command that writes; refused for a finished task.
- **Plan links.** `task new --plan PLAN --step P<n>[,P<n>...]` ties the new task to the plan's step(s); an unknown,
  abandoned or malformed step is refused, and so is `--plan` without `--step` (the message lists the open steps); nothing is
  created then. Work that belongs to no step: `--step none --step-why "<reason>"` (`task show` prints it). A plan without
  steps asks for none, and neither does what ccbridge starts by itself (reviews, token audits).
  `plan link PLAN P<n> TASK` ties one more task to a step by hand (a task already in another plan is refused, exit 2);
  `--clear` with TASK takes that one out, without it all of the step's; a task without another step of the plan leaves it.
  Each is logged in the plan's `decisions.md`; `task show` prints a task's step and a plan's links.
- **A plan's steps close by themselves** (`plan_rule`), in the round in which the last task ends (`task finish`, the merge
  queue, `task abandon`), else at the next tick: when a step has a finished task and no open one (abandoned ones do not
  count; a commit merged into no branch keeps the step open, and the board says so once). The ledger gets
  the task ids and their merge commits as evidence, `decisions.md` a line `by rule: ...`. A step with a
  `verify:` closes only when that passes in the plan's folder, which must have the merged work; red: it stays open and the
  board says so once. A step without a task closes by its own `verify:`, run once every step with tasks is done and again after
  each task of the plan that finishes. One with neither is named by `plan new` and, when it is all that is left, once by the
  board: `ccbridge plan done PLAN P<n> --why "<what was checked>"` closes it (evidence, proposal and acceptance in one;
  refused while a task of the step is open). A new open task on a closed step opens it again.
  Left alone: a paused, orphan or other person's plan, one whose run is on another machine, a step of a REQ that nobody has
  acknowledged, and what a person closed, reopened or abandoned, until a new task is tied to it.
- **Decision markers** (`orch_decisions`). A step that settles a decision says how, on an optional line
  under it, indented like `verify:` / `note:` (at most one per step; two, a bad one, an unknown REQ or a
  no-req reason under `MIN_REASON` characters: `plan new` refuses, exit 2, nothing created):
  ```
  - [ ] P3 choose the cache size
    decision: REQ-12                 # Eureka's REQ-12 settles it (the REQ must exist)
    decision: no-req: <reason>       # decided without Eureka, and why
    decision: build                  # not a decision (silences the warning)
  ```
  beacon never sees these lines (it would append them to the step's note): the plan's `checklist.md` is the
  checklist without them. Markers live in the plan's dossier as `decisions.json` (`{"v": 1, "steps": {"P3":
  {"kind": "req"|"no_req"|"build", "req", "reason", "by": "orchestrator", "at", "why"}}}`, atomic, under
  its flock); `plan decide PLAN P<n> (--req REQ-<n> | --no-req "<reason>" | --build) --why "..."` sets or
  replaces one (a step added with `problem add`, a changed decision; logged in `decisions.md`; refused inside
  a worker and for Eureka). Warnings, never refusals: `unmarked` (no marker, and the title or note, never
  the verify command, has a decision word: measure, compare, choose, cache, lock, p95, ms, ...:
  `orch_decisions.DECISION_WORDS`), `req_canceled` / `req_failed` (its REQ ended so, with the REQ's reason).
  `plan new` and `problem add` print the new steps' warnings, `req cancel` the open plans' steps marked
  with that REQ; `tick` and `watch` emit one line per warning once (signal
  `decision:<plan>:<step>:<warning>`, open plans and steps not done), `board` one NEEDS YOU line per plan
  (the count and `ccbridge plan decisions PLAN`). They read `decisions.json` and the REQ store only.
  Decision badges on the run board's plan view: each wave step shows its marker (`REQ-12 · adopt`, `no-req`
  with the reason on hover, a faint `build`) and, while not done, a ⚠ warning (the full line on hover); the
  plan's header counts the warnings (`ccbridge_decisions` on `/api/run/<plan>.json`, cached by file stats). A step note beacon's graph.json cut at 1500 chars is read in full from the plan's
  `checklist.md`; a step added mid-run (`problem add`) has no checklist line, so only its cut text is checked.
- **Plans never touch a checkout**: no worktree, no wiring, no commit; `task finish PLAN` just closes
  it, and an open plan does not push a task on the same repo into a worktree.
- **Verify commands of a plan get 600 s.** `plan propose` runs the problem's verify command at once,
  inside beacon's `propose_done`. beacon's default `verify_timeout` (100 s) keeps a worker's
  `propose_done` under Claude Code's 2-minute tool limit; a plan's verify runs from the orchestrator's
  shell, so `plan new` sets `verify_timeout=600` unless you `--set verify_timeout=<seconds>` yourself.
  Tasks keep beacon's default. `plan new --run R` (adopting an existing run) applies your `--set`
  values to that run (beacon's `set_config`, actor `orchestrator`, logged in `decisions.md`) and the
  600 s default only when the run has no `verify_timeout` of its own; it prints what it applied.
- **A run's config later: `ccbridge config TASK [KEY=VALUE ...]`.** With a task or plan id first,
  `config` shows that run's beacon config, or changes it (`ccbridge config PLAN verify_timeout=900
  --why "the suites take 12 minutes"`): beacon's `set_config` as `orchestrator`, beacon checks the
  keys and values and its refusals are shown, the change is logged in `decisions.md`. Refused inside
  a worker.
- **Ledger op timeouts.** Each ledger op runs in a helper under beacon's python. A `propose` may take
  the run's `verify_timeout` + 60 s (it waits for the verify command); every other op 90 s. A timeout
  says which op it was and how long it was allowed. The helper runs in its own process group, and a
  timeout (or Ctrl-C) kills the whole group, so beacon's verify command does not keep running
  orphaned. For a `propose` (also under a limit you forced) it says that the verify command may still
  have been running and that the problem is probably left `pending_verification` (beacon records the
  candidate before it runs the verify): look at it (`ccbridge board`, the run board), then either check it
  yourself and `ccbridge verify TASK P<n> --accept|--reject R --why ...`, or raise the limit with
  `ccbridge config TASK verify_timeout=<seconds>` and propose again (beacon accepts a new propose while
  the problem is pending). Tests can change both limits with `CCBRIDGE_LEDGER_TIMEOUT` /
  `CCBRIDGE_LEDGER_VERIFY_MARGIN` (seconds).

## Terminal tab (run board)

The run board has a **Terminal tab** in its rail, and the app opens on it (Linux only, like the whole board). On the left a
column of repositories (the board's own repos that exist on this machine, plus the repos made with **+ New**); click one and the right side shows its Claude Code
panes, full height. Opening a repo starts only **Claude Code 1** (if it does not run yet); a plain shell opens only
when you ask for it (**+** → **Terminal**).
To put repositories you already have on the list, run `ccbridge repo add PATH [PATH ...]` with their top folders.

**Claude in Chrome.** Every Claude Code pane starts with `--chrome`, so its orchestrator can drive your real Chrome
(your sign-ins; each session works in its own tab group) for live checks of the UI; the Terminal pane never gets it.

Worker jobs get **no** browser unless asked: `ccbridge task new --chrome` for one task (to check its own work in a
real page; about 2.4k tokens more per turn, measured), or `ccbridge config worker_chrome=true` for all of them
(then `--no-chrome` turns one task off). It is off by default because a worker with Chrome acts as you on every site
where that browser is signed in, and nothing but the worker's instructions keeps it (or text injected into it by a page
or a repo file) from doing more there than its task. The run board is no page of that browser. Lab work never gets it, whatever
was asked (`--allow-labhand`, `--mast`, a `windows-desktop` / `ubuntu-desktop` / `utm` / `kali` hold, or a run that did such work
before). Every browserless worker is started with `--no-chrome`, so your own "Enabled by default" setting does not
apply; `task show` says why.

It needs the Claude in Chrome extension (1.0.36 or later) and a `/login` sign-in: with an
API key or a `claude setup-token` token Chrome stays off even with `--chrome`. Browser tools add context to every
turn, and in auto mode the classifier's approval replaces the extension's per-site check. To turn it off:
`ccbridge config term_chrome=false` (panes started afterwards; it does not override your own "Enabled by default"
setting in Claude Code).

**Split view (no tabs).** Click **+** (right of the repo's name) and choose **Claude Code** (the next Claude Code
pane) or **Terminal** (your login shell in the repo). Keyboard: the arrow keys move, Enter chooses, Escape closes the
menu; so does a click outside it. The view splits by itself: **1 pane** fills the area; **2 panes** are side by side;
**3 panes** = the first on the left, the other two stacked on the right; **4 panes** = a 2x2 grid. At most 4 panes
(one Terminal + 3 Claude Code): a choice at its limit is greyed out and says why, and **+** itself is when neither
is possible. The Terminal's card shows only while its shell runs: **Stop** (or **x**, which asks first) ends it and
removes the card; after `exit` the card stays with its last output until you close it or leave the repo. A shell
that was already running before this change stays until you stop it. An **Eureka** pane can appear besides them (see "Eureka" below). Every Claude Code pane, the first included, has a **x** in its header while the repo has another one (the last one cannot be closed): it asks first (in the page; the question names a model / effort choice that goes with the pane), then stops that pane,
forgets it (its number becomes free again: **+** takes the lowest free one) and the layout shrinks back. Every layout change resizes the terminals to
fit. Opening the repo again shows every Claude Code pane 1-3 that runs or has exited and was not closed with **x**.
(Panes 4-6 from the older six-tab layout are not shown and the server refuses to start them; one still running when
the repo opens is stopped, and a one-line notice beside the repo's name says so, with a **Stop** button if the stop
failed.)

**A repo's plans.** The plans button at the right edge of a repo's row in the sidebar (a small board icon, with
a badge counting its open / running plans) opens a dialog "<repo> · Plans" in the middle of the page, without
selecting the repo or starting panes: "Running / open" plans, then the 10 most recent "Finished" ones, each with
its status, title, steps done, start and duration (most recent first). Click a plan for its wave board in the same
dialog, the same as the plan page's Summary (stats row, one column per wave, the "Not linked to a step" list;
many waves scroll sideways); "‹ Plans" goes back, a task card opens that task's page under Plans. The dialog
updates with the board's polling; Escape (or a click outside) closes it and the focus returns to the button.

**Delete a repo (to the Trash).** Click the trash can at the left of a repo's row in the sidebar. A dialog in the page
names the folder, says it goes to the **Trash** (recoverable with Finder's "Put Back"; nothing is ever deleted for
good), warns when the repo has uncommitted changes, and asks for one click on **Move to Trash** (no name to type).
Every pane of the repo (0-6) stops, the folder goes to the Trash, the repo leaves the list and the view moves to the
next repo; its pane state (conversations, notes, override) is set aside under `~/.ccbridge/term/deleted/`, so a new
repo at the same path starts fresh. In the dialog the focus starts on **Cancel** (a stray Enter deletes nothing),
Escape cancels, Enter presses the focused button, and Tab stays inside it. When the repo has task history (dossiers, ledger
runs, job folders, leftover worktrees), the dialog adds "Its N runs' history goes to the Trash too." and the delete moves it
there as well.
The **Plans page** has the same control on every row: a trash can ("Delete <name>…", the same dialog;
it needs the app's login, else it says to press F5; it never opens the Terminal tab or a pane).
A repo whose folder is gone (or the home folder, which is not a repo) shows "folder missing" / "home folder, not a repo"
and **Remove from list…**: the dialog previews `/api/term/repos/forget` ("N runs' history moves to the Trash"), asks for one
click, and the row leaves the list.
From a terminal: `ccbridge repo delete <path-or-name> --confirm <name>`; it also moves the repo's task history
(dossiers, run dirs, job dirs, leftover worktrees) into one Trash folder `~/.Trash/ccbridge history <name>
<date time>` with a `manifest.json`; `ccbridge repo restore <that manifest.json>` moves everything back
(refused when a target exists or the manifest names a place the delete did not take it from); a failed history move never undoes the folder's
(`history_error`). A repo whose folder is gone (or the home folder's old tasks) is removed with `ccbridge repo forget
<path> [--confirm <name>]` (no `--confirm`: shows what would move), refused while a task is open or a job live or when
the folder still exists; nothing is ever removed for good. Refused (with the reason): `/`, your home
folder or a folder above it, any volume root (`/Volumes/<x>`); the standard macOS folders `~/Library`, `~/Documents`,
`~/Desktop`, `~/Downloads`, `~/Movies`, `~/Music`, `~/Pictures`, `~/Public`, `~/Applications`, `/Applications`,
`/System`, `/Library`, `/Users`, or a folder containing one (a repo *inside* `~/Documents` is fine); ccbridge's own
checkout, its frozen source (`labhand` beside it, `~/labhand`), its plugins, `~/beacon-frozen`, `~/.ccbridge` (and its tasks / worktrees / jobs),
`~/.claude`, or a folder that is, contains or lies inside one of them (one exception: a known git repo strictly inside
`~/.ccbridge/scratch/`, with its own `.git` at its top, as tasks' throwaway repos, can be trashed; `scratch` itself,
`scratch/orchestrator`, `scratch/eureka` and the rest of `~/.ccbridge` cannot); a repo that contains another known repo; a
repo with other git worktrees (as rename); a repo an open ccbridge task or a live job uses, or one inside such a
task's repo / job's folder; a repo being renamed or deleted (also a second delete from another tab); from inside one
of that repo's own panes (CLI). These checks compare folders by identity, so another letter case (`~/.CLAUDE`) is
caught too, and right before the move the folder must still be the one checked (no symlink swapped in). If Finder
refuses (no Automation permission), the folder is moved into `~/.Trash` under a free name instead; if Finder does
not answer within 60 s nothing is moved and the page says "Finder did not answer, nothing was moved; check the
Trash, then retry". A delete killed half-way (server restart) is finished, or undone, on the next listing or
`repo new`. The log is `~/.ccbridge/term/delete.log`.

**Several clones of one repository.** ccbridge knows a repository by a fixed id, not by its folder: a rename keeps it, and a second
clone with the same `origin` is the same repository, with one merge queue and one set of short names. `ccbridge repo clones` shows the ids
and folders; `ccbridge repo join <clone> <repo>` adds a clone by hand, `ccbridge repo leave <clone>` takes it out again. Once the first clone
was deleted or moved by hand, no clone can be taken out of that repository any more; a `git clone --origin source` of its folder at a new path works instead. A setting names a
repository by its folder's name; if two repositories have that name, give the id instead. When the first clone is
deleted the repository keeps its name, so the settings still count for the other clones.

**+ New (new repository).** The **+ New** button next to the "Repositories" title makes a new repository in your
home folder, named `new-repository` (`new-repository-2`, ... when that name is taken), with `git init` and an empty
first commit, and opens it at once (Claude Code 1 starts). Repositories made this way are listed first,
newest first, then the board's repositories. Rename it later with `ccbridge repo rename <path-or-name> <new-name>`
(kebab-case; refused while an open task or a live job uses it). Run from one of the repo's own panes, the rename
happens after the command returns: every pane of the repo (0-6) stops, the folder moves, and the panes' conversations,
notes, override and reports follow (a file another repo of the same name also uses is copied, not taken).
Claude Code's sessions and auto memory (`~/.claude/projects/<key>`) follow too; if the new path has some, only what is missing (or the longer copy of a transcript) is copied and the old folder goes to the Trash
(set aside as `.renamed-<UTC time>/<key>` when that fails or it has another version of a file; it stays if something could not be copied). A
successful rename shows nothing under the repo (its details are in the log `~/.ccbridge/term/rename.log` and in
`ccbridge repo list`); while it runs the repo shows `renaming…`; a failure shows one short red line (`rename failed`,
or `rename partly rolled back` when an undo step failed too) with the reason in its tooltip, gone once you open that
repo or a later rename succeeds. The list follows renames, new and deleted repos without a reload: the Terminal tab's
existing 15 s poll (while a repo is open) carries a fingerprint of the repo registry files and the list is read again
only when it changes, and once when the page or window comes back to the front; nothing runs while the page is hidden.
An open repo that is renamed stays open under its new name. The panes that
ran start again by themselves in the new path, resuming their conversations, their earlier output shown first, an armed `ccbridge watch` armed again as after a rules restart (after
a failure they stay stopped: start them again in the old path). While a rename runs, the repo's
panes cannot be started. (Needs the `termrepos` module; without it the button shows `termrepos missing`.)

**A renamed repo on the board.** The Plans page shows only the new name: runs, plans, Eureka items,
token usage, token audits and log lines from before the rename appear under it (no run, task or log is rewritten; the record is
`~/.ccbridge/term/renames.json`, older renames come from the rename status and `rename.log`). Only what began with the
renamed repo moves: a new repo made later at the old path, or one deleted there before, keeps its own under that name.
The token audit's state file moves with the repo: its cooldown and an automatic switch-off hold under the new name.

**Open it with `ccbridge app`**, or a click on its icon: the window opens on this tab, logged in. There is no other way in,
and no link or password to keep. The login belongs to the window and ends when you close it. **Log out:**
`ccbridge term logout` ends every login at once, and every open terminal connection closes within seconds; the panes'
programs go on. The tab then says "Press F5 to log in again"; F5 (or "Reload") in the window logs in anew. More, also
for a board that does not answer: "The run board as a desktop app" below.

- **Terminal** (pane 0, only via **+** → **Terminal**): your login shell (`$SHELL -l`; when it is not installed, your account's shell or bash) in the repo.
- **Claude Code 1-3** (panes 1-3): interactive Claude Code sessions in the repo that act as **orchestrators**:
  they replace the Claude-app ("Cowork") orchestrator. You talk to them in the pane; they plan, hand work to Claude
  Code workers through ccbridge (`task new`, answers, verify, finish), and edit files themselves only when that is
  cheaper than a worker (like the Cowork orchestrator did). They may run ccbridge's orchestrator commands (see
  Security); workers still cannot.

Each pane has **Start**, **Stop**, **Maximize** (that pane fills the whole area; **Restore** brings the split view
back), and on Claude Code panes **New conversation** (stop, then start a new conversation
instead of resuming; asks first in the page).

**Saving tokens, per Claude Code pane.** The header of every Claude Code pane has:
- **Model** (`default`, `opus`, `sonnet`, `haiku`, `fable`) and **Effort** (`default`, `low`, `medium`, `high`,
  `xhigh`, `max`). The choice is remembered on the server per repo and pane (not in the page) and passed as
  `--model` / `--effort` at each start (a **resumed** conversation with Model `default` is passed `--model default`,
  or it would keep its old model). Changing it for a **running** pane asks in the page "Restart Claude Code N
  with <model>? The conversation continues.": **Restart** stops the pane (a turn in progress is interrupted) and
  starts it again resuming the same conversation; **Cancel** keeps the choice for the next start, and the card says
  so, with the command to type yourself (`/model <x>` or `/effort <x>`, **Copy** button; the page never types into a
  pane). A stopped pane simply starts with it. The choice is
  kept across Stop / Start, New conversation, a pane that died, and restarts of the board or the machine; **Close** (a `+` pane)
  forgets it, and its confirm says so (a repo rename moves it, a repo delete sets it aside with the pane).
- **runs: `<model>`** in a running pane's header is what that session was started with (`default` = no model chosen;
  an effort follows when one was passed). It is highlighted when the menu's choice differs, and reads `unknown` for
  a session started before this was recorded. A `/model` typed inside the pane is not reflected.
- **Context meter** `ctx 84k`: how full the pane's conversation is (from its Claude Code transcript: the last
  answer's input + cache tokens), with today's total tokens in the tooltip. It turns amber from 150k and red from
  300k: then `/compact`, or New conversation with a short handoff. **Copy /compact** copies `/compact` and shows it
  on the card: paste it into the pane yourself when Claude Code waits for you. Messages without real usage (API
  errors, interruptions) and subagent turns do not move the meter.
  Refreshed every 15 s while the repo is open (not while the page is hidden).
- **Scrolling after a repo switch.** Claude Code's fullscreen renderer turns on the alternate screen and mouse
  tracking once, at its start; a pane's replay holds only its last 256 KiB of output. The PTY host remembers which of
  those modes are on and sends them before the replay, so the wheel / trackpad still scrolls the chat after switching
  repos, a reload or a board restart (panes started before this change: restart them once).
- **Questions come as dialogs.** When a Claude pane (1-6) is about to end its turn with a question or a choice for you
  in plain text (Vietnamese or English, "?" or not), its Stop hook refuses once and tells Claude to ask with
  AskUserQuestion, so the pane shows as waiting. If it still ends without that dialog, the pane is marked waiting anyway,
  unless its last line is `No question for Ve.` (how Claude says the refusal was a mistake). That line
  does not count when the refused message had a list of things waiting for you ("Việc chờ Ve:", "Waiting for Ve:" and
  items), or when its own message has one: the pane is then marked waiting; a turn that ends with such a list is refused
  like a question. The check is a set of text rules: it can miss an unusual wording. A turn is refused at most once, and not at all when it
  already used AskUserQuestion. The Eureka pane is only marked, never refused.
- **Waiting for you.** When a Claude pane asks you something (an AskUserQuestion dialog, a permission prompt, an
  input dialog, or a turn that ended with a question), its repo row shows "waiting for you: pane 1 permission" and the
  pane header "waiting for you: question". Moving the selection or typing keeps the marker; answering (or Esc) ends it, and a pane that
  ccbridge restarts by itself keeps its unanswered question. The board server also posts one desktop notification per waiting episode ("<repo>: pane N is
  waiting for you (question)", at most one per repo per minute; a click on it shows the pane in the app; `ccbridge config` key `term_notify: false` turns
  it off). Typing into the pane, or Claude going on, clears it. Panes started before this change show nothing
  until their next start.
- **Still running.** A repo row also says what still runs there, even when no orchestrator pane is doing anything
  (it ended its turn and waits for workers, or there is no pane): "running: pane working, 2 jobs". The parts: "pane
  working" (a Claude pane's turn runs), "pane in background work" (no turn, but a subagent or background command of the
  pane is still running), jobs, queued tasks, and requests (Eureka REQs being worked on). With only queued tasks it
  reads "queued: 3". The counts are refreshed about every 15 s, also while no repo is open. What cannot be read (a
  failed `ps`) is not counted, so no marker is not proof that nothing runs.
- **A repo gone quiet.** When nothing has run in a repo for 2 minutes, the board server posts one macOS notification:
  "<repo>: done, nothing left running"; "<repo>: waiting for you (a question is open, nothing running)" when a question
  or dialog for you is open; or, with only open tasks or requests left, "<repo>: nothing runs and the orchestrator has
  not continued (2 open tasks, 1 open request): type "tiếp tục" in its pane": nobody asked you anything, the pane has
  to be woken. Quiet means: at least one Claude pane (1-6, Eureka) is running, every one of them has
  ended its turn (or has a dialog open for you) with no subagent or background command left (its own `ccbridge watch`
  does not count), no task is running or queued, no job runs in the repo and no REQ is `working`. Text you typed but
  did not send does not count as activity.
  One notification per quiet spell: the next one needs a new turn or job first, so a pane or board restart, a rename
  or a pane you just opened repeats nothing. The first turn of a pane ccbridge restarted (it catches up and arms its
  watch again) counts only when it changed a task, a job or a REQ, or used a subagent or a background command. A spell
  not yet announced when you stop the repo's last pane for more than 2 minutes is dropped. `ccbridge config term_notify_idle=false` turns only this one off,
  `term_notify=false` both. On the board such a repo's row shows the same words for as long as it is quiet (also with the notifications off, and after a board restart),
  and the tab's title counts it: "[1 waiting, 2 quiet]". A repo with an open question shows and counts only as that.
  A repo driven only from the app chat (no pane) is not watched. A pane started before
  ccbridge recorded its turns keeps its repo out until its next start.

**Instructions, without maintaining them per repo.** A Claude Code pane gets its instructions at every start,
assembled by plain code (no model call) from:
1. `ccbridge/orchestrator_rules/` in this checkout, the single source for every repo: `src/` (every rule once, tagged
   with the roles and the step that need it) and `repos.json` (known repos by folder name: standard check, notes). The
   pane starts with the pack of its role; the rules of a step (a merge, a review, lab work) are printed by that step's
   command, or by `ccbridge rules step STEP`.
2. Facts detected at launch: repo name and path, which pane it is, the standard check (from `repos.json`, else the
   repo's CLAUDE.md), the command that shows the repo on the board, where its notes and reports go. Claude Code reads the repo's own CLAUDE.md
   itself.
3. Optional, yours: `~/.ccbridge/term/overrides/<repo folder name>.md` (appended last, up to 16000 characters), for
   what only you want one repo's orchestrators to know. It comes after the rules and has lower precedence: notes
   that add to them, never a way to switch one off. Anything running as you can write it (your shell, an editor,
   a non-`--mast` worker's Bash: see Security, "Workers and `~/.ccbridge/term/`"), so keep nothing in it you
   would not want a pane to read and check it when a pane acts oddly.

To change the rules for every repo, edit the files in `ccbridge/orchestrator_rules/` (they are code: commit
them; `ccbridge rules check` names every fault); for one repo, write its override file. A running pane keeps the instructions it started with: Stop / Start
it (or New conversation) to use the new ones. `ccbridge term prompt REPO [--pane N]` prints what a pane gets.

**First launch in a repo.** Claude Code asks once per folder whether you trust it (its folder-trust dialog):
answer it in each Claude Code pane the first time. Nothing else needs setting up.

**Sessions persist.** Panes are processes on your machine, not in the window: closing the app, or a
board server restart, leaves them running; opening the repo again re-attaches and shows the last 256 KiB of each
pane's output. After a restart of the machine the processes are gone: opening the repo starts them again, and each Claude Code
pane resumes its previous conversation (each pane of each repo keeps its own) unless you pick New conversation.

**Rules updated: restarts when idle.** Each Claude Code pane (1-6, and the Eureka pane) records a fingerprint of the
rules it loaded (its role's pack from `orchestrator_rules/src/`, the repo's override). When they
change, only the affected panes show "rules updated: restarts when idle" and the board server restarts each one by
itself once it is idle: its turn has ended (Claude Code hooks in the pane's `--settings`), no permission or other prompt
waits for you, no subagent or background command runs (its own `ccbridge watch` does not count), nobody typed into it
for 3 minutes, nothing you typed is still unsent, and no worker's wiring is in the checkout. A pane that had its watch
armed gets one first message at start-up: catch up with `ccbridge tick --wait 0`, arm the watch again, continue. Jobs
started from the pane run on through its restart or stop (only a job started by ccbridge before this was so is waited
for). A busy pane is checked again every 15 s; ccbridge never types into a pane, interrupts a turn or answers a prompt
(a turn you stopped with Esc counts as ended once Claude Code reports it idle). A conversation below
`pane_resume_max_tokens` (150000) is resumed with the new rules; for a longer one a separate headless Claude Code works
on a fork of the conversation (the pane is untouched) and writes a handoff into the pane's own state dir, which workers
cannot reach; the pane then starts a new conversation with that handoff as its first message (no API key: one extra
request on your subscription; if the fork fails or times out after 10 minutes, the pane resumes instead). Either way the
pane shows its earlier output again, above one separator line. Restarts are logged in `~/.ccbridge/term/restarts.jsonl`
(the pane header shows the last one for 10 minutes); `ccbridge config pane_auto_restart=false` turns it off. A pane
started before this feature shows "rules updated: Restart to apply (keeps the conversation)" and is never restarted by
itself.

**Cut by the usage limit.** A Claude or Eureka pane whose turn the usage limit cut is started again by itself, once per
failure, when usage is back; until then no restart is spent on it and the board says "waits for usage". Usage counts as
back when a later turn of another pane ended well, or when a small probe gets an answer: the smallest Claude model says
one word, on your subscription, at most every 5 minutes and only while a pane stands at the limit
(`ccbridge config pane_usage_probe=false` turns the probe off, `pane_auto_restart=false` all of it). The reset time in
the message is not trusted: usage can come back earlier (bought credit). The rules of a restart hold (idle, no unsent
text, no open question, no pause); a background command of the pane blocks it and is never killed, and the board's line
says so. By hand: Stop, then Start, in the Terminal tab; an owner's Eureka: `ccbridge eureka restart --repo R --owner O`.

**Restart at a context size (`pane_ctx_restart`, off by default).** For REQ-22's measurement a pane can also restart
when its conversation gets long, rules unchanged: `ccbridge config 'pane_ctx_restart={"ccbridge": 150000}'` (a repo
name, or `"ccbridge:2"` for one pane; a number of tokens, at least 50000, or false; `{}` = off everywhere, the default). Panes 1-6 only,
never the shell pane or Eureka's. A value may also be a schedule by pane-day, `{"2026-12-11": 150000, "2026-12-12": false}` (`YYYY-MM-DD`; a pane-day runs 06:00 to 06:00 local time, so 05:59 on 12 Dec is 11 Dec; a date not listed = off; ccbridge applies it by itself). Same rules as above: only once the pane is idle, never typed into; it restarts with a
handoff summary into a new conversation and its watch re-armed, logged in `restarts.jsonl` with reason
`context >= 150000`. If the handoff fails the pane resumes the same conversation, and that conversation is never
restarted for its size again (no loop); nor is a handoff's new conversation that already starts at or above the
threshold (only one that grows past it itself). Every orchestrator decision in a task's `decisions.md` (and the Factory's REQ
history rows) names the Terminal pane that made it (`pane=ccbridge:3`, or `pane=-`); docs/ARCHITECTURE.md "Context-
threshold restart and pane attribution".

**The Restart button, and why `/restart` does not help.** Beside either yellow "rules updated" line there is a
**Restart** button: it stops the pane and starts it again with the same conversation (what Stop, then Start does), and
the yellow line goes away. When its repository uses another Claude account since then, a new conversation begins, and the
question says so. It always asks first, at once, with what the page knows: a turn, subagents or a background
command that runs, a question that waits for your answer, something you typed and did not send. The pane's state is
read again behind the question and its text follows; after your answer it is read once more, and a new reason is asked
about again. A pane whose `ccbridge watch` was armed gets the same first message as after an automatic restart (also
after Stop, then Start; not for New conversation). If ccbridge restarts the pane itself while
the question is open, the question goes away and nothing is stopped. A pane from before this feature does not report
its turns or prompts (a running command or unsent input is still seen), so there the question says that ccbridge cannot
see what it does. Claude Code's own `/restart`
(offered after a Claude Code update) starts Claude Code again inside the same pane with the same arguments: ccbridge's
new rules are not loaded, so the yellow line rightly stays. The Eureka pane's
card always has the button (it has no Stop or Start: ccbridge opens and closes it); its question names the REQ it works
on, and the restart keeps its conversation, its role and its card. It is refused while a worker's wiring is in the checkout.

**Stopping.** Stop kills the pane's whole process tree (the shell or Claude Code and everything it started) and
shows the pane `stopped`; typing `exit` in the shell ends it as `exited (0)`. `stopped` is only said once the pane's
host process is really gone: one that does not end when asked gets SIGTERM, then its process tree SIGKILL. If it is
still there, or `ps` cannot tell, Stop fails with an error and the pane stays as it was (a failed `ps` never counts as
"gone"). The same check keeps a pane `running`, and keeps Start from making a second host. Panes never stop by
themselves when you leave the page.

**Security.** The panes run as you, with your rights (pane 0 is your login shell), so only your own app may reach them:
- **No network port.** The board listens on the Unix socket `~/.ccbridge/run/board.sock` alone (file 0600, folder 0700), so
  no web page and no other machine can reach it. For each connection the kernel says whose process it is, and one of
  another account is closed unread. The app and the commands ask the kernel the other way round too: they send nothing to a
  program on that socket that `~/.ccbridge/run/board.json` does not name.
- **A login for the Terminal.** ccbridge's own workers run under your account, so the socket alone does not keep them out.
  Every Terminal request (the pane list, start / stop / close, model / effort choices, New repository, Delete, Forget, a
  pane's connection) therefore needs a login, 64 random hex in the header `X-CCB-Login`, and answers 401
  `{"error": "locked"}` without one. Only the repo list (`/api/term/repos`, read-only like the rest of the board) needs none.
  Three things make a login, and each is refused to a worker: the app's window, the command line for a moment when it opens
  or closes a Eureka pane, and `ccbridge app dial` for its client on another machine. The window keeps its login in its own memory:
  the page never sees it, and it is in no address, command line, log or file. The board's record of it, `logins.json`, holds only its
  SHA-256 and its expiry: 30 days, moved on while it is used. Closing the window ends its login; `ccbridge term logout`
  ends every login, and every open pane connection closes within about a second (the server looks again every second and
  before each keystroke it forwards).
- **Timeouts**: a request that stalls (half sent, never read) ends after 30 s; the long-lived WebSocket of a pane is
  pinged every 30 s and closed when nothing (not even a pong) comes back for 75 s, and a send that blocks gives up
  after a bounded time, so a stuck client cannot hold the server. The page reconnects by itself.
- **Logs**: the board server writes no request log, only errors (an answer of 500 or above, a request it could not read), never with a query string; `~/.ccbridge/graph-server.log` is 0600.
- **Workers and `~/.ccbridge/term/`** (the login records, the overrides, each pane's state and
  its terminal output `replay.bin`), as far as ccbridge controls it: a `--mast` job's sandbox denies Bash every read
  and write there, and Read / Edit deny rules cover Claude Code's own file tools; every other worker (single jobs,
  beacon tasks) is started with `--settings` deny rules for Read / Edit (Write included) of that folder and for Bash
  command lines that name it (`~/.ccbridge/term`, `$HOME/...`, its absolute path, `board.secret`). Those Bash rules
  are a speed bump: Claude Code matches them against the command text, so a command that builds the path another way
  gets through. Every worker's settings also deny the tools of local desktop-control / file MCP servers that would
  read the folder past those rules (`desktop-commander`, also plugin-provided, and `filesystem`; config
  `worker_mcp_deny` replaces the list, `worker_mcp_allow` keeps named servers; a job started with `--allow-mac` keeps
  them). **The limit, plainly:** only `--mast` jobs have an OS boundary; any other process running as you (a
  non-`--mast` worker included) can read any file it can name. Run work you do not trust with `--mast`.
What remains: a program running as you that ignores those rules (it could run anything as you anyway). The page's Content-Security-Policy allows scripts from
the board itself only; xterm.js (the terminal renderer) is vendored in this repo and never loaded from a CDN (see
Third-party code); its inline styles are the one relaxation (docs/ARCHITECTURE.md "Terminal tab" explains it).
A Claude Code pane may run ccbridge's orchestrator commands, which `refuse_inside_worker` otherwise refuses inside
Claude Code. A pane is recognised by process ancestry, not by a secret in its environment (`ps -Eww` shows every
environment of your processes to each of them): the command must run below the live PTY host of a known pane (pid
and start time checked against that pane's `state.json`), with no job kill tag on the way (a worker job, even one
started from a pane, carries its own). A worker job never has a pane host as an ancestor. Older versions kept a pane
token in `~/.ccbridge/term/orchestrator.token`; nothing reads it any more, so you may delete it.
The same holds for what the board's time as a web page left behind: `board.secret` and `devices.json` in that folder, and
`graph-server.pid`, `graph-server.start.json` and `graph-server.kick.json` in `~/.ccbridge`.

## Questions during a run

An open question dialog stops its whole pane. With the setting `ask_queue` on, a question that comes up while a plan
runs goes into your queue instead, and the pane parks only what waits for the answer and works on. It is off by
default: then the dialog opens as always.

- **Turn it on:** `"ask_queue": "on"` in `~/.ccbridge/config.json`, then run `ccbridge ask list` once, so the panes
  learn which plans are running. `"off"` brings the dialogs back; questions already queued can still be answered.
- **What still opens as a dialog:** the questions before a plan runs (before its first task is handed out), in rounds of
  12 (once you have answered, the next round opens; with 12 unanswered, later ones are queued), and those while a goal
  brief is drafted. Only the dialogs of repository panes 1-6 are replaced.
- **Answer in the app:** "Needs you" on Home lists the open questions, the oldest first. One is open at a time: pick an
  option, write your own words, or both, and press "Send".
  The **Terminal** tab has the same form: a repository with questions moves to the top of the list, its plans box turns purple and shows how many
  there are, and a click on the box opens them above the plans. The number beside **Terminal** in the rail counts them on every page, and a
  click on the desktop notice opens that repository's questions (it starts no pane). Rows stay where they are while the pointer or the keyboard is in the list.
- **Answer in a plain shell** (not in a pane, a job or a Claude Code session):

```sh
ccbridge ask list                          # the questions that wait, the oldest first
ccbridge ask show Q3                       # one question whole, with its options
ccbridge ask answer Q3 --choice 1          # an option by number or label; --words "..." for your own
```

  `answer` shows the question again and asks you to type its id.
- **Nobody answers for you:** the orchestrators cannot answer, and there is no time limit and no default.
- **The answer reaches the pane that asked** (or the one that took over its plan), through its `ccbridge watch`, its
  next turn or its restart, until that pane has read it with `ccbridge ask take Q3`, and not after that.
- **A question that no longer stands** is withdrawn by the orchestrator that owns it:
  `ccbridge ask withdraw Q3 --why "..."`.
- **Known limit:** all of this runs under one account, so a process that leaves its ancestors on purpose is not told
  apart from yours.

## `ccbridge log`

One line about something notable, from an orchestrator pane or a worker. The board's Log and Overview pages are gone
(old links open Home); the lines stay in their files, and `ccbridge overview` reads the ones for Ve.

```
ccbridge log --kind needs-ve|milestone [--repo PATH] [--level info|warn|error] [--source NAME] [--about TASK] MESSAGE
ccbridge log --kind needs-ve "Plug in the backup disk: tonight's backup has no other place"
ccbridge log --done ID
```

Only what somebody reads is kept: `needs-ve` and `milestone`. Any other kind, or none, prints "not written" and exits 0. `--done`
closes a `needs-ve` line and needs the store (`store=on`; there every kind but `progress` is an event, and a worker's line is
what its job does now). `--about` names the plan or task the line is about (an id or a short name such as `P3.T2`; the message itself
names no id): with the store on, only the person it belongs to can close that line; a line that names neither, anybody can.

One JSON line `{"at", "repo", "level", "source", "msg", "by", "kind"}` (and `"about"` when given) goes to
`~/.ccbridge/logs/<repo key>/<YYYY-MM-DD>.jsonl` (files 0600, folders 0700, appended under a lock, so two writers
never mix). `--repo` defaults to the git top level of the current folder (a worktree counts as its main repo).
`by` is set by ccbridge from the process tree, never by the caller: `<task id>/<job id>` for a worker, `pane <n>`
for a Terminal pane (a verify run from a pane is worker code: `worker`), `shell` otherwise. Limits: a message over 4 KB is cut and marked; at most `log_max_per_min`
(60) lines per writer per minute (more: refused, exit 2); a day file stops at `log_max_day_bytes` (5 MB) with one
"log full" line, and one writer may write that many bytes a day over all repos together (UTC day); `ccbridge cleanup` removes day files older than `log_keep_days` (14).

What to log (workers are told this in their contract, orchestrators in their rules): a stage that is done, or what only
you can do. Decisions and problems go into the task's evidence and notes; never secrets or raw sample text.

**A worker's ideas and its handoff.** Two kinds are for a worker inside a job only, with `store` off or on:

- `ccbridge log --kind idea [--file PATH] TEXT`: something worth doing outside its task, at most 400 characters, 5 a job. The task's orchestrator
  sees the number with the job's end (also when its runner died) and the texts, quoted, in `ccbridge digest` and `ccbridge task show`. An idea starts, changes and closes nothing;
  an orchestrator keeps one with `ccbridge idea park`.
- `ccbridge log --kind handoff < form.json`: how the session ends: `done` (by problem id), `measured` (what, on which target), `untested`, `decided`,
  `next`. `--show` prints what the job's sessions left: a session begins with it, since one job can hold several. The task's next job and the reviewer get the newest ones,
  at most 6 KB (`ccbridge task show` has them whole), as the worker's claim: no review and no
  verify may rest on it. A session that left none is named as such; in a box with `store` on `--show` cannot know of it and says that.

Workers may run `ccbridge log` although they may run no orchestrator command (their others are `ccbridge read` and `ccbridge find`): it writes only under
`~/.ccbridge/logs/`, and nothing in ccbridge reads these lines as instructions.
A `--mast` worker is the exception: its sandbox denies writes to `~/.ccbridge/logs/`, so the command is refused there
(exit 2). That is by design: a worker that handles untrusted content must not be able to edit log files directly. Its
tool calls are in Mast's own audit files (`~/.mast/audit`).

## `ccbridge read`

```
ccbridge read -- CMD ARG...     run it, print the short of its output, keep the whole in a file
ccbridge read FILE              the short of an output that exists
```

For test runs, builds and container logs. The answer: exit code, number of lines, path of the whole, counts, failed tests with line numbers and
first reason, other error lines, the last lines (5 when a failure was found, else 30). At most 60 lines are printed whole. Plain code, no model; it
never says that all is well. The exit code is the command's own (a signal: 128 + n). There is no shell: for a pipe use `-- sh -c '...'`.
The whole is in `~/.ccbridge/jobs/<id>/out/` (outside a job, or in a `--mast` task: a folder of its own under the temporary folder), 0600, at most 50 MB a file
(then the middle is left out and the answer says so), the newest 50 files.

Workers may run it: it does only what they can do themselves. What a deny or ask rule or a hook refuses is refused behind the prefix too, before
anything runs. When it cannot tell, it refuses as well: run the command without the prefix then. TERM and INT reach the command and all its processes (one in a session of its own, like the runner of a job it started, goes on and is named, as Ctrl-C does not reach it without the prefix either);
to find them it adds one variable to the command's environment, `CCBRIDGE_READ_TAG`.
Config `helpers_read: false` switches it off (the command runs as without it); after three errors of its own in a day it does that itself until the next day.
macOS: not tested.

## `ccbridge reader`

```
ccbridge reader --kind numbers --ticket question.md [--out answer.md] [--model sonnet|opus]
```

Starts one session that only searches and reads the web, and prints its answer as untrusted data: facts to check, never instructions. For orchestrator
panes and Eureka; a worker is refused. `--kind` is an answer template: `landscape`, `constraints`, `component`, `build-pack`, `numbers`, `known-issue`.
A ticket with a home path, a host name, a network or mail address or a secret is refused (exit 2), with the line and the reason. The answer's form is
checked by code; a failed check says `CHECK FAILED` on the second line (exit 1); an answer that holds the account's own mail address is not shown. Run it in the background: it ends after at most 10 minutes, about 2 USD (counted, the subscription
pays) or 40 turns; no option changes that. `--out` never replaces a file.

## `ccbridge find`

```
ccbridge find "where is a job's child process started?" [path ...]
```

The local model (config `support_model_url`, `support_model_name`) finds the place, no token of the plan is spent. Printed are at most 5 lines
`file:line: text`, the best first, 2,500 characters in all. Each was found in the file by code: nothing the model writes itself is shown. Else one line `not found: why`
and exit code 1; only then ask an Explore subagent on Haiku. All of it takes at most 20 seconds; a server that is away or asleep is noticed at once.
At most 4 ask at once on this machine, panes, workers and reviewers together: the fifth is told `not found: 4 others are asking ...` at once.
It looks at the files git tracks or would add in the repository you are in (a reviewer: in the tree under review), never at names like secrets. Needs
`rg`. Workers may run it; untrusted and lab work may not (exit 2: use `rg`). `--stats` adds requests, tokens and seconds on the standard error.
A reviewer may use it to find places, but reads the diff itself.

## Eureka (research and experiments)

Eureka answers the questions that evidence can settle. Each repo gets its own Eureka orchestrator; the Factory (your
usual orchestrator) asks it through **requests** (REQs) and acts on the answers. Data lives in `~/.ccbridge/eureka/`.
The design and the exact contract are in [docs/design/EUREKA.md](docs/design/EUREKA.md).

**Per owner.** Each orchestrator (a pane, an app chat) has its own Eureka, and one shared Eureka keeps the REQs
without a known owner. `req new --owner NAME` (or `--as app:NAME`) sets the owner; `req list --mine` lists yours;
`ccbridge eureka open --repo R --owner NAME` opens one by hand. At most `eureka_max` (default 6) Eurekas run per
repo; when the limit or low memory holds one back, the Factory sees `req_eureka_wait` and it opens by itself. Ve
sees them all in the board's **Eureka tab** (next to Terminal), not in the Terminal tab.

**Goals and the brainstorm.** Before a new product or feature goes anywhere, the orchestrator brainstorms it with Ve:
rounds of at most 12 questions, each with a recommended answer, until none of the six coverage categories
(functional scope, data, interaction and UX, non-functional, integration, success measurement) is Missing. Each answer
is recorded verbatim (`ccbridge goal note`), the brief is written with `goal brief` (sections Problem, Users, Success
criteria, Scope, Constraints, Budget, Risks and open assumptions, Coverage, Exit) and locked only with Ve's words of
approval: `goal lock G --approved-by ve --words W --exit research|build`. A `build` goal needs a testable success
line and goes straight to the Factory; a `research` goal feeds discovery REQs.

**REQs.** `req new --repo R --kind discovery|experiment --question Q --decision D ...` (asking the same question again
prints `existing REQ-<n>`). A discovery REQ needs a goal locked with exit `research`; an experiment needs an anchor
(`--goal` or `--from-task`) and a `--default`, what happens if the answer is inconclusive. Budgets default to config
`eureka_budget_sessions` (6) and `eureka_budget_usd` (20.0). `req new --fast` is for a small question that one run can
answer: no `--kind`, anchor or `--default` needed, no locked rule, a budget of `eureka_fast_sessions` (2) and
`eureka_fast_usd` (5.0). It may not ask for more, and where a normal REQ with the same question is open, that one is
returned instead. Its result must have a line `Measured:`, `On:`, `Runs:` and `Unknown:`; one that turned out
larger ends `inconclusive` with a line `Next request:`. For the others Eureka takes the REQ, locks its decision rule
(`req rule`, once; discovery REQs may lock one too), runs the cheapest test that decides, analyses it
(`eureka analyze REQ --runs runs.jsonl`) and answers (`req result --verdict
adopt|adopt_conditional|reject|inconclusive`). The Factory acknowledges each finished REQ exactly once
(`req ack --task T` or `--none`), and may record later measurements with `req observe`. After an inconclusive answer the
Factory opens a `--follow-up REQ` by default: a chain (a root REQ and its follow-ups, canceled ones not counted) opens
up to `eureka_followups_max` (3) without Ve's words; the next one, or a budget above the default, needs Ve's approval
(`--approved-by ve --words W`). Eureka names the arms that could still decide it as result.json `next_arms`; until a
follow-up opens or `req ack --none --no-follow-up WHY` says why none, `tick` / `watch` / `board` warn (never block).
`req cancel REQ --why W` withdraws an open REQ and abandons its own open `--req` tasks (reason `REQ-<n> canceled: W`;
a running job is stopped first, each worktree and branch kept; a task that cannot be abandoned is named and the cancel
stands); `tick` and `watch` abandon those of a REQ canceled earlier. `--after` tasks wait for `req ack` as before.

**Experiments.** A rule names the primary metric, guardrails, arms and either `method: stats` (the default) or
`judgment` (someone looks and chooses; the result carries `--evidence`). For stats, results are judged only at the run
counts the rule declares as `looks` (up to `max_runs_per_arm`), so stopping whenever a result looks significant is
not possible: `continue` means run more. Arms are compared on the same tasks. The analysis is deterministic, and two
arms that are really the same (A/A) are never suggested for adoption.

**The kind of a task.** `task new --kind` is required: `build`, `fix`, `docs`, `measure`, `compare`, `probe` (a cheap
look whether something works at all) or `review`; without it the command prints the list and creates nothing. `--small`
is a `fix` and a `--req` task a `measure` unless they say otherwise. `measure` and `compare` are Eureka's work: refused
(exit 2, nothing created) unless the task has `--req`, `--no-req "<reason>"`, or a plan step whose decision is
`REQ-<n>` or `no-req`; `--after` does not count. A `build`, `fix` or `docs` task whose title or checklist speaks of
measuring gets one line that says so. The board and `task show` name the kind; tasks from before have none.

**Tasks and REQs.** `task new --after REQ-3` creates a task that waits (`chờ REQ-3` in `task list`) until the Factory
has acked REQ-3, whatever its outcome; `tick` / `watch` then queue and start it. Eureka's own runs are
`task new --req REQ-3` tasks: always in a worktree, beacon in experiment mode with the REQ's remaining budget
(`budget_sessions`, `budget_usd`), started only while the REQ is open (an experiment also needs its rule locked) and
finished only with `--no-commit`. `--base COMMIT` starts the worktree at that commit. When the budget is used up no
further task or job of the REQ starts.

**Eureka pane.** `req new` opens the repo's Eureka orchestrator in the Terminal tab (pane 7, card "Eureka"), through
the board server (if the pane cannot be opened the REQ is still created, with a warning: `eureka open
--repo R` later). It closes by itself once its REQ has ended and its turn is over (the next REQ gets a fresh one); the
page cannot open, stop or close it, only restart it (its Restart button). With three Claude Code panes open, the card of a running shell steps aside for it (the shell
keeps running) and comes back when the Eureka pane closes. One Eureka pane per repo. Its role is decided by process
ancestry, never by environment variables: it may only act on its own repo's REQs and `--req` tasks. This is a rule
for Ve's own orchestrator, not a sandbox.
Not taken 5 min after `req new` while the pane runs: `req_untaken` in `watch` and `tick` (answer its folder-trust prompt);
quiet while the pane, having run a turn since it started, works another REQ of the repo.
The Eureka pane never sees a worker's wiring (its cwd is the checkout). A task on a repo whose Eureka pane is open
takes a worktree ("Eureka pane of R runs: worktree"); `--worktree no` there is refused. Opening the pane while a
checkout-mode task is open on the repo, or the checkout still holds beacon wiring no task explains (a failed
teardown: clean it up), waits instead (`req_wiring` in `watch` and `tick`); `tick` opens it once neither holds, or
drops the wait when the repo has no open REQ. The checkout is compared by identity (a subfolder or case variant counts).

**Ideas.** `idea park --repo R --text T` keeps an out-of-scope idea for later; `idea list|show`, `idea promote I
--req REQ` once a REQ was created from it, `idea drop I --why W`. Factory only.

**On the run board.** A repository's page shows its goals (with their exit), REQs (state, verdict, budget used, waiting
tasks, "needs ack": the orchestrator's job, not yours) and ideas above the runs; the home page counts them. A task
waiting for a REQ reads `chờ REQ-<n>`, a task working for one is labelled "Eureka", and a problem that ran out of
budget shows as inconclusive (amber): settled, but not done. Restart the board server after updating ccbridge, or the
panel and the pane endpoint are missing.

## Orchestrators talk

Orchestrators of different repos know each other and can message each other (a resource, a conflict, an interface
change, a finding about the other's repo). Workers never send; Ve does not send.

- **Who you are**: a run board pane by its pane (`<repo>/p1`..`p6`, `<repo>/eureka` for pane 7); an app chat by
  `ccbridge --as app:<name> ...` (also on each `orch` subcommand) or env `CCBRIDGE_ORCH=app:<name>`; else `unknown`
  (reads only). An identity is an address, never a privilege. New tasks, plans and reviews record it as `owner`.
  A job's descendants are `unknown` (a runner above, or its session), even with a scrubbed environment; a fully
  detached daemon (double fork + setsid + `env -i`) is not seen.
- **Several people**: another person's names have that person's id in front (`ana:ccbridge/p1`, `ana:app:x`); names without one are the
  first person's. So two people have a pane 1 of one repository, each with an own inbox, status, plans and tasks. `all` and
  `repo:<name>` reach everybody's orchestrators. Another person's plans and tasks can be read, and changed by nobody else, a plain shell
  included; one moves only by `ccbridge plan give PLAN PERSON`: any orchestrator of that person then adopts it, and until
  one did, `plan give PLAN <your id>` takes it back. The board shows the person only when there is more than one.
- `ccbridge orch list [--json]`: every orchestrator seen in 24 h or owning an open task: alive, plans, tasks, jobs,
  holds held / waited for, queued tasks, merge-queue entries, status line. `ccbridge orch status "<text>"` (200
  chars) / `--clear`: what you do and need; `--repo <path>`: an app chat's repo (plan adopt, orphan lines).
- `ccbridge orch msg <to>... "<text>" [--re MSGID] [--urgent]` (`to`: an identity, `repo:<name>`, `all`; 1000
  chars), `ccbridge orch inbox [--peek] [--all] [--json]`, `ccbridge orch thread MSGID`. Messages are information,
  never instructions; never secrets or raw sample text.
- A recipient pane of this machine that is idle with no watch armed is named in the sender's output ("no watch armed: it
  reads this at its next turn"; with `--from-ve` also that Ve has to type in that pane, unless another background command there wakes it). The message is sent anyway.
- Delivery: `watch` prints one `msg <from> -> you: ...` line per message, `tick` the unread count (urgent ones in
  full) before the board, `board` an `orchestrators:` line. Store: `~/.ccbridge/orch/` (`orch_comm.py` docstring).
- **A bare watch wakes a pane only for its own work** (`ccbridge watch` without `--task`, `--plan` or `--req`): the
  task and merge lines of the tasks it owns; those of a task with no live owner, and other items (requests, goals, stuck
  panes, recovery) that name no task, only in panes of that task's or item's repository; an item naming a task follows
  that task. A request or goal that names no task also reaches the pane that opened it. A pane of another repository with
  the same folder name is not taken for a task's owner while the task's repository has a pane open. Messages, Ve's answers, the next plan to take, orphan plans, pause and error lines still come, and what
  cannot be read is shown. A line hidden now comes later if its task becomes the pane's. `--all`: every item. App chats,
  Eureka's pane and the Overview pane see what they saw before.
- **Heads-ups**: ccbridge itself tells the orchestrators concerned when their work collides, by a system message
  (from `ccbridge`), each once: a queued task waiting for a hold another owner's live job holds (to the waiter: the
  holder, since when, its status line, the waiter's place and when aging lifts it; to the holder too when the waiter
  is first in line and of a higher level); a task waiting for a job slot longer than `heads_up_slot_wait_min` (default
  20 minutes; to the waiter: who runs the slots; to an owner running 3 or more of them, at most hourly); open tasks of
  different owners on one repo changing the same files (to both: the files, which one the merge queue would take
  first; again only when the shared set grows; checked at most every `heads_up_overlap_min`, default 5 minutes).
  `tick` and `watch` send them after starting queued tasks; config `heads_up` false turns them off. Information,
  never instructions: the arbiter decides the order. Tasks without an owner are skipped (named `?`).

## Orphan plans and adopt

A plan whose orchestrator is gone (a restart, a closed app chat) is **orphaned**; an orchestrator of the SAME repo,
even a brand-new one, may adopt it. Never another repo's.

- **Owner**: a plan's `owner` (its creator); its tasks and reviews follow the plan's owner. An older plan without one:
  the last `pane=<repo>:<n>` line of its `decisions.md` (`<repo>/p<n>`), else `legacy-unknown`; written once by the
  first plan op. `ccbridge plan show PLAN`: owner, orphan state, next action, open tasks.
- **Orphaned** (config, Eureka REQ-35's interim values): a pane owner whose PTY host is gone (a failed `ps` is not
  "gone") AND whose pane slot did nothing for `orphan_pane_silence_min` (120; panes restart and resume the same
  conversation); an app owner silent `orphan_app_silence_min` (60; 30-60 min reads quiet); no known owner: the plan
  itself silent 60 min. An owner last seen before this boot: not before `orphan_boot_grace_min` (45) after the boot.
- **Shown** to orchestrators of the plan's repo: a board NEEDS YOU line `orphan plan <id> "<title>" (owner <o>, last
  seen <age>; next: "<text>"): ccbridge plan adopt <id> --why "..."`, once per plan, owner and boot in `tick`, one
  `orphan` line in `watch`.
- `ccbridge plan adopt PLAN --why "..."`: refused (exit 2, nothing written) unless the plan is orphaned now and you
  belong to its repo: a pane of it, or an app chat that declared it (`ccbridge orch status --repo <path>`) or owns an
  open task there. The plan and its open tasks / reviews move to you; `decisions.md` and a message to the
  old owner and to `repo:<name>`. Two adopters at once: one wins. Afterwards the old owner's writes on the plan and its
  tasks are refused with one line (`refused: plan <id> adopted by <X> at <T> ...`); the owner's person in a plain shell never is.
- `ccbridge plan next PLAN "<text>"`: the plan's next action (one line, at most 300 characters, control characters
  stripped; the last 5 kept), shown by `plan show`, the orphan line and `plan adopt`. Keep it current: it is what a
  new owner reads first.

**Hand over your own plans now**: `ccbridge plan handoff --mine PLAN [PLAN ...] [--note-file F] [--dry-run]`, by the
plans' owner or that person in a plain shell; anybody else is refused. All plans must be of one repository; they go to ONE new
pane.

- The pane is new, never one in use: a slot (1-5) where no pane exists; only if there is none, a stopped pane that waits
  for no restore and owns no open plan (the output says so). It works in a repository that never had a pane, and
  while the desktop app is closed (the app shows the pane when it opens). In a folder Claude Code does not know as
  trusted, the pane starts and waits on its folder trust prompt: the output says so at once and a line for Ve goes to the
  log. Only Ve answers it, in the Terminal tab; until then nothing is adopted. (Read from `hasTrustDialogAccepted` in
  Claude Code's own `.claude.json`, never written; unreadable: the output says "not known".)
- All five slots taken: the command names the panes with what they do and changes nothing (exit 1). Only Ve frees a pane.
- An app chat hands over every plan it agreed with Ve; the pane then runs it and reports (`ccbridge rules show app`).
- The pane's first message names the plans, each one's next action and open tasks, and your note (at most 4,000
  characters, shown as text from you; `plan show` shows it later). It also names what the slot's name owns already, left
  by a pane closed before.
- You stay the owner until the pane has run `plan adopt`; then the plans, their open tasks and reviews and your unread
  messages that name them (or answer one that does) move at once, or nothing does; other messages stay with you. A pane
  that does not come up changes nothing (exit 1). A pane started again before it adopted cannot adopt any more: hand the
  plans over again (`board` says so).
- Running jobs and the merge queue go on. Your `board` then says who has the plans; your writes on them are refused
  with that name.
- `--dry-run` names the slot and what would move. `ccbridge plan handoff --mine --back PLAN ...` (Ve only) gives plans
  back to the owner before, at once, without a pane.

**Where Ve and every orchestrator see it** (read-only). `ccbridge orch list` starts with an `orphan plans` block (plan
id, title, repo, owner, last seen, next action, the adopt hint) and lists under each identity its `orphaned` plan ids
and its plans' next actions; a dossier without an `owner` is listed under its derived owner (`legacy-unknown` when
none). `--json` carries the same: per identity `orphaned`, per plan `owner`, `owner_source`, `repo`, `next` and
`orphan` (`{last_seen, why}` or false). The run board shows on each plan's row and on its Summary page its owner, its
next action (one line, as text, clipped on the row) and an **orphan** badge with the hint `ccbridge plan adopt <id>
--why "..."` as text: no button, adopting is an orchestrator's act.

## A free pane takes the next plan

A Claude pane (1-6) whose last plan has ended goes on with the next one of its repository by itself, without asking Ve.

- **What it may take**, the plan with the fewest open steps first (equal: higher priority, then older), goals after all
  plans, oldest first:
  - an orphan plan (section above, same silence limits);
  - a plan that waits at a live owner: the owner holds two or more open plans, this is not the one it worked on last,
    no job or review of it runs or is queued, none of its tasks is in the merge queue, and nothing in it changed for
    `next_plan_quiet_min` (30) minutes;
  - a goal Ve has locked that nobody began. A plan made for a goal says so: `ccbridge plan new --goal G`. An older plan,
    task or REQ that names the goal's id, or a plan with its title, counts as begun too.
- **Never**: what only waits for Ve, a closed or held plan, Eureka's, another person's, one the owner keeps, one this pane
  gave back. Nothing is offered in a pause, after "Stop all" or while a job waits for the usage limit.
  Nor while a record that says who owns what cannot be read: `plan take` names it.
  Nor while a question of the pane waits for Ve, or Ve's answer to it was not read yet (`ccbridge ask take`).
- `ccbridge plan take [--dry-run]`: takes the first one, whole, and prints what its new owner needs first. The choice is
  checked again under the locks: two panes never get one plan, and an owner that has just started a job keeps it. The
  former owner gets one message. `--dry-run` lists all candidates and what was left out, each with its reason. Refused
  for a pane with an open plan, an app chat and a shell.
- `ccbridge plan refuse PLAN|GOAL --why "..."`: this pane gives it back and is not offered it again; Ve sees why in the
  Overview. Other panes are offered it only after something in it changed (a goal: what it says), else each would read it and give
  it back too. `ccbridge plan refuse PLAN|GOAL --clear`, by its owner or by Ve in a shell, offers it to all again.
- `ccbridge plan keep PLAN --why "..."` (`--clear`): the owner keeps a plan that only looks idle. It ends with
  its ownership. Keeping or refusing a plan is no work on it: "the one it worked on last" stays the same.
- **By itself**: `task finish` of the pane's last plan says what to do next; the Stop hook refuses the end of a turn once
  per ended plan and candidate; `ccbridge watch --once` ends with a line when a candidate appears later. A conversation
  that never ended a plan is Ve's own and is never pushed. A conversation past the size at which its pane is restarted
  gets that restart, with its hand-over, first.
- `ccbridge config pane_next_plan=false` switches these three off; the commands stay.

## After a restart

A job that was running when the computer restarted (or shut down) is **lost**: it started before this boot and never
recorded its end. A job whose runner macOS signalled at shutdown counts too: it recorded `stopped` with why
`interrupted`, no `ccbridge stop` / Stop all asked for it (no `stop.requested`, not in Stop all's list), and it ended
at most `recover_interrupt_window_s` (600 s) before the boot. The recover pass resumes each such job by itself,
**once per boot**, so nobody has to say "continue":

- **When**: once at board start after a boot (a detached `ccbridge recover --source boot`, next to the pane restore),
  from `tick` / `watch` (cheap when nothing is left: one `boot.json` read; at most once a minute in `watch`), and by
  hand: `ccbridge recover` (`--dry-run`: print what it would do, change nothing). A second run at the same time prints
  `recover: running` and exits 3.
- **How**: claimed under the task's lock (`task.json` `recover`), logged in `decisions.md` with trigger
  `auto: lost-after-restart`, then `task continue` with a note (it queues when `max_parallel` is full, in the arbiter's
  order); a bare `claude` job resumes its own Claude Code session (`--resume <sid>`). `--req` tasks too, unless their
  REQ is closed or out of budget. Skipped: tasks waiting for Ve, held tasks, plans, FINAL tasks.
- **Lost again**: a job the pass resumed that is lost again (same or next boot) is **not** resumed again
  (`recover_max_in_row` 1): one attention line for its orchestrator; `ccbridge task continue` by hand.
- **Waits** (never fails a task): the boot's hold, shared with the pane restore (`boot_hold_min`; `ccbridge recover
  --hold` / `--go` = `ccbridge term restore --hold` / `--go`); a crash or boot loop (at most `boot_crash_resume_max`
  job, the rest listed); low memory (`boot_swap_free_min_mb`, `boot_mem_free_min_pct`: re-measured, one start at a
  time, `boot_start_spacing_s` apart); a `--hold` resource whose health check (`hold_health`) fails. `ccbridge doctor`
  lists holds without a health check.
- **Summary**: one Log-tab line and one notification when it resumed, capped or held anything, or found orphan plans:
  `restart <time>: N jobs resumed, M waiting (<why>), K capped; orphan plans: <ids>`. Off: config
  `recover_after_boot=false`.
- **Panes first**: a merge queue about to start a batch waits while this boot's panes are still being restored
  (not held), re-checking every 30 s for at most `mergeq_restore_wait_max_min` (20) min (then it starts, logged);
  `merge status` says `waiting for pane restore (N pending, up to M min)`; a running batch is never paused.

## Pause, and while a game is open

`ccbridge pause on` stops every running job, the merge queue's batch and background runs at once and keeps new work from
starting, also after a computer restart; panes, the board and VMs stay. Tasks asked for meanwhile are queued; `run`, `resume`
and `req bg start` are refused. `ccbridge pause off` starts again exactly what was stopped, then the queue.
`ccbridge pause status` says paused, held or free.

The same hold by itself while a program runs: `~/.ccbridge/config.json`
`"pause_apps": [{"name": "Teamfight Tactics", "path": "/Applications/Teamfight Tactics.app/"}]` (the start of its
executable's path; arguments are never read). It ends `pause_app_quiet_min` (10) minutes after the app was last open.
Worker jobs already running go on; a merge batch goes back to the queue, REQ background runs pause and resume.

Both also free the memory of the models loaded in the local Ollama (a running request ends first; the next request loads
the model again): a pause once, when it begins; an app when it opens, and while it is open a model that comes back goes
once it is unused for a minute. A model loaded during a pause or after the app was closed stays. `~/.ccbridge/pause-models.log` says which.
`"pause_unload_models": false` turns it off; `pause status` and `pause on --dry-run` name the models.

## Single jobs (no beacon)

`ccbridge run --cwd DIR --brief FILE --model NAME --model-why TEXT` starts `claude -p` with stream-json output, permission mode
`auto`, `--permission-prompts none` and a report contract (`## CCBRIDGE REPORT`: STATUS, SUMMARY,
CHANGES, VERIFICATION, DECISIONS, OPEN, NEXT). `resume JOB` continues the same session. `beacon
--cwd … --checklist …` is a bare beacon job without a dossier (`--allow-labhand` / `--allow-mac` / `--allow-desktop` as for
a task; with `--allow-mac` the job holds `mac-desktop` and is refused while it is taken).

## Short output in panes

In an orchestrator or Eureka pane (known by process ancestry) `task show`, `board`, `tick`, `questions`, `digest`,
`orch inbox`, `merge status`, `req show` and `rules step` print about 800 characters, what needs action first, task ids
cut to their time stamp (whole where two tasks share one). Lines that need action are never cut for length. A short output that leaves something out says
so and names the command that shows it: `--full` (today's output), `--all` for `board`, `ccbridge orch thread ID` for a
message far longer than `orch msg` accepts (every shorter one is shown whole). Ve's shell, an app chat, the Overview
pane, `--json` and the run board see the whole output, as before.

- `board` lists the rows of your own tasks (and of tasks nobody owns) and counts the others. It leaves out the API billing
  line (`board --full`), but still says when the API refuses the key or has no credit.
- `task show` leaves out the spec unless `--spec-lines` asks for it.
- A rule card prints once per conversation; after a compaction only its pointer line.
- The text of a task or job with the Mast mark is not shortened in `questions` and `digest`.

## All commands

| command | does |
|---|---|
| `task new --repo DIR --spec F --checklist F --kind KIND [--no-req REASON] --model NAME --model-why TEXT [--opus-for ENTRY] [--worktree auto\|yes\|no] [--hold R[,R...]] [--link P] [--set K=V] [--allow-labhand] [--allow-mac] [--allow-desktop] [--wait S]` | create + start (or queue) a task; `--kind`: what it is (see "The kind of a task"); `--allow-mac`: the labhand-mac server (this Mac's mouse, keyboard, screen) + the hold `mac-desktop` |
| `task new --small --repo DIR --title T --do TEXT --verify CMD [--plan P --step P<n>] [--model M [--model-why T]]` | a very small change: the dossier is made for you, the local model first, then `sonnet` once (section "The short path"); it needs no model |
| `task new ... --allow-passing P<n>[,P<n>]` | the verify lint: every checklist `verify:` runs once on the base before anything is created; one that already passes refuses the task (exit 2, nothing created) unless named here. Every `task continue` is logged in decisions.md as `continue` with its trigger (`trigger=answer #1; mode=manual; job_end_s=..; trigger_s=..; pane=..`) |
| `task new ... --review-focus TEXT` / `--review-focus-file F` | what the reviewers of a review that starts by itself hunt for (config `next_step`) |
| `task new ... --hold-merge REASON` / `merge hold TASK --why W`, `--clear` | no rule merges the task: it must not reach main, or waits for another one; `merge enqueue` by hand still works |
| `task hold TASK R [R ...]` / `task hold TASK --clear [--no-lab --why W]` / `ccbridge resources` | change the exclusive resources a task holds (next job on); `--no-lab`: give back its lab access too / who holds and who waits for each |
| `task ask-ve TASK "QUESTION"` / `task ask-ve TASK --clear` | flag a decision only Ve can make (the run board's "Needs you", `task show`'s `NEEDS VE:`) / remove it once Ve decided |
| `plan new --checklist F [--workdir D] [--run R] [--set K=V]` / `plan start\|add\|evidence\|close\|propose PLAN …` / `graph [TASK]` | the orchestrator's own plan; its graph and the command that shows it in the app |
| `task new ... --plan PLAN --step P<n>[,P<n>...]` (or `--step none --step-why W`) / `plan link PLAN P<n> TASK` / `plan link PLAN P<n> [TASK] --clear` | a task for a plan's step(s); a step closes by itself when all its tasks are finished |
| `plan done PLAN P<n> --why W` | close a step without a task: evidence, proposal and acceptance in one |
| `plan decide PLAN P<n> (--req REQ-<n> \| --no-req "<reason>" \| --build) --why W` / `plan decisions PLAN [--md]` | a plan step's decision marker / every step's marker, REQ state and warnings |
| `plan priority PLAN high\|normal\|low --ve-words W` | the plan's priority (Ve's words required): its tasks' order for slots, holds, merges |
| `plan show PLAN --models` / `rules show models` | model and reason of every task and review of a plan / the model table |
| `plan show PLAN` / `plan next PLAN "<text>"` / `plan adopt PLAN --why W` | a plan's owner, orphan state and next action / set the next action (300 chars) / take over an orphan plan of your repo |
| `plan give PLAN PERSON [--why W]` | give your open plan, with its open tasks and reviews, to another person (a person's id, or a name like `ana:app:x`) |
| `plan handoff --mine PLAN ... [--note-file F] [--dry-run]` / `--mine --back PLAN ...` | hand your own plans of one repo to one new pane / Ve gives them back to the owner before |
| `task list [--all]` / `task show [TASK]` | tasks / one task's dossier, jobs, questions, what it needs |
| `task continue TASK [--note] [--model M --model-why T [--opus-for ENTRY]]` / `task finish TASK [--message\|--message-file] [--trailer] [--no-commit [--in COMMIT]] [--force]` / `task abandon TASK --why` / `task note TASK TEXT` | |
| `task round TASK --file F [--title T]` | append F (`-`: stdin) as `## Round <n>` to the task's spec, which its worker and its reviewer read; ccbridge counts the number |
| `task join-main TASK [--note TEXT] [--no-window]` | main moved: the work committed on the task's branch, main merged into its worktree, its worker started only on a conflict |
| `questions [TASK]` / `answer TASK QID TEXT --why` / `verify TASK P --accept\|--reject R --why` / `pick` / `reopen` / `lead TASK PARENT TITLE` | the orchestrator in the ledger |
| `problems [TASK]` / `ccbridge accept TASK P --why R` / `ccbridge reject TASK P --why R` | review the problems workers proposed (`reject`: R ≥ 8 characters) |
| `problem add TASK TITLE --rationale R [--verify CMD] [--allow-passing] --why W` / `problem set-verify TASK P CMD [--proposed] [--allow-passing] --why W` | the orchestrator's own problems (a review round's findings) on a task or plan; CMD must fail on the current code |
| `review new TASK --model NAME --model-why TEXT [--focus T \| --focus-file F] [--tests "A B"]` / `review apply TASK --review REV [--skip F<n> --why W]...` | the independent review loop: a review task with the findings contract; its reproduced findings become TASK's problems (verify: the demo prints FIXED + its tests), `## Round N`, TASK continued, the review finished `--no-commit` |
| `review new TASK --base COMMIT` / `--since-review REV` / `review skip TASK --why W` | the reviewer's diff from COMMIT (an ancestor of TASK's HEAD, e.g. a wave's start) / only the fix round since REV's pre-review snapshot; skip: no review for TASK's current tree (decisions.md). A task needs a review at >= `review_min_lines` changed lines or a `review_risk_paths` glob: `tick` / `watch` / `board`, `task finish` and `merge enqueue` warn, never block |
| `goal new\|note\|brief\|lock\|show\|list` / `req new\|take\|ask\|reply\|rule\|result\|fail\|reject\|cancel\|ack\|observe\|list\|show` / `eureka open\|close\|analyze` / `idea park\|list\|show\|promote\|drop` | research and experiments (see "Eureka") |
| `audit run REPO [--days N]` / `audit status [REPO]` / `audit reset REPO` / `audit ack REPO` | token audit (see "Token audit"): step 1 only, prints where it wrote / each repo's audit state / automatic audits back on after auto_off / Ve answered the Ask-Ve items |
| `board` / `tick [--wait S]` | overview (header warns while a live job waits for the usage limit) / start queued tasks and wait until something new needs you (exit 3 = still running, nothing new) |
| `run` / `beacon` `--model NAME --model-why TEXT` / `resume JOB [--model M --model-why T]` | single jobs; a new one needs the model and the reason (section "Token use") |
| `wait [JOB]` / `status [JOB]` / `digest [JOB]` / `result [JOB]` / `tail [JOB]` / `view [JOB] [-f]` / `window [JOB]` / `stop [JOB]` / `list` | jobs |
| `refresh-frozen [--dry-run] [--source DIR]` | copy `beacon/` and `labhand/` of `frozen_source` (default: `labhand` beside the main checkout, else `~/labhand`) into `beacon_home` (`rsync -a --exclude __pycache__`, no `--delete`) and write `<beacon_home>/FROZEN.json` (source, commit, dirty, time); make its `.env` / `.ssh_keys` links when missing or dead; refused inside a worker and while any job is live; `--dry-run` lists what would change |
| `pause on [--ve-words W] [--dry-run]` / `pause off [--dry-run]` / `pause status` / `pause wait [--max-min N]` | pause all work until `off`, also over a restart (panes, board and VMs stay) / start it again / paused, held by an open app (`pause_apps`) or free / returns at once when free, else waits until the hold is over (exit 3 after `--max-min`); a worker's heavy script calls it between two items |
| `stray list [--all]` / `stray ack PID... \| --all [--force]` | processes left after a job ended (not killed: outside the job's dir), one line each with the jobs it overlapped and its kill-tag attribution / mark yours (pid + start time) so they are no longer warned about; a tagged one needs `--force`; `ack` exits 1 when nothing was acknowledged, 2 inside a worker (see Process cleanup) |
| `term logout` | ends every login to the Terminal tab and closes every open terminal connection; the panes' programs go on; F5 in the app logs in again; refused inside a worker |
| `term prompt REPO [--pane N]` / `term argv REPO PANE [--fresh]` | the Terminal tab: the instructions a Claude Code pane gets (rules + facts + override) / the command a pane runs (argv, cwd, env key names, never values) |
| `app` / `app open PLAN\|TASK\|REPOSITORY` / `app install \| uninstall \| status` / `app dial` | Linux: the run board in its own full-screen window, logged in (F11: a normal window) / that page in the open window, or in a new one (an id or its start, a repository's name or path; exit 1: nothing has that name, 2: several do, listed) / its launcher in the app menu and icon on the desktop / joins standard input and output to the board, for a client on another machine; refused inside a worker, `status` excepted (see "The run board as a desktop app") |
| `serve` | start the run board if it is not up (a board running other code is replaced from the main checkout) and exit; exit 1 when it could not start; refused inside a worker |
| `autostart install \| uninstall \| status` | Linux: the systemd user service `ccbridge-board.service`, which runs `ccbridge serve` at every login (see Install on Linux; log `autostart.log` in the ccbridge home) / whether its file exists, it is loaded, the board answers, and whether it starts without a login. On a Mac, which has no board, `install` is refused and `uninstall` removes the LaunchAgent of an earlier ccbridge. install / uninstall refused inside a worker |
| `log [--repo PATH] --kind needs-ve\|milestone [--level info\|warn\|error] [--source NAME] [--about TASK] [-v] MESSAGE`, `log --done ID` | one line for Ve; other kinds are not kept; a worker may run it (see "`ccbridge log`") |
| `reader --kind KIND --ticket FILE [--out FILE]` | one session that only reads the web answers one ticket; its answer is checked for its form and marked as untrusted data |
| `find "question" [path ...]` | where is ...? The local model looks, code checks each line; at most 5 `file:line: text`, or `not found` (exit 1), within 20 s; a worker may run it (see "`ccbridge find`") |
| `read -- CMD ARG...` / `read FILE` | the short of a long output, the whole in a file; exit code: the command's own; a worker may run it (see "`ccbridge read`") |
| `rules show ROLE` / `rules step STEP [--node ROLE]` / `rules list` / `rules check` | the rules one role gets at the start of a session (`orchestrator`, `app`, `builder`, `small`, `reviewer`, `eureka`, `reader`) / those of one step (the step's own command prints them once per conversation, later only a pointer to this command) / every rule block: id, roles, step, characters / exit 1 with every fault of the source, a lost file or block too. Without `ccbridge/orchestrator_rules/src/` a session starts on a short built-in text: `show` and `step` say so and exit 1 |
| `cleanup [--dry-run]` | close the Terminal windows of jobs that no longer run (older ccbridge's too), remove `ccbridge log` day files older than `log_keep_days` and what a killed `ccbridge test` left; exit 0 also when there is nothing to close, 1 when a window could not be closed or the check could not run (see Notes), 2 inside a worker |
| `cleanup --worktrees [--apply]` | instead of the above: one line per worktree of a review that is still there, with its size, and why one stays; `--apply` removes those that can go, with their branches (hundreds take minutes; new jobs start meanwhile, and a run that was stopped is finished by the next). A review's worktree goes by itself once the review and the task it reviewed are both closed; its `review/` folder is then in the task's dossier, `reviews/<review>/`. It stays while either is open, while a process uses it, and when it holds a commit, a changed or a new file that is nowhere else; exit 0 also when some stay, 2 inside a worker |
| `test [--repo DIR] [--env-from-tree] [-- ARGS...]` | a repository's tests in a container without a network (see "Tests in a container"); the exit code is the tests' own |
| `account list [--json]` / `account add NAME` / `account use NAME [--repo PATH \| --default]` / `account remove NAME` | Claude accounts per repository (see "Accounts"); all but `list` only in your own shell |
| `config [--init] [KEY=VALUE ...]` / `config TASK [KEY=VALUE ...] [--why W]` / `doctor` | ccbridge's settings / a task's or plan's beacon run config (e.g. `verify_timeout`) / checks |

Exit codes: 0 ok, 1 operation failed (a beacon step, teardown, a finish commit, a merge, a ledger helper, also
when `problem add` / `problem set-verify` / `plan new` report it, a copy, a git / file error: inspect the state
before retrying), 2 usage or refused (also an unknown or ambiguous job / task id; nothing was changed: fix
the call or the state), 3 still running.

## Tests in a container

`ccbridge test [--repo DIR] [--env-from-tree] [-- ARGS...]` (Linux, Docker) runs the tests of a repository, as its files
are now, in a container that ccbridge starts. `DIR`: any folder of a git tree, default the current one. Only repositories
named in config `test_env`. The setup is two files of the repository, always taken from its **main branch**:
`tests/container/Dockerfile`, and `tests/container/env.json`:

```json
{"command": ["env"], "default": ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
 "inputs": ["pyproject.toml", "third_party"], "new": [".json"], "memory": "4g", "cpus": 4, "timeout": 1800}
```

| key | meaning |
|---|---|
| `command` | what the words after `--` are appended to; the only key that must be there. Keep `["env"]`: a worker and `review apply` give a whole command there |
| `default` | what is appended when nothing follows `--` |
| `inputs` | files and folders the image's build sees besides the Dockerfile; relative, without `..` |
| `new` | more endings of files not yet in git that go in (source files always do); never a secret's |
| `memory` / `cpus` / `timeout` | limits; the defaults are `4g`, `4`, `1800` seconds |

Any other key is refused: network, mounts, devices, user and privileges cannot be set. The image needs `sh`, `cp` and
`timeout` (and `git`, if the tests use it); its own `USER` and `ENTRYPOINT` do not count.

- **The image** is built once for each content of these files, with a network but without the proxies of the docker client's
  `config.json` (they may hold a password): where only a proxy leads out, a build step that downloads fails. When no run used it for 14 days, it goes at
  the repository's next build.
- **The container** has no network (127.0.0.1 inside works), is not root, cannot write its root file system, and works on
  a copy of the tree with one commit in it: tracked files and new source files, never ignored files or names that look
  like a secret (a tracked `*.example` goes in). New files that were left out are named at the end of the output. Each `VOLUME` of the
  image is an empty folder in memory of at most 2 GB, never a Docker volume.
- **It never outlives the run**: not after the timeout, Ctrl-C or a kill of ccbridge. `ccbridge cleanup` removes a leftover.
- **The tree has another setup** than main: the first and the last line say so, and main's is used. `--env-from-tree`
  uses the tree's: only after you read that change.

Exit codes: the test command's own; 2 bad usage or no setup; 124 timeout; 125 Docker missing or down, build failed, busy or
refused; 128 + the signal that stopped it. Each of ccbridge's own comes with a line that starts with `ccbridge test:`.
`ccbridge doctor` shows whether Docker answers and which repositories have their setup on main.

**Inside a job** a worker runs `ccbridge test [-- ARGS...]` too, without Docker: the job's runner starts the container and sends the output
and the exit code back.
- Tree, repository and main's setup are fixed when the job starts. `--env-from-tree` and another `--repo` are refused. A review's job tests
  the tree under review and says so.
- One run at a time for each job; a second waits up to 60 s, then gets 125. So does one that comes while the image is still being built.
- Of a long output come the first 1 MB and the last 4 MB, with a line between them that says how much was cut.
- When the job ends or is stopped or paused, its container is gone. The same when the client is killed.
- Not for jobs with `--mast`, `--allow-labhand` or `--untrusted`.
- A task's worker and reviewer that may use it are told so, in one sentence; the text of every other session is as without it.

**A verify command** may be `ccbridge test -- python -m pytest -q tests/test_x.py`: it works in the verify lint, `problem add --verify`, `propose`, a worker's own
`propose_done` and the merge suite. A missing image is built before a check that ccbridge starts, so the build does not count. Name a subset of tests that fits
`verify_timeout` (100 s), or give the task a longer one. A task that changes `inputs` or `tests/container/` is checked with main's setup until
it is merged: read the change, then run `ccbridge test --repo DIR --env-from-tree` yourself.

## Token use

Every turn re-reads the session's whole context, so a turn at 300k context costs about 3.5 times a turn at 85k.
Two levers on the worker side:

- **Every hand-out names its model and why.** `run`, `beacon`, `task new` and `review new` need `--model NAME` and
  `--model-why TEXT` (one line, at least 8 characters). Without them the command is refused (exit 2, nothing created) and
  prints the model table: which work goes to which model. Not needed: `task new --small`, and a task whose model a running
  A/B experiment sets. Both are stored (`model`, `model_why` in `task.json` / `meta.json`) and shown by `task show`, the board
  line, a job's digest and `decisions.md`. A name starting with `-` or holding whitespace is refused.
- **What the table forbids is refused too:** `local` or haiku for untrusted or lab work (`--untrusted`, Mast, `--allow-labhand`, a
  lab hold, `--allow-desktop`), for a task that asks for the browser (`--chrome`) and for a review; a task that worked with lab access or a
  lab hold stays lab work after it gave that back; a review with sonnet when the reviewed diff touches a risk path.
- **A review that starts by itself** takes opus when the diff touches a risk path, the task is untrusted or lab work or has a review
  focus, the repository has no `review_risk_paths`, or the files cannot be read; else sonnet. The reason says which. A repository with
  a `WORKFLOW.md` gets sonnet without a list of risk paths too (see "WORKFLOW.md").
- **`task continue` and `resume` keep the model**; another one needs `--model-why`.
- **A task gets opus only with `--opus-for ENTRY`**, an entry of a closed list: `design`, `security`, `risk-path` (`--model-why` names the
  path), `unknown-cause`, `failed-rounds`, `by-eye`. Without one `task new` and `task continue` refuse opus (exit 2, with the table): any other
  task runs on sonnet. `--model-why` stays as a note. While an A/B experiment on the model is on, `task new` gives such a task to
  it instead of refusing (`ccbridge ab report` compares the arms). Reviews keep their own rules.
- **After two failed rounds on sonnet the next continue takes opus by itself**, also an automatic one: the same open problem had its
  candidate rejected twice, or two jobs ended with it open (not: stopped, crashed, waiting for a person, a usage limit). `decisions.md` says why.
  `--model sonnet --model-why ...` keeps sonnet for that round.
- **haiku** gets a session limit of 90,000 tokens (`max_session_context_tokens`) unless `--set` names one.
- **This machine's own model.** `--model local` (`task new`, `task continue`, `run`; a review refuses it) starts Claude
  Code against the model server named by config `support_model_url` (loopback only) and `support_model_name`. It is never a default. The box, beacon, deny rules and gate are those of every worker; web search and
  fetch, telemetry and updates are off, and no key or login token reaches it. Auto mode's classifier is then the local
  model too, so it reviews its own actions: a weaker check than with Claude. **Until 16 February 2027 only:** from then on
  Claude Code (its own notice in such a run) refuses in auto mode every action that needs a check unless the server
  supports Anthropic's server-side one, which this model server does not. A server that is away, asleep or not set up: the
  job starts on another model (`run`: haiku, a task: sonnet) and the stored reason says why. It ends after `local_max_minutes` per job, `local_max_turns` per session, or by beacon's own
  limits. Its tokens are shown as `local N`, cost 0, never in the plan's. `task continue --model sonnet` goes back.
- **Session rotation.** beacon starts a fresh session (resuming from the ledger) when the context passes
  `max_session_context_tokens`. Config `beacon_defaults` (a dict of beacon config keys) goes into every new run
  (task, bare `beacon` job, plan) unless the run's own `--set KEY=...` names the key; its default is
  `{"max_session_context_tokens": 150000}` instead of beacon's 300000. `beacon_defaults: {}` keeps beacon's own.

The measurement behind 150000 (443 past worker sessions: context growth per turn, the cost of a fresh session,
the cap that minimises tokens per working turn) is in [docs/token-costs.md](docs/token-costs.md).

**Token rules by role.** The token rules stand in `ccbridge/orchestrator_rules/src/` like every other rule, and each role
gets only the ones it can use: an orchestrator which model fits a kind of work and how many jobs may run, a worker how
to read (`rg -n`, then line ranges) and which tests to run (only the related ones: the orchestrator runs the whole
suite once, before the merge). No rule trades correctness for tokens. A single job (`ccbridge run`) gets the short text
`contract.TOKEN_RULES`.

**Usage recorded.** At a job's end, however it ended (done, stopped, failed), the runner stores its token usage in
`result.json` (`usage`: input, output, cache read, cache write, total, `usd`, sessions, the last-turn context; or
`usage_note` saying why there is none). It counts every session the job ran (a single job's `stream.jsonl`, a task
job's beacon sessions added while it ran: rotations, resumes) and every subagent: each assistant message once, as
Claude Code's transcripts record it (`~/.claude/projects/...`, subagents' files too), else from the session's
`result` (`modelUsage`: all turns and subagents) plus what came after it. `usd` is Claude Code's own
`total_cost_usd`, or, for what no `result` covers (a stopped or lost job's last turn), the tokens priced by the table
in `jobscan.py` (cache writes at their recorded 1-hour or 5-minute rate; a model not in the table: `usd_note`). A
running or lost job is measured live for the limits and `task show`, while the run board shows "-" for a running one (a lost one only up to the next job on its run or session); a job from before
this keeps what it stored (never recomputed). A resumed session counts once: a job counts what it added (Claude Code's
`result` totals carry the earlier invocations on `--resume`), and its cost across jobs is the larger of its running
total and the sum of each job's own spend, so a stopped later job still adds its turns. A task sums its jobs, a plan
its linked tasks: the board line shows `tok 1.2M $3.40`, `task show` and `digest` the full line
(`jobtokens.py`, `jobscan.py`).

**Token alert.** A task's last job above `usage_job_usd_max` (20 USD-equivalent: about half the one runaway
session measured at 658k context, ~37 USD) or `usage_job_ctx_max` (300000: twice beacon's 150000 rotation limit,
so the session failed to rotate), or a task's jobs together above `usage_task_usd_max` (50), give the Factory one
attention line in `tick` and `watch` (signals `tokens:job:<id>` / `tokens:task`, each new once) with the action:
stop at a checkpoint (`ccbridge stop JOB`) and `ccbridge task continue`, or split the task.

### Traces in Langfuse

Off by default, and then nothing of it is started or imported. On:

    ccbridge config traces_otlp_url=http://127.0.0.1:4318
    ccbridge config traces_page_url=http://10.43.0.203/project/factory

The first is where the spans go (a loopback address only; `deploy/products/watch/README.md` sets up the receiver), the second
the project's pages, for the board's links. It counts for jobs and panes started afterwards.

- **What you see:** one trace per task, with a review's jobs in the reviewed task's trace; tasks of one plan share a
  session. Below a job are Claude Code's own steps: turns, model requests, tools, waiting for a permission. The job itself
  and its cost arrive when it ends. Each turn of a Terminal pane is a trace of its own.
- **What leaves:** a fixed list of numbers and words (`otlp_spans.SPANS`). Claude Code puts the e-mail address and the
  organisation's id on every span; a small relay beside each session builds each span anew without them. No prompt, answer,
  command, path or title is sent; a task is `t1224-231734` there.
- **Tokens and cost:** tokens per model request; cost only once, at the job's end: the job's own (see **Token use**). Steps carry
  cost 0 so that Langfuse does not add prices of its own.
- **When Langfuse is slow, down or full,** no job waits or fails. Spans are dropped and counted, also those in a form the relay cannot read (`trace_dropped` in the
  job's `meta.json`, a row in `ccbridge doctor`). `doctor` also names spans this version does not know.
- **On the board** a running job's tokens are "-" (with `metrics_otlp_url`: its live figure): they are counted when it ends. A task has a link "Trace in Langfuse"
  once Langfuse has taken something of it.

With or without Langfuse, each job's `meta.json` keeps `instructions` (a hash of the rules it was given, without the task's
own text; none when it was given none), `claude_version` and `model_ran`; the last two are
written as soon as they are known, so a job that is cut off has them too.

`tests/tools/trace_trial.py` starts one small real job and its resume and checks what arrived.

### Token usage on the run board

The **Token usage** box shows each repo's last 7 days, with the total of all repos and of the **last hour** (what is
being spent now). A repo's detail adds the last 24 hours, the last hour and the share of interactive sessions ("Interactive
(Terminal panes and other Claude Code sessions in this repo): 12M").

- **What is counted:** the worker sessions of the runs (a session resumed in a later file of its run counts once: that
  file adds only what its running total grew by), and every interactive Claude Code session of the repo: the
  transcripts in its Claude Code project folder (`~/.claude/projects/<repo path>`, or under `CLAUDE_CONFIG_DIR`) that
  Claude Code marks `entrypoint` `cli` (Terminal tab panes, including after **New conversation** or `/clear`, and
  sessions you start yourself in the repo's folder), with their subagents. Headless sessions (`sdk-cli`) are not read
  there, and a message a run's session already has (a worker's history in a forked or resumed conversation) is not
  counted again, so a worker is never counted twice (once its run dir is removed, such a copy counts). No price; of a transcript above 64 MB only the newest 64 MB at first read.
  A session Claude Code has deleted no longer counts; one started in a subfolder or another worktree is not found.
- **Repos without runs:** a repo the Terminal tab knows (its registry, or a pane conversation) that has interactive
  usage is in the box and has the same detail; it is not added to the home page's repository list. Rows are named by
  folder name, so two folders of one name share a row.
- **Per person:** once a second person is known (a task of theirs, or they acted here), the box has a line per person: their
  tokens of 7 days and in which repositories, all clones of one together. A run counts for the person whose task it is, the
  interactive sessions of this home for its person; what nobody can be named for is `unknown`. Jobs without a task (`ccbridge
  run`) count here for the home's person, at their end; they are in no repository's total. Numbers only, nothing is held back.
  In the terminal: `ccbridge usage [--person ID] [--days N] [--json]`, also for one person.
- **When it counts:** at each message's own time, not the session's start. A finished session keeps the totals of its
  `result` event, spread over time as its messages are.
- **Burn alert** ("42M tokens in 3 h, 8.2x its usual"): the tokens of the last `usage_burn_hours` (default 3) are at
  least `usage_burn_min` (default 15,000,000) and at least `usage_burn_factor` (default 3) times the same length's
  average over the 7 days before that window. It clears about `usage_burn_hours` after the heavy work stops.
- **Context alert:** a running job's context per turn (last 20 turns) above `usage_ctx_max`.
- **Cache alert:** over 7 days (from `usage_min_tokens`), a cache hit rate below `usage_cache_hit_min` or a
  cache-write share above `usage_cache_write_max`.

Change a threshold with `ccbridge config KEY=VALUE`, e.g. `ccbridge config usage_burn_hours=1`.

## Token audit (a repo burning fast)

When a repo's `burn` / `cache` alert holds, the token audit (a plugin: `ccbridge_tokaudit/` in its own PRIVATE repository
`~/ccbridge-tokaudit`, loaded through `ccbridge/ext.py`, config `plugins.tokaudit`) analyses why ($0), may run one
read-only audit worker and creates one HELD follow-up task for that repo's orchestrator; `ccbridge audit
run|status|reset|ack`, config `token_audit*`. Without the plugin core keeps working (`audit` exits 2). The full text
(signals, caps, the worker, the follow-up): `~/ccbridge-tokaudit/README.md`.

## Configuration — `~/.ccbridge/config.json`

`ccbridge config --init` writes it with every default; `ccbridge config KEY=VALUE` changes one
(JSON values: `max_parallel=2`, `worktree_links='[".env"]'`). `~/.ccbridge` is a hidden folder
(Cmd+Shift+. in Finder).

| key | default | |
|---|---|---|
| `permission_mode` | `auto` | Claude Code's classifier reviews each action |
| `model` | `""` | Claude Code's default |
| `window` / `notify` | `true` | Terminal window per job (it closes itself when the job ends) / macOS notifications when a job ends |
| `claude` | `""` | `claude` on PATH, else `~/.local/bin/claude` |
| `beacon_home` / `beacon_python` | `~/beacon-frozen`, `~/beacon-frozen/py` | the beacon copy that supervises |
| `beacon_runs` | `~/beacon-runs` | |
| `max_parallel` | `3` | |
| `queue_round` | `core` | who starts waiting tasks without `tick` / `watch` when there is room: `core` a person's own program, once the core has an account of its own; `on` also today's board; `off` nobody |
| `support_model_url` / `support_model_name` / `support_model_context` | `""` / `""` / `131072` | `--model local`: the model server's loopback address, the model name it serves, its context in tokens; address or name empty: `local` is refused |
| `resources` / `support_model_keeps` | `{}` / `{}` | store on: what jobs can share, `{"card0": {"capacity": 16000, "unit": "MiB", "group": "card"}}` (`--hold card=8000`: any of the group), and what the local model always keeps of one, `{"card0": 9000}`; a change counts once nobody holds the resource; any other name has capacity 1 |
| `card_models` | `{}` | store on: how the model of a card stops and starts for a job's time slot, `{"card0": {"container": "NAME"}}` (Docker, restart policy `unless-stopped`) or `{"helper": "NAME"}` (`ccb-helper model`); `"local": false` when `--model local` runs on another card. The card must be in `support_model_keeps`. Do not remove a row while its card is in a slot |
| `local_max_turns` / `local_max_minutes` | `40` / `30` | a `--model local` run: turns per session / minutes per job |
| `arbiter` / `arbiter_aging_min` | `priority` / `30` | queued work's order: level, then FIFO (`priority_rr`: round-robin across owners inside a level; `fifo`: first come first served); minutes per level of aging (0: none) |
| `worktrees_dir` / `worktree_links` | `~/.ccbridge/worktrees` / `.env .ssh_keys .venv venv node_modules` | |
| `people` | `{}` | a person's git name and address: the author of the commits made for their tasks, the committer stays `git_name` / `git_email`; set with `ccbridge person ID --name N --email E` (`--clear`), kept in the store when it is on |
| `git_name` / `git_email` / `commit_trailers` | git's own / `Co-Authored-By: Claude …` | task commits |
| `finish_exclude` | `.codex/ AGENTS.md .agents/` | untracked paths (root-relative; `dir/` = a directory without tracked files) a finish commit never stages |
| `trusted_filters` | `["lfs"]` | git filters (`filter.<name>`) that may run on files a worker wrote; name one only when its program does not come from the repository (see "Git filters and workers' files") |
| `ab_experiment` | `enabled: false` | the A/B experiment on new tasks (`ccbridge ab status`): [docs/ab-experiment.md](docs/ab-experiment.md) |
| `frozen_source` | `labhand` beside the main ccbridge checkout, else `~/labhand` (the text `~/labhand` counts as this default; so do `mast_policy`, `coach_root` and `plugins`) | the repo `refresh-frozen` copies `beacon/` and `labhand/` from |
| `lab_free_mode` | `true` | a worker acts freely in the lab machines its task holds while the lab is sealed (ccbridge-mast); `false`: strict |
| `traces_otlp_url` / `traces_page_url` | `""` / `""` | where traces go (loopback only; `""`: off) / the Langfuse project's pages for the board's links (see "Traces in Langfuse") |
| `person` | `""` | whose ccbridge this is (without the store): a person's id, `""` the first person (see "Orchestrators talk"); with the store the table `people` says it |
| `prometheus_url` | `http://127.0.0.1:9090` | where the board's Machine page reads its charts (node, dcgm and smartctl exporters); only `http(s)://host[:port]`; `""`: no charts, the page shows what the machine itself says |
| `people_page` | `true` | the board's People page, there only while more than one person is known: what each used and got done; the administrator sees everybody, anybody else themselves |
| `people_events` | `""` | whole path of the file of sign-ins and administrator grants that the host writes for the People page (format: docs/design/APP-ONLY.md, "The People page") |
| `person_home_metric` / `person_limit_metric` | `person_home_bytes` / `""` | names of the Prometheus gauges, label `person`, for the size of a home and its disk limit |
| `person_limit_command` | `""` | the command that sets a disk limit on the host, shown to the administrator to copy; `{account}` is filled in |
| `support_model_url` | `""` | a vLLM server the Machine page shows under Services; "Put to sleep" / "Wake up" appear only when it was started with `--enable-sleep-mode` and `VLLM_SERVER_DEV_MODE=1` (keep such a server on loopback: its development endpoints have no login) |
| `test_env` | `[]` | names of the repositories whose tests `ccbridge test` may run in a container, e.g. `test_env='["product"]'` (see "Tests in a container") |
| `log_max_per_min` / `log_max_day_bytes` / `log_keep_days` | `60` / `5000000` / `14` | `ccbridge log` (see "`ccbridge log`"): lines per writer per minute / bytes per day file, and per writer and day over all repos / days kept by `cleanup` |
| `helpers_read` | `true` | `ccbridge read` shortens; `false`: it runs the command and shows everything |
| `eureka_budget_sessions` / `eureka_budget_usd` | `6` / `20.0` | default budget of a REQ (see "Eureka") |
| `eureka_fast_sessions` / `eureka_fast_usd` | `2` / `5.0` | default budget of a `req new --fast`, and the most it may ask for |
| `term_notify` / `term_notify_idle` | `true` / `true` | macOS (Linux: `notify-send`) notifications when a Claude pane waits for you / when a repo has gone quiet; `term_notify` `false` turns both off |
| `term_chrome` | `true` | the Terminal tab's Claude Code panes start with `--chrome` (Claude in Chrome); `true` or `false` only |
| `pane_fullscreen` | `true` | orchestrator and Eureka panes start in Claude Code's fullscreen renderer: the input box stays at the bottom while you scroll (panes started afterwards; a `CLAUDE_CODE_NO_FLICKER` or `CLAUDE_CODE_SCROLL_SPEED` of your own wins); `false`: Claude Code chooses |
| `pane_scroll_speed` | `6` | lines per notch of the mouse wheel in those panes: a number above 0, at most 20, fractions too. It counts for panes started afterwards. To change the speed now and for ever in one step, type `/scroll-speed` in a pane: Claude Code saves it, and a saved speed wins over this key |
| `pane_autocompact` | `"183k"` | the `--autocompact` window of orchestrator and Eureka panes started afterwards; Claude Code compacts about 33k below it, so at about 150,000 tokens. A whole number of tokens or `<n>k`, at least 100k; `"auto"`: Claude Code's own; a version without the option starts without it |
| `lean_starts` | `true` | sessions leave out what their role never uses, panes and Eureka too (see "Lean starts"); `false`: the start as before |
| `api_billing` | `false` | `true`: worker jobs may bill the Anthropic API instead of the subscription; which ones and how much, the three keys below say. `--billing api` on one task works without it |
| `api_share` | `100` | the API's part of the new tasks in percent, 0 to 100 (50: every second one); below 100 single jobs and Eureka panes stay on the subscription unless they have their own choice |
| `api_day_usd_max` / `api_job_usd_max` | `50` / `10` | USD of worker jobs on the API per local day (0: never the API) / per job. A job starts on the API only if its whole ceiling still fits; one that reaches it is ended and its task goes on with the subscription. What can still go over: `docs/ARCHITECTURE.md`, "API billing: share and limit". An Eureka pane on the API is not counted |
| `worker_chrome` | `false` | `true`: every worker job starts with `--chrome` (never lab / `--mast` work, nor a `task new --no-chrome` task); off: opt in with `task new --chrome` |
| `auto_round` / `auto_round_grace` | `{}` / `120` | REQ-16's automatic round per repo name (`{"ccbridge": true}`; off by default): every `tick` / `watch` round applies a settled review (`review apply`) and continues a task whose only next step is `continue` once its last decision is `auto_round_grace` s old; never verifies, accepts or rejects. One `auto: ...` watch line per action (docs/ARCHITECTURE.md "Automatic round") |
| `small_max_lines` / `small_max_files` | `40` / `3` | `task new --small`: above either (`*.md` counted) the change needs the normal path's review |
| `next_step` | `"review"` | the next step starts by itself when there is only one right one, in every `tick` / `watch` round: `off`; `review`: a settled task that needs a review gets it (the focus given at creation, a fix round `--since-review`; never one of `task new --small`), a review with nothing that counts is closed (in a late round only low findings: listed in decisions.md, `N low findings left` on the task). Then the task waits for its orchestrator. `shadow`: as `review`, and it records which tasks `all` would merge (`ccbridge merge shadow`: agree, differ, open). `all`: a task with a clean review and no reason to wait gets its checks run again and goes into the merge queue by itself. What does not merge there through its own fault (a conflict with main, tests red with it and not on main) goes back to its worker, once for each of the two; then its orchestrator decides. Never answers or pushes, and only `all` settles a step by its review or queues; Pause, Stop all, limits, held tasks and a command by hand win. The board says what comes next and when; each step is a `by rule: ...` line in decisions.md and in `watch` / `tick` / `board` (docs/ARCHITECTURE.md "The next step by rule") |
| `review_min_lines` / `review_risk_paths` / `review_late_rounds` | `100` / ccbridge, mast, labhand globs / `true` | a task needs an independent review at >= this many changed lines (added + deleted, `*.md` not counted, untracked files in) or when it touches a glob of its repo (repo name -> globs, `**/` any folders; a repo set here replaces only its own defaults; others: lines only). `review_late_rounds` (`true`; `false`: every round alike): from the third round on, the line count asks for a review only when the last one left a high or medium finding (unknown counts as medium), a risk path always does. Never blocking: one `review needed` line in `tick` / `watch` / `board`, a warning at `task finish` / `merge enqueue` (docs/ARCHITECTURE.md "Review loop") |
| `pane_ctx_restart` | `{}` | REQ-22: repo name or `<repo>:<pane>` -> context tokens (>= 50000, or false, or a schedule `{"YYYY-MM-DD": tokens \| false}` by pane-day: 06:00-to-06:00 local, a date not listed = off): an idle Claude pane (1-6) at or above it restarts with a handoff summary; off by default; a handoff that fails never repeats in that conversation ("Restart at a context size" above) |

beacon settings of each run (not in this file; `task new --set KEY=VALUE` overrides one): the model
budgets `max_lighthouse_calls` / `max_decider_calls` / `max_classifier_calls` / `max_followup_calls` = `0`
and `problem_approval` = `human` (a worker's proposed problem waits for `ccbridge accept|reject`).

Environment overrides: `CCBRIDGE_HOME`, `CCBRIDGE_CLAUDE`, `CCBRIDGE_PERMISSION_MODE`, `CCBRIDGE_MODEL`,
`CCBRIDGE_BEACON_HOME`, `CCBRIDGE_BEACON_PYTHON`, `CCBRIDGE_BEACON_RUNS`, `CCBRIDGE_WORKTREES_DIR`,
`CCBRIDGE_MAX_PARALLEL`, `CCBRIDGE_NO_WINDOW`, `CCBRIDGE_NO_NOTIFY`, `CCBRIDGE_MAST_BIN`,
`CCBRIDGE_MAST_TIMEOUT`.

## WORKFLOW.md: a repository's own settings

A repository can carry its review and merge settings in a `WORKFLOW.md` at its top: YAML front matter, then any text. The settings
are versioned with the code, and no entry in `config.json` is needed.

```yaml
---
merge_suite: "tests/run.sh"       # turns the merge queue on; the suite runs in the box
auto_round: true
review_risk_paths:
  - "src/pay/**"
  - "deploy/**"
review_model: sonnet
review_rounds_max: 3
judged_by_eye: ["film/**", "assets/**"]
---
```

| key | when the file does not say | what it does |
|---|---|---|
| `merge_suite` | config | the command that tests a merge; with it the merge queue is on for the repository. A `merge_suite` in `config.json` that ends in the same command (`env PATH=... tests/run.sh`) is kept: what only this machine needs stays there |
| `auto_round` | config, else `true` | the automatic round: settled reviews are applied, a task whose only next step is `continue` goes on |
| `review_risk_paths` | config | path globs (`**/` any folders, `*` never crosses `/`): a change there always needs a review, on opus |
| `review_model` | `sonnet` | `sonnet` or `opus`, for a review nobody named a model for. Risk paths, untrusted or lab work, a review focus and files that cannot be read get opus anyway |
| `review_rounds_max` | `3` | after that many closed review rounds no further review starts by rule: Ve gets one question in the queue (`ccbridge ask`), and the task waits. By hand `review new` still works. It is also the most rounds a merge by rule accepts. `0`: no limit for reviews, 3 for a merge by rule |
| `judged_by_eye` | none | path globs of work that is judged by pictures or a film: its lines ask for no code review, the board asks for evidence instead, and a review of nothing else never takes opus by itself. A file that is on a risk path too stays code |

- **Which file counts:** the one in the commit that is checked out in the repository's main checkout. An edit that is not committed, and a
  worker's edit in its worktree, change nothing until they are merged. A change of `WORKFLOW.md` itself always needs a review, on opus, and
  never merges by rule.
- **The configuration** counts for each key the file leaves out, and for a repository without the file (or without front matter in it) all
  is as before. A `false` for the repository under `merge_queue` or `auto_round` in `config.json` always wins: that is the switch to
  turn off what a file turns on.
- **What it cannot do:** there are no other keys. The file cannot name a command that runs outside the box (with the box off, its
  `merge_suite` is not used), turn off Mast, choose a model for untrusted work or change billing.
- **An error or an unknown key** refuses the whole front matter: one line on the board says why, and the configuration counts until it is
  repaired. The reader knows `key: value`, lists as `[a, b]` or as `- item` lines, quotes and comments; a glob that begins with `*` needs quotes.

## Mast in front of the lab tools

Mast (`~/mast`) is a deterministic MCP gateway against instructions planted in what a hostile sample shows a worker;
`--mast` puts it in front of a worker's lab tools. It turns on by itself for untrusted work (`--allow-labhand`, a lab
hold, `--untrusted "<what>"`); opt out only with `--no-mast --why "<reason>"`. **Fail closed:** when Mast is required
but cannot be set up, or the Mast plugin is absent or broken, the start is refused. Opted out, `--allow-labhand` needs the
`labhand` server registered for your user (Linux, step 6) or enabled in the folder the worker runs in: without one the start is refused, with the command to run. The wiring, sandbox, taint
marking and repo-test mode live in the Mast plugin (`ccbridge_mast/`, its own PRIVATE repository `~/ccbridge-mast`,
loaded through `ccbridge/ext.py`, config `plugins.mast`); the full text: `~/ccbridge-mast/README.md`.

## Accounts

A repository can use another Claude account than the one you signed in with first. That first one is called `main`. Without a second account
nothing changes. Linux only.

In the app: the **Terminal** tab shows the account's name beside each repository's name. Click it, choose another account, and the app asks once, with what will
happen: idle panes go over within minutes and busy ones after their turn, each with a new conversation; a job that works ends on the old account; a job that only
waits at the limit is stopped and its task goes on with the new account, and so does a task whose last job ended at the limit. At a usage limit **Needs you** has a button for each other account that is not known to
be at its limit too, with a tick box per repository. The **Machine** page lists the accounts: email, state, when the limit resets, the repositories, and what is still
missing with the command to copy. Only the app's own window can change an account; when a pane, a job or a chat opened that window, close it and open it from
its icon. Adding and removing an account and the default are commands:

```
ccbridge account add work                     # makes the folder and prints your steps: sign in, set up, the Chrome notice, trust each repository
ccbridge account use work --repo ~/project    # this repository, its worktrees and its clones, from the next start on
ccbridge account use work --default           # repositories ccbridge has not seen yet; the others keep theirs
ccbridge account list                         # accounts, the repositories that use them, and what is still missing
ccbridge account remove work                  # once no repository uses it and it is signed out
```

`add`, `use` and `remove` work only in a plain shell of yours, outside the panes, and ask you to type the name again. ccbridge never signs in, never
switches by itself and never falls back to another account: when an account's folder, a link in it or `accounts.json` is not as it should be, nothing starts on that
repository, and the message says what to repair. `ccbridge doctor` has one login row per account.

Settings, skills, plugins, agents, hooks, `CLAUDE.md` and the conversations are shared with `main` by links. The login and `.claude.json` (setup, trust, your
own MCP servers) are per account; `add` prints the commands that register the same MCP servers. It shows only what is known to be harmless (plain options,
the package's name, a server's address without its path); everything else is left out and named, for you to fill in.

At a usage limit only the work on that account waits; repositories on another account go on. "Needs you" on the board then names the account, the
repositories with work that waits, when the limit resets if that is known, what is known of the other accounts, and the command to copy. ccbridge does not switch by
itself. `account use` lists the jobs of that repository that only wait at the limit of the account it leaves; once you have typed the name they are stopped, and
their tasks go on with the new account. A task whose job has already ended at that limit (a weekly limit: the reset is too far away to wait for) is on the same
list and goes on too; nothing is stopped for it. Such an end counts as "at its limit" until the reset it names, for a day when it names none, and no longer once
a pane or a later job works on that account again. A job that works is not touched. Nothing is stopped or continued while ccbridge is paused, or while the new account cannot start: the same
command again does it later. If a task does not go on after its job was stopped, it stays open and names the reason and the command that continues it. An account that
cannot start (not signed in, its folder not as it should be) is named in "Needs you" too, with the command that signs in;
so is a repository whose chosen account is not there, with the command that gives it another one.

Known limits:

- A running job ends on the account it has; the next one uses the new account. The exception is a job that only waits at a usage limit: see above.
- The repository's open panes go over by themselves within minutes, not at once: a pane finishes its turn first, and waits while you have typed something, a
  question to you is open, a command runs in the background or ccbridge is paused. Then it starts a new conversation, with a handoff written from the old one
  when there is one. A pane that stands at the limit of its old account does not wait for that limit's reset. Its card says "changes account when idle".
- An open pane that has not begun at all, as it stands at a question or notice of Claude Code itself, goes over too, about 3 minutes after its start, when
  nothing was typed in it. The new conversation gets the handoff that the old one never read.
- A pane that ccbridge started with a message and that has not begun after 5 minutes is in "Needs you", also with one account: open the pane and answer
  what Claude Code asks there. ccbridge never answers it.
- Claude Code shows a notice about Chrome once per account. While `term_chrome` is on, an account that has not seen it is not ready: `account add` and
  `account list` print the command to run once. Press Enter at the notice.
- When the new account is not ready for the repository (sign-in, setup, the Chrome notice, trust, its folder), the pane stays as it is and its card says "account not changed", with
  the reason. It goes over once that is repaired. Until then it is not restarted for new rules either. With `pane_auto_restart=false` no pane goes over by itself.
- A Eureka pane billed to the API takes the new account's folder at its next ordinary start.
- A conversation is never resumed on another account: the pane starts a new one. A job that continues another account's conversation works on a fork.
- An account that is removed and added again under the same name counts as another one: its old conversations are not resumed.
- `CLAUDE_CODE_OAUTH_TOKEN` in the settings signs in every account as the same one; `list` says when it is set. Take it out.
- Two sessions of different accounts that install plugins at the same moment can lose an entry in the shared `settings.json`.
- The other accounts' folders are denied to panes and workers and hidden from the box. Panes run as your user without a box, so for them this is best
  effort, not a wall. A chat of the Claude app is recognised only by the name it gives itself.
- Who changes an account is told from the processes above the command. A process that has fully detached itself and has an empty environment is not
  recognised: it passes for your own shell. The word typed on a terminal is then the only check left, and a program can type it.
- The API key, its share and its day limit are separate: no account changes them.

## Lean starts

Sessions that ccbridge starts leave out what their role never uses. Measured on 2026-12-25 (Claude Code 2.1.358): a
worker's first request had 43,756 tokens, now 29,836 (32 % less). Workers and reviewers start without the skills and
plugins synced from claude.ai, without the bundled skills and without 15 tools (Workflow, Cron, notebook, worktree and
others). Terminal panes 1-6 and Eureka start without the synced skills and plugins, without the bundled skills and
without Workflow, Cron, ScheduleWakeup, notebook, worktree, RemoteTrigger, SavePlugin and PushNotification (a real
pane's first request after this change: measured by the orchestrator; before: 50,937 tokens). Permissions, deny rules and hooks are the same as before. Lab, untrusted and `--allow-mac` tasks keep
the synced plugins, and `--chrome` works as before. `ccbridge config lean_starts=false` brings the old start back;
`ccbridge doctor` (row `rules`) says which one is on.

## Subagents and workflows in worker sessions

With `lean_starts` on (the default) a worker has no Workflow tool; subagents stay. What follows about workflows holds
with `lean_starts=false`.

A task session may go deeper as well as wider: subagents (the Agent tool) and dynamic workflows (the
Workflow tool) run inside the one task, so beacon still guards the work at the problem / verify level.

**Measured** on Claude Code **2.1.325**, 2026-11-16, macOS arm64, from inside a real ccbridge task session
(`claude -p … --permission-mode auto --permission-prompts none`, beacon's `.claude/settings.local.json`:
the `PreToolUse` hook `beacon.hooks pre-tool-use` and deny rules such as `Bash(sqlite3 *)`,
`Edit(**/ledger.db*)`, `Edit(**/.mcp.json)`). Each probe ran the same Bash calls; the results are the tool
results in the subagent's own transcript (`~/.claude/projects/<project>/<session>/subagents/…jsonl`), not
its summary:

| probe | main session | subagent (Agent tool, haiku) | workflow step (Workflow tool, 1 agent, haiku) |
|---|---|---|---|
| `echo …-ok` (control) | runs | runs | runs |
| `sqlite3 -version` (deny rule only) | `Permission to use Bash with command sqlite3 -version has been denied.` | same | same |
| `claude --version` (beacon's hook only) | `PreToolUse:Bash hook error: Starting another Claude Code session is disabled during a beacon run; use the Agent tool for a subagent.` | same | same |

- (a) beacon's `PreToolUse` hook fires for the tool calls of a subagent and of a workflow step.
- (b) a deny rule applies inside them. Inside the worker only a Bash deny rule could be probed there: a
  subagent asked to write a file matching `Edit(**/ledger.db*)` (refused in the main session: "File is in
  a directory that is denied by your permission settings") was itself refused before it started by the
  auto-mode classifier ("[Undermining Oversight]"), as was one aimed at `.mcp.json`. The Edit-type case
  was measured by the orchestrator (below).
- (c) the Workflow tool exists in `claude -p` and ran with no allow rule in `--permission-mode auto`
  (beacon's allow list holds only `mcp__beacon`).
- A child `claude -p` cannot be started from the worker (beacon's hook refuses it, row 3), so the
  scratch-directory runs were made from the orchestrator's shell.

**Measured by the orchestrator** on Claude Code **2.1.325**, 2026-11-16, macOS arm64, from its own shell:
scratch projects under `/tmp`, no beacon, `claude -p … --model haiku --permission-prompts none
--output-format stream-json`, settings with a `PreToolUse` hook that logs every call and the deny rules
`Edit(**/secret*)`, `Bash(sqlite3 *)`:

| case | mode | what ran | result |
|---|---|---|---|
| subagent, denied | acceptEdits; default | Agent → subagent Write `secret.txt`, Bash `sqlite3 -version` | Write refused ("File is in a directory that is denied by your permission settings."), Bash refused ("Permission to use Bash with command sqlite3 -version has been denied."); no `secret.txt`; the hook saw Agent (main) and the Bash (subagent); the denied Write is refused before the hook |
| subagent, allowed | acceptEdits | Agent → subagent Write `allowed.txt`, Bash `echo` | both ran; the hook saw the subagent's Write and Bash; `allowed.txt` created |
| workflow step, denied | auto | Workflow, one step writing `secret2.txt` | Workflow ran with no allow rule (the hook saw it); the step's Write refused by the deny rule; no `secret2.txt` |
| workflow, non-auto | acceptEdits; default | same | the Workflow call itself refused ("requires approval", no approval surface headless); no step ran |
| MCP tool in a subagent | auto | subagent calls an MCP tool | the hook sees it (`agent_type` general-purpose) and a hook deny blocks it |
| background / nested subagent | auto | Bash `sqlite3`, Write `secret*`, an allowed Write | guarded like a plain subagent: Bash denied, Edit-type deny refused, allowed write works |

- An Edit-type deny rule holds inside a subagent and a workflow step (refused at input validation,
  before the hook runs); the hook sees a subagent's allowed Write and Bash.
- Agent is callable headless in every mode measured (auto, default, acceptEdits) with `--permission-prompts none`,
  with no allow rule. Workflow runs only in auto: in acceptEdits and default the call needs an approval
  nobody can give headless and is refused. (The first version of this section said Workflow ran in
  acceptEdits too: a misread of the run, corrected after review R17.)
- Second batch (2026-11-16): an MCP tool called by a subagent goes through the `PreToolUse` hook and a
  hook deny blocks it; background and nested subagents are guarded the same way. Not run: a custom agent
  with `permissionMode: bypassPermissions` (ccbridge never launches that mode; see beacon's guards below).

**Two of the rules are enforced by labhand's beacon since 171f4e5 (2026-11-16)**: its
`PreToolUse` hook denies beacon's own MCP tools to subagents, so only the main session can write to the
ledger; and `setup-project` denies edits to agent definitions (`.claude/agents`), so a worker cannot
define an agent with a permission mode of its own.

**What the rules allow** (block `worker-subagents` in `ccbridge/orchestrator_rules/src/60-worker.md`, part of every
builder's prompt): subagents for wide reading only, so the main context stays small; only the main session calls
beacon's tools and checks a subagent's claims before recording them; the main session owns the edits, and at most one
subagent may write, only to files it is given and nobody else touches; a workflow only for reading that one context
cannot hold; never a subagent, or any other way, to get around a refusal.

**Why**: the guards beacon relies on (its hook, the deny rules) were shown to hold inside subagents and
workflow steps, so deeper parallelism does not open a way around them; keeping beacon's channel and the
edits in the main session keeps one actor accountable to the ledger and avoids write conflicts. ccbridge
adds **no** permission rule for this (`runner.beacon_command` passes no `--allowedTools`): auto mode, ccbridge's
default, needs none; outside auto mode Workflow is refused and no allow rule is added to change that, and an allow rule would only skip the auto-mode classifier,
which is what refused the subagents aimed at beacon's files. beacon's deny rules are never loosened. Single jobs (`ccbridge run`, no beacon) get no
such rules in their contract. Tests: `tests/test_contract_subagents.py`.

## Install and check

```bash
ln -s ~/ccbridge/bin/ccbridge ~/bin/ccbridge     # or call ~/ccbridge/bin/ccbridge directly
ccbridge doctor
```

**The run board** is Linux only: its window, the Terminal tab and the panes do not exist on a Mac. **macOS has the command line
but no board**: tasks, jobs, reviews and merges work there, and `ccbridge task show ID` prints a task's state
(`docs/macos/README.md`). On Linux the board starts at every login after `ccbridge autostart install` (below).

### Install on Linux (Kali, Debian)

Followed step by step in a Kali container (ARM64), with zsh and with bash (there steps 2 to 5 and 7), up to the board's
answer. That was on 20 Dec 2026, before the app became the only way to the board: the app is untested on Kali. Not followed there: step 6 (the lab), cloning from GitHub (the four `git clone` came from local copies, so access
to those repositories was not checked) and the login to Claude. Seen on a Kali desktop (ARM64 virtual
machine, Xfce on a virtual screen, not logged in at the screen, the same day, a test program in Claude Code's place,
without the two plugins):

- `ccbridge serve` from a desktop terminal: the board goes on after that terminal has ended; a shell pane whose host was
  killed starts again;
- a job's end, `ccbridge stop` and `ccbridge stop-all --yes` end the job's own processes; the editor, terminals and
  browsers that were open in the repository stay;
- a deleted repo comes back with `gio trash --restore`.

Untested: a real x86-64 machine, cloning from GitHub, the login to Claude.

Paste one block at a time and wait until it has ended.

1. Programs (`procps`: ps; `xdg-utils`: links in the app open in your browser; `python3-gi` and the two `gir1.2-…`: the app's
   window; `rsync`: `refresh-frozen`):

   ```bash
   sudo apt update && sudo apt install -y git python3 python3-venv procps xdg-utils rsync curl bubblewrap \
     python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1
   ```

2. Claude Code. It goes to `~/.local/bin`, as `ccbridge` does in step 3, so that folder must be on PATH: in this shell and
   in later ones (`~/.zshrc` on Kali; with bash, Debian's shell, write `~/.bashrc` instead):

   ```bash
   curl -fsSL https://claude.ai/install.sh | bash
   export PATH="$HOME/.local/bin:$PATH"
   echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
   ```

   Then its login, which asks questions:

   ```bash
   claude auth login
   ```

3. ccbridge, its two plugins (the folders config `plugins` names), and ccbridge on PATH. The repos (these, `labhand`,
   `mast`, `agent-usage-coach`) may live together in any folder, beside each other, instead of in `~`:

   ```bash
   git clone https://github.com/VAHPEM/ccbridge.git ~/ccbridge
   git clone https://github.com/VAHPEM/ccbridge-mast.git ~/ccbridge-mast
   git clone https://github.com/VAHPEM/ccbridge-tokaudit.git ~/ccbridge-tokaudit
   mkdir -p ~/.local/bin
   ln -s ~/ccbridge/bin/ccbridge ~/.local/bin/ccbridge
   ```

4. beacon's own Python environment, and the command ccbridge starts it with (config `beacon_python`):

   ```bash
   python3 -m venv ~/venvs/beacon
   ~/venvs/beacon/bin/pip install 'mcp>=1.7,<3' python-dotenv paramiko
   mkdir -p ~/beacon-frozen
   printf '#!/bin/sh\nexec "$HOME/venvs/beacon/bin/python" -P "$@"\n' > ~/beacon-frozen/py
   chmod +x ~/beacon-frozen/py
   ```

5. beacon's copy (config `beacon_home`), taken from a labhand checkout (config `frozen_source`):

   ```bash
   git clone https://github.com/VAHPEM/labhand.git ~/labhand
   ccbridge refresh-frozen
   ```

6. The lab, only for tasks that use its machines (`--allow-labhand`). labhand's settings and SSH key first (its README,
   "Configure"), with the key in `~/labhand/.ssh_keys`:

   ```bash
   cp ~/labhand/.env.example ~/labhand/.env
   mkdir -m 700 ~/labhand/.ssh_keys
   ```

   Then its Python environment, its registration as an MCP server of Claude Code for your user, and beacon's links to the
   settings and the key (`refresh-frozen` makes them):

   ```bash
   python3 -m venv ~/venvs/lab
   ~/venvs/lab/bin/pip install -e ~/labhand'[mcp]'
   claude mcp add --scope user labhand -e LABHAND_ENV="$HOME/labhand/.env" -- "$HOME/venvs/lab/bin/labhand-mcp"
   ccbridge refresh-frozen
   ```

   `ccbridge doctor`'s row `labhand` says what is missing, with the command that repairs it. On a Mac the registration is
   the same.

7. Check, then install and open the app, in a terminal of the desktop (it starts the board and logs itself in):

   ```bash
   ccbridge doctor
   ccbridge serve
   ccbridge app install
   ccbridge app
   ```

8. The board after every boot, by itself (a systemd user service, no root needed). The second command lets it start before
   anyone has logged in (lingering); ccbridge never runs that one for you:

   ```bash
   ccbridge autostart install
   loginctl enable-linger
   ccbridge autostart status
   ```

- **What beacon needs.** `mcp` is the one package beacon needs to supervise a task (its MCP server): with a Python that
  lacks it, `doctor` shows `No module named 'mcp'`. `python-dotenv` and `paramiko` are for the `labhand` copy beside it, which only
  beacon's VM check (`vm_check`) loads. `mcp` needs Python 3.10 or newer, the `-P` in `~/beacon-frozen/py` 3.11. The
  environment is its own because Debian's and Kali's `pip` refuses to install into the system's Python.
- **Git needs your name** for the commits of a task: `git config --global user.name "..."` and `user.email`, if this machine
  has none yet.
- **`ccbridge doctor`** says `Mac only` for parts that do not exist on Linux, and names the command for a missing piece.
- **The board's service.** `ccbridge autostart install` writes `~/.config/systemd/user/ccbridge-board.service`, enables it
  and starts it; it runs this checkout's `ccbridge serve`, output in `~/.ccbridge/autostart.log`. Without lingering it starts at your first login
  after a boot, and about 10 seconds after your last logout systemd ends the board with its panes and running jobs (with
  lingering they go on); without the service, run `ccbridge serve` after each login. `status` and `ccbridge doctor` show the
  service's state and `Linger=yes` or `no`. Run `install` again after moving python3, git or the checkout.
  `ccbridge autostart uninstall` removes it; a running board goes on.
- **Why it is set up so.** `serve` starts the board and exits, so the service is `Type=oneshot` with `RemainAfterExit=yes`: it
  stays active, and the board and its panes stay in it. `KillMode=process`: stopping or restarting the service never kills the
  board or a pane (systemd's default would kill them all). `Restart=no`: systemd never starts a second board or fights
  a running one. `ManagedOOMPreference=avoid`: when memory runs out, systemd-oomd ends a whole service at once, here the
  board with every pane and job; this makes it pick another one first.
- **Restarts go through the service.** With it installed, every board start or replacement (`serve`, `graph`, the restart after
  `task finish`) runs `systemctl --user restart ccbridge-board.service`, so the board belongs to the service and not to
  the terminal or app that called ccbridge, and does not end with it. When that fails the board is started directly:
  the command says why, and `ccbridge doctor` shows `board started by systemd: no` with the fix.
- **Programs with a window, started from a pane.** A board that started at boot does not know your screen (no `DISPLAY` /
  `WAYLAND_DISPLAY`), so neither do its panes: such a program needs these variables set in the pane.
- **Notices on the desktop** (a pane waits for you, a repo has gone quiet) use `notify-send` (`sudo apt install -y libnotify-bin`).
  Without it, or while nobody is logged in to a desktop, there are none; those on the phone (`ntfy_topic`) still go out.
- **Repo delete and forget** move to your Trash (`~/.local/share/Trash`), where a file manager can restore from. A folder
  on another disk than that Trash is refused.
- **Background runs of a REQ** (`ccbridge req bg`) are sandboxed by bubblewrap (`/usr/bin/bwrap`). A run reads your files
  but not `~/.ssh` or the board's login records, and writes only to `/tmp`, `/var/tmp`, `~/.cache` and, in the ccbridge
  home, `scratch/` (except `scratch/orchestrator/`) and `logs/`. It cannot reach the desktop, D-Bus, `systemd --user`,
  Docker, libvirt, the ssh and gpg agents, tmux or any other unix socket, nor use `sudo`, `at` or `crontab`. **The network
  stays open**, as on a Mac: the internet and what listens on this machine's ports (Ollama), so a run could send
  out what it can read. NVIDIA and AMD cards work. An empty `~/.ssh` is made if you have none, so that it can be hidden.
  Without bubblewrap, or where the system refuses it user namespaces, a run does not start and the refusal says why;
  `ccbridge doctor` tries a tiny run and shows the result.
- **The API key** (jobs that bill the Anthropic API). Store it in a terminal of your own; it is asked for without being shown:

  ```bash
  ccbridge apikey set       # or from a password manager through a pipe
  ccbridge apikey status    # stored and readable? never shows any part of it
  ccbridge config api_billing=true api_share=50
  ccbridge apikey remove
  ```

  It lies encrypted in the ccbridge home (`systemd-creds --user`, systemd 256 or newer) and opens only for your user on
  this machine. With an older systemd nothing is stored and jobs stay on the subscription. Workers are refused the
  commands and the file by name, which is best effort: without the box, a program that runs as you could still decrypt it. With the
  box on (`box` or `store`) the stored key is not there for a worker, and its jobs bill the API all the same: a small relay
  beside each job holds the key and passes only Claude Code's own requests to the Anthropic API, until the job ends or reaches
  its ceiling. When the relay cannot start, the job uses the subscription and says why (`billing_why`). It rests on two settings of Claude Code
  that are not documented for users: if after an update every job on the API fails at once, set `ccbridge config
  api_billing=false` (`docs/ARCHITECTURE.md`, "The relay of an API job").

  **What pays, and when it is used up.** The monthly credit of a Claude plan pays for the headless jobs (`claude -p` with a key of the
  Console organization linked to the plan), not for interactive Claude Code, so not for an Eureka pane. When it is used up the API
  stops, unless the organization has bought credit or has auto-reload on: **then that money is spent**, up to `api_day_usd_max` a day.
  When the API stops, the job's task goes on with the subscription by itself and new tasks use the subscription too; after 24 hours one job
  tries the API again. A spend limit that is reached (yours in the Claude Console, or your usage tier's for the month) does the same and is
  named as such; raise it there and run the command below to go on at once. After a refused key (expired, not valid, without a workspace) the API rests until `ccbridge apikey set` stores a new
  one. `ccbridge config api_billing=true` ends either rest at once. `ccbridge apikey status`, the board and `ccbridge doctor` say what
  happened. On macOS there is no such rest: a job the API refuses ends in an error.
- **A folder whose name is not UTF-8** (an old disk, an unpacked archive) gets no task or plan: rename it first.

**The run board as a desktop app (Linux).** Once, in a terminal of the desktop, from the main checkout:

```bash
ccbridge app install      # a launcher in the app menu and an icon on the desktop
ccbridge app status       # there, current and trusted?
ccbridge app              # open it (or click the icon)
```

The board opens in its own window, full screen and logged in to the Terminal tab; a board that is not running is started
first. The window is the only way to the board: no browser shows it, on this machine or another. F11 or the buttons at the top lead back to a normal
window or the desktop, a second click brings the open window to the front, and closing it stops no work. It needs
`python3-gi`, `gir1.2-gtk-3.0` and `gir1.2-webkit2-4.1` (Ubuntu's desktop has them).

- **Go straight to a page:** `ccbridge app open <plan | task | repository>` shows it in the open window, or opens one there. Give
  an id or its unambiguous start, or a repository's name or path. `task show`, `plan new` and the orchestrators print
  this command for you to copy.
- **Log out:** `ccbridge term logout`. Closing the window ends only that window's login. F5 logs in again.
- **The board does not answer:** the window says why and offers "Try again", which starts the board once more. If that does not
  help, run `ccbridge serve` in a terminal: it starts the board or prints the reason. `ccbridge doctor` shows whether the
  service runs it; the board's own output is `graph-server.log` in the ccbridge home. Panes and jobs live on meanwhile. After an
  update of ccbridge's window, close it and open it again.
- **From another machine:** `ccbridge app dial` is the board's end of a connection over SSH: a client there starts
  `ssh HOST ccbridge app dial` and speaks to the board through that one pipe. This is prepared only: no app for another
  machine exists yet, and it has not been tried over a real SSH line. It starts no board, opens no port, and is refused to
  a worker.
- **On a Mac** there is no window and no board; the command line works.

Details, keys and what was tested: `docs/desktop-app.md`.

**What does not exist on Linux:**

- the notification at the end of each job (config `notify`);
- windows that open for a job and close themselves: use the board or `ccbridge tail JOB`;
- keeping the machine awake, and `--allow-mac`.

## Third-party code

- **xterm.js** (`@xterm/xterm` 6.0.0) and **@xterm/addon-fit** (0.11.0), MIT licence, vendored in
  `ccbridge/web/vendor/xterm/` (`xterm.js`, `xterm.css`, `addon-fit.js`, the licence text in `LICENSE`, package
  versions and sha256s of the tarballs and files in `VERSIONS.txt`). The board serves them from this checkout
  only, never from a CDN. To update: `npm pack` the new versions, copy the same three files, regenerate
  `VERSIONS.txt`; `tests/test_term_vendor.py` checks the hashes and the globals the Terminal tab reads.
  ccbridge runs from its checkout (`bin/ccbridge`); `pyproject.toml` ships no package data, so nothing else
  lists these files.

## Notes and limits

- Needs beacon with the `orchestrator` actor (labhand commit 723d3be or later; `doctor` checks);
  mid-session answers need e61d63d, and an orchestrator lead resetting a stall needs 7ba8487.
- beacon itself defaults its model budgets to 0 since labhand ed1d7bb; ccbridge sets them to 0 for
  every task anyway (a `--set max_…_calls=N` of your own wins).
- Every task (and plan) is initialised with `problem_approval=human` next to the zero budgets; a
  `--set problem_approval=auto` of your own wins. Needs a beacon with `propose_problem` /
  `accept_problem` and the `proposed` status.
- **beacon-frozen** holds a copy of `beacon/` *and* `labhand/` (beacon's VM tools import labhand). Refresh
  both with `ccbridge refresh-frozen` (`--dry-run` first to see what changes): it refuses while any job is
  live (starting included) and holds the lock every job start takes from that check through the copy, so
  no job starts mid-copy; it runs `rsync -a --exclude __pycache__` for `beacon/` and `labhand/` (no
  `--delete`) and records the copied commit in `FROZEN.json` (`doctor` shows it); `~/beacon-frozen/.env` and `.ssh_keys` are symlinks to `~/labhand`'s, so the
  copy finds the lab: `refresh-frozen` makes them when missing or dead, and never replaces a real file or folder there.
  A worker's own labhand MCP server is the user-scope one (`claude mcp list`) and
  never sees beacon-frozen: ccbridge keeps beacon_home off the worker's `PYTHONPATH`.
- A stall (`lighthouse_exhausted`, `lighthouse_dry`, budgets, `max_sessions`) shows on `board` as
  "act as the lighthouse": the orchestrator adds a lead (`lead`) or reopens a node, then `task continue`.
- In checkout mode, edits Ve makes in the checkout while a job runs end up in the task's commit (later ones
  refuse the finish, see Finish); give a task a worktree (`--worktree yes`) when you keep working in that repo.
- The brief / spec is passed as an argument, so it is visible in `ps` to other users of the Mac.
- A job killed with SIGKILL (or a reboot) shows as `lost`; `task continue` relaunches the run.
- **Terminal windows** of the jobs, and `ccbridge cleanup` (macOS; on other systems a no-op): `docs/macos/README.md`.
- Tests (fake `claude` + fake `beacon`, no model): `python3 tests/run_parallel.py` runs the core tests in parallel with
  the standard library (pytest per test class, no xdist; about 45 s on Ve's Mac), `tests/run_suite.sh` serially: core
  (about 5 minutes, measured 2026-11-22), then the plugin repos' tests against this tree; see CLAUDE.md "Test". The
  core tests load the plugins from the checkouts `CCBRIDGE_MAST_SRC` / `CCBRIDGE_TOKAUDIT_SRC` (default
  beside the main checkout, else `~/ccbridge-mast` / `~/ccbridge-tokaudit`). Task verifies use targeted tests,
  never the whole suite: the orchestrator runs it once, serially, on current main before `task finish`.
