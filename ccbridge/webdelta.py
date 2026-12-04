# -*- coding: utf-8 -*-
"""GET /api/runs-delta.json: runs.json for a page that already holds a version of it (`webapi.route`).

?since=<version>   the version the page holds; its request also carries `If-None-Match: "<version>"`
  304              it is still the current one
  200, a delta     {"version", "since", "runs": [every new or changed run, whole], "parts": {every new or changed top-level
                   part but "runs", whole}, "gone": [top-level parts that are no longer there], "order": [every run id, in
                   the document's order]}; "order" only when runs came, went or moved
  200, everything  {"version", "doc": runs.json}: no `since`, one this server no longer knows (another process, or more
                   than `KEPT` versions ago), a delta that would not be smaller, or runs without distinct string ids

A version is runs.json's content hash (`webcache.Encoded.tag`). Kept per version: hashes and run ids only, never texts;
the texts are those of the one version answered last. Work is done only while a request is served. Standard library only."""
import hashlib
import json
import threading
from collections import OrderedDict

from . import webcache

KEPT = 8                              # versions a delta can start from: a page is one or two behind
MADE = 4                              # answers of the current version kept for other pages that ask the same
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
        self._version, self._texts, self._made = None, None, OrderedDict()

    def answer(self, full, since):
        """`full`: runs.json now (webcache.Encoded) -> the answer, whose ETag is the version (`webapi._send` makes the
        304)."""
        version = full.tag
        with self._lock:
            if version != self._version:
                texts = _read(full.raw)
                hashes = None if texts is None else tuple({k: _hash(t) for k, t in x.items()} for x in texts)
                self._version, self._texts = version, texts
                self._made.clear()
                self._kept[version] = hashes
                self._kept.move_to_end(version)
                while len(self._kept) > KEPT:
                    self._kept.popitem(last=False)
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


def body(root, full, since):
    with _lock:
        versions = _known.setdefault(str(root), Versions())
    return versions.answer(full, since)
