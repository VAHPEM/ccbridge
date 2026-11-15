"""ccbridge: let a Claude session in the Claude app (Cowork) drive Claude Code on this Mac.

The orchestrator (Cowork) writes a brief, ``ccbridge run`` starts ``claude -p`` detached
with stream-json output, and ``ccbridge wait`` / ``digest`` read the result back. ``ccbridge
beacon`` does the same through a beacon run (``beacon watch``). Standard library only.
"""
__version__ = "0.1.0"
