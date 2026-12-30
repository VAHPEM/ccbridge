# -*- coding: utf-8 -*-
"""Orchestrators talk (README "Orchestrators talk"): messages, status lines, read marks. Config `store` "on": tables (`store_messages`, and
`orch.status` in `store_kv`; docs/design/STORE.md); "off": the files under `config.orch_dir()` (`~/.ccbridge/orch/`).

Contract (the board reads it; change it only with the orchestrator's consent):
- `messages.jsonl`: append-only, one JSON object per line, appended under `fcntl.flock` on `messages.lock`, never rewritten: {"v": 1, "id":
  "m-<yyyymmddTHHMMSS>-<6 hex>", "ts": ISO 8601 with offset, "from": identity | "ccbridge", "to": [identity | "repo:<name>" | "all", ...],
  "re": id | null, "urgent": bool, "kind": "msg" | "system", "text": at most 1000 chars; additive: "subject", "needs_reply": [identity, ...],
  "from_plans": [plan id, ...] (a "msg" not from ccbridge: the sender's open plans at send time, `orch_owner.open_plans_of`; absent when that
  lookup failed), "moved" / "moved_from": a copy for a plan's new owner of that unread message id (`orch_give.move_mail`), which its old
  recipient's reader then skips}. Past `ROTATE_BYTES` it is renamed to `messages-<yyyymmdd>[-N].jsonl` (readers read every `messages*.jsonl`).
- `status.json`: {identity: {"text", "ts", "last_seen", "repo"}}, `write_json` under `status.lock`.
- `reads.json`: {identity: {"ino", "off"}}: a high-water mark (the active file's inode and the byte offset read up to), `write_json` under
  `reads.lock`. Everything addressed to the identity before the mark counts as read.
Readers ignore unknown keys, skip and count malformed lines (of those read in full: `inbox --all`, `thread`). A read starts at a byte offset
and parses only lines that may concern the reader (a byte test first)."""
import datetime
import hashlib
import json
import os
import secrets
import time

from . import config, jobs, orch_base, orch_ident, repoid
from .orch_base import OrchestratorError
from .orch_files import MSG, _ino, _read_fh, _read_from, files

TEXT_MAX = 1000
STATUS_MAX = 200
SUBJECT_MAX = 120
ROTATE_BYTES = 5 * 1024 * 1024
SEEN_EVERY = 60.0               # seconds between two `last_seen` writes of one identity
STATUS = "orch.status"          # store on: the document in `kv`


def _db():
    """Store on: the module `store_messages`; off: None."""
    from . import tasks
    if tasks.on():
        from . import store_messages
        return store_messages


def _kv():
    from . import store_kv
    return store_kv


def root():
    return config.orch_dir()


def _dir():
    d = root()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def new_id():
    return f"m-{datetime.datetime.now().strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}"


def _dumps(obj):        # a lone surrogate (a folder name not UTF-8): its JSON escape
    return json.dumps(obj, ensure_ascii=False, separators=(", ", ": ")).encode("utf-8", "backslashreplace").decode()


def check_to(to):
    """`to` (one target or a list) -> a list of valid targets; OrchestratorError (exit 2) otherwise."""
    to = [to] if isinstance(to, str) else list(to or ())
    if not to:
        raise OrchestratorError("refused: no recipient (an identity, repo:<name> or all)")
    for t in to:
        ok = t == "all" or orch_ident.valid(orch_ident.canon(t)) or (
            isinstance(t, str) and t.startswith("repo:") and 0 < len(t) - 5 <= 200 and "/" not in t)
        if not ok:
            raise OrchestratorError(f"refused: bad recipient {t!r} (an identity like app:<name> or <repo>/p<N>, repo:<name>, or all)")
    return list(dict.fromkeys(orch_ident.canon(t) for t in to))


def check_text(text, limit=TEXT_MAX, what="text"):
    if not isinstance(text, str) or not text.strip():
        raise OrchestratorError(f"refused: empty {what}")
    if len(text) > limit:
        raise OrchestratorError(f"refused: the {what} has {len(text)} chars, at most {limit}")
    return text


def _rotate(d):
    """Under messages.lock: the active file past ROTATE_BYTES -> messages-<yyyymmdd>[-N].jsonl."""
    p = d / MSG
    try:
        if p.stat().st_size < ROTATE_BYTES:
            return
    except OSError:
        return
    day = datetime.datetime.now().strftime("%Y%m%d")
    for i in range(1000):
        dest = d / (f"messages-{day}.jsonl" if i == 0 else f"messages-{day}-{i}.jsonl")
        if not dest.exists():
            os.rename(p, dest)
            return


def append(sender, to, text, *, re=None, urgent=False, kind="msg", subject=None, needs_reply=None, ve_relay=None, hold=None):
    """Store one message. -> it (dict). `subject` / `needs_reply` / `ve_relay` (only from `send` when overview_relay's guard passed): additive.
    `hold`: a list it is put on instead, for a caller that stores them later (`store`)."""
    msg = {"v": 1, "id": new_id(), "ts": now_iso(), "from": sender, "to": check_to(to),
           "re": re or None, "urgent": bool(urgent), "kind": kind, "text": check_text(text)}
    if ve_relay:
        msg["ve_relay"] = dict(ve_relay)
    if subject:
        msg["subject"] = " ".join(str(subject).split())[:SUBJECT_MAX]
    if needs_reply:
        msg["needs_reply"] = list(dict.fromkeys(needs_reply))
    if kind == "msg" and not orch_ident.is_system(sender):
        try:                            # the sender's open plans now (before the lock); a failure: no key, sent anyway
            from . import orch_owner
            msg["from_plans"] = orch_owner.open_plans_of(sender)
        except Exception:  # noqa: BLE001
            pass
    store([msg]) if hold is None else hold.append(msg)
    return msg


def store(msgs):
    """Append messages under the flock in one write (store on: one transaction): all of them or (a full disk: OSError) none."""
    if _db():
        return _db().put(msgs)
    d, data = _dir(), "".join(_dumps(m) + "\n" for m in msgs).encode("utf-8")
    with jobs.locked(d / "messages.lock"):
        _rotate(d)
        fd = os.open(d / MSG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            size = os.fstat(fd).st_size
            if os.write(fd, data) != len(data):
                os.ftruncate(fd, size)
                raise OSError("the message store took only a part")
        finally:
            os.close(fd)


def post(to, text, *, kind="system", urgent=False, re=None, subject=None, needs_reply=None, hold=None):
    """A message from ccbridge itself (other modules: heads-ups; a collision's root: `subject`, `needs_reply`, the identities that must answer in
    its thread). -> the stored message (`hold`: `append`)."""
    return append(orch_ident.notice(), to, text, re=re, urgent=urgent, kind=kind, subject=subject, needs_reply=needs_reply, hold=hold)


def send(to, text, *, re=None, urgent=False, from_ve=False, why=None):
    """`orch msg`: from the caller's identity (workers, `unknown`, a plain Overview refused). -> the message. `from_ve` (`--from-ve`): marked as
    Ve's words (`ve_relay`, from the Overview pane) only when `overview_relay`'s guard passes; else plain information, `why["why"]` tells why
    (never makes a refused send pass; Overview: refused)."""
    if re is not None and find(re) is None:
        raise OrchestratorError(f"refused: no message {re!r} to answer")
    if not from_ve:
        return append(orch_ident.require_sender(), to, text, re=re, urgent=urgent)
    from . import overview_relay
    to, text = check_to(to), check_text(text)
    orch_base.refuse_inside_worker()

    def one(vr):                        # a failed guard: plain information, never the Overview pane's own text
        if vr and orch_ident.whoami()[2] != "worker":
            return append(orch_ident.join(orch_ident.person(), overview_relay.FROM), to, text, re=re, urgent=urgent, ve_relay=vr)
        if orch_ident.is_overview(orch_ident.require()):
            raise OrchestratorError("refused: --from-ve, but not Ve's typed words (%s); the Overview pane only relays "
                                    "Ve's own words" % (overview_relay.check(text, to)[1] or "a worker runs above"))
        return append(orch_ident.require_sender(), to, text, re=re, urgent=urgent)
    m, reason = overview_relay.relay(text, to, one)
    if why is not None:
        why["why"] = reason if m.get("ve_relay") else (reason or "a worker runs above this caller")
    return m


# --- reading ----------------------------------------------------------------------------------------------------
def read_all(stats=None):
    if _db():
        return _db().read_all()
    return [m for p in files() for m in _read_from(p, 0, stats=stats)[0]]


def find(mid):
    if _db():
        return _db().find(mid)
    return next((m for m in read_all() if m["id"] == mid), None)


def thread(mid):
    """Every message of `mid`'s thread (its root and every answer below it), in store order."""
    msgs = _db().thread(mid) if _db() else read_all()
    by_id = {m["id"]: m for m in msgs}
    if mid not in by_id:
        raise LookupError(f"no message {mid!r}")
    if _db():
        return msgs
    top, seen = mid, set()
    while by_id.get(top, {}).get("re") in by_id and top not in seen:
        seen.add(top)
        top = by_id[top]["re"]
    ids = {top}
    for m in msgs:                              # answers come after what they answer (append order)
        if m.get("re") in ids:
            ids.add(m["id"])
    return [m for m in msgs if m["id"] in ids]


class Reader:
    """What concerns one identity: messages to it, to `all`, or to `repo:<name>` of one of its repos (`repos()`: called once, only when a
    candidate line names a repo), never its own."""

    def __init__(self, me, repos=None):
        self.me, self._repos, self._names = me, repos, None
        self.tags = [_dumps(me).encode("utf-8"), b'"all"', b'"repo:']

    def keep(self, raw):
        return any(t in raw for t in self.tags)

    def names(self):
        if self._names is None:
            self._names = {f"repo:{repoid.name(os.path.realpath(r))}" for r in (self._repos() if self._repos else ()) if r}
        return self._names

    def mine(self, m):
        if m.get("from") == self.me:
            return False
        to = [t for t in m["to"] if isinstance(t, str)]
        return self.me in to or "all" in to or any(t in self.names() for t in to if t.startswith("repo:"))

    def _mine(self, msgs):
        gone = {m.get("moved") for m in msgs if m.get("moved_from") == self.me}      # they went along with a plan
        return [m for m in msgs if self.mine(m) and m["id"] not in gone]

    def since(self, mark, stats=None):
        """-> (messages for me after `mark` {"ino", "off"}, the new mark). No mark (or an empty store's, ino None): every file from its start,
        rotated ones first (F2: an identity that never read keeps its unread). Store on: `store_messages.since` and its mark."""
        if _db():
            msgs, mark = _db().since(mark, self.me or None)
            return self._mine(msgs), mark
        act = root() / MSG
        try:
            fh = open(act, "rb")        # the inode of what is read, not of a path a rotation may move meanwhile
        except OSError:
            fh = None
        try:
            ino = os.fstat(fh.fileno()).st_ino if fh else None
            out, last = [], {"ino": None, "off": 0}
            if not (mark and mark.get("ino")) or mark.get("ino") != ino:   # unmarked, or the marked file rotated
                rotated = [p for p in files() if p != act]
                at = (next((i for i, p in enumerate(rotated) if _ino(p) == mark.get("ino")), None)
                      if mark and mark.get("ino") else 0)
                for i, p in enumerate(rotated[at:] if at is not None else ()):
                    pino = _ino(p)
                    if pino != ino:
                        start = int(mark.get("off") or 0) if i == 0 and mark and mark.get("ino") else 0
                        got, end = _read_from(p, start, self.keep, stats)
                        out, last = out + got, ({"ino": pino, "off": end} if pino else last)
                mark = None
            if fh is None:
                return self._mine(out), last
            got, off = _read_fh(fh, int((mark or {}).get("off") or 0), self.keep, stats)
            return self._mine(out + got), {"ino": ino, "off": off}
        finally:
            if fh:
                fh.close()


def reader(me):
    """A Reader whose repos are the identity's pane repo, or for an app the repos of its open dossiers."""
    def repos():
        live = orch_ident.live_panes()
        if me in live:
            return [live[me]]
        from . import tasks
        return [t.data.get("repo") for t in tasks.all_tasks()       # the stored status: no job reads
                if t.data.get("owner") == me and t.data.get("status") not in tasks.FINAL]
    return Reader(me, repos)


def follow(me, mark=None, rd=None, stats=None):
    """`watch`: messages for `me` after `mark` (None: after its stored read mark: the unread ones). Never marks read. -> (messages, the mark to
    pass next time). `rd`: a Reader kept by the caller (its repos looked up once)."""
    if orch_ident.is_unknown(me):
        return [], mark
    if _db():
        rd = rd or reader(me)
        return _db().follow(me, mark, lambda m: rd.since(m, stats))
    if mark is None:
        m = _marks().get(me)
        mark = m if isinstance(m, dict) else None
    return (rd or reader(me)).since(mark, stats)


def _marks():
    doc = jobs.read_json(root() / "reads.json", {})
    return doc if isinstance(doc, dict) else {}


def unread(me, stats=None):
    """-> (unread messages for `me`, the mark that would make them read). Never writes."""
    if orch_ident.is_unknown(me):
        return [], None
    return follow(me, None, stats=stats)


def _mark_locked(d, me, mark):
    doc = _marks()
    old = doc.get(me) if isinstance(doc.get(me), dict) else {}
    if old.get("ino") == mark.get("ino") and int(old.get("off") or 0) >= mark["off"]:
        return
    doc[me] = {"ino": mark["ino"], "off": mark["off"]}
    jobs.write_json(d / "reads.json", doc)


def mark_read(me, mark):
    """Move `me`'s high-water mark to `mark` (never backwards in the same file)."""
    if _db():
        return _db().mark_read(me, mark)
    d = _dir()
    with jobs.locked(d / "reads.lock"):
        _mark_locked(d, me, mark)


def _hash(me):
    return hashlib.sha256(me.encode("utf-8", "surrogateescape")).hexdigest()[:24]


def inbox(me, *, peek=False, every=False, stats=None, show=None):
    """`orch inbox`: unread messages for `me`, marked read unless `peek` (read and marked under a lock file: two inboxes of one identity never both
    show a message); `every`: all ever addressed to it. Each gets `ve_marked` (computed here, a stored value overwritten): Ve's words relayed by
    the Overview pane, still proven. `show(messages)` prints them: with the store on they are marked read after it; off, as ever, before."""
    def told(msgs):
        msgs = [dict(m, ve_marked=ve_marked(m)) for m in msgs]
        if show:
            show(msgs)
        return msgs

    def look():
        msgs, mark = unread(me, None if every else stats)
        if every:
            rd = reader(me)
            msgs = [m for m in read_all(stats) if rd.mine(m)]
        return msgs, mark
    if orch_ident.is_unknown(me):
        return told([])
    if peek:
        return told(look()[0])
    d = _dir()
    with jobs.locked(d / (f"reads-{_hash(me)}.lock" if _db() else "reads.lock")):       # held while it prints: nobody else's inbox waits for it
        msgs, mark = look()
        if _db():
            msgs = told(msgs)
            mark_read(me, mark)
            return msgs
        if mark:
            _mark_locked(d, me, mark)
    return told(msgs)


def system_marked(m):
    """ccbridge itself signed it, or a command of this person's own did for it; another person's `bo:ccbridge` is Bo's word, whatever `kind` it says."""
    who = m.get("from")
    return who == orch_ident.SYSTEM or orch_ident.is_system(who) and orch_ident.person_of(who) == orch_ident.person()


def ve_marked(m):
    """True only for Ve's words relayed by the Overview pane and still proven (`overview_relay.marked`)."""
    try:
        from . import overview_relay
        return overview_relay.marked(m)
    except Exception:  # noqa: BLE001 - any doubt: plain information
        return False


# --- status and last_seen ---------------------------------------------------------------------------------------
def statuses():
    doc = _kv().read(STATUS) if _db() else jobs.read_json(root() / "status.json", {})
    return {k: v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}


def shown_statuses():
    """`statuses` as this person may read them: of a pane or chat that works in somebody else's private repository only when it was last seen
    (a plan in a shared one may be its). Its name, its repository and what it says of itself name that repository."""
    got = statuses()
    paths = {v["repo"] for k, v in got.items() if isinstance(v.get("repo"), str)} if _db() else ()
    if paths:
        from . import store_people, store_repos
        shut = store_repos.closed_to(sorted(paths), store_people.viewer())
        got = {k: {"last_seen": v.get("last_seen"), "closed": True} if v.get("repo") in shut else v for k, v in got.items()}
    return got


def _update_status(me, **fields):
    if _db():
        return _kv().change(STATUS, lambda doc: dict(doc or {}, **{me: dict((doc or {}).get(me) or {}, **fields)}))[me]
    d = _dir()
    with jobs.locked(d / "status.lock"):
        doc = statuses()
        doc[me] = cur = dict(doc.get(me) or {}, **fields)
        jobs.write_json(d / "status.json", doc)
    return cur


def set_status(text=None, clear=False, repo=None):
    """`orch status "<text>"` / `--clear` / `--repo <path>` (an app chat declares its repo: `plan adopt`, orphan lines; a pane's repo is its
    pane's). -> the caller's record."""
    me = orch_ident.require()
    _ident, own, _src = orch_ident.whoami()
    if repo is not None:
        repo = os.path.realpath(os.path.expanduser(repo))
        if not os.path.isdir(repo):
            raise OrchestratorError(f"refused: --repo {repo} is no directory")
        if own and not repoid.same(own, repo):
            raise OrchestratorError(f"refused: a pane's repo is its pane's ({own})")
    if not clear and (text or repo is None):
        check_text(text, STATUS_MAX, "status")
    fields = {"text": None if clear else " ".join(text.split())} if (clear or text) else {}
    keep = own or repo or (statuses().get(me) or {}).get("repo")     # a declared repo stays until replaced
    return _update_status(me, **fields, ts=now_iso(), last_seen=time.time(), repo=keep)


def touch(me=None):
    """Stamp `last_seen` of `me` (default: `orch_ident.cheap()`), at most once per SEEN_EVERY. Never raises."""
    try:
        me = me or orch_ident.cheap()
        if orch_ident.is_unknown(me):
            return False
        cur = statuses().get(me) or {}
        if time.time() - float(cur.get("last_seen") or 0) < SEEN_EVERY:
            return False
        if not orch_ident.cached():   # a claimed name: the stamp is due, so pay whoami's worker check (one `ps`)
            res = orch_ident.whoami()[0]
            if res != me:
                return False
        repo = orch_ident.whoami()[1]
        _update_status(me, last_seen=time.time(), **({"repo": repo} if repo else {}))
        return True
    except Exception:  # noqa: BLE001 - a status stamp never fails the command it rides on
        return False


def line_of(m, n=160):
    """`msg <from> -> you: <first n chars>` (urgent marked); `Ve via Overview: ...` for a proven relay (`ve_marked`)."""
    text = " ".join(m.get("text", "").split())
    text = text if len(text) <= n else text[:n - 3] + "..."
    if ve_marked(m):
        return f"Ve via Overview: {'URGENT ' if m.get('urgent') else ''}{text} (ccbridge orch inbox)"
    return f"msg {m.get('from')} -> you{' URGENT' if m.get('urgent') else ''}: {text} (ccbridge orch inbox)"
