# -*- coding: utf-8 -*-
"""What a checkout says about where it comes from, for `repoid`: the address of its remote `origin` in one form, and the main checkout
of a linked worktree. Read from the files in `.git`: no subprocess, so also inside a transaction of the store."""
import os
import re
import stat
from urllib.parse import unquote

PORTS = {"http": "80", "https": "443", "ssh": "22", "git+ssh": "22", "ssh+git": "22", "git": "9418"}


def address(url):
    """A remote's address in one form for https, ssh and `git@host:`: `host/path`, the host in small letters, without user, password,
    the scheme's own port and `.git`. An ssh path below the home of a user other than `git` keeps the user: `host/~user/path`. A local
    folder: `file:<real path>`. None: nothing two clones could be known by, or a password may be left in it."""
    url = (url or "").strip()
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*)://(.*)", url)
    if m and m.group(1).lower() != "file":
        scheme, (host, _, path) = m.group(1).lower(), m.group(2).partition("/")
        user, _, host = host.rpartition("@")
        host = host.lower()
        if "@" in path or (scheme.startswith("http") and re.search(r"[?#]", path)):     # a `/` in the password, a token as a parameter
            return None
        port = re.search(r":(\d*)$", host)
        if port and port.group(1) in ("", PORTS.get(scheme)):
            host = host[:port.start()]
        path = unquote(path)
        if "ssh" in scheme and path.startswith("~/"):
            path = _below_home(unquote(user.partition(":")[0]), path)
    elif m or url.startswith("/"):
        path = unquote(m.group(2)[len("localhost"):] if m and m.group(2).startswith("localhost/") else m.group(2)) if m else url
        if not path.startswith("/"):
            return None
        path = os.path.realpath(path)
        return "file:" + (path[:-len("/.git")] if path.endswith("/.git") else path)
    else:
        m = re.match(r"(?:([^@/:]+)@)?(\[[^\]/]+\]|[^:/\[\]]+):(.+)", url)
        if not m or "@" in m.group(3) or m.group(3).startswith(":"):                    # `helper::address`
            return None
        host, path = m.group(2).lower(), _below_home(m.group(1), m.group(3))
    path = re.sub(r"/{2,}", "/", path).strip("/")
    path = path[:-len(".git")] if path.endswith(".git") else path
    return f"{host}/{path.rstrip('/')}" if host and path.strip("/") else None


def _below_home(user, path):
    """An ssh path as its user sees it. `git` (the hosting services) and no user at all: as it is written."""
    if not user or user == "git" or path.startswith("/") or (path.startswith("~") and not path.startswith("~/")):
        return path
    return f"~{user}/{path[2:] if path.startswith('~/') else path}"


def origin(path):
    """`address` of the remote `origin` of the checkout at `path`; None without one, also for a linked worktree or a submodule."""
    try:
        with open(os.path.join(path, ".git", "config"), encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read(1 << 20).splitlines()
    except (OSError, ValueError):
        return None
    here, url = False, None
    for ln in lines:
        ln = ln.strip()
        if ln.startswith("["):
            here = re.match(r'\[\s*remote\s+"origin"\s*\]', ln, re.I) is not None
            ln = ln.partition("]")[2].strip() if here else ""
        m = re.match(r"url\s*=\s*(.*)", ln, re.I) if here and url is None else None        # several: git fetches from the first
        if m:
            v = m.group(1)
            q = re.match(r'"((?:[^"\\]|\\.)*)"', v)
            url = re.sub(r"\\(.)", r"\1", q.group(1)) if q else re.split(r"\s[#;]", v)[0].strip()
    try:
        return address(url)
    except (OSError, ValueError):
        return None


def there(path):
    """Is the folder `path` there? One in a home that is closed to this account is: nobody here can say that it has gone."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def top(path):
    """The real path; that of its main checkout for a linked worktree."""
    real = os.path.realpath(path)
    g = os.path.join(real, ".git")
    if os.path.isfile(g):
        try:
            with open(g, encoding="utf-8") as f:
                line = f.read(4096).strip()
        except (OSError, ValueError):
            return real
        gd = os.path.join(real, line[len("gitdir:"):].strip()) if line.startswith("gitdir:") else ""
        if "/.git/worktrees/" in gd:
            return os.path.realpath(gd.split("/.git/worktrees/")[0])
    return real
