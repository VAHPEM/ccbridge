# -*- coding: utf-8 -*-
"""git outside the box, on a tree that a boxed worker wrote: nothing of the worker's may run there. Every git call of `worktree`,
`review_need`, `mergetry`, `mergeq_patch` and `mergeq_outside` gets its command line here (`argv`); with the box off it is the plain one, except inside
`always()` (`joinmerge`).

What a tree can make git run, and what stops it:
- hooks (`core.hooksPath` may name a folder of the tree) and `core.fsmonitor`: switched off on each command line.
- `.gitattributes` only NAMES a filter, merge driver or diff driver; the program stands in the git config, which the box shows
  read-only. But a named program may start or read a file of the tree, and its command line does not tell: so every program the config knows
  is replaced for this one call (`_programs`): no filter; git's own three-way merge as the driver; no external diff, no textconv.
- a config file inside the tree (`include.path`): refused, because it could name any program under any key (`Unsafe`).
- a repository of its own inside the tree: `git status` and `git add` start a git in it, with ITS config: refused (`check`).
The one exception: a filter named in the config value `trusted_filters` (git-lfs is) stays on everywhere. Only a person sets it.
With the box on a task's worktree and the queue's are made without filters too, so a file that main keeps through one lies there as git
stores it, and an unchanged one stays unchanged. A changed one would be committed raw: refused (`changed_raw`). One that a worktree made
with filters holds, and that git looks into again, cannot be told from a changed one: refused as well.
The main checkout is the person's: its status (`worktree.checkout_status`) and the merges into it (`filters=True`) both run with all of the
person's filters, so what a merge writes the status finds unchanged. What lands there is main: the person's own `git pull` would do the same.
Hooks, fsmonitor and merge drivers stay off there too."""
import contextlib
import contextvars
import os
import re
import stat
import subprocess
import tempfile

_ALWAYS = contextvars.ContextVar("ccbridge_gitsafe", default=False)
OFF = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false")
# read or write objects and refs only: no file of the tree goes through a program (not `write-tree`: it looks again into a file as new as the index)
PLAIN = ("branch", "cat-file", "commit-tree", "config", "grep", "ls-tree", "merge-base", "rev-list", "rev-parse", "show-ref",
         "symbolic-ref", "update-ref")
MERGE = "git merge-file --marker-size=%L -L HEAD -L base -L main %A %O %B"         # what git does without a driver
_KEY = re.compile(r"(filter|merge|diff)\.(.+)\.(clean|smudge|process|required|driver|command|textconv)\Z", re.S)


class Unsafe(Exception):
    """This tree could make git run something of its own."""


@contextlib.contextmanager
def always():
    """Guarded inside, whatever the config says."""
    old = _ALWAYS.set(True)
    try:
        yield
    finally:
        _ALWAYS.reset(old)


def on():
    if _ALWAYS.get():
        return True
    from . import box, config
    try:
        return box.on(config.load())
    except (Exception, SystemExit):  # noqa: BLE001 - the config cannot be read: the careful way
        return True


def trusted():
    """The filters that a person says may run on any tree (config `trusted_filters`)."""
    from . import config
    try:
        return set(config.load()["trusted_filters"])
    except (Exception, SystemExit):  # noqa: BLE001 - as in `on`
        return set()


def argv(args, cwd, pre=(), filters=False):
    """The command line of `git <args>` in `cwd`; `pre`: options before the command (`-c user.name=..`). `args[0]` is the command.
    `filters`: all filters stay on, for a merge into the main checkout."""
    args = list(args)
    if not on():
        return ["git", *pre, *args]
    more = [] if args[0] in PLAIN else _programs(cwd, filters)
    if args[0] == "diff":
        args[1:1] = ["--no-ext-diff", "--no-textconv"]
    return ["git", *OFF, *more, *pre, *args]


def run(args, cwd, pre=(), filters=False, **kw):
    """`subprocess.run` of it, output captured as bytes unless `text` is given."""
    kw.setdefault("timeout", 300)
    return subprocess.run(argv(args, cwd, pre, filters), cwd=str(cwd), capture_output=True, **kw)


def _out(args, cwd):
    p = subprocess.run(["git", *OFF, *args], cwd=str(cwd), capture_output=True, timeout=300)
    return p.stdout if p.returncode == 0 else b""


def _config(cwd):
    """[(origin, key, value)] of the config git reads in `cwd`, included files too."""
    parts = os.fsdecode(_out(["config", "--list", "--show-origin", "-z"], cwd)).split("\0")
    return [(o, *kv.partition("\n")[::2]) for o, kv in zip(parts[::2], parts[1::2])]


def _programs(cwd, filters=False):
    """`-c` options that take every program out of the config's filters (not with `filters`), merge drivers and diff drivers."""
    rows, out = _config(cwd), []
    top, own = _top(cwd)
    keep = trusted()
    for name in sorted({o[5:] for o, _k, _v in rows if o.startswith("file:")}):
        p = os.path.realpath(os.path.join(cwd, name))
        if top and _under(p, top) and not _under(p, own):
            raise Unsafe(f"git's config includes {name}, a file inside the working tree {top}: it could name a program for git to run")
    for _o, key, _v in rows:
        m = _KEY.match(key)
        if not m:
            continue
        kind, name, what = m.groups()
        if kind == "filter" and (filters or name in keep):
            continue
        if "=" in name:                                 # `-c` ends the key at the first `=`
            raise Unsafe(f"git's config has {kind} {name!r}: ccbridge cannot switch off a name with `=` in it")
        value = MERGE if what == "driver" else "false" if what == "required" else ""
        if what not in ("command", "textconv"):         # `diff` gets its own options (`argv`); an empty command would be run
            out += ["-c", f"{key}={value}"]
    return out


def _top(cwd):
    """(the working tree `cwd` lies in, its `.git`), real paths; ("", "") outside of one."""
    d = os.path.realpath(cwd)
    while not os.path.lexists(os.path.join(d, ".git")):
        if os.path.dirname(d) == d:
            return "", ""
        d = os.path.dirname(d)
    return d, os.path.join(d, ".git")


def _under(p, top):
    return p == top or p.startswith(top.rstrip("/") + "/")


def check(wd):
    """Unsafe when `wd` holds a git repository of its own that git would step into. Asked before git looks at the tree. (A worktree's
    submodules are empty folders, and a boxed worker cannot fill them: their `.git` lies in the repository's.)"""
    links = [e.partition(b"\t")[2] for e in _out(["ls-files", "-s", "-z"], wd).split(b"\0") if e.startswith(b"160000 ")]
    new = [e.rstrip(b"/") for e in _out(["ls-files", "-o", "--exclude-standard", "-z"], wd).split(b"\0") if e.endswith(b"/")]
    for name in map(os.fsdecode, links + new):
        if os.path.lexists(os.path.join(wd, name, ".git")):
            raise Unsafe(f"{name!r} in {wd} is a git repository of its own, and git would run what its config names: "
                         "remove its `.git`, or put the folder in .gitignore")


def raw_files(wd, main, paths, kinds=("clean", "smudge", "process")):
    """{path: filter}: those of `paths` that `main` (a commit or branch) and the tree itself keep through a filter that is off here."""
    known = {m.group(2) for _o, k, v in _config(wd) if v and (m := _KEY.match(k)) and m.group(1) == "filter" and m.group(3) in kinds}
    off = known - trusted() if known and paths else set()
    if not off:
        return {}

    def ask(names, *how, env=None):
        p = subprocess.run(["git", *OFF, "check-attr", *how, "-z", "--stdin", "filter"], cwd=str(wd), env=env, capture_output=True,
                           input=b"".join(os.fsencode(n) + b"\0" for n in names), timeout=300)
        got = p.stdout.split(b"\0")
        return {os.fsdecode(n): f for n, v in zip(got[::3], got[2::3]) if (f := os.fsdecode(v)) in off}
    with tempfile.TemporaryDirectory(prefix="ccbattr.") as tmp:         # main's attributes: from an index that holds main
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        p = subprocess.run(["git", *OFF, "read-tree", main], cwd=str(wd), env=env, capture_output=True, timeout=300)
        return ask(ask(paths), "--cached", env=env) if p.returncode == 0 else {}


def content(wd, path):
    """The bytes of a regular file; None: no file, a folder, a link (never followed: the worker made it)."""
    try:
        fd = os.open(os.path.join(wd, path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with open(fd, "rb", closefd=False) as fh:
            return fh.read()
    finally:
        os.close(fd)


def changed_raw(wd, main, sides):
    """{path: filter}: files whose staged content is none of `sides`' (HEAD, what a merge brings in) and that main keeps through a filter
    that is off: a commit would hold them raw."""
    names = None
    for side in sides:
        got = run(["diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "--diff-filter=d", "-z", side], wd).stdout.split(b"\0")
        rows = [(h.split(), n) for h, n in zip(got[::2], got[1::2])]                # `:mode mode blob blob status`; links have no filter
        new = {os.fsdecode(n) for h, n in rows if h[2] != h[3] and h[1].startswith(b"100")}
        names = new if names is None else names & new
    return raw_files(wd, main, sorted(names or ()))


def left_raw(wd, main, *diff):
    """One sentence that names the files a merge (`diff`: what tells its files) or a new worktree (no `diff`: all) has as git stores them,
    though a checkout with main's filter has other bytes; "" when there are none, or nobody can say."""
    try:
        if not on():
            return ""
        p = run(["diff", "--name-only", "--no-renames", "--diff-filter=d", "-z", *diff] if diff else ["ls-files", "-z"], wd)
        raw = sorted(raw_files(wd, main, [os.fsdecode(x) for x in p.stdout.split(b"\0") if x], ("smudge", "process")).items())
    except (OSError, subprocess.SubprocessError, Unsafe):
        return ""
    more = f" (+{len(raw) - 10} more)" if len(raw) > 10 else ""
    return ("these files go through a git filter that ccbridge does not run on a worker's tree, so they lie here as git stores them, not with "
            f"their real content: {', '.join(f'{ascii(n)[1:-1]} ({f})' for n, f in raw[:10])}{more}") if raw else ""
