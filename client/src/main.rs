//! `ccbridge-window [HOST]`: the run board of another machine in a window, on Windows, macOS and Linux: one source for all three.
//! The board of the same machine has a window of its own, `ccbridge app` (Linux).
//! Two pages, two origins: the start page of this program (which host, what went wrong) and the board, which comes over ssh.
//! The board's messages (`ccbShell.post`) come as numbered requests of its own origin, not over Tauri's IPC, which is off for both pages.
//! The answers are calls of `ccbTransport.deliver` by the webview's own "run this script".
#![cfg_attr(windows, windows_subsystem = "windows")]
#[cfg(test)]
mod board;
mod calls;
mod host;
mod keep;
mod line;
mod panes;
mod ssh;
mod web;
use calls::{caller, Done};
use keep::{Keeper, Phase, View};
use panes::Shared;
use serde_json::json;
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};
use tauri::http::{Request, Response};
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::webview::{NewWindowResponse, PermissionResponse, WebviewWindow, WebviewWindowBuilder};
use tauri::{AppHandle, Manager, RunEvent, UriSchemeResponder, Url, WebviewUrl};
use web::{request, Headers, Trouble};

const BODY_MAX: usize = 64 * 1024;
const READ: Duration = Duration::from_secs(60);
const DROP: [&str; 9] = ["x-ccb-login", "cookie", "host", "origin", "accept-encoding", "connection", "content-length", "transfer-encoding", "upgrade"];
const BACK: [&str; 4] = ["content-length", "connection", "transfer-encoding", "set-cookie"];
const SHELL: &str = "/.shell/";
const BOARD: &str = if cfg!(windows) { "http://ccbridge.localhost/" } else { "ccbridge://localhost/" };
const START: &str = if cfg!(windows) { "http://ccbstart.localhost/" } else { "ccbstart://localhost/" };
const START_CSP: &str = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
/// Windows: WebView2 sends the request for a foreign address before it hears that the window refuses it (measured). So its browser
/// finds no machine at all: the board comes over ssh, never over its network. WebRTC asks no resolver, so it has a switch of its own.
/// The first part is what `wry` would have set.
const ALONE: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --no-proxy-server --host-resolver-rules=\"MAP * ~NOTFOUND\" --webrtc-ip-handling-policy=disable_non_proxied_udp";
/// Linux: the same by a proxy that cannot be reached, as in `ccbridge app` (the kernel refuses this address, nothing is sent).
#[cfg(target_os = "linux")]
const NOWHERE: &str = "http://255.255.255.255:9";
/// Goes with every answer of the board, beside the board's own policy (both hold): a host that sends none gives its page no more power.
/// The board has no frames. A policy does not stop an `about:blank` one, so what runs in every frame must hold by itself, see INIT.
const PAGE_CSP: &str = "default-src 'self' 'unsafe-inline' data: blob:; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'";
/// In every frame: no WebRTC. Windows has the switch above; elsewhere this is all there is.
const NO_RTC: &str = r#"for (const k of ["RTCPeerConnection", "webkitRTCPeerConnection"]) try { delete window[k]; } catch (e) { /* not there */ }"#;
/// Runs before the page's own scripts. SECRET is a new one for each start; it goes only into the body of `/.shell/open`, so the page
/// cannot say that a person clicked.
const INIT: &str = r#"(() => {
  "use strict"; // stays the first line, else a function of the page that is called from here could read this text, and the secret in it, by its `caller`
  // WebView2 runs this in every frame too. Version 152 does so before the page can touch the frame's window (measured), but nothing
  // promises that, and after it the page can have replaced all that is used below. `window` and `top` it never can.
  if (window.top !== window) return;
  if (!/^(ccbridge:\/\/localhost|http:\/\/ccbridge\.localhost)\//.test(location.href)) return;
  const load = Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("");
  let n = 0;
  const go = window.fetch.bind(window);
  const post = (text) => { go("/.shell/" + load + "/" + n++, { method: "POST", body: String(text) }).catch(() => {}); };
  Object.defineProperty(window, "ccbShell", { value: Object.freeze({ post }) });
  post("");
  // Ctrl+C belongs to the program in a pane; Ctrl+Shift+C copies, as in the Linux window (Ctrl+Shift+V pastes by itself).
  const any = (e) => e.preventDefault(); // copy also what only the page itself knows as selected
  window.addEventListener("keydown", (e) => {
    if (!e.isTrusted || !e.ctrlKey || !e.shiftKey || e.altKey || e.metaKey || e.key.toLowerCase() !== "c") return;
    e.preventDefault();
    e.stopImmediatePropagation();
    document.addEventListener("beforecopy", any, true);
    try { document.execCommand("copy"); } finally { document.removeEventListener("beforecopy", any, true); }
  }, true);
  // A link that a person clicked, once the page's own handlers have let it pass: the program opens it in the person's browser.
  const later = window.setTimeout.bind(window), home = location.origin + "/";
  const target = (e) => {
    const a = e.isTrusted && e.button < 2 && e.target instanceof Element && e.target.closest("a[href]"), to = a ? String(a.href) : "";
    return /^https?:/i.test(to) && !to.startsWith(home) ? to : "";
  };
  // The web view must not follow the link as well: when WebView2 refuses a new window it ends requests of the page that are on their
  // way (measured), this message among them. The 50 ms are for a page that stops the event before it gets to `stay`.
  let ours = null;
  const stay = (e) => { if (!e.defaultPrevented && target(e)) { ours = e; e.preventDefault(); } };
  const link = (e) => {
    const to = target(e);
    if (!to) return;
    later(() => { if (!e.defaultPrevented || e === ours) go("/.shell/open", { __proto__: null, method: "POST", body: "SECRET " + to }).catch(() => {}); }, 50);
  };
  for (const kind of ["click", "auxclick"]) {
    window.addEventListener(kind, link, true);
    window.addEventListener(kind, stay);
  }
})()"#;
/// A line of text over the board's page; without a text it goes. The page's own scripts and styles stay as they are.
const BANNER: &str = r##"((text) => {
  const id = "ccbridge-window-says";
  let e = document.getElementById(id);
  if (!text) { if (e) e.remove(); return; }
  if (!e) {
    e = document.createElement("div");
    e.id = id;
    e.setAttribute("role", "status");
    Object.assign(e.style, { position: "fixed", left: "50%", top: "8px", transform: "translateX(-50%)", zIndex: "2147483647", padding: "6px 14px",
      background: "#9e6a03", color: "#fff", font: "14px system-ui, sans-serif", borderRadius: "6px", pointerEvents: "none" });
    (document.body || document.documentElement).append(e);
  }
  e.textContent = text;
})"##;

/// Puts the page's messages back in order; a new page (its first message says so) ends the old one's panes.
#[derive(Default)]
struct Order {
    load: String,
    old: Vec<String>,
    next: u64,
    wait: BTreeMap<u64, String>,
}

impl Order {
    /// -> (it is a new page, the messages whose turn it is)
    fn take(&mut self, load: &str, n: u64, text: String) -> (bool, Vec<String>) {
        if self.old.iter().any(|x| x == load) {
            return (false, vec![]);
        }
        let new = self.load != load;
        if new {
            let before = std::mem::replace(&mut self.load, load.to_string());
            self.old.push(before);
            self.next = 0;
            self.wait.clear();
        }
        self.wait.insert(n, text);
        let mut out = Vec::new();
        while let Some(text) = self.wait.remove(&self.next) {
            self.next += 1;
            out.push(text);
        }
        (new, out)
    }
}

/// The window that is shown. Each host has a browser folder of its own, so that what the page keeps is not mixed.
#[derive(Default)]
struct Shown {
    label: String,
    count: usize,
    host: Option<String>,
    board: bool,
    /// Counts the loads of the board's page: only the last one can fail for the window.
    loads: u64,
    /// The board's page did not come: why. The line may be up all the same.
    silent: Option<String>,
}

impl Shown {
    /// Is a request that the web view `label` makes for the board's (or the start page's) origin answered? Only one of the web view that
    /// is shown: a page of the host before must not reach the new host with its login.
    fn answers(&self, label: &str, board: bool) -> bool {
        self.label == label && self.board == board
    }

    fn show_board(&mut self) {
        self.board = true;
        self.silent = None;
    }

    /// The load of the board's page with this number has no answer. -> the window has to show the start page
    fn fails(&mut self, load: u64, why: &str) -> bool {
        let last = self.board && load == self.loads;
        if last {
            self.silent = Some(why.to_string());
        }
        last
    }
}

struct Program {
    app: AppHandle,
    folder: PathBuf,
    panes: Shared,
    keeper: OnceLock<Arc<Keeper>>,
    order: Mutex<Order>,
    shown: Mutex<Shown>,
    /// The host of the command line: it is not kept for the next start, unless the person types it.
    given: Mutex<Option<String>>,
    secret: String, // for INIT, in the board's page
    token: String, // for the start page; another one, so that neither page's knowledge serves at the other
    claim: Mutex<Option<host::Claim>>,
    link: Mutex<Option<Instant>>,
    say: Box<dyn Fn(String, Done) + Send + Sync>,
}
type Prog = Arc<Program>;

fn answer(status: u16, headers: Headers, body: Vec<u8>) -> Response<Vec<u8>> {
    let mut r = Response::builder().status(status);
    for (k, v) in headers.iter().filter(|(k, _)| !BACK.contains(&k.to_ascii_lowercase().as_str())) {
        r = r.header(k, v);
    }
    r.body(body).unwrap_or_else(|_| Response::builder().status(502).body(Vec::new()).unwrap())
}
fn from_board(status: u16, mut headers: Headers, body: Vec<u8>) -> Response<Vec<u8>> {
    headers.push(("Content-Security-Policy".into(), PAGE_CSP.into()));
    answer(status, headers, body)
}
fn own(status: u16, kind: &str, body: Vec<u8>) -> Response<Vec<u8>> {
    let headers = [("Content-Type", kind), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", START_CSP)];
    answer(status, headers.map(|(k, v)| (k.into(), v.into())).to_vec(), body)
}
fn error(status: u16, why: &str) -> Response<Vec<u8>> {
    own(status, "application/json; charset=utf-8", json!({ "error": why }).to_string().into_bytes())
}

/// What the page hears when there is no answer: whether an action was sent, and never that it can simply be repeated.
fn trouble(why: Trouble, read: bool) -> (u16, String) {
    match (why, read) {
        (Trouble::NotSent(_), true) => (502, "No connection to the other machine.".into()),
        (Trouble::NotSent(_), false) => (502, "No connection to the other machine. The action was not sent.".into()),
        (Trouble::Lost, true) => (502, "The board ended before it answered.".into()),
        (Trouble::Lost, false) => (502, "The board ended before it answered. The action may have been done: look before you repeat it.".into()),
        (Trouble::TooLong, _) => (502, "The board's answer is too long.".into()),
        (Trouble::Late, _) => (504, "The board did not answer in time.".into()),
    }
}

/// Does this request of the start page's origin come from the start page? While the window changes over, the board's page still runs.
/// What acts (POST) shows the token that only the start page can read. An origin that is named must be its own; `null` is another one, and
/// WebKitGTK names none at all, so that alone cannot tell the two pages apart.
fn of_start(method: &str, origin: Option<&[u8]>, token: Option<&[u8]>, own: &str) -> bool {
    origin.is_none_or(|o| o == START.trim_end_matches('/').as_bytes()) && (method == "GET" || token == Some(own.as_bytes()))
}

/// The address in a message of `INIT`, when the message has this program's secret and the address is one for the person's browser.
fn clicked(secret: &str, text: &str) -> Option<Url> {
    text.strip_prefix(secret)?.strip_prefix(' ')?.parse().ok().filter(|u| way(u) == Way::Browser)
}

fn start_html(token: &str) -> Vec<u8> {
    include_str!("../page/start.html").replace("TOKEN", token).into_bytes()
}

/// 128 bits that only this process knows.
fn secret() -> String {
    use std::hash::{BuildHasher, Hasher, RandomState};
    let one = |n: u64| {
        let mut h = RandomState::new().build_hasher(); // seeded by the system
        h.write_u64(n);
        h.finish()
    };
    format!("{:016x}{:016x}", one(1), one(2))
}

/// The headers of the page's request that go to the board, with the login that the page never sees.
fn to_board<'a>(headers: impl Iterator<Item = (&'a str, &'a [u8])>, login: String) -> Headers {
    let mut out: Headers = headers.filter(|(k, _)| !DROP.contains(k) && !k.starts_with("sec-"))
        .map(|(k, v)| (k.to_string(), String::from_utf8_lossy(v).into_owned())).collect();
    out.push(("X-CCB-Login".into(), login));
    out
}

/// What to do with an address: the two pages of this program, a link for the person's browser, or nothing.
#[derive(Debug, PartialEq)]
enum Way {
    Board,
    Start,
    Browser,
    Drop,
}
fn way(u: &Url) -> Way {
    let at = |base: &str| Url::parse(base).is_ok_and(|b| b.scheme() == u.scheme() && b.host_str() == u.host_str() && b.port() == u.port());
    let plain = u.username().is_empty() && u.password().is_none();
    match u.scheme() {
        _ if plain && at(BOARD) => Way::Board,
        _ if plain && at(START) => Way::Start,
        "http" | "https" if u.host_str().is_some_and(|h| !h.ends_with("ccbridge.localhost") && !h.ends_with("ccbstart.localhost")) => Way::Browser,
        _ => Way::Drop,
    }
}

impl Program {
    fn keeper(&self) -> &Arc<Keeper> {
        self.keeper.get().expect("set before the first window")
    }
    fn window(&self) -> Option<WebviewWindow> {
        let label = self.shown.lock().unwrap().label.clone();
        self.app.get_webview_window(&label)
    }

    // ---- the board's origin
    fn board(self: &Arc<Self>, label: &str, req: Request<Vec<u8>>, to: UriSchemeResponder) {
        let (method, path) = (req.method().to_string(), req.uri().path_and_query().map_or("/", |p| p.as_str()).to_string());
        if req.uri().host() != Some("localhost") || !self.shown.lock().unwrap().answers(label, true) {
            return to.respond(error(403, "another origin"));
        }
        if req.headers().contains_key("service-worker") {
            return to.respond(error(403, "no service workers")); // it would read what INIT sends
        }
        if path == "/.shell/open" {
            if let Some(u) = std::str::from_utf8(req.body()).ok().filter(|_| method == "POST").and_then(|t| clicked(&self.secret, t)) {
                self.browse(&u);
            }
            return to.respond(answer(204, vec![], vec![]));
        }
        if let Some(rest) = path.strip_prefix(SHELL) {
            if let ("POST", Some((load, n)), Ok(text)) = (method.as_str(), rest.split_once('/'), String::from_utf8(req.into_body())) {
                if let Ok(n) = n.parse() {
                    let mut o = self.order.lock().unwrap(); // held until the messages are given: they stay in order
                    let (new, texts) = o.take(load, n, text);
                    if new {
                        self.panes.reset();
                    }
                    texts.iter().for_each(|t| self.panes.message(t));
                }
            }
            return to.respond(answer(204, vec![], vec![]));
        }
        if req.body().len() > BODY_MAX {
            return to.respond(error(413, "The request is too long."));
        }
        let (read, page) = (method == "GET" || method == "HEAD", method == "GET" && (path == "/" || path.starts_with("/?")));
        let load = if page {
            let mut s = self.shown.lock().unwrap();
            s.loads += 1;
            s.loads
        } else {
            0
        };
        let me = self.clone();
        let done: web::Done = Box::new(move |r| {
            to.respond(match r {
                Ok(web::Answer { status, headers, body }) => from_board(status, headers, body),
                Err(why) => {
                    let (status, text) = trouble(why, read);
                    if page && me.shown.lock().unwrap().fails(load, &text) {
                        me.to_start(); // the start page says why
                    }
                    error(status, &text)
                }
            })
        });
        match self.keeper().up() {
            Some((line, login)) => {
                let headers = to_board(req.headers().iter().map(|(k, v)| (k.as_str(), v.as_bytes())), login);
                request(&line, &format!("{method} {path}"), headers, req.into_body(), read.then_some(READ), done)
            }
            None => done(Err(Trouble::NotSent(String::new()))),
        }
    }

    // ---- the start page's origin: only while it is shown
    fn start_page(self: &Arc<Self>, label: &str, req: Request<Vec<u8>>, to: UriSchemeResponder) {
        if req.uri().host() != Some("localhost") || !self.shown.lock().unwrap().answers(label, false) {
            return to.respond(error(403, "another origin"));
        }
        let head = |name: &str| req.headers().get(name).map(|v| v.as_bytes());
        if !of_start(req.method().as_str(), head("origin"), head("x-start-token"), &self.token) {
            return to.respond(error(403, "another page"));
        }
        let (method, path) = (req.method().as_str(), req.uri().path());
        let (kind, body): (&str, &[u8]) = match (method, path) {
            ("GET", "/") => ("text/html; charset=utf-8", &start_html(&self.token)),
            ("GET", "/start.js") => ("text/javascript; charset=utf-8", include_bytes!("../page/start.js")),
            ("GET", "/start.css") => ("text/css; charset=utf-8", include_bytes!("../page/start.css")),
            ("GET", "/state") | ("POST", "/go" | "/again" | "/other") => {
                let (me, act, text) = (self.clone(), path.to_string(), String::from_utf8_lossy(req.body()).into_owned());
                std::thread::spawn(move || { // some of it waits for ssh's end
                    match act.as_str() {
                        "/go" => me.choose(&text),
                        "/again" if me.keeper().up().is_some() => me.to_board(),
                        "/again" => me.go(me.keeper().look().0, true),
                        "/other" => me.keeper().ask(""),
                        _ => {}
                    }
                    to.respond(own(200, "application/json; charset=utf-8", me.state().to_string().into_bytes()))
                });
                return;
            }
            _ => return to.respond(error(404, "not found")),
        };
        to.respond(own(200, kind, body.to_vec()))
    }

    fn state(&self) -> serde_json::Value {
        let (host, phase) = self.keeper().look();
        let (phase, text, detail) = match phase {
            Phase::Ask(why) => ("ask", why, String::new()),
            Phase::Connecting => ("connecting", String::new(), String::new()),
            Phase::Up => match self.shown.lock().unwrap().silent.clone() {
                Some(why) => ("silent", why, String::new()),
                None => ("up", String::new(), String::new()),
            },
            Phase::Broken(0) => ("broken", "The connection broke. Trying again now.".into(), String::new()),
            Phase::Broken(n) => ("broken", format!("The connection broke. Trying again in {n} s."), String::new()),
            Phase::Failed(f) => ("failed", f.text, f.detail),
        };
        json!({ "host": host, "phase": phase, "text": text, "detail": detail })
    }

    /// The host that a person typed.
    fn choose(self: &Arc<Self>, text: &str) {
        *self.given.lock().unwrap() = None; // typed: also the one of the command line is kept from now on
        match host::check(text) {
            Ok(host) => self.go(host, true),
            Err(why) => self.keeper().ask(why),
        }
    }

    /// Connects to a host that has no other window. `keep`: it is the one of the next start, once it has answered; never the one of
    /// the command line.
    fn go(self: &Arc<Self>, host: String, keep: bool) {
        match self.hold(&host) {
            Ok(true) => {}
            Ok(false) => return self.keeper().ask(&format!("{host} has a window already. It was asked to come to the front.")),
            Err(e) => return self.keeper().ask(&format!("The folder of this program cannot be written: {e}")),
        }
        let keep = keep && self.given.lock().unwrap().as_deref() != Some(host.as_str());
        let (folder, name) = (self.folder.clone(), host.clone());
        self.keeper().go(host, move || {
            if keep {
                let _ = host::save(&folder, &name); // else the next start asks again
            }
        });
    }

    fn hold(&self, name: &str) -> std::io::Result<bool> {
        let mut claim = self.claim.lock().unwrap();
        if claim.as_ref().is_some_and(|c| c.is(name)) {
            return Ok(true);
        }
        let new = host::claim(&self.folder, name)?;
        let got = new.is_some();
        if got {
            *claim = new;
        }
        Ok(got)
    }

    // ---- the window
    /// The board's page (again), over the line that is up.
    fn to_board(&self) {
        self.shown.lock().unwrap().show_board();
        if let Some(w) = self.window() {
            let _ = w.set_title(&format!("ccbridge - {}", self.keeper().look().0));
            let _ = w.navigate(BOARD.parse().unwrap());
        }
    }

    fn to_start(&self) {
        {
            let mut s = self.shown.lock().unwrap();
            if !s.board {
                return;
            }
            s.board = false;
        }
        self.panes.reset();
        if let Some(w) = self.window() {
            let _ = w.set_title("ccbridge");
            let _ = w.navigate(START.parse().unwrap());
        }
    }

    fn open(self: &Arc<Self>, host: Option<String>, board: bool) -> tauri::Result<()> {
        let (label, old) = {
            let mut s = self.shown.lock().unwrap();
            s.count += 1;
            s.host = host.clone();
            s.board = board;
            s.silent = None;
            let label = format!("w{}", s.count);
            (label.clone(), std::mem::replace(&mut s.label, label))
        };
        let own = host.as_deref().map_or("new".into(), host::tag);
        #[cfg(target_os = "macos")]
        let store = std::array::from_fn(|i| own.as_bytes().get(i).copied().unwrap_or(0));
        let folder = self.app.path().app_local_data_dir()?.join(own);
        let nav = self.clone();
        let mut b = WebviewWindowBuilder::new(&self.app, &label, WebviewUrl::CustomProtocol(if board { BOARD } else { START }.parse().unwrap()))
            .title(host.filter(|_| board).map_or("ccbridge".into(), |h| format!("ccbridge - {h}")))
            .inner_size(1280.0, 800.0)
            .min_inner_size(700.0, 500.0)
            .data_directory(folder)
            .additional_browser_args(ALONE)
            .initialization_script_for_all_frames(NO_RTC)
            .initialization_script(INIT.replace("SECRET", &self.secret))
            .disable_drag_drop_handler()
            .on_navigation(move |u| nav.may_load(u))
            .on_new_window(|_, _| NewWindowResponse::Deny)
            .on_download(|_, _| false)
            .on_permission_request(|_, _| PermissionResponse::Deny);
        #[cfg(target_os = "linux")]
        {
            b = b.proxy_url(NOWHERE.parse().unwrap());
        }
        #[cfg(target_os = "macos")]
        {
            b = b.data_store_identifier(store); // there it takes the place of the folder, from macOS 14 on
        }
        let before = self.app.get_webview_window(&old);
        if let Some(Ok(p)) = before.as_ref().map(|w| w.outer_position().and_then(|p| Ok(p.to_logical::<f64>(w.scale_factor()?)))) {
            b = b.position(p.x, p.y);
        }
        b.build()?;
        if let Some(w) = before {
            let _ = w.destroy(); // after the new one: with its last window the program ends
        }
        Ok(())
    }

    /// Only the page whose turn it is loads here. The start page is never a place the board can go to.
    fn may_load(&self, u: &Url) -> bool {
        let board = self.shown.lock().unwrap().board;
        match way(u) {
            Way::Board => board,
            Way::Start => !board,
            Way::Browser => false, // a script may have begun it; a person's click comes from INIT
            Way::Drop => false,
        }
    }

    /// A link that was clicked goes to the person's browser: one in half a second, so that a page cannot open them by the dozen.
    fn browse(&self, u: &Url) {
        let mut last = self.link.lock().unwrap();
        if last.is_some_and(|t| t.elapsed() < Duration::from_millis(500)) {
            return;
        }
        *last = Some(Instant::now());
        #[cfg(windows)]
        let mut c = {
            let root = std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".into());
            let mut c = std::process::Command::new(format!("{root}\\System32\\rundll32.exe"));
            c.arg("url.dll,FileProtocolHandler");
            c
        };
        #[cfg(target_os = "macos")]
        let mut c = std::process::Command::new("/usr/bin/open");
        #[cfg(not(any(windows, target_os = "macos")))]
        let mut c = std::process::Command::new("xdg-open");
        if let Ok(mut child) = c.arg(u.as_str()).spawn() {
            std::thread::spawn(move || child.wait());
        }
    }

    fn front(&self) {
        if let Some(w) = self.window() {
            #[cfg(target_os = "linux")]
            if !w.is_focused().unwrap_or(true) {
                let _ = w.hide(); // GNOME keeps an open window where it is, also a minimised one, but one that newly appears comes to the front
            }
            let _ = w.unminimize();
            let _ = w.show();
            let _ = w.set_focus();
        }
    }
}

struct Window(Prog);
impl View for Window {
    fn board(&self, host: &str) {
        let me = &self.0;
        let until = Instant::now() + Duration::from_secs(20);
        while me.window().is_none() && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(10)); // at the start ssh and the window come up side by side
        }
        let (same, shown) = {
            let mut s = me.shown.lock().unwrap();
            let (same, shown) = (s.host.as_deref() == Some(host), s.board);
            if same && !shown {
                s.show_board();
            }
            (same, shown)
        };
        if !same {
            if let Err(e) = me.open(Some(host.into()), true) {
                fatal(&me.app, &e.to_string());
            }
        } else if let Some(w) = me.window() {
            let _ = w.set_title(&format!("ccbridge - {host}"));
            if shown {
                (me.say)(format!("{BANNER}(\"\")"), Done::new(|| {}));
            } else {
                let _ = w.navigate(BOARD.parse().unwrap());
            }
        }
    }
    fn start(&self) {
        self.0.to_start()
    }
    fn broken(&self, host: &str, seconds: u64) {
        let me = &self.0;
        if !me.shown.lock().unwrap().board {
            return; // the start page asks by itself
        }
        let text = if seconds == 0 { format!("The connection to {host} broke. Trying again now.") } else { format!("The connection to {host} broke. Trying again in {seconds} s.") };
        if let Some(w) = me.window() {
            let _ = w.set_title(&format!("ccbridge - {host} (no connection)"));
        }
        (me.say)(format!("{BANNER}({})", json!(text)), Done::new(|| {}));
    }
}

/// The window cannot be shown at all: said without one.
fn fatal(app: &AppHandle, why: &str) {
    let text = format!("The window of ccbridge did not open. On Windows it needs the Microsoft Edge WebView2 Runtime.\n\n{why}");
    #[cfg(windows)]
    {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBoxW(owner: *mut std::ffi::c_void, text: *const u16, title: *const u16, kind: u32) -> i32;
        }
        let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
        // SAFETY: two strings that end with 0 and live until the call is over
        unsafe { MessageBoxW(std::ptr::null_mut(), wide(&text).as_ptr(), wide("ccbridge").as_ptr(), 0x10) };
    }
    #[cfg(not(windows))]
    eprintln!("{text}");
    app.exit(1);
}

/// Before another program is asked to come to the front: Windows lets it only when the one a person has just started says so.
fn let_others_forward() {
    #[cfg(windows)]
    {
        #[link(name = "user32")]
        extern "system" {
            fn AllowSetForegroundWindow(process: u32) -> i32;
        }
        // SAFETY: takes a number, ASFW_ANY
        unsafe { AllowSetForegroundWindow(u32::MAX) };
    }
}

fn menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let other = MenuItem::with_id(app, "other", "Another machine…", true, None::<&str>)?;
    let again = MenuItem::with_id(app, "again", "Reload", true, None::<&str>)?;
    let line = PredefinedMenuItem::separator(app)?;
    let quit = PredefinedMenuItem::close_window(app, Some("Close"))?;
    let own = Submenu::with_items(app, "Connection", true, &[&other, &again, &line, &quit])?;
    if cfg!(target_os = "macos") {
        let m = Menu::default(app)?; // its Edit menu gives copy and paste their keys
        m.append(&own)?;
        Ok(m)
    } else {
        Menu::with_items(app, &[&own])
    }
}

fn chosen(me: &Prog, id: &str) {
    match id {
        "other" => {
            me.keeper().ask("");
            me.to_start();
        }
        "again" => match me.keeper().look() {
            (_, Phase::Up) => me.to_board(),
            (host, Phase::Failed(_)) => me.go(host, true),
            _ => {}
        },
        _ => {}
    }
}

fn setup(app: &mut tauri::App, slot: &Arc<OnceLock<Prog>>) -> Result<(), Box<dyn std::error::Error>> {
    let folder = app.path().app_config_dir()?;
    let given = std::env::args().nth(1);
    let at = slot.clone();
    let say = caller(move |script, done| {
        let Some(w) = at.get().and_then(|p| p.window()) else { return };
        let done = Mutex::new(Some(done));
        let _ = w.eval_with_callback(format!("{script}; 0"), move |_| drop(done.lock().unwrap().take()));
    });
    let deliver = say.clone();
    let panes = Shared::new(Box::new(move |list, done| deliver(format!("window.ccbTransport && window.ccbTransport.deliver({list})"), done)));
    let say = Mutex::new(say);
    let own = given.as_deref().and_then(|t| host::check(t).ok());
    let me = Arc::new(Program {
        app: app.handle().clone(), folder: folder.clone(), panes: panes.clone(), keeper: OnceLock::new(), order: Mutex::default(),
        shown: Mutex::default(), given: Mutex::new(own), secret: secret(), token: secret(), claim: Mutex::new(None), link: Mutex::new(None), say: Box::new(move |s, d| say.lock().unwrap()(s, d)),
    });
    let _ = slot.set(me.clone());
    let _ = me.keeper.set(Keeper::new(Box::new(ssh::dial), panes.clone(), Box::new(Window(me.clone())), Duration::from_secs(1)));
    let (first, why) = match given {
        Some(text) => host::check(&text).map_or_else(|why| (None, why), |h| (Some(h), "")),
        None => (host::load(&folder), ""),
    };
    if let Some(host) = &first {
        let_others_forward();
        if matches!(me.hold(host), Ok(false)) {
            std::thread::sleep(Duration::from_millis(1000)); // it may come forward as long as this one is there
            std::process::exit(0);
        }
    }
    me.keeper().ask(why);
    me.shown.lock().unwrap().host = first.clone();
    if let Some(host) = &first {
        me.go(host.clone(), false);
    }
    if let Err(e) = me.open(first, false) {
        fatal(&me.app, &e.to_string());
    }
    let other = me.clone();
    std::thread::spawn(move || {
        for n in 0u64.. {
            std::thread::sleep(Duration::from_millis(400));
            if other.claim.lock().unwrap().as_ref().is_some_and(|c| c.asked()) {
                other.front();
            }
            if n % 60 == 59 {
                panes.pong();
            }
        }
    });
    Ok(())
}

fn main() {
    let program: Arc<OnceLock<Prog>> = Arc::default();
    let (of_board, of_start, of_menu, of_setup) = (program.clone(), program.clone(), program.clone(), program.clone());
    let app = tauri::Builder::default()
        .register_asynchronous_uri_scheme_protocol("ccbridge", move |from, req, to| match of_board.get() {
            Some(p) => p.board(from.webview_label(), req, to),
            None => to.respond(error(503, "not yet")),
        })
        .register_asynchronous_uri_scheme_protocol("ccbstart", move |from, req, to| match of_start.get() {
            Some(p) => p.start_page(from.webview_label(), req, to),
            None => to.respond(error(503, "not yet")),
        })
        .invoke_handler(|invoke| {
            invoke.resolver.reject("off");
            true
        })
        .menu(menu)
        .on_menu_event(move |_, e| {
            if let Some(p) = of_menu.get().cloned() {
                std::thread::spawn(move || chosen(&p, e.id().as_ref())); // some of it waits for ssh's end
            }
        })
        .setup(move |app| setup(app, &of_setup))
        .build(tauri::generate_context!());
    let app = match app {
        Ok(a) => a,
        Err(e) => {
            eprintln!("ccbridge: {e}");
            std::process::exit(1)
        }
    };
    app.run(move |_, e| {
        if let (RunEvent::Exit, Some(p)) = (e, program.get()) {
            p.keeper().close();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn messages_of_the_page_come_in_their_order() {
        let mut o = Order::default();
        assert_eq!(o.take("a", 0, "0".into()), (true, vec!["0".into()]));
        assert_eq!(o.take("a", 2, "2".into()), (false, vec![]));
        assert_eq!(o.take("a", 1, "1".into()), (false, vec!["1".into(), "2".into()]));
        assert_eq!(o.take("b", 1, "y".into()), (true, vec![]));
        assert_eq!(o.take("a", 3, "3".into()), (false, vec![])); // the page before
        assert_eq!(o.take("b", 0, "x".into()), (false, vec!["x".into(), "y".into()]));
    }

    #[test]
    fn only_two_origins_load_and_only_web_links_leave() {
        let u = |s: &str| way(&s.parse().unwrap());
        assert_eq!((u(BOARD), u(START)), (Way::Board, Way::Start));
        assert_eq!(u(&format!("{BOARD}#/r/x")), Way::Board);
        assert_eq!((u("https://example.com/a?b"), u("http://192.0.2.1:8000/")), (Way::Browser, Way::Browser));
        for bad in ["file:///etc/passwd", "javascript:alert(1)", "data:text/html,x", "ms-settings:", "ccbridge://other/", "about:blank", "blob:null/x",
                    "ssh://box", "http://x.ccbridge.localhost/", "tauri://localhost/", "ipc://localhost/x"] {
            assert_eq!(u(bad), Way::Drop, "{bad}");
        }
    }

    #[test]
    fn only_a_message_with_the_secret_opens_a_link() {
        let s = secret();
        assert!(s.len() == 32 && s != secret());
        assert_eq!(clicked(&s, &format!("{s} https://example.com/a?b")).unwrap().as_str(), "https://example.com/a?b");
        for bad in ["https://example.com/".into(), format!("{} https://example.com/", secret()), format!("{s}https://example.com/"),
                    format!("{s} file:///etc/passwd"), format!("{s} mailto:me@example.com"), format!("{s} {BOARD}"), s.clone()] {
            assert_eq!(clicked(&s, &bad), None, "{bad}");
        }
        assert_eq!(INIT.matches("SECRET").count(), 1);
    }

    #[test]
    fn only_the_start_page_acts_on_its_origin() {
        let (own, t) = (START.trim_end_matches('/').as_bytes(), secret());
        let ok = |method: &str, origin: Option<&[u8]>, token: Option<&str>| of_start(method, origin, token.map(str::as_bytes), &t);
        for origin in [Some(own), None] { // WebView2 names it, WebKitGTK does not
            assert!(ok("POST", origin, Some(&t)) && ok("GET", origin, None));
            assert!(!ok("POST", origin, None) && !ok("POST", origin, Some("")) && !ok("POST", origin, Some(&secret())));
        }
        for other in [BOARD.trim_end_matches('/').as_bytes(), b"null", b"", b"https://example.com"] {
            assert!(!ok("POST", Some(other), Some(&t)) && !ok("GET", Some(other), Some(&t)));
        }
        let page = String::from_utf8(start_html(&t)).unwrap();
        assert!(page.contains(&format!("<meta id=\"token\" content=\"{t}\">")) && !page.contains("TOKEN"));
    }

    #[test]
    fn only_the_last_load_of_the_board_fails_for_the_window() {
        let mut s = Shown { loads: 2, ..Shown::default() };
        s.show_board();
        assert!(!s.fails(1, "late") && s.silent.is_none());
        assert!(s.fails(2, "The board ended before it answered."));
        assert_eq!(s.silent.as_deref(), Some("The board ended before it answered."));
        s.board = false; // `to_start`
        assert!(!s.fails(2, "again"));
        s.show_board(); // "Try again"
        assert!(s.board && s.silent.is_none());
    }

    #[test]
    fn only_the_web_view_that_is_shown_is_answered() {
        let mut s = Shown { label: "w2".into(), ..Shown::default() };
        assert!(s.answers("w2", false) && !s.answers("w2", true));
        s.show_board();
        assert!(s.answers("w2", true) && !s.answers("w2", false));
        for older in ["w1", "w", "w22", ""] {
            assert!(!s.answers(older, true) && !s.answers(older, false), "{older:?}");
        }
    }

    #[test]
    fn the_login_is_the_programs_own() {
        let sent = [("x-ccb-login", &b"of the page"[..]), ("cookie", b"a"), ("sec-fetch-site", b"x"), ("origin", b"y"), ("x-ok", b"1")];
        assert_eq!(to_board(sent.into_iter(), "l".into()), [("x-ok".to_string(), "1".to_string()), ("X-CCB-Login".into(), "l".into())]);
        let back = answer(200, vec![("Set-Cookie".into(), "l".into()), ("X-Ok".into(), "1".into())], vec![]);
        assert_eq!(back.headers().iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(), ["x-ok"]);
    }

    #[test]
    fn a_host_cannot_leave_out_or_widen_the_policy_of_the_page() {
        for own in [vec![], vec![("content-security-policy".to_string(), "default-src *".to_string())]] {
            let n = own.len();
            let back = from_board(200, own, vec![]);
            let all: Vec<_> = back.headers().get_all("Content-Security-Policy").iter().collect();
            assert!(all.len() == n + 1 && all[n] == PAGE_CSP && !PAGE_CSP.contains('*'));
        }
    }

    #[test]
    fn a_lost_action_says_that_it_may_be_done() {
        assert!(trouble(Trouble::Lost, false).1.contains("may have been done"));
        assert!(trouble(Trouble::NotSent("x".into()), false).1.contains("was not sent"));
        assert!(!trouble(Trouble::Lost, true).1.contains("action"));
        assert_eq!(trouble(Trouble::Late, true).0, 504);
    }
}
