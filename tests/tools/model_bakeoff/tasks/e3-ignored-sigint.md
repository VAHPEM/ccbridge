# A session started from a background beacon ends 30 seconds late

When beacon itself was started with SIGINT ignored, for example as a background job of a non-interactive shell (`nohup beacon ... &`), the sessions it starts inherit that. `CliRunner` in `beacon/watchdog.py` ends a session by sending SIGINT first, then SIGTERM, then SIGKILL, with a wait after each. In this situation the session ignores the polite SIGINT and ends only at the next step, about 30 seconds later. This shows up, for example, when a session is ended because its context passed the hard ceiling. A run that should take about 2 seconds takes about 32.

Must hold:
- A session started by `CliRunner.run()` reacts to SIGINT and SIGTERM in the default way, whatever beacon inherited from its own parent.
- With SIGINT ignored in the beacon process, a hanging session that passes the context ceiling is ended promptly (well under 20 seconds). The result still has `context_ceiling` true and the right `context_tokens`.
- This works the same, without an exception, when `CliRunner.run()` is called from a thread other than the main one.
- The order of the stop steps (SIGINT, SIGTERM, SIGKILL) and the behaviour of a beacon started normally do not change.
- Platforms without POSIX signals keep working.
