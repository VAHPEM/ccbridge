# Lessons from macOS

Moved out of `docs/LESSONS.md`; same form.

## `~/.Trash` cannot be listed
- **Trap:** checking a delete by looking in `~/.Trash`.
- **Showed up:** macOS privacy controls fail the listing with "Operation not permitted" for tools without Full Disk
  Access.
- **Rule:** check the returned `trashed_to` or `~/.ccbridge/term/delete.log` (workers are denied that directory: the
  orchestrator or Ve reads it).
- Also true for `repo forget`: read the printed / returned `trashed_to` folder's `manifest.json` (`moved`, `failed`,
  `skipped`) by its direct path; listing `~/.Trash` fails.

## macOS privacy (TCC) charges the responsible process, not the program that asks
- **Trap:** reading a denied Apple Event as a missing grant for Terminal or Claude, or detaching a process to give it
  its own permissions.
- **Showed up:** labhand `vm_status` failed with `OSStatus error -1743` in board panes although Ve had allowed
  Terminal and Claude. tccd's log named the responsible process: Desktop Commander's `/usr/local/bin/node` (hardened
  runtime, no apple-events entitlement), "Policy disallows prompt", so no entry ever appears in System Settings.
  Every descendant inherits it, a detached one (ppid 1) too.
- **Rule:** what needs its own attribution is started by launchd: the board through its LaunchAgent (`boardserver`;
  `doctor` row "board started by launchd"), utmctl as a transient launchd job (labhand `docs/UTM.md`). Diagnose right
  after the failure (zsh's builtin `log` shadows `/usr/bin/log`):
  `/usr/bin/log show --last 30s --style compact --predicate 'process == "tccd"'`.

## The board's LaunchAgent class decides the speed of the server and its panes
- **Trap:** `ProcessType` `Background` in the LaunchAgent: macOS throttles the server (CPU, I/O, priority 4) and the
  panes it starts inherit that. `Standard` removes the CPU throttle but stretches short timers about 4x.
- **Showed up:** 3-4 Dec, the same build took 303 ms throttled against 59 ms (about 5x).
- **Rule:** keep `Interactive`. A running server keeps its old class after `ccbridge autostart install`: stop it, then
  `launchctl kickstart gui/<uid>/<label>` (seen 4 Dec 02:09: PRI 4 -> 31).

## Terminal windows (2026-12-10)

Task t1210-101819-ccbridge-terminal-window; code `ccbridge/macos/winstart.py` (opens), `ccbridge/macos/windows.py` (closes), tests
`tests/macos/test_winstart.py`. Ve chose: keep the `.terminal` launch with exactly one extra Terminal profile, "ccbridge".

### A `.command` file is started by typing, so a stray key broke it
- **Trap:** Terminal starts a `.command` by TYPING `<path> ; exit;` into a fresh login shell. A key pressed while the new
  window takes focus is glued in front (`k/Users/...`): zsh finds no such file, `exit` returns 127, and a profile that
  closes only on a clean exit leaves the window at "[Process completed]". **Showed up:** Ve's history had 5 such starts
  (4, 9 and 10 Dec).
- **Rule:** ccbridge never starts a window by typed text. Tests `-k stray_keystroke`.

### Every opened `.terminal` file becomes a persistent profile
- **Trap:** Terminal imports an opened settings file as a PERSISTENT profile named after the FILE (not the plist `name`
  key). The same name with different bytes is imported again as "<name> 1", "<name> 2", ... **Showed up:** measured
  live: per-job files added "ccbridge 1". Later (20:35-20:50): Terminal compares an opened file only with the profile
  that has the file's EXACT name, so a leftover test profile "ccbridge" (other CommandString) made EVERY real window
  import another identical copy ("ccbridge 2", "3", "4").
- **Rule:** every window opens the one shared `<ccbridge home>/ccbridge.terminal` with fixed bytes. Its CommandString
  runs the fixed launcher `<home>/ccbridge-window.sh`, which takes the window's script from the request spool
  `<home>/window-requests` (claimed by rename, validated, then `exec /bin/sh <script>`). Tests `-k shared_launcher`,
  `-k ccbridge_profile`.
- Any change to the settings bytes in a later version, a stale or user-edited "ccbridge" profile adds one profile per
  window on the user's Mac: change the bytes only when needed. The fix is the user deleting the listed profiles in
  Terminal > Settings > Profiles; ccbridge never edits Terminal's preferences (a `ccbridge doctor` warning about stale
  profiles is a separate task of the same plan). Trying a launch from a temporary `CCBRIDGE_HOME` also adds a profile:
  live-test with the real home.

### The window's process string is the login form, and a test mocked another
- **Trap:** a `RunCommandAsShell` window's tty shows `login -pf <user> /bin/sh <path>`, and the script as `-sh <path>`
  (login argv0); without `shellExitAction` 0 the window stays open after a clean exit. **Showed up:** unit tests that
  mocked the process string missed the real `-sh` form.
- **Rule:** take such strings from a live measurement, not from a guess. Tests `-k login_shell_form`.

### Live Terminal checks are the orchestrator's, gated by command
- **Trap:** a live check opens real Terminal windows and changes Terminal's profile list, while a whole suite snapshots
  real state, so the two must not overlap (Ve's rule). Nothing is typed by the check. **Showed up:** an orchestrator ran one during a suite on 10 Dec (that batch still merged).
- **Rule:** workers never open windows. The orchestrator gates a live check by command, not by eye: no running batch in
  `ccbridge merge status` and no whole-suite pytest.

### `open -g` keeps Terminal in the background
- Measured live: the frontmost app keeps the keyboard, so no key reaches the new window (`winstart.py` opens with
  `open -g -a Terminal`).

## Keep awake: whose `caffeinate` is it?

- **Trap:** mistaking other `caffeinate` processes for ours.
- **Showed up:** `caffeinate -t 300` processes in `ps` made it look like several keep-awake children.
- **Rule:** keep-awake is ONE `/usr/bin/caffeinate -i -w <board pid>` child of the board while work runs (verify with
  `pmset -g assertions`; `ccbridge/macos/keepawake.py`, test `test_dead_child_replaced_never_two`). The `-t 300` ones belong to
  Claude Code itself.
