# -*- coding: utf-8 -*-
"""The Terminal tab's login secret (review R1 F1) and its per-login cookies (R2 A02): only a browser that logged in
reaches `/api/term/*` beyond the public repo list.

The secret: 64 hex in `~/.ccbridge/term/board.secret` (file 0600, dir 0700), created on first need
(`ensure_secret`, atomic: a 0600 temp file linked into place, so a reader never sees it half written), replaced by
`rotate` (`ccbridge term open --rotate`). `ccbridge term open` hands it to Ve's browser in the URL fragment (never
sent to a server, never logged); the page POSTs it once to `/api/term/login`, which answers with a cookie named
`ccb_term_<port>` (`cookie_name`: the board's port in the name) whose value is 64 random hex, new on every login
(never the secret, never derived from it), `HttpOnly; SameSite=Strict; Path=/api/term; Max-Age=MAX_AGE` (7 days).
Server-side record (`logins.json`, 0600, under its flock `logins.lock`): sha256(value) -> {port, expiry, the
secret's fingerprint}; a value is valid only on its port, before its expiry, while the secret it was minted under is
current, and while its record exists. `rotate` (new secret) and `revoke_all` (`ccbridge term logout`) drop every
record: every cookie stops working at once, and the board server closes every open terminal WebSocket at its next
check (`webterm.bridge`, R2 A05). Every comparison is `hmac.compare_digest` on bytes.
Browsers send a 127.0.0.1 cookie to every port (RFC 6265 8.5): another local server Ve's browser visits can still
receive it; the port in the name, the 7 days and logout / rotate limit that, they do not prevent it.
Standard library only."""
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from . import config

COOKIE = "ccb_term"                 # + "_<port>" (cookie_name)
MAX_AGE = 7 * 24 * 3600
MAX_LOGINS = 64                     # records kept (oldest dropped first)
SECRET_RE = re.compile(r"[0-9a-f]{64}")
COOKIE_RE = re.compile(r"[0-9a-f]{64}")


def term_dir():
    d = config.home() / "term"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def secret_path():
    return config.home() / "term" / "board.secret"


def read_secret():
    """The secret, or None (no file, unreadable, or not 64 hex). Never creates anything (the server side)."""
    try:
        with open(secret_path(), "rb") as f:
            s = f.read(200).decode("ascii", "replace").strip()
    except OSError:
        return None
    return s if SECRET_RE.fullmatch(s) else None


def _write_new(path, value, replace):
    """value -> path, atomically, mode 0600: a private temp file, then link (create only) or rename (replace)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(value + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        if replace:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)                     # FileExistsError when another process won the race
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def ensure_secret():
    """The secret, created (0600 in a 0700 dir) when there is none; a broken file (not 64 hex) is replaced."""
    term_dir()
    path = secret_path()
    for _ in range(3):
        s = read_secret()
        if s:
            os.chmod(path, 0o600)
            return s
        try:
            _write_new(path, secrets.token_hex(32), replace=path.exists())
        except FileExistsError:
            continue
    s = read_secret()
    if not s:
        raise OSError(f"cannot create the terminal secret {path}")
    return s


def rotate():
    """A new secret and no login records: every cookie stops working at once."""
    term_dir()
    _write_new(secret_path(), secrets.token_hex(32), replace=True)
    revoke_all()
    return read_secret()


def cookie_name(port):
    return f"{COOKIE}_{int(port)}"


def _digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _fingerprint(secret):
    return hashlib.sha256(b"ccbridge terminal secret fp\0" + secret.encode("ascii")).hexdigest()


def _logins(change=None):
    """Read (and with `change`, rewrite under the flock) the login records {sha256(value): {port, exp, fp}}."""
    d = term_dir()
    with open(d / "logins.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX if change else fcntl.LOCK_SH)
        try:
            with open(d / "logins.json", encoding="ascii") as f:
                doc = json.load(f)
            doc = doc if isinstance(doc, dict) else {}
        except (OSError, ValueError, UnicodeDecodeError):
            doc = {}
        if change:
            doc = change(doc)
            _write_new(d / "logins.json", json.dumps(doc, sort_keys=True), replace=True)
    return doc


def _exp(rec):
    """A record's expiry, 0 for anything malformed (a hand-edited file never raises)."""
    e = rec.get("exp") if isinstance(rec, dict) else None
    return float(e) if isinstance(e, (int, float)) and not isinstance(e, bool) else 0.0


def revoke_all():
    """Drop every login record (`ccbridge term logout`, `rotate`)."""
    _logins(lambda doc: {})


def new_login(port, secret, ttl=None):
    """A fresh cookie value for `port`, recorded server-side (expired records pruned, at most MAX_LOGINS kept).
    `ttl` (seconds): a one-shot login (the CLI's, `eureka_pane`) that lives that long and drops no other record, so
    it never evicts a browser login; it has the soonest expiry, so a later browser login evicts it first."""
    value, now = secrets.token_hex(32), time.time()

    def add(doc):
        live = {k: v for k, v in doc.items() if _exp(v) > now}
        live[_digest(value)] = {"port": int(port), "exp": now + (MAX_AGE if ttl is None else float(ttl)),
                                "fp": _fingerprint(secret)}
        if ttl is not None:
            return live
        keep = sorted(live.items(), key=lambda kv: kv[1]["exp"])[-MAX_LOGINS:]
        return dict(keep)
    _logins(add)
    return value


def revoke(value):
    """Drop the one login record of cookie `value` (the CLI's one-shot login, revoked in a `finally`); other records
    are kept as they are. Unknown or malformed values change nothing."""
    if not isinstance(value, str) or not COOKIE_RE.fullmatch(value):
        return
    dv = _digest(value)
    _logins(lambda doc: {k: v for k, v in doc.items() if k != dv})


def login_cookie(given, port):
    """given (the login body's secret) -> the Set-Cookie value of a new login on `port` when it equals the current
    secret (constant time, one read of the file), else None (also without a secret file)."""
    want = read_secret()
    if not want or not isinstance(given, str) or not SECRET_RE.fullmatch(given):
        return None
    if not hmac.compare_digest(given.encode("ascii"), want.encode("ascii")):
        return None
    return (f"{cookie_name(port)}={new_login(port, want)}; HttpOnly; SameSite=Strict; Path=/api/term; "
            f"Max-Age={MAX_AGE}")


def cookies(header, port):
    """Every value of the port's cookie in a Cookie header (a browser may send several)."""
    out, name = [], cookie_name(port)
    for part in (header or "").split(";"):
        k, sep, value = part.strip().partition("=")
        if sep and k == name:
            out.append(value.strip().strip('"'))
    return out


def session(header, port):
    """-> the cookie value of a live login on `port` in the Cookie header, or None. Constant time per comparison."""
    want = read_secret()
    if not want:
        return None
    fp, now = _fingerprint(want).encode("ascii"), time.time()
    records = _logins()
    found = None
    for v in cookies(header, port):
        if not COOKIE_RE.fullmatch(v):
            continue
        dv = _digest(v).encode("ascii")
        for k, rec in records.items():
            if not isinstance(rec, dict) or not isinstance(k, str) or not k.isascii():
                continue
            if hmac.compare_digest(dv, k.encode("ascii")) and rec.get("port") == int(port) \
                    and _exp(rec) > now and hmac.compare_digest(str(rec.get("fp")).encode(), fp):
                found = v
    return found


def cookie_ok(header, port):
    return session(header, port) is not None


def still_valid(value, port):
    """The login of cookie `value` on `port` is still live (an open WebSocket re-checks it)."""
    return session(f"{cookie_name(port)}={value}", port) is not None


def open_url(port, secret):
    """The URL `ccbridge term open` prints / opens: the board's Terminal route, the secret in the fragment."""
    return f"http://127.0.0.1:{int(port)}/#/terminal?k={secret}"
