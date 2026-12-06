# -*- coding: utf-8 -*-
"""GET /api/runs-delta.json: runs.json for a page that already holds a version of it (`webapi.route`).

?since=<version>   the version the page holds; its request also carries `If-None-Match: "<version>"`
  304              it is still the current one
  200, a delta     {"version", "since", "runs": [every new or changed run, whole], "parts": {every new or changed top-level
                   part but "runs", whole}, "gone": [top-level parts that are no longer there], "order": [every run id, in
                   the document's order]}; "order" only when runs came, went or moved
  200, everything  {"version", "doc": runs.json}: no `since`, one this server no longer knows (another process, or more
                   than `KEPT` versions ago and given to no page in the last `HOLD` s), a delta that would not be smaller,
                   or runs without distinct string ids

A version is runs.json's content hash (`webcache.Encoded.tag`). Kept per version: hashes and run ids only, never texts;
texts and made answers only for the last `LIVE` versions answered (a request may still serve the body the writer had
before its last build, and must not throw away what that build readied). With the runs writer warm (`webwriter`), its
thread calls `prepare` after each build: the answers to the versions pages were given in the last `PREP` s are made
there, not in a request. A version a page was given stays a delta base for `HOLD` s, however many builds came since.
Standard library only."""
import hashlib
import json
import threading
import time
from collections import OrderedDict

from . import webcache

KEPT = 8                              # versions a delta can start from: a page is one or two behind
MADE = KEPT + 1                       # answers of the current version kept for other pages that ask the same
LIVE = 2                              # versions with texts: a request may still hold the body before the writer's last
HOLD = 120.0                          # s: a version given to a page stays a delta base this long, whatever builds came
HELD_MAX = 512                        # versions given in the last `HOLD` s kept at most (hashes only)
PREP = 8.0                            # s: `prepare` makes deltas only from versions given this recently (~3 polls)
_lock = threading.Lock()
_known = {}                           # runs root -> Versions


def _text(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _hash(text):
    return hashlib.blake2b(text, digest_size=16).digest()


def _read(raw):
    """runs.json's bytes -> ({part: its JSON}, {run id: its JSON}) in the document's order, or None when runs cannot be
    told apart."""
    doc = json.loads(raw)
    rows = doc.pop("runs", None)
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str) for r in rows):
        return None
    runs = {r["id"]: _text(r) for r in rows}
    if len(runs) != len(rows):
        return None
    return {k: _text(v) for k, v in doc.items()}, runs


def _delta(old, texts, since, version):
    """The delta from the hashes `old` (parts, runs) to the current `texts`."""
    old_parts, old_runs = old
    parts, runs = texts
    out = [b'{"version": ', _text(version), b', "since": ', _text(since), b', "runs": [',
           b", ".join(t for i, t in runs.items() if old_runs.get(i) != _hash(t)), b'], "parts": {',
           b", ".join(_text(k) + b": " + t for k, t in parts.items() if old_parts.get(k) != _hash(t)),
           b'}, "gone": ', _text([k for k in old_parts if k not in parts])]
    if list(old_runs) != list(runs):
        out += [b', "order": ', _text(list(runs))]
    out.append(b"}")
    return b"".join(out)


class Versions:
    def __init__(self):
        self._lock = threading.Lock()
        self._kept = OrderedDict()        # version -> (part hashes, run hashes in order), or None
        self._version, self._texts, self._made = None, None, OrderedDict()   # those of the version answered last
        self._live = OrderedDict()        # version -> (texts, answers made): the last `LIVE` versions
        self._held = OrderedDict()        # version given to pages -> when last (monotonic), newest last: what they
                                          # will send as `since`; never evicted from `_kept` while held

    def _prune(self, now):
        while self._held:
            v, at = next(iter(self._held.items()))
            if now - at < HOLD and len(self._held) <= HELD_MAX:
                break
            self._held.popitem(last=False)
        if len(self._kept) > KEPT:            # the oldest versions no page holds go first
            for v in [v for v in self._kept if v not in self._held][:len(self._kept) - KEPT]:
                del self._kept[v]

    def prepare(self, full):
        """The answers pages will ask of `full` next (from each version given to a page in the last `PREP` s), made now,
        gzip form included; the whole document (no or an unknown `since`: a page's first load) without its gzip form,
        made only when asked. Nothing new when `full` is the version already prepared."""
        now = time.monotonic()
        with self._lock:
            held = [v for v, at in self._held.items() if now - at < PREP and v in self._kept]
        self.answer(full, None, given=False)
        for since in held:
            body = self.answer(full, since, given=False)
            if body.worth_gzip():
                body.gz()

    def answer(self, full, since, given=True):
        """`full`: runs.json now (webcache.Encoded) -> the answer, whose ETag is the version (`webapi._send` makes the
        304). `given`: a page gets it (it will hold this version)."""
        version = full.tag
        with self._lock:
            now = time.monotonic()
            if given:
                self._held[version] = now
                self._held.move_to_end(version)
            live = self._live.get(version)
            if live is None:                  # a new version (or one older than the last two: made again)
                texts = _read(full.raw)
                hashes = None if texts is None else tuple({k: _hash(t) for k, t in x.items()} for x in texts)
                live = self._live[version] = (texts, OrderedDict())
                while len(self._live) > LIVE:
                    self._live.popitem(last=False)
                self._kept[version] = hashes
                self._kept.move_to_end(version)
            self._prune(now)
            self._version, (self._texts, self._made) = version, live
            old = self._kept.get(since) if self._texts is not None else None
            key = since if old is not None else None
            body = self._made.get(key)
            if body is None:
                text = _delta(old, self._texts, since, version) if old is not None else None
                if text is None or len(text) >= len(full.raw):
                    text = b"".join([b'{"version": ', _text(version), b', "doc": ', full.raw, b"}"])
                body = self._made[key] = webcache.Encoded(text, version)
                while len(self._made) > MADE:
                    self._made.popitem(last=False)
            return body


def versions(root):
    with _lock:
        return _known.setdefault(str(root), Versions())


def body(root, full, since):
    return versions(root).answer(full, since)


def prepare(root, full):
    versions(root).prepare(full)
