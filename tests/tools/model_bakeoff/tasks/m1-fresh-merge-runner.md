# The merge runner keeps using old code after ccbridge itself was updated

The merge queue's runner (`python -m ccbridge.mergeq_run <repo name>`) is one long-lived process per repository. When a batch it merges fast-forwards the checkout ccbridge itself runs from, the files on disk are new, but every later batch in that process still runs on the old code in memory. We saw this as "unknown key(s) in config.json" warnings from the old config code, and a following batch that started in the same second in the same stale process.

The same happens with plugin repositories that the runner loads in-process (config key `plugins`, for example `mast`), whether this runner's own batch moved them or something else changed the files between two batches (another repository's runner, an edit by hand).

Wanted: once the runner's code has changed and work is still queued, the next batch must be run by a fresh process on the new code. Queued work must never be left without a runner, and a runner whose code has not changed must stay one process.

Must hold:
- The replacement is done with `os.execv(sys.executable, [sys.executable, "-m", "ccbridge.mergeq_run", <repo name>])`, reached from `mergeq_run.main(name)`.
- At that moment the finished batch is recorded as done, the next task is still in `queue`, `running` and `runner` in the queue state are both `None`, and the runner lock is free (`mergeq.runner_free(name)` is true).
- Before it, `mergeq.log_event` writes a line to the queue's `events.log` containing `runner restarts on the new code`.
- If the exec raises an `Exception`, the runner carries on in the old process, finishes all queued work and returns 0. It logs a line containing `restart failed (<the error's text>)`. One change leads to one attempt, not one before every later batch.
- If writing the log line before the exec raises (e.g. `OSError`), there is no exec: the runner carries on, finishes the queue and returns 0, even if logging the failure raises too.
- No exec when nothing is left queued, when the batch did not move main (red suite), or when the batch's repository is neither ccbridge's checkout nor a loaded plugin's repository and no code changed.
- A batch that fast-forwards a repository configured as a plugin counts as changing the runner's code, even if ccbridge's checkout is elsewhere.
- A fresh process compares against the code as it was at its own start, so it does not restart again without a new change.
- `ccbridge/mergeq.py` offers these functions, and the runner uses them through the `mergeq` module:
  - `_own_root()`: no arguments, returns the path of the checkout ccbridge runs from.
  - `own_code(ff)`: `ff` is a batch's fast-forward record, a dict with key `repo`. Returns `True` if that repository is ccbridge's checkout (as given by `_own_root()`) or a loaded plugin's repository, comparing resolved paths (`x/../proj` equals `proj`). Returns `False`, without raising, for `None`, a dict without `repo`, or a non-dict such as a string.
  - `code_fingerprint()`: no arguments, returns a value identifying the current on-disk code of ccbridge and its loaded plugins, or `None` if it cannot be read. The runner calls it at its start and again before each batch.
  - `code_changed(start)`: `True` only if the current fingerprint differs from `start`; `False` if either is unknown (`None`). An unknown fingerprint never causes a restart.
- `mergeq_run.run_batch(run, entries)` keeps its name and signature and is still what runs each batch.
