# -*- coding: utf-8 -*-
"""What the run board keeps between two builds of runs.json (`webruns`, `webusage`): a build asks the file system which
inputs changed (`stat` calls only) and derives again just the parts that read one of them.

`Parts`    name -> a derived value, kept while everything it was made from is the same. What a part is made from is given
           as objects: a parsed file (`webread.read_json` returns the same object while (mtime_ns, size, inode) hold) or
           a value made `same` by the caller. Time, process liveness and other runs never go into a part: the build
           adds them. Parts a build did not ask for (deleted runs) are dropped at its end.
`listing`  a directory's `.jsonl` names, listed again when its mtime changed. An mtime says only that entries came or
           went, not that a file inside was rewritten: every file is still checked by its own `stat`.
`Flight`   one build at a time for any number of requests: a request takes the result of a build that began after it
           arrived, never an older one, so a change on disk shows at the next request, as without it.
`Encoded`  an HTTP body with its ETag and, once asked for, its gzip form.
Standard library only."""
import gzip
import hashlib
import json
import os
import threading
import time

LIST_SETTLED = 2.0            # seconds: a directory changed this recently is listed again (two changes may share a tick)
GZIP_MIN, GZIP_MAX = 1024, 4 * 1024 * 1024     # bytes: below nothing is won; above, loopback is faster than the CPU
GZIP_LEVEL = 3                # runs.json (476 KB): 71 KB in 1.8 ms; level 6: 61 KB in 3.6 ms

_lists, _guard = {}, threading.Lock()          # dir -> (mtime_ns, inode, names, listed at)


class Parts:
    def __init__(self):
        self._kept, self._used = {}, {}

    def get(self, name, made_from, make):
        """`make()`, or its last value while each of `made_from` is the same object (or an equal str / int / None)."""
        hit = self._kept.get(name)
        if hit is None or len(hit[0]) != len(made_from) or not all(
                a is b or (type(a) is type(b) and type(a) in (str, int, bool) and a == b)
                for a, b in zip(hit[0], made_from)):
            hit = (made_from, make())
        self._used[name] = hit
        return hit[1]

    def end(self):
        """The build is over -> the names it did not use any more, forgotten."""
        gone = [k for k in self._kept if k not in self._used]
        self._kept, self._used = self._used, {}
        return gone


def same(store, key, value):
    """`value`, or the equal one kept under `key` in `store`: so a value made anew by each build can be compared by
    identity (compared by repr: 1, 1.0 and True are not one value in JSON)."""
    old = store.get(key)
    if old is not None and old[0] == (text := repr(value)):
        return old[1]
    store[key] = (repr(value) if old is None else text, value)
    return value


def listing(path):
    """Sorted names of the `*.jsonl` entries of a directory; () when it is missing or unreadable. Same object while the
    directory did not change."""
    try:
        st = os.stat(path)
        hit = _lists.get(path)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_ino and hit[3] - st.st_mtime > LIST_SETTLED:
            return hit[2]
        at = time.time()
        names = tuple(sorted(n for n in os.listdir(path) if n.endswith(".jsonl")))
    except OSError:
        with _guard:
            _lists.pop(path, None)
        return ()
    if hit and hit[2] == names:
        names = hit[2]
    with _guard:
        _lists[path] = (st.st_mtime_ns, st.st_ino, names, at)
    return names


def forget_list(path):
    with _guard:
        _lists.pop(path, None)


class Flight:
    def __init__(self):
        self._count, self._build = threading.Lock(), threading.Lock()
        self._begun = self._ended = 0
        self._value = None

    def get(self, build):
        with self._count:
            mine = self._begun + 1                   # the first build that begins after this request came
        with self._build:
            if self._ended >= mine:
                return self._value
            with self._count:
                self._begun += 1
                n = self._begun
            value = build()                          # raises: nothing kept, the next request builds
            self._value, self._ended = value, n
            return value


class Encoded:
    """Response bytes; the ETag and the gzip form are made once, when first asked for. Both forms have a strong ETag of
    their own: the same document, other bytes."""
    __slots__ = ("raw", "_tag", "_gz", "_doc")

    def __init__(self, raw, tag=None, doc=None):
        self.raw, self._tag, self._gz, self._doc = raw, tag, None, doc   # `tag`: the version this body leads to, not its own hash (`webdelta`)

    def document(self):
        """What the bytes say, read only: the document they were made from (`doc`), so that its readers in this process need not parse it."""
        return json.loads(self.raw) if self._doc is None else self._doc

    @property
    def tag(self):
        if self._tag is None:
            self._tag = hashlib.sha256(self.raw).hexdigest()[:32]
        return self._tag

    def etag(self, gz=False):
        return f'"{self.tag}-gz"' if gz else f'"{self.tag}"'

    def gz(self):
        if self._gz is None:                         # two threads at once: the same bytes twice, harmless
            self._gz = gzip.compress(self.raw, GZIP_LEVEL, mtime=0)
        return self._gz

    def worth_gzip(self):
        return GZIP_MIN <= len(self.raw) <= GZIP_MAX


def accepts_gzip(header):
    """Does an `Accept-Encoding` value allow gzip (RFC 9110 12.5.3: q=0 refuses; `gzip` goes before `*`)?"""
    got = {}
    for item in (header or "").split(","):
        name, *params = [x.strip().lower() for x in item.split(";")]
        q = 1.0
        for p in params:
            if p.startswith("q="):
                try:
                    q = float(p[2:])
                except ValueError:
                    q = 0.0
        if name:
            got[name] = q
    return got.get("gzip", got.get("x-gzip", got.get("*", 0.0))) > 0
