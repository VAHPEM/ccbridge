# The run board as a desktop app (Linux)

`ccbridge app` shows the run board in a window of its own (GTK 3 and WebKitGTK 4.1 through Python's `gi`), full screen
and logged in to the Terminal tab. This window is the only way to the board: no browser shows it. **On a Mac** there is no
board and no window (the command says "Linux only"); the command line works there, and `ccbridge task show ID` prints a
task's state.

## Install and open

```bash
ccbridge app install      # once, from the main checkout: a launcher in the app menu and an icon on the desktop
ccbridge app              # open it (or click the icon)
```

It needs `python3-gi`, `gir1.2-gtk-3.0` and `gir1.2-webkit2-4.1` (Ubuntu's desktop has them). A board that is not running is
started first.

## Use

- **The launcher:** `ccbridge app install` marks it as trusted, so that GNOME starts it without a question. `app status` checks them (exit 1: something is missing, old or
  not trusted), `app uninstall` removes them and the icon files. After moving the checkout, install again.
- **Go straight to a page:** `ccbridge app open <plan | task | repository>` shows it in the open window, or opens a window
  there. Give an id or its start, or a repository's name or path; an id wins over a name. Nothing has that name: exit 1.
  Several do: exit 2 and their list. ccbridge's own lines (`run board: ccbridge app open …`) are this command, to copy.
- **Full screen:** F11 switches; the bar at the top has "Exit full screen", "Minimize", "Close" and "Reload". The
  last state is remembered (`~/.ccbridge/app/window.json`).
- **Keys:** F5 does what "Reload" does: it checks the board and the login, then loads the page again with every changed
  script. Ctrl+Shift+C copies, Ctrl+Shift+V pastes, a middle click pastes the selected text. All other keys go to the
  page; Ctrl+R too, it is the shell's history search.
- **Scrolling a Claude pane:** the wheel scrolls the conversation, the input box stays at the bottom and takes what you
  type. A pane started before 26 Dec 2026 may still lose the box: restart it (it keeps the conversation).
  - **Faster or slower:** type `/scroll-speed` in a Claude pane. It changes that pane at once and saves the speed for
    ever, for all your Claude Code sessions (its scale ends at 10). A saved speed wins over ccbridge's.
  - Without a saved speed a pane scrolls 6 lines per notch. `ccbridge config pane_scroll_speed=10` changes that: a
    number above 0, at most 20. It counts for panes started afterwards; a running pane keeps its speed until you stop
    and start it.
- **Copy and paste in a pane, by hand:** drag over the text, press Ctrl+Insert or Ctrl+Shift+C; paste with Shift+Insert or
  Ctrl+Shift+V. Nothing is copied by itself: letting go of the button only leaves the text highlighted, and with nothing
  highlighted the copy key does nothing. You get the text as it was when you let go, also when the pane has printed over
  it since. A click, a key, a paste or, in a Claude pane, the wheel ends the highlight. A double click selects a word, a
  triple click a line. A drag selects only what is on the screen: it does not scroll, so copy a longer text in pieces.
  (As everywhere on Linux, highlighted text can also be pasted with the middle click; that is not the clipboard.)
  Shift+drag still works. A page that is already open gets this with F5; no pane needs a restart.
- **A held Backspace** goes to the page only as fast as the page takes it, so deleting stops with the key. On a busy page
  it deletes more slowly. A WebKitGTK before 2.40 cannot tell how fast that is: every repeat goes to the page there, and
  deleting can go on after the release (tested only with a stand-in for such a version).
- **After an update of ccbridge** a window that is already open keeps its old page until F5 or "Reload"; changes to the
  window itself (its keys) need the app closed and opened again.
- **One window per ccbridge home:** a second click brings the open one to the front. Closing it ends only the window: the board,
  its panes and all jobs go on.
- **Log out:** closing the window ends its login. `ccbridge term logout` ends every login and closes every open terminal
  connection; the panes' programs go on. F5 logs in again.
- **Links** to other addresses open in the default browser; only the board itself loads in the window. Downloads and
  requests for camera, location or notifications are refused.
- **The board does not answer:** the app runs `ccbridge serve` and shows "Starting the board…"; a failure shows its
  reason and "Try again". A login is made only when a board of your own account holds the socket, checked at the start and
  at every "Reload" (`boardsock`). While the board is down or restarts, the window stays usable and its pages and panes come
  back by themselves; only a page that is loaded in that time ends on the failure page. If "Try again" does not help, run
  `ccbridge serve` in a terminal (it starts the board or prints the reason) and `ccbridge doctor`; the board's own output is
  in `~/.ccbridge/graph-server.log`. If the pages come but the panes do not, press F5; if they still do not, close the window
  and open it again.
- **The window does not open:** run `ccbridge app` in a terminal, it prints the reason; the window's output is in
  `~/.ccbridge/app/app.log`.

## How the window reaches the board

Over the board's Unix socket (`~/.ccbridge/run/board.sock`), never over TCP. The contract is `docs/design/APP-ONLY.md`,
sections 4 and 5.

- **Pages and `/api/*`:** WebKit asks for `ccbridge://board/...` and the window answers (`deskapp_scheme.py`). The request
  waits on a thread, never on GTK's loop: 12 threads for reads (time limit 60 s), 32 for actions, which have no limit, so
  the page hears how a long restart ended. No answer from the board is a 502 (504 for a read over its limit) with the reason
  as JSON. If the page itself gets that, the window shows the reason with "Try again"; it keeps the reason by the request's
  address, because WebKitGTK hands back no headers for an answer of the window's own scheme.
- **Panes:** the page's `web/transport.js` posts messages to the window; `deskapp_panes.py` holds one WebSocket over the
  socket for each pane and hands output back as calls of `ccbTransport.deliver`: at most two at once, 256 KiB each, in which
  the panes with output have equal shares. The first 512 KiB of a pane just opened may go beyond the two (16 at most): the
  page draws a frame between two calls, and six panes opened together would come up one after the other. Up to 32 MiB per pane wait for a busy page, then the board waits. A new page
  (at `COMMITTED`), a crashed page or a closed window ends the page's streams. Not the start of a load: WebKit may give it up
  (an outside link clicked while the board is slow), and then the old page and its panes go on.
- **`web/transport.js`** is the only page file that knows the way: `fetch` for requests, which the window answers, and the
  window's `ccbShell` for panes. There is no second way for a browser.
- **No network at all** (`deskapp_scheme.no_network`): WebKit used to connect to the host of an outside link as it was
  clicked, although the default browser opens it. Its features that connect ahead are off, and all else a page may bring is
  sent to a proxy address which the kernel refuses, so there is no look-up of a name either. Measured 26 Dec 2026
  (WebKitGTK 2.52.6) with a library that logs each `connect` and look-up: links, preconnect, images, frames, `WebSocket` and
  beacons, also on a page without the board's content policy: no connection, no look-up, only attempts at that address. With
  only one of the two layers a click makes none either.
- **Without a window:** `tests/chrome_shell.py` gives headless Chrome the same shell over the window's own two modules.

## Login

A worker runs under your account too, so the board asks for a login before it shows or types into a pane. The window's own
process makes one (`deskapp.mint`) and keeps it in its own memory. It adds it to each request to the board as the header
`X-CCB-Login` and drops what a page sends in its place (that header, `Cookie`, `Host`, `Origin`, `Sec-*`), so neither the
page nor WebKit ever has it. It is in no address, command line or log; on disk is only its SHA-256 with an expiry, 30 days
ahead and moved on while the login is used. Closing the window ends it. After `ccbridge term logout`, "Reload" logs in again. A
worker is refused. A "Reload" that finds another program on the socket ends the login, and the next good start makes a new
one.

## From another machine

`ccbridge app dial` is the board's end of a connection over SSH. A client there starts `ssh HOST ccbridge app dial` and speaks
to the board through that one pipe, pages and panes together; SSH proves who it is, and nothing listens on the network. The
command makes a login for the connection and revokes it when the pipe ends.

**Its limits:** it is prepared only. No app for another machine exists yet, and it was tried over a pipe on one machine, not
over a real SSH line. It prints frames for a program, nothing for a person. It starts no board: without one it says so (exit 1).
A worker is refused. The frames are in `docs/design/APP-ONLY.md`, section 6.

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
- **Tried on 28 Dec 2026 for a key's echo while six panes print, and not kept:** the panes without the focus drawn one after the other,
  and drawn only once in 0.95 s, all together, while keys are typed or the pointer moves. In turn in one window (180 keys each, load 72 to 136,
  no graphics card) main took 95 ms (nine of ten under 564), once in 0.95 s 145 (594); never drawing the others at all 80 (255) against
  92 (247). So how often the other panes are drawn does not decide it. A key's way behind the page (window process, board, terminal
  server, pane host, program and back) took 2.8 ms; the rest is the wait for the page's thread, its frame and the way to the screen.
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

### Measured in the tool's test window, 28 Dec 2026

`python3 tests/tools/ui_latency.py` (`--help`; `--old TREE --new TREE`: two trees in turn). **The test window, not the app's**: the
board's page with made-up data, 3840x2160 at 150 %, 20 samples each, load 6 to 17 on 32 processors, no graphics card. Medians in ms,
from before the made-up repository rows listed their panes and the machine's line was there, as in the app (new runs: only at load 55 to 100):

| | panes quiet | six panes printing |
|---|---|---|
| pointer to a plain GTK box, no page (the floor); hover: the row's new colour | 17; 22 | 28; 38 |
| plan list opened again: first rows; all fully clear (the names are kept from before) | 168; 307 | 299; 360 |
| first opening: frames; Claude Code 1; all panes | 148; 744; 1339 | 314; 697; 1423 |
| back to a kept repository: frames; all panes | 149; 151 | 133; 137 |
| Plans page; Eureka page: first real row | 497; 98 | 560; 192 |
| a key to its echo | 40 | 43 |

- **Where a hover's time goes** (medians, quiet / printing): to the window's event 0.7 / 15, waiting for the page's thread and its next
  frame 0 / 0.1, style and layout 0 / 0, painting 1.8 / 2, on to GTK 0.8 / 1.1, copying to the window 0.3 / 0.3, the compositor 19 / 18
  (12 to 19 with a graphics card). Assumed, not measured: the wait before the event is the compositor's, busy with the panes' drawings.
- **The screen's recording loses frames**: mutter records an area at most 60 times a second and leaves out a drawing that comes sooner, for
  good; that looked like hovers of 0.3 to 0.5 s. The tool makes the compositor draw once more; anything else that reads one must too.
- `--real` (the app's window; only an orchestrator may start it) is proved, the Eureka page too: its numbers are below. The floor
  (a plain GTK box) is only in the test window, so `--real` gives no line for it.
- **Lost clicks**: the page draws a row anew between press and release, and the click opens nothing. The tool tells it from the pictures: a
  pane's status line keeps its colour while the pane prints, so what opens over it hides it (or the plan list's ground dims it). After 20 s it clicks again, three times at
  most; the result counts such clicks for each tree, state and group (JSON: `clicks`), never as a time. A lost click on a repository is a
  missed sample too.
- A group that fails does not end the run (JSON: `failed`, exit code 1). `--shots DIR` keeps pictures for a person: the open plan list, a
  change of repository, the Plans and the Eureka page, and the moment of a failure (`...-failed.png`).

### Measured in the app's window, 28 Dec 2026

`--real`, 3840x2160 at 150 %, load 7 to 55 on 32 processors with other work running, the order of the trees swapped every run.
Old: before the plan "The board answers at once" (d7b772b5); new: 8ef7fb4f. Milliseconds, median / p90 / maximum:

| | old | new | samples each |
|---|---|---|---|
| six panes printing: hover, the row's new colour | 39 / 150 / 229 | 23 / 115 / 199 | 64 |
| printing: plan list, first rows | 176 / 286 / 382 | 55 / 148 / 231 | 64 |
| printing: plan list, all fully clear | 176 / 286 / 382 | 73 / 194 / 252 | 64 |
| printing: a key to its echo | 54 / 172 / 329 | 55 / 192 / 456 | 240 |
| printing: first opening of a repository, frames | 254 / 429 / 463 | 237 / 358 / 492 | 36 |
| printing: back to a kept repository, frames | 183 / 296 / 449 | 201 / 372 / 473 | 36 |
| printing: Plans page; Eureka page | 299 / 462 / 506; 218 / 370 / 407 | 244 / 422 / 575; 245 / 408 / 500 | 36 |
| quiet: first opening of a repository, frames | 206 / 263 / 289 | 111 / 220 / 568 | 36 |
| quiet: back to a kept repository, frames | 172 / 212 / 225 | 142 / 215 / 376 | 36 |
| quiet: Plans page; Eureka page | 479 / 623 / 1007; 135 / 505 / 699 | 149 / 619 / 693; 103 / 642 / 704 | 36 |

- **The aims:** plan list under 100 ms (median: met); hover median under 50 ms (met) and p90 under 100 ms (**missed**, 115);
  change of repository under 100 ms (**missed**: 111 quiet, 237 printing); a key not slower (met).
- **No difference is shown** while printing for going back to a kept repository, the Eureka page and the first opening (95 % range
  of the difference of the medians, runs drawn again: -29 to 90, -14 to 72, -156 to 19 ms).
- What remains of a change of repository is mostly the processor painting nearly the whole window (the app paints without the
  graphics card).
- Not measured: macOS, ARM64, other graphics cards, a real Claude Code in the panes.

## Tested on Linux, 24 Dec 2026

This run is from before the board left its port for the socket. In a private GNOME session on Wayland without a screen
(1920x1080, on the machine's NVIDIA cards), with a board, home and port of its own, a plain shell in place of Claude Code, and simulated mouse and keyboard. A worker may neither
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
