# ccbridge orchestration: reference

Detail moved out of `SKILL.md`; section numbers are the skill's.

## 1. Recording a plan step
`plan add <plan> P<n> "<approach>" --rationale ...` -> `P<n>.S1`; `plan start`; `plan evidence <plan> P<n>.S1 "<summary>"
--content-file <f> --kind note` (prints `evidence #k`); `plan close <plan> P<n>.S1 done --evidence k`;
`plan propose <plan> P<n> P<n>.S1 --evidence k` (runs the step's verify; without one,
`ccbridge verify <plan> P<n> --accept --why ...`).

## 2. Verify commands
- The pre-runs (`task new`, `problem add --verify`, `set-verify`) have `BEACON_CANDIDATE` empty: a script takes the tree
  as `${1:-$PWD}` / `${BEACON_CANDIDATE:-$PWD}`, and a crash (Traceback, missing file) counts as failed, never as the
  expected exit code.
- A pipe into `tail` hides pytest's exit code: run `pytest -q -rN` unpiped.
- A propose that timed out leaves the candidate `pending_verification`: wait one tick, then check it yourself and
  `ccbridge verify`, or raise the limit and propose again.

## 4. The automatic round (config `auto_round` = `{"<repo name>": true}`)
- The continue comes `auto_round_grace` (120 s) after your logged decision, only when `continue` is the one next step; a
  manual `task continue` in the grace is fine (claimed once).
- Nothing starts while a live job waits for the usage limit, nor on a task that waits for Ve, is held or a `--req`
  task, has an error, or whose last job ended on a stall or the usage limit.
- Review apply (at once, no grace): the review ended with every problem settled and nothing waiting, its folder keeps
  the findings contract, and the implementer is open with no question, candidate or proposal.
- Continue: the last job ended `needs_human` / `ended` (not failed, stopped, lost), workable problems are left, no
  question, candidate or proposal, and since that end you logged a mechanical op (answer, verify, reject, accept or
  reject of a problem, `problem add`, `set-verify`, `review apply`). Without one, `task continue` yourself. The grace
  runs from the last `decisions.md` entry (a `spec.md` edit is not one).
- Every continue, manual too, is logged in `decisions.md` with its trigger, `auto|manual` and pane.
- A candidate beacon is still verifying (within `verify_timeout` plus a margin) is not reported as "to verify".

## 5. Main moved, merge check on a wired worktree
- The board restart after a merge runs the pre-merge code: after a merge changing how the board starts
  (`boardserver`), check the board rows of `ccbridge doctor` and restart its service. Linux:
  `systemctl --user restart ccbridge-board.service`; macOS: `launchctl kickstart -k gui/$(id -u)/com.vahpem.ccbridge.board`.
- macOS only: a permission error that granting access does not fix: macOS charges the responsible process. Check
  `doctor`'s "board started by launchd" (no: the kickstart above, then restart the pane); more: the repo notes.
- **Push after the merge** (no wait for Ve): `git fetch`, note the tested commit of main (`git rev-parse main`: `<sha>`; main can
  move meanwhile), then scan what goes out, every commit (`--cc`: merge commits too) and not only the end state:
  `git log -p --cc <remote>/main..<sha>` through a `grep -nEi` for keys, tokens, passwords, `.env` and, in a public repo, home
  paths, host names and addresses; read the hits only. Clean: push exactly that commit, `git push <remote> <sha>:main`.
  A real hit: do not push, tell Ve (it is already in a commit). No remote: do not make one, that is publishing something new.
  Refused as not fast-forward: someone else pushed; look, bring it in as a task, never force.
- The same tests fail after a "flake" note: suspect order dependence (the task's + the failing test files, one session).
- Moved again after a staged merge: finish commits the branch and refuses the merge; the worker merges main again.
- Old base, diff no longer applies: the worker stashes, `git merge --ff-only <main>`, pops, resolves, never commits; add
  a problem verifying `git merge-base --is-ancestor <sha> HEAD`.
- If main changed `CLAUDE.md`, compare the kept `CLAUDE.md.beacon-bak` with `git show <old base>:CLAUDE.md` before
  deleting it.
- Wiring blocks `git merge main`: test main (or another tree) + its patch in a temp worktree. After a staged merge or
  ff the patch is `git diff main` (plain `git diff` shows only unstaged edits). `git add -N` only its new files, by
  name (never `git add -N .`: it adds beacon's wiring); keep its `CLAUDE.md` edits (else those tests are missed), not
  the `<!-- beacon:worker-rules:begin -->`..`end -->` block.
- Merge check while several orchestrators share the repo (serial runs lose the race to a moving main): the fast runner
  where the repo notes allow it (some forbid it beside jobs); better, the merge queue.
- Before `merge enqueue` the task branch must contain main (a real `git merge`; files copied over from main are not
  one and end in `merge_conflict`): catch up right before enqueueing. If the worker cannot merge, you do and it only
  resolves the markers. Uncommitted tree, main and the task share no changed file: `git reset --soft <main>`, then take
  every file main changed from `<main>` (`git checkout <main> -- <files>`; remove those it deleted).
  Staged merge, main moved again: also drop MERGE_HEAD / MERGE_MSG / MERGE_MODE first (LESSONS: "Main moved files").
- `Terminal guard (L1)` teardown errors: a pane the board makes during a suite no longer counts (its owner.json); only
  a board server not yet restarted onto that code still trips it (enqueue again). Otherwise a test leaked: fix it.
- A long check script: read the head of its output after about 60 s (a patch that does not apply fails at once).
- A worker without beacon tools: file the step yourself (`plan add/evidence/close/propose` on the task id; propose runs the verify).
- A staged merge cannot be redone with `git merge main` (MERGE_HEAD exists): `git apply --index` the new main's diff (`--3way` for shared files), move MERGE_HEAD; predict the queue's merge with `git merge-tree --write-tree main <probe commit of the index>` before enqueueing.
- A re-measure missing only under load: declare the re-run rule (load gate, runs, arms) first; use that run.

## 6. The review threshold; a review spec by hand
Threshold (`review_need`, Ve 2026-12-09): a task needs a review when its tree vs its base (untracked files in, wiring
out) has >= `review_min_lines` (default 100) added + deleted lines, `*.md` not counted, or touches a glob of
`review_risk_paths` (config `{repo name: [globs]}`; defaults for ccbridge, mast, labhand; a repo you set replaces
only its own; other repos: lines only). Never: docs-only, plans, reviews, `--req` and token-audit tasks. While a
settled task needs one and has none (no `review_of` task) and no skip: one `review needed` line in `tick` / `watch`
/ `board`; `task finish` / `merge enqueue` print it and go on. After a review (or `review skip`) only the change
since its snapshot (`pre/TREE`) or the skipped tree counts: `fix round needs review -> review new <impl>
--since-review <rev>` (the reviewer gets `pre/since-<rev>.patch` plus the full diff as context). `--base <commit>`
(an ancestor of the implementer's HEAD, else refused): the reviewer diffs from it, e.g. a wave's start on main, so
one review sees the merged tasks plus this one. `review skip --why` (>= 8 chars) goes to `decisions.md` and
`task.json`; a later change meeting the threshold warns again.

A review spec by hand (when `review new` cannot be used):
(`review new` itself saves the implementer's pre-review state in `<implementer dossier>/reviews/<review>/pre/`.)
The reviewer sees only the spec and `git diff <base>...ccbridge/<id>`, treats the implementer's worktree as read-only
(copies it to run anything), backs each finding with a demo that passes while the defect exists; related tests only,
never the whole suite; its checklist verify accepts any severity notation. You run the demos and `problem add` each
finding, append `## Round N`, `task continue`. After the fix round copy the whole `review/` folder (missing helper:
exit 1) and require each demo's own FIXED line, not only `test $? -eq 1`. Close it with `--no-commit`.

## 7. Read ledger state cheaply
`sqlite3 ~/beacon-runs/<task>/ledger.db "select id,status from nodes where kind='problem'"`

Load tests: the spec stops load in a `finally`; then `pgrep -f multiprocessing.spawn`, kill only orphans whose cwd is
that task's worktree.
- A resumed session keeps its old model unless `--model` is passed. Keep reasoning in notes, `task note`, the plan ledger, not the conversation.
- A test list from a glob: zsh `setopt nullglob`, and refuse an empty list (pytest given none runs the WHOLE suite).

## 8. Single jobs (no beacon)
A brief (Goal / Context / Scope / Targets / Done when / Hints) and
`ccbridge run --cwd <repo> --brief <file> --wait 110`; `wait <job>` (exit 3 = still running), `status <job>`,
`digest <job>` for the `## CCBRIDGE REPORT`. `resume <job> --brief <file>` keeps the session; a new `run` starts fresh.

## 11. What a rename does from the repo's own pane
A detached helper stops the repo's panes, moves the folder and migrates pane state and conversations.

## 16. Heads-ups between orchestrators
- One thread per collision: the first heads-up for two tasks (per kind) is its root; a later one in the same thread
  names only what is new (new shared files, a new hold). The root's `needs_reply` lists both owners; any message of
  yours in the thread (`orch msg <other> "..." --re <any message of it>`; the options go anywhere) answers it. Until
  then `tick`, `watch` and `orch inbox` show `reply needed: <subject>`; after `heads_up_reply_min` (15) minutes one
  reminder, then one every `heads_up_reply_repeat_min` (60), until both answered or one task closed.
- An agreement is between orchestrators; the merge queue and the start arbiter (plan priority, aging 30 min, FIFO
  inside a level) still run in their own order: the one that waits does not `task continue` or
  `merge enqueue` before its turn, and brings main in after, as agreed.
- *Slot wait* (your task waited `heads_up_slot_wait_min` for a job slot, or you run most slots): information only,
  one thread per owner. Never about two tasks of one owner, plans, review copies or closed tasks.

## 14. Eureka pane trouble
`req_nopane`: `ccbridge eureka open --repo R`. `req_untaken` (quiet if it ran a turn and works another REQ): a trust
or "New MCP server" prompt waits; only Ve answers it. "last turn cut by an API error": pane 7 `ccbridge eureka restart
--repo R`; panes 1-6: Ve.

Per owner (G-13): each owner has its own Eureka (`req new --title "<= 60 chars>" --owner X` or `--as app:NAME`; a pane's own REQs carry the
pane as owner; no owner: the shared one). `req list --mine`: your REQs. At most `eureka_max` (default 6, the shared
one included) Eurekas per repo; they open and close by themselves. `req_eureka_wait` (limit / memory): do nothing, it
opens when a slot or memory frees; on memory pressure Ve lowers `eureka_max`. By hand: `ccbridge eureka open --repo R
--owner X` (same limits). Ve sees them in the Eureka tab (route `#/eureka`), not in the Terminal tab.
Each Eureka takes its REQs oldest first.

Chain stuck on Ve's setup (two inconclusive follow-ups, next arms need Ve): you may adopt the arm settling the safety
guardrail deterministically (0 false hits on Ve's work); say why in `req ack`.

**A REQ's background runs** (an Eureka's pipeline, guard: `ccbridge req bg start`, never launchd). When Ve says pause /
continue / end a REQ's run: `ccbridge req bg pause REQ --why "..." --ve-words "<his words>"` (`req bg resume` /
`req bg stop` alike; `--name N`: one run, else every run of the REQ). Only the REQ's owner (you, if you opened it) or
its Eureka may; a stopped run is never resumed (Eureka starts a new one). `ccbridge req bg list REQ`: state, pid, logs.
Never ask Ve to type into a Eureka pane for it, and never relay "Ve allows ..." for Eureka to do it. Each change and a
run's end reach you and the Eureka as one `req_bg` watch line.

## 15. Lessons
- Never `pkill -f` a suite: find its pid with `lsof`.
- After `merge_failed` catch up with `git merge --no-commit --no-ff main` (staged), not `--ff-only`; grep `tests/` for a launch string you change.
- `--mast` cannot write via `--link` (use a git-ignored worktree dir; copy out before finish).
- "nothing left for the worker": `problem add`. `plan link` replaces: one step per task.
- Heuristics: re-score on real samples each round.
- Permission rules under `dontAsk`: allow `Edit(//f)`, not `Write(//f)`; `//` is absolute, `/` relative to the
  settings source; `--setting-sources ""` drops user / project / local settings; no prompt right after `--tools`.
- Desktop Commander waits: under 120 s each (140 s drops the bridge); poll output files.
- One feature split across parallel tasks: fix the contract first (function names, JSON shapes, endpoint) and let each side
  import the other lazily, so they merge in any order; then one integration task WITHOUT fakes proves the joins (it found
  the -1743 handling and an empty restart label).
- A reviewer's demo of a contract you then change cannot be the verify: write a test-based one.
- A spec that touches a capped file (size-capped rules, CLAUDE.md) states the caps and whether they may move; check
  the worker kept every other rule (a phrase list before and after).
- Fix-round reviews: `auto_round` applies every reproduced finding, even one you rejected as a worker proposal; to keep
  a decision, `review apply --skip F<n> --why "..."` (or accept that a review may re-add it). It does not apply a
  review of a task that ended `needs_orchestrator`: `review apply` by hand.
- A task that touches CLAUDE.md (byte cap) merges current main and runs `tests/test_claude_md.py` on the merged tree
  before `merge enqueue`: three tasks that each met the cap alone broke it together.
- Before blaming a branch for a failing test, measure it on main (several runs): a flaky test on main is not the
  branch's. The queue's order-dependence detection is trustworthy.
- Shell: zsh aborts the whole line on an argument starting with `=` (`echo ====`); a scratch folder under
  `~/.ccbridge/scratch` must be new (check first); never `git add -N .` in a worker's tree (it marks the wiring files).
- Plugin repos (`ccbridge-mast`, `ccbridge-tokaudit`) are code the board loads: `--worktree yes`; a finish there restarts the board; changing config `plugins` needs `ccbridge serve`.
- A task whose verifies run several test files or a plugin suite: `ccbridge config <task> verify_timeout=600 --why ...` at creation.
- A verify that runs the CLAUDE.md test set (12 files, ~5 min serially): `verify_timeout=900`.
- A verify that runs a worker's tests: under a fake `HOME`, then compare the real `~/.ccbridge/config.json` bytes; a guard only fails, never restores. Verify behaviour or an anchored line, not a broad grep.
- zsh: keep a test list in an array, `F=(a b); pytest "${F[@]}"`; a plain variable is not word-split (pytest ran nothing).
- `auto_round` (`orch_auto`) in another pane's tick may apply a review task of yours: expected, not a foreign orchestrator.
- A task's CLAUDE.md change is one byte-neutral map-row edit (detail in docs/); bring main in right before `merge enqueue`.
- Check scripts: size via `tests/test_claude_md.py`, not `wc -c CLAUDE.md` (counts beacon's block); never glob the 12 CLAUDE.md tests.
- A tick hook must not spawn a process (`tests/test_board_subprocess_count.py`): read in-process (ctypes), not `sysctl`.
- An answer to a worker that overrides the spec goes into spec.md too (a Round note): a reviewer sees only the spec and the diff.
- App-chat: run `orch inbox` alone, never chained after `tick` in one shell call (the unread count is consumed, no text shows).
- `task continue` when all remaining problems are `blocked` starts a job that ends in 0 s: `ccbridge reopen <task> P<n> --why ...` first.
- A small low-severity fix on a risk path after two reviews: `review skip <task> --why "..."`, not a third review; a pinned demo that now prints DEFECT after a legitimate later fix: note it, rely on the replacing test.
- A merged-main verify includes `tests/test_claude_md.py`; a task needing no CLAUDE.md change keeps main's file exactly. Two same-plan tasks sharing a file: expect a queue conflict for the second, or give the file to one task.
- Names: `ccbridge names backfill` once after a store change; never put "T5:" in a title; `ccbridge rename` a plan once settled. Machine-read line phrases stay as they are, names are added around them.
- Before `merge enqueue`, predict the merge from the WHOLE working tree (temporary index, `git add -A` minus the beacon
  wiring, `git merge-tree --write-tree`), not the index alone (that missed a board.js conflict); run the targeted tests on it, both pythons.
- `merge enqueue` is refused while the task is inside a running batch that is bisecting: wait for its merge_failed, enqueue again.
- A worker that marked problems blocked: `reopen` them before `task continue`, else the job ends in 0 s.
- A CLAUDE.md near its byte cap conflicts at every main move: each catch-up round re-runs `tests/test_claude_md.py` in its verify.
- Wait for a merge with `watch` / `tick` (`merge_done`), never by grepping `git log` for the task id: the queue may fast-forward main to a commit titled with the task title only (two such loops waited 5-6 h).
- `ccbridge config <task>` needs the full task id (short names like `P58.T4` are refused there).
- A worktree with no commit of its own catches up with main by `git stash push`, `git merge --ff-only <main>`,
  `git stash pop`, then a conflict check. Several verified tasks enqueued together can share one merge batch (batches took ~45 min under load).
- `orch inbox` also lists older messages addressed to the repo: read the newest lines.
- Live checks that open Terminal windows wait until `ccbridge merge status` shows no running batch and no whole suite runs.

## 18. Lab machines: start, use, put back
- The spec names the machine, what runs on it, and how it is left. The worker looks first (`vm_status`) and notes
  whether the machine was on.
- **Mode by kind of work** (measured 25 Dec 2026):
  - Our own repository's tests: `--repo-test HOSTS` with the machines' holds. Commands and the upload of the repository's
    tree pass; stop, revert, snapshot and GUI do not, nor a disposable start.
  - Only looking: the default. The worker gets ONE action (for example `vm_start`); its answer is machine output, and from then
    on Mast refuses every command, GUI action, upload, download, start, stop and revert: nobody is there to confirm. Reading
    goes on (`vm_status`, `read_file`, `win_windows`, `win_screenshot`, the static analysis tools).
  - Running a foreign program, clicking on the desktop: the mode labhand's repo notes name. None named: that step waits, say
    so to Ve once, the rest goes on. Never `--no-mast` to get around it.
- `vm_start(host, disposable=True)` for untrusted files: every disk write of that session is gone when it stops.
- **You put the machine back, not the worker**, once its job has ended: `vm_revert(host)` stops it and starts a fresh disposable
  session; off before: `vm_stop(host)` last. `vm_revert` does not undo a normal session's changes: restore the clean
  snapshot (`vm_snapshot`, action `restore`; none yet: `create` it before the task, machine stopped). Check with `vm_status`
  before you free the hold. Use your own `mcp__labhand__vm_*` tools: these power, snapshot and status calls are the only lab
  calls you make yourself (the one exception to rules 1, "test-machine work goes to a worker"); never run a program there.
- labhand refuses to stop or revert while one of its jobs runs there: end that job first, never `kill` the machine for it.
- One worker per machine at a time: the hold its repo notes name (`--hold R`).
- No lab machine ready (`doctor`): park that step (`plan` note, what it waits for), start the independent ones.
- Steps that stay Ve's: collect them, one commented script (what each command does, why it needs him, how to undo it),
  handed over once, with what you check afterwards.
