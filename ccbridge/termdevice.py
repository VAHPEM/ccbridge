# -*- coding: utf-8 -*-
"""Remote devices (G-16): a phone reaching the board over Tailscale Serve (`webremote`) must be approved on the Mac.

A remote login with the right secret creates a device: a random id (64 hex) the phone keeps in its own cookie
`ccb_dev_<port>` (HttpOnly; Secure; SameSite=Strict; Path=/); the store keeps only sha256(id) -> {code, state,
first_seen, ua, ts_user, approved_at}. `code` is 6 characters (no 0/O/1/I) that Ve reads on the phone's waiting page
and in the Mac's notification, then `ccbridge device approve CODE`. state: `pending` | `approved`; `revoke` drops the
record and every login minted for it (`termauth.revoke_device`): its open terminals close at their next check.
Store: `~/.ccbridge/term/devices.json` (termauth's 0700 dir), 0600, atomic, read-modify-write under the flock
`devices.lock`. At most MAX_PENDING pending devices (oldest dropped). Ids compared with `hmac.compare_digest`.
Standard library only."""
import fcntl
import hashlib
import hmac
import json
import re
import secrets
import time

from . import termauth

ID_RE = re.compile(r"[0-9a-f]{64}")
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_RE = re.compile(r"[A-Z2-9]{6}")
MAX_PENDING = 10
UA_MAX = 80


def digest(dev_id):
    return hashlib.sha256(b"ccbridge device\0" + dev_id.encode("ascii")).hexdigest()


def _store(change=None):
    """Read (and with `change`, rewrite under the flock) {digest: record}."""
    d = termauth.term_dir()
    with open(d / "devices.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX if change else fcntl.LOCK_SH)
        try:
            with open(d / "devices.json", encoding="utf-8") as f:
                doc = json.load(f)
            doc = {k: v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}
        except (OSError, ValueError, UnicodeDecodeError):
            doc = {}
        if change:
            doc = change(doc)
            termauth._write_new(d / "devices.json", json.dumps(doc, sort_keys=True), replace=True)
    return doc


def ua_summary(ua):
    """A short, printable summary of a User-Agent (the device list shows it; never trusted)."""
    ua = "".join(c for c in str(ua or "") if 32 <= ord(c) < 127)
    m = re.search(r"\((iPhone|iPad|Macintosh|Android[^;)]*|Windows[^;)]*|Linux[^;)]*)", ua)
    browser = next((b for b in ("CriOS", "FxiOS", "Firefox", "Chrome", "Safari") if b in ua), "")
    out = " ".join(x for x in ((m.group(1) if m else ""), browser) if x) or ua
    return out[:UA_MAX]


def _code(doc):
    used = {r.get("code") for r in doc.values()}
    while True:
        c = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        if c not in used:
            return c


def find(dev_id):
    """(digest, record) of the device whose id is `dev_id`, else (None, None). Constant time per comparison."""
    if not isinstance(dev_id, str) or not ID_RE.fullmatch(dev_id):
        return None, None
    want, hit = digest(dev_id).encode("ascii"), (None, None)
    for k, rec in _store().items():
        if isinstance(k, str) and k.isascii() and hmac.compare_digest(want, k.encode("ascii")):
            hit = (k, rec)
    return hit


def register(ua="", ts_user=""):
    """A new pending device -> (its id for the cookie, its pairing code)."""
    dev_id, now, out = secrets.token_hex(32), time.time(), {}

    def add(doc):
        pend = sorted((r.get("first_seen", 0), k) for k, r in doc.items() if r.get("state") != "approved")
        for _, k in pend[:max(0, len(pend) - MAX_PENDING + 1)]:
            doc.pop(k, None)
        out["code"] = _code(doc)
        doc[digest(dev_id)] = {"code": out["code"], "state": "pending", "first_seen": now, "ua": ua_summary(ua),
                               "ts_user": "".join(c for c in str(ts_user or "") if 32 <= ord(c) < 127)[:UA_MAX]}
        return doc
    _store(add)
    return dev_id, out["code"]


def devices():
    """[record + digest] sorted by first_seen."""
    return sorted((dict(r, digest=k) for k, r in _store().items()), key=lambda r: r.get("first_seen", 0))


def approve(code):
    """Approve the pending device with `code` -> True; False when no device has that code."""
    code, hit = str(code or "").strip().upper(), []

    def ch(doc):
        for k, r in doc.items():
            if r.get("code") == code:
                doc[k] = dict(r, state="approved", approved_at=time.time())
                hit.append(k)
        return doc
    if CODE_RE.fullmatch(code):
        _store(ch)
    return bool(hit)


def revoke(code=None, everything=False):
    """Drop the device with `code` (or every device) and every login minted for it -> the number dropped."""
    code, gone = str(code or "").strip().upper(), []

    def ch(doc):
        gone.extend(k for k, r in doc.items() if everything or r.get("code") == code)
        return {k: r for k, r in doc.items() if k not in gone}
    if everything or CODE_RE.fullmatch(code):
        _store(ch)
    for k in gone:
        termauth.revoke_device(k)
    return len(gone)
