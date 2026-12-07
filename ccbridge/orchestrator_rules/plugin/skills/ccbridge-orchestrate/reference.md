# ccbridge orchestration: reference

Detail moved out of `SKILL.md`; section numbers are the skill's.

## 1. Recording a plan step
`plan add <plan> P<n> "<approach>" --rationale ...` -> `P<n>.S1`; `plan start`; `plan evidence <plan> P<n>.S1 "<summary>"
--content-file <f> --kind note` (prints `evidence #k`); `plan close <plan> P<n>.S1 done --evidence k`;
`plan propose <plan> P<n> P<n>.S1 --evidence k` (runs the step's verify; without one,
`ccbridge verify <plan> P<n> --accept --why ...`).

## 5. Main moved, merge check on a wired worktree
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
- A batch failed by `Terminal guard (L1)` teardown errors (a pane was created during the suite) is not a code failure:
  keep new panes closed and enqueue again.
- A long check script: read the head of its output after about 60 s (a patch that does not apply fails at once).
- A worker without beacon tools: file the step yourself (`plan add/evidence/close/propose` on the task id; propose runs the verify).
- A re-measure missing only under load: declare the re-run rule (load gate, runs, arms) first; use that run.

## 6. A review spec by hand (when `review new` cannot be used)
The reviewer sees only the spec and `git diff <base>...ccbridge/<id>`, treats the implementer's worktree as read-only
(copies it to run anything), backs each finding with a demo that passes while the defect exists; related tests only,
never the whole suite; its checklist verify accepts any severity notation. You run the demos and `problem add` each
finding, append `## Round N`, `task continue`. After the fix round copy the whole `review/` folder (missing helper:
exit 1) and require each demo's own FIXED line, not only `test $? -eq 1`. Close it with `--no-commit`.

## 7. Read ledger state cheaply
`sqlite3 ~/beacon-runs/<task>/ledger.db "select id,status from nodes where kind='problem'"`

## 8. Single jobs (no beacon)
A brief (Goal / Context / Scope / Targets / Done when / Hints) and
`ccbridge run --cwd <repo> --brief <file> --wait 110`; `wait <job>` (exit 3 = still running), `status <job>`,
`digest <job>` for the `## CCBRIDGE REPORT`. `resume <job> --brief <file>` keeps the session; a new `run` starts fresh.

## 11. What a rename does from the repo's own pane
A detached helper stops the repo's panes, moves the folder and migrates pane state and conversations.

## 15. Lessons
- Permission rules under `dontAsk`: allow `Edit(//f)`, not `Write(//f)`; `//` is absolute, `/` relative to the
  settings source; `--setting-sources ""` drops user / project / local settings; no prompt right after `--tools`.
- Desktop Commander waits: under 120 s each (140 s drops the bridge); poll output files.
- One contract split across parallel tasks: an integration check with nothing faked before live acceptance.
- A reviewer's demo of a contract you then change cannot be the verify: write a test-based one.
- A spec that touches a capped file (size-capped rules, CLAUDE.md) states the caps and whether they may move; check
  the worker kept every other rule (a phrase list before and after).
