# -*- coding: utf-8 -*-
"""The Terminal tab's login secret (review R1 F1): only a browser that holds it reaches `/api/term/*` beyond the
public repo list.

The secret: 64 hex in `~/.ccbridge/term/board.secret` (file 0600, dir 0700), created on first need
(`ensure_secret`, atomic: a 0600 temp file linked into place, so a reader never sees it half written), replaced by
`rotate` (`ccbridge term open --rotate`). `ccbridge term open` hands it to Ve's browser in the URL fragment (never
sent to a server, never logged); the page POSTs it once to `/api/term/login`, which answers with the cookie
`ccb_term` = HMAC-SHA256(secret, COOKIE_LABEL) (never the secret itself), `HttpOnly; SameSite=Strict;
Path=/api/term; Max-Age=MAX_AGE`. Every check re-reads the file, so a rotation locks out every old cookie at
once, with no server restart. Every comparison is `hmac.compare_digest` on bytes.
Standard library only."""
import hashlib
import hmac
import os
import re
import secrets

from . import config

COOKIE = "ccb_term"
COOKIE_LABEL = b"ccbridge terminal cookie v1"
MAX_AGE = 30 * 24 * 3600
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
    """A new secret: every cookie made from the old one stops working at once."""
    term_dir()
    _write_new(secret_path(), secrets.token_hex(32), replace=True)
    return read_secret()


def cookie_value(secret):
    return hmac.new(secret.encode("ascii"), COOKIE_LABEL, hashlib.sha256).hexdigest()


def set_cookie(secret):
    """The Set-Cookie header value that `/api/term/login` answers with."""
    return f"{COOKIE}={cookie_value(secret)}; HttpOnly; SameSite=Strict; Path=/api/term; Max-Age={MAX_AGE}"


def login_cookie(given):
    """given (the login body's secret) -> the Set-Cookie value when it equals the current secret (constant time,
    one read of the file: a rotation in between never mints a cookie for a secret the caller did not give), else
    None (also without a secret file)."""
    want = read_secret()
    if not want or not isinstance(given, str) or not SECRET_RE.fullmatch(given):
        return None
    return set_cookie(want) if hmac.compare_digest(given.encode("ascii"), want.encode("ascii")) else None


def cookies(header):
    """Every value of the `ccb_term` cookie in a Cookie header (a browser may send several)."""
    out = []
    for part in (header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == COOKIE:
            out.append(value.strip().strip('"'))
    return out


def cookie_ok(header):
    """The Cookie header carries the cookie of the current secret (constant time per value)."""
    want = read_secret()
    if not want:
        return False
    want_b = cookie_value(want).encode("ascii")
    ok = False
    for v in cookies(header):
        if COOKIE_RE.fullmatch(v) and hmac.compare_digest(v.encode("ascii"), want_b):
            ok = True
    return ok


def open_url(port, secret):
    """The URL `ccbridge term open` prints / opens: the board's Terminal route, the secret in the fragment."""
    return f"http://127.0.0.1:{int(port)}/#/terminal?k={secret}"
