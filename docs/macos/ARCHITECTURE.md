# Architecture: the parts only a Mac runs

Moved out of `docs/ARCHITECTURE.md`. On Linux a command's start, the board server, a runner and Stop all load none of
`ccbridge/macos/`: each import stands in the function that needs it.

| file | what |
|---|---|
| `ccbridge/macos/__init__.py` | the package: a docstring, no import |
| `ccbridge/macos/windows.py` | closing Terminal windows: auto-close at the end of a job's view (`close_job_window` → detached `close_if_idle`), `cleanup` (helper window running `scan`); every AppleScript goes through `osascript()` (the test seam) |
| `ccbridge/macos/winstart.py` | opening ccbridge's Terminal windows (job view, `cleanup` helper): `open -g -a Terminal <home>/ccbridge.terminal`, ONE settings file with the same bytes for every window (Terminal keeps an opened file as a profile named after the FILE and imports a same-named file with other bytes as "ccbridge 1", ...: so exactly one extra profile "ccbridge"), written atomically only when its bytes differ; its `CommandString` runs the fixed launcher `<home>/ccbridge-window.sh` as the window's process (`RunCommandAsShell`; `shellExitAction` 0 closes the window when it exits). Per window, `open_window` first queues a request (the script path) in the private spool `<home>/window-requests/` (0700); the launcher claims the oldest by `mv` (never twice), drops one naming no window script of this home (`jobs/<id>/view.command`, `cleanup/<stamp>.command`), a missing script or older than `MAX_WAIT` (its window never started) and tries the next, then `exec`s `/bin/sh <script>`; none left: one line, exit 0. A failed `open` removes its request; `STALE_AFTER` sweeps leftovers. Nothing typed, so a key pressed while the window starts cannot break it (a `.command` was typed `<path> ; exit;` and a stray key glued in front stopped it); `-g`: Terminal stays in the background; no Apple Event, Ve's Terminal preferences never written. Scripts print `ccbridge window: <path>` first. `job_of_history` / `helper_of_history`: a dead tab's scrollback names one script of this home and its header, or (job windows) a failed typed start. Tests `tests/macos/test_winstart.py` (`-k stray_keystroke`, `no_focus_steal`, `failed_start_closed`, `ccbridge_profile`, `shared_launcher`, `login_shell_form`) |
| `ccbridge/macos/winprofile.py` | `ccbridge doctor`'s "Terminal profile" row: `defaults export com.apple.Terminal -` (read-only, plistlib, no Apple Events) lists profiles named `ccbridge` / `ccbridge <n>`; WARN names each to delete (Terminal > Settings > Profiles, `−`) when a copy exists or `ccbridge`'s `CommandString` / `RunCommandAsShell` / `shellExitAction` differ from `winstart.settings()`; a failed or unparsable read is INFO "could not look". Doctor only, no `tick` line (a subprocess per tick for a rare, manual fix). Tests `tests/macos/test_winstart.py -k terminal_profile_drift` |
| `ccbridge/macos/keepawake.py` | `Round` (4th round of `termnotify.start_loop`, every 15 s): while a job runs or a Claude pane lives (`jobs.active_jobs`, `termidle.running_panes`; a failed look = busy) holds ONE `/usr/bin/caffeinate -i -w <board pid>`, released at the first round with nothing running; `keep_awake` false: none. Tests `tests/macos/test_keepawake.py` |
| `ccbridge/macos/sandbox.py` | the sandbox of a REQ background run: `profile` (SBPL), `sandboxed` (the `sandbox-exec` argv), `preflight`; called by `reqbg_proc.popen` / `preflight` |

`tests/macos/test_windows.py` patches many names of `windows.py` (`mock.patch.object(windows, ...)`: `osascript`,
`_spawn_detached`, `in_terminal`, ...), and its functions call each other through those module globals: a split would make
those patches miss.

## Terminal windows

- **Only ccbridge's own Terminal windows are closed**, and only when their job no longer runs: recognised
  by `/bin/sh <home>/jobs/<id>/view.command` (or its login forms `-sh ...`, `login -pf <user> /bin/sh ...`) on a live tab's tty, or, for a dead tab, by its scrollback
  holding the script's start (`ccbridge window: <home>/jobs/<id>/view.command`, or an older window's typed
  `<home>/jobs/<id>/view.command ; exit;`) and `ccbridge · <id>`, or a typed start that failed: text glued in
  front of that path, the shell's own error (`zsh:` / `-bash:` / `sh:`) naming the same word, a job id's shape
  and a job of this home (`meta.json`), so a user's tab that mistyped such a path is kept; the path must start the
  word (another home ending with this home's path is not this home's) (`winstart.py`); never by a title. Single-tab
  windows only, closed by window id (never reused) after re-checking the tty and that nothing runs. A dead
  tab releases its tty, so a tty names a window only together with "live" (it has processes). A process is
  signalled only after a fresh `ps` (`kill_targets`) shows it still runs that job's `view.command` on that
  tty; its descendants only if on the same tty. A dead `cleanup` helper tab is recognised by
  its start (`ccbridge window: ` or typed `; exit;` form) of `<home>/cleanup/<stamp>.command` plus `ccbridge cleanup · <stamp>`.
- **Window closing never needs a permission and never touches a job**: AppleScript runs only from processes
  inside Terminal (the window's own script, the `cleanup` helper window), so Terminal owns the Apple
  Events; a refusal is logged (`window.log`) or reported by `cleanup` (exit 1). The runner and `result.json`
  know nothing of windows. Off macOS it is a no-op. `cleanup` and the hidden `_window cleanup` (not `--dry-run`) are refused
  inside a worker. `cleanup` removes its helper files on every path; a missing script tells a late helper to do nothing.

## The sandbox of a REQ background run

A run's ARGV: ARGV runs under `sandbox-exec` (`macos/sandbox.py`, `profile`; the wrapper stays outside and writes
the record): the sandbox is inherited and cannot be left. It denies reading the home's gate file `.reqbg-gate`
(`reqbg_proc.confined`: EPERM there = inside a run, refused by `refuse_inside_worker`; a stat, never a write).
Writes are an ALLOW-list (Round 6: a deny-list left LaunchServices and planted startup code open, P11 / P12):
`(deny file-write*)`, then allowed only the temp dirs (`/private/tmp`, `/private/var/folders`, `$TMPDIR`), the
user's `~/Library/Caches` and `~/.cache`, `/dev/null`, `/dev/tty*`, `/dev/fd`, and of the ccbridge homes (this one
and the user's `~/.ccbridge`, as given and resolved) `scratch/` (minus `scratch/orchestrator/`; the run's out dir
is in it) and `logs/`. The user's home (by HOME and by the password database) and the ccbridge homes are denied
after the temp allow, so a home inside a temp dir stays closed: no repo, dotfile (`~/.zshrc`, `~/.gitconfig`), Python
user site, `~/.claude`, LaunchAgent or bridge code. No way out: exec of launchctl, open, osascript, osacompile,
crontab, at, batch, automator denied (path and signing identifier, so a copy too), `appleevent-send` denied, and
mach-lookup of `com.apple.coreservices.*` and `com.apple.lsd.*` (LaunchServices: a direct `LSOpenCFURLRef` fails,
measured; `launchservicesd` alone was not enough). Reads: the homes' `term/` (login secret, cookies, pane sockets:
P13, else a run logs in to the board and types into a pane) and `~/.ssh` denied; `eureka/` stays readable.
Unix sockets: `connect()` is `network-outbound`, not a read (P14: a run computed a pane host's socket under `term/`
and typed into pane 0's shell), so every unix-socket connect is denied (pane hosts, Claude Code, MCP servers,
agents, one the run makes in temp) but DNS's `/private/var/run/mDNSResponder` and `/private/var/run/syslog`
(`UNIX_OK`); TCP / UDP stay open (Ollama on localhost). Residual risks: the network is open and every other file of Ve's is readable (a run may send them out); a cache
dir a later unconfined tool loads code from; mach services other than LaunchServices. Fail closed: `start` /
`resume` / Restart all
first try the profile (`reqbg_proc.preflight`); no `sandbox-exec` or a profile error refuses, nothing runs
unconfined (the wrapper exits 127 the same way).
