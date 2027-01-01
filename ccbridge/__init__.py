"""ccbridge: let a Claude session in the Claude app (Cowork) drive Claude Code on this machine.

The orchestrator (Cowork) writes a brief, ``ccbridge run`` starts ``claude -p`` detached
with stream-json output, and ``ccbridge wait`` / ``digest`` read the result back. ``ccbridge
beacon`` does the same through a beacon run (``beacon watch``). Standard library only.
"""
import sys

__version__ = "0.3.0"
OLDEST_PYTHON = (3, 12)

if sys.version_info < OLDEST_PYTHON:        # here, as every start passes it: nothing else is loaded yet
    raise SystemExit("ccbridge needs Python %d.%d or newer, and %s is Python %d.%d."
                     % (OLDEST_PYTHON + (sys.executable or "this one",) + tuple(sys.version_info[:2])))
