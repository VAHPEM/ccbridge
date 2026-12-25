"""Claude Code's own model in the builder test, on the plan of the person who starts it: the login's copy for a room, the
session's settings, and what its stream says beyond a local model's.

The real login file is only read. A room gets a copy without the refresh token and without the MCP services' tokens, in
a memory folder, mounted read only, gone after the run. A session can read its own login (Claude Code needs it), so what
a run leaves on the disk is searched for it, git's packed objects too, and any piece of it goes. Not found: a piece the
session itself encoded in another way (base64, encryption)."""
import collections
import contextlib
import glob
import json
import mmap
import os
import pathlib
import re
import shutil
import stat
import tempfile
import time
import zlib

import sandbox
from relay import Tunnel

HOSTS = ("api.anthropic.com",)      # model requests; signing in and renewing (platform.claude.com) do not happen in a room
SPARE_MIN = 10                      # the login must outlive a run's limit by this much
KEPT = ("accessToken", "expiresAt", "subscriptionType", "rateLimitTier")
SCOPES = ("user:inference",)        # what the copy says of itself: no profile (name, e-mail), MCP servers, plugins, files
INSIDE = f"{sandbox.HOME}/.claude/.credentials.json"
PREFIX = "bakeoff-login-"
PIECE = 16
LOOKED = ("WebSearch", "WebFetch", "RemoteTrigger", "ListAgents", "SendMessage")    # the last three: the account's cloud
NOT_HERE = (*LOOKED, "Agent(isolation:remote)", "mcp__*")                           # agents and its other sessions
SHARE = 0.05                        # a run cut off while it waited for Anthropic is no try from this part of the limit on
UNPACKED_MAX = 1 << 30              # a packed file that gives more than this is not read to its end: it goes
WHY = {"login": "the login was refused", "limit": "the plan's limit is used up", "overloaded": "Anthropic is overloaded",
       "network": "Anthropic cannot be reached", "model": "this login has no such model",
       "room": "the session had a tool it must not have"}
_ERRORS = {"authentication_failed": "login", "oauth_org_not_allowed": "login", "account_on_hold": "login",
           "billing_error": "limit", "rate_limit": "limit", "overloaded": "overloaded", "server_error": "overloaded",
           "model_not_found": "model"}
_TEXTS = (("login", r"not logged in|/login\b|login expired|oauth|authenticat"),
          ("limit", r"hit your .{0,30}limit|usage limit|out of usage"),
          ("overloaded", r"overloaded|\b529\b|at capacity|temporarily limiting|\(429\)"),
          ("network", r"unable to connect|can't reach|couldn't connect|connection (refused|dropped|error)|no internet|"
                      r"timed out|no response from api"))


class NoLogin(Exception):
    """No login that lasts for one more run: nothing is started."""


# --- the login -----------------------------------------------------------------------------------------------------
def login_file():
    return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), ".credentials.json")


def read_login(path, minutes):
    """The login's copy for a room, as a dict. NoLogin when it does not last `minutes` and SPARE_MIN more. No error text
    has anything of the file in it."""
    need = minutes + SPARE_MIN
    try:
        full = json.loads(pathlib.Path(path).read_text())["claudeAiOauth"]
        copy = {k: full[k] for k in KEPT if k in full}
        left = (float(copy["expiresAt"]) / 1000 - time.time()) / 60
        if not isinstance(copy["accessToken"], str) or len(copy["accessToken"]) < 2 * PIECE:
            raise ValueError
    except (OSError, ValueError, LookupError, TypeError):
        raise NoLogin("no login of a Claude plan found: sign in with Claude Code (/login), then start this again") from None
    if left < need:
        raise NoLogin(f"the login lives {max(0, int(left))} more minutes, one run needs {need:g}: start this again when "
                      "Claude Code has renewed it (a normal session does so when the old one ends)")
    copy["scopes"] = [s for s in full.get("scopes") or SCOPES if s in SCOPES]
    return {"claudeAiOauth": copy}


def in_memory(path):
    """Is this folder on a file system that lives in memory only?"""
    best = ("", "")
    try:
        for line in pathlib.Path("/proc/self/mounts").read_text().splitlines():
            _, at, kind, *_ = line.split(" ")
            if (path + "/").startswith(at.rstrip("/") + "/") and len(at) >= len(best[0]):
                best = (at, kind)
    except OSError:
        return False
    return best[1] in ("tmpfs", "ramfs")


def memory_folder():
    for d in ("/dev/shm", os.environ.get("XDG_RUNTIME_DIR") or ""):
        if d and in_memory(os.path.realpath(d)) and os.access(d, os.W_OK):
            return d
    raise NoLogin("no memory folder (/dev/shm) for the login's copy")


def pieces_of(token):
    raw = token.encode()
    return [raw] + [raw[i:i + PIECE] for i in range(PIECE, len(raw) - PIECE + 1, PIECE)]


def cross_out(folder, token):
    """Every piece of the token in the files under `folder` becomes x's. -> how many files had one."""
    return _cross_out(folder, pieces_of(token))


def _cross_out(folder, pieces):
    found = 0
    for top, dirs, files in os.walk(folder):
        for d in dirs:
            p = os.path.join(top, d)
            if not os.path.islink(p) and not os.access(p, os.R_OK | os.X_OK):
                os.chmod(p, 0o700)
        for f in files:
            p = os.path.join(top, f)
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode) or not st.st_size:
                continue
            if not os.access(p, os.R_OK | os.W_OK):
                os.chmod(p, stat.S_IMODE(st.st_mode) | 0o600)
            fd = os.open(p, os.O_RDWR | os.O_NOFOLLOW)
            try:
                with mmap.mmap(fd, 0) as m:
                    hit = False
                    for piece in pieces:
                        at = m.find(piece)
                        while at >= 0:
                            hit, m[at:at + len(piece)] = True, b"x" * len(piece)
                            at = m.find(piece, at)
                    found += hit
            finally:
                os.close(fd)
    return found


def _streams(m):
    """Where the compressed streams of a file begin: a loose object of git or a gzip file is one, a pack has one for each
    object. A generator that is sent the end of each stream."""
    if m[:4] != b"PACK":
        if m[:2] == b"\x1f\x8b" or len(m) > 1 and m[0] & 15 == 8 and (m[0] << 8 | m[1]) % 31 == 0:
            yield 0
        return
    at = 12
    for _ in range(int.from_bytes(m[8:12], "big")):
        kind = m[at] >> 4 & 7
        while m[at] & 128:                  # the object's size
            at += 1
        at += 1
        if kind == 6:                       # a delta: where its base lies
            while m[at] & 128:
                at += 1
            at += 1
        elif kind == 7:                     # a delta: its base's name
            at += 20
        at = yield at


def _packed(m, pieces):
    """Does a compressed file hold a piece? A git delta copies from its base, which is searched too, or has the bytes."""
    longest, given = max(map(len, pieces)), 0
    streams = _streams(m)
    try:
        at = next(streams)
        while True:
            z, tail, pos = zlib.decompressobj(47 if m[:2] == b"\x1f\x8b" else 15), b"", at
            data = b""
            while not z.eof:
                if not data:
                    data = m[pos:pos + 65536]
                    pos += len(data)
                    if not data:            # cut short: what is still inside
                        return any(p in tail + z.flush() for p in pieces)
                out = z.decompress(data, 1 << 20)
                data, given = z.unconsumed_tail, given + len(out)
                if given > UNPACKED_MAX or any(p in tail + out for p in pieces):
                    return True
                tail = (tail + out)[-longest:]
            at = streams.send(pos - len(z.unused_data))
    except (StopIteration, zlib.error, IndexError):     # the end, or no such file after all
        return False


def drop_packed(folder, token):
    """Compressed files with a piece of the token go: git's objects and packs, gzip files. -> how many"""
    pieces, found = pieces_of(token), 0
    for top, _, files in os.walk(folder):
        for f in files:
            p = os.path.join(top, f)
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode) or not st.st_size:
                continue
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                with mmap.mmap(fd, 0, access=mmap.ACCESS_READ) as m:
                    hit = _packed(m, pieces)
            finally:
                os.close(fd)
            if hit:
                os.chmod(top, 0o700)
                os.unlink(p)
                found += 1
    return found


def forget_account(room):
    """Claude Code notes whose login it is (e-mail, name, ids) in its own files: that goes, and the e-mail and the ids go
    from its other files, the streams and the patch as well. Not from the clone: the judge gets it as the model
    left it. -> was there any?"""
    known, there = set(), False
    for p in (room / "home").rglob(".claude.json*"):
        if p.is_symlink() or not p.is_file():
            continue
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(p.read_text())
            if isinstance(data, dict) and "oauthAccount" in data:
                account, there = data.pop("oauthAccount"), True
                if isinstance(account, dict):
                    known |= {v.encode() for k, v in account.items() if isinstance(v, str) and len(v) >= 8
                              and k in ("emailAddress", "accountUuid", "organizationUuid")}
                p.write_text(json.dumps(data))
    if known:
        _cross_out(room / "home", known)
        for p in room.iterdir():
            if p.is_file() and not p.is_symlink():
                data = old = p.read_bytes()
                for v in known:
                    data = data.replace(v, b"x" * len(v))
                if data != old:
                    p.write_bytes(data)
    return there


def wipe(room, token):
    """Nothing of the login or the account stays in a run's folder. -> (was the login there?, was the account there?)"""
    login = cross_out(room, token) + drop_packed(room, token)       # the first makes every file readable
    return bool(login), forget_account(pathlib.Path(room))


def unlink_login(home):
    """The empty file bwrap mounted the copy on. `home` was the session's: a link it left there is not followed."""
    way = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with contextlib.suppress(OSError):
        top = os.open(home, way)
        try:
            folder = os.open(".claude", way, dir_fd=top)
            try:
                os.unlink(".credentials.json", dir_fd=folder)
            finally:
                os.close(folder)
        finally:
            os.close(top)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def sweep():
    """Copies left by a runner that was killed: its run's files are searched for the login, then the copy goes."""
    for d in glob.glob(os.path.join(memory_folder(), PREFIX + "*")):
        pid, st = os.path.basename(d)[len(PREFIX):].split("-")[0], os.lstat(d)
        if not pid.isdigit() or alive(int(pid)) or st.st_uid != os.getuid() or not stat.S_ISDIR(st.st_mode):
            continue
        with contextlib.suppress(OSError, ValueError, LookupError):
            token = json.loads(pathlib.Path(d, "login").read_text())["claudeAiOauth"]["accessToken"]
            wipe(pathlib.Path(d, "room").read_text(), token)
        shutil.rmtree(d, ignore_errors=True)


class Guest:
    """What one run's sessions get: the way out and the login's copy."""

    def __init__(self, tunnel, login, room, token):
        self.tunnel, self.room, self._token = tunnel, room, token
        self.crossed_out = self.account = False
        self.binds = [(login, INSIDE)]

    def clean(self):
        """After every session, before anything of it is read."""
        self.crossed_out |= bool(cross_out(self.room, self._token))

    def leave(self):
        """After the run and its patch: what the sessions still needed goes too (git's objects, the account's name)."""
        login, self.account = wipe(self.room, self._token)
        self.crossed_out |= login


class Plan:
    """The way to Claude Code's own model `name`."""

    def __init__(self, name, login=None):
        self.name, self.login = name, login or login_file()

    def check(self, minutes):
        read_login(self.login, minutes)

    @contextlib.contextmanager
    def guest(self, room, minutes):
        copy = read_login(self.login, minutes)      # anew for each run: the real one may have been renewed
        token = copy["claudeAiOauth"]["accessToken"]
        (room / "home" / ".claude").mkdir(parents=True, exist_ok=True)
        folder = tempfile.mkdtemp(prefix=f"{PREFIX}{os.getpid()}-", dir=memory_folder())        # 0700
        tunnel = guest = None
        try:
            pathlib.Path(folder, "room").write_text(str(room))
            login = os.path.join(folder, "login")
            with open(os.open(login, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                json.dump(copy, f)
            tunnel = Tunnel(HOSTS, secret=token)
            guest = Guest(tunnel, login, room, token)
            yield guest
        finally:
            try:
                if guest:
                    guest.leave()
            finally:
                if tunnel:
                    tunnel.close()
                shutil.rmtree(folder, ignore_errors=True)
                unlink_login(room / "home")


# --- the session ---------------------------------------------------------------------------------------------------
def values(name, port):
    """The session's environment. Context window, output limit and retries stay Claude Code's own for this model, as a
    worker of `ccbridge task new --model sonnet` has them; no API key, so the plan pays."""
    return {"ANTHROPIC_API_KEY": "", "HTTPS_PROXY": f"http://127.0.0.1:{port}", "NO_PROXY": "localhost,127.0.0.1,::1",
            "CLAUDE_CODE_SUBAGENT_MODEL": name, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1", "DISABLE_AUTOUPDATER": "1", "ENABLE_TOOL_SEARCH": "false",
            "ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


# Nothing of the account comes in through the login. Web search and web fetch run on Anthropic's side: only this stops them.
SETTINGS = {"syncClaudeAiSkills": False, "syncClaudeAiPlugins": False, "disableClaudeAiConnectors": True}


def _kind(event, error):
    """Why the way to the model ended this session (a key of WHY), or "" when the session ended by itself."""
    if not event.get("is_error") or str(event.get("subtype")).startswith("error_max"):
        return ""
    code = event.get("api_error_status")
    if isinstance(code, int):
        if code in (401, 403):
            return "login"
        if code == 429 or code >= 500:
            return "limit" if code == 429 else "overloaded"
    if error in _ERRORS:
        return _ERRORS[error]
    if code or error:                                   # e.g. 400: the session's own fault
        return ""
    text = str(event.get("result") or event.get("errors") or "")
    return next((k for k, r in _TEXTS if re.search(r, text, re.I)), "")


def _events(path):
    with open(path, errors="replace") as f:
        for line in f:
            with contextlib.suppress(ValueError):
                e = json.loads(line)
                if isinstance(e, dict):
                    yield e


def look(path):
    """One session's stream -> {refused, model, mode, version, cost, used {model: counters}, looked Counter, waited, cut}.
    `cut`: refused only because it was still waiting for Anthropic when it was cut off."""
    out = {"refused": "", "model": "", "mode": "", "version": "", "cost": None, "used": {}, "looked": collections.Counter(),
           "waited": 0.0, "cut": False}
    error = pending = ""
    ended = False
    for e in _events(path):
        kind, sub = e.get("type"), e.get("subtype")
        if kind == "system" and sub == "init":
            out.update(model=str(e.get("model") or ""), mode=str(e.get("permissionMode") or ""),
                       version=str(e.get("claude_code_version") or ""))
            if any(t in LOOKED or str(t).startswith("mcp__") for t in e.get("tools") or []):
                out["refused"] = "room"
        elif kind == "system" and sub == "api_retry":
            pending = _ERRORS.get(e.get("error"), "network")
            out["waited"] += (e.get("retry_delay_ms") or 0) / 1000
        elif kind == "stream_event" or kind == "system" and sub == "thinking_tokens":
            pending = ""                    # an answer is arriving: the retry got through
        elif kind == "assistant":
            m = e.get("message") or {}
            error = str(e.get("error") or "")
            if m.get("model") != "<synthetic>":
                pending = ""
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") in ("tool_use", "server_tool_use"):
                    name, args = str(c.get("name")), c.get("input") or {}
                    if name in (*LOOKED, "web_search", "web_fetch") or name.startswith("mcp__"):
                        out["looked"][name[:80]] += 1
                    elif name in ("Agent", "Task") and isinstance(args, dict) and args.get("isolation") == "remote":
                        out["looked"]["remote agent"] += 1
                    elif name == "Skill" and "anthropic-skills" in json.dumps(args):
                        out["looked"]["Skill of the account"] += 1
        elif kind == "result":
            ended = True
            if isinstance(e.get("total_cost_usd"), (int, float)):
                out["cost"] = e["total_cost_usd"]
            out["used"] = e.get("modelUsage") or {}
            out["refused"] = out["refused"] or _kind(e, error)
    if not ended:                       # cut off or crashed: waiting for Anthropic is not the model's time
        out["cut"] = bool(pending) and not out["refused"]
        out["refused"] = out["refused"] or pending or _ERRORS.get(error, "")
    return out


SHORT = {"input": ("input_tokens", "inputTokens"), "cache_read": ("cache_read_input_tokens", "cacheReadInputTokens"),
         "cache_write": ("cache_creation_input_tokens", "cacheCreationInputTokens"), "output": ("output_tokens", "outputTokens")}


def tokens(home, used):
    """The run's tokens, subagents too: of Claude Code's last result (it counts on over `--resume`) or of the session's
    own record, the larger: a session cut off by time has no result."""
    last = {}
    if any(p.is_symlink() for p in (home / ".claude", home / ".claude" / "projects")):      # leads out of the room's folder
        return {k: sum(u.get(b) or 0 for u in used.values()) for k, (_, b) in SHORT.items()}
    for p in sorted((home / ".claude" / "projects").rglob("*.jsonl")):
        if p.is_symlink() or not p.is_file():
            continue
        for e in _events(p):
            m = e.get("message")
            if e.get("type") == "assistant" and isinstance(m, dict) and isinstance(m.get("usage"), dict):
                last[m.get("id")] = m["usage"]
    return {k: max(sum(u.get(a) or 0 for u in last.values()), sum(u.get(b) or 0 for u in used.values()))
            for k, (a, b) in SHORT.items()}


def record(streams, home, guest, end, minutes=0):
    """The record's fields beside a local model's. `cost_usd`: Claude Code's own figure, at list price; the plan pays.
    A run that its limit of `minutes` ended during a short wait for Anthropic is a lost run, as a local model's would be."""
    seen = [look(p) for p in streams]
    waited = sum(s["waited"] for s in seen)
    for s in seen:
        if s["cut"] and end == "time" and waited < SHARE * minutes * 60:
            s["refused"] = ""
    last = seen[-1] if seen else {}
    costs = [s["cost"] for s in seen if s["cost"] is not None]      # each counts on from the one before: the largest
    used = max((s["used"] for s in seen), key=lambda u: sum(v.get("costUSD") or 0 for v in u.values()), default={})
    looked = sum((s["looked"] for s in seen), collections.Counter())
    if web := sum(v.get("webSearchRequests") or 0 for v in used.values()):
        looked["web searches answered"] = web
    return {"refused": next((s["refused"] for s in seen if s["refused"]), ""), "served": last.get("model") or "",
            "models": sorted(used), "mode": last.get("mode"), "claude_code": last.get("version"),
            "cost_usd": round(max(costs), 4) if costs else None,
            "cost_whole": bool(costs) and last.get("cost") is not None and end != "time",
            "tokens": tokens(home, used), "looked": dict(looked), "refused_hosts": dict(guest.tunnel.refused),
            "waited_s": round(waited), "login_crossed_out": guest.crossed_out, "account_seen": guest.account}
