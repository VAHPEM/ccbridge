# -*- coding: utf-8 -*-
"""The "Claude" log stream: `ccbridge log` appends one JSON line `{"at", "repo", "level", "source", "msg", "by",
"kind"}` (`kind`: one of KINDS; lines written before it have none) to `<CCBRIDGE_HOME>/logs/<repo key>/<YYYY-MM-DD>.jsonl`
(files 0600, dirs 0700). Every write holds one flock
(`logs/.lock`): the per-writer rate state (`logs/.rate.json`), the day file's size check and the append (one
`os.write` of the whole line, O_APPEND, never through a symlink) happen under it, so two writers never interleave.

`by` is decided here, never by the caller: the job (task id / job id) whose kill tag an ANCESTOR process carries
(`proctree.ps_table`, top-down: a forged tag on a descendant does not win over the real job above it), else the
Terminal pane whose live PTY host is an ancestor (pid + start time, `orch_base._known_pane_hosts`) with no other kill tag on the way (a ledger helper or a verify
under a pane runs worker code: never "pane N"), else "worker"
(a kill tag or beacon marker that names no job), else "shell". Workers may run this command (the one exception to
`refuse_inside_worker`): it writes only under `logs/`, and nothing in ccbridge reads these lines as instructions
(the board shows them as text). Limits: `MAX_MSG` bytes per message, `MAX_ENC` once JSON-escaped (cut and marked),
`log_max_per_min` lines per writer per minute, a day file stops at `log_max_day_bytes` with one "log full" line, and
one writer writes at most that many bytes a day over ALL repos and makes at most `NEW_DIRS_MAX` repo folders a day
(`logs/.day.json`; the UTC day, so a caller's TZ does not start a new one); `cleanup` removes day files
older than `log_keep_days`. The repo key is the Terminal's (`webterm.repo_key`) so the board maps both."""
import datetime
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import config, jobs, proctree

LEVELS = ("info", "warn", "error")
KINDS = ("merge", "decision", "problem", "milestone", "needs-ve", "progress")   # progress: hidden by default
LINT_RES = (re.compile(r"\b[PF]\d+\b"), re.compile(r"\bt\d{4}-\d{6}"),
            re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"))
MSG_CHARS = 200           # a message is refused above this many characters (one sentence)
MAX_MSG = 4096            # safety byte cut of cut_message (unreachable through write: 200 chars < 4096 bytes)
MAX_ENC = 2 * MAX_MSG     # a message's bytes in the file: a control character takes 6
NEW_DIRS_MAX = 1000       # repo folders one writer may create per day
SOURCE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
DAY_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})\.jsonl")
KEY_RE = re.compile(r"[0-9a-f]{12}")
FULL_MSG = "log full: this day file reached log_max_day_bytes; later lines of the day are dropped"
LIMIT_KEYS = ("log_max_per_min", "log_max_day_bytes", "log_keep_days")


class LogError(Exception):
    """A refused write (usage, rate, full day file): nothing was appended (exit 2)."""


def root() -> Path:
    return config.home() / "logs"


def repo_key(path):
    """= `webterm.repo_key` (tests check they agree): the board's key of a repo path."""
    return hashlib.sha256(os.path.realpath(path).encode("utf-8", "surrogateescape")).hexdigest()[:12]


def limits(cfg=None):
    cfg = cfg if cfg is not None else config.load()
    out = {}
    for k in LIMIT_KEYS:
        v = cfg.get(k, config.DEFAULTS.get(k))
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not 1 <= v < float("inf"):
            raise LogError(f"config key {k} must be a whole number above 0")
        out[k] = int(v)
    return out


def resolve_repo(path=None):
    """The repo a line belongs to: `path` (default: the cwd) mapped to its git top level; a linked worktree maps to its
    main repo (`--git-common-dir`). An explicit folder outside git is taken as it is; the cwd outside git refuses."""
    p = os.path.realpath(os.path.expanduser(path or os.getcwd()))
    if not os.path.isdir(p):
        raise LogError(f"--repo {path}: no such folder")
    try:
        r = subprocess.run(["git", "-C", p, "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL)
        common = os.path.realpath(os.path.join(p, r.stdout.strip())) if r.returncode == 0 and r.stdout.strip() else ""
    except (OSError, subprocess.SubprocessError):
        common = ""
    if common and os.path.basename(common) == ".git":
        return os.path.dirname(common)
    if common:
        try:
            top = subprocess.run(["git", "-C", p, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                                 timeout=10, stdin=subprocess.DEVNULL).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            top = ""
        if top:
            return os.path.realpath(top)
    if path:
        return p
    raise LogError("the current folder is not inside a git repository: pass --repo PATH")


def _chain(table):
    chain, pid = [], os.getpid()
    while pid in table and pid > 1 and pid not in chain:
        chain.append(pid)
        pid = table[pid][0]
    return chain


def writer(snapshot=None):
    """-> the `by` label of this process (see the module doc)."""
    table = (snapshot or proctree.ps_table)() or {}
    chain = _chain(table)
    tags = [t for p in reversed(chain) for t in (table[p][3] if len(table[p]) > 3 else ())]
    if not table:     # no ps: only our own environment is left to read (still checked against real jobs)
        tags = [t for t in os.environ.get(proctree.TAG_VAR, "").split(",") if t]
    if tags:
        by_tag = {}
        for j in jobs.all_jobs():
            t = j.meta.get("kill_tag")
            if isinstance(t, str) and t:
                by_tag.setdefault(t, j)
        for t in tags:
            j = by_tag.get(t)
            if j is not None:
                task = j.meta.get("task")
                return f"{task}/{j.id}" if isinstance(task, str) and task else f"job {j.id}"
    pane = _pane(table, chain) if table else None
    if pane is not None:
        return pane
    if tags or any(os.environ.get(v) for v in ("BEACON_RUN", "BEACON_WATCHDOG", proctree.TAG_VAR)):
        return "worker"
    return "shell"


def _pane(table, chain):
    from . import orch_base
    hosts = orch_base._known_pane_hosts()
    found = [p for p in chain if p in hosts and proctree._start(table[p]) == hosts[p][2]]
    if len(found) != 1:
        return None
    host_tag = hosts[found[0]][1]             # the same rule as orch_base.pane_host_ancestor: a helper's or a verify's
    if any(t != host_tag for p in chain for t in (table[p][3] if len(table[p]) > 3 else ())):     # tag: not the pane
        return None
    started = jobs.read_json(Path(hosts[found[0]][0]) / "started.json", {}) or {}
    n = started.get("pane") if isinstance(started, dict) else None
    return f"pane {n}" if isinstance(n, int) and not isinstance(n, bool) else "pane 0"   # a shell pane: no started.json


def _enc_len(c):
    return len(json.dumps(c, ensure_ascii=False).encode("utf-8", "replace")) - 2


def cut_message(msg):
    b = msg.encode("utf-8", "replace")
    kept = b[:MAX_MSG].decode("utf-8", "ignore")
    if _enc_len(kept) > MAX_ENC:
        n = 0
        for i, c in enumerate(kept):
            n += _enc_len(c)
            if n > MAX_ENC:
                kept = kept[:i]
                break
    left = len(b) - len(kept.encode("utf-8"))
    return msg if not left else f"{kept} …(cut, {left} more bytes)"


def _private_dir(d):
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(d)
    if not os.path.isdir(d) or os.path.islink(d) or st.st_uid != os.getuid():
        raise LogError(f"{d} is not a private folder of this user")
    os.chmod(d, 0o700)
    return d


def _rate_ok(by, per_min, now):
    path = root() / ".rate.json"
    state = jobs.read_json(path, {}) or {}
    state = state if isinstance(state, dict) else {}
    fresh = {k: [t for t in v if isinstance(t, (int, float)) and now - 60 < t <= now]
             for k, v in state.items() if isinstance(v, list)}
    fresh = {k: v for k, v in fresh.items() if v}
    mine = fresh.get(by, [])
    ok = len(mine) < per_min
    if ok:
        fresh[by] = mine + [now]
    jobs.write_json(path, fresh)
    os.chmod(path, 0o600)
    return ok


def _day_spent(by, now):
    """-> (the day's state, this writer's [bytes, new folders] in it)."""
    day = int(now // 86400)
    state = jobs.read_json(root() / ".day.json", {})
    if not isinstance(state, dict) or state.get("day") != day or not isinstance(state.get("by"), dict):
        state = {"day": day, "by": {}}
    mine = state["by"].get(by)
    if not (isinstance(mine, list) and len(mine) == 2 and all(type(n) is int and n >= 0 for n in mine)):
        mine = [0, 0]
    return state, mine


def _spend(state, by, mine):
    state["by"][by] = mine
    path = root() / ".day.json"
    jobs.write_json(path, state)
    os.chmod(path, 0o600)


def _append(path, line):
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, line)
    finally:
        os.close(fd)


def _size(path):
    try:
        return os.lstat(path).st_size
    except FileNotFoundError:
        return 0


def _ends_full(path):
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, _size(path) - 1024))
            return FULL_MSG.encode() in fh.read().splitlines()[-1]
    except (OSError, IndexError):
        return False


def lint(message):
    """-> the first internal id in `message` (a P<n>/F<n> checklist id, a task id, a git hash), else None.
    `ccbridge log` refuses such a line (config `log_lint`): Ve reads the Log tab without knowing internal ids."""
    hits = [(m.start(), m.group(0)) for r in LINT_RES for m in r.finditer(message)]
    return min(hits)[1] if hits else None


def _line(at, repo, level, source, msg, by, kind=None):
    doc = {"at": at, "repo": repo, "level": level, "source": source, "msg": msg, "by": by}
    if kind is not None:
        doc["kind"] = kind
    return (json.dumps(doc, ensure_ascii=False) + "\n").encode("utf-8", "replace")


def write(message, repo=None, level="info", source="claude", cfg=None, by=None, now=None, kind=None):
    """Append one line; -> the day file's path. LogError when refused (nothing written but the one "log full" line).
    `kind` None: the line has no `kind` and always shows (ccbridge's own writers: merge queue, plan priority);
    `ccbridge log` passes one (default "progress")."""
    if level not in LEVELS:
        raise LogError(f"--level must be one of {', '.join(LEVELS)}")
    if kind is not None and kind not in KINDS:
        raise LogError(f"--kind must be one of {', '.join(KINDS)}")
    if not isinstance(source, str) or not SOURCE_RE.fullmatch(source):
        raise LogError("--source must be 1-64 characters of letters, digits and . _ : - (starting with a letter "
                       "or digit)")
    if not isinstance(message, str) or not message.strip():
        raise LogError("the message is empty")
    if len(message) > MSG_CHARS:
        raise LogError(f"the message is {len(message)} characters, over the limit of {MSG_CHARS}: log one sentence "
                       "(what was decided and why, or what failed and what was tried); put details in a task note "
                       "or report")
    lim = limits(cfg)
    repo = resolve_repo(repo)
    by = by if by is not None else writer()
    now = time.time() if now is None else now
    stamp = datetime.datetime.fromtimestamp(now).astimezone()
    line = _line(stamp.isoformat(timespec="seconds"), repo, level, source, cut_message(message), by, kind)
    base = _private_dir(root())
    with jobs.locked(base / ".lock"):
        if not _rate_ok(by, lim["log_max_per_min"], now):
            raise LogError(f"refused: {by} wrote {lim['log_max_per_min']} lines in the last minute "
                           "(log_max_per_min); log notable events only")
        state, (spent, made) = _day_spent(by, now)
        d = base / repo_key(repo)
        new = not os.path.lexists(d)
        over = spent + len(line) > lim["log_max_day_bytes"]
        if new and (over or made >= NEW_DIRS_MAX):
            raise LogError(_writer_full(by, lim) if over else
                           f"refused: {by} already logged to {NEW_DIRS_MAX} new repos today")
        _private_dir(d)
        meta = d / "repo.json"
        old = jobs.read_json(meta, {})
        if not isinstance(old, dict) or old.get("repo") != repo:
            jobs.write_json(meta, {"repo": repo, "name": os.path.basename(repo)})
            os.chmod(meta, 0o600)
        path = d / f"{stamp.strftime('%Y-%m-%d')}.jsonl"
        if os.path.islink(path):
            raise LogError(f"refused: {path} is a symlink")
        if _size(path) + len(line) > lim["log_max_day_bytes"]:
            if not _ends_full(path):
                _append(path, _line(stamp.isoformat(timespec="seconds"), repo, "warn", "ccbridge", FULL_MSG,
                                    "ccbridge"))
            raise LogError(f"refused: {path.name} of {os.path.basename(repo)} is full (log_max_day_bytes "
                           f"{lim['log_max_day_bytes']}); nothing more is logged there today")
        if over:
            raise LogError(_writer_full(by, lim))
        _spend(state, by, [spent + len(line), made + new])        # before the append: never more than counted
        _append(path, line)
    return path


def _writer_full(by, lim):
    return (f"refused: {by} reached its day's total over all repos (log_max_day_bytes {lim['log_max_day_bytes']}); "
            "nothing more of it is logged today")


def old_files(keep_days, today=None):
    """Day files (`<key>/<YYYY-MM-DD>.jsonl`) dated more than `keep_days` days before `today`."""
    base = root()
    if not base.is_dir():
        return []
    cut = (today or datetime.date.today()) - datetime.timedelta(days=keep_days)
    out = []
    for d in sorted(base.iterdir()):
        if not KEY_RE.fullmatch(d.name) or d.is_symlink() or not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            m = DAY_RE.fullmatch(f.name)
            if not m or f.is_symlink():
                continue
            try:
                day = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                continue
            if day < cut:
                out.append(f)
    return out


def cleanup(dry_run=False, cfg=None, today=None):
    """-> report lines: the old day files removed (would be, with dry_run); a repo folder left with no day file goes
    too. Under the writers' lock, so a write never lands in a folder being removed."""
    keep = limits(cfg)["log_keep_days"]
    if not root().is_dir():
        return []
    lines = []
    with jobs.locked(root() / ".lock"):
        for f in old_files(keep, today):
            lines.append(f"{'would remove' if dry_run else 'removed'} log {f.parent.name}/{f.name}")
            if not dry_run:
                f.unlink()
                if not any(DAY_RE.fullmatch(x.name) for x in f.parent.iterdir()):
                    for x in f.parent.iterdir():
                        if x.name == "repo.json":
                            x.unlink()
                    try:
                        f.parent.rmdir()
                    except OSError:
                        pass
    return lines
