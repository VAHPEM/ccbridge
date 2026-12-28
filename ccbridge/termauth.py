# -*- coding: utf-8 -*-
"""The Terminal tab's logins: only a request with one reaches `/api/term/*` beyond the public repo list.

A login is 64 random hex, sent in the header `boardsock.LOGIN` (`X-CCB-Login`) of every request. `new_login` makes it,
for three processes only, each behind `refuse_inside_worker()`: the app's window (`deskapp.mint`, which keeps it out of
the page), the command line for a Eureka pane (`eureka_pane`) and `ccbridge app dial` (`boarddial`). Why a login at all,
when the kernel names the caller's account: a worker outside the box runs under the same one.

The record (`logins.json`, 0600, in the 0700 `term/`, under its flock `logins.lock`): sha256(value) -> {expiry, and
`fixed` for a one-shot `ttl` login, `accounts` for one that may change Claude accounts, `window` [pid, start] for one that may approve}, so reading that file gives no login. A value is valid before its expiry and while its
record exists. `revoke` drops one, `revoke_all` (`ccbridge term logout`) every one: the board closes every open terminal
WebSocket at its next check (`webterm.bridge`, R2 A05). Sliding renewal (`renew`): a login that is used gets its record's
expiry moved to now + MAX_AGE, at most once per RENEW_EVERY; never a `fixed` (one-shot), expired or revoked one. A record
with `port` is a browser's cookie from before the app was the only way in: dropped when read. Every comparison is
`hmac.compare_digest` on bytes. Standard library only."""
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from . import config, store_door_worker

MAX_AGE = 30 * 24 * 3600
RENEW_EVERY = 24 * 3600             # a login's record is extended at most this often
MAX_LOGINS = 64                     # records kept (oldest dropped first)
VALUE_RE = re.compile(r"[0-9a-f]{64}")


def term_dir():
    d = config.home() / "term"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _replace(path, value):
    """value -> path, atomically, mode 0600: a private temp file, then rename."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(value + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def _digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _logins(change=None):
    """Read (and with `change`, rewrite under the flock) the login records {sha256(value): {exp, fixed?}}."""
    d = term_dir()
    with open(d / "logins.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX if change else fcntl.LOCK_SH)
        try:
            with open(d / "logins.json", encoding="ascii") as f:
                doc = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            doc = {}
        doc = {k: v for k, v in (doc.items() if isinstance(doc, dict) else ())
               if k.isascii() and isinstance(v, dict) and "port" not in v}
        if change:
            doc = change(doc)
            _replace(d / "logins.json", json.dumps(doc, sort_keys=True))
    return doc


def _exp(rec):
    """A record's expiry, 0 for anything malformed (a hand-edited file never raises)."""
    e = rec.get("exp")
    return float(e) if isinstance(e, (int, float)) and not isinstance(e, bool) else 0.0


def revoke_all():
    """Drop every login record (`ccbridge term logout`)."""
    _logins(lambda doc: {})


def new_login(ttl=None, accounts=False, window=None):
    """A fresh login, recorded (expired records pruned, at most MAX_LOGINS kept). `ttl` (seconds): a one-shot login
    (`eureka_pane`, `app dial`) that lives that long and drops no other record; its record is marked `fixed`: `renew`
    never extends it. `accounts`: it may change Claude accounts (`may_switch`): the app's window alone asks for it (`deskapp.mint`).
    `window`: the pid of the administrator's own window; its login may approve, from that very process alone (`may_approve`)."""
    value, now = secrets.token_hex(32), time.time()

    def add(doc):
        live = {k: v for k, v in doc.items() if _exp(v) > now}
        live[_digest(value)] = {"exp": now + (MAX_AGE if ttl is None else float(ttl)), **({"accounts": True} if accounts and ttl is None else {})}
        if window and accounts and ttl is None and (start := store_door_worker.started(window)):
            live[_digest(value)]["window"] = [window, start]
        if ttl is not None:
            live[_digest(value)]["fixed"] = True
            return live
        return dict(sorted(live.items(), key=lambda kv: _exp(kv[1]))[-MAX_LOGINS:])
    _logins(add)
    return value


def _is_value(value):
    return isinstance(value, str) and VALUE_RE.fullmatch(value) is not None


def revoke(value):
    """Drop the record of the login `value`; other records are kept as they are. Unknown or malformed values change
    nothing."""
    if _is_value(value):
        dv = _digest(value)
        _logins(lambda doc: {k: v for k, v in doc.items() if k != dv})


def _find(doc, value):
    """(key, record) of the login `value`, expired or not, else (None, {}). Constant time per comparison."""
    dv, found = _digest(value).encode("ascii"), (None, {})
    for k, rec in doc.items():
        if hmac.compare_digest(dv, k.encode("ascii")):
            found = (k, rec)
    return found


def still_valid(value):
    """`value` is a live login (asked for each request, and again while a pane's WebSocket is open)."""
    return _is_value(value) and _exp(_find(_logins(), value)[1]) > time.time()


def may_switch(value):
    """May the login `value` change which Claude account a repository uses? A login without the mark, also an older one, may not."""
    rec = _find(_logins(), value)[1] if _is_value(value) else {}
    return _exp(rec) > time.time() and rec.get("accounts") is True and "fixed" not in rec


def may_approve(value, pid):
    """May the login `value`, sent by the process `pid` (the kernel's word), approve? Only the login that the administrator's own window made for
    itself, and only from that window's process while it lives: a copy in any other process is worth nothing, nor is a login without the mark."""
    rec = _find(_logins(), value)[1] if _is_value(value) else {}
    own = rec.get("window")
    return (_exp(rec) > time.time() and "fixed" not in rec and rec.get("accounts") is True and isinstance(own, list) and len(own) == 2
            and own[0] == pid and own[1] is not None and own[1] == store_door_worker.started(pid))


def _due(doc, value, now):
    """The key of `value`'s record when it is live, renewable and its last renewal is RENEW_EVERY old or more."""
    k, rec = _find(doc, value)
    return k if k and rec.get("fixed", False) is False and now < _exp(rec) <= now + MAX_AGE - RENEW_EVERY else None


def renew(value):
    """Sliding renewal of the login `value`: when it is due, its record's expiry -> now + MAX_AGE (under the flock,
    re-checked there). -> was it. Else nothing is written (the page polls often)."""
    if not _is_value(value) or _due(_logins(), value, time.time()) is None:
        return False                                       # the common case: a shared read, no write
    done = []

    def extend(doc):
        now = time.time()
        k = _due(doc, value, now)
        if k is not None:
            doc[k] = dict(doc[k], exp=now + MAX_AGE)
            done.append(k)
        return doc
    try:
        _logins(extend)
    except OSError:                                        # best effort: the request itself is still answered
        return False
    return bool(done)
