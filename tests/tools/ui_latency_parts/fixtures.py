# -*- coding: utf-8 -*-
"""Made-up data for the board's page: the answers to its requests (`Answers`) and panes that print like Claude Code (`Panes`).
No board, no pane host and no program runs: a "connection" of a pane is one end of a socket pair, answered by a thread here."""
import base64
import hashlib
import json
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "webboard"
NAMES = ("amber", "birch", "cedar", "delta", "ember", "fjord")         # with their panes listed no more rows fit on the screen
PANES = (1, 2, 3, 4, 5, 0)                         # five Claude Code and the terminal (0): the most a repository shows
PLANS_OPEN, PLANS_DONE, TASKS = 8, 6, 86           # of each repository: about 600 runs in all, as on a board in use
TYPES = {".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8", ".svg": "image/svg+xml"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:"


def key(i):
    return "%s-%08x" % (NAMES[i], 0x1a2b3c00 + i)


def swatch(repo, pane):
    """The colour (r, g, b) a pane's status line starts with: another one for each repository and pane."""
    return 40 + 21 * repo, 60 + 28 * pane, 230 - 17 * repo


GB = 1024 ** 3
CARDS = ((0, "NVIDIA Test 1000", 32 * GB, 300.0), (1, "NVIDIA Test 100", 16 * GB, 200.0))      # number, name, memory, most watts


def reading(t):
    """The machine's numbers at the second `t`: each second a little different."""
    k = t % 7
    return {"ram_used": 72 * GB + k * 90000000, "ram_total": 128 * GB, "cpu": 30.0 + k, "cpu_temp": 60.0 + k, "net_in": 100000.0 + k,
            "gpus": [{"card": n, "name": name, "used": total // 2 + k * 50000000, "total": total, "load": 20.0 + k, "power": 80.0 + k,
                      "power_limit": watts, "temp": 50.0 + k} for n, name, total, watts in CARDS]}


def point(t):
    x = reading(t)
    return {"t": t, "ram": x["ram_used"], "cpu": x["cpu"], "cpu_temp": x["cpu_temp"], "net_in": x["net_in"],
            "cards": {str(c["card"]): [c["used"], c["load"], c["power"]] for c in x["gpus"]}}


ECHO = ((250, 40, 160), (30, 220, 250))             # the last typed key stands on these in turn


class Answers:
    """`answer(method, path, headers, body, timeout)` is what `deskapp_scheme.Scheme` calls for each request of the page.
    `delays`: seconds, by the name of the read: panes (the plan names come with it), plans, eureka, other."""

    def __init__(self, web, delays):
        self.web, self.delays = Path(web), dict(delays)
        self.moving = False                          # printing: the board's data changes too, as it does while jobs run
        self.lock, self.version, self.changed_at = threading.Lock(), 1, time.monotonic()
        sys.path.insert(0, str(FIXTURES))
        import make_fixtures
        self.made = make_fixtures
        self.doc = self.runs_doc()
        self.unknown = set()                         # addresses without a fixture

    # ---- the documents
    def runs_doc(self):
        m, rows = self.made, []
        for i, name in enumerate(NAMES):
            for n in range(PLANS_OPEN + PLANS_DONE):
                done = n >= PLANS_OPEN
                title = "Make the %s part %d of %s calm and exact" % (("first", "other")[n % 2], n, name)
                rows.append(m.run(self.plan_id(i, n), "plan", title, "done" if done else ("running", "waiting")[n % 2], name,
                                  m.ago(hours=3 + n), done=7 if done else n % 7, total=7, finished=m.ago(hours=1 + n) if done else None))
            for n in range(TASKS):
                title = "Task %d of %s: read, change and test one thing" % (n, name)
                rows.append(m.run("t%04d-%02d-%s-task" % (n, i, name), "task", title, "done" if n > 2 else "running", name,
                                  m.ago(hours=2 + n), plan=self.plan_id(i, n % PLANS_OPEN), done=2 if n <= 2 else 4, total=4,
                                  finished=m.ago(hours=1 + n) if n > 2 else None, ctx=60000 + n))
        doc = m.runs_doc()
        repos = [dict(doc["repos"][0], project=n, repo="/work/" + n, active_plans=[],
                      plan_order=[self.plan_id(i, k) for k in range(PLANS_OPEN + PLANS_DONE)]) for i, n in enumerate(NAMES)]
        return dict(doc, runs=rows, repos=repos)

    @staticmethod
    def plan_id(repo, n):
        return "t11%02d-%02d-%s-plan" % (n, repo, NAMES[repo])

    @staticmethod
    def repos():
        return {"repos": [{"key": key(i), "name": n, "path": "/work/" + n} for i, n in enumerate(NAMES)]}

    def marks(self):
        """What each poll says of every repository (`termpoll.markers_answer`): the page draws the panes' frames from `slots` in the
        turn of the click, and from `names` a line for each Claude pane in the repository's row."""
        word = "working" if self.moving else "idle"
        return {"repos_version": "v1", "waiting": {}, "quiet": {}, "running": {},
                "slots": {key(i): {str(n): word if n else "open" for n in PANES} for i in range(len(NAMES))},
                "names": {key(i): {str(n): self.title(n) for n in PANES if n} for i in range(len(NAMES))}}

    @staticmethod
    def title(pane):
        """A Claude pane that has no plan (`termpoll.pane_title`), as all have in the scratch board of `--real`."""
        return {"name": "%d · free" % pane, "plans": []}

    # the line with the machine's state below the title: it takes room, and it is written anew every second
    @staticmethod
    def machine(now):
        """`webmachine.build` for the last 30 minutes."""
        end, step = int(now), 15
        ts = range(end - 1800, end + 1, step)
        series = {k: [[t, reading(t)[v]] for t in ts]
                  for k, v in (("ram", "ram_used"), ("cpu", "cpu"), ("cpu_temp", "cpu_temp"), ("net_in", "net_in"))}
        for i in range(len(CARDS)):
            series.update({"gpu%d_%s" % (i, k): [[t, reading(t)["gpus"][i][v]] for t in ts]
                           for k, v in (("mem", "used"), ("load", "load"), ("power", "power"))})
        return {"at": end, "ok": True, "error": None, "step": step, "start": end - 1800, "end": end, "now": reading(end), "alerts": {},
                "series": series}

    @staticmethod
    def control():
        """`webterm_control`'s answer to a GET: nothing is stopped or paused, so the header's buttons can be used."""
        return {"state": "running", "since": None, "by": None, "waiting": [], "notrec": [], "orphans": [],
                "stopped": {"jobs": [], "panes": [], "merge": [], "vms": [], "bg": []},
                "pause": {"paused": False, "since": None, "by": None, "words": None, "stopped": {"jobs": [], "merge": [], "bg": []},
                          "app": None, "held": None}}

    @staticmethod
    def machine_live(now, since=None):
        """`machine_live.Reader.ask`: a reading each second, those after `since` as points."""
        at = int(now)
        first = at - 119 if since is None else max(at - 119, int(since) + 1)
        return {"live": True, "at": at, "age": round(now - at, 3), "cards_at": at, "cards_since": at - 1000, "now": reading(at),
                "points": [point(t) for t in range(first, at + 1)]}

    def panes(self, at):
        rows = [{"pane": n, "kind": "claude" if n else "shell", "state": "running", "exit_code": None, "model": "opus", "effort": "high",
                 "context_tokens": 90000 + 1000 * n, "tokens_today": 1000000, "started": 1000 + n} for n in PANES]
        for r in rows:
            r.update(self.title(r["pane"]) if r["pane"] else {})
        labels = [{"id": self.plan_id(at, n), "label": "P%d: Make part %d of %s calm" % (n + 1, n, NAMES[at])}
                  for n in range(PLANS_OPEN + PLANS_DONE)]
        return dict(self.marks(), repo=key(at), panes=rows, plan_labels=labels)

    def plans(self):
        return {"plans": [{"id": r["id"], "task": None, "tasks": 7, "worked": 5400, "tokens": 9000000, "reviews": 3, "goes_on": False,
                           "counts": {"done": r["done"], "running": 0, "waiting": 7 - r["done"]}}
                          for r in self.doc["runs"] if r["kind"] == "plan"]}

    @staticmethod
    def eureka():
        when = "2026-01-02T10:00:00+0000"
        reqs = [{"id": "REQ-%d" % (n + 1), "repo": "/work/" + NAMES[n % len(NAMES)], "project": NAMES[n % len(NAMES)], "kind": "experiment",
                 "question": "Is way %d faster than today's way?" % n, "state": ("working", "locked", "completed")[n % 3],
                 "verdict": "adopt" if n % 3 == 2 else None, "created": when, "updated": when,
                 "budget": {"sessions": 6, "usd": 20.0}, "usage": {"sessions": 3, "usd": 4.1}, "tasks": [], "waiting_tasks": [],
                 "ack": None, "needs_ack": False} for n in range(30)]
        return {"generated": when, "goals": [], "reqs": reqs, "ideas": []}

    # ---- a request
    def answer(self, method, path, _headers=None, _body=None, _timeout=None):
        """-> (status, [(header, value)], body)."""
        status, headers, body = self.found(method, path)
        return status, list(headers.items()), body

    def found(self, method, path):
        url = urlsplit(path)
        at, query = url.path, parse_qs(url.query)
        if at == "/" or at.startswith("/web/"):
            return self.file(at)
        kind = {"/api/plans.json": "plans", "/api/eureka.json": "eureka"}.get(at, "other")
        if at == "/api/term/panes" and "repo" in query:
            kind = "panes"
        time.sleep(self.delays[kind])
        if method != "GET":
            return self.json({"ok": True})
        if at in ("/api/runs.json", "/api/runs-delta.json"):
            return self.runs(at, query)
        if at == "/api/term/repos":
            return self.json(self.repos())
        if at == "/api/term/panes":
            known, asked = [key(i) for i in range(len(NAMES))], query.get("repo", [None])[0]
            if asked is None:
                return self.json(self.marks())
            return self.json(self.panes(known.index(asked))) if asked in known else self.json({"error": "unknown repo"}, 404)
        if at == "/api/plans.json":
            return self.json(self.plans())
        if at == "/api/eureka.json":
            return self.json(self.eureka())
        if at == "/api/machine.json":
            return self.json(self.machine(time.time()))
        if at == "/api/machine-live.json":
            return self.json(self.machine_live(time.time(), float(query["since"][0]) if "since" in query else None))
        if at == "/api/term/control":
            return self.json(self.control())
        if at == "/api/term/eurekas":
            return self.json({"max": 6, "memory": {"ok": True, "why": ""}, "v": 1, "eurekas": []})
        self.unknown.add(at)
        return self.json({"error": "not in the test window"}, 404)

    def runs(self, at, query):
        with self.lock:
            now, changed = time.monotonic(), []
            if self.moving and now - self.changed_at > 2:          # a job goes on: some runs are new in the next poll
                self.changed_at, self.version = now, self.version + 1
                changed = [r for r in self.doc["runs"] if r["kind"] == "task" and r["status"] == "running"][:3]
                for r in changed:
                    r["ctx"] += 100
            version, since = "v%d" % self.version, query.get("since", [None])[0]
            if at.endswith("runs.json"):
                return self.json(self.doc, tag=version)
            if since == version:
                return 304, {"ETag": '"%s"' % version}, b""
            if changed and since == "v%d" % (self.version - 1):
                return self.json({"version": version, "since": since, "runs": changed, "parts": {}, "gone": []}, tag=version)
            return self.json({"version": version, "doc": self.doc}, tag=version)

    @staticmethod
    def json(doc, status=200, tag=None):
        body = json.dumps(doc).encode()
        tag = tag or hashlib.sha256(body).hexdigest()[:20]
        return status, {"Content-Type": "application/json", "ETag": '"%s"' % tag, "Cache-Control": "no-store"}, body

    def file(self, at):
        path = (self.web / ("index.html" if at == "/" else at[len("/web/"):])).resolve()
        if self.web.resolve() not in path.parents or not path.is_file():
            return 404, {"Content-Type": "text/plain"}, b"no such file"
        kind = TYPES.get(path.suffix, "application/octet-stream")
        return 200, {"Content-Type": kind, "Cache-Control": "no-cache", "Content-Security-Policy": CSP}, path.read_bytes()


# ---------------------------------------------------------------------------------------------------------- the panes
def on(rgb):
    return "\x1b[48;2;%d;%d;%dm" % tuple(rgb)


def line(repo, pane, n, cols):
    """One coloured line of output, as a tool's result looks."""
    mark = ("\x1b[32m+", "\x1b[31m-", "\x1b[36m●", "\x1b[33m⎿", "\x1b[2m ")[n % 5]
    text = "%s %5d\x1b[0m \x1b[1mstep\x1b[0m \x1b[38;5;%dmpart_%d.py\x1b[0m" % (mark, n, 17 + n * 7 % 200, n * 13 % 97)
    if cols > 70:
        text += " reads \x1b[35m%d\x1b[0m lines of repository %d, pane %d" % (n * 31 % 900, repo, pane)
    return text


class Pane:
    """The program of one pane: a screen like Claude Code's, whose last lines are redrawn in one synchronized piece (mode 2026)."""
    HEIGHT = 6                                    # lines of the block at the bottom: work, empty, rule, input, rule, status

    def __init__(self, repo, pane, replay):
        self.repo, self.pane, self.replay = repo, pane, replay
        self.size, self.n, self.tick, self.keys, self.typed = (110, 36), 0, 0, 0, ""
        self.lock = threading.Lock()

    def block(self):
        rule = "\x1b[2m" + "─" * max(20, self.size[0] - 1) + "\x1b[0m"
        mark = on(ECHO[self.keys % 2]) + "        \x1b[0m" if self.keys else "        "
        return ["\x1b[38;5;174m%s Working… (%ds · ↓ %.1fk tokens)\x1b[0m" % ("✻✶✳✢·"[self.tick % 5], self.tick // 10, self.tick / 9),
                "", rule, "> " + mark + " " + self.typed[-24:], rule,
                on(swatch(self.repo, self.pane)) + " " * 12 + "\x1b[0m  opus · context %d%% · %d keys" % (30 + self.tick % 50, self.keys)]

    def screen(self):
        """The replay: `replay` bytes of old output, then the block."""
        out, size = [], 0
        while size < self.replay:
            out.append(line(self.repo, self.pane, self.n, self.size[0]) + "\r\n")
            size += len(out[-1])
            self.n += 1
        return "".join(out) + "\r\n".join(self.block())

    def redraw(self, more=0):
        """The block again, `more` new lines of output above it."""
        new = ""
        for _ in range(more):
            new += "\x1b[2K" + line(self.repo, self.pane, self.n, self.size[0]) + "\r\n"
            self.n += 1
        return "\x1b[?2026h\x1b[%dA\r" % (self.HEIGHT - 1) + new + "\r\n".join("\x1b[2K" + x for x in self.block()) + "\x1b[?2026l"

    def whole(self, more):
        """The whole screen drawn anew."""
        top = [line(self.repo, self.pane, self.n + i, self.size[0]) for i in range(max(1, self.size[1] - self.HEIGHT))]
        self.n += more
        return "\x1b[?2026h\x1b[H" + "\r\n".join("\x1b[2K" + x for x in top + self.block()) + "\x1b[?2026l"


class Panes:
    """`connect()` gives what `deskapp_panes.Panes` wants from the board: a connected socket. It speaks the pane's WebSocket.
    `print_out`: whether the panes print; then `lines` new lines and a new status line `rate` times a second."""

    def __init__(self, replay=150000, lines=3, rate=10.0, echo_s=0.0, redraw_all=False):
        self.replay, self.lines, self.rate, self.echo_s, self.redraw_all = replay, lines, rate, echo_s, redraw_all
        self.print_out, self.programs, self.lock = threading.Event(), {}, threading.Lock()
        self.opened = 0                            # connections so far: going back to a kept repository makes none

    def connect(self):
        self.opened += 1
        mine, theirs = socket.socketpair()
        threading.Thread(target=self.live, args=(mine,), daemon=True).start()
        return theirs

    def live(self, sock):
        gone = threading.Event()
        try:
            self.serve(sock, gone)
        except (OSError, ValueError, KeyError):         # the page left the pane
            pass
        finally:
            gone.set()
            sock.close()

    def serve(self, sock, gone):
        stream = sock.makefile("rb")
        first, head = stream.readline().decode("latin-1").split(), {}
        while True:
            text = stream.readline().decode("latin-1").strip()
            if not text:
                break
            name, _, value = text.partition(":")
            head[name.strip().lower()] = value.strip()
        q = parse_qs(urlsplit(first[1]).query)
        repo, pane = [key(i) for i in range(len(NAMES))].index(q["repo"][0]), int(q["pane"][0])
        word = head["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"          # RFC 6455
        accept = base64.b64encode(hashlib.sha1(word.encode()).digest()).decode()
        sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode())
        with self.lock:
            p = self.programs.setdefault((repo, pane), Pane(repo, pane, self.replay))
        out = threading.Lock()

        def send(text, op=2):
            data = text.encode()
            n = len(data)
            size = bytes([n]) if n < 126 else b"\x7e" + struct.pack("!H", n) if n < 65536 else b"\x7f" + struct.pack("!Q", n)
            with out:
                sock.sendall(bytes([0x80 | op]) + size + data)

        with p.lock:
            send(json.dumps({"type": "pty_size", "cols": p.size[0], "rows": p.size[1]}), 1)
            send(p.screen())
        threading.Thread(target=self.printing, args=(p, send, gone), daemon=True).start()
        self.read(stream, p, send)

    def printing(self, p, send, gone):
        """`rate` times a second, each pane at its own moment."""
        time.sleep(0.013 * (p.pane + p.repo))
        while not gone.is_set():
            if not self.print_out.wait(0.2):
                continue
            began = time.monotonic()
            with p.lock:
                p.tick += 1
                try:
                    send(p.whole(self.lines) if self.redraw_all else p.redraw(self.lines))
                except OSError:
                    return
            gone.wait(max(0.0, 1.0 / self.rate - (time.monotonic() - began)))

    def read(self, stream, p, send):
        """The page's frames: its size, keys."""
        def exactly(n):
            data = stream.read(n)
            if len(data) < n:
                raise ConnectionError
            return data
        while True:
            b1, b2 = exactly(2)
            n = b2 & 0x7F
            n = struct.unpack("!H", exactly(2))[0] if n == 126 else struct.unpack("!Q", exactly(8))[0] if n == 127 else n
            mask = exactly(4) if b2 & 0x80 else b"\0\0\0\0"
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(exactly(n)))
            if b1 & 0x0F == 8:
                return
            if b1 & 0x0F != 1:
                continue
            m = json.loads(data)
            if m.get("type") == "resize":
                with p.lock:
                    if p.size != (m["cols"], m["rows"]):
                        p.size = m["cols"], m["rows"]
                        send(json.dumps({"type": "pty_size", "cols": p.size[0], "rows": p.size[1]}), 1)
                        send(p.redraw())
            elif m.get("type") == "input":
                text = "".join(c for c in str(m.get("data")) if c.isalnum())
                if text:
                    time.sleep(self.echo_s)
                    with p.lock:
                        p.keys += len(text)
                        p.typed = (p.typed + text)[-24:]
                        send(p.redraw())
