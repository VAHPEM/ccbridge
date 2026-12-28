# ccbridge-window: the run board of another machine, on Windows, macOS and Linux

A small program that shows the run board of another machine in a window of its own. It starts `ssh HOST ccbridge app dial` and
speaks to the board through that one pipe. It opens no port, has no sign-in page and is no web version. The design is in
`docs/design/APP-ONLY.md`, section 6.

**Which window?** The board of the same machine (Linux): `ccbridge app`. The board of another machine, on Windows, macOS or Linux: this program.

| system | state |
|---|---|
| Windows 11, x86-64 | built and measured in a lab, see "Measured" |
| Linux, x86-64 | built and measured in a lab on Ubuntu 26.04 only, see "Measured" |
| macOS | **not built, not tried** |

## Use

- **Needed:** an ssh program (Windows has the OpenSSH client; macOS has ssh; Linux: the package `openssh-client`), on Windows also the
  Microsoft Edge WebView2 Runtime, on Linux WebKitGTK (`libwebkit2gtk-4.1-0`) and `xdg-open` for links, and a
  key that works for `ssh HOST` without a password question. ccbridge and its board (`ccbridge serve`) run on the other machine.
- **First start:** the window asks for the machine: a name from your `~/.ssh/config` or `user@host`. Connect once in a terminal before
  that, compare the machine's key and accept it: this program never accepts an unknown key.
- **Another machine:** menu "Connection", "Another machine…". `ccbridge-window HOST` opens a host's window at once and does not change
  the one that is kept. Each host has one window; a second start brings it to the front.
  On GNOME a second start from outside the desktop (a script) shows the window, but it gets the keyboard only at a click.
- **Copy and paste in a pane:** Ctrl+Shift+C and Ctrl+Shift+V, as in `ccbridge app` (Ctrl+C goes to the program there); on macOS
  Cmd+C and Cmd+V.
- **When the line breaks** the window says so and tries again after 1, 2, 4, 8, 15 and then every 30 seconds. Panes attach again. An
  action whose answer was lost is not sent again; the page says that it may have been done.
- **What is kept:** the host in `window.json`, in the system's folder for settings (`%APPDATA%\com.vahpem.ccbridge.window`,
  `~/Library/Application Support/com.vahpem.ccbridge.window`, `~/.config/com.vahpem.ccbridge.window`), and the web view's
  own data for each host in the folder for local data. The login of a connection is kept in memory only and ends with it.

## Build

Rust 1.89 or newer. `Cargo.lock` names every crate with its checksum; `cargo` downloads them. Nothing else of ccbridge needs Rust.

    cd client
    cargo test --locked
    cargo build --release --locked        # target/release/ccbridge-window

- **On Ubuntu:** the packages `libwebkit2gtk-4.1-dev` and `build-essential`.
- **For Windows, on Ubuntu** (this is how the measured program was built): the package `gcc-mingw-w64-x86-64`, the Rust target
  `x86_64-pc-windows-gnu`, then `cargo build --release --locked --target x86_64-pc-windows-gnu`. This build needs `WebView2Loader.dll`
  (x64, from Microsoft's WebView2 SDK) beside the program.
- **On Windows** with Microsoft's compiler (`x86_64-pc-windows-msvc`): not tried.

### macOS: not built, not tried

The source has its parts for macOS: the menu with Edit (copy and paste), links through `/usr/bin/open`, a web view store for each host
(from macOS 14 on), the origins `ccbridge://localhost` and `ccbstart://localhost`. No compiler has seen them. On a Mac:

1. `xcode-select --install`, and Rust 1.89 or newer from rustup.rs.
2. `cd client && cargo test --locked && cargo build --release --locked`
3. `ssh HOST ccbridge app dial < /dev/null | head -c 60` must print a line with `{"v": 1` and ask nothing.
4. `./target/release/ccbridge-window`, type the host, and look at: the board; a pane with typing, copy (Cmd+C) and paste (Cmd+V); a web
   link; a wrong host; Wi-Fi off for 2 minutes; the second start; after closing, `pgrep -fl "app dial"` must find nothing.
5. `python3 tests/probe.py` (its first lines say how): what a page may do. The rule that keeps the web view off the network
   is a switch of WebView2. On macOS only the refused navigation and the board's own Content-Security-Policy do it: look at this first.

It is a bare program, not an `.app`: no icon in the Dock, no signature. That is open, with an installer and updates for every system.

## How it is made

| file | what |
|---|---|
| `src/main.rs` | the window, its two origins (start page, board), links, menu |
| `src/keep.rs` | keeps the line to one host: connects, says why not, connects again |
| `src/ssh.rs` | ssh's arguments, its end, its failures as sentences |
| `src/host.rs` | the text a person types, where it is kept, one window for each host |
| `src/line.rs` | frames, streams and credit (the other end is `ccbridge/boarddial.py`) |
| `src/web.rs`, `src/panes.rs`, `src/calls.rs` | requests, panes, and the one thread that makes all calls into the page |
| `src/board.rs` | tests only: the other end of a line |
| `page/` | the start page |
| `icons/make.py` | makes the icon from ccbridge's own |
| `tests/frames.json` | frames that `cargo test` and `tests/test_client_source.py` both read |
| `tests/probe.py` | a page that tries what a page must not be able to do |

- **All calls into the page go through one thread, in order.** Without it 20 MB came whole but in the wrong order.
- **The page has no more power than in a browser.** Tauri's commands are refused for it, permissions, downloads and new windows too. Only the
  board's own origin loads: the program adds a policy of its own to every answer of the board, and the web view has no network (Windows:
  switches of its browser; Linux: a proxy that cannot be reached; macOS: the policy alone). A web link (http, https) opens in the
  person's browser when a person clicks it, never by a script.
- **Only the web view that is shown is answered,** so that a page of the host before never reaches the next one.
- **Closing ends every ssh** that was started, also one that is just starting or just ending.
- **Windows:** ssh is `System32\OpenSSH\ssh.exe`, else the first `ssh.exe` in an absolute folder of `PATH`, never one beside the program or
  in the current folder. It is started without a console window. The system's ssh (9.5) sometimes hangs without a word when the
  command on the other side ends at once, so a first try that is silent for 12 s is ended and made once more.

## Measured

27 Dec 2026, in a lab: the board on Ubuntu, a real SSH line with a round trip of 40 ms. Every run is counted; the numbers are the range
over the runs. Windows ran the program built on Ubuntu for `x86_64-pc-windows-gnu`.

| | Windows 11, 5 of 5 runs | Ubuntu 26.04, 3 of 3 runs | bar |
|---|---|---|---|
| key to echo in a pane | 48 to 53 ms | 48 to 51 ms | 70 ms |
| the same beside 20 MB of output | 49 to 53 ms | 45 to 46 ms | 70 ms |
| start until the first page is there | 1.4 to 2.7 s | 1.8 to 2.2 s | 5 s |
| 20 MB of output, whole and in order | 3.5 to 3.7 s | 3.2 to 3.4 s | whole |
| failed HTTP checks, listening ports | 0, 0 | 0, 0 | 0, 0 |
| the program's files | 12.8 MB | 7.2 MB | |
| memory with the web view, first page / after the run | 392 / 511 MB | 732 / 868 MB | |

Tried by hand with the measured program, on Windows: ssh ended while a pane prints, 2 minutes without network, closing (no process left); on
Ubuntu: the first start, a wrong host, a text that would be an option of ssh, copy and paste, a second start, a web link, closing. On
both: `tests/probe.py`. With earlier builds of this source, on Windows: the first start, a wrong host, copy and paste, a second start.
`cargo test`: 52 tests, on Ubuntu.

The last build differs from the measured one by one repair only: the program's script does nothing in a frame of the page, and the program's
policy allows no frame. It was looked at with `cargo test`, one run on each system (within the bars) and, on Windows, `tests/probe.py` with a click.

Not measured: slower lines, other versions of Windows, a real sleep of the machine, macOS.
