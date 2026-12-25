# -*- coding: utf-8 -*-
"""`ccbridge watch`'s memory of what it printed: in the process (`Memory`, today's rule) or per caller on disk (`File`).

A pane (1-6, the shared Eureka, the Overview pane: `orch_ident.whoami` source "pane"; an owner's Eureka, which has no
address there: `owner_eureka`; by ancestry, never env) gets a `File` cursor:
`~/.ccbridge/watch/<sha of identity>.json` {"v": 1, "conv", "keys": {key: {"at", "c", "gone"}}}, so a
`watch --once` started again after each wake prints only new events. Every change goes through `claim` under the
flock `<same>.lock` (read, decide, write atomically, then print): two watches of one caller never print a key twice
and lose no update. `KEEP_MAX` newest keys are kept. A file that cannot be locked, read or written (full disk) never
costs an event: that round is answered from memory, and a later watch may say a line again.

Keys (`cli_watch`): `s` + board item id + signal (class "sig"; the signal names its occurrence: question id, candidate
/ problem id, job id of a state, merge result seq); `m` + message id and `r` + thread + reminders ("msg"); `d` + task
+ final status (task done lines, "hist"). A candidate's key also names its proposal (`item_key`: pending_ts), so one
proposed again after a rejection prints even if no watch ran in between. A "sig" key whose signal is gone from the board for `GONE_S` seconds is
dropped: the same signal coming back (a candidate proposed again, a REQ without a pane again) is new and prints.

Conversation (`conversation`): the pane's session id its own SessionStart hook kept (`termhook`, activity.json
"sid": a `/clear` is a new one), else `term/sessions.json` (key: started.json's repo and pane of the pane dir above
us), else its host. A cursor written in another conversation drops its "sig" and "msg"
keys first: after a restart into a new conversation everything that still needs the orchestrator prints again
(unread messages too); done lines (`hist`) and merge results already printed do not. `--resume` keeps the id, so a
pane's watch stays silent about old lines after it; an owner's Eureka's conversation names its host too: each restart
prints its standing lines once more, as one printed just before may never have been read (the role gate refuses it
`tick`)."""
import hashlib
import time

from . import config, jobs

KEEP_MAX = 2000
GONE_S = 30.0               # a "sig" key absent from the board this long is dropped (one failed read does not)
RESET = ("sig", "msg")      # the classes a new conversation prints again
HIST_SIGS = ("merge:",)     # board signals that are history: an old merge result does not repeat after a restart


def cls_of_sig(sig):
    return "hist" if str(sig).startswith(HIST_SIGS) else "sig"


class Memory:
    """Today's rule: a key prints once per process; nothing is dropped."""
    def __init__(self):
        self.keys = set()

    def claim(self, entries, present=None, now=None):
        """`entries`: [(key, class, line, None or a callable giving it)] -> the lines to print (keys new to this
        cursor, each once), keys recorded."""
        out = []
        for key, _c, line in entries:
            if key not in self.keys:
                self.keys.add(key)
                line = line() if callable(line) else line
                if line:
                    out.append(line)
        return out


class File(Memory):
    def __init__(self, ident, conv, home=None):
        super().__init__()
        d = (home or config.home()) / "watch"
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = hashlib.sha256(ident.encode("utf-8", "surrogateescape")).hexdigest()[:24]
        self.path, self.lock, self.conv = d / f"{name}.json", d / f"{name}.lock", conv
        self.unsaved = set()                # printed by this process while the file could not be written

    def _load(self):
        doc = jobs.read_json(self.path, None)
        keys = doc.get("keys") if isinstance(doc, dict) and doc.get("v") == 1 else None
        keys = {k: v for k, v in (keys or {}).items() if isinstance(k, str) and isinstance(v, dict)}
        self.stale = not isinstance(doc, dict) or doc.get("conv") != self.conv
        if self.stale:                      # no cursor yet, or another conversation's: its events print again
            keys = {k: v for k, v in keys.items() if v.get("c") not in RESET}
        return keys

    def claim(self, entries, present=None, now=None):
        """As `Memory.claim`, on the file under its flock. `present`: the (item id, signal) keys on the board this
        round (None: unknown, nothing is dropped). The lines are built after the flock (an innermost lock). Any failure
        of the file: `Memory.claim` over the keys known so far, so the events still print."""
        now = time.time() if now is None else now
        entries = list(entries)
        try:
            new = self._claim(entries, present, now)
        except Exception:  # noqa: BLE001 - no cursor beats no event
            self.unsaved.update(key for key, _c, _line in entries if key not in self.keys)
            return super().claim(entries)
        return [x for x in (line() if callable(line) else line for line in new) if x]

    def _claim(self, entries, present, now):
        """The lines (not built yet) of the keys new to the file and to this process; the file updated."""
        new = []
        with jobs.locked(self.lock):
            keys = self._load()
            self.keys = set(keys) | self.unsaved        # what `Memory.claim` goes by if the write fails
            before = {k: dict(v) for k, v in keys.items()}
            for key, c, line in entries:
                if key in keys:
                    continue
                keys[key] = {"at": now, "c": c, "gone": None}
                if key not in self.unsaved:
                    new.append(line)
            if present is not None:
                for key, v in list(keys.items()):
                    if not key.startswith("s\t"):
                        continue
                    if key in present:
                        v["gone"] = None
                    elif v.get("gone") is None:
                        v["gone"] = now
                    elif now - _num(v["gone"]) >= GONE_S:
                        del keys[key]
            if len(keys) > KEEP_MAX:
                keys = dict(sorted(keys.items(), key=lambda kv: _num(kv[1].get("at")))[-KEEP_MAX:])
            if keys != before or self.stale:
                jobs.write_json(self.path, {"v": 1, "conv": self.conv, "keys": keys})
        self.keys, self.unsaved = set(keys), set()
        return new


def forget(ident, ids):
    """A plan was handed to `ident`: what an earlier watch of that caller printed about the board items `ids` is new to
    it again."""
    f = File(ident, None)
    with jobs.locked(f.lock):
        doc = jobs.read_json(f.path, None)
        if isinstance(doc, dict) and isinstance(doc.get("keys"), dict):
            keys = {k: v for k, v in doc["keys"].items() if k[:2] not in ("s\t", "d\t") or k.split("\t")[1] not in ids}
            if keys != doc["keys"]:
                jobs.write_json(f.path, dict(doc, keys=keys))


def _num(v):
    """A stored time as a float; a damaged one counts as 0 (oldest, long gone)."""
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def sig_key(item_id, sig):
    return f"s\t{item_id}\t{sig}"


def item_key(item, sig):
    """The key of one board signal. A candidate (`v:<id>`) also names its proposal (`pending_ts` of the item's
    `pending`): the same problem rejected and proposed again is a new event even when no watch saw it gone."""
    if str(sig).startswith("v:"):
        at = next((p.get("pending_ts") for p in item.get("pending") or () if f"v:{p.get('id')}" == sig), None)
        if isinstance(at, (int, float)):
            return sig_key(item["id"], f"{sig}@{int(at)}")
    return sig_key(item["id"], sig)


def owner_eureka(d, tag):
    """The cursor identity of the per-owner Eureka pane whose dir is `d` (its host's kill tag: `tag`), or None: another
    pane, a dir whose name is not the hash of the repo and owner it records (`eureka_role`), or a worker above us. No
    address: `whoami` stays `unknown`. It holds the real repo path, which no address does: never shared with one."""
    from . import eureka_ids, eureka_role, orch_ident
    role, repo, owner = eureka_role._pane_role_owner(d)
    if role != "eureka" or not repo or owner is None or orch_ident.worker_above(tag):
        return None
    return f"{repo}#{eureka_ids.of_owner(owner)}"


def _above():
    """-> (identity, pane dir, host's tag, host's start, an owner's Eureka?, session id or None) of the pane above this
    process, or None. By ancestry only."""
    from . import orch_base, orch_ident, termctx
    me, _repo, src = orch_ident.whoami()
    if src == "pane" and not orch_ident.valid(me):
        return None
    tag = orch_base.pane_host_ancestor()
    hits = [(d, start) for d, t, start in orch_base._known_pane_hosts().values() if tag and t == tag]
    if len(hits) != 1:
        return None
    d, start = hits[0]
    owned = src != "pane"
    if owned:
        me = owner_eureka(d, tag)
        if me is None:
            return None
    rec = jobs.read_json(d / "started.json", {})
    rec = rec if isinstance(rec, dict) else {}
    act = jobs.read_json(d / "activity.json", {})       # the pane's own SessionStart hook: /clear gives a new sid
    sid = act.get("sid") if isinstance(act, dict) and isinstance(act.get("sid"), str) else None
    if not sid and isinstance(rec.get("repo"), str) and rec.get("pane") is not None:
        sid = termctx._sessions().get(f"{rec['repo']}#{rec['pane']}")
    return me, d, tag, start, owned, sid


def session():
    """-> (identity, the pane's Claude session: its id, else its host; the pane dir), or None (no pane above us)."""
    hit = _above()
    if not hit:
        return None
    me, d, tag, start, _owned, sid = hit
    return me, (f"s:{sid}" if sid else f"h:{tag}:{start}"), d


def conversation():
    """-> (identity, conversation) of the pane above this process, or None (no pane: no cursor)."""
    hit = _above()
    if not hit:
        return None
    me, _d, tag, start, owned, sid = hit
    if sid and owned:                       # the host too: a restart with --resume prints the standing lines again
        return me, f"s:{sid}:{tag}"
    return me, (f"s:{sid}" if sid else f"h:{tag}:{start}")


def printed_at(ident):
    """When a watch of the pane `ident` last printed something new (its cursor file was written), 0: never."""
    name = hashlib.sha256(ident.encode("utf-8", "surrogateescape")).hexdigest()[:24]
    try:
        return (config.home() / "watch" / f"{name}.json").stat().st_mtime
    except OSError:
        return 0


def for_caller():
    """The cursor of this caller: `File` for a pane, else `Memory` (app chats, unknown: today's behaviour)."""
    try:
        hit = conversation()
        return File(*hit) if hit else Memory()
    except Exception:  # noqa: BLE001 - no cursor beats no watch
        return Memory()
