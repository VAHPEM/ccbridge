# -*- coding: utf-8 -*-
"""GET /api/runs-delta.json: runs.json for a page that already holds a version of it (`webapi.route`).

?since=<version>   the version the page holds; its request also carries `If-None-Match: "<version>"`
  304              it is still the current one
  200, a delta     {"version", "since", "runs": [every new or changed run, whole], "parts": {every new or changed top-level
                   part but "runs", whole}, "gone": [top-level parts that are no longer there], "order": [every run id, in
                   the document's order]}; "order" only when runs came, went or moved
  200, everything  {"version", "doc": runs.json}: no `since`, one this server no longer knows (another process, or more
                   than `KEPT` versions ago and held by no page: see below), a delta that would not be smaller,
                   or runs without distinct string ids

A version is runs.json's content hash (`webcache.Encoded.tag`). Kept per version: hashes and run ids only, never texts;
texts and made answers only for the last `LIVE` versions answered (a request may still serve the body the writer had
before its last build, and must not throw away what that build readied). With the runs writer warm (`webwriter`), its
thread calls `prepare` after each build: the answers to the versions pages hold (asked from or given in the last `PREP`
s) are made there, not in a request. A version a page holds stays a delta base for `HOLD` s, however many builds came
since; a page asking from `since` and given another version no longer holds `since` (a tab only asks from the last
version it got), so held versions count pages, not polls: about one per tab (G-6 A2 review F1 / F2).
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
HOLD = 120.0                          # s: a version a page holds stays a delta base this long, whatever builds came
HELD_MAX = 64                         # versions pages hold kept at most (hashes only: ~0.1 MB each on 551 runs)
PREP = 8.0                            # s: `prepare` makes deltas only from held versions asked this recently (a hidden
                                      # or failing tab's: not)
_lock = threading.Lock()
_known = {}                           # (runs root, person) -> Versions


def _text(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _hash(text):
    return hashlib.blake2b(text, digest_size=16).digest()


def _read(body):
    """runs.json, encoded -> ({part: its JSON}, {run id: its JSON}) in the document's order, or None when runs cannot be
    told apart."""
    doc = dict(body.document())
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
        self._held = OrderedDict()        # version a page holds -> [when last given or asked from (monotonic), pages
                                          # holding it], newest last: what they will send as `since`; never evicted
                                          # from `_kept` while held

    def _prune(self, now, current):
        while self._held:
            v, (at, n) = next(iter(self._held.items()))
            if now - at < HOLD and len(self._held) <= HELD_MAX:
                break
            self._held.popitem(last=False)
        if len(self._kept) > KEPT:            # the oldest versions no page holds go first; never the one answered now
            for v in [v for v in self._kept if v not in self._held and v != current][:len(self._kept) - KEPT]:
                del self._kept[v]

    def _give(self, now, version, since):
        """A page asking from `since` gets `version`: it holds `version` now, and no longer `since` (a tab only ever
        asks from the last version it was given), so `since` is held only by the other pages given it (G-6 A2 F1/F2)."""
        n = self._held.pop(version, (now, 0))[1]
        self._held[version] = [now, max(1, n + (since != version))]     # asked from it again: a tab holds it
        if since != version and since in self._held:
            self._held[since][1] -= 1
            if self._held[since][1] <= 0:
                del self._held[since]

    def prepare(self, full):
        """The answers pages will ask of `full` next (from each version a page holds, asked in the last `PREP` s), made now,
        gzip form included; the whole document (no or an unknown `since`: a page's first load) without its gzip form,
        made only when asked. Nothing new when `full` is the version already prepared."""
        now = time.monotonic()
        with self._lock:
            held = [v for v, (at, n) in self._held.items() if now - at < PREP and v in self._kept]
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
                self._give(now, version, since)
            live = self._live.get(version)
            if live is None:                  # a new version (or one older than the last two: made again)
                texts = _read(full)
                hashes = None if texts is None else tuple({k: _hash(t) for k, t in x.items()} for x in texts)
                live = self._live[version] = (texts, OrderedDict(), hashes)
                while len(self._live) > LIVE:
                    self._live.popitem(last=False)
            # kept again even when live: with the writer, `prepare` answered it first (not given), and a prune since
            # (held versions filling `KEPT`) may have dropped it; a page given it must find it as `since` (G-6 A2)
            self._kept[version] = live[2]
            self._kept.move_to_end(version)
            old = self._kept.get(since) if live[0] is not None else None   # before the prune: `_give` just let it go
            self._prune(now, version)
            self._version, self._texts, self._made = version, live[0], live[1]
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


def versions(root, person):
    with _lock:
        return _known.setdefault((str(root), person), Versions())


def body(root, person, full, since):
    return versions(root, person).answer(full, since)


def prepare(root, person, full):
    versions(root, person).prepare(full)
