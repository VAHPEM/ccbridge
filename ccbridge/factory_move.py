# -*- coding: utf-8 -*-
"""`ccbridge factory move`, `move --back` and `join` (docs/design/STORE.md 5.1): the first person's half of the switch to a core with an account of its
own. The other half is `deploy/factory/switch.sh`, run by the administrator, which reads what is packed here.

    move        freeze, quiet, the board stops, the pack `H/factory-move/`. The state stays frozen until `join`
    move --back the freeze ends and all is as before: when nothing was given away yet, or after `switch.sh --back`
    join        run by each person's own unit at its start: this home finds the core. The first person's freeze ends with it

The marker of the freeze says how far `move` is. A pack is made beside its place and renamed when it is whole, so one that broke off is made anew by the
same command. Nothing in this home is deleted but the pack itself. Standard library only."""
import contextlib
import hashlib
import json
import os
import pwd
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

from . import autostart_linux, boardsock, cli_store, config, corehome, ext, factory_core, jobs, mergeq, repoaddr, repoid, resources, store, store_factory, store_freeze, store_quiet, \
    workflow_file

WHY = store_freeze.MOVE
PACK = "factory-move"
CORE, HOME = "factory", "/srv/factory"
# what the core takes over of the first person's settings: what tests and merges need. Not `merge_outside`, `test_env`: they need Docker, which it has not
SHARED = ("merge_queue", "merge_suite", "merge_timeout", "merge_shortlist", "merge_batch", "mergeq_restore_wait_max_min", "suite_weight", "front_weight",
          "stopall_grace_min", "max_parallel", "arbiter", "arbiter_aging_min", "resources", "box", "commit_trailers", "trusted_filters",
          "log_max_per_min", "log_max_day_bytes", "log_keep_days", "log_lint", "review_min_lines", "review_risk_paths", "approvals", "approvals_host", "small_max_lines", "small_max_files")
FOR_ALL = ("merge_queue", "merge_suite", "box")          # what a further person's settings begin with
FIXED = {"store": "on", "door": "on", "core": CORE, "core_run": corehome.RUN, "beacon_home": f"{HOME}/app/beacon", "beacon_python": "",
         "beacon_runs": f"{HOME}/beacon-runs", "worktrees_dir": f"{HOME}/worktrees", "window": False, "notify": False, "term_notify": False,
         "overview_notify": False, "token_audit": False, "recover_after_boot": False, "keep_awake": False}


def _at(step):
    """`move` has reached `step`: the tests break it off there."""


def _git(args, cwd):
    return factory_core.git(args, cwd)


def pack_dir():
    return config.home() / PACK


# --- the pack ----------------------------------------------------------------------------------------------------------
def core_config(cfg):
    """-> (the core's settings, what was left out because it names a place in a home)."""
    out, left = {}, []
    homes = [os.path.realpath(os.path.expanduser("~")) + os.sep, "~/"]
    for k in SHARED:
        v = cfg.get(k)
        if v != config.DEFAULTS.get(k):
            if any(h in json.dumps(v, ensure_ascii=False) for h in homes):
                left.append(k)
            else:
                out[k] = v
    tools = [x for x in cfg.get("box_tools") or () if not any((str(x) + os.sep).startswith(h) for h in homes)]
    if len(tools) != len(cfg.get("box_tools") or ()):
        left.append("box_tools")
    out.update(FIXED, box_tools=tools, plugins={n: f"{HOME}/app/plugins/{n}" for n, _ in _plugins()})
    return out, left


def _plugins():
    return [(n, d) for n, d in ext.plugin_dirs() if os.path.isdir(os.path.join(d, ".git"))]


def _tree(src, dest):
    """What git has of the folder `src` at its HEAD: no `.env`, no key, nothing that somebody forgot there."""
    dest.mkdir(parents=True)
    tar = dest.with_name(dest.name + ".tar")
    try:
        _git(["archive", "--format=tar", "-o", str(tar), "HEAD"], src)
        cli_store._run(["tar", "-xf", str(tar), "-C", str(dest)], "tar", 300)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tar.unlink()


def _branch(path):
    for b in ("main", "master"):
        with contextlib.suppress(store.StoreError):
            return b, _git(["rev-parse", "--verify", "-q", f"refs/heads/{b}^{{commit}}"], path).strip()
    raise store.StoreError(f"{path} has no branch main or master with a commit: the core can merge into no other")


def origin_of(path):
    """Where the core pushes to: the address in the clone's own settings. "" = nowhere."""
    try:
        return _git(["config", "--local", "--get", "remote.origin.url"], path).strip()
    except store.StoreError:
        return ""


def _queues(cfg):
    """{id: folder} of each repository with a clone here whose merge queue is on, by the configuration or by its WORKFLOW.md."""
    t, out = repoid.table(), {}
    for rid, r in t.rows.items():
        first = next((p for p in t.clones(r) if os.path.isdir(os.path.join(p, ".git"))), None)
        if first and not r.get("gone") and mergeq.queue_on(cfg, first):
            out[rid] = first
    return out


def repositories(cfg, also=()):
    """{id: folder} of what the core gets a copy of: each repository whose merge queue is on, ccbridge itself, and `also`."""
    private = store_factory.private()       # every account can read the core's copies: these stay in their owner's home
    out = {rid: path for rid, path in _queues(cfg).items() if rid not in private}
    for p in (str(siblings_main()), *also):
        real = repoaddr.top(p)
        if not os.path.isdir(os.path.join(real, ".git")):
            raise store.StoreError(f"{p} is no main checkout of a repository")
        rid = repoid.meet(real)
        if rid in private:
            raise store.StoreError(f"{p} is private to one person, and everybody here can read the core's copies: `ccbridge repo share` first, or leave it out")
        out.setdefault(rid, real)
    return out


def left_out(cfg, repos):
    """The names in `merge_queue` that are on and that none of `repos` answers to, and the repositories here whose WORKFLOW.md turns the queue on
    and that are not among `repos`: the core would have no copy to merge in."""
    known = {x for rid, path in repos.items() for x in (rid, repoid.name(path))}
    said = {n for n, on in (cfg.get("merge_queue") or {}).items() if on is True}
    by_file = {repoid.name(path) for rid, path in _queues(cfg).items() if rid not in repos and not said & {rid, repoid.name(path)}}
    return sorted(said - known | by_file)


def _by_file(cfg, repos, core):
    """Into the core's settings `core`, under the repository's id: the queue and suite that a WORKFLOW.md gives. The core has bare copies and
    reads no such file; what stands here is the file as it was at the move (a later change: docs/design/STORE.md, "How a repository is tested").
    The configuration's suite stays when it is used here and `core` has it: `core_config` leaves out one that names a place in a home."""
    for rid, path in repos.items():
        said = workflow_file.suite(cfg, path)
        if not said or not mergeq.queue_on(cfg, path):
            continue
        new = {"merge_queue": True}
        if repoid.setting(core.get("merge_suite", config.DEFAULTS["merge_suite"]), path) != mergeq.suite_command(cfg, path):
            new["merge_suite"] = str(said)
        for k, v in new.items():
            core[k] = dict(core.get(k, config.DEFAULTS[k]), **{rid: v})


def siblings_main():
    """The main checkout of ccbridge that this home runs."""
    return repoaddr.top(str(config.repo_root()))


def _names(repos):
    """{id: the copy's folder}, each once."""
    out, had = {}, set()
    own = repoid.key(str(siblings_main()))
    for rid, path in sorted(repos.items(), key=lambda x: (x[0] != own, x[1])):
        base = "ccbridge" if rid == own else "".join(c if c.isalnum() and c.isascii() or c in "._-" else "-" for c in repoid.name(path)).lstrip("._-") or "repo"
        name, n = base, 2
        while name.lower() in had:
            name, n = f"{base}-{n}", n + 1
        had.add(name.lower())
        out[rid] = f"{name}.git"
    return out


def make_pack(cfg, repos, say):
    """`H/factory-move/`, whole or not at all."""
    dest, tmp = pack_dir(), pack_dir().with_name(f".{PACK}.new")
    for old in (tmp, dest):
        if os.path.lexists(old):
            shutil.rmtree(old)
    tmp.mkdir(mode=0o700)
    (tmp / "repos").mkdir()
    (tmp / "app").mkdir()
    names, table = _names(repos), {}
    own = repoid.key(str(siblings_main()))
    for rid, path in repos.items():
        branch, head = _branch(path)
        _git(["bundle", "create", "-q", str(tmp / "repos" / f"{names[rid]}.bundle"), f"refs/heads/{branch}"], path)
        table[rid] = {"dir": names[rid], "branch": branch, "origin": origin_of(path), "path": path}
        if rid == own:
            (tmp / "commit").write_text(head + "\n", encoding="ascii")
            _git(["bundle", "create", "-q", str(tmp / "ccbridge.bundle"), f"refs/heads/{branch}", "HEAD"], path)
        say(f"  packed {names[rid]} ({branch} {head[:10]})")
    jobs.write_json(tmp / "repos.json", table)
    _at("repos")
    core, left = core_config(cfg)
    _by_file(cfg, repos, core)
    jobs.write_json(tmp / "config.json", core)
    if left:
        say(f"  not taken over, they name a place in this home: {', '.join(left)}")
    pg = Path(cli_store.programs_dir())
    if not pg.is_dir():
        cli_store.install_programs(str(pg))
    shutil.copytree(pg, tmp / "app" / pg.name, symlinks=True)
    for name, d in _plugins():
        _tree(d, tmp / "app" / "plugins" / name)
    beacon = Path(config.expand(cfg.get("beacon_home") or "")) / "beacon"
    if beacon.is_dir():
        shutil.copytree(beacon, tmp / "app" / "beacon" / "beacon", symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp / "store").mkdir(mode=0o700)
    for p in [store.folder() / "server.json", *sorted(store.folder().glob("*.pass"))]:
        shutil.copyfile(p, tmp / "store" / p.name)
        os.chmod(tmp / "store" / p.name, 0o600)
    if (config.home() / "public").is_dir():
        shutil.copytree(config.home() / "public", tmp / "public", symlinks=True)
    _at("files")
    lines = []
    for top, dirs, files in os.walk(tmp):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(top, f)
            if os.path.islink(p):
                continue
            rel = os.path.relpath(p, tmp)
            if "\n" in rel or "\\" in rel:
                raise store.StoreError(f"the pack cannot hold a file called {rel!r}")
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for part in iter(lambda fh=fh: fh.read(1 << 20), b""):
                    h.update(part)
            lines.append(f"{h.hexdigest()}  ./{rel}\n")
    (tmp / "MANIFEST.sha256").write_text("".join(lines), encoding="utf-8")
    _at("manifest")
    os.rename(tmp, dest)
    return dest


# --- move ----------------------------------------------------------------------------------------------------------------
def _stop_board():
    """The board of this home ends and nothing starts it again. Its panes and jobs are processes of their own."""
    if autostart_linux.unit_path().exists() and autostart_linux.uninstall():
        raise store.StoreError("the board's service cannot be switched off (above)")
    for name in ("board", "term"):
        with contextlib.suppress(OSError, boardsock.NotOwn):
            s = boardsock._open(2.0, name)
            try:
                pid, uid = boardsock.peer(s)[:2]
            finally:
                s.close()
            if uid != os.getuid() or pid in (0, os.getpid()):
                raise store.StoreError(f"the server at {name}.sock is not this account's: nothing was stopped")
            os.kill(pid, signal.SIGTERM)
            end = time.monotonic() + 20
            while time.monotonic() < end and _alive(pid):
                time.sleep(0.1)
            if _alive(pid):
                raise store.StoreError(f"the server at {name}.sock (pid {pid}) does not end")


def _alive(pid):
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            return fh.read().rpartition(")")[2].split()[0] not in "ZX"
    except (OSError, IndexError):
        return False


def _servers_folder():
    return Path(store.place()["stack"])


def _ours(path):
    """The server's data belong to this account: nothing was given away."""
    try:
        return os.stat(path).st_uid == os.getuid()
    except OSError:
        return False


def move(also=(), say=print):
    cfg = config.load()
    if corehome.account():
        raise store.StoreError(f"this home has a core in the account {corehome.account()} already: nothing to do")
    corehome.check_config(dict(cfg, core=CORE, core_run=corehome.RUN))
    if autostart_linux.under_service():
        raise store.StoreError("run it in a shell of your own, not in a pane of the board that it stops: nothing was changed")
    if not _ours(_servers_folder() / "data"):
        raise store.StoreError(f"{_servers_folder()}/data is not this account's: nothing was changed")
    repos = repositories(cfg, also)
    for path in repos.values():
        _branch(path)
    _by_file(cfg, repos, core_config(cfg)[0])       # a name that two repositories have is refused here, before anything is stopped
    for n in left_out(cfg, repos):
        say(f"left out: {n} has a merge queue in the settings, but it is private to one person (then switch its queue off: it is merged in its owner's clone) or ccbridge knows no clone of it. With it: `{WHY} --repo DIR`; later: `ccbridge factory repo DIR`")
    with store_freeze.hold(WHY, resources.lock) as h:
        fresh = h.marker.get("stage") is None
        try:
            if busy := store_quiet.running():
                raise store.StoreError("refused, nothing was changed; still at work: " + "; ".join(busy))
            h.stage("board")
            _at("board")
            _stop_board()
            h.stage("pack")
            _at("pack")
            make_pack(cfg, repos, say)
            h.stage("packed")
            _at("packed")
        except BaseException as e:
            if fresh and h.marker.get("stage") is None:
                h.lift()                                # nothing has happened yet
                raise
            if isinstance(e, (store.StoreError, repoid.Ambiguous, OSError, subprocess.SubprocessError)):
                raise store.StoreError(f"broken off at the step \"{h.marker.get('stage')}\": {e}. This home's state stays frozen, the server is as it was: repeat "
                                       f"`{WHY}`, or leave all as it was with `{WHY} --back`") from None
            raise
    first = pwd.getpwuid(os.getuid()).pw_name
    say(f"packed: {pack_dir()}. This home's state is frozen until the core is there.\n"
        f"Now the administrator, from a copy of deploy/ that is theirs: sudo sh deploy/factory/switch.sh {factory_core.FIRST}={first} [ID=ACCOUNT]\n"
        "Or, to leave all as it was: ccbridge factory move --back")
    return 0


def back(say=print):
    m = store_freeze.marker()
    if m is None and not corehome.account():
        say("there is nothing to take back: this home was not moved")
        return 0
    if m is not None and m.get("why") != WHY:
        raise store.StoreError(store_freeze.text(m))
    if not _ours(_servers_folder() / "data"):
        raise store.StoreError("the core has the server: the administrator runs `switch.sh --back` first; nothing was changed")
    with store_freeze.hold(WHY, resources.lock) as h:
        if corehome.account():
            config.save({"core": ""}, defaults=False)
        _at("config")
        for p in (pack_dir().with_name(f".{PACK}.new"), pack_dir()):        # a half one too: the passwords are in it
            shutil.rmtree(p, ignore_errors=True)
        h.lift()
    say("this home is as it was before. Start the board: `ccbridge serve`, or `ccbridge autostart install` when it was a service")
    return 0


def no_board():
    """Why no board may start in this home; None: it may. A second one beside the core's would show the state of nobody."""
    if corehome.is_person():
        return f"the board runs in the account {corehome.account()}, for every person: this home starts none (`ccbridge factory status`)"
    m = store_freeze.marker()
    if m is not None and m.get("why") == WHY and not corehome.account():
        return f"not started: `{WHY}` is under way: the board stays off until the core is there; `{WHY} --back` leaves all as it was"
    return None


# --- join ----------------------------------------------------------------------------------------------------------------
def _core_there():
    """The core's door is open, and it is the system account's that `switch.sh` made. Else StoreError: the unit tries again."""
    p = Path(corehome.RUN) / "door.sock"
    try:
        st, uid = os.stat(p), pwd.getpwnam(CORE).pw_uid
    except (OSError, KeyError):
        raise store.StoreError(f"the core is not up yet: no {p}") from None
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != uid or uid >= 1000:
        raise store.StoreError(f"{p} is not the core's: nothing was changed")


def join(say=print):
    """Again at every start of the unit: does nothing once it is done."""
    m, new = store_freeze.marker(), {"core": CORE, "core_run": corehome.RUN, "store": "on", "door": "on"}
    if corehome.account() and (m is None or m.get("why") != WHY):       # with our marker: it broke off before the freeze ended
        return 0
    if m is not None and m.get("why") != WHY:
        raise store.StoreError(store_freeze.text(m))
    _core_there()
    if m is not None:
        with store_freeze.hold(WHY, resources.lock) as h:
            config.save(new, defaults=False)
            _at("config")
            shutil.rmtree(pack_dir(), ignore_errors=True)
            h.lift()
        say("this home has the core in its own account now; the freeze is over")
        return 0
    if config.path().exists():
        raise store.StoreError(f"{config.home()} has a ccbridge of its own already, which was not packed by `ccbridge factory move`: nothing was changed. "
                               f"Move that folder away, and its owner begins with an empty one")
    config.home().mkdir(mode=0o700, exist_ok=True)
    os.chmod(config.home(), 0o700)
    more = jobs.read_json(Path(HOME) / "repos" / "settings.json", {})
    config.save(dict({k: more[k] for k in FOR_ALL if k in more}, **new), defaults=False)
    say("this home is ready: its state is with the core")
    return 0
