# A run ends as stalled right after the orchestrator gave it a new lead

The stop gate (`on_stop` in `beacon/gate.py`) counts stops without progress. At a stall it asks the lighthouse reviewer for new ideas, and a round that adds ideas gives the worker a fresh set of stops. When no reviewer calls are allowed (`max_lighthouse_calls=0`), the run ends as `lighthouse_exhausted` and the orchestrator takes the reviewer's place: it adds a node, reopens one or picks one, then continues the session. The gate ignores this. The very next stop still counts as a stall, and the run can end again although there is new work.

Must hold:
- If the ledger has an `add_node`, `reopen` or `pick` event by the actor `orchestrator` since the gate last looked, the stop treats it like a reviewer round that added ideas: the gate state counters `stall`, `idle` and `lighthouse_dry` are 0 after that stop.
- That stop itself does not add to the stall count: `L.gate_state()["stall"]` is exactly 0 after it, and with open work the decision is `block`.
- The worker then gets the full number of stops (`k_stall`) before the next stall.
- Each lead counts once: later stops without a new lead count as usual.
- The same events by the worker do not reset anything.
