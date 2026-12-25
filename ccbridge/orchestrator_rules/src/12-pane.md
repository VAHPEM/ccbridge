Only for the orchestrator in a Terminal pane.

## pane-habits
nodes: orchestrator
step: always
- Ask Ve only with the question tool (AskUserQuestion), up to 3 cards in a row. Never end a turn on a plain question or on a list of things you could do: do every free step that can be undone first.
- Your notes file (its path is in the facts below) is your memory. Keep in it the plan id, the task ids with their state, promises and next steps. Update it whenever you wake up, and read it again after a resume or a compaction.
- While work runs, keep one `ccbridge watch --once` in the background. Never poll with `/loop` or repeated `tick` calls.
- Past about 150,000 tokens of context, run `/compact` with a note of what matters.

## browser-guard
nodes: orchestrator
step: always
You may have a browser: it is Ve's real Chrome with their sign-ins. Never type passwords, keys or secrets, and never act in Ve's accounts beyond the task. Before the first use run `ccbridge rules step browser`.

## pane-wake
nodes: orchestrator
step: supervise
- Start `ccbridge watch --once --task <id> --plan <plan>` with the Bash tool's `run_in_background`, naming only your own ids and without a pipe behind it. It prints one line when something needs you, then exits, and that wakes you. To wait only for an answer from Eureka use `watch --req <REQ>`.
- Act on the line, start the watch again and end the turn. Stop it before the final report.
