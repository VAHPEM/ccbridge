# -*- coding: utf-8 -*-
"""Claude Code's own folder in a worker's box (`box.worker`): a `~/.claude` of its own, thrown away with the box, in which only this
project's transcripts are the real ones; settings, plugins and skills are readable, `~/.claude.json` is a copy without other projects and
without the user's MCP servers (the lab is reached through `labside`).

The login. Claude Code renews `.credentials.json` by a rename (seen on 2.1.358: birth time = change time), so a bound file goes stale, and a
renewal in the box could use up the refresh token all panes share. So the box reads a copy with the access token ALONE, in memory (a folder
per box in the user's runtime folder, 0700, gone with the box), bound read-only; `Login` puts a new copy there when the real file changed.
Renewing stays outside: when the token is about to end and no session renewed it, one tiny headless run does (one try per end time, under a
lock; a failure is one line for Ve). Nothing of the content reaches a log, an error or a command line.

`<job>.lock` says that the folder's runner lives. The folder is made and removed, and the lock file unlinked, only by who holds the lock on
the file that is at that path now (`_locked`): a lock on a file without a name keeps nobody out."""
import fcntl
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time

from . import accounts

LOOK_S = 3.0                    # how often the real file is looked at
HELD_S = 5.0                    # how long a start tries for its lock: another runner's sweep holds it for a moment
RENEW_S = 240                   # Claude Code itself renews in the last 5 minutes
NAME = ".credentials.json"
INSIDE = "/run/ccbridge-login"
READ = ("settings.json", "settings.local.json", "CLAUDE.md", "plugins", "skills", "agents", "commands", "hooks", "rules", "output-styles",
        "workflows", "keybindings.json")


def claude_dir():
    return str(accounts.folder())


def login_file(account=accounts.MAIN):
    return os.path.join(claude_dir() if account == accounts.MAIN else str(accounts.folder(account)), NAME)


def slug(path):
    """Claude Code's folder name of a project."""
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in path)


def access_only(text):
    """The credentials without what renews or opens something else (refresh token, MCP services); None when it is no login."""
    try:
        d = json.loads(text)
        o = {k: v for k, v in d["claudeAiOauth"].items() if not k.startswith("refreshToken")}
        return json.dumps({"claudeAiOauth": o}) if o.get("accessToken") else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def ends(text):
    try:
        return float(json.loads(text)["claudeAiOauth"]["expiresAt"]) / 1000
    except (ValueError, KeyError, TypeError):
        return None


def memory():
    """`ccbridge-box` in a folder that is memory and ours alone: the user's runtime folder, else /dev/shm."""
    uid = os.getuid()
    top = next((d for d in (f"/run/user/{uid}", "/dev/shm") if os.path.isdir(d) and os.access(d, os.W_OK)), None)
    if not top:
        raise OSError("no folder in memory for the login's copy")
    d = os.path.join(top, "ccbridge-box" + ("" if top.startswith("/run/") else f"-{uid}"))
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if st.st_uid != uid or not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o077:
        raise OSError(f"{d} is not a folder of yours alone")
    return d


def _locked(fh, path):
    """Lock `fh` now (BlockingIOError: somebody holds it) -> True when it is still the file at `path`, not one that was unlinked."""
    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        return os.path.samestat(os.fstat(fh.fileno()), os.lstat(path))
    except FileNotFoundError:
        return False


def _remove(folder):
    """The folder, then its lock file; the caller holds the lock. A folder that stays keeps its lock file, for the next sweep."""
    shutil.rmtree(folder, ignore_errors=True)
    if not os.path.lexists(folder):
        os.unlink(folder + ".lock")


class Login:
    """The copy for one job, kept fresh by a thread of its runner."""

    def __init__(self, job_id, claude=None, account=accounts.MAIN):
        self.top = memory()
        self.folder, self.claude = os.path.join(self.top, job_id), claude
        self.account, self.src = account, login_file(account)
        self.seen, self.lock, self._stop, self._thread = None, None, threading.Event(), None

    def start(self):
        self._sweep()
        self.lock = self._take()
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        self.look()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _take(self):
        """This job's lock file, open and held; OSError when another runner keeps it."""
        path, end = self.folder + ".lock", time.monotonic() + HELD_S
        while True:
            fh = open(path, "a")
            try:
                if _locked(fh, path):
                    return fh
                why = "its lock file does not stay"
            except BlockingIOError:
                why = "another runner of this job lives"
            except BaseException:
                fh.close()
                raise
            fh.close()
            if time.monotonic() > end:
                raise OSError(f"no copy of the login for this job: {why}")
            time.sleep(0.02)

    def _sweep(self):
        """The copies of runners that were killed: their lock is free."""
        for n in os.listdir(self.top):
            if not n.endswith(".lock") or n == "renew.lock" or n.startswith("renew-"):
                continue
            p = os.path.join(self.top, n)
            try:
                with open(p) as fh:             # not made here when it just went
                    if _locked(fh, p):
                        _remove(p[:-5])
            except OSError:
                pass                            # held: its box lives

    def look(self):
        """A new copy when the real file is another one."""
        try:
            st = os.stat(self.src)
            mark = (st.st_ino, st.st_mtime_ns)
            if mark == self.seen:
                return
            with open(self.src, encoding="utf-8") as fh:
                text = access_only(fh.read())
        except OSError:
            return                              # none (an API key), or just being replaced: the next look
        if text:
            tmp = os.path.join(self.folder, "." + NAME)
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, os.path.join(self.folder, NAME))
            self.seen = mark

    def _run(self):
        while not self._stop.wait(LOOK_S):
            try:
                self.look()
                self.renew()
            except Exception:                   # noqa: BLE001 - the next look tries again; a job never ends for this
                pass

    def renew(self, now=None):
        """-> True when this call let Claude Code renew the login."""
        with open(self.src, encoding="utf-8") as fh:
            text = fh.read()
        end = ends(text)
        if not self.claude or end is None or end - (now or time.time()) > RENEW_S or "refreshToken" not in text:
            return False
        with open(os.path.join(self.top, "renew.lock" if self.account == accounts.MAIN else f"renew-{self.account}.lock"), "a+", encoding="ascii") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            if fh.read().strip() == str(end):   # another runner tried for this token
                return False
            fh.truncate(0)
            fh.write(str(end))
            fh.flush()
            self._ask()
            with open(self.src, encoding="utf-8") as now_there:
                if ends(now_there.read()) == end:
                    self._tell()
        return True

    def _ask(self):
        from .runner import child_env
        d = tempfile.mkdtemp(prefix="ccb-login-")
        try:
            subprocess.run([self.claude, "-p", "Say ok.", "--model", "haiku", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
                            "--no-session-persistence"], cwd=d, env=accounts.env_for(self.account, child_env()), stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def _tell(self):
        from . import logs
        text = "Claude Code's login could not be renewed: sign in again (open claude, then /login), or the running workers stop"
        try:
            if accounts.several():
                text = f"Login of the Claude account {self.account} not renewed, its workers will stop. Sign in: {accounts.sign_in(self.account)}"
                text = text if len(text) <= logs.MSG_CHARS else f"Login of the Claude account {self.account} not renewed: `ccbridge account list` has the command"
            logs.write(text,
                       level="warn", source="box", by="ccbridge", kind="needs-ve")
        except (logs.LogError, OSError):
            pass

    def stop(self):
        self._stop.set()
        if self.lock:                           # else the folder is another runner's, or none
            try:
                _remove(self.folder)
            except OSError:
                pass
            self.lock.close()
            self.lock = None


def own_config(meta):
    """`~/.claude.json` for the box: no user-scope MCP server (their entries may hold keys), no other project."""
    from .worker_sandbox import user_config
    d = dict(user_config(meta))
    d.pop("mcpServers", None)
    mine = {p for x in (meta.get("cwd"), meta.get("repo")) if x for p in (x, os.path.realpath(x))}
    projects = d.get("projects") if isinstance(d.get("projects"), dict) else {}
    d["projects"] = {k: v for k, v in projects.items() if k in mine}
    return json.dumps(d)


def add(b, meta, login):
    """Claude Code's part of the box `b`."""
    c, account = claude_dir(), accounts.of(meta)
    b.read += [os.path.join(c, n) for n in READ]
    # beacon's roles start sessions in the run folder; a worker's own are filed under its working tree
    for d in filter(None, (meta.get("cwd"), meta.get("beacon_run"))):
        for s in {slug(d), slug(os.path.realpath(d))}:
            p = os.path.join(c, "projects", s)
            os.makedirs(p, mode=0o700, exist_ok=True)
            b.write.append(p)
    if meta.get("repo") and meta["repo"] != meta.get("cwd"):
        b.read.append(os.path.join(c, "projects", slug(meta["repo"]), "memory"))      # a worktree's session reads its repository's memory
    b.files[accounts.user_file(account)] = own_config(meta)
    if account != accounts.MAIN:                # its folder in the box: links into main's, as outside, and its own login
        at = str(accounts.folder(account))
        b.symlinks.update({os.path.join(at, n): os.path.join(c, n) for n in ("projects", *READ) if os.path.lexists(os.path.join(at, n))})
        c = at
    if login:
        b.at.append((login.folder, INSIDE))
        b.symlinks[os.path.join(c, NAME)] = INSIDE + "/" + NAME
