# -*- coding: utf-8 -*-
"""The Terminal tab's login secret (review R1 F1) and its per-login cookies (R2 A02): only a browser that logged in
reaches `/api/term/*` beyond the public repo list.

The secret: 64 hex in `~/.ccbridge/term/board.secret` (file 0600, dir 0700), created on first need
(`ensure_secret`, atomic: a 0600 temp file linked into place, so a reader never sees it half written), replaced by
`rotate` (`ccbridge term open --rotate`). `ccbridge term open` hands it to Ve's browser in the URL fragment (never
sent to a server, never logged); the page POSTs it once to `/api/term/login`, which answers with a cookie named
`ccb_term_<port>` (`cookie_name`: the board's port in the name) whose value is 64 random hex, new on every login
(never the secret, never derived from it), `HttpOnly; SameSite=Strict; Path=/api/term; Max-Age=MAX_AGE` (30 days).
Server-side record (`logins.json`, 0600, under its flock `logins.lock`): sha256(value) -> {port, expiry, the
secret's fingerprint, and `fixed` for a one-shot `ttl` login}; a value is valid only on its port, before its expiry, while the secret it was minted under is
current, and while its record exists. `rotate` (new secret) and `revoke_all` (`ccbridge term logout`) drop every
record: every cookie stops working at once, and the board server closes every open terminal WebSocket at its next
check (`webterm.bridge`, R2 A05). Sliding renewal (`renew`): a browser login used on an authenticated `/api/term/*`
request gets its record's expiry moved to now + MAX_AGE and the same cookie re-sent, at most once per RENEW_EVERY;
never a `fixed` (one-shot) login, an expired, revoked, other-secret or other-port one. Every comparison is `hmac.compare_digest` on bytes.
A remote device's login (`webremote`, G-16) is the same record + `dev` (the device's digest, `termdevice`); its
cookie is `Path=/; Secure` and `revoke_device` drops its records.
Browsers send a 127.0.0.1 cookie to every port (RFC 6265 8.5): another local server Ve's browser visits can still
receive it; the port in the name and logout / rotate limit that, they do not prevent it. With sliding renewal a
leaked value that keeps being used never expires: only logout / rotate bound it (the 30 days bound only an unused one).
Standard library only."""
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import time
from pathlib import Path

from . import config

COOKIE = "ccb_term"                 # + "_<port>" (cookie_name)
MAX_AGE = 30 * 24 * 3600
RENEW_EVERY = 24 * 3600             # a browser login's record is extended (and its cookie re-sent) at most this often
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


def new_login(port, secret, ttl=None, dev=None):
    """A fresh cookie value for `port`, recorded server-side (expired records pruned, at most MAX_LOGINS kept).
    `ttl` (seconds): a one-shot login (the CLI's, `eureka_pane`) that lives that long and drops no other record, so
    it never evicts a browser login; it has the soonest expiry, so a later browser login evicts it first. Its record
    is marked `fixed`: `renew` never extends it. `dev`: a remote device's digest (`termdevice`), kept in the record."""
    value, now = secrets.token_hex(32), time.time()

    def add(doc):
        live = {k: v for k, v in doc.items() if _exp(v) > now}
        live[_digest(value)] = {"port": int(port), "exp": now + (MAX_AGE if ttl is None else float(ttl)),
                                "fp": _fingerprint(secret)}
        if dev:
            live[_digest(value)]["dev"] = dev
        if ttl is not None:
            live[_digest(value)]["fixed"] = True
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


def revoke_device(dev):
    """Drop every login record minted for remote device `dev` (`termdevice.revoke`)."""
    _logins(lambda doc: {k: v for k, v in doc.items() if not (isinstance(v, dict) and v.get("dev") == dev)})


def secret_ok(given):
    """given == the current secret (constant time) -> the secret, else None."""
    want = read_secret()
    if not want or not isinstance(given, str) or not SECRET_RE.fullmatch(given):
        return None
    return want if hmac.compare_digest(given.encode("ascii"), want.encode("ascii")) else None


def login_cookie(given, port, dev=None):
    """given (the login body's secret) -> the Set-Cookie value of a new login on `port` when it equals the current
    secret (constant time, one read of the file), else None (also without a secret file). `dev`: a remote device's
    login (cookie `Path=/; Secure`: every board route over Tailscale Serve needs it, `webremote`)."""
    want = secret_ok(given)
    return _set_cookie(port, new_login(port, want, dev=dev), remote=bool(dev)) if want else None


def _set_cookie(port, value, remote=False):
    """The Set-Cookie value for cookie `value` on `port` (a login and its renewals send the same attributes)."""
    where = "Path=/; Secure" if remote else "Path=/api/term"
    return f"{cookie_name(port)}={value}; HttpOnly; SameSite=Strict; {where}; Max-Age={MAX_AGE}"


def _due(doc, value, port, fp, now):
    """The key of `value`'s record when it is a live, renewable browser login on `port` under the secret of
    fingerprint `fp` whose last renewal is RENEW_EVERY old or more, else None. Constant time per comparison."""
    dv, found = _digest(value).encode("ascii"), None
    for k, rec in doc.items():
        if not isinstance(rec, dict) or not isinstance(k, str) or not k.isascii():
            continue
        if hmac.compare_digest(dv, k.encode("ascii")) and rec.get("port") == int(port) \
                and hmac.compare_digest(str(rec.get("fp")).encode(), fp) \
                and rec.get("fixed", False) is False and now < _exp(rec) <= now + MAX_AGE - RENEW_EVERY:
            found = k
    return found


def renew(value, port):
    """Sliding renewal of the browser login of cookie `value` on `port` (the value `session` returned): when it is
    due, its record's expiry -> now + MAX_AGE (under the flock, re-checked there) and the Set-Cookie value that
    re-sends the same cookie is returned; else None and nothing is written (the board polls often). Never creates or
    revives a record; never a `fixed` (one-shot), expired, revoked, other-port or other-secret one."""
    want = read_secret()
    if not want or not isinstance(value, str) or not COOKIE_RE.fullmatch(value):
        return None
    fp = _fingerprint(want).encode("ascii")
    if _due(_logins(), value, port, fp, time.time()) is None:
        return None                                        # the common case: a shared read, no write
    done = []

    def extend(doc):
        now = time.time()
        k = _due(doc, value, port, fp, now)
        if k is not None:
            doc[k] = dict(doc[k], exp=now + MAX_AGE)
            done.append(bool(doc[k].get("dev")))
        return doc
    try:
        _logins(extend)
    except OSError:                                        # best effort: the request itself is still answered
        return None
    return _set_cookie(port, value, remote=done[0]) if done else None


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
    return live(header, port)[0]


def live(header, port):
    """-> (cookie value, its record) of a live login on `port` in the Cookie header, or (None, None)."""
    want = read_secret()
    if not want:
        return None, None
    fp, now = _fingerprint(want).encode("ascii"), time.time()
    records = _logins()
    found = (None, None)
    for v in cookies(header, port):
        if not COOKIE_RE.fullmatch(v):
            continue
        dv = _digest(v).encode("ascii")
        for k, rec in records.items():
            if not isinstance(rec, dict) or not isinstance(k, str) or not k.isascii():
                continue
            if hmac.compare_digest(dv, k.encode("ascii")) and rec.get("port") == int(port) \
                    and _exp(rec) > now and hmac.compare_digest(str(rec.get("fp")).encode(), fp):
                found = (v, rec)
    return found


def still_valid(value, port):
    """The login of cookie `value` on `port` is still live (an open WebSocket re-checks it)."""
    return session(f"{cookie_name(port)}={value}", port) is not None


def open_cmd():
    """The lock page's command (a 401's "open"): this checkout's `bin/ccbridge term open`, home shown as `~`, so it
    works in a fresh shell without ccbridge on PATH; `ccbridge term open` when the launcher is missing."""
    exe = Path(__file__).resolve().parent.parent / "bin" / "ccbridge"
    if not exe.is_file():
        return "ccbridge term open"
    p, home = str(exe), os.path.expanduser("~").rstrip("/")
    shown = "~/" + shlex.quote(p[len(home) + 1:]) if home and p.startswith(home + "/") else shlex.quote(p)
    return f"{shown} term open"


def open_url(port, secret, host="127.0.0.1"):
    """The URL `ccbridge term open` prints / opens: the board's Terminal route, the secret in the fragment. Whoever
    holds the port gets the secret: ask `boardproof.host` first."""
    return f"http://{host}:{int(port)}/#/terminal?k={secret}"
