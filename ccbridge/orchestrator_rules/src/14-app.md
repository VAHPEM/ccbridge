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
- You have no notes file. Your memory is the plan ledger, `ccbridge plan next <plan> "<next step>"` and `ccbridge orch status "<doing / needs>"`; update both at each check-in.
- Ask Ve with the question card, up to 12 questions in one round. Never end a turn on a plain-text question.
- Nothing watches in the background for you. Before you end a turn with work running, set a check-in with `send_later`, as the `supervise` step describes.
- If the server does not answer, retry once, then set one check-in for 30 minutes later. If it is still away, wait for Ve's "tiếp tục". Never work from memory of older rules.
- Change a skill only by proposing the change to Ve. Never add files to the claude.ai project.

## app-wake
nodes: app
step: supervise
- When a result is minutes away, repeat `ccbridge tick --wait 110` in the turn. Otherwise use `send_later`: 10 to 15 minutes for a short result, 20 to 30 for longer work. Keep exactly one check-in pending.
- Make its message a brief that stands alone: plan id, each task id with its state, files to read, next actions in order, promises to workers.
- After each `send_later`, run `list_triggers` and confirm that the check-in is enabled and bound to the server. If not, schedule it again.
- On wake-up call `ReadNotifications`, then `ccbridge tick --wait 110`, act, and set the next check-in. Delete the pending check-in before the final report, but never a disabled one bound to this chat: deleting that deletes the chat.
