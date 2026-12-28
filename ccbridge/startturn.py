# -*- coding: utf-8 -*-
"""The spacing of starts when more than one person works on this machine (docs/design/STORE.md 3.2, "Per person, as built"): the starts that ccbridge
makes in a row (recover, the panes after a restart, Restart all, what a pause held) keep their distance from anybody's last start, not only from
their own process's. Each caller looks at the memory that is free now right before it asks for its turn, and again after a wait.

One person, or config `store` off: `turn` is 0 at once and nothing is asked. The store decides (`store_starts`); the waiting is done here."""
from . import orch_ident, tasks


def turn(gap):
    """Seconds this start has to wait for somebody else's; 0.0: now. Without an answer 0.0: a job's start asks the store itself and says so."""
    if gap <= 0 or not tasks.on():
        return 0.0
    from . import orch_base, store_starts
    try:
        return store_starts.turn(gap) if orch_ident.several() else 0.0
    except (orch_base.OperationFailed, orch_base.OrchestratorError):
        return 0.0
