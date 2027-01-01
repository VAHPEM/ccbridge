# -*- coding: utf-8 -*-
"""The requests of the app's window: `ccbridge://board/...` is answered by the board over its socket (docs/design/APP-ONLY.md,
section 4), and what its `web/transport.js` finds as the app's shell (`shell`, `in_page`). `gi`'s modules come from the window (`deskapp_win.load_gi`), as `g`.

`Scheme.on_request` runs on GTK's main loop and only reads what the page asks. The request itself waits on a thread: reads and
actions have threads of their own, so long actions (a restart of five jobs takes 40 s) never hold up the reads. Only a read
has a time limit: an action's end is always told."""
import itertools
import json
import queue
import threading
from urllib.parse import urlsplit

SCHEME, HOST = "ccbridge", "board"
BODY_MAX = 64 * 1024
READS, ACTIONS = 12, 32                # threads
READ_S = 60
# of the page's own headers these never go on: who asks is said by the window (`headers`), the rest is the connection's
DROP = {"x-ccb-login", "cookie", "host", "origin", "accept-encoding", "connection", "content-length", "transfer-encoding", "upgrade"}
KEEP_BACK = {"content-length", "connection", "transfer-encoding", "set-cookie"}
ENDED = "The board ended before it answered."
AHEAD = ("LinkPreconnect", "LinkPreconnectEarlyHints", "LinkDNSPrefetch", "LinkPrefetch", "SpeculationRulesPrefetch")
NOWHERE = "http://255.255.255.255:9"       # the proxy of whatever would leave: the kernel refuses this address, nothing is sent
REASONS = 64                               # how many addresses without an answer are remembered
PERHAPS = " The action may have been done: look before you repeat it."


# `window.ccbShell`, there before any script of the page; `reloads`: this window takes {"op": "reload"} (`deskapp_panes`)
SHELL_JS = """
const handler = window.webkit.messageHandlers.pane;
Object.defineProperty(window, "ccbShell", { value: Object.freeze({ post: (text) => handler.postMessage(text), reloads: true }) });
"""


# The middle click's paste, `text` = the primary selection: into the terminal or the text field under the pointer
PASTE_JS = """
const el = document.elementFromPoint(x, y), term = el && el.closest(".xterm");
const box = term ? term.querySelector("textarea") : el && el.closest("input, textarea");
if (!box) return;
box.focus();
if (!term) { document.execCommand("insertText", false, text); return; }
const data = new DataTransfer();
data.setData("text/plain", text);
box.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
"""

# Resolves when the page gets the Backspace sent after it: one waiter for each, in order. Sent before the key itself
TAKEN_JS = """
if (!window.ccbTaken) {
  window.ccbTaken = [];
  addEventListener("keydown", (e) => {        // `code`: also one the input method took (keydown 229)
    if ((e.code === "Backspace" || e.key === "Backspace") && ccbTaken.length) ccbTaken.shift()();
  }, true);
}
await new Promise((taken) => ccbTaken.push(taken));
"""

def shell(g, message):
    """-> the content manager of a WebView whose page may post texts to `message`: the board's own page only."""
    W = g.WebKit2
    content = W.UserContentManager()
    content.connect("script-message-received::pane", lambda _c, result: message(result.get_js_value().to_string()))
    content.register_script_message_handler("pane")
    content.add_script(W.UserScript.new("(() => {%s})();" % SHELL_JS, W.UserContentInjectedFrames.TOP_FRAME,
                                        W.UserScriptInjectionTime.START, [f"{SCHEME}://{HOST}/*"], None))
    return content


def in_page(web, script, done):
    """Run `script` in the page, then done(), whatever came of it."""
    def ended(_web, result):
        try:
            web.evaluate_javascript_finish(result)
        except Exception:  # noqa: BLE001 - GLib.Error: the page went away; `transport.js` itself never throws
            pass
        done()
    web.evaluate_javascript(script, -1, None, None, None, ended)


class Pool:
    """`size` daemon threads, begun as they are needed (`concurrent.futures` would hold up the window's end)."""

    def __init__(self, size, name):
        self.size, self.name = size, name
        self.jobs, self.lock = queue.SimpleQueue(), threading.Lock()
        self.threads = self.busy = 0

    def __call__(self, work, *args):
        with self.lock:
            self.busy += 1
            if self.busy > self.threads < self.size:
                self.threads += 1
                threading.Thread(target=self._run, name=self.name, daemon=True).start()
        self.jobs.put((work, args))

    def _run(self):
        while True:
            work, args = self.jobs.get()
            try:
                work(*args)
            finally:
                with self.lock:
                    self.busy -= 1


def board_request(method, path, headers, body, timeout):
    from . import boardsock
    return boardsock.request(method, path, headers=headers, body=body, timeout=timeout)


def no_network(g, data, settings):
    """The window needs no network. WebKit connects ahead of the user (to the host of a link just clicked, though the browser
    opens it): that is off, and whatever else a page may bring asks a proxy that cannot be reached, for names too."""
    W = g.WebKit2
    data.set_network_proxy_settings(W.NetworkProxyMode.CUSTOM, W.NetworkProxySettings.new(NOWHERE, None))
    if hasattr(W.Settings, "get_all_features"):           # WebKitGTK 2.42; an older one has the proxy alone
        features = W.Settings.get_all_features()
        for i in range(features.get_length()):
            if features.get(i).get_identifier() in AHEAD:
                settings.set_feature_enabled(features.get(i), False)


class Scheme:
    """headers() -> what each request carries in the window's name; run(fn, *args): do it soon on GTK's main loop."""

    def __init__(self, g, headers, run, request=board_request):
        self.g, self.headers, self.run, self.request = g, headers, run, request
        self.reads, self.actions = Pool(READS, "board-read"), Pool(ACTIONS, "board-action")
        # number -> the page's request, touched on GTK's main loop only: a thread gets the number. The last reference to a
        # WebKit object must not end on a thread of a pool
        self.waiting, self.numbers = {}, itertools.count(1)
        self.reasons = {}                  # address -> why its last request got no answer, also the main loop's only

    def register(self, ctx):
        """Before the context's first WebView."""
        ctx.register_uri_scheme(SCHEME, self.on_request)
        safe = ctx.get_security_manager()
        safe.register_uri_scheme_as_secure(SCHEME)
        safe.register_uri_scheme_as_cors_enabled(SCHEME)

    # ---- GTK's main loop
    def on_request(self, req):
        url = urlsplit(req.get_uri())
        if url.netloc != HOST:
            G = self.g
            req.finish_error(G.GLib.Error.new_literal(G.Gio.io_error_quark(), "not the board", G.Gio.IOErrorEnum.NOT_FOUND))
            return
        method = (req.get_http_method() or "GET").upper()
        path = (url.path or "/") + ("?" + url.query if url.query else "")
        sent, body = {}, self.body(req)
        given = req.get_http_headers()
        if given is not None:
            given.foreach(sent.__setitem__)
        if len(body) > BODY_MAX:
            self.finish(req, 413, *self.error("The request is too long."))
            return
        number = next(self.numbers)
        self.waiting[number] = req
        (self.reads if method == "GET" else self.actions)(self.work, number, method, path, sent, body)

    @staticmethod
    def body(req):
        """What the page sends, at most one byte more than allowed: WebKit has it in memory."""
        stream, out = req.get_http_body(), b""
        while stream is not None and len(out) <= BODY_MAX:
            part = stream.read_bytes(BODY_MAX + 1 - len(out), None).get_data()
            if not part:
                break
            out += part
        return out

    def answer(self, number, status, headers, body, why):
        req = self.waiting.pop(number)
        at = req.get_uri().split("#")[0]
        self.reasons.pop(at, None)
        if why:
            self.reasons[at] = why
            if len(self.reasons) > REASONS:
                del self.reasons[next(iter(self.reasons))]          # the oldest
        self.finish(req, status, headers, body)

    def trouble(self, response):
        """-> why the board gave no answer to the request of this `WebKit2.URIResponse`, "" when it did give one. By its address:
        WebKitGTK (2.52) keeps no headers of an answer of the window's own scheme."""
        return self.reasons.get((response.get_uri() or "").split("#")[0], "")

    def finish(self, req, status, headers, body):
        G = self.g
        data = G.Gio.MemoryInputStream.new_from_bytes(G.GLib.Bytes.new(body))
        answer = G.WebKit2.URISchemeResponse.new(data, len(body))
        answer.set_status(status, None)
        back = G.Soup.MessageHeaders.new(G.Soup.MessageHeadersType.RESPONSE)
        for name, value in headers:
            if name.lower() not in KEEP_BACK:
                back.append(name, value)
            if name.lower() == "content-type":
                answer.set_content_type(value.split(";")[0].strip())
        answer.set_http_headers(back)
        req.finish_with_response(answer)

    # ---- a thread of a pool
    def work(self, number, method, path, sent, body):
        self.run(self.answer, number, *self.ask(method, path, sent, body))

    def ask(self, method, path, sent, body):
        """-> (status, headers, body, why): the board's answer and "", or why there is none (502, 504 for a read that took too long)."""
        from . import boardsock
        read = method == "GET"
        try:
            head = {k: v for k, v in sent.items() if k.lower() not in DROP and not k.lower().startswith("sec-")}
            status, headers, body = self.request(method, path, dict(head, **self.headers()), body, READ_S if read else None)
            return status, headers, body, ""
        except boardsock.NotOwn as e:
            status, why = 502, str(e)
        except TimeoutError:
            status, why = (504, "The board did not answer within %d s." % READ_S) if read else (502, "The board takes no request.")
        except (ConnectionError, EOFError):
            status, why = 502, ENDED if read else ENDED + PERHAPS
        except Exception as e:  # noqa: BLE001 - the page always gets an answer
            status, why = 502, "%s: %s" % (type(e).__name__, e) + ("" if read else PERHAPS)
        return (status, *self.error(why), why)

    @staticmethod
    def error(why):
        return [("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store")], json.dumps({"error": why}).encode()
