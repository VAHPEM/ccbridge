# ccbridge on a Mac

What only a Mac has, moved out of the top `README.md`. The code is in `ccbridge/macos/`, its tests in `tests/macos/`:

    python3 -m pytest -q -p no:cacheprovider tests/macos

## The Mac's own desktop, and the Terminal windows

- **This Mac's own desktop (`--allow-mac`).** `ccbridge task new ... --allow-mac` gives the task's worker
  the `labhand-mac` MCP server: it can see this Mac's screen and move the mouse, click and type on it, like
  the labhand tools do for the VMs. **The engine** is an existing one that beacon registers under the name
  `labhand-mac`: by default **Cua Driver**, `~/.local/bin/cua-driver mcp` (its MCP mode proxies to the
  `CuaDriver.app` daemon, which holds the macOS permissions). **Override:** `$LABHAND_MAC_MCP_COMMAND`, a JSON
  array of strings, the program then its args (e.g. `["/opt/engine/bin/eng", "serve", "--stdio"]`); beacon makes
  a program given as a path absolute (`~` expanded, a relative one against the directory setup runs in), keeps
  a bare name for a PATH lookup and passes the args as given; a blank value counts as unset, and a malformed
  one makes `setup-project --allow-mac` refuse. It is a separate server from `labhand`: `--allow-labhand` (the lab VMs) does **not** give
  Mac control, `--allow-mac` does not give the VMs, and a task may have neither, either or both. The flag
  is stored in `task.json` (`allow_mac`) and passed as `beacon setup-project ... --allow-mac` whenever
  ccbridge wires the project: the first start, a start from the queue (`tick`) and a `task continue` after
  a refused start (beacon wires `labhand-mac` into the project's `.mcp.json`, enables it and allows
  `mcp__labhand-mac`; `task finish` / `abandon` teardown removes it). A project that was already wired
  before the task is not wired again: if its `.mcp.json` lacks `labhand-mac`, the start says
  "WARNING: --allow-mac not applied". **Implied hold:** two workers driving one mouse and keyboard would
  collide, so an `--allow-mac` task holds `mac-desktop` automatically, merged with any `--hold` (it queues
  like any other holder). `task hold TASK --clear` (or a list without `mac-desktop`) on an `--allow-mac`
  task **keeps** `mac-desktop` and says so ("mac-desktop kept: the task was created with --allow-mac");
  the worker keeps the tools, so the lock stays. A bare `ccbridge beacon ... --allow-mac` job holds `mac-desktop` too and
  is refused (exit 2) while another live job holds it or a queued task waits for it. **A bare job's wiring
  stays:** bare jobs are never torn down, so after `ccbridge beacon --cwd D ... --allow-mac` the directory D
  keeps `labhand-mac` in its `.mcp.json` (Mac control) until `beacon teardown-project D`. A later start in a
  directory that already names `labhand-mac` without `--allow-mac` is **refused** (its worker would get Mac
  control without holding `mac-desktop`): a task ends `failed_to_start` (exit 2; `task continue` it after the
  teardown, or recreate it with `--allow-mac`), and `ccbridge beacon` (with `--no-setup`, or a setup that kept
  the server), `ccbridge run --cwd D` and `ccbridge resume` are refused with exit 2 before a worker starts. The
  error names the file and the remedy. `board` marks such a
  task `· mac`, `task show` prints `access mac: labhand-mac ...`, and `ccbridge doctor`'s `labhand-mac` line
  (OK / INFO only, never a failure) checks the same command beacon writes: the override parsed as beacon
  parses it (a malformed value is reported as such), else `~/.local/bin/cua-driver mcp`; whether the program
  exists and is an executable file, and its `<program> --version` when it answers within 5 s.
  **Ve grants the macOS permissions once:** System Settings → Privacy & Security → **Accessibility** (mouse
  and keyboard) and **Screen Recording** (screenshots) for `CuaDriver.app` (or whatever app the override's
  engine runs in); without them the tools fail and macOS may show a prompt nobody answers.
- **Terminal windows.** Each job's window follows it (`view -f`) and closes itself when the job ends,
  whatever the status (done, stopped, failed, needs the orchestrator, lost); the log stays readable with
  `ccbridge view JOB`. If you interrupt the view with Ctrl-C while the job still runs, the window waits
  for Enter instead. `window JOB` on a finished job opens a window that waits for Enter.
  `ccbridge cleanup` closes every leftover ccbridge window whose job no longer runs, including the
  ones older ccbridge versions left ("press Enter" or "[Process completed]"); `--dry-run` only lists
  them. A running job's window is left alone. Windows are recognised only by what ccbridge itself
  produced: a tty running `/bin/sh ~/.ccbridge/jobs/<id>/view.command`, or a finished tab whose
  scrollback shows Terminal starting that script and the viewer's `ccbridge · <id>` header; never by a
  title. Only single-tab windows are closed (Terminal cannot close one tab of several); anything
  uncertain stays open. The closing runs inside Terminal (the job's window itself, or a short-lived
  helper window that `cleanup` opens), so it needs no Automation permission; if macOS refuses anyway,
  the job's result is unaffected (the reason goes to `<job>/window.log`). `cleanup` exits 1, printing
  what it could not close and why, when macOS refuses, when a window it should close still runs
  something, when `ps` fails, or when its helper window cannot be opened or does not report within
  120 s (a permission prompt may be waiting); otherwise it exits 0. Before ending a leftover window's
  script it reads `ps` again and signals only a process that still runs that job's `view.command` on
  that window's tty (and its children on the same tty), so a reused pid is never hit. The helper's
  files in `~/.ccbridge/cleanup/` are removed on every path (stale ones from a crash after an hour); a
  helper that starts after `cleanup` stopped waiting does nothing, and a helper window that could not
  close itself is closed by the next `cleanup` (recognised by its script path and its
  `ccbridge cleanup · <stamp>` line). On other systems all of this is a no-op.

## Autostart (launchd)

**The run board at every login (autostart; on Linux: see Install on Linux).** Install the LaunchAgent once:

```bash
ccbridge autostart install     # writes ~/Library/LaunchAgents/com.vahpem.ccbridge.board.plist, loads it
ccbridge autostart status      # plist there? loaded? does 127.0.0.1:8765 answer?
ccbridge autostart uninstall   # unload and remove it (a running board keeps running)
```

From then on, after every boot and login, Chrome can open `http://127.0.0.1:8765/` straight away: launchd runs
`~/ccbridge/bin/ccbridge serve` once at login, which starts the board (the same `ensure_server` every ccbridge
command uses, so a board running old code is still replaced from the main checkout) and exits; launchd never
restarts or fights it (`RunAtLoad`, no `KeepAlive`). Output goes to `~/.ccbridge/autostart.log` (0600). The
agent's PATH holds the python3 and git found when you installed it; re-run `install` after moving either. An agent
installed before 4 Dec 2026 runs the board at background priority (`ps -o pri` of the server: 4), which makes it several
times slower: re-run `install` once, then restart the board server (a running one, and its panes, keep the old
priority). The
Terminal tab still needs `ccbridge term open` once per browser (its cookie then lasts 30 days, renewed while the tab is used); the rest of the
board needs nothing. `ccbridge serve` by hand does the same as the agent: start the board if it is not up.

**The board is started by launchd whenever the agent is loaded.** macOS attributes a process's Automation requests
(Apple Events: UTM, Finder) to its *responsible process*, inherited by everything it spawns. A board started from
another program's tree (Desktop Commander's `node`, a pane) passes that on to every Terminal pane, which then can
never be granted Automation (UTM `vm_status` OSStatus -1743). So with the agent installed for this checkout and
`~/.ccbridge` and loaded, every board start or replacement (`serve`, `graph`, the restart after `task finish`)
asks `launchctl kickstart -k gui/<uid>/com.vahpem.ccbridge.board` and waits for the board (a second start meanwhile
waits for that kick, never kicks again); otherwise (or when that fails, or when the port / runs folder come from
your environment rather than `config.json`, which the agent would not see) it starts the board directly and says why. `ccbridge doctor` shows `board started by launchd: yes / no`;
on "no" it gives the fix (`launchctl kickstart -k gui/<uid>/com.vahpem.ccbridge.board`: the agent's run takes the
board over; panes started before keep their old attribution until reopened).
