# The run board as a desktop app (Linux)

`ccbridge app` shows the run board in a window of its own (GTK 3 and WebKitGTK 4.1 through Python's `gi`), full screen
and logged in to the Terminal tab. No browser takes part. On a Mac the command says "Linux only".

## Use

- `ccbridge app install`, once, from the main checkout: a launcher in the app menu and an icon on the desktop, marked
  as trusted so that GNOME starts it without a question. `app status` checks them (exit 1: something is missing, old or
  not trusted), `app uninstall` removes them and the icon files. After moving the checkout, install again.
- **Full screen:** F11 switches; the bar at the top has "Exit full screen", "Minimize", "Close" and "Reload". The
  last state is remembered (`~/.ccbridge/app/window.json`).
- **Keys:** F5 does what "Reload" does: it checks the board and the login, then loads the page again with every changed
  script. Ctrl+Shift+C copies, Ctrl+Shift+V pastes, a middle click pastes the selected text. All other keys go to the
  page; Ctrl+R too, it is the shell's history search.
- **Scrolling a Claude pane:** the wheel scrolls the conversation, the input box stays at the bottom and takes what you
  type. To select text for Ctrl+Shift+C or a middle click, hold Shift while you drag; without Shift the drag is Claude
  Code's own selection. A pane started before 26 Dec 2026 may still lose the box: restart it (it keeps the conversation).
- **A held Backspace** goes to the page only as fast as the page takes it, so deleting stops with the key. On a busy page
  it deletes more slowly. A WebKitGTK before 2.40 cannot tell how fast that is: every repeat goes to the page there, and
  deleting can go on after the release (tested only with a stand-in for such a version).
- **After an update of ccbridge** a window that is already open keeps its old page until F5 or "Reload"; changes to the
  window itself (its keys) need the app closed and opened again.
- **One window per user:** a second click brings the open one to the front. Closing it ends only the window: the board,
  its panes and all jobs go on.
- **Links** to other addresses open in the default browser; only the board itself loads in the window. Downloads and
  requests for camera, location or notifications are refused.
- **The board does not answer:** the app runs `ccbridge serve` and shows "Starting the board…"; a failure shows its
  reason and "Try again". A login is given only when the board answers and the port is held by a
  process of your own account that `~/.ccbridge/graph-server.pid` names, checked at the start and at every "Reload".
  Any other program gets none, even one that answers like the board.
- **The window does not open:** run `ccbridge app` in a terminal, it prints the reason; the window's output is in
  `~/.ccbridge/app/app.log`.

## Login

The window's own process makes a login like the one a browser gets from `ccbridge term open` and puts its cookie into
WebKit's memory. The secret is in no URL, command line, log or new file, and the cookie is on no disk. Closing the
window ends that login. After `ccbridge term logout`, "Reload" logs in again. A worker is refused.

Limit: a cookie belongs to the address, not to the process behind it. If the board stops while the window is open and
another program takes its port, the open page's next requests go to that program with the cookie, as in a browser.
A "Reload" that does not find your own board ends that login, and the next good start makes a new one. Until then only
closing the window (its login) or `ccbridge term logout` (all) ends it.

## Renderer

WebKitGTK's DMABUF renderer is known for blank or slow windows with NVIDIA on Wayland, so the app sets
`WEBKIT_DISABLE_DMABUF_RENDERER=1` for its own process only; a value you set yourself wins. Measured on the Linux workstation (two
NVIDIA
cards, 24 Dec 2026), one run each on the same animated page:

| | frames/s | CPU |
|---|---|---|
| WebKit's default | 54 | 63% |
| DMABUF renderer off (the app) | 57 | 39% |

Neither was blank.

On 26 Dec 2026 the Terminal was measured both ways too (the new code of "Speed", 4 to 6 openings and 28 keys each). With the
DMABUF renderer on, a key showed after 133 ms instead of 201 while six panes printed, and going back to a repository took
50 to 74 ms instead of 90 to 111; opening all six was about the same. But its web process can crash (signal 11, in the
NVIDIA driver) just after the window has closed: in 3 of 16 windows of one series, with the old page and the new one alike.
With the app's setting none of 38 windows did. The setting is therefore unchanged.

## Speed

Measured on 26 Dec 2026 in the app's own window in a private GNOME session (see "Tested on Linux"), six panes per
repository, each with a full buffer from a script that prints like Claude Code. Old and new page in turn, on a machine
under heavy load (load average 35 to 91 on 32 processors). Medians in ms:

| from the click | old | new | runs old / new |
|---|---|---|---|
| back to a repository seen before | 1534 to 1954 | 129 to 158 | 14-16 / 14 |
| first opening, first pane | 2082 to 2403 | 412 to 680 | 14-16 / 14 |
| first opening, all six | 2082 to 2417 | 839 to 1244 | 14-16 / 14 |
| the same, every buffer drawn at one size only: first pane | 1124 to 1772 | 398 to 792 | 6-9 / 6-9 |
| the same: all six | 1266 to 1952 | 942 to 1576 | 6-9 / 6-9 |
| key to its echo while six panes print | 376 (9 of 126 keys not seen in time) | 147 (none of 98) | 9 / 7 windows |
| key to its echo, quiet | 61 | 34 | 9 / 7 windows |

- **Where the time went:** a buffer drawn at several sizes changed the font size at each one, and each change laid out the
  whole page (0.7 to 1.0 s in all); then WebKit's frames (0.3 to 0.5 s), building the terminals (0.15 to 0.3 s). Reading the
  text took under 0.15 s and the server's list of panes about 0.05 to 0.2 s.
- **What changed:** the font is set once, after the replay; Claude Code 1 comes first, the others together after it; the last
  two repositories left stay alive (`term_keep.js`; going back starts no pane, only a first opening starts Claude Code 1); while much is printed, output is joined (`term_pace.js`); a terminal's
  changes lay out that terminal only.
- **What limits the first opening:** with buffers of one size the time for all six fell by about a fifth to a quarter, not
  by half. What is left is building six terminals and drawing their first frames.
- **What it costs:** two repositories kept alive hold 12 more sockets and up to about 10 MB (within the spread of the runs).
  Six hidden panes that print take about 9% of one processor in the page's process. A pane without the focus may show its output up to
  0.5 s later while the page prints much.

**The wheel**, 4 runs each (load 79 to 92). "Goes on" is how long the view still moves after the last step:

| | old | new |
|---|---|---|
| scrollback: views a second in a quick spin | 11 to 12 | 32 to 38 |
| full-screen program: views a second | 9 to 13 | 22 to 24 |
| slow full-screen program (20 ms a step): views a second | 6 to 9 | 17 to 19 |

No step is ever held back. A program slower than the wheel (20 ms a step) therefore goes on for about 0.5 s after a quick
spin, as before. A limit that dropped steps there was tried and taken out again: the page cannot tell which redraw answers a
step, and Claude Code redraws by itself while it works, so every rule tried could also hold the wheel over a program at work.

**After the review's fixes**, old and final code in turn, load 11 to 24, ms:

| | old | final | runs |
|---|---|---|---|
| going back to a repository, all six | 334 to 546 | 76 to 136 | 6 / 6 |
| first opening, all six (buffers of one size) | 356 to 912 | 320 to 703 | 6 / 6 |
| key to its echo while six panes print | 28 to 64 | 28 to 48 | 4 / 4 windows |
| key to its echo, quiet | 24 to 31 | 16 to 20 | 4 / 4 windows |
| wheel over a program at work that joins steps: steps that reach it | 400 of 400 | 400 of 400 | 8 / 8 |
| the same: views a second | 30 to 31 | 46 to 47 | 8 / 8 |

**Without the wheel limit, on the final code**, old and final in turn, load 12 to 39; per kind of spin 4 runs each (scrollback
and the slow program's first spin 2), echo 2 windows of 14 keys each, ms unless named:

| | old | final |
|---|---|---|
| wheel over a full-screen program: views a second | 20 to 22 | 48 to 56 |
| scrollback: views a second | 50 to 53 | 77 to 78 |
| wheel over a program at work that joins steps: steps that reach it | 400 of 400 | 400 of 400 |
| wheel over a slow program: goes on, first spin / later | 577 / 553 to 559 | 521 / 513 to 527 |
| key to its echo while six panes print / quiet | 46 to 58 / 25 to 28 | 20 to 28 / 13 |

Going back and first opening were timed just before the last change (going back starts no pane), load 25 to 30, 2 runs each:
81 to 90 against 461 to 614 for going back, 327 to 607 against 433 to 2555 for a first opening with buffers of one size.

Not measured: Claude Code itself, the real screens, other graphics cards.

## Tested on Linux, 24 Dec 2026

In a private GNOME session on Wayland without a screen (1920x1080, on the machine's NVIDIA cards), with a board, home
and port of its own, a plain shell in place of Claude Code, and simulated mouse and keyboard. A worker may neither
open the window nor start a board, so a test script opened it with that check met artificially and ran `serve` the
same way for it: the launcher's own command, `ccbridge app`, ran live only up to its refusal.

- **Window:** starts full screen; F11, the bar's buttons, resize (the shell saw 198x55, then 132x44 characters);
  remembered state; a click on the launcher restores a minimized window; own icon in the dock.
- **Terminal:** typing with all punctuation, Vietnamese through ibus-unikey ("tiếng Việt đây là thử nghiệm": one phrase
  with no comma or full stop, so this run missed the faults found on 25 Dec, see below), copy, paste with accents and several lines, middle-click paste, long output.
- **Login:** present at the start; gone after the close button and after the process was told to end; a new one after
  `term logout` and Reload; none given to another program on the port.
- **Board:** started when none ran (through the test script's `serve`); its failure page and "Try again"; board and
  pane live on after closing.
- **Launcher:** installed into a scratch home, trusted, accepted by `desktop-file-validate`.

**25 Dec 2026, Vietnamese and a held Backspace** (WebKitGTK 2.52.6, ibus-unikey Telex, GNOME 50 on Wayland without a
screen, keys through mutter, a recording program in the pane, a machine under heavy load): whole sentences with commas and
full stops, normal and fast, reach the program exactly. Backspace held for 2 s: the last one reached the program 0 to
0.15 s after the release in all runs but one (0.26 s, the window itself was late then), also at 3840x2160, with a page kept
busy for 60 of every 65 ms, and after 300 typed keys; before, up to 1.6 s. Not counted: two runs on such a page that had not
finished the 300 typed keys at the end of the hold (keys typed before still come first). An idle page gets every repeat.
F5 fetched changed scripts. Not tested: Claude Code itself in the pane, X11.

**Not tested:** a click on the icon in the real desktop session (with `ccbridge app` and `ccbridge serve` themselves),
the two real screens, and the board with real Claude Code panes in this window.
