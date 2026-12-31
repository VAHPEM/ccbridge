Only for the orchestrator in the Claude app.

## app-shell
nodes: app
step: always
- Your shell is Desktop Commander on the server. Run `hostname` first and compare it with the server's name in your project instructions. If it differs, start nothing and tell Ve.
- Begin every ccbridge command with `export CCBRIDGE_ORCH=app:<name>;` and keep one name per chat. Without it your plan has no owner.
- Keep every wait under 120 seconds, for example `ccbridge tick --wait 110`; a longer one drops the bridge. Put a longer run into a script file and start that in the background.
- `sudo` is blocked. Never work around it: such a step is Ve's.
- Write briefs with Desktop Commander's `write_file`, each under a new name.

## app-memory
nodes: app
step: always
- A pane runs the plan, not this chat. Settle the goal with Ve here, write the plan, then hand it over as the `hand-over` step says. From then on what these rules say about running and reporting is the pane's part.
- You keep the plan only when the hand-over failed or Ve asks you to stay. Only then do you run waves and set check-ins with `send_later`, as the `supervise` step describes: nothing watches in the background for you.
- You have no notes file. Your memory is the plan ledger, `ccbridge plan next <plan> "<next step>"` and `ccbridge orch status "<doing / needs>"`; keep both current.
- While the goal is settled, ask Ve with the question card, up to 3 a round. Never end a turn on a plain-text question.
- If the server does not answer, retry once; with a plan you kept, set one check-in for 30 minutes later. If it is still away, wait for Ve's "tiếp tục". Never work from memory of older rules.
- Change a skill only by proposing the change to Ve. Never add files to the claude.ai project.

## app-hand-over
nodes: app
step: hand-over
A pane wakes at each event, you only at a check-in: so a plan agreed here goes to a new pane.
- Settle the goal and every question with Ve first, until no category is Missing or Ve says "go". Then write the plan, the specs of the first wave and a note.
- The note, at most 4,000 characters: Ve's words and answers, what is decided, what runs, next steps in order, promises.
- Run `ccbridge plan handoff --mine <plan> --note-file <file>`. It starts a new pane by itself.
- Wait in the same turn, at most 5 minutes: repeat `ccbridge tick --wait 110` and `ccbridge plan show <plan>` until the pane is the owner. Only then write Ve one line that names the pane. Start no wave and set no check-in.
- No pane started, or not adopted in that time: the hand-over failed. Keep the plan, set your check-in and run it yourself (`ccbridge rules step supervise`). Tell Ve why: only Ve frees a pane, or answers Claude Code's folder trust prompt in it (Terminal tab). At each check-in look at `ccbridge plan show <plan>` first: the pane may have adopted it late.

## app-wake
nodes: app
step: supervise
Only for a plan you kept.
- A result is minutes away: repeat `ccbridge tick --wait 110` in the turn. Otherwise `send_later`: 10 to 15 minutes, longer work 20 to 30. Keep exactly one check-in pending.
- Its message stands alone: plan id, task ids and states, files to read, next actions in order, promises.
- After each `send_later`, confirm with `list_triggers` that it is enabled and bound to the server; if not, schedule it again.
- On wake-up call `ReadNotifications`, then `ccbridge tick --wait 110`, act, set the next check-in. Delete the pending check-in before the final report, but never a disabled one bound to this chat: deleting that deletes the chat.
