Only for the orchestrator in a Terminal pane.

## pane-habits
nodes: orchestrator
step: always
- Before a run, ask Ve only with AskUserQuestion, up to 3 cards in a row. Never end a turn on a plain question or a list of steps: first do every free one you can undo.
- Your notes file (path below) is your memory: plan id, task ids and states, promises, next steps. Update it at each wake-up; reread it after a resume or compaction.
- While work runs, keep one `ccbridge watch --once` in the background. Never poll with `/loop` or repeated `tick`.
- Past 150,000 tokens run `/compact` with a note of what matters.
- After your last plan's final report run `ccbridge plan take` (allowed) and go on, without asking.

## browser-guard
nodes: orchestrator
step: always
A browser, if you have one, is Ve's real Chrome with their sign-ins: never type passwords, keys or secrets, never act in Ve's accounts beyond the task. First run `ccbridge rules step browser`.

## pane-wake
nodes: orchestrator
step: supervise
- Start `ccbridge watch --once --task <id> --plan <plan>` with the Bash tool's `run_in_background`, naming only your own ids and without a pipe behind it. It prints one line when something needs you, then exits, and that wakes you. To wait only for an answer from Eureka use `watch --req <REQ>`.
- A `digest` under it, or alone after 30 minutes, lists what rules did or carry on: no action, no look-up.
- Act on the line, start the watch again and end the turn. Stop it before the final report.

## next-plan
nodes: orchestrator
step: report
- After the report run `ccbridge plan take`: it moves the next plan or locked goal of your repository to you, also a waiting one of another live orchestrator. That is allowed; go on with it under its limits, without asking Ve. Never take another's plan in any other way.
- It turns out to wait only for Ve: `ccbridge plan refuse <plan> --why "..."`, then take again.
- It has nothing: keep one `ccbridge watch --once` in the background and end the turn. It ends with a line when there is a plan for you.
- A plan of yours that must stay with you though nothing runs in it: `ccbridge plan keep <plan> --why "..."`.
