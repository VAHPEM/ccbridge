# -*- coding: utf-8 -*-
"""`client/`, the window for another machine's board, as far as it can be tested without Rust: its frames, credit, version and way of
starting ssh against `boarddial.py`, and what its folder must not hold. Its own tests (`cargo test`) read the same `frames.json`."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT)]

from ccbridge import boarddial, deskapp_scheme  # noqa: E402
from ccbridge.boarddial import CHUNK, CREDIT, DATA, END, HEAD, HELLO, OPEN, RESET, WINDOW  # noqa: E402

CLIENT = ROOT / "client"
FRAMES = json.loads((CLIENT / "tests" / "frames.json").read_text(encoding="utf-8"))
LINE = (CLIENT / "src" / "line.rs").read_text(encoding="utf-8")
MAIN = (CLIENT / "src" / "main.rs").read_text(encoding="utf-8")
SSH = (CLIENT / "src" / "ssh.rs").read_text(encoding="utf-8")


def files():
    """The files of `client/` that are the repository's: not what a build made there."""
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "client"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [p for p in map(ROOT.joinpath, out.stdout.split()) if p.is_file() and p.stat().st_size]


class Peer:
    """A `Mux` of `boarddial` on one end of two pipes, raw bytes on the other."""

    def __init__(self, test, opener=None):
        (r1, self.w), (self.r, w2) = os.pipe(), os.pipe()
        self.mux = boarddial.Mux(r1, w2, opener=opener)
        test.addCleanup(self.shut)
        self.mux.start()

    def shut(self):
        os.close(self.w)
        self.mux.done.wait(10)
        os.close(self.r)

    def put(self, raw):
        os.write(self.w, raw)

    def get(self):
        def take(n):
            out = b""
            while len(out) < n:
                part = os.read(self.r, n - len(out))
                if not part:
                    raise EOFError
                out += part
            return out
        sid, kind, n = HEAD.unpack(take(HEAD.size))
        return sid, kind, n, take(n) if kind in (HELLO, DATA) else b""


class Frames(unittest.TestCase):
    def test_client_numbers_are_those_of_boarddial(self):
        have = {"version": boarddial.VERSION, "chunk": CHUNK, "window": WINDOW, "streams": boarddial.STREAMS, "hello_max": boarddial.HELLO_MAX}
        self.assertEqual({k: FRAMES[k] for k in have}, have)
        kinds = {k: int(v) for k, v in re.findall(r"const (HELLO|OPEN|DATA|END|CREDIT|RESET): u8 = (\d+);", LINE)}
        self.assertEqual(kinds, {"HELLO": HELLO, "OPEN": OPEN, "DATA": DATA, "END": END, "CREDIT": CREDIT, "RESET": RESET})

    def test_client_frames_are_those_of_boarddial(self):
        for f in FRAMES["good"]:
            with self.subTest(f["name"]):
                self.assertEqual((HEAD.pack(f["id"], f["type"], f["number"]) + bytes.fromhex(f["data"])).hex(), f["frame"])

    def test_client_malformed_frames_are_malformed_for_boarddial_too(self):
        for raw in FRAMES["malformed"]:
            with self.subTest(raw[:18]):
                p = Peer(self, opener=lambda: None)
                p.put(bytes.fromhex(raw))
                self.assertTrue(p.mux.done.wait(10))
                self.assertTrue(p.mux.error)

    def test_client_hello_is_judged_as_boarddial_does(self):
        for f in FRAMES["hello"]:
            with self.subTest(f["said"], frame=f["frame"][:40]):
                (r1, w), (r2, w2) = os.pipe(), os.pipe()
                os.write(w, bytes.fromhex(f["frame"]))
                os.close(w)
                try:
                    said = boarddial.Client(r1, w2, timeout=10).login and "ok"
                except boarddial.Failed as e:
                    said = str(e)
                finally:
                    os.close(r2)
                if f["said"] == "ok":
                    self.assertEqual(said, "ok")
                elif f["said"] == "version":
                    self.assertIn("speaks version 2", said)
                else:
                    self.assertNotEqual(said, "ok")

    def test_client_credit_as_the_client_gives_it(self):
        """A whole stream with the client's frames: the board sends WINDOW bytes and not one more until credit came."""
        import socket
        far = []

        def opener():
            a, b = socket.socketpair()
            far.append(b)
            return a
        p = Peer(self, opener)
        p.put(HEAD.pack(1, OPEN, 0) + HEAD.pack(1, DATA, 3) + b"abc")
        self.assertEqual(p.get(), (1, CREDIT, 3, b""))
        self.addCleanup(far[0].close)
        self.assertEqual(far[0].recv(10), b"abc")
        sender = threading.Thread(target=far[0].sendall, args=(b"x" * (WINDOW + 5),), daemon=True)
        sender.start()
        got = 0
        while got < WINDOW:
            _, kind, n, _ = p.get()
            self.assertEqual(kind, DATA)
            self.assertLessEqual(n, CHUNK)
            got += n
        self.assertEqual(got, WINDOW)
        p.put(HEAD.pack(1, CREDIT, 5))
        self.assertEqual(p.get(), (1, DATA, 5, b"x" * 5))
        sender.join(10)
        p.put(HEAD.pack(1, RESET, 0))                 # what the client sends when a read's time is over
        far[0].settimeout(10)
        self.assertEqual(far[0].recv(10), b"")
        self.assertFalse(p.mux.done.is_set())


class Ssh(unittest.TestCase):
    def test_client_ssh_is_that_of_boarddial_and_stricter(self):
        base = boarddial.ssh_argv("box")
        flags = re.search(r'vec!\[("-T"[^\]]*)\]', SSH).group(1).replace('"', "").split(", ")
        options = re.search(r"for option in \[(.*?)\]", SSH, re.S).group(1)
        options = re.findall(r'"([^"]+)"', options)
        tail = re.search(r'a\.extend\(\["--", host, (.*?)\]\)', SSH).group(1).replace('"', "").split(", ")
        mine = ["ssh", *flags, *[x for o in options for x in ("-o", o)], "--", "box", *tail]
        at = base.index("--")
        self.assertEqual(mine[:at], base[:at])
        self.assertEqual(mine[mine.index("--"):], base[base.index("--"):])
        self.assertLessEqual({"BatchMode=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes"}, set(options))


START_JS = r"""
const all = {}, sent = [], el = (id) => all[id] || (all[id] = { id, hidden: false, textContent: "", value: "", on: {}, focus() {}, select() {},
  addEventListener(k, f) { this.on[k] = f; } });
const state = JSON.parse(process.argv[2]);
global.document = { getElementById: el, activeElement: null };
el("token").content = "t0";
global.setTimeout = () => {};
global.fetch = async (path, opt) => { sent.push([path, opt ? opt.body : null, opt ? opt.headers["X-Start-Token"] : null]); return { json: async () => state }; };
require("vm").runInThisContext(require("fs").readFileSync(process.argv[1], "utf8"));
setImmediate(() => setImmediate(() => {
  el("again").on.click();
  console.log(JSON.stringify({ head: el("head").textContent, text: el("text").textContent, form: !el("form").hidden,
    again: !el("more").hidden && !el("again").hidden, other: !el("more").hidden, sent }));
}));
"""

INIT_JS = r"""
const fs = require("fs"), src = fs.readFileSync(process.argv[1], "utf8").match(/const INIT: &str = r#"([^]*?)"#;/)[1];
const on = [], late = [], sent = [];
global.Element = class { constructor(href) { this.href = href; } closest() { return this.href ? this : null; } };
global.location = new URL("http://ccbridge.localhost/");
global.window = { addEventListener: (kind, f, capture) => on.push([kind, f, !!capture]), setTimeout: (f, ms) => late.push([f, ms]),
  fetch: async (path, opt) => { sent.push([path, opt.body]); } };
global.window.top = global.window;
global.document = { addEventListener() {}, removeEventListener() {} };
require("vm").runInThisContext(src);
// A hostile page: every function of the page that the program's script calls looks at who called it.
let spied = "";
const plain = Promise.prototype.catch;
Promise.prototype.catch = function look(f) { try { spied += look.caller; } catch (e) { /* strict */ } return plain.call(this, f); };
Error.prepareStackTrace = (e, calls) => { calls.forEach((c) => { spied += c.getFunction(); }); return ""; };
const closest = Element.prototype.closest;
Element.prototype.closest = function look() { spied += new Error().stack; return closest.call(this); };
const said = JSON.parse(process.argv[2]).map(([href, how, kind, button]) => {
  sent.length = late.length = 0;
  const e = { isTrusted: how !== "script", button, target: new Element(href), defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
  const run = (capture) => on.filter((l) => l[0] === kind && l[2] === capture).forEach((l) => l[1](e));
  run(true);
  if (how === "handled") e.preventDefault();
  if (how !== "stopped") run(false);
  const followed = !e.defaultPrevented, soonest = Math.min(...late.map((l) => l[1]));
  late.splice(0).forEach((l) => l[0]());
  return { opened: sent.map((x) => x.join(" ")), followed, late: soonest >= 20, spied: spied.includes("SECRET") };
});
console.log(JSON.stringify(said));
"""


FRAME_JS = r"""
// The program's script in a window that the page has prepared: in a frame the page may replace everything but `window`, `top`, `document` and `location`.
const src = require("fs").readFileSync(process.argv[1], "utf8").match(/const INIT: &str = r#"([^]*?)"#;/)[1];
const said = JSON.parse(process.argv[2]).map(([at, frame]) => {
  const c = require("vm").createContext({ URL });
  require("vm").runInContext(`
    const told = [], on = [];
    for (const [k, value] of Object.entries({ window: globalThis, top: ${frame ? "{}" : "globalThis"}, location: new URL("${at}"),
      document: { addEventListener() {}, removeEventListener() {} } })) Object.defineProperty(globalThis, k, { value });
    var parent = globalThis, self = globalThis, frameElement = null;
    var crypto = { getRandomValues: (a) => a }, setTimeout = (f) => f(), addEventListener = (kind, f) => { on.push(f); };
    var fetch = async (path, opt) => { told.push(path + " " + opt.body); };
    var Element = { [Symbol.hasInstance]: () => true };
    if (${frame}) RegExp.prototype.exec = () => ["yes"];`, c);
  require("vm").runInContext(src, c);
  return require("vm").runInContext(`
    const a = { href: "https://example.com/a" }, e = { isTrusted: true, button: 0, defaultPrevented: false, preventDefault() {}, target: { closest: () => a } };
    for (const f of on) try { f(e); } catch (x) { /* it wanted another event */ }
    JSON.stringify([told, on.length, typeof ccbShell])`, c);
});
console.log(JSON.stringify(said.map((x) => JSON.parse(x))));
"""


class Page(unittest.TestCase):
    """What the review of 27 Dec 2026 found in the window's own pages and rules, as far as it shows without Rust."""

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_client_start_page_offers_a_way_on_for_every_failure(self):
        for phase, again, form in [("ask", False, True), ("connecting", False, False), ("up", False, False), ("broken", True, False),
                                   ("failed", True, False), ("silent", True, False)]:
            with self.subTest(phase):
                state = {"host": "box", "phase": phase, "text": "why", "detail": ""}
                out = subprocess.run(["node", "-e", START_JS, str(CLIENT / "page" / "start.js"), json.dumps(state)], capture_output=True, text=True, timeout=60)
                self.assertEqual(out.returncode, 0, out.stderr[-500:])
                page = json.loads(out.stdout)
                self.assertEqual((page["again"], page["form"], page["text"]), (again, form, "why"))
                self.assertEqual(page["sent"][-1], ["/again", "", "t0"])
                if phase == "silent":
                    self.assertEqual(page["head"], "No answer from the board of box")

    def test_client_program_knows_every_phase_the_start_page_shows(self):
        phases = set(re.findall(r'\("(ask|connecting|up|silent|broken|failed)", ', MAIN))
        self.assertEqual(phases, {"ask", "connecting", "up", "silent", "broken", "failed"})

    def test_client_start_page_shows_its_token_as_the_program_asks_for_it(self):
        """WebKitGTK names no origin: with that alone the start page could do nothing on Linux."""
        page = (CLIENT / "page" / "start.html").read_text(encoding="utf-8")
        self.assertEqual(page.count("TOKEN"), 1)
        self.assertIn('<meta id="token" content="TOKEN">', page)
        self.assertIn('head("x-start-token"), &self.token)', MAIN)

    def test_client_web_view_has_no_way_to_the_network(self):
        alone = re.search(r'const ALONE: &str = "(.*)";', MAIN).group(1)
        for switch in ("--no-proxy-server", "MAP * ~NOTFOUND", "--webrtc-ip-handling-policy=disable_non_proxied_udp"):
            self.assertIn(switch, alone)
        self.assertIn(".initialization_script_for_all_frames(NO_RTC)", MAIN)
        nowhere = re.search(r'const NOWHERE: &str = "(.*)";', MAIN).group(1)
        self.assertEqual(nowhere, deskapp_scheme.NOWHERE)       # Linux: as in `ccbridge app`
        self.assertIn(".proxy_url(NOWHERE.parse().unwrap())", MAIN)

    def test_client_adds_its_own_policy_to_every_answer_of_the_board(self):
        """A host that sends none: on Ubuntu its page could fetch from any address (measured 27 Dec 2026)."""
        self.assertIn("Ok(web::Answer { status, headers, body }) => from_board(status, headers, body)", MAIN)
        policy = re.search(r'const PAGE_CSP: &str = "(.*)";', MAIN).group(1)
        self.assertTrue(policy.startswith("default-src 'self' "))
        self.assertNotRegex(policy, r"\*|https?:|wss?:|unsafe-eval")

    def test_client_opens_the_browser_for_a_message_with_the_secret_only(self):
        self.assertEqual(len(re.findall(r"\.browse\(", MAIN)), 1)
        self.assertRegex(MAIN, r"clicked\(&self\.secret, t\)\) \{\n\s*self\.browse\(")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_client_opens_a_clicked_link_itself_and_the_web_view_does_not_follow_it(self):
        """WebView2 ends the page's requests when it refuses a new window: the message of the click was lost with them."""
        web, own = "https://example.com/a", "http://ccbridge.localhost/x"
        cases = [([web, "clicked", "click", 0], True, False), ([web, "clicked", "auxclick", 1], True, False), ([web, "stopped", "click", 0], True, True),
                 ([web, "handled", "click", 0], False, False), ([web, "script", "click", 0], False, True), ([web, "clicked", "auxclick", 2], False, True),
                 ([own, "clicked", "click", 0], False, True), (["", "clicked", "click", 0], False, True)]
        out = subprocess.run(["node", "-e", INIT_JS, str(CLIENT / "src" / "main.rs"), json.dumps([c[0] for c in cases])], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        for (case, opened, followed), got in zip(cases, json.loads(out.stdout)):
            with self.subTest(case):
                self.assertEqual((got["opened"], got["followed"]), (["/.shell/open SECRET " + web] if opened else [], followed))
                self.assertTrue(got["late"] or not opened)
                self.assertFalse(got["spied"], "the page can read the program's script, and with it the secret")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_client_script_does_nothing_in_a_frame_of_the_page(self):
        """WebView2 runs it in every frame. In a window that the page prepared before, it would give away the secret of a real click (review of 28 Dec 2026)."""
        board = "http://ccbridge.localhost/x"
        cases = [(board, False), (board, True), ("ccbridge://localhost/x", True), ("about:blank", True), ("about:srcdoc", True), ("blob:" + board, True)]
        out = subprocess.run(["node", "-e", FRAME_JS, str(CLIENT / "src" / "main.rs"), json.dumps(cases)], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        for (at, frame), (told, listeners, shell) in zip(cases, json.loads(out.stdout)):
            with self.subTest(at=at, frame=frame):
                if frame:
                    self.assertEqual((told, listeners, shell), ([], 0, "undefined"))
                else:       # the control: in the board's own window it works
                    self.assertIn("/.shell/open SECRET https://example.com/a", told)

    def test_client_policy_allows_the_page_no_frame(self):
        self.assertIn("frame-src 'none'", re.search(r'const PAGE_CSP: &str = "(.*)";', MAIN).group(1).split("; "))


class Folder(unittest.TestCase):
    def test_client_folder_has_our_own_files_only(self):
        kinds = {p.suffix or p.name for p in files()}
        self.assertLessEqual(kinds, {".rs", ".toml", ".lock", ".json", ".md", ".html", ".js", ".css", ".png", ".ico", ".py", ".gitignore"})
        self.assertLess(sum(p.stat().st_size for p in files()), 600_000)

    def test_client_folder_names_nothing_of_the_study(self):
        for p in files():
            if p.suffix not in (".png", ".ico"):
                with self.subTest(p.name):
                    self.assertNotRegex(p.read_text(encoding="utf-8"), r"(?i)req-?[45]\b|req4|electron|/home/\w")

    def test_client_lock_names_crates_with_their_sums(self):
        packages = (CLIENT / "Cargo.lock").read_text(encoding="utf-8").split("[[package]]")[1:]
        self.assertGreater(len(packages), 100)
        for p in packages:
            if 'name = "ccbridge-window"' in p:
                continue
            self.assertIn('source = "registry+https://github.com/rust-lang/crates.io-index"', p)
            self.assertRegex(p, r'checksum = "[0-9a-f]{64}"')

    def test_client_icon_is_that_of_ccbridge(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("client_icon", CLIENT / "icons" / "make.py")
        make = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make)
        self.assertEqual((CLIENT / "icons" / "icon.ico").read_bytes(), make.ico({n: (make.PNGS / f"{n}.png").read_bytes() for n in make.SIZES}))


if __name__ == "__main__":
    unittest.main()
