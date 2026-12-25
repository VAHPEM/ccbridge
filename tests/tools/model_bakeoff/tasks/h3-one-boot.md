# One Mac boot is taken for several, and phone notices never leave the Mac

macOS shifts the boot time it reports by fractions of a second when it adjusts the clock. ccbridge then sees a new boot: it announces "Mac restarted" again, starts its pane and job recovery records afresh, and repeats orphan-plan warnings.

The merge queue also waits for panes that the crash-loop guard keeps stopped, though only `term restore --go` can start those.

Separately, on a Python without its own CA list (the python.org build), every ntfy POST fails certificate verification.

Must hold:
- `bootinfo.same_boot(a, b)`: true only if both are numbers (not bool) less than 60 s apart; exactly 60 is false; `None` or strings give false.
- Everywhere ccbridge compares boots, such readings count as one boot. `record_boot` updates the listed entry; `prev_boot` skips it.
- A repeated restore or recovery pass in one boot announces, logs and starts nothing again and leaves the `recover` record unchanged. A boot 20 minutes later is new.
- An orphan plan's signal in `orch_owner.board_items` stays identical within a boot recorded in boot.json, even if the reading crosses a whole second. It changes for a new boot.
- `termrestore.status()` still gives the current reading as `boot_ts`, and gains the key `loop`: the guard's reason, or `None` without one or after `go`.
- The variable `termrestore.bootinfo` is replaced in places by an object that has only the functions `termrestore` uses from it today. That must keep working: `termrestore` may not call anything new through it.
- `mergeq_yield.pending(cfg)` returns `(0, None)` when the status has a `loop` reason; the queue then does not wait. A missing or `None` `loop` changes nothing.
- In `ccbridge/ntfy.py`:
  - `FALLBACK_CA` is `/etc/ssl/cert.pem`. `_verify_paths` is a module-level callable, by default `ssl.get_default_verify_paths`. Both are read at call time.
  - `ca_source()` returns `"default"` if Python's `cafile` exists or its `capath` folder is non-empty, else `FALLBACK_CA` if that file exists, else `None`.
  - `ssl_context()` always verifies certificates and host names, even with no CA list. Only when the source is `FALLBACK_CA` does it call `load_verify_locations(cafile=FALLBACK_CA)`, once.
  - `_open(req, timeout=...)` calls `urllib.request.urlopen` with that context as keyword `context`.
  - `doctor_row()` returns `None` without an `ntfy_topic`, else `(level, text)`: `OK`, or `WARN` with text containing `cannot leave the Mac` when no CA list exists. It uses no network and never shows the topic. `ccbridge doctor` prints it as `phone notices`.
