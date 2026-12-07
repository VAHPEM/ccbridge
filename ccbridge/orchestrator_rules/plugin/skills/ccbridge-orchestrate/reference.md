# ccbridge orchestration: reference

Detail moved out of `SKILL.md`; section numbers are the skill's.

## 1. Recording a plan step
`plan add <plan> P<n> "<approach>" --rationale ...` -> `P<n>.S1`; `plan start`; `plan evidence <plan> P<n>.S1 "<summary>"
--content-file <f> --kind note` (prints `evidence #k`); `plan close <plan> P<n>.S1 done --evidence k`;
`plan propose <plan> P<n> P<n>.S1 --evidence k` (runs the step's verify; without one,
`ccbridge verify <plan> P<n> --accept --why ...`).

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
