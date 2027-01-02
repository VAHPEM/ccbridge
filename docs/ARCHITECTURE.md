# ccbridge architecture

The per-file internals behind the short map in `docs/MAP.md`: names, seams, test names, and the full text of every
invariant and of the test notes. CLAUDE.md is what every session loads, `.claude/rules/<area>.md` what a session loads when it opens a file of that area; open this file by the section (or
`rg -n` the name) you need.

## File map (full)
The table is now one file per area in `docs/map/`: a `##` heading per module with its names, seams and tests.
Find a name with `rg -n NAME docs/map/`; the short map, one row per group of files, is `docs/MAP.md`.

**Group modules.** `cli.py` and `orchestrator.py` are facades; the code lives in group modules. A new command goes
into the `cli_*` group module of its command group (its `cmd_*` handler there, its subparser in
`cli_parser.build_parser`, in help order) and is re-exported from `cli.py`; a new orchestrator function goes into
the `orch_*` group module of its part (lifecycle `orch_tasks`, finish / abandon / backups `orch_finish`, plans and
run config `orch_plans`, plan decision markers `orch_decisions`, board / attention / tick `orch_board`, ledger review `orch_problems`; shared helpers
`orch_base`) and is re-exported from `orchestrator.py`. The CLI calls the orchestrator as `orchestrator.X`. Keep
every `ccbridge/*.py` under 450 lines: split a group module that grows past it.

## Machine page

`web/machine.js` (`window.MachinePage = {mount(el), unmount()}`) and `web/machine.css` (every rule under `.mach`). The shell loads both
plus `board_repo_dialog.js` (`makeApi`), and sets `--mach-top` to the height it puts above the page: the page fills the rest of the window.
It asks every 5 s (15 s with live numbers, below) while mounted and the tab is visible, and updates its elements in place (focus, crosshair and selection stay).

The answer: `at`, `ok`, `error` (one sentence or null), `step`, `start`, `end`, `now`, `alerts` (the limits the page draws; they repeat the
alert rules of the monitoring, which stay the ones that send a message), `series`. Bytes, percent 0-100, °C, watt; `net_in` bytes per second.
Unknown value: null; unknown series: an empty list. `now`: `ram_used`, `ram_total`, `cpu`, `cpu_temp`, `disk_used`, `disk_total`,
`disk_avail`, `backup_disk_used`, `backup_disk_total`, `nvme_temp`, `nvme_temp_max`, `backup_at`, `net_in`, `gpus` (`name`, `used`, `total`,
`load`, `power`, `power_limit`, `temp`, `programs`), `services` (`name`, `state` ok / asleep / busy / warn / down / unknown, `note`; the
model's `sleep` awake / asleep / null; else a `command` to copy), `programs`. Series: `ram`, `cpu`, `cpu_temp`, `net_in`,
`gpu<n>_mem|load|power`, n = the place in `gpus`; joined by card number, so a driver update (a label of the exporter) does not split them.

- **Bounds:** at most 301 points a series (`step_of`, multiples of 15 s; a point is the highest reading of its step, for the rates the
  average); an answer is kept 4 s per range, one begun before a sleep / wake ended is read again; 2 s for all reading, what is late is missing (`error` says so).
- **The last second** (`machine_live.py`, `web/machine_live.js`): one thread in the board reads `/proc` (processor, memory, network), hwmon and
  the lines of one lasting `nvidia-smi -l 1` once a second, begun by a request, ended 5 s after the last one; a request takes what is there.
  However the board ends, `nvidia-smi` ends with its next line (SIGPIPE: the board holds the pipe's only reading end).
  One that hangs is killed after 10 s and replaced only once it has ended (`Slot`): a driver that holds it never gathers more of them. Nothing goes to the
  disk; these requests are not in `graph-server.log`. No `/proc`: `{"live": false}`, a missing or silent source: null or no card,
  and the page shows Prometheus' number. `window.ccbLive` asks once a second while Home, Machine or the Terminal is shown and can be seen,
  and lays the reading over machine.json's document (`merge`; `card` joins the cards of both): the last 60 s of a line are live points, older
  ones Prometheus', so its answer moves nothing. A mark says "live"; 5 s without a reading: "not live since 21:12:03" (the cards alone:
  "live, graphics cards not since ...", without the time when `nvidia-smi` gave no line since the reader began), and Prometheus' newer numbers show again. With live numbers machine.json is asked every 15 s.
  Measured (32 threads, two cards), in % of one thread: the live requests alone 0.08 for the board with one page, 0.25 with five; a real page with all
  it asks 0.75 on Home, 0.62 on Machine, 0.33 on the Terminal (before: 0.62, 0.92, 0.18), `nvidia-smi` 0.3 to 0.5 beside it; a request about 1 ms, no page nothing; after `kill -9` of the board `nvidia-smi` was gone in 0.1 s. The desktop app's window (WebKitGTK, Wayland) is never
  held back: covered, not focused, on another workspace or minimised it goes on each second. On X11 a minimised one counts as hidden
  and is live again 0.3 s after it is shown. A hidden page asks nothing and asks at
  once when it is seen again. After the board was replaced the page goes on by itself, Home's failed readings at once (`returns`). Tests `tests/test_machine_live.py`.
- **Prometheus away:** `ok` false, HTTP 200, empty series; RAM, disk, cards and programs come from the machine itself.
  Switched off (`prometheus_url` ""): the same, and its Services row is `unknown`, not `down`.
- **The page sends a range or an op, never a query, an address or a path.** Metric names are those of node_exporter, dcgm-exporter,
  smartctl_exporter and the backup's `restic_last_success_timestamp_seconds`; a metric that does not exist here is an unknown value.
- **Sleep mode** exists only when vLLM was started with `--enable-sleep-mode` and `VLLM_SERVER_DEV_MODE=1`; `/is_sleeping` tells.
  Restarting services and starting a backup are not built: the page shows the command.

## Terminal tab

The run board's "Terminal" tab (README "Terminal tab"): a repo column (with "+ New", below), and per repo up to
seven panes, each a process on this machine (Linux) in its own PTY. Pane 0 is the login shell, panes 1-6 interactive Claude Code
orchestrators (split view, FY: 1 pane alone, 2 side by side, 3 the first left + two stacked right, 4 panes 2x2; the page shows panes 0..3 only). The page
talks Contract A (`/api/term/*`, below) to the board server; the server starts each pane through Contract B
(`termlaunch.pane_command`). A pane outlives the window and the board server; only `stop` (or the process
ending) ends it.

**Login.** The app's window makes a login (`deskapp.mint` -> `termauth.new_login`), keeps it in its own memory and adds it as
the header `X-CCB-Login` to every request and pane stream that the page asks it for (`deskapp_scheme`, `deskapp_panes`); a
header of that name from the page is dropped, so the page never has it. 30 days, renewed at most daily while it is used;
closing the window revokes it, `ccbridge term logout` revokes every login and closes open WebSockets. Without a live one every
Terminal request but repos answers 401 `{"error": "locked"}` and the page says "Press F5 to log in again".

**Flow.** `GET /api/term/repos` -> `POST /api/term/start {repo, pane, fresh}` ->
`termsess.start` -> `termlaunch.pane_command` (argv, cwd, complete env) -> spec.json -> a detached
`python -m ccbridge.ptyhost PANE_DIR` that spawns the child in a PTY and serves a Unix socket -> the WebSocket
`/api/term/ws?repo=&pane=` (opened by the window, not by the page: `ccbTransport.openPane`; `webterm`; the login in the
header, nothing secret in the URL) bridges binary frames (output, the replay first) and text frames
(`input`, `resize`; `exit` from the server) to that socket.

**One size per pane, many viewers (G-16 J).** A pane has one PTY size at a time, and every viewer (the app's
window, a client behind `app dial`) is told what it is. The host sends `{"type": "pty_size", cols, rows}` (ptyhost `b"s"`) when a
viewer connects, before the replay, and to every viewer after each resize, before the SIGWINCH redraw. Policy: the
viewer the user is actively using wins. A viewer sends its size when it connects, when its card resizes (while following: only
the window's width; a page scrollbar narrows only the card), when the user types into it, when it gets focus (a click),
and when the user presses **Fit here**. A card that is not shown (another one maximized, another tab) has no size and never sends one, or the
terminal's default 80x24 would resize the pane everywhere; it sends its own once it is shown. It never sends its size on a timer or in reply to a `pty_size`, so two viewers
cannot bounce the size between them. The other viewers follow (`term_conn.follow`). They resize their xterm grid
to the PTY's size once xterm has parsed the earlier output, shrink the font to the largest that shows every row and column in the card (measured, again whenever the card
resizes; 8 px at least), and
scroll the card (`data-fixed`) where it still doesn't fit. Their header shows "Fit here" to take the size explicitly.
The program's own redraw then reaches every viewer at the size it was drawn for. Tests `tests/test_pane_size_sync.py`.

**A (re)connecting viewer replays the ring at the sizes it was drawn at (G-16 K).** The ring holds output drawn at
every size the PTY had (a card, Maximize, another window). Claude Code redraws its live region relatively ("erase the N
lines drawn last"), so those bytes are right only in a grid of their own width: written at another, old frames stay
behind and new ones land on them. `ptyhost.accept` sends the ring through `termframe.replay_parts`: each part after its
size (`pty_size`, from `Sizes.window`), the last the size in force; the page's `follow` takes each before the bytes
after it. Lines the program printed at an older, narrower width stay that narrow (xterm reflows only its own soft
wraps; Claude Code wraps its text itself). A host survives the board's restart: one started before this change replays
the old way until its pane restarts. Tests `tests/test_replay_after_resize.py` (headless Chrome included).

**Scrolling: the input box stays in place.** Claude Code has two renderers. In the classic one the input box is part of
the scrollback, so it leaves the view with the first wheel notch; in the fullscreen one it is fixed at the bottom and
the conversation scrolls inside Claude Code. Which one a pane got was Claude Code's choice (26 Dec 2026, 2.1.358: 12 of
14 running panes fullscreen, 2 classic; why is not known). `termlaunch.screen_env` now gives every orchestrator and
Eureka pane, however it starts, `CLAUDE_CODE_NO_FLICKER=1` and `CLAUDE_CODE_SCROLL_SPEED` = config `pane_scroll_speed`
(default 6; xterm.js sends one event per notch); never pane 0. A value set in the board's environment wins; `ccbridge config pane_fullscreen=false` sets neither.
`CCBRIDGE_PANE_SCREEN` names what ccbridge set, so that a board started from a pane does not take it for the user's;
`termlaunch.no_screen` drops it from a job's runner, its worker and a verify (a value of the user's own stays).
- **The wheel's speed** (`termscroll`): `pane_scroll_speed` is a number above 0 up to 20 (Claude Code's own limit) and
  counts for panes started afterwards. `/scroll-speed` in a pane sets the speed now and for ever in one step: Claude
  Code saves it as `env.CLAUDE_CODE_SCROLL_SPEED` in the user's `settings.json`. While a value is there, `screen_env`
  leaves the variable out. Claude Code's documentation says that `env` in the settings overwrites the process's
  variable, so the saved value should win anyway; that was read, not tried (26 Dec 2026, 2.1.358). The save format was
  read in the source of 2.1.139, because the later program is compiled.
- In a fullscreen pane the wheel, a click, and a press with Ctrl, Alt or Meta go to Claude Code; xterm's own scrollback
  stays empty. A plain left drag is the page's selection, as Shift+drag, and Claude Code gets no press, motion or release
  of it (it copies its own selection at a release). `web/term_select.js`, called by the adapter's `create()`:
  - The press reaches xterm with the modifier that forces a selection (Shift; Option in the client's
    window on a Mac, with `macOptionClickForcesSelection` for that event). If nothing was selected, or the hand moved at most 3 px, press and
    release go to the program at the button's release, at the cell of the press. A drag away and back sends nothing. Of a
    double or triple click (a word, a line) the program gets the first click only, never the second or third.
  - Only the `copy` event writes the clipboard, with the text highlighted at the release (`held`), whatever was printed
    since. Nothing highlighted: the selection that xterm left in its hidden textarea is collapsed first, so the browser
    finds nothing. No copy at a release; OSC 52 has no handler. Linux's primary selection (middle click) follows the
    highlight, as before.
  - xterm drops a selection for each hover report; the highlight is then put back. It also drops it, and ends a drag under
    way, whenever the program sets a mouse mode, also one it already has: the page replaces `disable` of xterm's selection
    service, an internal that a test pins, so that a highlight and a drag stay (the start of a drag moves with a scroll,
    as with Shift+drag). If the program scrolls the text away, the highlight stays at
    its place on the screen and the copy is still the text of the release. It ends with a click, a key, a paste, the
    wheel, a reset, or the program's change to its other screen.
  - Limit: a drag selects what is on the screen; it does not scroll the program's conversation.
- A running pane keeps the renderer it started with. Restart the board (it holds the launcher), then stop and start the
  pane: the conversation is resumed. The rules-changed restart does the same for an idle pane, but only when its rules
  changed: the environment is not in `termrestart.fingerprint`.
- The fullscreen renderer sends only changed cells, and nothing on a SIGWINCH at an unchanged size. Once its first frame
  has left the replay ring, a page opened again would show a few cells on an empty screen. `termframe.Redraw` therefore
  sets that viewer's first size one row short and the whole size 0.25 s later, which makes it draw everything.
- Tests: `tests/test_pane_fullscreen.py`, `tests/test_term_select.py` (headless Chrome), `tests/test_pane_redraw.py`, `tests/test_termlaunch.py -k
  fullscreen`; they use `tests/fake_fullscreen.py`, which sets the modes recorded from the real program.

### `ptyhost` (one pane's PTY host)
Detached (double fork, own session, re-parented to init), reads and deletes spec.json, `spawn` = `os.forkpty`
(child: own session, the PTY as controlling terminal, size set, kill tag `proctree.TAG_VAR` in its env). One
selector loop: master output -> the 256 KiB replay ring (`RING`) + every client's queue (a client 8 MiB behind is
dropped); client frames: input (to the PTY, `IN_MAX` backlog), resize (TIOCSWINSZ + SIGWINCH to the foreground
group), stop. The end: the child reaped (`reap`) -> what it wrote last is read -> `finish` writes replay.bin and
state.json (`state` exited / stopped, `exit_code`), sends the exit frame, removes the socket. `stop` kills the
child's tree (`proctree.kill_tree`), then waits up to 5 s for it, polling `waitpid(WNOHANG)` while `drain()` reads
the master in bounded rounds, so a flooding child cannot hold the stop up
(`test_stop_flood_child_exits_promptly_with_exit_code`). SIGTERM = stop, its handler installed in `main` before the
fork and the spawn (flag `TERM`, acted on by the loop: no orphan child); SIGHUP ignored. R1 hardening
(`tests/test_term_r1_fixes.py`): the child also gets `HOST_TAG_VAR` (`CCBRIDGE_TERM_HOST_TAG`) = the host's kill
tag (the pane exemption tells it from a job's tag); state.json records `host_start` (`proc_info`: `ps lstart`) and
`repo` (real path, from spec.json); `winsize` accepts only ints (a `1e999` resize is ignored, F5); `loop` wraps
`_loop`: any unexpected error is logged, the tree killed and the end recorded (`exited`); `accept` failing with
EMFILE / ENFILE unregisters the listener for 0.5 s (no busy spin); `finish` unlinks the socket only when its inode
is the one it bound (never a newer host's socket).

### `termsess` (session manager)
(repo key, pane) -> pane dir `~/.ccbridge/term/<sha256(key, pane)[:16]>/` (0700: `s` socket 0600, state.json,
replay.bin, host.log); the socket path is checked against a 104-byte limit. No state in memory: `status`
asks the socket, else reads state.json (`running` / `stopped` / `exited` + `exit_code`; a dead host that wrote no
end reads `exited`, null). `start` holds a per-pane thread lock and the pane dir's flock: a pane that answers (or
whose host is still alive) is left alone (`fresh` ignored), else the command comes from `pane_command`, i.e.
always `termlaunch.pane_command` (`fresh` passed); a launcher that does not import is a `TermError` (500 naming
it), never a silent shell. The host gets ccbridge's checkout on PYTHONPATH and no kill tag of the server's
starter.

**Host identity and stop truth.** A host is the recorded `host_pid` whose command ends with
`-m ccbridge.ptyhost <d>` and whose start equals `host_start` (a reused pid / another pane's host is not it, F7).
`_lives` / `proctree.lives` answer True, False (positively gone) or None (`ps` failed or timed out: not gone, and
nothing to signal); `host_alive(st, d)` is that for a state `running`. `status` asks the socket, then the host
whatever state.json records: anything but False reads `running`. `stop` asks the host with one overall deadline
`STOP_WAIT` 15 s (a host that keeps sending cannot hold it), SIGTERMs one still alive, after at least `TERM_WAIT` 5 s
SIGKILLs its tree, child and tagged processes (`proctree.kill_host`, identity-checked, retried for `KILL_WAIT` 5 s),
and only then returns "stopped". A host still there or unknown, leftovers `ps` could not look for (`kill_leftovers` ->
False, a `Tagless` table too) or a socket still served is a `TermError`, and `stop` itself writes no `stopped` state.
`start` leaves alone a pane whose host is alive or unknown; after a recorded end it first waits up to `END_WAIT` 5 s
for the old host to be gone (else `TermError`). On a `running` state whose host is gone it runs `kill_leftovers`
before removing any file (F6; `ps` failed: `TermError`). A running pane answers `start` only for the repo it records (`_same_repo`, else `TermError`; `attach(key, pane,
repo_path=)` the same, F3). `term_dir` refuses every home listed in `FORBID_VAR` (`CCBRIDGE_TEST_FORBID_HOME`: the
suite lists the real `~/.ccbridge`, L1).

### `termws` (WebSocket, RFC 6455 server side)
`handshake_error` / `accept_key`; `WebSocket(rfile, wfile)`: masked client frames only, fragments reassembled,
ping / pong, close handshake, 1 MiB message cap (1009; a frame's declared length is checked against the room left
in its message before the payload is read), at most `MAX_FRAGMENTS` (1024) data frames per message (1009; F8),
protocol errors 1002; a read / write error or timeout is `Closed`. No extensions, no subprotocols.
Keepalive helpers (R1 F9, tests `tests/test_term_ws_idle.py`, `-k ws_idle`): `set_timeouts(sock, SEND_TIMEOUT)`
bounds each blocking send / read (a stalled peer cannot hold a sender and `ws.lock` forever);
`ws.start_keepalive(sock, every=PING_EVERY, idle=IDLE_TIMEOUT)` (30 s / 75 s) pings and, when no frame (not even a
pong) arrived for `idle`, closes 1001 and shuts the socket down so the reader wakes; it ends with the connection;
`ws.idle_for()`. NOT yet wired: `graphserver` (HTTP-phase `timeout`) and `webterm.bridge` (calling both after the
upgrade) belong to a follow-up task, which must make `demos/f09_no_socket_timeout.py` exit 1.

### `webterm` (Contract A endpoints)
Mounted by `graphserver` (GET / HEAD via `answer`, POST via `do_POST`). Who may connect at all is `boardsock.person`'s answer:
the socket's folder is 0700 and the kernel names the caller's account. A worker outside the box has the same account, so every
request but `repos` also needs a login, the header `X-CCB-Login` (401 `{"error": "locked"}`; `termauth`); the WebSocket too.
There is no cookie, no token and no rule for `Host` or `Origin`: they guarded against pages of other sites in a browser, and no
web page can open a Unix socket. Repo keys come only from the board's own repo list (`webruns.repo_paths`, existing directories): `repos`
lists every distinct real path of each project's runs, key = `sha256(realpath)[:12]` (opaque to the page), name = the
basename (display), so two repos named alike never share panes (R1 F3); an
unknown key is 404, pane outside 0..7 400 (7: 403 for start / stop / close / prefs); no CORS headers. Errors are JSON `{"error"}`.
Layout v2 endpoints (the login, as for start / stop): `GET /api/term/panes` lists
every pane 0..6 that has state (`termsess.listed`: a pane dir with state.json; not forgotten), and pane 1 when no Claude pane has, each Claude pane
with its remembered `model` / `effort`, while it runs `started` (`termsess.started`, via `termctx.pane_entry`; null = unrecorded) and `context_tokens` / `tokens_today` (`termctx`); `POST /api/term/close
{repo, pane}` (the repo's last Claude pane: 400, `termclose`): stop + `termsess.forget` (the pane dir removed, so it leaves the list);
`POST /api/term/prefs {repo, pane, model?, effort?}` (Claude panes only, values validated by
`termlaunch.check_choice`) stores the choice in the pane's `prefs.json`, which `termsess.start` passes to
`pane_command`; `POST /api/term/repos/new` calls `termrepos.create()` (Contract C, owned by another task) and answers
the new repo `{key, name, path}`; the import is guarded: without `termrepos` it answers 501
`{"error": "termrepos missing"}` and `repos` ignores the extra list (else `termrepos.extra_repos()` is appended,
deduplicated by real path; a failing extra list is ignored). Each `webterm.repos` entry adds
`termrepos.page_fields`: `created_ts` for a registry repo only, also one the board lists (registration, epoch s; none
for a row `rename` added that was never created from the tab), and, for any repo with a running / failed rename,
`rename` `{state, reason, ts}` (renaming | failed | partial; strings <= 1000 chars); a successful one adds only
`renamed_from` (the old path: the page follows an open repo; never shown); a broken record adds none. web/term.js lists
`created_ts` repos first. WebSocket (R1 F9): after the upgrade the socket gets
bounded timeouts (`termws.set_timeouts`, `max(SEND_TIMEOUT, 2 * PING_EVERY)`) and `ws.start_keepalive` (pings,
closes 1001 when the peer is silent); `ws.close` in `finally`. Plain HTTP requests time out via
`graphserver.Handler.timeout = 30` (the upgraded socket's timeout replaces it). Tests `tests/test_term_v2.py`
(`pane_range`, `close_pane`, `new_repo`, `pane_model`, `context_meter`), `tests/test_term_ws_idle.py` (`ws_idle_wired`),
`tests/test_term_repos_listing.py` (`repos_created_ts`; `new_repo_first_reload`: the server's answer into term.js).

### `termctx` (context meter)
`usage(repo, pane)` -> `{"context_tokens", "tokens_today"}` or None: the pane's session id from
`~/.ccbridge/term/sessions.json`, its transcript `projects/<encoded cwd>/<session id>.jsonl` under Claude Code's
config dir (glob fallback over projects); context = the last assistant `message.usage` input + cache creation + cache
read (a `model: "<synthetic>"` or all-zero usage line is skipped; an `isSidechain: true` line counts toward today
but never sets the context); tokens today = the sum over today's assistant messages, deduplicated by `message.id`. Cheap: an incremental
read cached by (size, mtime, inode), the first read capped to the file's last 4 MiB. Tests `context_meter` in
`test_term_v2.py`.

### `termlaunch` (Contract B launcher) and `cli_term`
`pane_command(repo, pane, *, fresh, model=None, effort=None)` -> `{"argv", "cwd", "env"}` (`PANES` 0..7,
`CLAUDE_PANES` 1..6; `model` one of `MODELS` (`opus`, `sonnet`, `haiku`, `fable`) -> `--model`, `effort` one of
`EFFORTS` (`low` .. `max`) -> `EFFORT_FLAG` `--effort` (checked against the CLI's help, version 2.1.332); None =
Claude Code's default; anything else `ValueError`): pane 0 `$SHELL -l`; panes 1-6 an interactive
`claude` with `--append-system-prompt build_prompt(...)`, its settings,
and a stable session per (repo, pane) in `~/.ccbridge/term/sessions.json` (`--resume` when Claude Code has the
conversation, `--session-id` for a new one, `fresh` forces new). `pane_env` drops API keys and beacon / job /
parent-session markers and adds `CCBRIDGE_TERM_PANE` (a label: no secret goes into a pane's env; the pane
exemption in `refuse_inside_worker` is by process ancestry, see the invariants). `ccbridge term prompt REPO [--pane N]` prints the generated instructions;
`term argv REPO PANE [--fresh]` the argv / cwd and env key names (never values). Details: the file map row.

### A refused call of a pane (`termrefused`)
A tool call that Claude Code refuses in a pane 1-6 or a Eureka (auto mode, a deny rule, a hook) is one item of Home's "Needs you".

**Measured** with Claude Code 2.1.358 on 31 Dec 2026, in **print mode** (`-p`, scratch repositories, every hook event logged). A deny rule and a hook
were **not measured in an interactive pane**; of auto mode one entry of a real pane's transcript was read, with the same `toolDenialKind`.

| refused by | hook events with the call's `tool_use_id` | `toolDenialKind` in the transcript |
|---|---|---|
| auto mode (a `hard_deny` rule) | PreToolUse, PermissionDenied (0.05 s after the refusal), PostToolBatch (0.08 s) | `automode-blocked` |
| a `permissions.deny` rule | PreToolUse, PostToolBatch (9.4 s: at the end of the message's batch) | `permission-rule` |
| a deny rule on an agent type (`Agent(Explore)`) | PreToolUse, PostToolUseFailure, PostToolBatch | none |
| a PreToolUse hook (JSON `deny`, or exit 2) | PreToolUse, PostToolBatch | `permission-rule` too |

- None of them fires PermissionRequest, and only the agent-type rule fires PostToolUseFailure. Otherwise that event is a call that ran and failed; it has
  no `toolDenialKind` either.
- PermissionDenied: `tool_name`, `tool_input`, `tool_use_id`, `reason`. PostToolBatch: `tool_calls`, each `tool_name`, `tool_input`, `tool_use_id` and
  `tool_response`. No field there says "refused", only the text: `Permission for this action was denied by the Claude Code auto mode classifier. Reason: ...`,
  `Permission to use Bash with command ... has been denied.`, `PreToolUse:Bash hook error: ...`.
- A deny rule on an agent type answers exactly `Agent type 'Explore' has been denied by permission rule 'Agent(Explore)' from flagSettings.`; the last
  word names the settings source. PostToolUseFailure has it as `error`, PostToolBatch as `tool_response`. The transcript does not mark it as a refusal,
  so for the tools Agent and Task the text alone decides.
- A deny rule on Bash repeats the whole command in its answer: one of about 3,000 characters stood there uncut, before ` has been denied.`. Longer
  commands (the test has one of 250,000) were not measured.
- An auto mode `soft_deny` rule refused nothing in the measurement: the command ran.

**What is built on it**
- Three hooks in the pane's `--settings`: PermissionDenied (at once), PostToolBatch (refusals by a rule or a hook), PostToolUse (a success). The shell in front
  starts Python for a batch only when it holds a refusal's words, for a success only while something is recorded: about 3 ms and 0.5 ms instead of 17.
- A command can print the words of a refusal. When the transcript has the call's result as a success, it is no refusal; when it has no result yet, it counts.
- `refused.json` in the pane's dir keeps the call and the reason masked (`masked`: named secrets, keys, tokens, logins in a URL, `mysql -pX`,
  `docker login -p X`) and cut. The masking knows shapes, not every secret; in doubt it hides more: an unquoted value goes to the next blank or quote. The text is shown (`textContent`), never run, and the row offers no "Copy command".
- One item per tool and call (the command; a file tool: the path; else the whole input); a repeat is counted. It goes when that very call succeeds in the same
  pane or with "Dismiss" (`POST /api/term/refused`). Another call of the tool does not clear it: a pane runs Bash all the time. It outlives the pane's
  restart and shows while the pane runs.
- A worker job has none of these hooks. An AskUserQuestion that the queue took (ccbridge's own refusal) gives no item.
- **Limits**: a rule's or a hook's refusal is known when its batch ends, so beside a long call in the same message it can take longer than 60 s; auto mode's
  does not wait. A pane has the hooks from its next start on. Another person's refusals show on the board only when it reads their home itself
  (`boardpeople.is_here`).
- Tests: `tests/test_pane_refused.py`, `tests/test_pane_refused_clears.py`.

### `orchestrator_rules/` (single source of the orchestrators' instructions)
Plain files, read at every launch by plain code (no model call): `src/` (every rule once, see the next section),
`repos.json` (known repos by basename: standard check, notes), `roles/templates/` (the answer templates of a reading
session). `build_prompt` = the role's pack +
`facts` (repo name / path, pane and its siblings, the standard check from `repos.json` else the repo's CLAUDE.md,
the command that shows the repo in the app, notes / reports paths) + the optional per-repo override `~/.ccbridge/term/overrides/<repo
basename>.md` (cut at `OVERRIDE_MAX` characters), appended last as "Repo notes from Ve" with lower precedence (the
rules win on any conflict; notes cannot relax stop conditions, the no-API rule or the delegation rule). It is plain
text anyone running as Ve can write (a non-`--mast` worker included), so the prompt says so and gives its path. The repo's own CLAUDE.md is loaded by Claude Code itself.
Changing a rule = editing these files; the next start of a pane uses it (a running pane keeps its prompt until it
is restarted).

### Lean starts (`leanstart`)
A session starts without what its role never uses (config `lean_starts`, default true; false: the start as before). Measured
2026-12-25 on Claude Code 2.1.358 (sonnet): a worker's first request 43,756 tokens, with the set 29,836 (32 % less); it still
edited, ran a test, called beacon's tools, and was still refused `sqlite3`, a nested session and edits of Claude Code's
settings. **Workers and reviewers** (`SETS`): settings `syncClaudeAiSkills: false`, `syncClaudeAiPlugins: false`,
`disableBundledSkills: true` (in `worker_settings`) and `--disallowedTools` with the 15 `WORKER_TOOLS` (SendMessage and Monitor
stay). `disableBundledSkills` saves only together with a denied Workflow (alone it costs 3,848), so a job that allows Workflow
does not get it. **Panes 1-6 and Eureka**: the two sync settings, `disableBundledSkills: true` and the 11 `PANE_TOOLS` in one
`--disallowedTools` (`leanstart.pane_args`; Eureka's `AskUserQuestion` first in the same option); Monitor, SendMessage, Agent,
TaskStop, web and MCP tools, `--plugin-dir` and `--chrome` stay. A real pane's first request after this change: measured by the
orchestrator (before: 50,937 tokens, `docs/token-costs.md`). **Kept**: the synced plugins for `--allow-labhand`,
`--untrusted`, a lab hold and Mast (reverse-engineering tools); a tool in a job's
`allowed_tools`; `--chrome`. The token audit's worker is unchanged. No set holds a deny rule, a hook or a mode:
`tests/test_lean_start.py` compares them per role. **beacon's setup** gets `--supervised` (beacon writes only the ledger's rules,
the rest comes from the role's pack) when the beacon that runs names it in `setup-project --help`, the task's role has a pack and
lean starts are on; else the command as before.

### Rule packs (`rulepack`, `cli_rules`)
Each role ("node": `orchestrator`, `app`, `builder`, `small`, `reviewer`, `eureka`, `reader`) reads only its own rules, and the
rules of a step arrive with that step's command.
- **Source**: `orchestrator_rules/src/NN-<topic>.md`, a list of blocks (`## <id>`, `nodes:`, `step:`, the text; grammar in
  `rulepack`'s docstring). **Pack** = a node's `step: always` blocks, texts only, in file order; **card** = its blocks of one
  step. Same files, same bytes (prompt cache). Read at every use, by plain code.
- **Faults** (unknown node or step, an id twice, no text, an unreadable file) skip that block or file and nothing else; `ccbridge
  rules check` (exit 1) and doctor's row `rules` name them, plus a pack or card over its cap (`PACK_MAX`, `CARD_MAX`), a card for
  a node that gets none, and a sentence of `SAME_MIN` characters or more in two blocks.
- **Who gets a pack**: `termlaunch.build_prompt` (`orchestrator`), `eureka_launch.build_prompt` (`eureka`; facts follow in
  both, repo notes in the first), `contract.beacon_prompt(node=)` (`task_node`: a review's `reviewer`, `small` for `task new --small`,
  else `builder`); `review_spec` holds only the facts of the review. An app chat runs `ccbridge rules show app`.
- **No pack, or a part of it lost** (`src/` absent or empty, nothing valid for the node, or a block of `REQUIRED` gone with its
  file): the session still starts, on the short `rulepack.FALLBACK` and what is left (`rulepack.rules`); a pane is told so
  (`missing`), `rules show` warns, doctor's row says FAIL. FAIL also for any
  other block gone (`BLOCKS`: every id with its nodes and step; `gaps` names it) and a skipped file or block, WARN for a size or a
  repeated sentence only. A task's beacon setup gets `--supervised` only with a whole pack (`leanstart.supervised_args`).
- **Restart**: `termrestart.sources` hashes the pane's own pack, so a change to another role's rule restarts nothing.
- **Cards**: `cli_rules.after` (from `cli.main`, after a handler that ended well) and `cli_rules.deliver` (a `watch` round, after
  its event lines) print the card of the step (`STEPS_OF`, `steps_of`), later in the same conversation only `rules: ccbridge rules
  step <step>`; a `watch` speaks of each step once. Conversation: the pane's Claude session id plus the time of its last compaction
  (a SessionStart hook, matcher `compact`, touches `compacted` in the pane dir; after one a card already printed comes as
  its pointer line, and `rules step` prints it once again, then needs `--full`), or an app
  chat's name for `APP_S`. State (config `store` on: a row of `cursors` per conversation, `<person>/rules/<key>`): `~/.ccbridge/rulecards.json` under the flock `rulecards.lock`, a conversation dropped after
  `KEEP_S`; unreadable state costs a repeated card. Nothing for a worker (`orch_ident.whoami`, by ancestry), with `--json` or
  `--dry-run`, on an error exit, or for a caller without a conversation (Ve's shell, the Overview pane, an unnamed app chat). A
  failure in here never fails the command.

### Page, vendored xterm.js, CSP
`web/term.js` + `term_*.js` (T3) render the tab. Split view (FY, no tab strip): `.tgrid` holds one `.tcard` per shown pane in
pane order (the Terminal card `.tterm` first) and its class is `tgrid n1|n2|n3|n4` (`layoutClass(count)`; CSS: n1 one
card, n2 two columns, n3 two rows with the first card spanning both on the left, n4 a 2x2 grid). Opening a repo draws
only what the server lists (nothing before the list is read), starts pane 1 only, if listed (`AUTOSTART`; a closed one is not), and shows the shell's card only while pane 0 runs (Stop removes it; a reconnect never starts
it) and a card for every pane 1..3 the server lists (`MAX_SHOWN` = 3 Claude panes; panes 4-6,
left over from the 6-pane era, are neither shown nor started, running ones are stopped (`hiddenPanes`); the server lists / stops 0..6, `MAX_CLAUDE`, and starts 0..3 only, `webterm.PAGE_MAX`). `+` (in
the `.ttitle` row) opens the menu `.tmenu` (`openMenu` / `closeMenu`, keys in `menuKey`, outside press in `menuPress`;
limits and their reasons: pure `plusLimit`): "Claude Code" takes the lowest free pane 1..3, "Terminal" pane 0,
synchronously (disabled before the pane list is read and when neither can be added), ends a maximize, starts it and
focuses it; a pane's header `x` (pane 0; a Claude pane while the repo has another one: `closable`, `paintClose`, live on add, close and poll) asks in a page-drawn
`.tconfirm` (never `window.confirm`), then `POST /api/term/close`, disposes the pane's xterm, ResizeObserver,
WebSocket and timers and the layout shrinks. Maximize is per pane (`S.max` = pane number, card `.tmax`, `.tgrid.max`
hides the others; cleared when that pane closes). A poll adds the card of a Claude pane started elsewhere and drops that of one closed
elsewhere (`syncPanes`); a reconnect never starts a closed one again. `paintGrid` runs on every layout change (add, remove, maximize,
pane list read) and schedules a refit of every terminal. Tests `SplitLayout` (`test_split_layout_*`). Each Claude card
header: model / effort `<select>`s (saved via `/api/term/prefs`, one save at a time; reverted on failure) and
"runs: <model>" (`paintStarted`, from the pane list's `started`: marked `.diff` when the menus say otherwise, "runs:
unknown" when unrecorded, hidden when the pane is not running or the server sends no `started`). The page never sends
input on its own (review R2 D01: a slash command + Enter can answer a permission dialog). A choice in a stopped pane
only shows "applies at the next start"; in a running pane that was started with something else, `onChoice` asks in
the page "Restart <pane> with <model>? The conversation continues." (`talkOf`: with `rules.moves` a new one begins) and on yes reads the state again (`readState`; asked once more when `moves` became true, as Restart and the Eureka page's do), stops and starts it (`fresh` false: the
same session is resumed). On no (or a pane mid start / stop) the `.thint` row shows `/model x` / `/effort x` with a
Copy button (`copyText`: `env.clipboard` or `navigator.clipboard`) and the choice applies at the next start; the row
hides at the next start. A newer choice, an ended pane or a start made meanwhile cancels the restart (tests
`tests/test_term_model.py`: `model_apply_now_*`, `model_shown_*`, `model_pref_persists_*`,
`model_default_on_resume_*`). `ctx 84k` (amber from 150k, red from 300k, tooltip "/compact, or New conversation with a short
handoff"; 15 s poll stopped when the tab is left) and "Copy /compact" (copies `/compact`, shows it in the hint row).
"+ New" beside the Repositories title: `POST /api/term/repos/new`, reload the list, open the new repo (pane 1
starts); an error is shown in the list. Sidebar order (`orderRepos`): repos with `created_ts` (Terminal-created) or
made by this page (`S.made`) first, newest first, then the rest in the server's order; a repo's `rename` status
(`renameLine`: [short text, class, tooltip]) shows under its name (`.trst`, `.trst.bad`: one line, the reason only
in `title`; `S.renameSeen` hides a failure once its repo was opened). Live list (P2): the panes poll's
`repos_version` (`termpoll`) re-reads the list when it changes (`reposVersion`), `onVisible` (visibilitychange /
window focus) once; the poll and the list retry stop while `document.hidden`; a 404 poll re-reads the list; an open
repo gone from the list is followed to the row whose `renamedFrom` is its path. It is matched by the path it had when
it was opened (`S.at`); a list read in the middle of a rename is read again at most `GONE_TRIES` times (`retryRepos`).
Modes (P3): the page writes exactly what the PTY host sends after the socket's reset (`ptymodes`). Waiting (round 2): the panes poll's `waiting`
(`normalizeWaiting`, `gotWaiting`) draws `.twait` on each waiting repo row (`waitText`) and pane header (`paintWait`),
and runs.json's `terminal_waiting` (the board's own poll) feeds board_model.js `tabTitle(needs, waiting, quiet)` ("[W waiting, Q quiet] (N) ccbridge").
Quiet repos: the poll's `quiet` (`normalizeQuiet`, also `gotWaiting`) draws `.tquiet` (`quietText`) on a row without a
`.twait`; runs.json's `terminal_quiet` (`termidle.quiet_count`, repos with an open question left out) feeds the title. Tests `tests/test_term_rename_note.py`,
`tests/test_term_repos_live.py`, `tests/test_term_switch_scroll.py`. Tests `new_repo_first`, `rename_status` in
`tests/test_web_terminal.py`. Delete (FY, FDEL): every repo row (`.trepow`) has a `.tdel` trash can left of the name
(always shown; beside the link, not in it); `onDelete` POSTs `/api/term/repos/delete {repo}` for the preview (`termdelete.preview`: name, path, `dirty` from `git status
--porcelain` with a 5 s timeout, `refusal`), then draws the in-page `.tconfirm.tdeldlg` (role alertdialog, never
`window.confirm`): the folder's path, "goes to the Trash", a `.twarn` line when dirty; one click on "Move to Trash"
POSTs `{repo, confirm: <name>}` (nothing to type; focus starts on Cancel); a refusal
shows in the dialog (`.tderr`) with only Close; a failed delete keeps the dialog open with the error. `afterDelete`
closes the repo if open, drops it and calls `env.onChange` (the top row's count; `delete_updates_count`), reloads the list and goes to the next repo in the shown order (else the first, else the
empty tab). Every text via textContent. `hiddenPanes`: running panes above `MAX_SHOWN` (no card) are stopped on load (`AUTO_STOP_HIDDEN`) with a one-line `.thidden` notice in the title, a Stop button when a stop failed (review R3 F8; tests `split_layout_hidden*` in `tests/test_web_terminal.py`). `dlgKey` (document keydown, capture phase) serves the open dialog, this one and the shared `ask`: Escape cancels (the delete dialog refocuses the row's trash can), Enter is left to the browser (it presses the focused button), Tab / Shift+Tab wrap inside (review R3 F7). Tests `tests/test_term_delete_dialog.py` (`delete_dialog`), `tests/test_term_delete_button.py` (`delete_button_left`). `board.js` loads it and `/web/vendor/xterm/{xterm.js, addon-fit.js,
xterm.css}` on the first visit to the tab. The vendored files are the npm builds of `@xterm/xterm` 6.0.0 and
`@xterm/addon-fit` 0.11.0, byte for byte (`VERSIONS.txt`: tarball and file sha256s; `LICENSE`: both MIT texts);
their UMD wrappers define `window.Terminal` and `window.FitAddon.FitAddon`, what `term_base.js`'s `makeAdapter` reads.
`webapi.vendor_file` serves exactly those three names. The CSP (`webapi.CSP`) is
`default-src 'none'; script-src 'self'; style-src 'self'; style-src-elem 'self' 'unsafe-inline';
style-src-attr 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none';
base-uri 'none'; form-action 'none'`. Why: xterm's DOM renderer injects `<style>` elements (theme colours, cell size) and sets
`style=""` on cells for 24-bit colours (`_addStyle`), neither of which carries a nonce. Measured in headless Chrome
(evidence in the T4 run, `tests/test_term_csp.py`): with `style-src 'self'` nothing renders; with only
`style-src-elem` relaxed the text renders but truecolor cells lose their colour (Claude Code's UI uses them); with
both relaxed it renders fully, no violation. Nonces / hashes cannot cover xterm's generated styles, so this is the
least permissive policy that works: the two inline-style kinds xterm needs, stylesheets still `'self'`, scripts
`'self'` only (no inline script, no eval), no remote host anywhere. Inline styles cannot run code, and with
`img-src` / `font-src` / `connect-src` closed to other origins a style cannot send data out.
`test_csp_xterm_relaxation_still_needed` fails when a future xterm stops needing either relaxation.

### Tests
`test_term_ptyhost.py` (host: output, replay, resize, exit code, stop, tree kill, flood), `test_term_ws.py`
(RFC 6455), `test_term_ws_idle.py` (F9 keepalive helpers), `test_term_api.py` (Contract A on a threaded server, the launcher wiring: `TestLauncher`),
`test_term_security.py` (unknown repos and panes, WebSocket refusals, no CORS, logged in), `test_term_auth.py` (login records,
401 without or with a wrong login, no other way in, logout closes open streams, constant time; its log
without requests or query strings, log file 0600), `test_no_tcp.py` (no network port), `test_termlaunch.py` / `test_termlaunch_review.py` / `test_cli_term.py`
(Contract B, the prompt, the pane exemption), `test_term_pane_exemption.py` (the exemption under a real host),
`test_desktop_app_{window,login,install}.py` (the desktop app with a fake `gi`: `deskapp_fakes.py`),
`test_deskapp_scheme.py` (its requests and streams against a real WebSocket server), `test_transport.py` (`transport.js` under node, and the pages in
headless Chrome through `chrome_shell.py`),
`test_term_r1_fixes.py` (R1 F3 / F5-F8 / N2), `test_term_real_home_guard.py` (L1: `tests/term_guard.py`, wired in
`conftest.py`: `termsess` refuses the real home, a host a test leaves running is stopped and fails the test, a new
entry in the real `~/.ccbridge/term` fails it, once), `test_term_guard_app.py` (a pane an app chat opens is not the suite's),
`test_term_guard_live.py` / `test_suite_guard_owner.py` (an entry
whose recorded maker cannot be the suite's, the user's board or Claude Code, is one line at the end instead), `test_web_terminal.py` (the page, node + fakes),
`test_term_vendor.py` (vendored files, hashes, globals, served paths), `test_term_csp.py` (policy + a headless
Chrome render, skipped without Chrome), `test_term_e2e.py` (the real board server as its own process from this
checkout, temp homes, a scratch git repo; HTTP and a WebSocket over its socket: locked without a login, then with one: repos,
start pane 0 = the real login shell, a typed command read back, resize + `stty size`, re-attach replay, stop, start again and
a second client's replay, no query string in the server log, `term logout` locks the login out; panes 1-6 are never
started), `test_term_v2.py` (layout v2 server side: pane
range, dynamic list, close, prefs, new repo with the termrepos guard, context meter).

## Repositories and their clones

A repository has an **id** that never changes and a list of **clones** (machine, real path). `repoid.key(path)` is the id: the board's key
of a repository, `tasks.repo` in the store, what `webterm.repo_key`, `termguard.repo_key` and `logs.repo_key` return. The first time
something is recorded about a folder (`repoid.meet`: a new task, `repo add` / `new`, `merge enqueue`, a rename) it is written down:

1. A folder of a row, or a linked worktree of one: that repository. A path it had before (`was`) finds it too, until another folder lies
   there; then that one is a repository of its own, with another id.
2. Else its `origin`, in one form for https, ssh and `git@host:` (`repoaddr.address`: host in small letters, no user, no `.git`): exactly
   one known repository has it, so it is a further clone of that one. An ssh path below the home of a user other than `git` keeps the user
   (`alice@host:proj` is not `bob@host:proj`); an address that may still hold a password (an `@` in its path) counts as none; an `origin`
   that is a folder counts only among clones of one machine.
3. Else a new repository; its id is the hash of its real path (sha256, 12 hex), as every id was before there was a list.

The first write puts every repository known by then into the list, each with the key it had (`_seed`): nothing is renumbered, and two old
folders with one `origin` stay two (`repo join` makes them one). Reading writes nothing. A list that cannot be read (or a store that is
down) is never written over and never counts as empty: a process that has read it before goes on with that, any other one stops with the
file's name (`RepositoryListUnreadable`). Only a missing file is an empty list.

**The machine** of a clone (`repoid_rows.machine`) is an id, not the host name, which changes: the one in `<CCBRIDGE_HOME>/machine-id`,
written before the first row goes into the store, so a home restored on another computer keeps its rows; until then it is made from
`/etc/machine-id`. In `repos.json` every row is of this home and the field is not looked at.

**When the first clone leaves** (`repo delete`, `repo forget`, a folder moved by hand) the repository keeps its name in the row (`names`, by machine), so its
settings and notes are still found; only `repo rename` of its first clone, or another repository (another `origin`) made in the folder of the deleted one, changes it.
`repo restore` puts the very folder back (`repoid.back`): id, name and mark are what they were, whatever its `origin` is by then. For that every clone
that is deleted or forgotten is noted in its row (`left`: machine, path; apart from `was`, the paths before a rename or a move; the last deletion of a path counts; after
`repo join` of a repository's last clone they go along), and the last one on a machine leaves the name, also while other machines have clones; another folder met there later brings its own name. When another
repository took the name in between, the restored one is the second (`<name>-<id>`) and its pane notes, override and reports are put back under that.
Settings and notes lie in one home, so what one machine calls it (`names`, and `second`: another repository had the name first) is never changed by another. While the folder is only missing it stays the first one for the
name and the log. The log then goes on under the next clone's path, and the row notes the moment (`handed`: machine, old, new, time; read on that machine only), which `logread` reads
like a rename: earlier lines go along, and those of another repository made later at the old path do not. What a clone wrote before `repo join` stays
under its old folder. Goals, REQs, ideas and tasks keep the path they were made with too; `repoid_now.of` reads it through the same
rows by the time they were made, so they stay with the clones that are left, their Eureka's pane opens in one of those, and another repository
made at the old path has only its own. From then on no clone on this machine can be taken out of that repository: whose a goal, a task or a log line would be after
a parting is written nowhere, so `repo leave` of one, and `repo join` of one to another repository, are refused and change nothing
(`repoid_rows.fixed`, asked under the lock in `leave_in` and `join_in`; `repoid.may_go` asks before anything is written). A `git clone --origin source`
of the folder at a new path has no remote called `origin`, so it is a repository of its own, which can be joined; with a plain `git clone` its `origin` is that folder, which another clone on the list may have too. Joining a clone into a repository that has notes is allowed.
`repo join` of a first clone to another repository is refused in the same place while other clones of this machine are on its list, also ones whose folder is missing, as `repo leave` never takes the first one. What was made in a further clone before `repo join` is found by `left` while no folder lies there.

| by | what |
|---|---|
| id | plans, tasks, short names, goals, REQs, ideas, the private mark, merge queue with lock, state and switches, suite, risk paths, repo notes and reports, heads-ups, tokens by repository, `ccbridge log`, the board's rows |
| path | one job per tree, a pane's folder and its key (`pane_id`: the first clone's is the id, so the board shows it), the checkout that is fast-forwarded |
| name | settings (`merge_queue`, `merge_suite`, `test_env`, `auto_round`, `review_risk_paths` ...): written by the first clone's name, or by the id; a name two repositories have is refused with both paths where something would be merged or run, else it counts for both |

Files called after a repository keep its name; the second repository of a name has `<name>-<id>` (`label`), the merge queue's folder too
(`queue_folder`, kept in the row, so a rename does not move it). A queue from before the list whose folder was moved by hand since (its path is no
folder and in no row) is found by its tasks, else by the name when no other repository has it (`_left_queue`). `ccbridge repo clones [REPO]` shows ids and folders, `repo join <clone>
<repo>` and `repo leave <clone>` change the list (refused while a pane of the clone is open or a task of it is queued, and when its repository has a note `handed` of this machine, see above); the clone's tasks, goals, REQs and ideas go along. `store=on`: the
rows are `repos.doc`; whoever changes the list takes one advisory lock and decides on rows read under it.

**One queue, several clones** (`mergeq_clones`): the queue works in the first clone, whose main every task is tested against. A task of
another clone is committed there and its commits are fetched; `merge enqueue` asks the same main whether it conflicts (`mergetry.conflict`). After the fast-forward the other clones' main follows; a clone with
changed files, commits of its own or an ignored file in the way stays, and `events.log` says so. Before two clones of **two accounts** can share one main (STORE.md 5.1): a bare
repository per id under the core's account that both may write to, since neither may read or fast-forward the other's home; the queue's
state and lock in the store or with the core, not in one person's home; a finish that commits under the task owner's account; and each
person's runner bringing their own clone along.

## Arbiter

Several orchestrators share the job slots (`max_parallel`), the holds and each repo's merge queue; ccbridge
arbitrates by a priority Ve sets per plan (`plan priority PLAN high|normal|low --ve-words "..."`, refused without
Ve's words; plan task.json `priority`, `priority_ve_words`, `priority_set`, a decisions.md entry, a Log line). A task
takes its plan's priority when it is scheduled (`resources.task_priority`; no plan: normal; a review task: its
implementer's). One pure function orders every waiter, `resources.arbiter_order(waiting, now, cfg)`: effective level
= priority + one level per `arbiter_aging_min` (30) minutes waited, capped at high (age factor, as Slurm's multifactor
priority: even a low task is high after 60 min, no starvation); then FIFO inside a level (the default
`arbiter=priority`, "B30"; as the Kubernetes scheduler within one priority class). Opt-in `arbiter=priority_rr`
("C30", the former default): equal levels round-robin across owners (task.json `owner`, missing: one shared owner
`?`; the owner whose job started least recently first, each pick counting as a start: fair share), then FIFO.
Evidence: Eureka REQ-38 (`~/.ccbridge/eureka/reqs/REQ-38/result.md`): under load C30's round-robin costs the high
items' p95 (+30 % at x8), B30 is never worse than FIFO. Users: `tick` / `watch` start queued tasks in that order (each start still checked
under the start lock: one job per working tree, holds, Mast); `blockers` (a hold goes to the first waiter in that
order); the merge runner's `take` (aging from `enqueued_ts`; a lost batch keeps the front). No preemption (as a
Kubernetes PriorityClass with `preemptionPolicy: Never`): nothing running, job or batch, is ever stopped. `board`
(queued rows, `prio high|low`) and `resources` explain a wait: `waiting for ollama: behind t... (high); normal ->
high in 12 min`. Kill switch: `arbiter=fifo` is the former FIFO exactly. A later policy change (preemption, another
interval) is a change of `arbiter_order` alone. The web board's queued reason (`webruns`) keeps the FIFO wording.

**The lab machines** (`resources.LAB_MACHINES`: `kali`, `windows-desktop`, `ubuntu-desktop`) share one network, so free lab
mode (ccbridge-mast) needs all three holds. `asked` (`task new`, `task hold`) adds the missing one to the old request
`kali,windows-desktop` and says so; a task that already runs or waits keeps the holds it has. `reach`, used on both sides of
`blockers`: a task with that pair shuts out every lab machine and `utm` (the power of them all; it also covers the
repo-test host `windows`), so a job from before the third machine keeps `ubuntu-desktop` from others until it ends. One
machine beside a `utm` task stays possible: that is strict mode. A task or a bare `ccbridge beacon` job with
`--allow-labhand` and no lab hold may use any machine: `claims` counts it as `lab tools`, which only a task with the free
pair (`whole lab`) waits for, and it waits for that one; beside strict tasks and others like it it runs. A task that is ahead in
the queue never waits for one behind it, so no two wait for each other. With the store on the same `reach` gives the rows; `lab tools`
and `whole lab` are one shared resource there (`resources.needs`). Tests `tests/test_lab_third_machine.py`, with rows `tests/test_store_holds_lab.py`.

## Merge queue

One full suite per batch instead of one per orchestrator (goal G-11). `merge enqueue <task>` (the owner, after its
own verify) checks what `task finish` would refuse (`orch_finish.finish_checks`, no side effect) and starts the
repo's runner. The runner (`mergeq_run`, a plain detached process, never a Claude job) takes up to `merge_batch` (3)
queued tasks in the arbiter's order (section "Arbiter") and runs finish's own first half on each (`finish_prepare`: every refusal check, teardown, the
finish commit on its branch; a refusal or an error: that task `refused`, main untouched, the task still in review and
finishable). It then merges those commits onto the current main in ONE temp worktree (`mergeq/<repo>/wt`) exactly as
finish merges (`mergeq_patch.build`) and runs the repo's suite (`merge_suite`, ccbridge's: `tests/run_suite.sh --`: core
tests, then each plugin repo's tests against the tree) once, serially, on that merge result; output in `runs/`. So the tested tree IS the finish
commits' merge (review round 2, F1: no second set of file rules).

- **Files or rows** (`mergeq_store`, `store_merge`; config `store`): `state.json`, `events.log` and `suite.json`, or `merge_queue`, `merge_batches`,
  events and a head in `kv`; the same state document either way, changed only through `mergeq.update`. `runner.lock`, `runner.pid`, `runner.log`, `runs/`
  and `wt/` are files in both. With rows a task's words "queued" and its entry are one transaction; the runner waits for a server that is away and drops
  nothing; what is about to be merged is in the batch's row before main moves (`about`), so a runner that died right after is finished from git, not
  re-tested; a runner that was replaced writes nothing more (`docs/design/STORE.md` 5, step 6b).
- **Short list first** (`mergeq_patch.short_then_suite`): before every whole suite run (a bisection's too) the guard
  tests of config `merge_shortlist` that the merged tree has run alone, through the same suite command
  (`runs/<batch>-<n>-short.out`). The default is `mergeq_guards.GUARDS`: fast tests that look at the whole repository or
  at a list of it (tables of files, line caps, size limits of documents, rule texts that tests quote), as files,
  `file::test` ids or a plugin checkout's (`ccbridge-tokaudit/tests/...`). `[]` = off; a file, test or plugin that is
  not there is skipped. Red: no whole suite, the batch goes on as after a red suite (flake check, message, events). Red
  without a failing test's name (a file without tests): the whole suite decides. The worktree is reset to the merge
  result in between, so the suite still tests exactly the tree that lands.
- **The same check before the queue** (`tests/premerge.py`, a worker's last step): the working state as finish would
  commit it (`mergetry.commit_of`) is merged into the base branch with `git merge-tree`, the result laid out in a
  temporary folder, and the same list (`mergeq_patch.shortlist`) runs there in parallel; without a list in the config
  file it is the merge result's own `GUARDS`, so a guard that main got meanwhile runs too. Paths that finish leaves out
  stand as in HEAD, staged or not. Nothing in the caller's tree, index, branches or object store changes. Exit 1: a
  conflict, a conflict marker line that main's file does not have, or a red guard, named; 2: no verdict, never green.
  Named red guards run once more, one at a time: all passing is green (and says so), a second red is the verdict.
- **A conflict is said at `merge enqueue`** (`orch_merge.refuse_conflict`, `mergetry.conflict`): what finish would
  commit is tried against the branch's tip before anything is touched. A sure conflict refuses the command and names the
  files and the next step; nothing is torn down, committed or queued. Not sure means queued, as without the try: git
  cannot run it, a Mast task, a conflict in a file whose wiring only beacon's teardown removes, or in a file that a task
  queued before it changes too. The batch's own conflict handling below stays.

- **Checks run again** (`verify_all`, `merge_checks.run_all`; `ccbridge verify-all <task> [--show]`). Before a merge the check of every
  done problem runs once more as beacon ran it (folder, environment, candidate, time limit, box), also after a red one. The task's
  `verify-all.json` holds one result each, for exactly the tree finish would commit and exactly those commands and candidates. Red,
  missing, older than the last change, or a tree the checks changed: `merge_rule` refuses the rule's entry and `merge enqueue` one by hand.
  Only by hand, a problem the orchestrator accepted itself may be red, unless the same check passed before (row `passed`):
  a later edit broke it, and only an acceptance after it was first seen red (row `broke`) covers that. A task without any check command needs no record. Not covered:
  `task finish` (queue off, `--no-queue`) and an entry by hand once it is queued. The output's `read these` list (`to_read`) is what the
  orchestrator opens itself: failed checks with their files and what changed since the last pass, findings not reproduced or not settled (`merge_rule.unsettled`, low ones too), steps without a
  check nobody judged, risk paths, work no review saw; what cannot be told means the whole diff. Tests `test_verify_all*.py`.
- **Merge by rule** (`merge_rule`; its caller: "Into the queue by rule" in "Automatic round"). `why_not` gives
  None or the reason a task waits for its orchestrator; an error or something unreadable is a reason. All must hold: the last job
  ended by itself, every problem done, nothing open, not waiting for Ve; no check accepted by hand or allowed to pass before the work
  (task.json `allow_passing`, a list; absent: it waits); an independent review is closed and saw the own patch as it is now
  (`merge_own.unseen`: file by file, lines in order; main merged in is not the task's, a side branch is), at most 3 rounds (or `review_rounds_max` of its WORKFLOW.md); no
  finding above low without a problem or a skip, over all rounds; no file on a risk path (`review_risk_paths` and `MERGE_RISK`,
  `*.md` and `.claude/` too) in what finish would commit against the own base; a queue, a suite and a risk list; no `hold_merge`,
  untrusted, lab, token-audit, short-path or REQ task; no Pause, Stop all or usage block, no command by hand since; a problem
  without a check settled by the orchestrator (an acceptance a later `reopen` took back does not count) or by the last review
  (`step_verdicts`). A review of a fix round counts only when its patch showed all of it: own lines that changed only their order
  or place after main was merged in are not in an interdiff (`merge_own.hidden`; in a file the interdiff names for another change,
  every line that differs from git's own merge of the reviewed file with main must be in it). Where main changed the file too and
  that merge has a conflict, or the file is binary, nothing proves the place: the file counts as not reviewed (`unseen` too). The findings of an abandoned review are read in
  its own folder. decisions.md is what the rule reads of commands by hand: `log_decision` indents a body line that looks like a
  heading, and an accept or reopen whose ledger call broke off is logged as `(not known)`: it counts against the merge, never for it.
  The entry carries `rule` = {tree, patch, review, since} from `merge_checks.run_again`. The runner asks again in `_prepare` before
  anything is torn down and in `_merge` right before the fast-forward, with the config read anew: a reason takes the task out as
  `refused` with its work untouched, the others go on. From that look to the end of `_merge` the runner holds the step locks of
  the rule's entries (`merge_gate.locking`): a command by hand waits, and one waiting when main is about to move takes its task
  out, and a Pause, Stop all or usage limit that began, or `next_step` set back from `all`, after the last look takes out every rule's entry (`last_call`). An entry without `rule` is never asked. `merge enqueue` by hand on a rule's
  entry makes it one by hand, also while its batch runs; `merge dequeue` by hand sets `hold_merge`. Tests `test_merge_rule*.py`.
- **Pass** (`_merge`, the gate): main must still be the tested base, every task must still pass `merge_refusal`, its
  branch tip and `git status` must be as prepared, and the tested commit's tree must be the tree the suite ran on;
  only then main moves, once, by `git merge --ff-only <tested commit>` in the checkout, and `finish_close` ends each
  task (worktree and branch removed, done); the board restarts once per batch. Any check
  failing leaves main as it was: a refused task leaves with its reason, the rest are re-tested (`RETESTS` rounds,
  then `failed`). Main never holds part of a batch (F2).
- **Conflict**: a task whose commit does not merge leaves the batch with state `conflict` (its worker merges main; the owner
  re-enqueues); the rest go on.
- **Fail**: the failing tests re-run alone first. Passing alone, they re-run together with the test files the batch's
  tasks changed (`tests/...` in base..batch head) in ONE session, in path order (the suite's collection order), in the
  batch's worktree, bounded by `merge_timeout` (`runs/<batch>-<n>-together.out`); only ids whose file is in the
  worktree are repeated (an absolute id outside it, a plugin's, is left out, and none left is a flake, no run).
  One of the failing ids failing
  again: **order-dependent**, not a flake: no flake count, no batch re-run, the red path below; the result detail
  (the note first, so `DETAIL_MAX` keeps it) and `events.log` name those ids, the files run with them and "pass
  alone". They pass together (other tests failing there decide nothing), or no test file changed: a flake
  (`events.log`, `flakes` + 1, the batch re-run once, which still gates the merge).
  One task: `failed` with the failing ids. Several: `mergeq_patch.culprits` re-runs only the failed tests (at most
  `CULPRIT_IDS`, every file first) on main + each single task (`runs/<batch>-<n>-culprit.out`); a test a tree does not
  have cannot fail there. The tasks they fail with are `failed`, the rest goes to the queue's front and is a batch of
  its own, whole suite included. Nobody named: bisection. That is: no failing ids, order-dependent, all pass alone, a
  task that does not merge alone, a red run without one of those ids, or main alone (asked once
  anybody was found) not green on them: a red task may then be innocent, another may repair main.
  Bisection (`_isolate`): the left half is tested on top of what passed; a passing half joins the passing set, a failing one is split again; the culprits fail, tasks never tested
  alone go back to the queue's front, and what merges is exactly the last passing run.
- **Taken back**: `merge dequeue <task> [--why W]` (`orch_merge.dequeue`) removes a queued entry; only the task's owner
  (`orch_owner.effective_owner`; Ve's shell too, as for other write ops) and only while no batch holds it: checked and
  removed in one step under the state's flock, the one `take` begins a batch under. Refused: nothing written. Logged in
  `events.log`, the task's notes and its decisions.md.
- **Events**: `merge_done` / `merge_failed` (also a finish refused at merge time) / `merge_conflict` items in `tick`,
  `board` and `watch` (the task's own id, so `watch --task` reaches its owner) for `EVENT_HOURS`, only the task's newest
  result (a failed-then-merged task shows `merge_done` only; a new watch replays no superseded line); `merge status`
  shows each queue, the running batch (tasks, base, since, output) and the last results. A task with a result
  has left its batch: its owner may `merge enqueue` it again at once (`mergeq.in_batch`; review round 3).
- **Lost runner**: a live runner holds `runner.lock`; `tick` / `watch` / `enqueue` start one for a queue with work
  when the lock is free, and a recorded running batch (its runner killed, a restart of the machine) goes back to the front and
  re-runs from the start. A second runner finds the lock held and exits.
- **Pane restore first** (`mergeq_yield`, W5-T8): before a batch STARTS (a re-run lost batch too) the runner waits
  while this boot's pane restore has panes pending and not held, 30 s re-checks, at most
  `mergeq_restore_wait_max_min` (20) per boot, then starts anyway (logged); a running batch is never paused, an
  unreadable status never waits.
- **A merge suite's box ends whole** (`Box.pids`, set by `box.suite` alone; the other boxes share the machine's pids; a REQ run's strict
  box has a namespace too). A suite's tests start board servers, PostgreSQL and helpers in sessions of their own. No signal to the suite's
  process group reaches those, and one that lives keeps the box's private /tmp (up to 4 GB of memory) where nobody sees it. With
  `--unshare-pid` the kernel ends every process as soon as the namespace's first one ends (that is bwrap's inner process), and the /tmp goes
  with the last of them: after a normal end, the timeout, Stop all, and by `--die-with-parent` when the queue's runner is killed.
  - *Two numbers for one process.* The seal's line holds the pid inside (a small one). `box.pid(p)`, `Popen.pid`, the suite record and the
    store's `suite_pid` are the machine's: the kernel translates the seal's pid for the reader (`SO_PASSCRED` on the socket pair). The broker of
    `ccbridge test` gets the machine's number of its caller in the same way (`SO_PEERCRED`), so its walk up to the queue's runner works.
  - *A session of its own.* The first program of such a namespace would see session and process group 0, because their leaders are outside.
    So the seal always calls `setsid` there.
  - *The end is waited for.* bwrap's outer process ends before the kernel has cleared the namespace. The seal also sends a pidfd of the
    namespace's pid 1, which ends last; `box.ended(p)` waits for it (30 s, then one line in the suite's log), so nothing of the
    suite writes into the worktree when the queue uses it again.
  - *Containers:* a boxed suite can start none, so none outlives it: no Docker, libvirt or systemd socket is in the box (`tests/test_box_wall.py`).
    What it runs with `ccbridge test` belongs to the broker outside, which ends it with the suite or with the runner.
  - *Are tests as reliable in it?* Measured before it was built in: see `docs/LESSONS.md`, "A pid namespace makes `ps` fast".
  - Tests: `tests/test_box_suite_end.py`.
- **Outside the box, after the merge** (`mergeq_outside`; config `merge_outside`: {repo: command}, default none, ccbridge's:
  `tests/run_suite.sh --outside`): a suite in the box skips what needs the user's systemd, Docker or programs of the user's home. Those test
  files are in the merged tree's `tests/OUTSIDE_BOX` (file, then path patterns of what it covers). After a batch whose suite ran in the box
  was merged and closed, a detached process of its own runs them on a worktree of the merged commit, outside the box: the files whose
  patterns the batch touched, those that are red or could not be run, and all of them once a day. **Never a tree that is not merged**: the
  commit is looked for on the branch right before; main is what the live bridge runs anyway, so nothing new is trusted. The next batch does
  not wait. Limit: 30 min or `merge_timeout`, the smaller. Failing ids run once more; still red: an event to the owners of the batch's tasks,
  and `merge status` says "main is red outside the box: <tests>" until they pass or
  leave the list (each merge notes the list as `listed`; what is not on it is dropped from what is red, owed or still to run, also when a run
  ends after that merge; so does switching this off); an id that names its file in another way is put down to the listed file it fits, or to all
  files of the run; nothing is reverted. Stop all kills it with all it started, a
  pause ends it; it runs again afterwards (`want` in the state's part `outside`; a tick starts it).
- **First on the CPU** (`suite_scope`; config `suite_weight`: 0 = off, the default, or 1 to 10000, read at each run; Linux): every test run of
  the queue (short list, whole suite, re-run, culprit search, the part outside the box) is `ccb-suite-<pid>-<random>.scope` directly in
  `ccb.slice` with that `CPUWeight`.
  - *Why there:* a weight counts only between neighbours. There the run stands beside `ccb-jobs.slice` (100), and has left the group of whoever
    started the runner (the board's service in `app.slice`, with the panes and their checks). `ccb.slice`, `app.slice` and `session.slice` keep
    their 100: the desktop loses nothing. A priority, no quota.
  - *Start:* `systemd-run --user --scope` becomes a few lines of Python, and those become bwrap or the suite: one pid, parent and session, so
    `suite.json` and `kill_suite` stay as they are. In between it says on a socket of its own that the scope stands; the starter writes down name,
    path and inode (`suite-scope.json` beside the worktree) and only then sends the program. No word in 10 s, a refusal, another group than
    the one named, a record that cannot be written: it is ended, the program starts once the plain way, and the run's output says why in one line.
    No exit code is read as a refusal, and `box.popen` (`start=`) never sees one. Without `start` `box.popen` is as it was.
  - *End:* a scope does not end with its starter. The run's end (also a time-out), `kill_suite`, Stop all and `pause` (also when the process of
    the run is dead: `still` finds what it left), the next runner, the next run in that worktree and the clean-up of a dead `whose_red` end the scope that is written down (`cgroup.kill`, looked at by its inode, so never a later one of the same path), also when
    the weight is 0 by then. A restart of the board ends nothing.
  - Tests: `tests/test_suite_weight.py` (stand-in: `tests/scope_stand_in.py`), a real scope: `tests/test_suite_weight_unit.py` (outside the box).
    What it brings: `tests/tools/suite_weight_bench.py` (by hand, from main).
- **The board and the panes first on the CPU** (`pane_scope`; config `front_weight`, default 1000, 0 = off; Linux with the user's systemd). A priority, no quota:

      user@.service   app.slice 100    ccbridge-board.service front_weight   board, terminal server, pane hosts (and panes from before)
                                       desktop programs 100
                      session.slice 100
                      ccb.slice 100    ccb-panes.slice front_weight          ccb-pane-<pid>-<random>.scope 100 each: a pane's program, all it starts
                                       ccb-suite-*.scope suite_weight, ccb-jobs.slice 100

  - *Start:* the pane's host has forked the program and holds it back; systemd (`busctl`, `StartTransientUnit` with its pid) moves that process. No
    answer in 5 s, a refusal: the same process goes on in the board's group, never a second start; `host.log` says why.
  - *End:* as before, by `proctree`. `KillMode=process`: the scope's stop (a shutdown) kills nothing, so no host writes down an end that the restore after a boot
    would take for the program's own. `OOMPolicy`, `ManagedOOMPreference` as the board's; systemd-oomd now takes one pane, not the board with all of them.
  - *Weights* are in the unit files that `autostart install` writes; `doctor` names older ones; without the slice's file a new pane stays in the board's group. A pane that runs is not moved.
    Not done: a pane's program before its own children (nobody could move them but a poll of the host; niceness is inherited and never comes back, also by a board started there). Known: a
    pane's test suite in a scope beside its program's cuts 100 ms of work there from 335 to 163 ms (load 150 to 180); it needs whoever starts the suite to put it there.
- **Skips because of the box** carry one mark (`tests/box_hides.py`); a file that has one and is not on the list fails in the box, also
  one that skips as a whole while it is collected (counted as one). The suite prints "skipped because of the box: N", in a box also for 0;
  `merge status` shows it with the numbers of the last batches, and none when the last suite did not say it.

## WORKFLOW.md (a repository's own settings)

`workflow_file` reads the front matter of the `WORKFLOW.md` at a repository's top. README "WORKFLOW.md" has the keys; the invariants:
- **Only the commit at HEAD of the first clone counts** (`git cat-file`, kept per commit): a worker's edit, in its worktree or in the checkout,
  cannot loosen the review of that same work. The file is in `MERGE_RISK` and in `approval_paths.GUARDS`, and `review_need.measure` counts it as
  a risk path although it is `*.md`.
- **Order**: a `false` in the configuration (`merge_queue`, `auto_round`), the file's key, the configuration, the key's default.
- **Refused whole**: an unknown key, a wrong value, anything the reader does not know for certain. Then the configuration counts, and
  `board_items` has one line per repository. Nothing in the module raises.
- **Never outside the box**: `suite` is empty while the box is off, and the command is a `Boxed` string, which `mergeq_patch._suite` refuses to start
  when the box was switched off after the command was chosen.
- **Untrusted and lab work** is decided before the file is asked (`model_table.restricted` in `pick`); Mast and billing never ask it.
- **Rounds**: `rounds_over` counts as `merge_rule` does (trees of closed reviews). Past the limit `next_step._ask` puts one question per number of
  rounds through `Task.ask_ve`; its mark `needs_ve` holds every rule until it is settled. `rounds_ask` makes it: Vietnamese
  (`askq_text.rounds_question`), three options (one more review, merge as it is, stop the task), the recommended one first: one more review when
  the last round left a high or medium finding (`review_need.late_round`), the change is on a risk path (`merge_rule.risky`) or either cannot be
  read, else the merge. The entry keeps `rounds`: while it waits, a repeated step writes no second one, whatever it would recommend. Nothing acts
  on the answer by itself.
- **An answer that is kept** holds `stamp(repo)` among its inputs (`next_merge._inputs`, `review_need`, `model_table`).
- **A core with an account of its own** has bare copies and reads no such file: `factory_move._by_file` writes the queue and suite into its
  settings at the move, `factory repo DIR` sends the suite.

## Review loop (`review new` / `review apply` / `review skip`)
The orchestrator's independent review of a task in two commands. Owner orchestrator only: both call
`refuse_inside_worker()`, and Eureka's role table has no `review` row (its pane is refused).
- `ccbridge review new IMPL [--focus TEXT | --focus-file F] [--tests "tests/a.py tests/b.py"] [--model M]`: refused
  for a finished / abandoned implementer or a plan. Creates and starts a task through `create_task` (one path: its
  checks, queue, start): title `Review IMPL`, `worktree_mode="yes"` (its own worktree), `no_ab=True`, `plan` = IMPL's
  plan, the default worker model unless `--model`, task.json `review_of` = IMPL; logged in IMPL's decisions.md. The
  generated spec: fresh context; IMPL's diff commands (`git -C <workdir> diff` + untracked files, the diff since
  `base_commit`, `base_branch...branch`); its worktree read-only, copied with `rsync -a --exclude .claude --exclude
  <MCP config> --exclude .git` (`orch_review.RSYNC`) to `review/tree/`; the focus; the related tests; the findings
  contract. The checklist: P1 `review/SUMMARY.md`, P2 every `F<n>.md` has an executable `F<n>_demo.sh`, P3
  `python3 ~/.ccbridge/review_check/review_check-<sha256[:16]>.py review` (`stable_checker`: a content-named copy
  written once, so the verify keeps working after the checkout that ran `review new`, e.g. a task worktree, goes).
- Findings contract: `review/SUMMARY.md`; `review/findings.json` = `[{"id": "F1", "severity": "high|medium|low",
  "title", "where": "file:line", "demo": "F1_demo.sh", "tests": [...]}]` (`[]` when none); `review/F<n>.md`;
  `review/F<n>_demo.sh` (hermetic, the tree as `$1`, `DEFECT` + exit 0 while the defect exists, `FIXED` + exit 1 once
  fixed). `review_check.check` is the one rule set (ids F<n> unique, every field, the demo named `<id>_demo.sh`,
  present and executable, `F<n>.md` present, every `F<n>.md` listed, tests plain ids).
- `ccbridge review apply IMPL --review REV [--skip F<n> --why "..."]...`: refused, nothing changed, for a finished /
  abandoned IMPL, a REV that is not a review (no `review_of`) or reviews another task or is still running, a `--skip` without its `--why` or naming no finding,
  a folder that breaks the contract (every error listed). Under IMPL's `review.lock`: `review/` (without `tree/`) is
  copied once to `~/.ccbridge/tasks/IMPL/reviews/REV/` (the copy every verify uses; a later apply reads that copy);
  each finding not yet in task.json `reviews.REV.findings` runs its demo copy with a throw-away rsync copy of IMPL's workdir as `$1` (`on_copy`: the
  copy and the demo's `TMPDIR` lie in a folder of this run below `~/.ccbridge/demo/`, removed at every end, `demo_room`; every
  tracked file is there, the worker's wiring and an untracked `target/` are not; a demo may write into `$1`, never into IMPL's tree;
  before the first byte it refuses, exit 2, a tree that holds that folder, and one that is neither a work tree's top nor the candidate) (`ledgerio.run_check` with
  `env=child_env()`, so ccbridge's own checkout is off `PYTHONPATH`, `DEMO_TIMEOUT` 600 s, its process group killed):
  `DEFECT` + exit 0 -> `add_problem` (title `F<n> (<severity>):
  <title>`, rationale from `F<n>.md`, verify `<demo copy> <rsync copy of "${BEACON_CANDIDATE:-$PWD}"> | grep -q '^FIXED'` then
  `-m pytest` of its named tests in the candidate, by its `.venv/bin/python`, else `venv/bin/python`, if that one can
  run pytest, else `python3` (chosen when the check runs); `add_problem`'s pre-run must see it fail now; logged in
  decisions.md); a `FIXED` line, no `DEFECT` line and an exit of its own below 126 -> listed as not reproduced, no problem;
  anything else (no copy, time-out, crash, neither word, both) -> `undecided (reason)`: the next apply runs that demo again, or
  `--skip` settles it, no merge by rule, the watch wakes the orchestrator; a skipped one is recorded with its why. Each handled
  finding is recorded at once (a crash leaves the applied ones applied; an `add_problem` failure is reported and
  retried by the next apply; a problem already in the ledger under the finding's title, e.g. partly added when the
  helper died, is adopted, its missing verify set by `set_verify`, and only then recorded), so a second apply adds nothing. New findings -> `## Round N` (N = the highest round in
  IMPL's `spec.md` + 1, at least 2) appended there and a `review apply` entry in decisions.md; zero findings or all
  already applied: no round. Problems added -> `continue_task` with a note naming the round (IMPL running: its
  worker sees them in its ledger); REV not final -> `finish_task(commit=False)`. A failed continue / finish is
  reported with its next step (exit 1) and undoes nothing. Prints one line per finding and the next step.
- Threshold (`review_need`, Ve's policy 2026-12-09): a task NEEDS a review when its change (`tree_of` of the workdir
  vs `base_commit`: a temp copy of the index, staged as `git add -A` would, minus the wiring (`review_need.WIRING`) and
  `finish_exclude`, `write-tree`; the real index is never touched) has >= `review_min_lines` (100) added + deleted
  lines of `git diff --numstat --no-renames`, `*.md` not counted, or touches a `review_risk_paths` glob of its repo
  (`mergeq.name_of`; `**/` any folders, `*` never crosses `/`; a repo set in config.json replaces only its own
  defaults). Never: docs-only, plans, `review_of`, `--req`, `token_audit` tasks. Warning, never blocking: a settled
  task (all problems done / abandoned, nothing open) that needs one with no `review_of` task and no skip gets one
  attention part and signal `review:need::<tree>` in `board_items` (its watch line via the item's `lines`, once per
  watch); `task finish` (with a commit) and `merge enqueue` print `WARNING (not blocking): ...` and go on. After a
  review, the change counts from the latest of its pre-review snapshot's `pre/TREE` (written by `review_snap.take`;
  missing or pruned: rebuilt from `diff.patch` + `untracked/`) and a skip's tree: `fix round needs review -> review
  new IMPL --since-review REV` (signal `review:fix:REV:<tree>`). From the third round on (`late_round`: two different
  trees with a review `done`; config `review_late_rounds`) the line count asks for one only when `left_severe` finds a
  high / medium finding (unknown, unreadable: medium) that `review apply` made a problem, in any finished review of the
  last such tree; a risk path always does, else the board says `no further review needed` (signal `review:none:REV`, so
  `watch` says it once; finish / enqueue do not). Cost: `<dossier>/review_need.json` caches the tree
  by (workdir, base, last job id and status, the index's mtime, `wt_sig`: a hash of `git --no-optional-locks status
  --porcelain -z -uall` + each listed path's size / mtime_ns) and the numstat by tree pair, so a `tick` / `watch`
  round runs one stat-only `git status` for an unchanged settled task and sees an edit made after the job (review
  F2); finish / enqueue / skip measure afresh.
- Own change only (`review_delta`): every count (need, fix round, risk paths, `--since-review`) is the task's OWN
  change, never code a merge of main brought in. Its own base: MERGE_HEAD while a merge of the base branch is staged (any other staged merge is the task's change), else the
  merge-base of HEAD with `base_branch` when the branch holds a committed merge of it (worktree tasks), else
  `base_commit`. A review stores its own base in `pre/BASE` (older snapshots: `base_commit`), a skip in
  `review_skip.base`. Same base on both sides: the tree diff as before; different bases: an interdiff by file of the
  two own patches (`git diff -U0`, added / removed lines that differ, `difflib`); a binary file counts 0 lines when its
  post-image differs. Cached by (both bases, both trees); one `git merge-base` per check of a worktree task.
- `review new IMPL --base COMMIT`: the spec's diff is `git -C <workdir> diff <sha>` + untracked files (task.json
  `review_base`); refused (exit 2, nothing created) unless COMMIT is a commit and an ancestor of IMPL's HEAD (`git
  merge-base --is-ancestor`). `--since-review REV`: refused unless REV's `review_of` is IMPL and its snapshot gives a
  tree; the own-change delta (`review_delta.patch`: `git diff --binary <pre tree> <tree now>`, or the interdiff
  when main was merged in; the spec names each side's base, and the own change `git diff <own base>`) is written to the new review's
  `pre/since-REV.patch`, the spec reviews only it (REV's findings folder and the full diff as context), task.json
  `review_since`. Exclusive with `--base`. `review skip IMPL --why W` (>= 8 chars, `refuse_inside_worker`): task.json
  `review_skip` {tree, ts, why}, a decisions.md entry.

## The model table (`model_table`)
Every job that is handed out names its model and the reason (`--model`, `--model-why`); no switch turns this off.
- **Refusal** (exit 2, with the table, nothing created): `run`, `beacon`, `task new`, `review new` without both. Not for `--small`, and not
  when an A/B experiment that sets a model takes the task: decided before the draw, because a draw is spent at once.
- **Forbidden**, by the model's family: `local` / haiku for untrusted or lab work (`restricted`: the one function that sees all of
  `--untrusted`, Mast, labhand, a lab hold (both also given back), the desktop, a browser asked for with `--chrome`: `want_chrome` True) and for a review; below opus, or of no known family, for a review of a risk
  diff. It holds for `task continue`, `resume` and `task hold` too.
- **Opus for a task** (`model_route`; not a review): `checked` refuses a model outside the families local, haiku and sonnet without an entry of
  `OPUS_FOR` (so a dearer model is no way around it). `open_model`: opus without an entry joins an enabled experiment whose arms set the model
  (`ab_experiment.eligible`, kinds `build` / `fix`) instead of the refusal. `failed` counts rejections (graph.json, decisions.md) and jobs `ended`
  with the problem open, since the last job that was not sonnet; `escalated` is the change, made by `task continue` and, for a continue
  without a change of its own, by `continue_task` (`by_itself`).
- **A lab hold given back**: `task hold` sets `had_lab_hold` (`gave_back`, under the start lock) once a job of the task ran with a lab hold, and
  nothing takes it away. Not `had_labhand`, which also bars the API and the browser.
- **A review nobody named a model for** (`pick`): opus whenever in doubt. `scope` = the files a finish would commit now (`merge_own.look`), with
  `--base` all from that commit, with `since` the fix round's rows plus what the review snapshot leaves out (`.claude/`).
- **Below the CLI nothing is refused for a missing reason**: `stored` keeps "rule: <who>" or an empty one, never an invented one.
- **`local` not ready**: `start_task` asks the server before it takes the start lock (`away`), makes the job's meta with the
  fallback (`fallen`) and changes the task's model once the job has its slot (`fall_back`; a start that is queued changes nothing), so
  queued, recovered and automatically continued tasks get it too. beacon gets the new session limit before the job is made (`fitted`):
  its refusal leaves no job; a job that is not made (a lost claim) puts the old limit back. Accepted: when beacon refuses that
  too, the start reports it and the run keeps the fallback's limit (a reset at every start would undo a limit set by hand). A refused
  address stays refused.
- **The printed `review new`** (`review_cmd`) keeps its pick in review_need.json, keyed by the whole working tree (`wt_sig` with the wiring).
- **Stored** as `model_why` in task.json and meta.json; with config `store` on it is `routes.reason`.

## Short path (`task new --small`, `small_path`)
A very small change goes to a worker with ONE check, this machine's own model first.
- **Start.** `check_args` refuses wrong combinations (`REFUSED`) before anything is read or created; a lab hold too (it needs
  Mast). `prepare` makes spec and checklist (one problem) from `--title`, `--do`, `--verify`; the verify lint runs as
  always. task.json: `node` = `small` (`rulepack.pack("small")`), `small` = {`model_why`, `fallback`}; always a worktree,
  never a browser; no A/B arm is assigned.
- **Model** (`choose`): `--model`; else `local` when `localmodel.why_not` has nothing to say; else `sonnet`.
  `localmodel`'s guards are unchanged: `--small` is the second way to choose that name for a task, never a default.
- **Second try** (`fallback`, in `orch_auto.rounds`: every Factory tick, no config switch). When: `node` small, model
  `local`, its last job a local one that ended `needs_human` / `ended` / `failed`, the problem still open or blocked, no
  candidate pending, nothing accepted yet (no `done` problem, no earlier job that ended `done`: the reset would wipe that
  work); not with `needs_ve` or a finish error, nor while Stop all, a pause or a usage wait holds starts. It is
  claimed once per task (`small.fallback`) and per job end (`auto_continue`, shared with `task continue` and the automatic
  round). Stop all, a pause and the task's state are looked at again before the claim and under the start lock; what comes
  before the new job exists gives the claim back (`_give_back`). Under the start lock `keep_and_reset` takes the wiring out, writes `git diff --cached --binary <base>` to
  `local-attempt.patch` in the dossier and puts the worktree back (`reset --hard`, the task's branch, `clean -x`: an ignored
  file could make the check pass; `*.beacon-bak*` stays). A git repository the attempt made inside the worktree loses its `.git` first (`_open_nested`), so
  the patch holds its files and `clean -ffdx` removes them; decisions.md names it (`printable`: a name may be no UTF-8).
  `_stage_all` keeps the attempt's own index, so an ignored file it added with `add -f` is in the patch too. It refuses a task without a worktree of its own. Then the
  attempt's open questions are answered "decide from the specification", a blocked problem is reopened, and the same
  run goes on with `sonnet`. Every step is in `decisions.md`. A second try that cannot start is recorded, not
  repeated. A stopped or lost job, a pending candidate and a second failure are the orchestrator's.
- **Size** (`over`, from `review_need.check`): until the task's first review or skip, more than `small_max_lines` (40) lines,
  more than `small_max_files` (3) files (`*.md` counted, beacon's block in CLAUDE.md not), a binary file (`binaries`: git counts no lines of it) or a `review_risk_paths` path gives
  the attention part `review needed (small path: ...)`; `merge enqueue` / `task finish` print it. Below: none, whatever
  `review_min_lines` says. After a review or a skip the normal threshold counts what came since. No rule starts a review of a
  small task (`next_step.next_of`), over the limit or not: the line is for the orchestrator.

## Automatic round, logged continue, verify lint (G-11 C, REQ-16)
REQ-16 measured the flow (237 tasks) and cut only waiting, never a check step (C4). Four automations:
- **Automatic round** (`orch_auto`), config `auto_round` = {repo name: true} (default `{}`: off everywhere; `mergeq.name_of`
  of the task's repo). Every Factory `tick` (so every pane's `watch` round) runs it after the merge queue's step. (i) A
  review task (`review_of`) in status `review` whose ledger is settled (`orch_auto._settled`, no question / candidate /
  proposal), whose implementer is open and whose review folder keeps the contract -> `orchestrator.review_apply` (B2:
  demos, problems, `## Round N`, continue, review finished `--no-commit`). (ii) A task whose last beacon job ended
  `needs_human` / `ended` (why not a stall `STALL_WHYS` nor `usage_limit`; never `failed` / `stopped` / `lost`), status
  `needs_orchestrator`, no `needs_ve` / `req` / held / `race_lost_to` / error, the ledger with no question, candidate or
  proposal and at least one `todo` / `in_progress` problem, a trigger op (`orch_trigger.TRIGGERS`) logged since the job
  end, and the last decisions.md entry since then at least `auto_round_grace` s old (default 120; the orchestrator may be
  between an answer and a spec edit) -> `orchestrator.continue_task`. Each is claimed once in task.json under its flock
  (`auto_review` on the review task; `auto_continue` = the ended job's id on the implementer) before acting, so two
  panes' ticks and a manual `review apply` (its `review.lock`, idempotent per finding) / `task continue` (refused once
  the job runs; a manual continue also sets `auto_continue` for the job end it continues, over a claim that no living
  process holds; `auto` in it: the round had its one try) give one result (LESSONS
  "Automatic actions race with manual ones"). A ledger that says "not yet" is asked again for that job end only after
  `orch_auto.RECHECK` s (a watch ticks every few seconds); any error of one task is its watch line, never the end of the
  tick. A failed action is not retried: its
  line says what to do. It never verifies, accepts or rejects anything (the one exception: "Steps without a check command"). Output: a tick line and a watch line
  `<task>: auto: applied review ... / continued <id> (trigger ..., N s ago) / could not continue ...` (signal
  `auto:review:<rev>` / `auto:continue:<job>`; a read error: `auto:error:<task>`, watch only).
- **The next step by rule** (`next_step`, `cli_next`), config `next_step` = `off` | `review` (default) | `shadow` | `all`. Every
  Factory `tick` (so every pane's `watch` round), the place that already notices a job's end, runs `next_step.run` before
  the merge queue's step and the automatic round; no daemon, no model. A task is looked at when its last job ended by
  itself (`done` / `needs_human` / `ended`), every problem is settled, and no question, candidate or proposed problem is open;
  a step without a check command does not count as open (next item).
  - Rule 1: `review_need.check` asks for a review -> `review_new` with task.json `review_focus` (else the standard focus); a fix
    round with `--since-review`. Never for a task of the short path (`small_path.is_small`): it has no separate review. Rule 2: a review with nothing that counts is closed: no finding -> `review_apply`; from the third
    reviewed tree on (`review_late_rounds`) only low findings -> finished, the findings listed in decisions.md, their number in
    task.json `low_left` (`task show` and the board: `N low findings left`), `review apply` by hand still works. Findings
    that count: the automatic round, as before.
  - Then the task waits for its orchestrator (`off`, `review`), or `next_merge` has it (next item). A task a rule queued that does not
    merge (a conflict, a red suite) goes back to its worker with `all` when it is its fault ("Back to the worker by rule").
  - What wins: Pause, Stop all, the usage limit (`blocked`, asked again under the lock), `orch_auto.held_back`, the start lock and
    `max_parallel`, `auto_round_grace` s after the last decision that is not a rule's own. A command by hand (`cli_next.BY_HAND`,
    around every handler in `cli.main`) holds the flocks `step.want` (first) and `step.lock`, both shared (commands never wait for each other); a rule needs `step.lock`
    alone, at once, and `step.want` free, else it leaves the round to it. A command waits up to 120 s for a step already running.
  - At most once: task.json `next_steps` holds a record per step key, written under `step.lock` before the step; a record without
    `text` is a process that died in it: the step looks at what exists and finishes it. A refused step is recorded and
    left to the orchestrator, never retried.
  - Seen: decisions.md `by rule: <what> (instead of waiting for <command>)`, a board / tick / watch item with the signal
    `auto:next:<task>:<key>` for 60 min, and on the board `by rule, <when>: <what>` before it happens. Tests `test_next_step.py`.
- **A plan's step closes and opens by rule** (`plan_rule`, `plan_own`), whatever config `next_step` says; a Pause and Stop all hold it
  (asked again under the lock and before each step).
  - When: a task of the step is done and none is open (an abandoned one does not count; a dossier that cannot be read counts as open;
    a commit merged into no branch, from a detached HEAD, keeps the step open: record `unmerged`, said once;
    a finish run again records the commit that the cut-off one made, `worktree.own_head`).
    `finished` in the round the task ends, `sweep` at each tick. Actor `orchestrator`, never `human`.
  - At most once: one process at a time under the plan's `step.lock` (as above: a command by hand goes first), and the record `step_rule`
    in the plan's task.json: the rule acts only when a tied task is not in the record's `tasks`; `claimed` is a process that died in it,
    and its step is finished, unless a person opened it since. `plan link --clear` drops the step's record. So what a person closed, reopened (`by_a_person`) or abandoned stays until a new task is tied.
    A task taken out again does not count as one: `by_a_person` looks only at ties whose task is still in `links`.
  - A `verify:` runs in a detached process, in the plan's folder, only when that is on the tasks' base branch and holds their commits
    (`_not_in_main`); else the step waits and says why. A red check is not repeated until another task finishes or the check changes.
  - Seen: decisions.md `by rule: ...`, a board item `auto:step:<plan>:<step>:<ts>` for 60 min. Tests `test_plan_steps_rule.py`.
- **Into the queue by rule** (`next_merge`, `next_shadow`, `merge_marks`): for a settled task that no rule above has a step for, with
  `next_step` = `all` or `shadow`.
  - The round (`turn`): the answer of `merge_rule.why_not` is kept in task.json `next_merge` with a digest of all it was made from
    (`_inputs`: the deciding code (`CODE`), task.json, job, ledger, reviews, tree, the repository's id and name (its settings are found by the one, then by the other: `repo join` may change the id alone), the paths that tree leaves out and a finish commits
    (`_wiring`: `.claude/`, `AGENTS.md`, `finish_exclude`, ...), own base, config, the repository's WORKFLOW.md, box on or off) and asked again only when that changed; a reason of a moment
    (`MOMENT`) or a failed look is not kept. At most `LOOKS` new answers a round, the task looked at longest ago first (`looked`):
    tasks asked again every time (a look that fails; an old watch beside new code, each with its own `CODE`) never take the looks of the others. Measured with 40 open tasks on a busy machine (load 32 on 32
    threads, faked ledger): a round 0.12 to 0.24 s with `review`, before and after this change; with `shadow` / `all` 0.25 to 0.40 s (the look at `.claude/` is 0.03 s of it), and
    0.5 to 0.8 s in the first five, which work the answers out; what the board says of all 40: 0.15 s in every mode (it only reads what the round wrote).
  - No reason: a detached process (`python -m ccbridge.next_merge <task> <key> <fd>`, refused inside a worker, output in the task's `merge-checks.log`) runs
    `merge_checks.run_again` under no lock, then under the task's `step.lock` looks at everything again and queues with
    `orch_merge.enqueue(rule=...)`; low findings left go into the commit as `Low-findings-left:`. At most `SLOTS` (2) such processes on
    the machine: each holds the flock of `mergecheck-<n>.lock` for its life, with its task and pid in it; none starts while a job waits for a slot.
  - Once: the record in `next_steps` has the key `merge:<digest of tree, last review, job, number of decisions by hand>`; `n` (starts), `rule`
    (the checks passed), `text` (over) are written one by one, and a process that follows a dead one goes on from there; an entry
    the queue has, or had since, is never made twice (`_left`). Two panes: `_start` asks under `step.lock` whether one runs already, `_decide` whether the
    step is over. `STARTS` (3) ends without a word are a refusal. A refused step stays refused;
    a decision, a review, a job or an edit makes another key. Pause, Stop all or a command by hand during the checks or the enqueue: not over, a later round goes on. A look that
    failed there is tried again, at most `STARTS` times in all (`_refused`). Another key than the round's: the kept answer is dropped.
    Another person's task (`orch_person.mine`) is never looked at; one given away while its checks run is left as not over.
  - Stop all and Pause end a live check run (`live_checks`, a `rulecheck` item of `reqbg_stopall`): SIGTERM, on which it kills its check
    with all that started (`Cut`) and leaves the step open. Restart all does not start it; the next round does.
  - `enqueue(rule=None)` is refused: only leaving `rule` out means by hand.
  - `shadow`: the same up to the entry (`orch_merge.would_refuse`), then a case in task.json `rule_shadow` {key, tree, patch, review, `acts`: decisions
    in the book so far, state, why}. The first act by hand after it decides (`_judge`, from decisions.md): queued unchanged = `agree`; a
    problem, rejection, new review, hold, `continue` or an edit = `differ`; nothing yet, or a note = `open`. A decided case is never written
    again. An act by hand while the checks run makes no case: it is not counted. `ccbridge merge shadow`: one line of counts, one line per `differ`.
  - Marks: `hold_merge` (`task new --hold-merge`, `merge hold --why | --clear`, `merge dequeue`; owner only) and `allow_passing` (`task new`,
    `problem add`, `problem set-verify`): no list while a problem is being added, so a command that dies there leaves a task that waits.
  - Seen (`said`): board, `task show`, `tick`, `watch`: `goes into the merge queue by rule: ...`, or `waits for its orchestrator: <why_not's
    sentence>`, signal `auto:waits:<task>:<digest of the reason>`: once per task and reason. Tests `test_next_merge.py`, `test_next_shadow.py`.
- **Back to the worker by rule** (`next_back`), only with `next_step` = `all` and only for what a rule queued or was about to queue
  (a result with `rule`, or the conflict refused at `enqueue(rule=...)`); work queued by hand once that did not merge stays its orchestrator's.
  - `conflict`: looked at again against main (`mergetry.conflict`) once the batch it left is over: files -> back; none that is sure (the other
    task of the batch did not merge, main moved) -> the orchestrator. `red`: `merge_checks.whose_red` for the result's failing tests, in the detached
    process and the slots of `next_merge` (no free slot: a later round; until somebody decides or works, `stuck` keeps `next_merge` from queueing
    the same work again; Stop all, Pause and the limit of two hold; an answer cut by them is no answer). Only "yes" goes
    back. No test named, "no", "not clear", `STARTS` ends without a word -> the orchestrator, with the reason on the board.
  - A red main is said once per commit of main (`red_main` in the queue's state: head, the step that said it): one event, one line in the
    queue's and the factory's log; the other tasks' records say `(said already)` in decisions.md, without an event.
  - Once per task and cause: task.json `sent_back` {cause: {key, ts}}, written in one write with the step's `plan`. The second time: the orchestrator.
  - The step: record `back:<cause>:<event>` in `next_steps`: `n`, `verdict`, `plan` (title, rationale, note, the ledger's ids before), `pid`, `text`. Under
    the task's `step.lock`; a later round goes on from any of them: a problem with the plan's title and a new id is adopted, another last
    job than the plan's means the worker was started, by the rule or by hand: "back to its worker" only when that problem is in the ledger. A
    decision by hand after the event, or since the plan, ends it; `sent_back` stays, so the next time is the orchestrator's
    too: who took the task by hand keeps it.
  - The problem has no check command, so the review of the fix judges it ("Steps without a check command"); a file or test name with the word
    `orchestrator`, `human` or `Ve` in it leaves that to the orchestrator. Test output: at most 30 lines / 1,500 characters, quoted, marked as data, without
    lines that hold such a word; a test's parameters are not in its name. The note names main's commits since the own base (at most 10).
  - Whose and where: the queue is found with `mergeq.folder_of` (one for all clones), main is the first clone's (`mergeq_clones.main_of`); for a task
    of another clone the problem and the note name main's commit, fetched there, as `orch_merge.refuse_conflict` does. Another person's task is
    never touched: `_held` asks before the process, after its tests, under the lock and before the worker's start; given away meanwhile
    there is no verdict, and its new person's round goes on from the record.
  - After it: `need` asks for a review however small the fix (a fix round, or the whole when no own line changed), until one is newer than
    `sent_back`; `merge_rule` refuses while none is, also after a `review skip`. Tests `test_next_back.py`.
- **Steps without a check command** (`review_steps`): the independent review judges them. A step is a candidate
  (`pending_verification`) without a verify command whose title and note have none of the words `Ve`, `orchestrator`, `human`
  (any case, plural, in quotes or `_emphasis_` too; not "we've" or `orchestrator_rules`); in doubt it stays theirs. It holds
  back neither the review nor the automatic round (`without`; with `next_step=off` as before).
  - Asked (`ask`, in `review_new`): the review's spec gets a section with each step's title, note, candidate and last 8 evidence
    rows, every line quoted with `> ` and marked as data, and the format of `review/steps.json`: {"P3": {"verdict": "holds" |
    "does not hold" | "cannot tell", "why"}}. The review's checklist gets P4, `review_check.py review P3 ...`. The review's
    task.json `steps_asked` = {`steps`: {id: {`candidate`: digest of its text, `stamp`: the ledger's last change of the step}},
    `tree`: the whole tree, `.claude/` included}. The stamp makes the same text, proposed again after a rejection, another candidate.
  - Read (`read`, in `review_apply` and in the late round of `next_step`): the implementer's task.json `step_verdicts` = {"P3":
    {"verdict", "why", "review", "tree"}}, only from the review's own folder. Missing, unknown, without a why, or "does not hold"
    that names no finding of the review: "cannot tell". An older review never replaces a newer one's verdict.
  - Settled (`settle`): only with `next_step=all`, only "holds", only while the tree and the
    candidate are the ones judged, nothing else is open, no other review runs and no finding of this one became a problem.
    The ledger's reason is `judged by review <id>: holds: ...`; the next review is asked about that step again.
  - Else the orchestrator settles it: board, `tick` and `task show` name the verdict and the command; a verdict on an earlier
    candidate is named as such, with `review new` instead of the accept. Tests `test_review_steps.py`.
- **Logged continue** (`orch_trigger`): `continue_task` captures the last job's end and trigger before it starts
  anything and, once the start or queueing succeeded, logs `## <time> · continue <id>` with ONE body line
  `trigger=<op>; mode=auto|manual; job_end_s=<n>; trigger_s=<n>; pane=<repo>:<n>; pane_id=<dir>` (or `pane=-`, G-11 F) (`-` for none;
  `trigger=manual (no logged trigger)`, also when the last job has no end time; triggers: `answer #n`, `verify`, `reject`, `accept`, `reject problem`,
  `problem add`, `set verify`, `review apply`). The pane is the Terminal pane whose PTY host is our ancestor (the
  ancestry `refuse_inside_worker` uses), so measures can attribute decisions to panes. Eureka's `flowstats.py` reads
  these keys: keep them.
- **Verify lint** (`orch_vlint`, `cli_tasks.cmd_task_new` before `create_task`):
  every checklist `verify:` runs once on the base (a scratch detached worktree with the task's links, removed after;
  the checkout for `--worktree no`), in the environment beacon's verify gets (`orch_problems.check_env`), read like
  beacon's checklist (`[x]` items are done: not linted; an item's last `verify:` wins); a worker is refused before
  anything runs. One that passes refuses the task (exit 2, the problems named) before anything
  exists: no dossier, worktree, branch or run; `--allow-passing P<n>` lets it pass. Timeouts and failures pass;
  problems without a verify are skipped; plans and `create_task` callers (review, token audit) are not linted.
- **Candidates beacon is still verifying** (`orch_board.verifying`): a pending candidate whose problem has a verify
  and was proposed (ledger time, `pending_ts`) less than the run's `verify_timeout` + `ledgerio.VERIFY_MARGIN` ago is
  not "to verify" yet: no attention, signal or watch line, the board line says `verifying P<n>`; reported once still
  pending after that, or at once without a verify. `orch_auto` still reads it as pending (never continues).
- **A failed merge names its suite output** (`mergeq.event_line`): `<n> test(s) failed; suite output:
  <runs/<batch>-<n>.out>;` first (watch cuts a line at 240) on the merge_failed line of tick / watch / `merge status`,
  for a single failure and each bisected culprit (its own run).
- **Merge queue state stays small** (G-11 H): a stored result keeps `FAILING_KEEP` failing ids + `failing_total` and
  `DETAIL_MAX` characters (the output holds the rest); `runs/` is pruned at each batch start, never the running batch's
  outputs nor one a kept result names (tests `result_cap`, `runs_prune`).
- **Merge queue, 3-way** (REQ-16 (b)): `mergeq_patch.build` already merges each prepared commit with `git merge`
  (a 3-way merge from the task's base, like `worktree.merge_into`), so a task whose hunks differ from main's merges
  and a true overlap is `conflict`; no `git apply` step exists to retry (tests `g11c and threeway`).
- **Finished review worktrees** (`review_trees`): `finish_close` (`task finish`, the merge queue) and `abandon_task` end with `closed`: the
  worktree and branch of a review go once the review AND the task it reviewed are final. Not earlier: until then that task runs, waits or is
  parked, and a second `review apply` or a `--since-review` round may come; both refuse a closed task. Readers of a finding use the dossier's
  `reviews/<review>/`, so `keep` first copies what it lacks of `review/` (without the scratch copy `tree/`; a `build/` or `dist/` there too), never over a file. `stays` names
  why one stays: something open, a process with its folder, its program or an open file in it, a git lock, a commit on no other branch, a changed or new
  file that is not beacon's or ccbridge's (ignored ones too, but for the known caches outside `review/`), a dossier file with other content, a record that
  names any path but `<worktrees_dir>/<review id>`, a link in its place; a check without an answer is a reason too. `take`: renamed to
  `.going-<review id>` beside it, git's entry, the branch, then the files; no link is followed. Cut off anywhere, the next run or the next
  end of a task goes on. One flock per tree (`tree.lock` in the review's dossier), never the start lock. `closed` never fails the end of a
  task; a tree it had to leave is marked `tree_waits` and tried again at the next end. What is older: `ccbridge cleanup --worktrees
  [--apply]`. Tests: `test_review_worktrees.py`, `test_cleanup_worktrees.py`.
- **Pre-review snapshot** (`review_snap`): `review new` picks the review's id first, writes
  `<impl>/reviews/<id>/pre/` (layout of `g11_snap.sh`), then creates and starts the review task with that id; a
  refused / failed creation that left no task removes it (never a snapshot another `review new` took). `review apply` copies the review folder next to `pre/`
  (`_copy`: `findings.json` last, the "copied" marker).
  Both copies leave out sockets, FIFOs and devices (`review_snap.special`): `shutil` raises on them, and every test
  board leaves a `run/board.sock` (tests `g11c_snapshot`).

## Questions during a run

An open AskUserQuestion dialog stops its whole pane (25 to 26 Dec 2026: 148 to 468 minutes on five dialogs, while finished tasks of the same
plans waited). So a question that arises while a plan runs goes into a queue, and the pane works on. Setting `ask_queue` (off): off, the
dialog is never refused; the command works either way. Only a repository pane 1-6 has its dialog refused (`askq_file.who`); `ask new` also takes
an app chat, and refuses a worker job, a Eureka pane, the Overview and a caller without a name (`askq._asker`). Tests: `tests/test_askq*.py`.

- **Phase** (`askq_file.phase`, from `askq/phase.json`). *goal*: a drafting goal brief that this pane opened (`goal new` records its owner; one
  without an owner counts only while the pane has no plan with a task): the dialog, no cap. *upfront*: no task was handed out under an open
  plan of the pane: the dialog, in rounds of 12 (`CAP`; questions, not cards; a card that would cross it is queued whole). The pane's
  file keeps the texts of the questions still `unanswered`: one asked again counts once, one that Ve answers in its dialog (`opened`) or through
  the queue (`askq._leaves_round`) leaves, a file that has only the older `count` keeps that number of places, a new plan or goal of the pane's own empties the list. So the next round opens; only 12 without an answer send the next
  into the queue. *running*: the rest, also between two waves and in a pause: the queue.
- **Where the phase comes from**: `askq_phase.refresh` writes phase.json when a plan or goal is made or closed, an owner moves, or a task is
  handed out, and by `ccbridge ask new` and `list` (so after the setting is turned on, one of these events has to come first), because the hook
  cannot pay for an import of ccbridge. If it cannot be renewed it is marked `stale`; the hook then uses the
  last phase it knew of the pane, and without one the dialog opens. Every such dialog leaves its reason in `term/<pane>/askq-why.json`.
- **While `ccbridge store import` freezes the state** nothing of the queue is written: the commands are refused with its sentence
  (`store_freeze.write`), and the hook, which cannot import that, holds the same lock itself (`askq_file.unfrozen`) and lets the dialog open.
  Accepted limit: a hook killed after it stored a question, whose dialog Ve then answers during a freeze, leaves the entry open (`opened` may
  not write); its owner clears it with `ccbridge ask withdraw`.
- **The refusal** (`refuse`): one limit (`LIMIT_S`, 3 s of the hook's 10) for phase, lock and write. All entries of the card are on disk
  (temporary file, fsync, rename) before `permissionDecision: deny` is printed. Whatever fails removes them, and the dialog opens as if there
  were no queue. A hook killed after its writes leaves entries and an open dialog: PostToolUse of the same call id (`opened`) withdraws them.
  It also withdraws an open entry with the same question (`_same`) stored by an earlier call or by `ask new`: Ve has answered it in the dialog.
  Both only for a question the dialog's result (`tool_response`) has an answer to (`_answered`): one that Ve left open, or a dialog that closed
  itself, changes nothing.
- **The turn goes on**: a refused call sets no `ask`, `dialog` or waiting mark, and `used_dialog` passes over it (it knows the refusal by
  `MARK`), so a plain-text question at the end of the same turn is still caught; `stop_reason` then names `ccbridge ask new`. A question that
  command stored after the block ends `blocked` and `wait_list`. A sentence is left out before the message is judged
  (`askq_text.only_names`) only when no word remains after the waiting ids, a short closed list of phrases ("your answer to Q1",
  "is still open") and those questions' stored words (question, header, option labels, "the <word of it>") are taken away. Every other word keeps
  it, so an unknown word sends a turn back once and never loses a question. Never add a word to the list that can ask or name new work. A
  list item stays whole when the lines below it go on with anything else, and the list's title stays above another item, a table, a quote or a
  code block; a paragraph of its own after the list is no part of it. Known
  limit: "Q1 (the port, and the host)", nouns in brackets beside one of Q1's own, passes as its description.
- **A question** belongs to its plan (the one with the newest hand-out; `ask note --plan`) and goes with it to a new owner; without a plan it is
  the asker's, and the next plan of that pane in the repository takes it over. The same open question of one plan is stored once (two tasks may
  each ask it). A plan, or a task without one, that is finished or abandoned withdraws its open questions and says so.
- **States**: open -> answered -> taken, open -> withdrawn. `askq._change` alone changes one, under the lock and from the state it expects.
  Nothing answers by itself: no time limit, no default.
- **Who answers**: only the person whose plan it is. `answer` takes no name: `orch_give._caller` must return a person in a plain shell (as for
  `plan handoff --back`), and the person types the question's id on the terminal. `record_answer` writes it and too refuses under a pane's host, a job or a Claude Code session, and any process that
  acts for an orchestrator (`CCBRIDGE_ORCH=app:<name>`; so a board started from such a shell must drop that variable). It asks for no terminal.
- **The answer's way** (`askq_wait`): printed is not received. Until the owner ran `ccbridge ask take`, `watch` prints one line per conversation
  (cursor key `a` + plan + id, dropped by `watch_cursor.forget` at a hand-over), and `tick`, `board`, the first message after every restart
  (`termrecord.go_on`), each turn that begins and a compaction (`askq_hook`) show it. After `take` nothing does. A line carries the answer only
  when it fits whole (`LINE_MAX`), else the command. A turn that begins gets the answers whole up to 7,000 characters (`askq_hook.MOST`), beyond
  that the command; when ccbridge cannot be asked in time (`LIMIT_S`), only the ids of the questions this pane asked. ccbridge types into no pane.
- **It is open work**: an open question or an answer not taken counts for its owner in `termasleep.sample` (`asks`: the Stop hook wants a watch),
  `termrecord.owns_open` / `args_of`, `askq.holds` (the pane is not free for the next plan) and `termwait.waiting_events` (`asked Q1`, `answer Q1`); `watch --task / --plan` does not end while one of
  its plans has one. `termrestart` starts a sleeping pane for an answer, not for an open question, once per answer: every restart whose first
  message names an answer notes it (`termasleep.note`), so the start after the usage limit and the one for sleepers are not two.
- **`needs_ve`** of a task is a mark derived from the queue (`askq_mark`): there while a question that names the task is open or its answer not
  taken; the task's automatic steps stand still. "Needs you" shows it only while Ve has not answered. A question without a task marks none.
  `task ask-ve` adds an entry; `--clear` and `ccbridge log --done` withdraw with a reason and never write an answer. A mark from before the queue
  becomes an entry at the next `tick` or `watch`.
- **`plan give` to another person** takes the plan's questions along: the new owner's next round copies them from `kv` into the own queue under
  new numbers, with options, `parks` and an answer not taken (`askq_mark._bring`, `_adopt`; `store_kv.questions`). A question is known again by when it was
  asked and its text, and a copy only moves it on (open, answered, taken or withdrawn): given back or
  passed on again, nothing is asked twice (of several people's copies the furthest one counts). An answer whose
  copy is not there yet is not asked again: the task goes on waiting, and `tick` says whose round brings it.
- **Store on**: the files stay the source. Each entry is copied to `kv` (`<person>/askq/Q12`); each open question that names a task has one row
  `needs-ve` in `events` (ref `ask:<person>/Q12/<task>`). A server that was away gets both at the next `tick` or `watch`.
- **In the app** (`webask`, `web/board_ask.js`, `web/home.js`): "Needs you" on Home lists the open questions, the oldest first; one is open at a time and only its
  "Send" sends. What is half written is kept per question in the page's `sessionStorage` until the question is gone, and an older question
  that comes in does not push away the one Ve is at. When another question opens by itself, its "Send" waits a second, so a double click answers one only.
  In texts and labels each unseen or direction character is named, as `<U+200B>` (`webask.shown`); labels that would still look the same are spelled out
  (`_names`); the answer names the queue's own label. Half of a surrogate pair is stored as U+FFFD (`askq_file.whole`). An entry that is no whole one, that
  cannot be sent as UTF-8 or whose plan cannot be looked up is listed as damaged. `POST /api/term/ask` needs a login, no foreign `Origin` and a JSON body, and the process at the other end of
  the socket (`boardsock.peer`) must have no pane host, job, background run or Claude Code above it, nor as leader of its session or group, nor a worker's
  variable in an environment; what cannot be told is refused (403), as is a process of this account that hides its environment (`procenv.hidden`),
  unless another account's process started it (root's `sshd`). The board looks itself, before `boardforward`, behind which only the
  board would be seen. `app dial` refuses the same processes; one that Ve starts over SSH passes. `askq.board_answer` writes it, in the process that the board's
  record names alone. An answer to a question that is not open any more is a 409 that says so, and nothing is written.
- **In the Terminal tab** (`web/term_repos.js`, `web/board_dialog.js`): the same form (`board_ask.js`: one set of drafts, one "sent" for both places) stands above
  the plans in a repository's plans dialog. Which repository asks is data, `term_key` (`webask.term_key`), never read out of `why`; one that the Terminal does not list gives null:
  its question is on Home alone, and in the counts. The signs (purple box, number, line, order, rail) come from runs.json's `needs`, which every page polls anyway: two more
  small fields, no request more. home.json, with the options, is read at Home's pace and with its ETag only while the dialog of a repository that asks is open. A
  server without the field: no signs. The order of the rows waits while the pointer is over the list, a press is held or the focus is in it.
  When the board refuses an answer sent there, the section stays with its words until that dialog closes. A link to a pane closes the dialog; Escape
  while an input method composes does not.
- **The notice's click** (`plan_notice.question_route`): `#/terminal/<key>/plans` opens the Terminal page with that dialog. It selects no repository, so no pane
  starts; an unknown key shows the page alone.
- **A plan with an open question** shows as running, with the number of its questions, while anything of it goes on (`webask.goes_on`: a task
  that runs, is queued, in review, in the merge queue or waits for its orchestrator, or a step nobody started); else it "needs you".
- **Known limit**: all of this runs under one account. A process that edits the files under `askq/`, or leaves its ancestors behind, is not
  stopped by these checks, and an app chat that does not say its name looks like a plain shell but for the terminal, which
  `record_answer` does not check. A worker's deny rules (`worker_sandbox.relay_rules`) and the box (`SECRET_H`) keep the folder from jobs, as far as they reach.

## Context-threshold restart and pane attribution (G-11 F, REQ-22)
REQ-19 could not decide on existing data whether restarting long panes saves money; REQ-22 measures it live (arms
`off` / `on150`, pane-day crossover). ccbridge supplies the switch, off, and the logs the A/B counts.
- **Trigger** (`termctxrestart`), config `pane_ctx_restart` = {`<repo name>:<pane>` or `<repo name>` (the Overview pane: `overview`): tokens | false | a schedule `{"YYYY-MM-DD": tokens | false}` keyed by the pane-day (local time minus 6 h, `config.CTX_DAY_START_HOUR`; a date not listed = off; `ctxsched`)}
  (default `{}`: off everywhere; the pane key is looked up first, so `{"ccbridge": 150000, "ccbridge:2": false}` leaves
  pane 2 alone; validated: false or a whole number >= `config.CTX_MIN` = 50000, above a fresh conversation's own size: system
  prompt, tools, rules and a handoff of up to 40000 characters; review F1). Panes 1-6 only (never the shell pane 0, never Eureka's pane 7).
  `termrestart.check_pane` lets a pane whose rules are current past `_blocked` when it has a threshold; every other
  check is the rules-change restart's (running, `pane_auto_restart`, no worker wiring, `idle`: no turn, prompt,
  subagent, typing, draft or background command). At or above the threshold (`termctx.usage` of its conversation) it
  restarts in mode summary through the same path: the headless handoff fork, a new conversation whose first message is
  the handoff ("its context grew too large"), `watch` re-armed ("its context reached its restart threshold"). Nothing is
  typed into a pane. A stale pane over the threshold restarts once, in mode summary, for both reasons. Log:
  `term/restarts.jsonl` entries now carry `trigger` (`rules` | `context`) and, for context, `session` (the old
  conversation id); reason `context >= <N>` (`rules updated (a -> b); context >= <N>` for both), so the A/B counts
  restarts per pane and day; a handoff miss is `...; no handoff (<why>)` with mode `resume`.
- **No loop**: a summary restart that fell back to `--resume` (fork failed / timed out / no valid handoff) keeps the
  same conversation id (`sessions.json`) and its big context. Its id is marked (`term/ctx_marks.json`
  {"<key>:<pane>": [last 20 ids]}, written by the board server's round only) and the trigger never fires again for that
  conversation; a new conversation (a successful summary restart, Ve's New conversation) has a new id and is eligible.
  A mark, not a cooldown: a cooldown would fire again on the same big conversation once it expired, and could hold off
  a new one. Rules-change restarts ignore the mark (unchanged). A conversation Ve compacts by hand stays marked.
  Handoff guard (review F1): a successful context restart records the old id (`started`: `"<key>:<pane>:from"` in
  the same file); the first other id measured after it settles it: marked when its context is already at or above
  the threshold (it did not grow there by itself, so restarting it would loop), else left eligible.
- **Pane attribution** (`orch_trigger.attribution` / `label`): the Terminal pane whose PTY host is an ancestor of the
  calling process (`orch_base.pane_host_ancestor`, the ancestry `refuse_inside_worker` uses); its number from the pane
  dir's name (sha256 of `termrepos.pane_keys(repo)` + n; state.json has no pane number, so started.json / state.json
  only as fallback, `?` when unknown), its repo name from the host's state.json. Every `Task.log_decision` entry's first
  body line is `pane=<repo name>:<n>; pane_id=<pane dir>` or `pane=-` (board, runner, a shell outside the Terminal
  tab); a continue's single line ends with the same fields (`attr=False`, no second line). New decision entries:
  `task new <id>` (`title="<json>"; repo=<name>; worktree=yes|no; mode=<m>`), `task finish <id>` (`commit=yes|no;
  merged=yes|no; queue=-|off`, `Why:` the `--no-queue` reason; after a successful finish only: a refused one changes
  nothing), `merge enqueue <id>` and `merge dequeue <id>` (`queue=<name>; position=<n>`; dequeue: `Why:`), `merge hold <id>`, `task abandon <id>` (`was=<status>`, `Why:`). REQ
  history rows written by `eureka_store.transition` and `req new` carry `"pane": "<repo>:<n>" | "-"`; `req ack`
  records it in the REQ's `ack`. Tests `tests/test_g11f.py` (`g11f and ctx_restart|no_loop|pane_attr`).

## Pause

`ccbridge pause on [--ve-words W] | off | status | wait [--max-min N]` (Ve, 17 Dec 2026: "pause all tasks for now, I am playing a game"; prior
art for the app hold: BOINC's `<exclusive_app>`). Unlike Stop all it never touches a pane, a pane's own helpers (its
`ccbridge watch`), the board or a VM, and it needs no Restart all.

- **State.** `<home>/pause.json` (0600, one writer `pause.py`, atomic under `pause.lock`), so it survives a restart of the
  machine and of the board. Missing or broken: free. `on` / `off` pass `refuse_inside_worker`; `status` is open.
- **`wait`** (`cli_pause.py`): a running job is never stopped or frozen by a hold (a freeze would fire the tools'
  timeouts), so a worker's heavy script waits itself: `pause wait` returns 0 at once when nothing holds work (no output),
  else prints the hold's line once, looks every `LOOK_S` (10 s) and returns 0 when it is over; `--max-min N` gives up
  with exit 3 (`--max-min`: a finite number >= 0, else exit 2). A Stop all in force is waited for like a pause. It keeps the hold's record up to date like any look (no pause on/off), so a worker may run it. It never exits 1: when it could not look (`pause.json` or its lock not writable, `config.json` broken, `ps` failed) it keeps waiting once a hold was seen (`pause.peek`: reads only), else says so once on stderr and returns 0 after 1 minute. `bin/ccbridge` sets `PYTHONSAFEPATH=ccbridge` so `-m ccbridge` runs its own code; `__main__` removes it again, so no child inherits it. A task with `--hold` resources gets one sentence in its contract
  (`contract.PAUSE_WAIT_RULE`: call it between two items, save progress after each); one without: byte-identical.
  `board` and `pause status` add "N running job(s) that hold gpu go(es) on" to the hold's line (`line_with_count`);
  `pause.line()` itself never has it, so `watch`'s one line per hold does not repeat when the count changes.
- **Locks.** `pause-on.lock`: a whole `on` (up to about a minute: jobs get their grace time); `off`, Restart all and a
  second `on` wait for it. `pause-start.lock`: one `bring_back`. `pause-item.lock`: one entry's start, from "still listed"
  to "off the list"; Restart all takes the list over under it. Order: item, on, start lock, `pause.lock`.
- **`on`**: the state is written under the start lock (a start past its check has its meta and is found), what runs is
  listed, then stopped with `stopall_parts.stop_everything` (no second stopper): jobs as `ccbridge stop`, the running
  merge batch back to its queue's front (main unchanged), detached background work and REQ background runs. Two looks.
- **`off`**: the state is cleared, then `bring_back` starts the list, spaced (`restart_all_spacing_s`) and
  memory-checked as Restart all. An entry leaves the list when it started or has nothing to start; a failed one stays with
  its reason and is tried again after 5 min (`pause_step`). One caller at a time (`pause-start.lock`), each entry keyed
  and numbered, so a second `off`, the queue, the recovery and a new pause meanwhile never start it twice. A
  detached process has no record of its own: its entry is marked `starting` before the spawn; found marked (the start was
  cut off), it is looked for, never started unasked (a later `off` by hand does). What only a person can start (a bare
  `beacon` job) leaves the list with an error line and a Log line.
- **Cut off** (Ctrl-C, a board restart). `on` killed while what it signalled still ends: a job with `stop.requested` that
  is still active, or a background item noted `stopping` (for at most 5 min), stays listed, is looked at again after
  30 s and starts once it ended, also through Restart all; a REQ run's half-done stop is completed first. `off` killed
  before the new job's runner started: that job did not run, the entry stays. Restart all killed midway: the pause takes
  an item off `stopall.json` before it starts it and once it lists it (`_drop`), so one item never starts from both.
- **A cut session is no used session of its REQ.** ccbridge cut it (a pause, Stop all) or a restart of the machine lost it, and its
  session file has no result event: the REQ's `sessions` leave it out, its dollars count, so repeated pauses still end
  at the dollar limit. Only the session that ran at the cut; earlier ones of the job, a plain `ccbridge stop`, a crash, a
  kill from outside and normal ends count as ever. `jobtokens.mark_cut` writes `cut_session` `{file, usd, by, at}` (usd: what no
  result reports) once into the job's own `meta.json`, under its flock, from the code that cut the job (`stopall_parts.stop_job`), from
  the recovery pass, from `orch_reqtasks.mark_lost` (every budget check of a start, `task new --req` too: a restart-lost job
  continued by hand before or without that pass), or before a listed job starts again (`pause_back._start`, `stopall_parts.start_job`: lists older than the
  mark). Nothing a worker writes (session file, run folder, worktree) is read as a mark, and a session that has
  its result when the job was cut gets none: removing the result line later frees nothing. `jobtokens.tally` is the one count for
  `tasks.run_counts`, `req show`, the refusal and the board. Beacon counts the cut session and not its unreported dollars, so
  `orch_reqtasks.start_caps` hands beacon its own count of the run plus what the REQ has left.
- **An entry that could not start** shows its reason in `pause status` and `off`: "<name>: not started yet: <why>; tried
  again about HH:MM", never "starts again" (`pause.status()`: the entry has `why` and `next`; `next` null: not by itself).
- **An app is open** (config `pause_apps`: `[{"name": "...", "path": "/Applications/X.app/"}]`, default empty;
  `pause_app_quiet_min`, default 10): a process's executable path starts with `path` (links followed; a short name alone is ignored). The look is `/bin/ps -axo
  pid=,comm=` and `/proc/<pid>/exe`, at most one per 10 s per process; arguments are NEVER read (a game's hold login tokens). A failed `ps`
  keeps what the last look said. The hold ends when the app was last seen open `pause_app_quiet_min` ago (`seen_ts`, in
  the state file). Worker jobs already running go on; the running merge batch goes back to the front, running REQ runs
  are paused by their own pause and only those resume. A clock set back: "last seen" becomes now, the quiet time runs on.
- **By itself.** `pause_step.nudge` (the board server's `termnotify` loop, `tick`, `watch`) starts a detached step when
  there is work: it acts on an open app, retries the list and, after a pause or hold (`owed`), starts lost jobs, merge
  runners and queued tasks, so no orchestrator pane is needed. A pause by hand stays until `off`, whatever the app does.
- **Ollama's models** (`pause_ollama.py`; config `pause_unload_models`, default true). `pause on` and `nudge` start a
  detached round of its own (`pause-models.lock`, never waited for; state `pause-models.json`), so a hanging Ollama delays
  neither the step, the board nor `on`. Rounds run only while the app IS open (`app["open"]`; a new `ps` before each
  request, a failed one counts as closed), never in its quiet time, and once per pause: whoever loads a model then is
  Ve, so it stays, also at a second `pause on` during it. At the begin (an app opened, also again in the quiet time: `open_ts`; a pause: `on_seq`, the `seq` that began it) every
  model of `/api/ps` gets `POST /api/generate {"model", "keep_alive": 0}`. Ollama answers that at once and unloads after the model's last running
  request, so the Log line "Memory freed" comes only when `/api/ps` no longer lists it; a model still there gets one line
  per begin. A request without an answer (5 s) does not spare the other models; after 20 s no more are asked: a pause logs
  one line that names them, an open app's go once idle. Then, while the app is open, a look a minute: a model that came back is asked again when its
  `expires_at` stood still for 60 s. That moves only when a request ends, so a long request looks idle: the wait doubles with each repeat (1, 2, 4 ... 64 min)
  and a job that uses the model reloads it a few times at most. ccbridge never loads a model. Only a loopback address
  (`CCBRIDGE_OLLAMA_URL`, else that of `health.OLLAMA_URL`); not running: silence. `pause status` and `on --dry-run` ask
  Ollama themselves (at most 3 s), the board's `pause.status()` never does. Tests: `CCBRIDGE_OLLAMA_URL=off` in `conftest.py`, and
  `tests/ollama_guard.py` fails a test that opens port 11434.
- **Shown as** `paused`, not as a failure: `board` / `tick` / `watch` print one line per pause and ask nobody to continue
  a job it stopped. Stop all works during a pause; Restart all ends it and starts both lists, each item once.

Every start path, and what it does while paused or held:

| start path | while held |
|---|---|
| `task new`, `task continue`, `tick`'s queue, auto round, `req` tasks (`orch_tasks._new_task_job`, under the start lock) | queued with the line |
| `run`, `resume`, bare `beacon`, the token audit (`jobs.new_job` without a task) | refused (the audit is not tried) |
| `req bg start` / `resume` (`orch_reqbg._refuse_stopped`, again under the start lock with the record) | refused |
| `recover` after a restart: boot, `tick`, `--go` (`recover.run`, `_gate`) | waits: `waiting: <line>` |
| merge runner (`mergeq.ensure_runner`, `mergeq_run.main` / `_work`, `stopall.halting`) | no runner, no batch; `merge enqueue` queues |
| Restart all (`stopall.restart_all`) | ends a pause by hand; while an app is open (or a new pause comes) panes and VMs start, jobs, merge runs and background work join the pause's list and start by themselves after it (`pause_back.begin`) |
| panes (open, close, boot restore, Eureka, Overview) | as always |

## REQ background runs

What an Eureka must keep running past its turn (an experiment pipeline, its guard) is a ccbridge-owned run of its
REQ, which the Factory can pause and resume.

- **Commands.** `ccbridge req bg start REQ --name N [--cwd D] -- ARGV...` (the REQ's own Eureka by process ancestry,
  `eureka_role.caller_role_owner`, while the REQ is `working`; prints pid and the stdout / stderr paths);
  `req bg list [REQ] [--json]` (anyone); `req bg pause|resume|stop REQ [--name N] --why W [--ve-words V]` (the REQ's
  owner orchestrator by `orch_ident.whoami`, any Factory caller for a REQ without owner, or that owner's Eureka;
  refused for workers, another owner, another owner's Eureka; no `--name`: every run). Every write passes
  `refuse_inside_worker`; `eureka_role.gate` limits an Eureka to its own REQ first.
- **Record.** `<REQ dir>/bg.json` {name: {argv, cwd, env, out, err, state, pid, start, token, started_at, exit,
  ended_at, why, stopped_by, runs, seq, events}}, written only by `eureka_store.update_bg` (RMW under bg.lock, never
  together with req.lock). `env` is `stopall_bg.clean_env`'s allowlist without the kill tag (secrets and session
  wiring dropped). Output: `<home>/scratch/eureka/reqbg/<REQ>/<name>/{out,err}.log`, readable from the Eureka pane
  (its Bash may not name the REQ store).
- **Process.** The recorded pid is a wrapper (`python -m ccbridge.reqbg_proc`) started through `stopall_bg.osl.spawn`:
  double fork, own session, stdin /dev/null, no inherited pipe, never respawned. It runs ARGV once and writes
  `ended` + exit code + end time only when the record is still its start's (`token`) and `running`: a pause / stop
  marks the record (`pausing` / `stopping`) before it kills, so a killed run never reads as ended.
- **No caller rights.** A run's processes carry no kill tag and no pane host, yet a Eureka chose their argv:
  `refuse_inside_worker` refuses any process linked to a wrapper (`orch_base.reqbg_linked`: a `python -m
  ccbridge.reqbg_proc` on the ppid chain, or leading our session / group; by command line, never env, any home), and
  `orch_ident.worker_above` counts it. After its run ends the wrapper stays while anything else lives in its session
  (`cmd &` leftovers), so such a grandchild stays linked. The wrapper also sets `CCBRIDGE_REQBG_RUN` for ARGV: it
  refuses on presence (a daemonized, setsid child), never grants. A fully detached one (double fork + setsid + `env
  -i`) keeps no link, so ARGV runs in a sandbox (the wrapper stays outside and writes the
  record), inherited and never left. The home's gate file `.reqbg-gate` cannot be read there (`reqbg_proc.confined`: EPERM =
  inside a run, refused by `refuse_inside_worker`; a stat, never a write). Fail closed: `start` / `resume` / Restart all
  first try it (`reqbg_proc.preflight`); no sandbox, nothing runs (the wrapper exits 127 the same way).
- **The sandbox** (`reqbg_bwrap`):
  `/usr/bin/bwrap`. **Files:** `/` read-only, then writable binds in this order
  (temp, users' homes closed again, `~/.cache`, ccbridge homes closed again, `scratch/` and `logs/`,
  `scratch/orchestrator/` closed). Only the run's own home is writable, not also the default `~/.ccbridge`;
  `$TMPDIR` outside `/tmp` and `/var/tmp` is not honoured (the run's caller sets it) but unset. `term/` and `~/.ssh` lie
  under an empty folder with mode 0000, the gate file under `/dev/null` on a mount without devices (EACCES). bwrap can only
  cover what exists, so a start first makes a missing `term/`, `~/.ssh`, `~/.cache`, `scratch/orchestrator/`, `logs/`
  (`create`); a trial (`probe`) makes nothing. Not covered: a default `~/.ccbridge` that first appears while a run of
  another home lives. `HOME` is the caller's: a `.cache` under it that links elsewhere is not made writable.
  bwrap ends when a mount of another program goes while it starts (Docker's short ones in `/tmp`): its last step inside says
  that the sandbox stands, and a start that ended before is made again, up to `STARTS` in all (a file it writes to says so:
  `AGAIN`); a run that has begun never is. The run begins at the caller's word: later than `START_S` it comes without the
  sign, and never when the caller was interrupted.
  **Ways out:** `/run` is an empty read-only tmpfs (session and system bus, `systemd --user`, Docker, containerd, libvirt,
  snapd, agents, Wayland, PipeWire) with only the file `/etc/resolv.conf` points at and the marker
  `/run/ccbridge-reqbg`. Sockets elsewhere (tmux and X11 in `/tmp`, IBus in `~/.cache`, abstract names, which the shared
  network namespace leaves reachable) are refused by a seccomp filter written in `reqbg_bwrap.bpf` (x86-64, arm64; another
  machine: refused): `socket()` only for IPv4, IPv6 and netlink; `socketpair()` only stream / seqpacket (a datagram pair can
  be pointed at another socket); io_uring (it opens sockets unseen by seccomp) and the kernel keyrings EPERM; 32-bit and x32
  calls kill the program. So what makes a unix socket for itself (Python's `multiprocessing.Manager`, a tmux of its own)
  fails. Own pid namespace and `/proc` (no other process's environment, no signal to
  one), IPC, UTS, cgroup; no capabilities, `no_new_privs` (sudo, pkexec, at, crontab gain nothing: `crontab` cannot open its
  own table), no further user namespaces (no nested bwrap, no Chrome sandbox). `/dev` is bwrap's small one plus the
  compute nodes of the GPUs (`GPUS`; no `/dev/kvm`, no `card*`, no `nvidia-modeset`).
  **Network:** TCP / UDP open, the machine's own namespace (Ollama on localhost). The board has no port, and a
  run cannot see its socket or its login records.
  **Inside / outside:** `confined()` looks for the marker, which only root could make in the machine's own `/run`; it does
  not depend on any home the environment names.
  **Processes:** the recorded pid stays the wrapper, outside bwrap: wrapper -> bwrap -> bwrap (pid 1 of the namespace) ->
  ARGV, all in the wrapper's session and, unless they leave it, its process group. pid 1 ignores a SIGTERM from outside,
  so SIGTERM ends the run's own processes and the SIGKILL to what is left of the tree ends pid 1 and with it all others,
  also those that left the session. A pid 1 forked while the stop listed the tree is in no list: `_sweep` then looks for
  a bwrap in the wrapper's session until none is left (also when the wrapper itself was killed before). No
  `--die-with-parent`: when ARGV ends, it would kill what `cmd &` left; now pid 1
  stays in the session until the last one is gone, so `_linger` waits also for a `setsid` child. No `--new-session`: ARGV would
  leave the group; there is no terminal to protect. A program killed by signal N is recorded as exit 128 + N.
  **Fail closed:** `preflight` is a real tiny run that looks from inside whether the limits hold (`probe`: marker, `/run`,
  the home, `term/`, `~/.ssh`, the gate, unix sockets), so a bwrap that runs but confines nothing is refused as well;
  no bwrap or no user namespaces (Ubuntu: AppArmor's profile `bwrap-userns-restrict` allows them to `/usr/bin/bwrap`) is
  refused with bwrap's own words. `doctor` shows the same trial.
  **Prior art:** from Claude Code's sandbox the read-only root with writable binds and the seccomp refusal of unix sockets
  (its own runtime is not reused: a Node package and a prebuilt helper; here standard library only), from Flatpak the pid
  namespace and the refusal of keyrings and socket families. Not theirs: Claude Code's network proxy, since the network
  stays open here.
- **States.** running, pausing / stopping (in flight), paused, stopped (final; `stopped_by` "Stop all": Restart all
  resumes it), ended (exit N). `list` adds gone (recorded live, pid + start time not there) and could not look (ps
  failed: never gone). pause / stop: SIGTERM to the tree and its group, SIGKILL after `stopall_bg.TERM_WAIT_S`,
  only pids whose start time still matches. resume: the same argv / cwd / env, a new pid; refused for a stopped or
  ended run. A name still live is refused at `start`. Scripts must skip finished arms: resume = start again.
  A pause / stop writes its final state only if the record is still the start it marked (token and `pausing` /
  `stopping`): a resume or start landing meanwhile keeps its record (`running`), never a live run recorded paused.
  A start time never seen (ps failed at spawn, after retries) is filled by the wrapper itself (its token only); until
  then `look` says could not look and nothing is signalled: a pid alone never identifies a run. With the store both write
  the record, in either order (`pid_seen`): a start time that is there is never replaced by none.
- **Reports.** Each change: one REQ history entry {bg, run, by, why, ve_words}, one `ccbridge log` line (kind
  decision), and one watch / tick line `req:bg:<run>:<seq>` to the REQ's Eureka and the Factory (fresh 1 h; none for
  a start); a run's end says exit code and duration.
- **Stop all / Restart all** (`reqbg_stopall`, the `bg` kind): a live run is one `reqbg` item stopped through its
  record (state stopped by Stop all) and resumed by Restart all; `stopall_bg`'s anonymous `proc` items holding a
  run's recorded pid are dropped, so a run is never also restarted as a `proc`. The kind also holds the check runs of
  "Into the queue by rule" (`rulecheck`). With the store away both are found by `ps`, by their command line and the
  `CCBRIDGE_HOME` in their own environment: another home's are left alone.
- **A process that is only just starting or ending** (Linux; `tests/test_stopall_race.py`). `Popen` returns before the kernel has
  recorded the new command line and environment: `ps` shows `[python3]`, `environ` is empty (seen for up to 14 ms). And a child
  between its fork and its exec shows its parent's command line and environment. So:
  - `procenv.named` reads the missing command lines again, all of a table together, for at most 0.25 s; after that the row says
    `(python3)`, "cannot be read", never a kernel thread's name. It is in `proctree._ps` (so in `ps_table`, `job_linked`,
    `_is_reqbg`, `jobkill`, `stopall_bg`, `stopall_merge`), `jobs._ps_rows(["-p", ...])`, `jobs._runner_in_ps` (`jobfind`),
    `jobstray.orphans` and `ptyhost.proc_info` (None there: cannot tell). The board's own `ps -A` does not wait: it only draws, and
    a check of one pid asks again. With nothing starting it costs 1 to 3 ms and no wait.
  - `stopall_bg.find`, `pause_back._cut_off`, `jobstray.environments` and `orch_ident.worker_above` tell arguments from environment by the listing that the environments were read with (`procenv.plain`), not by
    a third one, in which a process may have another command line.
  - `reqbg_stopall._by_ps` (store away) takes its whole look again for at most 1 s in all while a wrapper cannot be read; a wrapper
    below one of the same run is that one's forked child, part of its tree; one that ended meanwhile is not listed. What stays
    unreadable is listed and never signalled: Stop all says that it was left running.
  - A record that says `running` without a pid is a start on its way (store on, for `STARTING_S`): Stop all, Pause and Restart all use
    `orch_reqbg.state_of`, so a pause stops it (it waits for that start) and Restart all does not start it twice.
  - Start times are compared as text, as before: two looks at one process gave the same text in 216,837 of 216,837 rows.
  - No gap: `jobstop`, `stopall_merge`'s stop by `pid,ppid,pgid,stat` and `helper_stop` read no command line.
- **Eureka pane.** The block `eureka-waiting` sends long runs here. The orchestrator (block `while-paused`)
  pauses / resumes on Ve's word with `--ve-words`, never asking Ve to type into the Eureka pane.

## Short names (P3 · T2, S<n>, C<n>)

Ve (11 Dec 2026): plans `P1, P2, ...` per repo, tasks `T1, T2, ...` per plan, plan steps `S<n>`, a task's checklist
problems `C<n>`; display only: dossiers, folders, branches, history and beacon's ledger (`P<n>`) keep their ids. Prior
art: Jira issue keys / Linear identifiers (a counter per project in creation order, never reused, a stable internal id
behind the key, parsers taking either).

**Store.** (With config `store` on: the table `names`, through `store_names`.) One file, `~/.ccbridge/names.json` (`CCBRIDGE_HOME`), written only by `names_store` under the flock
`names.lock` (innermost: taken after a dossier's flock is released), atomically (`jobs.write_json`):
`{"v": 1, "items": {<dossier id>: ITEM}}` with ITEM one of
- plan `{"kind": "plan", "path", "created", "title", "n"}` -> `P<n>`;
- task `{"kind": "task", "path", "created", "title", "nums": [NUM, ...]}`, NUM `{"plan": <plan id>, "n"}` |
  `{"req": "REQ-38", "n"}` | `{"p0": 1, "n"}`; the last NUM is the current name, earlier ones (a task linked to another
  plan later) keep resolving; back in a plan it had a number in: that number again;
- review `{"kind": "review", "path", "created", "of": <impl id>, "r"}` -> `<impl ref>.R<r>`, label `T2 review`,
  `T2 review 2`.

`path` is the repo root at numbering time (`repo_root`: the nearest `.git`; a linked worktree's `.git` file names its
main repo); the repo's identity (`Repos.key`) is where that path is now, through `termalias.current` (rename aliases),
realpath'd, and for a further clone the first one's (`repoid.main`), so a renamed repo keeps its numbers and counts on, and two repos whose folders share a name (`a/foo`,
`b/foo`) never share a counter or a ref (review R2 F1); its basename is display only. Counters (`Alloc`) are the
highest number ever given + 1: plans per repo, tasks per plan / REQ / repo
(no plan: `P0.T<n>`), reviews per implementation; entries are never removed, so nothing is reused (an abandoned plan
or a dossier moved to the Trash keeps its number). It survives a board restart, a restart of the machine and a repo rename (a file
under the home, names by path + alias record).

**Writers.** `allocate(t, want=None)` at creation: `create_plan` (after the dossier exists), `create_task` (after
task.json's fields; a review (`review_of`) or a `--req` task too, through it), `link_plan` (`want=("tp", plan)`: the
plan's next T). It never raises (a failure leaves the dossier unnumbered: its full id shows). `retitle` (`ccbridge
rename`, after task.json's `title` changed under its flock). `backfill` (`ccbridge names backfill [--dry-run]`): every
dossier not in the store, oldest first (`created_ts`, else `created`, else the id's timestamp; then the id), after the
existing numbers; a second run writes nothing; dry run: no write, no lock file.

**Readers.** `names.index()` builds `{id: info}`, `{"<repo path>:<KEY>" | "REQ-n.Tm": ids}` and `{name: repo paths}` from the store once and keeps
it while the (mtime, size, inode) of the store and of what `termalias.renames()` reads (`term/renames.json`,
`rename_status.json`, `rename.log`) stay the same: a call costs four stats, no open
(`names_perf`). `plans_order` / `owner_label` read the plans' task.json (status, owner, `finished`), each cached by its
own stat. `resolve(text, repo=None)`: an existing dossier id; a short ref (`P3`, `P3.T2`, `P3·T2`, `P3 · T2`, `P3 T2`,
`ccbridge:P3.T2`, `ccbridge P3`, `P3.T2 review [N]`, `P3.T2.R1`, `REQ-38.T1`, `P0.T12`, any case; the repo: the text,
the argument (a name or a path; the CLI passes a command's own `--repo`, review R2 F2), the repo of the current
directory, the caller's (`orch_ident.whoami`: a pane's repo, an app's `orch
status --repo`), else refused "say which repo"); anything else `tasks.resolve` (prefixes). Unknown / ambiguous:
`RefError` naming the candidates (`repo:KEY (label)`; `repo (path):KEY` where two repos share the name, so
`foo:P1` is ambiguous between them).

**CLI.** `cli_base.resolve_refs(args)` runs in `cli.main` before any gate or handler: argparse dests `task`, `plan`,
`review`, `since_review` holding a short ref become ids; dests `node`, `parent`, `problem`, `slot`, `step` holding
`S<n>` (the command is `plan` or the target is a plan) or `C<n>` (a task) become `P<n>` (`S4.1` <-> `P4.S1`); the
wrong letter is refused (exit 2). `plan new` / `task new` print `name <ref> · <label>`; `plan decisions` shows `S<n>`.

**Board** (P49 · T4). runs.json (and so runs-delta) carries per run `ref` (`names.ref`; not numbered yet: the run id),
`label` (`names.label`: `P3: <title>`, `P3 · T2: <title>`, `P3 · T2 review`, `REQ-38 · T1: <title>`, `T12 (no plan):
<title>`; not numbered: `<id>: <title>`), `label_repo` (`label(repo=True)`, for views mixing repos) and `steps`
(`{ledger id: short}` of its checklist problems and a plan's linked steps: `S<n>` for a plan, `C<n>` for a task); each
repo row `plan_order` (its plans' run ids in `names.plans_order`, then plans not numbered yet). A NEED's `text` names
its node `S<n>` / `C<n>`; its `node` stays the ledger id (deep links). Made by `webparts.Names`, kept per board while
`names.index()` returns the same object (an unnumbered run's again when its title changed; a plan order again when a
plan of that repo opened or closed): an unchanged poll reads no dossier and no store for a name
(`tests/test_board_names.py`, `board_names_speed`). The page (`board_base.js` `runName` / `nodeName`) shows `label`
(older server: the title), the id as hover text (title attribute) and in the URL; `board_model.js` `refRoute` takes
`#/r/<repo>/plan/P3`, `#/r/<repo>/run/P3.T2` (any case) and replaces the address with the id's route (no new history
entry); `plansOf` orders a repo's plans by `plan_order` (`tests/test_web_board_names.py`, `board_names_ui`).

## Invariants in full

CLAUDE.md states in short each invariant that holds for every change, `.claude/rules/<area>.md` those of one area; this is the full text, with names, seams and tests.

- **Standard library only.** It runs under plain `python3`, 3.12 or newer. beacon is reached through its
  own python (`ledgerio`, `beacon -m …`), never imported.
- **The orchestrator acts as `orchestrator`, never as `human`.** Every write to a ledger goes through
  `ledgerio` with that actor, and every orchestrator decision is logged in the task's `decisions.md`.
- **Traces steer nothing, and only listed values leave.** Langfuse may be off, slow or down: no job, limit or gate reads
  from it, and nothing waits for it. Every span passes `otlp_spans.translate`; a session is never given the receiver's own
  address, because Claude Code puts the e-mail address and organisation id on each span. The cost has one owner, the job's end.
- **Eureka's role is decided by process ancestry** (`eureka_role.gate`, called by `cli.main`; `require` again inside
  the REQ steps): while an Eureka pane host is alive every caller is checked, whatever its environment (unsetting
  `CLAUDECODE` lifts nothing); the pane dir's name (hash of repo key + pane 7) decides, `role.json` names the repo,
  and a pane-7 dir without it is still Eureka (fail closed; a command not on Eureka's allow list is refused). It is
  discipline for Ve's own orchestrator, not a sandbox. Tests: `test_eureka_roles.py`, `test_eureka_integration.py`.
- **A running Eureka pane never sees worker wiring** (`eureka_guard`; one flock `guard_lock()` around `create_task`'s
  decision and `eureka_pane.ensure_open`'s check and open; checkouts compared by the (st_dev, st_ino) of their git
  toplevel). While a pane of the checkout is listed (running or exited, not forgotten), a new task gets a worktree
  (`decide_worktree`); `--worktree no` or a repo that cannot have one is refused. While an open checkout-mode task is
  on the checkout, or wiring was left in it (`leftover_wiring`), the pane waits instead: `req_wiring` for the Factory,
  and tick opens it once neither holds (`eureka_sched`). Wiring is never edited or removed for this, and only Ve
  answers Claude Code's own prompts (folder trust, new MCP server): ccbridge only warns (`req_untaken`). A bare
  `ccbridge beacon --cwd` job that would wire (all but `--no-setup` without `--mast`) is refused while the pane is
  listed (`eureka_guard.refuse_wiring`): before any job exists, and again under the `guard_lock()` held over the
  wiring. Tests: `eureka_pane_waits_for_wiring_*` / `pane_task_path_identity_*` in `test_eureka_pane.py`,
  `eureka_pane_forces_worktree_*` / `test_bare_beacon_refused_with_eureka_pane*` in `test_eureka_tasks.py`.
- **A Factory warning goes to `tick` and `watch`** (the Factory polls with `tick`). `orch_reqtasks.eureka_items` is the
  one source: the Factory's `tick` lists every signal `watch` delivers (`orch_board.eureka_attention`: `req_done`
  until acked, `req_input`, `req_budget_exhausted`, `goal_locked`, `req_untaken`, `req_nopane`, `req_wiring`; `tick`
  adds the next action to a `req_done` line, `_req_line`), and `tick --wait` returns for a new one
  (`cli_board._tick_baseline`). An Eureka caller's `tick` lists none of these. A `--req` task keeps its board line,
  but its attention items are hidden from the Factory only while its REQ is open and not `req:nopane` (no pane for
  `NOPANE_AFTER` = 300 s since the REQ's last change; `orch_board._eurekas`): a terminal REQ's task shows again.
  Tests: `req_task_hidden_in_tick_*`, `test_req_untaken_and_nopane_in_tick_factory_only` /
  `test_tick_*req_signals*` (`TickReqSignals`) in `test_eureka_watch.py`.
- **Problems a worker proposes wait for the orchestrator.** Tasks are initialised with
  `problem_approval=human` unless the user's own `--set problem_approval=...` says otherwise; the contract
  tells the worker to `propose_problem` (title, rationale, evidence) for a missing done criterion and to
  keep working meanwhile. Only `ccbridge accept|reject` (beacon's `accept_problem`, actor `orchestrator`,
  logged in `decisions.md`) decides one; a rejection's reason is checked against `MIN_REASON` before
  beacon is called.
- **The worker cannot reach the orchestrator's commands**: `refuse_inside_worker()` (BEACON_RUN,
  BEACON_WATCHDOG, CLAUDECODE, `CCBRIDGE_KILL_TAG`) guards every command that writes or starts something. The tag
  counts on its own because `ledgerio.helper_env` / `runner.child_env` drop `CLAUDECODE`: a plan's verify run from a
  pane is refused by its tag (so is a process detached from a pane's shell, which keeps the host's tag but not the
  ancestry). One exemption: a run board Terminal-tab orchestrator pane (`termlaunch`: an interactive claude, so `CLAUDECODE` is set) passes by process
  ancestry, never by a secret in its env (R2 A01: `ps -Eww` shows every env of the user's processes):
  `orch_base.pane_host_ancestor` walks the whole ppid chain in one `proctree.ps_table` snapshot and needs exactly
  one live pane PTY host on it (`_known_pane_hosts`: a pane `state.json` saying running, `termsess.host_alive`:
  pid, `-m ccbridge.ptyhost <dir>`, start time = `host_start`), and no process on the chain (host included) with a
  kill tag in its env other than that host's `tag`; our own `CCBRIDGE_KILL_TAG` may hold only that tag. A worker
  job's claude carries its job's tag, so a job started from a pane is refused even when its command drops the tag
  from its own env; a real host carries none (`termsess.start` drops it) and is double-forked (parent init), so
  no worker job has one as an ancestor. Not covered: a process of the user that daemonizes a fake PTY host of its
  own (README: only `--mast` has an OS boundary). beacon's markers still refuse; `ledgerio.helper_env` /
  `run_check` strip the pane variables (`PANE_VARS`) from the helper's and a verify's env (tests
  `test_termlaunch.py`, `test_term_pane_exemption.py`: a probe under a real PTY host, fake-snapshot cases).
- **The board server writes only through `/api/term/*`**: the board has no network port; its socket lies in a 0700 folder and
  `boardsock.person` answers only this account, before any handler. Every other path is read only (GET / HEAD). A worker
  outside the box runs under the same account, so everything under `/api/term/` but the public repo list (start / stop, the
  pane list, the WebSocket with PTY input and resize) needs a live login in the header `X-CCB-Login` (`termauth`, 401 locked
  without it; R1 F1; tests `test_term_security.py`, `test_term_auth.py`, `test_no_tcp.py`). Logins are made by the window,
  `eureka_pane` and `app dial` only, each refused to a worker. The page's CSP keeps scripts `'self'` only.
  A login renews on use (exp = now + 30 d, at most once per 24 h); never a `ttl` login, an expired or a revoked record, and a
  renewal never creates one (`termauth.renew`). It ends when its window closes, or with `term logout`.
- **Repo delete only moves to the Trash** (`termdelete`, `repo delete` and `POST /api/term/repos/delete`; its
  task history too, and `repo forget` / `POST /api/term/repos/forget`: `termforget`, `os.rename` only, one Trash folder):
  never `rm` of a repo. Refusals (`termguard.path_refusal`, `termrepos.in_use`, known repos inside it) compare
  identities ((st_dev, st_ino) of the path and its ancestors), not only strings (a disk may ignore
  case), and `same_folder` checks the folder
  again right before the move (tests `tests/test_repo_delete.py`, `tests/test_repo_delete_r3.py`).
- **One job per working tree** (`active_job_in`); a second task on a repo gets a worktree. Checked under the start lock
  by every start, task or single job, together with `max_parallel` (tasks), before the job's meta is written.
- **Ve's changes are never swept into a task commit**: worktree when the checkout is not clean,
  `dirty_at_start` in checkout mode; symlinked links are removed before committing; merges abort on
  conflict or a dirty checkout. A checkout-mode finish commit (`orch_finish.checkout_refusal`, before teardown)
  refuses when the checkout left the branch the task started on (a repo that had commits), and when any path it
  would commit changed after the task's last job ended (`work_end`: `ended_ts`, else meta.json's mtime; a path's
  lstat mtime or ctime, whichever is later (`_changed_at`; the ctime cannot be backdated: `mv`, `cp -p`, `rsync -a`,
  `tar x`, `utime` all set it to now), a deleted one's nearest existing parent directory's): the worker had stopped,
  so the change is not the task's; the files are named, never committed. Residual: an edit made (or a file moved in)
  while the job runs cannot be told from the worker's, nor one under a clock set back (tests
  `tests/test_checkout_finish.py`, `tests/test_checkout_ctime.py`: `test_checkout_finish_ctime_*`). Untracked `finish_exclude` droppings (other tools'
  `.codex/`, `AGENTS.md`, `.agents/`) are never staged by a finish commit and are named; nothing is deleted for
  them (tests `tests/test_finish_droppings.py`). Nothing is pushed.
- **Teardown only removes wiring this task added** (`wired` and not `pre_wired`) and, of beacon's backups,
  only a `<file>.beacon-bak` this task's setup made (not in `bak_before`) that is byte for byte its file
  (`redundant_backup`). Any other backup and every `*.beacon-bak.old*` may hold the only copy of Ve's
  content: kept, named ("kept: ... it may hold the only copy"), excluded from every commit
  (`commit_all(exclude=commit_exclude(...))`: `backup_files` + `worktree.untracked_backups` + `kept_backups`, plus droppings and a repo-test task's `tmp/repo-test`), and no path removes a worktree that still holds one, ignored by
  git or not (`worktree_backups`: `backup_files` + `kept_backups` + `worktree.untracked_backups`, i.e. `git ls-files
  --others [--ignored]` `*.beacon-bak*`; `git status` hides ignored files, `git worktree remove` deletes them): the
  merge and `--no-commit` keep it with its branch and name the backups; abandon never removes a worktree (tests `tests/test_backups.py`: `test_finish_keeps_backup_*`, `test_kept_backup_worktree_*`; fake teardown `FAKE_TEARDOWN_BAK`).
- **A resource lock is derived from live jobs, never stored**: a resource (`task new --hold R`, `task hold`) is
  held by an active job of a task that holds it (meta `holds`; `jobs.holds_now`: runner alive by
  `pid_alive(pid, expect=job id)`, or still starting while its starter lives); an ended job, a killed runner, a
  reboot or `needs_orchestrator` hold nothing, so no lock can go stale. EVERY job start (task jobs:
  `orch_tasks.start_task` / `_new_task_job`; single jobs: `cli_jobs._new_job`, holds or not) runs its checks (one
  job per working tree, `max_parallel`, resources) under the start lock `resources.lock()` (an exclusive flock,
  released when its fd closes, on every path) until the new job's meta (with `starter_pid` / `starter_start`) is
  written, so whatever holds that lock sees no job or a job whose meta exists; the job counts as starting while it
  has no runner and its starter lives. `refresh-frozen` relies on it: it holds the same lock from its live-job check
  (`jobs.active_jobs()`, starting included) through the copy, so no job starts while beacon_home changes (tests
  `tests/test_refresh_frozen.py`, `tests/test_start_lock.py`). **Lock order**: the start
  lock, then a file's own flock (`task.lock` / `meta.lock`, `jobs.locked`, innermost: nothing is taken while one
  is held), so no cycle can form. A task may start only when none of its resources is held by a live job AND no
  queued task ahead of it in `resources.arbiter_order` holds any of them (`resources.blockers`: the first waiter
  reserves them, for `task new`, `task continue` and `tick` alike), so the order per resource is the arbiter's
  (FIFO among equals; `arbiter=fifo`: FIFO) and a multi-resource waiter cannot starve; a blocked task is queued
  with the reason, `tick` starts tasks in that order within `max_parallel` (tests `test_resource_fifo_*`,
  `test_arbiter_*`). Waiting alone is not a tick signal. Plans hold nothing.
  `task hold --clear` leaves lab access as it is, and lab tools without a lab hold still count (`claims`); `--clear --no-lab`
  gives the access back too (`orch_labback`).
  Scheduling only: a worker can still
  call a lab tool it did not declare.
- **Single writer per file** (job: CLI at creation then the runner; `runner.pid` CLI; `child.pid`
  runner). Writes are atomic (`write_json`); every read-modify-write of `task.json` / `meta.json` (`Task.update`,
  `add_job`, `Job.update`) holds that file's flock, so concurrent writers never drop each other's fields. Detached for real: `start_new_session`, no inherited pipes.
- **beacon_home never reaches the worker's environment**: `beacon watch` starts through
  `runner.BEACON_BOOT` (beacon_home on `sys.path` inside the process), not `-m beacon` with
  `PYTHONPATH`. PYTHONPATH is inherited by claude and every MCP server it starts; with it, a
  user-scope `python3 -m labhand.mcp_server` imported the labhand copy inside beacon_home (no hosts).
  `beacon_env` (PYTHONPATH=beacon_home) is only for the short steps that start no claude.
- **Never `--bare`** (no subscription login, no project hooks = no beacon). `auto` is the default
  permission mode; anything else is Ve's explicit choice.
- **Model API only by choice** (`billing.py`): beacon's model budgets stay 0 unless the user sets them and the
  orchestrator plays beacon's lighthouse / decider / classifier (BEACON_API_KEY / _FILE never reach anything). No
  inherited API key reaches a worker, a pane or a helper (`termlaunch.API_KEYS` stripped everywhere); only a worker
  job or an Eureka pane whose billing is api (config `api_billing`, `--billing api`) bills it: through `apiKeyHelper` in its
  `--settings` (a job on Linux: its relay's token, never the key; else the read command), never the key in an env. Never orchestrator panes 0-6, never untrusted /
  Mast / lab / `--chrome` work (refused, or the subscription with the reason).
- **`--model local` reaches a loopback address only** (`localmodel.py`): the runner sets address and token (the word
  `local`) from the config, never from the caller's environment; no key or login token reaches such a worker; never a
  default, never a review.
- **`task finish --no-commit` creates no commit and no merge**, in either mode, and discards nothing: a
  worktree task keeps its worktree and branch when they hold work (an uncommitted change, tracked or
  untracked, links excluded, a commit of the branch's own, or a backup, ignored or not); a clean one is removed with its branch
  (`worktree.remove_clean`: `git worktree remove` without `--force` re-checks it is clean).
- **A refused finish changes nothing**: every check that can refuse (`can_merge`, `dirty_at_start`,
  `checkout_refusal`) runs before teardown, unlinking or committing (only `finish_error` is recorded).
- **Main comes into a worktree by ccbridge** (`task join-main`, `joinmerge.py`; in the box `.git` is read-only): under the start
  lock, never while a job runs or the queue has the task. Only paths git calls unmerged are staged after the worker, and
  only in `merge enqueue`, after `refusal` (part of `finish_checks`) found no marker line beyond those both sides brought.
  git on a tree a boxed worker wrote goes through `gitsafe.argv`: a new git call on a worktree must too. Tests
  `tests/test_join_main.py` (killed before each git call), `test_join_main_box.py` (a real box up to main), `test_join_main_safe.py` (planted programs).
- **A repo with the merge queue on gets only tested trees on main** (`merge_queue: {"<repo name>": true}`, off by
  default): `task finish` with commit is refused there (`finish_checks`) unless the queue's runner calls it
  (`finish_prepare(queued=True)`) or `--no-queue --why` (noted in progress.md); `--no-commit` is unaffected. The
  runner (one per repo: `runner.lock`) tests the merge of the tasks' own finish commits and moves main only by one
  fast-forward to that tested commit, after its gate (main still the base, no refusal, branches and worktrees as
  prepared, tree = tested tree); any failure leaves main unchanged and re-tests the rest (`RETESTS` in a row: the
  tasks fail). Tests `tests/test_merge_queue.py` (`mq`, `TestMQRound2`).
- **A ledger op that runs a verify command is never cut off before it**: `propose` gets the run's `verify_timeout` + a margin, never a fixed limit; a timeout names the op and the limit, never the bare "could not run beacon's python", and kills the helper, its process group, every descendant still linked by ppid (also one in a session / process group of its own: beacon runs the verify with `start_new_session`) and every process of this user whose environment carries the helper's kill tag, re-parented ones included; each identity-checked (pid + start time) before any kill, anything stopped and then dropped resumed, a reaped helper never signalled. Residual: a process that re-parented to pid 1 before the timeout AND whose environment is not visible (it cleared it) is not found; pid reuse within lstart's one second is not told apart (tests `test_ledger_orphan_*`, `*_r2_f1/2/3_*`). Its advice names commands that exist (`ccbridge config TASK verify_timeout=…`, `ccbridge verify`).
- **A verify the orchestrator sets must fail on the current code**: `problem add --verify` / `problem set-verify` run it
  once first, as beacon will (`sh -c`, the run's own `Ledger.workdir()` asked through the helper, never ccbridge's recorded
  cwd; the run's `verify_timeout`, its process tree killed on timeout (`_kill_group`), output tail kept; `check_env`: a task
  gets the worker's environment (`runner.child_env()` + beacon watch's + the MCP config's env block), a plan the helper's
  (`ledgerio.helper_env`), each apart from the check's own `CCBRIDGE_KILL_TAG`); exit 0 is refused before anything is written unless `--allow-passing`. Refusals that need no
  verify run (unknown / done / abandoned problem, a duplicate title by beacon's `_norm_title`) come before it. A review round's findings become
  NEW problems this way (reopened ones keep a verify that already passes on the old code). `task new` lints its
  checklist the same way (`orch_vlint`: every `verify:` on the base, before anything exists; `--allow-passing P<n>`).
- **A job lost to a restart (or cut by the shutdown: `interrupted`, no stop asked) resumes at most once per loss** (`recover`): claimed under the task's flock before the start (`task.json.recover`), logged in `decisions.md` with trigger `auto: lost-after-restart`, the start goes through `continue_task` (start lock, `max_parallel`, one job per tree); a job lost again after its automatic resume is capped (`recover_max_in_row`), never resumed in a loop; an unknown `boot_ts` decides nothing; the boot's hold is termrestore's (one hold per boot). Tests: `test_recover_pass.py`, `test_restart_sim.py`, `test_recover_interrupted.py`.
- **Automatic actions are claimed once and decide nothing a human check owns** (`orch_auto`, config `auto_round`, off
  by default): only orchestrator processes run them (`tick` / `watch`, guarded by `refuse_inside_worker`, and the
  commands they call guard again); each item is claimed under its task.json flock before acting (`auto_review`,
  `auto_continue` per job end); they never verify, accept or reject a candidate (REQ-16 C4); every `continue`, manual or
  automatic, is logged in decisions.md with its trigger (`orch_trigger`).
- **Plans never touch a checkout** (no worktree, wiring or commit) and never count as open tasks on a
  repo.
- **A plan adopted from an orphan refuses its old owner's writes.** Once the plan has `adopted` (`plan adopt`, only
  by an orchestrator of the plan's repo, only while the plan is orphaned: `orch_owner.orphaned`, or by the pane its owner
  offered it to: `plan handoff --mine`), every write op on the
  plan or its tasks (task continue / finish / abandon / note / hold / ask-ve, answer, verify, accept, reject, pick,
  reopen, lead, problem add / set-verify, plan ops, `task new --plan`) by anyone but its owner is refused with one line
  and changes nothing (`orch_adopt.guard` in `cli.main`, before the handler). A plain shell (`unknown`) is not refused on its own person's plans;
  an identity stays an address, the worker guard stays `refuse_inside_worker`. Automatic rounds (`tick`'s
  `auto_round`) call the library directly and are not refused. Tests `tests/test_adopt_plan.py`.
- **Nobody acts on another person's plan or task**, a plain shell included (`orch_person.guard`, and `orch_person.refuse` in
  adopt, handoff, enqueue, dequeue, `plan next`, a start or continue): exit 2, nothing written. Reading is open. Another person's owner is never called an
  orphan; the plan moves only by `plan give`. Every round by rule (`tick`, `watch`, next step, auto round, small path, waiting
  REQs, recovery, the drain after a pause) skips what is not `orch_person.mine`: a new round needs that check too. A name is taken apart and
  written by `orch_ident` alone. Tests `tests/test_orch_person.py`.
- **The reader session** (`ccbridge reader`, `reader.py`): what it reads is untrusted, so what it is started with is the wall. `--restricted`, the tools
  WebSearch and WebFetch only, `dontAsk`, no settings source, hook, skill or MCP server, a new empty folder, an environment that is a list of what may go
  in (no key, no login token), the ticket on stdin, limits that are constants. Its first event must confirm tools, MCP servers and billing, else it is
  ended. A request is judged in two classes (`reader_text.judge`, `local_page`, `holds_account`). Sure ends the run (the request may have gone out): an own
  name, the account's mail address, a secret, a page of this machine or a private network. Doubtful is only noted in the output, by number and kind: any
  other mail address, home path, private host name or network address; no list of exceptions could be complete, and a wrong hit would end a paid run.
  With `--out`, stdout has only the path and the number of faults: their reasons quote the session. Two things are not in our hands: Claude Code itself
  tells the model the account's mail address (no switch; `reader_text.holds_account` looks for it in requests and the answer, an unusual encoding passes:
  docs/ROLES.md), and `--max-budget-usd` can be overshot by a turn. The ticket check refuses in doubt; the answer check looks
  at the form, never at the facts. Tests `tests/test_reader_start.py`, `tests/test_reader_text.py`.
- **`ccbridge log` and `ccbridge read` are the commands a worker may run.** (And `ccbridge find`, below.) `ccbridge log` goes past `refuse_inside_worker()` (`cli_log.cmd_log` calls no
  guard; `eureka_role.gate` treats `log` like a read): it writes only under `<CCBRIDGE_HOME>/logs/` (`logs.write`,
  under its flock, bounded by `log_max_per_min` / `log_max_day_bytes`; store=on: its own `inbox/<job>/`), `by` is ccbridge's (`logs.writer`, process
  ancestry, never the caller's), and nothing in ccbridge reads those lines as instructions. A `--mast` worker cannot: `mast_sandbox` denies writes to CCBRIDGE_HOME (but the
  worktree) and has no hole for `logs/` (a hole would allow direct edits past `by` and the limits); the command says so and exits 2.
  Tests `tests/test_log_write_cli.py`, `tests/test_log_review_r2.py`.
- **`ccbridge find` reads what the worker can read, prints only lines that stand in a file, writes nothing.** It sees the files git tracks or would add in one tree: the
  caller's own, for a reviewer the tree under review; never a link, a `..` path, a name like a secret. What the model returns is printed only as the
  text of a line that code read again, so an instruction in a file can at most choose among lines of the repository. The model's address comes from
  the runner (the box hides `config.json`), never from the caller of the job, and must be loopback (`localmodel.server`). Untrusted and lab work gets no address and
  is refused by its meta or its dossier; the task is found by the names of all folders above the caller's and the searched one, and by the tasks' `workdir`, so a
  repository inside a worktree is the task's, too. The top level is the nearest folder with `.git`; git naming another one (`core.worktree`) is refused. A worker can set the variable itself: that opens nothing, it shares the machine's network anyway.
  At most four processes of the machine ask at once (`find.seat`, before the first request): each holds a `flock` on one of the folders `find.SEATS`, opened
  to read. They are system folders because the box shows the disk's own (same inode, same lock) and hides ccbridge's home; the kernel frees the lock when the
  process is gone. No queue: the fifth gets "not found" and Haiku; when no lock can be tried, "not found" with the reason, never a request without a place.
  Tests `tests/test_find_cap.py`, `tests/test_find_places.py`, `test_find_time.py`, `test_find_tree.py`, `test_find_worker.py`; measured by `tests/tools/find_test/find_test.py`.
- **`ccbridge read -- X` gives no right the worker lacks.** X is a child: same user, sandbox, environment (plus the mark `CCBRIDGE_READ_TAG`), folder; ccbridge's own commands behind it are
  refused as before (ancestry and kill tag stay). Rules that judge the text of a Bash call, and how each sees X: settings files (project, user, Mast's `BYPASS`)
  and hooks (beacon's guard): `helper_judge` checks them before X starts; the rules given with `--settings` (`worker_sandbox`): each Bash rule begins with `*`, a
  test holds that; Eureka and Overview panes: `read` is not in their tables, so refused as a whole.
  Not seen: `--settings` of a session ccbridge did not start, and a rule inside a script, which no rule sees without the prefix either. Tests `tests/test_helper_read.py`.

### Rules moved from CLAUDE.md
Once moved here word for word to keep CLAUDE.md small; each is now also in the `.claude/rules/<area>.md` of its area.

- **A running Eureka pane never sees worker wiring** (tasks get a worktree, bare `beacon` refused; wired: it waits,
  `req_wiring`); only Ve answers Claude Code's prompts.
- **A Factory warning goes to `tick` and `watch`**; `--req` items hide only while its REQ is open with a pane.
- **A bare `watch` of a factory pane covers that pane's work, not all** (`watch_own`; `--all`: every item): an event
  wakes only the pane it concerns, since each wake is a paid turn. Whatever cannot be read is shown, and a hidden item
  stays on the board and untold, so it prints once it becomes the pane's (`tests/test_watch_own.py`).
- **A `watch` line that needs nobody does not wake a pane** (`watch_sort.TABLE`; no row: it wakes): it is kept on disk
  until one digest shows it, with the next line that wakes or after 30 minutes (`watch_digest`). A line may be quiet only
  while something else ends with a line of its own; the board and Ve's notices do not know the table.
- **Repo delete / forget only move to the Trash** (never `rm`; `termforget`: task history too); refusals compare
  (st_dev, st_ino); the folder rechecked before the move.
- **Plugins**: stdlib, Python 3.12, loaded only from config `plugins`; a core API change bumps `API_VERSION`.
- **A pane is `stopped` only once its host is gone**; a failed `ps` is "could not look", never "gone".
- **A board view reading more of runs.json lists it in `shownNow`**, else delta polls leave it stale.
- **A ledger op running a verify is never cut off before it** (`propose`: `verify_timeout` + margin); a timeout names
  op and limit, kills the helper's tree, identity-checked.

The full short form of rules that `.claude/rules/` (or CLAUDE.md) states with less detail:

- **Workers cannot reach orchestrator commands**: `refuse_inside_worker()` guards all that write or start: a Claude
  Code or kill-tagged process (job, ledger helper, verify) passes only under a known pane's PTY host (pid + start
  time), no tag but its own; no env secret counts. Jobs are found by runner command line / session (`/bin/ps`), never env. Except `ccbridge log` (writes only `~/.ccbridge/logs/`;
  never read as instructions).
- **The board server writes only via `/api/term/*`**, else it is read-only; it listens on this home's private socket alone,
  which only this account reaches. All but the public repo list need a login, header `X-CCB-Login`; scripts `'self'` (CSP). A
  login renews on use; closing its window or `term logout` ends it.
- **Resource locks derive from live jobs, never stored** (store on: rows of `holds` that go with the job's end, `store_holds`); EVERY job start checks under `resources.lock()` until its
  meta is written. Lock order: start lock, a file's own flock. Arbiter: plan priority, aging 30 min, FIFO inside a level
  (`priority_rr`, `fifo`: opt-in).
- **An orchestrator-set verify must fail on current code** (`problem add --verify` / `set-verify` / `task new`'s
  checklist run it first unless `--allow-passing`).
- **Automatic actions** (`auto_round`, off by default) are claimed once under the task's flock and never accept or
  reject a candidate, with one exception: with `next_step=all` a step without a check command that the review of exactly
  this tree says holds (`review_steps.settle`); every `continue` is logged with its trigger in `decisions.md`.
- **Plans never touch a checkout** or count as open tasks. A plan checklist's `decision:` lines never reach beacon
  (stripped; markers in `decisions.json`).
- **Group modules**: an orchestrator function is called as `orchestrator.X` because tests patch it there.

## Claude accounts

`accounts.py` is the only module that reads `CLAUDE_CONFIG_DIR` or builds the path of Claude Code's folder; `test_one_source` finds another one
(deny rules and lists of hidden places are allowed by name). The rules:

- **No state file, no change.** Until the first `account add` nothing is checked or written, and the folder is the one the environment names.
- **The account comes from the repository or the job, never from the caller.** A pane of a second account hands its environment to what it starts, so
  `env_for` sets or removes the variable at every start. `main` is reached as it was at the first `account add` (`main.set`: a path, or null for unset;
  unset stays unset, because with `~/.claude` set Claude Code looks for another `.claude.json`). With a second account
  `CLAUDE_CODE_OAUTH_TOKEN` is removed too: it would sign in every folder as the same account.
- **Not certain means no start.** A state that is damaged or gone while `accounts/` is there, a name that is not there, a missing or open folder, a link
  that is no longer one to its place, a repository that cannot be told, a state of another `version`, a login (or another name that is the account's own) that is a link: `AccountError`,
  and never another account. A plain shell (pane 0) still opens, with a folder that cannot exist and without the token, since the repair is done in a shell. Readers of the conversations use `main_dir`, which answers always.
- **The choice** is kept by `repoid.key` (a worktree and a clone are their repository, a rename keeps it). The first start of a repository writes the default
  down as its own choice; `use --default` first does so for every repository ccbridge knows.
- **Folders.** `<home>/accounts/<name>/` (0700) has links into main's folder for what `LINKED` names, made when main has it and checked at each start.
  The login, `.claude.json`, `backups/`, `sessions/` and caches are its own. ccbridge writes no `settings.json` through a second folder.
- **Whose a record is** is told by the account's id, made at `account add` (`fields`, `owner`, `ident`): a name removed and added again is another account.
  A record that names a second account without an id is nobody's: a new conversation, a fork; such a job does not start. Main's id is `main`.
- **No resume across accounts.** `termsess.start` asks `pane_start`: a stored conversation of another account becomes a new one with the re-arm message.
  Whose it is says `talks` in the state; the pane's `started.json` `account` is a label the pane can write, so it can only make a conversation new.
  An id noted for one account is never another's, whether or not its transcript can be seen: `pane_start` gives a new one, `pane_started` refuses it.
  A resumed job of another account has `fork` in its meta and runs with `--fork-session`. ccbridge never sets an approval of Claude Code's.
- **The box** gets a copy of the access token of the job's own account. The renewal has a lock and a remembered end time per account and runs on that
  account; the notice names the account and its sign-in command. `accounts/`, `accounts.json` and `accounts.lock` are in `box.SECRET_H`.
- **A start and `account remove`.** `pane_started` looks at the account again under `accounts.lock` before the host starts; from the pane's flock, held through
  the whole start, `remove` sees a pane that is starting and refuses. A job is made under the start lock, which `remove` takes.
- **Who.** `add`, `use` and `remove` ask `cli_account.only_ve`: a plain shell outside panes, jobs and sessions, then a word typed on a terminal.
- **Limits.** The panes run as the same user without a box, so the deny rules are best effort, not a wall; an app chat is known only by the name it gives
  itself, and a fully detached process with an empty environment is not recognised by `only_ve`.
- **Live panes follow a `use`** (`termaccount`, in `termrestart`'s round): the account in started.json differs from the choice, by id, so the pane is due, before
  "waits for usage" and behind every guard of a restart, Pause and an open question too. It always gets a new conversation; the handoff's fork runs on the old
  account as `talks` names it, on the new one at the limit. An account that could not start the pane holds it: no restart for any reason, logged once (`kept`).
- **The Chrome notice** (`cli_account.look`): panes start with `--chrome`, and Claude Code shows each account one notice about it before the first message is sent. While
  `term_chrome` is on, an account other than `main` whose `.claude.json` has no true `hasCompletedClaudeInChromeOnboarding` is not ready for a pane; a headless run
  (the handoff's fork, a job) has no screen for it and is not held (`unready(headless=True)`). ccbridge never sets the flag.
- **A pane that never began** (`termsilent`): no hook signal since its host's start. A due account move, and nothing else, restarts it after `BEGAN_S`, when it is certain
  that its host runs, nothing was typed, no older question is open and no transcript is stored; what cannot be read holds it. Its handoff.md is given again only when the
  message made from it has the digest in this start's started.json (`first`). `TOLD_S` after a start with ccbridge's own message (`own_turn`) it is an item of
  `termidle.stuck` and of Home's "Needs you", of the panes in the reader's own home; nothing is stored, so the item ends with the first signal, the pane or its restart.
- **A usage limit is one account's** (`accountlimit`). A pane counts for the account its started.json names only while that is its repository's choice, else for
  nobody. A waiting job holds back starts on its own account (its meta; none: `main`); a start counts for the account its repository has now.
- **`use` frees what only waits.** The only stop follows Ve's own `use`, of the jobs named before the typed word: beacon's record says the limit now, the event is
  younger than the job, looked at again under the job's lock. Not in a pause or Stop all, not when the new account could not start.
- **A wait that ended** (`accountended`): beacon ends a job whose reset is more than 6 hours away. Its task goes on by the same `use`, with nothing stopped, looked at
  once more right before the start and claimed on the task, so two presses start one job. It counts until the reset named, else a day, and never after a later proof
  (a good turn, a probe, a later job that worked to its end, `done` or `needs_human`).

- **The app's change** (`webterm_accounts`, `/api/term/accounts`) is the same function as the command's, `cli_account.switch`. A login may do it only with the mark
  `accounts` in its record. Only the window asks for it (`deskapp.mint`), and only when the strict check held as its process began (`deskapp.is_ve`: later its starter
  is gone) and holds still. `start_window` hands on what it saw itself (`NOT_VE`), which can only deny. A login of `app dial`, of `eureka_pane`, with a `ttl`,
  or without the mark reads and is refused at POST (403).
- **What the page sends** is what it showed: the account's id (a name used again is refused) and the ids of the waiting jobs. Repositories are keys of the Terminal's list, never paths.
- **The preview** asks for each pane's own folder whether the account can start there (`held`), as `termaccount.look` does later. A freed task that is only queued is a note, never counted as continued.
- **What a restart does to the conversation**: before it `termaccount.moves` (the questions of both pages), after it started.json's `talk`, only of a file that this start wrote (`termrecord.stamp`).
- **The email** is read for the GET's answer alone: in no file, log, event, error or other answer.

Tests: `tests/test_accounts.py`, `tests/test_account_panes.py`, `tests/test_account_notice.py`, `tests/test_account_limits.py`, `tests/test_web_accounts.py`.

## API billing: share and limit

`apiday.py` (Ve, 25 Dec 2026: half of the work on the API, 50 USD a day). The switch stays config `api_billing`.

- **What pays.** The monthly credit of a Claude plan (Max, Ultra, Team) pays for the headless jobs: `claude -p` with a key of the Console
  organization that is linked to the plan. It does not pay for interactive Claude Code, so not for an Eureka pane on the API. It does not
  roll over. When it is used up the API stops, unless the organization has bought credit or has auto-reload on: then that money is spent,
  up to the day limit, and ccbridge cannot tell the difference.
- **Share** (`api_share`, 0-100, default 100). A new task nobody named a billing for bills the API when that keeps the API's
  part of the local day's eligible new tasks at or below the share (50: the second, the fourth ...). Chosen in `create_task`
  under the lock it holds, counted in `~/.ccbridge/api_share.json`, written into task.json (`billing`, `billing_why` =
  `share`) and kept for all its jobs: another account loses the prompt cache. A creation that fails gives its place back
  (`share_place`). `task continue --model local` is refused only for a billing somebody named. Reviews count. Neither chosen nor counted: a named
  `--billing`, and work that never bills the API (`billing.barred`: untrusted, Mast, lab, a lab hold, Chrome, `--model local`, a
  review of untrusted work; the box bars nothing, see the relay below). `api_billing=false` ends what
  the share began. Single jobs and Eureka panes without a choice of their own bill the API only at a share of 100.
- **Limit** (`api_day_usd_max`, default 50; 0: never the API). Under the start lock a job that would bill the API reserves its
  ceiling (`api_job_usd_max`, default 10; meta `api_day`, `api_reserved_usd`): today's costs + the ceilings of live jobs + its
  own must fit, else it bills the subscription (`billing_why` `day limit reached: subscription`). A named `--billing api` too. At
  its end its real cost (`api_usd`) replaces the reservation. A lost or killed job keeps the larger of its measured cost and what
  its guard last saw (`api_live_usd`); with neither, the whole ceiling. A job counts on the day it started. A model
  without a price counts at the table's highest. **Not counted: an Eureka pane on the API** (it is no job); 0 stops it too.
- **Ceiling.** `Guard` measures the job's cost every 5 s and ends it at the ceiling (SIGINT, after 20 s SIGTERM, then SIGKILL); six looks in a
  row that fail, or ten minutes without any usage to read, end it as well. The job is `ended`, not failed; its task is queued again on the
  subscription (`go_on`), same worktree and ledger, noted in decisions.md. It happens once: from then on the task bills the subscription.
  Store on: a runner may not write its task, so the next `tick` queues it (`look`, before any rule looks at the task; once per job, meta
  `api_went_on`); until then the board shows it as a task whose job ended.
  On Linux the cost is the larger of this measure and the relay's own count, and the relay lets no new request through from the
  ceiling on (402, which Claude Code does not try again).
- **When the API refuses the account** (`api_rest.py`, 26 Dec 2026; Linux only: the relay hears it). Four kinds: the credit is used up (400
  with Anthropic's sentence, 402), a spend limit is reached (one set in the Claude Console for the organization or the workspace: 400 with the
  sentence; the usage tier's for a month: 429 with `error.details.error_code` `enforced_spend_limit_reached`, any other 429 is an ordinary one), the key is not valid or expired (401), the key has no right or no workspace (403, 400 with the sentence).
  Matched by status, error type, `error_code` and the beginning of the sentence (`api_relay_bill.refusal`), never by a text a request can put there; any other
  error changes nothing. The job ends as at its ceiling, with its own `billing_why`, and its task goes on with the subscription; what it
  cost counts for the day. The API then rests (`api_rest.json`, one record for this ccbridge home): the share and queued jobs take the subscription.
  - Credit or spend limit: after 24 hours one job tries again. Refused: another 24 hours; a 200: the rest is over.
  - Key: until `ccbridge apikey set` stores one; one `needs-ve` line in the log says so.
  - `ccbridge apikey set` and `ccbridge config api_billing=true` end every rest. A named `--billing api` is tried all the same, after a line
    that says what is known. `ccbridge apikey status`, the board and doctor show the rest in one sentence.
- **What can still go over.** About one request. The relay lets a new one pass only while what is spent, the most that those
  under way can still cost and the most that it can cost itself fit under the ceiling; with none under way it passes as long as the
  ceiling is not reached. Computed, not measured, for Opus 5.6: a request on a cached context of 150k tokens with 16k tokens of answer
  costs about $0.35; one that writes 200k tokens of context anew and answers with 32k about $2.24. So a job goes over by at most about
  $2.24 with a request of the second kind, however many subagents it has. That "most" is an estimate: 4 bytes a token until the answer
  names its real input. Text with more tokens than that, a document given by its address, searches, an advisor or a compaction
  can cost more than was held for them; what they did cost counts from the answer on. The day passes its limit only when jobs reach
  their ceilings with no room left: at the defaults at most five at a time, so one dear request in each makes about $11 over $50.
  Whatever a job went over counts against the next one's room.
- **When a runner dies**, its guard is gone, so its child must not work on. The kernel sends the child SIGINT at that
  moment (`apiday.bound`, `PR_SET_PDEATHSIG`): it ends as at a stop. Whoever is still there is ended by the next `tick`, the step
  after a pause or the next job start (`end_orphans`: the child by recorded pid and start, the rest by the job's kill tag; SIGINT,
  after 5 s SIGKILL). Nothing new can be spent meanwhile: the relay ends with the runner, and every request under way with it.
- A job stopped by hand in the seconds of its ceiling is a stopped job: continued, it starts again on the API with a new ceiling;
  the day limit still holds.
- **Store on** the day's jobs are one question to the table (`of_days`): everybody's, a hidden task's and those of another machine too. No
  answer: no job starts. The start lock is one machine's, so two machines that start at the same moment could both take the last room.
- **Usage limit.** `tick` holds a queued task only behind a live job that waits for a usage limit on the same account (`Walls`): a task
  whose next job bills the API starts while the subscription waits for its reset. The step after a pause (`pause_step._drain`)
  follows the same rule. The automatic rounds (`next_step`, `auto_round`, the short path) wait behind a job on either account.

## The relay of an API job

Linux, with the box and without it (`api_relay.py`, `api_relay_server.py`, `api_relay_bill.py`; 26 Dec 2026). The key stays with a process beside the job's
runner; the worker has a token that ends with the job.

- **Start.** `billing.helper_meta` starts the relay before the child. The server makes itself unreadable (`PR_SET_DUMPABLE` 0: no
  `/proc/<pid>/mem` or `environ` for the user's other processes), decrypts the key, and makes in the folder
  `<CCBRIDGE_HOME>/api-<pid>-<start>-<random>` (0700; in the box read-only, a mount of its own) the token and a unix socket: no port,
  so no other user and no other box reaches it.
- **The child** gets the socket as `ANTHROPIC_UNIX_SOCKET`, `ANTHROPIC_BASE_URL=http://localhost`,
  `_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL=1`, and `cat <token file>` as `apiKeyHelper`. Without the last variable Claude Code takes the
  address for a foreign gateway and leaves out five beta values; with it, two differ from a direct connection.
- **What passes.** With the token: `POST` to `/v1/messages` and `/v1/messages/count_tokens`, to `api.anthropic.com` alone, over TLS with
  certificate checks; no redirect is followed, no proxy variable counts. Without it: 401. Headers with a login or a key are dropped, the
  real key is set. Answers go back piece by piece. Nothing of a request, an answer, the key or the token is logged.
- **Ceiling.** Each answer is priced as it passes, with `usage.iterations` (advisor, compaction), which the counts on top leave out; a
  stream that broke off by its length. An answer that is no stream is read to its end and priced also when its client has gone; if
  the client went before the first byte, its whole `max_tokens` counts, at the price of the speed and place it asked for. At the ceiling: 402 for every new request. The guard ends the
  job too when its relay is gone.
- **Room.** A request under way holds the most it can cost: its body (4 bytes a token, an image 5,000 tokens) at the price of a 1-hour
  cache write, and its `max_tokens`; from the first event of its answer the real input. One without room waits up to 60 s
  (`WAIT_S`), then gets a 429, which is to be tried again. First come, first served: a later request waits behind one that waits, also when there is
  room for it; after a 429 the place is kept 15 s (`BACK_S`) for the next try, known by the same body. So close to its ceiling a job with many subagents gets slower, not ended.
- **End.** With the job (`_end_sweep`), or by the end of the server's stdin when the runner is killed: every request under way, socket and
  token go. A folder that stayed because both were killed is removed at the next start; its token opens nothing.
- **It does not start** (no key, an old systemd, a path too long for a socket, any other error): the job runs on the subscription, the
  reason in `billing_why`.
- **What the worker can still do.** Use its token by hand for such requests, while its job lives and below its ceiling: they cost as
  the job's own. Without the box a program of the same user can also read another job's token, and decrypt the stored key.
- **Two names are not documented for users:** `ANTHROPIC_UNIX_SOCKET` and `_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL`, tried with
  Claude Code 2.1.358. When an update drops the second, jobs go on without those beta values. When it drops the first, requests go to
  port 80 of this machine, where normally nothing listens: the job fails, a clear end, and does not change to the subscription by
  itself (`ccbridge config api_billing=false`, or `task continue --billing subscription`). What it would send there
  are its prompts and the job's token: never the key, and no login, which Claude Code does not use while an `apiKeyHelper` is set.
- **Not used:** a copy of the key in the box (it does not end by itself, and a worker has a network); a port on `127.0.0.1` (every program
  of the machine reaches it).

## Linux

What a process is comes from `ps` and `/proc`
(`procenv.py`, `bootinfo.py`; a process's start in a watch round: `watch_round.kernel_start`, btime + start ticks, which is
how `ps` computes `lstart`). File times move in steps of 4-10 ms there, so an equal mtime alone does not say "unchanged"
(`logread._sig`). A REQ background run is
sandboxed by bubblewrap (`reqbg_bwrap`) and refused without it (fail closed). Delete and forget use the freedesktop.org home Trash (`termforget.linux_trash`:
a rename, never copy and remove); `termguard` also refuses a folder that holds that Trash, and any folder directly
under `/home`. An orphan's parent is pid 1 or the user's own `systemd --user` (`procenv.adopters`), which also is the
parent of the whole login session: Stop all and pause climb from a kill-tagged process only through tagged ones
(`procenv.top`), and take the tree only when the parent of its top is one of those two. The sweep after a job kills an
orphan for its folder only when that process surely has no environment, or has the job's kill tag (`jobstray`); there the
parent can also be any other child subreaper, the one that took the job's runner (meta `adopter`, `jobkill.adopter`; looked up again while
the runner watches and when it sweeps). While that one lives the runner notes its strays (meta `adopter_held`: the job's) and the
children of its ancestors (meta `adopter_above`, `adopter_others`: not the job's). Once it is dead, a sweep kills only the former; a
look-alike under one of the ancestors is listed and left alive. When the runner itself was passed on, its new parent is the adopter, and
only its children in `adopter_others` are spared (rule: `jobkill`, module docstring). A daemon in the folder of another running job
inside this job's folder is left to that job's sweep (Linux), if that one can see it by its parent (`jobstray._seen`). "Started during the job" goes by `ps`
alone, never by the wall clock: Linux's `ps` shows a start up to a second early, so the runner notes its own (meta
`runner_start`). Each look of the sweep kills what it knows first and looks for orphans after that; two looks in a row that find nothing
end it. One it found but did not kill stays noted until it is killed or a `ps` that worked no longer shows it: it is tried again, and
however the looks end (at most `LOOKS`; a look whose `ps` failed sees nothing) the log names it (`LEFT`, meta `stray`). A terminal or
editor the user opened there stays; one under a system path gets only a line in the job's runner.log. The
app's window starts without kill tags and session wiring (`deskapp.clean_env`). `doctor` names each missing piece with its command (`cli_admin.linux_rows`).

**The board's service** (`autostart_linux`). `autostart install` writes `~/.config/systemd/user/ccbridge-board.service` (0644,
atomic), then `daemon-reload`, `enable`, `restart` (which waits for `serve`; a failure is exit 1). The unit runs `<this checkout>/bin/ccbridge
serve` with PATH (`agent_path`), CCBRIDGE_HOME when set (resolved) and `CCBRIDGE_BOARD_UNIT`, the mark of the service's own run
(`under_service`, taken out of the server's environment). The choice:
- `Type=oneshot` + `RemainAfterExit=yes`: `serve` detaches the server and exits. `simple` would count the service as ended
  then, `forking` would tie its state to the server's pid, which `ensure_server` owns. The control group stays the service's.
- `KillMode=process`: a new session does not leave the control group, so the default (`control-group`) would kill the server
  and every pane at each `restart`. - `Restart=no` (no KeepAlive), `StartLimitIntervalSec=0` (merges in quick succession).
- `OOMPolicy=continue`: a kernel OOM kill inside the group does not stop the service. It says nothing to `systemd-oomd`, which
  SIGKILLs a whole control group (board, panes and, with `job_units` off, jobs share this one): `ManagedOOMPreference=avoid` makes it a last
  resort (`omit` would exempt even a runaway pane).
- `WantedBy=default.target`: the first login, or boot with lingering. `linger()` only reads `loginctl show-user UID -p Linger`.
  Without lingering logind stops the user's systemd after the last logout (`UserStopDelaySec`, 10 s), and with it the
  server, panes and jobs: `linger()`'s words say so.
A path is written quoted, `%` doubled, the program behind `:` (no `$` replaced); a control character, or a quote or
backslash in the program's path (systemd refuses it), refuses the install (exit 2).
`boardserver.agent_target` reads the unit back (`autostart_linux.read_unit`) and checks checkout, home, runs folder and whether it
is loaded; the start step is `systemctl --user restart --no-block`, and `"by": "systemd"` in the socket's record means "by the
service". A machine's shutdown ends the server and panes with the user's systemd
(SIGKILL); the records restore them as after any reboot. Measured with systemd 259 as a private `--user` instance (own home, runtime
folder and control group, a stand-in for `serve`): the detached process survived `restart`, 8 restarts in a row and `uninstall`,
stayed in the service's group, and a new instance started it with no call. Not yet seen: a real reboot.

**The store's backup** (`store_backup`, `store_older`, `store_drill`, `autostart_timers`; what and why: `docs/design/STORE.md` 8).
- **Nothing looks at Docker before the first `store backup`**: `H/store/backup.json` is the sign. All that changes something holds
  `H/store/backup.lock`, for minutes, so it is not `jobs.locked`.
- **Barman never sees `data/`.** Its mounts are `run/`, its folder and `barman.pass` (read-only). The container's `run.sh` writes the password into
  libpq's file in memory; no argument and no environment holds it. A mount that is not there is an error, never a new folder: the disk may be unmounted.
- **The image's tag is a hash** of `deploy/postgres/barman/*` and the user id. Another ccbridge makes another image, so the drill too brings the
  container up to date first (`follow`), and its own `docker run` never pulls.
- **A lost slot is read before the container starts**, because its start would make a missing one itself and hide the gap; the drill refuses then.
  `"gap"` is in `backup.json` before the slot is dropped, and goes only after the full copy and the event. A slot that is there is kept:
  the run fails with the cause from the container's own log, where `barman.conf` sends what the receiver says. It is dropped only when the server
  said during this very wait that it can never give the piece Barman's copy ends with (`NEVER`); an earlier complaint may be repaired by now.
  A slot counts as followed after two looks in a row: a receiver that is refused holds it for a moment too.
- **A folder that is ahead of the server is refused for good** (`store_older`): an old copy of the server's files was put back, or a restore undone.
  Later the server's log passes the folder's, Barman is taken again and all looks well, but copies made then cannot be restored. So `look` runs before
  each backup and drill, and after a copy: what Barman's container logged since the last look, pieces in `errors/*.duplicate` (a name Barman had, with
  other content: with nothing in `streaming/` it asks from its slot and is never refused), and the newest whole piece in the folder against the
  server's own of that name. `"older"` in `backup.json` keeps the folder with the ids of its copies then, and it is refused while one of them is there: a disk that is away looks
  like a folder emptied by hand, so a missing folder forgets nothing. (Without any copy the id is `*`: refused while anything is in it; forgotten by `begin`
  when Barman is about to start in it, emptied: what Barman makes from then on is new. A file `store/refused-older-server` beside its content refuses
  it again when only its disk was away then. A folder that is known already and empty gets no new sign from a complaint read a second time. If its disk was away when it was refused, the id is `gone`: refused
  even when empty, until `back`, at the start of a backup, has seen its copies.) `catalogue` raises when a copy's file cannot be read, or has no `status` line: taken for no copy,
  a gap would pass for a first begin; only `check` and `doctor` leave it out. Barman is stopped only when the folder is the one it has. `"looked"` stays when the container's log could not be read. A piece that cannot be
  read is an error for the folder asked for (`check`: the row `files`), and does not matter in one that is only being left. `store check` only looks. Not seen: Barman away until the server had passed,
  then started by hand and the server's piece removed, all before the next `store backup`. A server in a newer timeline than the newest base backup was restored (`restored`): begun anew, the gap told.
- **`_fit` judges the folder first**: apart from the stack and `H/store` (also `<folder>-drill`, which the drill removes), and its copies still there.
- **The drill's moment** is one transaction with `SHARE ... NOWAIT` on all tables: counts and restore point are the same state, and it waits for no
  writer. Its result is in `backup.json` for `doctor`.
- **The drill never makes Barman write into the read-only copy**: `restore` runs with `--skip-archive-wal` (a waiting piece of the log is read from
  `streaming/`), and Barman's list of the log is checked in the live container under Barman's lock (`_listed`), never while it is rewritten.
- **The timers** run `store <command> --timer`: a failure becomes a `needs-ve` event (`by_timer`; the drill writes its own).

**A job's own unit** (`jobunit`; config `job_units=on`, default off). `jobs.spawn_runner` starts the runner by `systemd-run --user`
as `ccb-job-<job id>.service` in `ccb-jobs.slice` instead of a double fork in the starter's control group. Command line,
environment, folder, umask, session, output, files and the limit of open files (a unit's own: 1024) of the runner are the same either way.
- **Nothing secret on the way.** `systemd-run --setenv` would show in `systemctl show`. Command, environment, folder and umask go in a
  file `$XDG_RUNTIME_DIR/ccbridge-jobs/<id>.<random>` (0600 in 0700, in memory). The unit's one line of Python (`_BOOT`) removes it,
  writes runner.pid and becomes the runner.
- **One runner.** Whoever removes that file starts the job. When `systemd-run` fails or does not answer in `WAIT_S`, the starter
  removes it and starts the old way, with one line in runner.log; when it is gone already, the unit has the job.
  A starter that was killed before any unit began leaves its file: the next start in a unit removes files older than `STALE_S` (10 min).
  Also the old way: not Linux, no cgroup v2, no lingering (the last logout would end the user's systemd and every unit).
- **Which unit.** The runner reads its own control group and notes `unit` and `unit_cgroup` = [path, inode] in meta. Every reader goes by
  these, never by a pattern or the slice: other homes have live jobs under the same systemd. A taken name gets `.2` to `.9`.
  A later unit of the same name has another inode, so it is never this job's.
- **Properties.** `OOMPolicy=continue`: the default ends the whole unit when the kernel kills one child for memory.
  `KillMode=control-group`, `KillSignal=SIGKILL`: when the runner ends or is killed, systemd ends all that is left; `jobs.stop` asked politely
  before that. After a shutdown the job is `lost` as ever and `recover` resumes it. `--collect`: no failed unit stays.
- **Stop.** `jobs.stop` (also Stop all, Restart all) does all its steps as ever; then `finish` gives the runner 10 s to record the end and
  runs `systemctl stop` for the unit when it is still that run. A runner that hung cannot record: `finish` writes `stopped`.
- **What must outlive it.** The broker's server of `ccbridge test` cleans up after its runner, so it may not die with it: `Broker.start` in a
  job's unit starts it by `systemd-run --scope` as `ccb-test-<runner's pid>-<random>.scope` in the same slice (a child of the runner all the
  same). It ends by its pipe, and the scope with it. No scope within 10 s (`SCOPE_S`): it runs in the unit, runner.log says so, and after
  a hard kill of the unit `ccbridge cleanup` or the next run removes what is left. Tests: `tests/test_broker_units.py`;
  with the box on too, and both switches changing while a job runs (it keeps what it started with): `tests/test_box_units.py`.
- **Strays.** The runner's sweep at the end and that of `jobs.stop` take all in the unit but the runner and its helpers, also a daemon that
  shed session, environment and folder. The stop's must: a daemon that holds the worker's stdout keeps the runner reading, and `finish`
  would end it before it recorded answer and cost.
  A process in some job's unit is no stray of another job. The search by tag and folder stays, for the old way and for what left the unit.
- **The box.** A worker in the box has no `/run`, so no bus: it can start or stop no unit, nor leave its control group (tested). **With the
  box off it can**, as any program of this user: `systemd-run --user` starts a program outside the job, which its stop does not find
  unless it kept the kill tag or works in the job's folder; and it can stop other units.
`doctor` ("job units") says whether units are used, why not, and whether lingering is on. Tests: `tests/test_job_units.py` on a private
`systemd --user` in a delegated scope of its own; skipped with a reason where there is none. Not yet seen: a real reboot.

**Notices** (`termnotify.notify_send`): `notify-send --app-name=ccbridge -- ccbridge TEXT`, only when it is on PATH and a session
bus accepts a connection (`bus`: DBUS_SESSION_BUS_ADDRESS, else `$XDG_RUNTIME_DIR/bus`). TEXT has markup and backslashes
escaped: notify-send undoes `\074`, a desktop reads `<b>`. Tests `tests/test_linux_notify.py`.

Tests: `tests/run_linux.sh [--platform linux/arm64|linux/amd64] [--memory 1500m] [--cpus 2] [pytest args]` runs this
tree's core tests in a Kali container, as a normal user, on a copy (the checkout is never written): tracked files, and
untracked ones only with a source file's ending; nothing named like a key, token or env file.
`--platform linux/amd64` on an ARM64 machine is emulated: only there the image's `ps` leaves out the emulator's path, which
else stands first in every command line (`tests/run_linux.Dockerfile`). x86-64 was run only so: the process, pane host,
pane restart, board server and job tests (20 Dec 2026), not the whole suite and not on a real x86-64 machine.
Tests of panes, the board, jobs, locks, git and the merge queue are never skipped. `run_sandbox` / `linux_sandbox`
(`tests/run_sandbox.py`) skip a real background run on Linux only where bubblewrap cannot run, with its reason.
Live on a Kali desktop (20 Dec 2026, ARM64 VM, Xfce on a virtual screen, not logged in at the screen, a real
`systemd --user`, the suite's fake Claude Code, no plugins): a job's stray adopted by `systemd --user` was killed at the
job's end, by `stop` and by `stop-all --yes`; programs without a kill tag that were open in the repository (Firefox,
Chromium, which overwrites its environment, mousepad, qterminal with its children) kept pid and start time through all
three; `gio trash --restore` put a deleted repo back; a repo on a tmpfs was refused and unchanged. Not seen: a GitHub clone, a Claude login, a real x86-64 machine.
Missing in the container (20 Dec 2026, ARM64): a disk that ignores case (22), Google Chrome (3), beacon's checkout (3), a file's birth
time (1).

## The user's real screen beside the box

`realscreen.py` starts labhand's `--real-only` server outside the worker's box; the worker's box has the folder of its relay's socket and no socket of
the user's session. What the server is held by is `real_seal.py`: no new privileges, a seccomp filter that leaves unix sockets only, limits on memory,
open files and core dumps, a short fixed environment, no inherited file, death with the runner, a size for each request (a longer one ends its
session, after `GRACE_S` also when the server does not end by itself). Its command comes from
`desk.look()` alone. It does not start without the filter, nor when the worker's box could write its code or its
socket's folder, or a link on the way to them: each session starts the server anew by the same path, and a link of the worker could then lead elsewhere.
`exposed` looks for that code where Python does (`code_paths`): each line of the environment's `.pth` files, whether its folder is there yet or not, `..`
taken as Python and as the kernel take it; the folders in the finder of setuptools' editable installs; in all these folders, also below a linked one, the
links Python can import by. Any other `import` line in a `.pth` file, but setuptools' and virtualenv's for `distutils`, refuses the start, and the
reason names the file. What a module of the environment computes when it is loaded is trusted, as the server's own code is: the worker can write neither.

**Known limits.** The worker's box has a `/run` and `/tmp` of its own but shares the host's process and network namespaces: a
worker reads the process list with arguments and the names of abstract sockets, the X server's among them (measured on x86-64,
2026-12-30). A connection to such a socket made outside the box is refused by a Landlock scope (Linux 6.12, `box_seal.py`;
`tests/test_box_wall.py::test_no_socket_outside_accepts` covers every listening socket of the machine). The server is no box,
because labhand's guard reads `/proc/PID/exe` of the user's programs to know a terminal or a password manager, and the
kernel refuses that from another user namespace and under Landlock (measured on Linux 7.0, x86-64): every window would be refused.

- **Files are not hidden from the server's process**: the user's home, labhand's settings and keys and the worker's tree are readable to it, and
  writable as far as the user may.
- **Any unix socket of the user can be reached by it**, not only the session bus and the accessibility bus. An internet socket cannot be opened, but a
  program behind such a socket may have the network.
- **A worker with the flag and the hold is not contained for what can be clicked**: an application open on the screen does what its buttons do.

The worker cannot use the first two by itself: it only sends requests to the tools of `--real-only`, none of which starts a program or names a file,
and it can change neither the server's code nor a step of a path to it (`exposed`). They matter when that server has a hole. A helper in labhand that names a window's program from outside would allow a real box. ARM64: untested.

## Tests in a container
`ccbridge test`: whoever controls Docker has nearly full rights on the machine, so ccbridge calls it and a worker does not.
- **Who asks**: `cmd_test` first looks for the caller's job (`logs.identity`). First of all it looks for `CCBRIDGE_TEST_SOCK`: there a broker answers
  (below). A job without a broker gets 125 and the reason; any other caller passes `refuse_inside_worker` before anything else happens.
- **Setup**: the commit of `refs/heads/main` (else `master`) is resolved once by its full ref name, so a tag cannot win, and
  used by its hash; `env.json`, the Dockerfile and `inputs` are read from git's objects, never from the disk.
  `--env-from-tree` reads them from the snapshot's commit. Replace refs and the caller's `GIT_*` do not count, and every git
  call has `core.fsmonitor=false`. A worktree whose `.git` names another repository than its task's is refused; the task is
  found by the folder asked for, and git's answer must be that task's worktree (`core.worktree` can name any folder).
- **"Not main's"** (`differs`): the snapshot's commit against main's objects. A file with main's bytes is main's, whatever the
  attributes made of its line ends; one that the snapshot leaves out for its name is compared in the tree itself,
  after git's own conversion by the snapshot's attributes (`git hash-object --path`, without the user's git config).
- **Image** `ccb-test-<repo>:<hash of Dockerfile, env.json, inputs>`, label `ccbridge.test.image`: the build gets a tar of
  just the Dockerfile and `inputs` on stdin. The only build arguments are the proxy names, empty: the docker client would
  else add those of its config, password included, and a build has a network. `--no-cache`, because Docker's cache does not tell a layer made with
  proxies from one made without. One flock for each repository, so two first runs build once. The
  time of `~/.ccbridge/testenv/used/<image>` is the last use; after 14 days the image goes at the repository's next build.
- **Snapshot** (`testenv_files.Copy`): each folder of a path is opened under the one before it (`dir_fd`, `O_NOFOLLOW`), and a
  file is read from the descriptor that was checked, so a folder that is, or becomes, a link leads nowhere; the same for
  the copy. The top folder itself is the caller's choice and may be a link. Beacon's block of worker rules is cut out of
  `CLAUDE.md` (or the file it links to). At most 50,000 files and 512 MB. `git ls-files` has 15 s: a FIFO
  named `.gitignore` would hold it for ever (125).
- **Container** (`run_args`, asserted word for word by a test): fixed arguments, the snapshot mounted read-only at `/ccb-src`
  and copied to `/ccb/src` (tmpfs), HOME `/ccb/home`. The docker client's proxy settings, which may hold a password, are
  blanked. Each `VOLUME` of the image gets a size-limited tmpfs (`volumes`), else Docker would make a volume on the host's
  disk; one that cannot be covered is refused.
- **Exit code**: `say` never raises, and a stderr whose reader is gone becomes `/dev/null`; a `BrokenPipeError` that reaches
  `cli.main` is 125 for this command, not 0.
- **Always gone**: ccbridge holds the container's stdin, and the script inside kills everything when that ends, so a SIGKILL
  of ccbridge is enough (that watcher is no child of the test command: waiting for all children ends); `timeout` inside runs 30 s longer than ours; a timeout or signal does `docker rm -f -v` until the client
  has ended, also while the daemon still creates the container. `sweep` (each start, `cleanup`) removes a container or
  snapshot only when its owner, pid and start time in the label, is surely gone. In a pid namespace of its own (a suite with a
  private /tmp) the label names that, too (`proctree.pid_space`), and only containers of the same namespace are judged: a pid means nothing in another.
- **Broker** (`testenv_broker.Broker`): for a job, started by the runner in `spawn_child` (`for_job`); for `ledgerio.run_check`, a `propose`
  and `mergeq_patch.run_suite`, by the ccbridge that checks (`beside`). Where the tree's repository is not in `test_env` nothing of it exists.
  - *What it knows* is resolved before the child starts and goes to the server through its stdin, so a `meta.json` rewritten later
    changes nothing. Before each run git must still name the same tree and repository.
  - *The server* (`testenv_server.py`) is one process; the image's build and each run are children of it that use the core's functions. Each
    holds the next one's stdin: when the runner dies, also by SIGKILL, the server gets the end of its pipe, ends its children by SIGTERM,
    and they remove their containers. The server never ignores SIGTERM (`_nothing`): a run being started would inherit it. `stop` returns when that is done. A server that is killed itself: its children see their pipe end.
  - *The socket* lies in a folder of its own right in ccbridge's home, `testsock-<pid>-<start>-<random>/s`, mode 0700. A box mounts that folder read-only.
    A mount of the socket alone would not do: the folder around it could be renamed and made anew.
  - *The address* is a variable, not a fixed name in the job's folder: a worker can write in that folder, and an orchestrator's check has no
    job. Beacon's server, and so its verify, inherits the job's environment.
  - *Who is served*: `SO_PEERCRED`, the same user, and a parent chain that leads to the runner (pid and start time). A process that left the
    job's tree is refused.
  - *The protocol* (`testenv_wire.py`): the request is a count, a length and the arguments, nothing else. The answer comes in frames; only the
    frame X ends it with an exit code, so a broker that goes away is 125 and never 0.

## Tests in full
Two ways, the same tests (fake claude/beacon, needs git):
- **Parallel (the fast one):** `python3 tests/run_parallel.py` (`-j N`, default the CPU count; `-v` lists each unit;
  pytest args after `--`). About 45 s: 386 tests in 44.2 s, 44.3 s and 44.5 s on 2026-11-22, three runs in a row,
  measured on an ARM64 machine (10 cores) with `/usr/bin/time`, no other suite running (the runs themselves
  load it to ~10). Standard library only, pytest stays the engine, no xdist: a unit is a test class, one
  `python3 -m pytest` per unit with its own TMPDIR and no shared `.pytest_cache`; it exits 1 on any failure, error,
  crashed unit or test missing from a unit's report. Every test is parallel-safe (scratch homes, free ports, per-test
  temp dirs); a unit that could not be would go into `SERIAL` / `--serial` and run alone at the end (none today).
- **Serial (the standard check):** `tests/run_suite.sh` (no arguments: first `cargo test` of `core/`, then core `tests`, then the tests of each plugin
  checkout, env `CCBRIDGE_MAST_SRC` / `CCBRIDGE_TOKAUDIT_SRC`, default beside the main checkout, else `~/ccbridge-mast` / `~/ccbridge-tokaudit`,
  with `CCBRIDGE_SRC` = this tree; arguments = test ids, a checkout's printed absolute, re-run where they belong).
  The core suite loads the plugins from those checkouts, children too (`tests/plugin_checkouts.py`, a user site via
  PYTHONUSERBASE); a missing checkout fails with one line naming its variable. Core alone was about 5 minutes: 386 tests in 297 s and 299 s on 2026-11-22, two runs in a row
  right after the parallel ones, with `python3 -m pytest tests -q --durations=30` and `/usr/bin/time` (load ~4-6).
  The time is the tests' subprocesses (each test runs `python -m ccbridge`, git, ps, the fake beacon and the ledger
  helper many times; 140-170 s of CPU), not waits; it was 366 s before the C6 work.
- **A stop of `tests/run_suite.sh`** (INT, TERM, HUP) to its whole process group, as Ctrl-C, ends the run at any moment within seconds; nothing of it runs on
  and its `ccb-suite-*` folder is gone. Whole mode, files side by side: exit code 130, and a stop to the script alone does the same. One pytest after
  the other, or ids: INT 130, TERM and HUP by the signal itself; there a stop to the script alone does not reach the pytest that runs: after TERM or HUP
  it runs on without the script, after INT the script ends only when that pytest has. So stop the group.
  The trap only notes the stop and passes it to the parts, the script looks at the note after each step (`halt`; why: `docs/LESSONS.md`,
  "A stop that bash forgets"). Under `nohup` a hang-up stays ignored. Tests: `stop_at_any_moment` in `test_run_suite.py` and `test_fastsuite.py`.
- **On Linux:** `tests/run_linux.sh`, the core tests in a Kali container; what they do not cover there: the list right above
  this section. Straight on a Linux machine, a venv that holds pytest must be made with `--system-site-packages`: a plain
  one switches the user site off, so the plugins are not found and tests fail that should pass.
- **Hermetic against what ccbridge / beacon set for their children**: `tests/conftest.py` (`tests/hermetic_env.py`) removes `CCBRIDGE_KILL_TAG`, every other `CCBRIDGE_*`, `BEACON_RUN` / `BEACON_WATCHDOG` / `CLAUDECODE`, `BEACON_CANDIDATE` / `BEACON_API_URL` / `BEACON_API_KEY(_FILE)`, the API keys and a beacon_home on PYTHONPATH before any test, so the suite passes as a verify or inside a worker (tests `tests/test_env_hermetic.py`: `test_env_hermetic_*`).
- **Never what is installed on the machine**: the suite and its children run with a temporary HOME and without the
  `XDG_*_HOME` variables (`hermetic_env.user_home`), so no test finds the real user's systemd unit or desktop files.
  `hermetic_env.LINKED` names what of the real home stays reachable (checkouts, Pythons); git's settings are copied
  (`tests/test_suite_hides_units.py`).
- **Never the real homes**: config writes, pane state and Eureka state are refused under every home in
  `CCBRIDGE_TEST_FORBID_HOME` (config writes too: `config.refuse_forbidden_home`, one helper; `tests/term_guard.py`
  sets the real ccbridge homes). `config.save` raises before any file or `config.lock` is made, children included
  (`tests/test_config_forbid_home.py`).
- **Never the real Claude Code, no process left behind**: a shim in `tests/no_terminal_bin/` is first on PATH and fails
  the test that reaches it (`tests/no_real_terminal.py`; set a fake: `CCBRIDGE_CLAUDE`). At the end of a run on Linux,
  `tests/leftovers.py` kills what the run's tests left running and fails the run with an `ERROR <test id>` line
  (`tests/test_suite_no_real.py`). No test needs zsh: `tests/a_shell.py`.

Timing-sensitive tests wait on events (`tests/timing_gate/`: a gate that starts a timeout's count once the slow child
has started, marks when tick has taken its baseline / done a round, `slow_env` for the `test_load_robust_*` tests; a
held fake beacon writes `<wait file>.waiting`, and a started job is checked while it is held), so the suite is
slower, not flaky, under load (the runner at `-j 20`, load ~30, stays green). Workers, reviewers and task
verifies run only related tests; the orchestrator runs the whole suite once, serially, on current main before
`task finish`. After changing stream parsing,
the ledger helper or the beacon wiring, also run one real task on a scratch repo
(`ccbridge task new …`, `tick --wait 170`, answer, finish) and read the digest. Say which targets
you ran; never infer an untested one.

## Temporary folders
/tmp is shared by every job and is often a tmpfs with a fixed number of inodes. When those are used up, every program on
the machine fails with "No space left on device". Two ways keep the tests from filling it, and they work together:
**owned folders** (this section) for every pytest process, however it was started, also inside a suite; and a **private /tmp** for a whole suite
(next section), where the kernel frees all of it with the run. A suite in the shared /tmp (the default) and a direct pytest rely on the owners alone.
- **A pytest process has one folder there**, `ccbt-XXXXXXXX` (`tests/tmp_owner.py`): conftest's HOME, user site, Claude config
  and shims, the terminal logs, and pytest's own base folder as `p`. It goes at the end of the process. After failed tests `p`
  stays, with the folders of those tests only; of such folders the newest 10 stay. A test counts as failed when its setup, body
  or teardown failed (`tmp_owner.TestFolders`; pytest's own policy "failed" looks at the body only).
  `--basetemp` is respected. The names are short because a unix socket's path has about 107 bytes.
- **What a signal leaves, a later run sweeps** (at conftest's load, at its end, and before each folder of the bake-off's judge).
  First it ends what the dead run left running (a board server never ends by itself): this user's processes in the same pid
  namespace whose environment holds exactly the marker in the record (`leftovers.RUN`), through a pidfd, never itself or
  an ancestor. A folder still in use after that is only emptied: removed, the process would make it again without a record. The record
  `.ccb-owner` in the folder names the owner's pid, start time and pid namespace. Swept is only a folder of this user whose
  record comes from the sweeper's own pid namespace and whose process is gone (no such pid, or one that started at
  another time). REQ background runs share /tmp but not the pids, so each side leaves the other's folders alone. No
  record, or no `/proc`: the owner is unknown, the folder stays.
- **pytest's own numbered folders are not used**: a killed run's lock counts for 3 days, and a number that was freed goes to
  the next run, so another process could remove a live run's folder.
- A test that needs a folder outside `tmp_path` takes `tmp_owner.folder(prefix)` with a prefix of `PREFIXES`, and
  `tmp_owner.remove` as its cleanup, or `tmp_owner.TemporaryDirectory`; the bases and helpers that several test files share
  (`test_ccbridge.Base`, `term_helpers.TermBase`, `run_node`, ...) do; a test reads the imports and names a shared helper
  that does not (`test_tmp_leaks.unowned_shared`). With an owner and a sweep of their own: the PostgreSQL folder
  (`tests/store_cluster.py`) and what a container mounts, in /var/tmp (`tests/disk_dir.py`, next section).
- **One PostgreSQL for the whole run**: a test that does something to a whole server (stops its processes, changes its settings or roles)
  takes one of its own, `store_cluster.private_server()`; in the run's one every other test would wait.
- **Agents**: workers and reviewers use one `mktemp -d` folder and remove it, orchestrators use `~/.ccbridge/scratch`.
- **The warning** (`tmpspace`): above 80% of the inodes or bytes. `$CCBRIDGE_TMP_CHECK=off` (conftest) keeps this machine's
  /tmp out of the tests' boards. Tests: `tests/test_tmp_leaks.py`.

## The suite's private /tmp
On Linux and with `CCBRIDGE_SUITE_TMP=private`, `tests/run_suite.sh` starts itself again, once, by `tests/suite_tmp.py` under `bwrap --dev-bind / / --size <4 GB> --tmpfs /tmp
--unshare-pid --proc /proc --die-with-parent` (measured as REQ-1: a killed suite left 892 to 3,237 entries in the shared /tmp, so none
in 5 of 5 runs). The kernel ends every process and frees the tmpfs with the run, however that ends, without any clean-up code. /dev/shm and System V
IPC are private too (1 GB; not part of that measurement): the tests' PostgreSQL ends with the namespace, by SIGKILL, and would leave its segments there.
- **The switch** `CCBRIDGE_SUITE_TMP`: `private`, only on request, or `shared`, the default: the merge queue runs a tree's script by the code of
  main, which may not know the switch. The queue says `shared` itself, too, on one marked line of
  `mergeq_patch._suite` (its suites and its re-runs of failing ids), until 10 suites each way have been compared: suites in a private /tmp had
  a red test in 3 of 5 runs, each green alone, not explained.
- **No second one inside a private /tmp.** The sign (`suite_tmp.is_private`): /tmp is a mount of its own, belongs to this user, and nobody else may
  write to it. So bwrap makes it (the box, a suite around this one); a machine's is root's and 1777, a tmpfs too or not. The variable
  `CCBRIDGE_SUITE_TMP_STARTED` only tells the script that it was started from there; it does not reach the tests.
- **Back to the shared one, one line on stderr:** no bwrap, bwrap refused, a Python built without pidfd, or the tree, a plugin checkout, `TMPDIR`
  or the Python below /tmp, where the new mount would hide it.
- **A start that fails** (Docker changes a mount meanwhile) is made again, 5 in all. The last step inside says that it stands and begins only at the
  parent's word; after that nothing is started twice, and the suite's exit code is the run's.
- **Ctrl-C, TERM, HUP** go on to the script by a pidfd (bwrap itself has them blocked); the script stops as it does in the shared /tmp, with the same exit code.
- **What others must read goes elsewhere**: the tests' files are gone with the run, and a program outside (the Docker daemon) does not see them. So
  every test that mounts a folder into a real container takes it from `tests/disk_dir.py`: in /var/tmp, removed at the end, a killed run's by the next
  one (`test_store_bench.py`, `test_store_bench_leftover.py`, `test_testenv_live.py`, `test_store_schema.py`). Containers outlive the namespace, and their watcher
  inside does not: a small process outside (`suite_tmp.cleaner`) waits for the run's end and removes those whose owner label names
  this namespace: the test servers' (`ccbridge.owner`) and those of `ccbridge test` (`ccbridge.test.owner`), which no later `sweep` would judge.
- **Times files** (longest first): `${XDG_CACHE_HOME:-~/.cache}/ccbridge/suite-times/<part>.json`, in both modes; replaced whole, so several suites may
  write them; a place that cannot be written, or whatever the code under test left there, costs the order only. A file without a known time starts before the others (it may be the longest). The merge
  queue's box shows that folder writable, the only place besides the tree (`box_bind.suite_times`: made when missing, never through a link). The tests have a HOME of their own and never write the real ones.

Tests: `tests/test_suite_tmp.py`; in a private /tmp it runs itself again where /tmp looks like a machine's.

## How `problem add` runs a verify

  this loop in two commands (the findings contract and every step: docs/ARCHITECTURE.md "Review loop"). `problem add` (a task or a plan) first runs CMD once on the current code, the
  way beacon will run it: through `/bin/sh -c`, from the run's own working directory (asked from the
  run: beacon's `Ledger.workdir()`, set at beacon init; for a task that is its worktree or the checkout,
  for an adopted plan wherever the run was initialised, not the directory `plan new` ran in),
  `BEACON_CANDIDATE` empty, limited by the run's `verify_timeout`, in its own process group (killed on
  timeout), with the environment beacon's verify gets. For a task that is the worker's (beacon's MCP
  server runs the verify): the runner's environment without ccbridge on `PYTHONPATH` and without API
  keys, plus `BEACON_RUN` / `BEACON_WATCHDOG=1` (beacon watch) and the MCP config's `PYTHONPATH` =
  beacon_home, `BEACON_API_KEY` / `BEACON_API_KEY_FILE` empty, `BEACON_API_URL`; whatever Claude Code
  itself adds to an MCP server's environment is not reproduced. For a plan it is ledgerio's helper's
  (`plan propose` runs the verify there): ccbridge's environment with `PYTHONPATH` = beacon_home, without API
  keys, a Terminal pane's variables or a parent Claude Code session's.
  Exit 0 is refused and nothing is added ("this verify already
  passes on the current code: it cannot tell done from not done"; `--allow-passing` when that is
  intended); a timeout counts as not passing and is reported with its output so far (beacon would time
  it out too: make it faster or raise `ccbridge config TASK verify_timeout=`). The output names the
  directory it ran in and the tail of its output. A title beacon would take for an existing problem
  (beacon's rule: lowercase, only letters and digits compared) is refused before CMD runs. Then one
  helper call adds the problem as actor `orchestrator`
  (`propose_problem`; under `problem_approval=human` it comes back `proposed` and is accepted at once,
  the orchestrator being the approver) and sets its verify (`set_verify_cmd`). If the problem was added
  but a later step failed, the error says what exists now and prints the command that finishes it.
  `ccbridge problem set-verify TASK P<n> CMD --why WHY` replaces one problem's verify with the same
  check (an unknown problem, and a done or abandoned one, which beacon would refuse ("reopen it first"),
  are refused before CMD runs; beacon's own refusals are shown). Both are logged in `decisions.md` and refused inside a worker.

## The hidden desktop and the real screen: what was measured

  **Your real screen** (labhand's `docs/DESKTOP-REAL.md`), when the installed labhand has it: panes get it in the same server
  (`--real`, `screen="real"`). A worker gets it only with `--allow-desktop --hold desktop` (one mouse and keyboard: one job at a
  time), as a second server, `labhand-real` (`--real-only`: no tool that starts a program or names a file); an older labhand is
  refused. It loses it at its next start once the hold is given back; the hold without the flag gives nothing, and `task new` says so.
  Every refusal above holds for it too. It is for work that needs an application or a login open there: the worker sees all that is on
  your screen and can use the programs open there. The box does not contain what it can click: give it to trusted work only. It stops when you touch mouse or keyboard, and a halt is
  ended only by you. With the box on this server runs outside the worker's box, which has one socket to it and none of your session's socket files
  (the box hides neither your process list nor abstract socket names, but refuses a connection to those sockets, see below). It has
  no box of its own, as labhand could not tell a password manager's window from another there: it has no network and no new privileges
  and ends with the job, but it runs as you and your files are not hidden from it. The doctor's row also says whether your shell
  extension is installed (`labhand-desktop-real install` is yours to run).
  **The shortest job that worked** (a `--allow-desktop` worker, x86-64 Linux; MCP tool calls, no shell):

  ```
  desktop_start()
  app_open(argv=["gnome-text-editor", "/full/path/note.txt"])
  ui_tree()                                   # the text box's ref, here a3
  ui_set_text(ref="a3", text="Xin chào")
  ui_key(keys="Ctrl+S")                       # answers "unverified": check the file
  desktop_stop()
  ```

  The file holds the text and the editor's final newline, byte for byte. A saved workflow (13 steps: the note, `12*34` in
  the calculator, a window moved and resized) ran again with another text in 7.9 s. Token costs: `docs/token-costs.md`.
  An orchestrator pane did the short example too (text saved byte for byte, nothing left behind), checked by the orchestrator on
  2026-12-30.
  **What did not work** (measured 2026-12-30):
  - OCR (`ui_read`) did not run in this job: `tesseract` was missing and the tool refused with "an administrator can install it:
    `sudo apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie`" (labhand's own tests cover OCR).
  - `ui_click` by ref was refused on all six calculator buttons tried (the program does not tell their place exactly);
    `ui_act` pressed them.
  - A saved step finds a window by its whole title, which held the file name: a run with another file name stopped at
    that step. Keep the name, change only the text.
  - With the box on, a worker still sees the host's process list with arguments and the names of abstract sockets, the X
    server's among them. A connection from the box to such a socket is refused (a Landlock scope, Linux 6.12; `ccbridge/box_seal.py`).

## The run board's plan view and its JSON API

  a task (project and id as runs.json names them: the repo's basename, the run's directory). It is read-only: decisions still go through the ledger commands.
  A plan's Summary lays out its steps by their titles' `P<n>: wave <k>:` labels. With waves: one column per
  wave, and a wave of more than 6 boxes wraps into sub-columns (no column is taller than 6); steps without a
  wave label go into a wrapped row "Steps without a wave" below the graph, never a column. Without any wave
  label: the steps flow left to right in plan order (P1, P2, ...) in a wrapping grid of cards about 260 px
  wide, the same cards (status, the linked task's title or "waits", duration). A plan without `graph.json`
  shows one "Tasks" column of its tasks (wrapped the same way).
  The plan's tasks that no step links are listed under "Not linked to a step", 20 per page with the same
  numbered pager as the run lists.
  Every page keeps the rail (Plans selected on a repository's pages);
  a repository's views (All runs, Running, Needs you, Waiting on Claude, its plans, Tasks without a plan) are
  in its left column. The old `#/r/<project>/plans` and `#/r/<project>/needs` links still open the plans list
  and the repository's "Needs you" items.
  The page reads a JSON API, which you can also read yourself, over the socket
  (`curl --unix-socket ~/.ccbridge/run/board.sock http://board/api/runs.json`):
  - `GET /api/runs.json` (Contract B v2): `{"schema": "ccbridge.runs/2", "generated", "slots":
    {"running", "max"}, "repos": [...], "runs": [...], "needs": [...]}`.
    `runs`: every run with a task dossier (plans, tasks, reviews; open and finished), newest `created`
    first, at most 5000, each with `id`, `kind` (plan / task / review: a title starting "Independent
    review"), `title`, `status` (as `board` shows it), `open`, `project` (the repo's basename, "other"
    when unknown), `repo`, `worktree`, `labels` (worktree / checkout, labhand, mast), `plan`,
    `inferred_plan` (without a `plan`: the one plan on the same repo created before the task and not
    finished before it, else null), `links`, `done` / `total` (checklist problems), `q` / `v` / `p`
    (open questions / candidates to verify / proposed problems), `job` (`id`, `state`, `elapsed_s`),
    `ctx` (null for now), `queued_reason`, `created` / `updated` / `finished` (from `task.json`, never
    file times), `duration_s` (finished, or now, minus created), `graph` (the run's board route,
    `#/r/<project>/plan|run/<id>`), `data`. For an open run
    `duration_s` and `job.elapsed_s` are rounded down to whole minutes, so the document (and its ETag)
    changes at most once a minute while nothing on disk changes; finished runs keep exact seconds (a job
    that died without recording its end, in a closed run, ended when it last wrote to its output, activity
    log or session files; one still live there counts in whole minutes). The counts are null for a run without `graph.json` (an
    older beacon). `repos`: the repos the Terminal tab lists too (`webruns.listed_repos`): one per project, a
    project whose folder moved shown on the registered repo of its name, plus one row (0 runs, no last run) per
    registered repo or other folder of a project's name without runs of its own; a folder gone with no registered match
    is the only row on this tab alone (marked missing). Newest activity first, with `listable` (the folder is an existing directory
    the Terminal tab lists), `unlisted` (`"missing"` or `"home"`, when not listable), `term_key` (the Terminal tab's repo
    key, when listable; `POST /api/term/repos/delete {repo: term_key}`; a missing folder's history goes with
    `POST /api/term/repos/forget {path, confirm?}`, same auth, a preview without `confirm`), its run / running counts,
    `needs` (items for you only: `who` "ve"), `waiting_on_orchestrator` (items for the orchestrator),
    open plans, last run and runs created per day over the last 14 days. `needs`: what waits on an open
    run, each with `run`, `project`, `kind`, `node`, a short `text` and `who`: `"orchestrator"` for
    `question`, `verify`, `proposal`, `finish` (all problems settled) and `job_ended` (the orchestrator
    answers, verifies and merges all of these) and for a `held` token-audit follow-up (kind `audit_followup`), `"ve"` only
    for the `decision` flagged by `ccbridge task ask-ve` (below) or asked with `ccbridge ask`; these also have `since` and `term_key` (the
    Terminal tab's key of the question's repository, null when that tab does not list it). A client that finds no `who` treats the item as the orchestrator's.
  - `GET /api/runs-delta.json[?since=<version>]` (what the page polls): only what changed in `runs.json` since a
    version the caller holds. The version is also the ETag (send it as `If-None-Match`; 304: still current). A delta is
    `{"version", "since", "runs" (new or changed runs, whole), "parts" (new or changed top-level parts, whole),
    "gone", "order" (all run ids; only when runs came, went or moved)}`. Without `since`, for a version the server no
    longer keeps (more than 8 versions ago, or another server process), or when a delta would not be smaller, it answers
    `{"version", "doc": <runs.json>}`. The page fetches everything again when a delta does not fit what it holds.
    `/api/runs.json` is unchanged. While a tab polls, one background thread of the server rebuilds runs.json every
    0.4 s (up to 1.2 s while nothing changes) and readies the deltas, so a poll only sends what is ready (a change shows within about one period plus the
    next poll); after a minute without a poll the thread stops and the next poll builds once and starts it again. If
    the thread fails, polls build the answer themselves, as before.
  - `GET /api/run/<id>.json`: the run's `graph.json` (beacon writes it in the run's directory) unchanged;
    404 `{"error": "no graph.json yet"}` without one; 413 with a JSON error when it is larger than
    16 MB (`webread.JSON_MAX`; runs.json then shows null counts for that run).
  - JSON answers are `no-cache` with a strong `ETag` (`If-None-Match` -> 304); no CORS headers. `/` and
    `/web/*` carry a strict `Content-Security-Policy`. Built from plain file reads, cached per file: no
    subprocess per request; of a `graph.json` only what runs.json uses (counts, open questions, problem
    statuses) stays in memory.
    Token usage (see **Token use**): in `runs.json` each run has `tokens`; each repo `tokens` (all time),
    `tokens_7d`, `tokens_24h`, `tokens_1h`, `panes`, `panes_7d` and `alerts`; the top level `usage` =
    `{"total_7d", "total_24h", "total_1h", "by_repo", "other_repos"}` (`other_repos`: known repos with interactive usage
    and no runs; they are in the totals and `by_repo`, not in `repos`); with more than one person known also `people`:
    `[{"person", "total_7d", "total_24h", "total_1h", "repos": [{"repo": id, "name", the same three}]}]`.

## Decision markers in detail

  beacon never sees these lines (it would append them to the step's note): the plan's `checklist.md` is the
  checklist without them. Markers live in the plan's dossier as `decisions.json` (`{"v": 1, "steps": {"P3":
  {"kind": "req"|"no_req"|"build", "req", "reason", "by": "orchestrator", "at", "why"}}}`, atomic, under
  its flock); `plan decide PLAN P<n> (--req REQ-<n> | --no-req "<reason>" | --build) --why "..."` sets or
  replaces one (a step added with `problem add`, a changed decision; logged in `decisions.md`; refused inside
  a worker and for Eureka). Warnings, never refusals: `unmarked` (no marker, and the title or note, never
  the verify command, has a decision word: measure, compare, choose, cache, lock, p95, ms, ...:
  `orch_decisions.DECISION_WORDS`), `req_canceled` / `req_failed` (its REQ ended so, with the REQ's reason).
  `plan new` and `problem add` print the new steps' warnings, `req cancel` the open plans' steps marked
  with that REQ; `tick` and `watch` emit one line per warning once (signal
  `decision:<plan>:<step>:<warning>`, open plans and steps not done), `board` one NEEDS YOU line per plan
  (the count and `ccbridge plan decisions PLAN`). They read `decisions.json` and the REQ store only.
  Decision badges on the run board's plan view: each wave step shows its marker (`REQ-12 · adopt`, `no-req`
  with the reason on hover, a faint `build`) and, while not done, a ⚠ warning (the full line on hover); the
  plan's header counts the warnings (`ccbridge_decisions` on `/api/run/<plan>.json`, cached by file stats). A step note beacon's graph.json cut at 1500 chars is read in full from the plan's
  `checklist.md`; a step added mid-run (`problem add`) has no checklist line, so only its cut text is checked.

## Ledger op timeouts

- **Ledger op timeouts.** Each ledger op runs in a helper under beacon's python. A `propose` may take
  the run's `verify_timeout` + 60 s (it waits for the verify command); every other op 90 s. A timeout
  says which op it was and how long it was allowed. The helper runs in its own process group, and a
  timeout (or Ctrl-C) kills the whole group, so beacon's verify command does not keep running
  orphaned. For a `propose` (also under a limit you forced) it says that the verify command may still
  have been running and that the problem is probably left `pending_verification` (beacon records the
  candidate before it runs the verify): look at it (`ccbridge board`, the run board), then either check it
  yourself and `ccbridge verify TASK P<n> --accept|--reject R --why ...`, or raise the limit with
  `ccbridge config TASK verify_timeout=<seconds>` and propose again (beacon accepts a new propose while
  the problem is pending). Tests can change both limits with `CCBRIDGE_LEDGER_TIMEOUT` /
  `CCBRIDGE_LEDGER_VERIFY_MARGIN` (seconds).

## Deleting a repository: what is refused

good), warns when the repo has uncommitted changes, and asks for one click on **Move to Trash** (no name to type).
Every pane of the repo (0-6) stops, the folder goes to the Trash, the repo leaves the list and the view moves to the
next repo; its pane state (conversations, notes, override) is set aside under `~/.ccbridge/term/deleted/`, so a new
repo at the same path starts fresh. In the dialog the focus starts on **Cancel** (a stray Enter deletes nothing),
Escape cancels, Enter presses the focused button, and Tab stays inside it. When the repo has task history (dossiers, ledger
runs, job folders, leftover worktrees), the dialog adds "Its N runs' history goes to the Trash too." and the delete moves it
there as well.
The **Plans page** has the same control on every row: a trash can ("Delete <name>…", the same dialog;
it needs the app's login, else it says to press F5; it never opens the Terminal tab or a pane).
A repo whose folder is gone (or the home folder, which is not a repo) shows "folder missing" / "home folder, not a repo"
and **Remove from list…**: the dialog previews `/api/term/repos/forget` ("N runs' history moves to the Trash"), asks for one
click, and the row leaves the list.
From a terminal: `ccbridge repo delete <path-or-name> --confirm <name>`; it also moves the repo's task history
(dossiers, run dirs, job dirs, leftover worktrees) into one folder of the Trash, `ccbridge history <name>
<date time>` with a `manifest.json`; `ccbridge repo restore <that manifest.json>` moves everything back
(refused when a target exists or the manifest names a place the delete did not take it from); a failed history move never undoes the folder's
(`history_error`). A repo whose folder is gone (or the home folder's old tasks) is removed with `ccbridge repo forget
<path> [--confirm <name>]` (no `--confirm`: shows what would move), refused while a task is open or a job live or when
the folder still exists; nothing is ever removed for good. Refused (with the reason): `/`, your home
folder or a folder above it, any volume root; `~/Desktop`, `~/Documents`, `~/Downloads`, `~/Music`, `~/Pictures`, `~/Public`,
`~/Templates`, `~/Videos`, `~/.config`, `~/.local`, the system's folders (`/etc`, `/home`, `/usr`, `/var` and the like), or a folder containing one (a repo *inside* `~/Documents` is fine); ccbridge's own
checkout, its frozen source (`labhand` beside it, `~/labhand`), its plugins, `~/beacon-frozen`, `~/.ccbridge` (and its tasks / worktrees / jobs),
`~/.claude`, or a folder that is, contains or lies inside one of them (one exception: a known git repo strictly inside
`~/.ccbridge/scratch/`, with its own `.git` at its top, as tasks' throwaway repos, can be trashed; `scratch` itself,
`scratch/orchestrator`, `scratch/eureka` and the rest of `~/.ccbridge` cannot); a repo that contains another known repo; a
repo with other git worktrees (as rename); a repo an open ccbridge task or a live job uses, or one inside such a
task's repo / job's folder; a repo being renamed or deleted (also a second delete from another tab); from inside one
of that repo's own panes (CLI). These checks compare folders by identity, so another letter case (`~/.CLAUDE`) is
caught too, and right before the move the folder must still be the one checked (no symlink swapped in).
A folder on another disk than the Trash is refused, nothing moved. A delete killed half-way (server restart) is finished, or undone, on the next listing or
`repo new`. The log is `~/.ccbridge/term/delete.log`.

## The files of `ccbridge log`

One JSON line `{"at", "repo", "level", "source", "msg", "by", "kind"}` (and `"about"` when given) goes to
`~/.ccbridge/logs/<repo key>/<YYYY-MM-DD>.jsonl` (files 0600, folders 0700, appended under a lock, so two writers
never mix). `--repo` defaults to the git top level of the current folder (a worktree counts as its main repo).
`by` is set by ccbridge from the process tree, never by the caller: `<task id>/<job id>` for a worker, `pane <n>`
for a Terminal pane (a verify run from a pane is worker code: `worker`), `shell` otherwise. Limits: a message over 4 KB is cut and marked; at most `log_max_per_min`
(60) lines per writer per minute (more: refused, exit 2); a day file stops at `log_max_day_bytes` (5 MB) with one
"log full" line, and one writer may write that many bytes a day over all repos together (UTC day); `ccbridge cleanup` removes day files older than `log_keep_days` (14).

## What a bare watch shows, and the heads-ups

- **A bare watch wakes a pane only for its own work** (`ccbridge watch` without `--task`, `--plan` or `--req`): the
  task and merge lines of the tasks it owns; those of a task with no live owner, and other items (requests, goals, stuck
  panes, recovery) that name no task, only in panes of that task's or item's repository; an item naming a task follows
  that task. A request or goal that names no task also reaches the pane that opened it. A pane of another repository with
  the same folder name is not taken for a task's owner while the task's repository has a pane open. Messages, Ve's answers, the next plan to take, orphan plans, pause and error lines still come, and what
  cannot be read is shown. A line hidden now comes later if its task becomes the pane's. `--all`: every item. App chats,
  Eureka's pane and the Overview pane see what they saw before.
- **Heads-ups**: ccbridge itself tells the orchestrators concerned when their work collides, by a system message
  (from `ccbridge`), each once: a queued task waiting for a hold another owner's live job holds (to the waiter: the
  holder, since when, its status line, the waiter's place and when aging lifts it; to the holder too when the waiter
  is first in line and of a higher level); a task waiting for a job slot longer than `heads_up_slot_wait_min` (default
  20 minutes; to the waiter: who runs the slots; to an owner running 3 or more of them, at most hourly); open tasks of
  different owners on one repo changing the same files (to both: the files, which one the merge queue would take
  first; again only when the shared set grows; checked at most every `heads_up_overlap_min`, default 5 minutes).
  `tick` and `watch` send them after starting queued tasks; config `heads_up` false turns them off. Information,
  never instructions: the arbiter decides the order. Tasks without an owner are skipped (named `?`).

## Where orphan plans are shown

**Where Ve and every orchestrator see it** (read-only). `ccbridge orch list` starts with an `orphan plans` block (plan
id, title, repo, owner, last seen, next action, the adopt hint) and lists under each identity its `orphaned` plan ids
and its plans' next actions; a dossier without an `owner` is listed under its derived owner (`legacy-unknown` when
none). `--json` carries the same: per identity `orphaned`, per plan `owner`, `owner_source`, `repo`, `next` and
`orphan` (`{last_seen, why}` or false). The run board shows on each plan's row and on its Summary page its owner, its
next action (one line, as text, clipped on the row) and an **orphan** badge with the hint `ccbridge plan adopt <id>
--why "..."` as text: no button, adopting is an orchestrator's act.

## Recovery after a restart in detail

- **When**: once at board start after a boot (a detached `ccbridge recover --source boot`, next to the pane restore),
  from `tick` / `watch` (cheap when nothing is left: one `boot.json` read; at most once a minute in `watch`), and by
  hand: `ccbridge recover` (`--dry-run`: print what it would do, change nothing). A second run at the same time prints
  `recover: running` and exits 3.
- **How**: claimed under the task's lock (`task.json` `recover`), logged in `decisions.md` with trigger
  `auto: lost-after-restart`, then `task continue` with a note (it queues when `max_parallel` is full, in the arbiter's
  order); a bare `claude` job resumes its own Claude Code session (`--resume <sid>`). `--req` tasks too, unless their
  REQ is closed or out of budget. Skipped: tasks waiting for Ve, held tasks, plans, FINAL tasks.
- **Lost again**: a job the pass resumed that is lost again (same or next boot) is **not** resumed again
  (`recover_max_in_row` 1): one attention line for its orchestrator; `ccbridge task continue` by hand.
- **Waits** (never fails a task): the boot's hold, shared with the pane restore (`boot_hold_min`; `ccbridge recover
  --hold` / `--go` = `ccbridge term restore --hold` / `--go`); a crash or boot loop (at most `boot_crash_resume_max`
  job, the rest listed); low memory (`boot_swap_free_min_mb`, `boot_mem_free_min_pct`: re-measured, one start at a
  time, `boot_start_spacing_s` apart); a `--hold` resource whose health check (`hold_health`) fails. `ccbridge doctor`
  lists holds without a health check.
- **Summary**: one Log-tab line and one notification when it resumed, capped or held anything, or found orphan plans:
  `restart <time>: N jobs resumed, M waiting (<why>), K capped; orphan plans: <ids>`. Off: config
  `recover_after_boot=false`.
- **Panes first**: a merge queue about to start a batch waits while this boot's panes are still being restored
  (not held), re-checking every 30 s for at most `mergeq_restore_wait_max_min` (20) min (then it starts, logged);
  `merge status` says `waiting for pane restore (N pending, up to M min)`; a running batch is never paused.

## How a job's tokens are counted

**Usage recorded.** At a job's end, however it ended (done, stopped, failed), the runner stores its token usage in
`result.json` (`usage`: input, output, cache read, cache write, total, `usd`, sessions, the last-turn context; or
`usage_note` saying why there is none). It counts every session the job ran (a single job's `stream.jsonl`, a task
job's beacon sessions added while it ran: rotations, resumes) and every subagent: each assistant message once, as
Claude Code's transcripts record it (`~/.claude/projects/...`, subagents' files too), else from the session's
`result` (`modelUsage`: all turns and subagents) plus what came after it. `usd` is Claude Code's own
`total_cost_usd`, or, for what no `result` covers (a stopped or lost job's last turn), the tokens priced by the table
in `jobscan.py` (cache writes at their recorded 1-hour or 5-minute rate; a model not in the table: `usd_note`). A
running or lost job is measured live for the limits and `task show`, while the run board shows "-" for a running one (a lost one only up to the next job on its run or session); a job from before
this keeps what it stored (never recomputed). A resumed session counts once: a job counts what it added (Claude Code's
`result` totals carry the earlier invocations on `--resume`), and its cost across jobs is the larger of its running
total and the sum of each job's own spend, so a stopped later job still adds its turns. A task sums its jobs, a plan
its linked tasks: the board line shows `tok 1.2M $3.40`, `task show` and `digest` the full line
(`jobtokens.py`, `jobscan.py`).

## Traces: what a job keeps, and the trial

With or without Langfuse, each job's `meta.json` keeps `instructions` (a hash of the rules it was given, without the task's
own text; none when it was given none), `claude_version` and `model_ran`; the last two are
written as soon as they are known, so a job that is cut off has them too.

`tests/tools/trace_trial.py` starts one small real job and its resume and checks what arrived.

## Token usage box: what is counted

- **What is counted:** the worker sessions of the runs (a session resumed in a later file of its run counts once: that
  file adds only what its running total grew by), and every interactive Claude Code session of the repo: the
  transcripts in its Claude Code project folder (`~/.claude/projects/<repo path>`, or under `CLAUDE_CONFIG_DIR`) that
  Claude Code marks `entrypoint` `cli` (Terminal tab panes, including after **New conversation** or `/clear`, and
  sessions you start yourself in the repo's folder), with their subagents. Headless sessions (`sdk-cli`) are not read
  there, and a message a run's session already has (a worker's history in a forked or resumed conversation) is not
  counted again, so a worker is never counted twice (once its run dir is removed, such a copy counts). No price; of a transcript above 64 MB only the newest 64 MB at first read.
  A session Claude Code has deleted no longer counts; one started in a subfolder or another worktree is not found.

## Subagents and workflows in worker sessions: what was measured

With `lean_starts` on (the default) a worker has no Workflow tool; subagents stay. What follows about workflows holds
with `lean_starts=false`.

A task session may go deeper as well as wider: subagents (the Agent tool) and dynamic workflows (the
Workflow tool) run inside the one task, so beacon still guards the work at the problem / verify level.

**Measured** on Claude Code **2.1.325**, 2026-11-16, macOS arm64, from inside a real ccbridge task session
(`claude -p … --permission-mode auto --permission-prompts none`, beacon's `.claude/settings.local.json`:
the `PreToolUse` hook `beacon.hooks pre-tool-use` and deny rules such as `Bash(sqlite3 *)`,
`Edit(**/ledger.db*)`, `Edit(**/.mcp.json)`). Each probe ran the same Bash calls; the results are the tool
results in the subagent's own transcript (`~/.claude/projects/<project>/<session>/subagents/…jsonl`), not
its summary:

| probe | main session | subagent (Agent tool, haiku) | workflow step (Workflow tool, 1 agent, haiku) |
|---|---|---|---|
| `echo …-ok` (control) | runs | runs | runs |
| `sqlite3 -version` (deny rule only) | `Permission to use Bash with command sqlite3 -version has been denied.` | same | same |
| `claude --version` (beacon's hook only) | `PreToolUse:Bash hook error: Starting another Claude Code session is disabled during a beacon run; use the Agent tool for a subagent.` | same | same |

- (a) beacon's `PreToolUse` hook fires for the tool calls of a subagent and of a workflow step.
- (b) a deny rule applies inside them. Inside the worker only a Bash deny rule could be probed there: a
  subagent asked to write a file matching `Edit(**/ledger.db*)` (refused in the main session: "File is in
  a directory that is denied by your permission settings") was itself refused before it started by the
  auto-mode classifier ("[Undermining Oversight]"), as was one aimed at `.mcp.json`. The Edit-type case
  was measured by the orchestrator (below).
- (c) the Workflow tool exists in `claude -p` and ran with no allow rule in `--permission-mode auto`
  (beacon's allow list holds only `mcp__beacon`).
- A child `claude -p` cannot be started from the worker (beacon's hook refuses it, row 3), so the
  scratch-directory runs were made from the orchestrator's shell.

**Measured by the orchestrator** on Claude Code **2.1.325**, 2026-11-16, macOS arm64, from its own shell:
scratch projects under `/tmp`, no beacon, `claude -p … --model haiku --permission-prompts none
--output-format stream-json`, settings with a `PreToolUse` hook that logs every call and the deny rules
`Edit(**/secret*)`, `Bash(sqlite3 *)`:

| case | mode | what ran | result |
|---|---|---|---|
| subagent, denied | acceptEdits; default | Agent → subagent Write `secret.txt`, Bash `sqlite3 -version` | Write refused ("File is in a directory that is denied by your permission settings."), Bash refused ("Permission to use Bash with command sqlite3 -version has been denied."); no `secret.txt`; the hook saw Agent (main) and the Bash (subagent); the denied Write is refused before the hook |
| subagent, allowed | acceptEdits | Agent → subagent Write `allowed.txt`, Bash `echo` | both ran; the hook saw the subagent's Write and Bash; `allowed.txt` created |
| workflow step, denied | auto | Workflow, one step writing `secret2.txt` | Workflow ran with no allow rule (the hook saw it); the step's Write refused by the deny rule; no `secret2.txt` |
| workflow, non-auto | acceptEdits; default | same | the Workflow call itself refused ("requires approval", no approval surface headless); no step ran |
| MCP tool in a subagent | auto | subagent calls an MCP tool | the hook sees it (`agent_type` general-purpose) and a hook deny blocks it |
| background / nested subagent | auto | Bash `sqlite3`, Write `secret*`, an allowed Write | guarded like a plain subagent: Bash denied, Edit-type deny refused, allowed write works |

- An Edit-type deny rule holds inside a subagent and a workflow step (refused at input validation,
  before the hook runs); the hook sees a subagent's allowed Write and Bash.
- Agent is callable headless in every mode measured (auto, default, acceptEdits) with `--permission-prompts none`,
  with no allow rule. Workflow runs only in auto: in acceptEdits and default the call needs an approval
  nobody can give headless and is refused. (The first version of this section said Workflow ran in
  acceptEdits too: a misread of the run, corrected after review R17.)
- Second batch (2026-11-16): an MCP tool called by a subagent goes through the `PreToolUse` hook and a
  hook deny blocks it; background and nested subagents are guarded the same way. Not run: a custom agent
  with `permissionMode: bypassPermissions` (ccbridge never launches that mode; see beacon's guards below).

**Two of the rules are enforced by labhand's beacon since 171f4e5 (2026-11-16)**: its
`PreToolUse` hook denies beacon's own MCP tools to subagents, so only the main session can write to the
ledger; and `setup-project` denies edits to agent definitions (`.claude/agents`), so a worker cannot
define an agent with a permission mode of its own.

**What the rules allow** (block `worker-subagents` in `ccbridge/orchestrator_rules/src/60-worker.md`, part of every
builder's prompt): subagents for wide reading only, so the main context stays small; only the main session calls
beacon's tools and checks a subagent's claims before recording them; the main session owns the edits, and at most one
subagent may write, only to files it is given and nobody else touches; a workflow only for reading that one context
cannot hold; never a subagent, or any other way, to get around a refusal.

**Why**: the guards beacon relies on (its hook, the deny rules) were shown to hold inside subagents and
workflow steps, so deeper parallelism does not open a way around them; keeping beacon's channel and the
edits in the main session keeps one actor accountable to the ledger and avoids write conflicts. ccbridge
adds **no** permission rule for this (`runner.beacon_command` passes no `--allowedTools`): auto mode, ccbridge's
default, needs none; outside auto mode Workflow is refused and no allow rule is added to change that, and an allow rule would only skip the auto-mode classifier,
which is what refused the subagents aimed at beacon's files. beacon's deny rules are never loosened. Single jobs (`ccbridge run`, no beacon) get no
such rules in their contract. Tests: `tests/test_contract_subagents.py`.

## Why the board's service is set up so

- **Why it is set up so.** `serve` starts the board and exits, so the service is `Type=oneshot` with `RemainAfterExit=yes`: it
  stays active, and the board and its panes stay in it. `KillMode=process`: stopping or restarting the service never kills the
  board or a pane (systemd's default would kill them all). `Restart=no`: systemd never starts a second board or fights
  a running one. `ManagedOOMPreference=avoid`: when memory runs out, systemd-oomd ends a whole service at once, here the
  board with every pane and job; this makes it pick another one first.

## Running the tests

- Tests (fake `claude` + fake `beacon`, no model): `python3 tests/run_parallel.py` runs the core tests in parallel with
  the standard library (pytest per test class, no xdist; about 45 s on 10 cores), `tests/run_suite.sh` serially: core
  (about 5 minutes, measured 2026-11-22), then the plugin repos' tests against this tree; see CLAUDE.md "Test". The
  core tests load the plugins from the checkouts `CCBRIDGE_MAST_SRC` / `CCBRIDGE_TOKAUDIT_SRC` (default
  beside the main checkout, else `~/ccbridge-mast` / `~/ccbridge-tokaudit`). Task verifies use targeted tests,
  never the whole suite: the orchestrator runs it once, serially, on current main before `task finish`.
