# -*- coding: utf-8 -*-
"""Who runs an orchestrator command (README "Orchestrators talk"): an address for messages and an owner for dossiers,
NEVER a privilege (nothing may grant priority or permissions from it).

- a Terminal-tab Claude pane (1-6) or a repo's Eureka pane (7), by process ancestry: the pane's PTY host above us
  (`orch_base.pane_host_ancestor`, the check `refuse_inside_worker` uses) -> `<repo name>/p<N>`, `<repo name>/eureka`;
- otherwise `--as NAME` (`set_as`, the global option) or env `CCBRIDGE_ORCH`: `app:<name>` (an app-chat orchestrator);
- otherwise `unknown`. A caller with a worker above it (`worker_above`: an ancestor's kill tag or beacon variable in
  `ps -E`, F1) is `unknown` too, whatever its own environment says. A Claude Code or kill-tagged process that is no pane (a worker job, a verify) is `unknown`
  whatever it claims: workers never get an identity (`refuse_inside_worker` refuses them anyway). Limit: a fully
  detached daemon (double fork + setsid + `env -i`: no runner, job session or tag above) is not seen (P10).

While a pane host lives, the ancestry check runs for every caller (one `ps` snapshot, docs/LESSONS.md "A security
gate cannot depend on the caller's environment"): a pane cannot pass for an app chat by dropping CLAUDECODE. The
result is kept per process (`whoami`). `cheap()` never runs `ps`: it only serves `last_seen` touches.

**Whose it is** (docs/design/STORE.md 5, stage "names"). This module alone parses and writes names. `app:<name>`, `<repo>/p<N>`,
`<repo>/eureka`, `overview`, `unknown` are the first person's, as ever; every other person's have `<person>:` in front
(`ana:app:x`, `ana:ccbridge/p1`). `split` / `join` take a name apart and put it together; a name has one written form
(`canon`), so stored strings compare with `==`. `person()` is whose process this is; what may run for somebody else takes
the person as an argument with that as the default."""
import contextlib
import json
import os
import re
import threading
import time

from . import orch_base, procenv, proctree
from .orch_base import OrchestratorError

APP_RE = re.compile(r"^app:[a-z0-9][a-z0-9-]{0,39}\Z")
PANE_RE = re.compile(r"^[^\s/][^/]{0,199}/(p[1-6]|eureka)$")      # of any person; `is_pane` for a name with a person
FIRST = "ve"                       # the first person: their names carry no person
PERSON_RE = re.compile(r"[a-z][a-z0-9]{0,15}")
SEVERAL_S = 30.0                   # seconds the answer "is there more than one person" is kept
NO_PERSON = ("app", "repo", "ccbridge")        # `app:x` is a chat, `repo:x` a message's target, `ccbridge` the system itself: never a person in front of a name
ENV = "CCBRIDGE_ORCH"
UNKNOWN = "unknown"
SYSTEM = "ccbridge"                # signs its notices; `bo:ccbridge`: what a command of bo's says through the store's door (`notice`)
OVERVIEW = "overview"              # the Overview pane (one per Mac): by its pane dir only (`pane_of_dir`), never env
HOW = (f"set who you are: `ccbridge --as app:<name> ...` or env {ENV}=app:<name> (lowercase letters, digits, '-'); "
       "a run board pane (1-7) is known by its pane")
_WORKER_VARS = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR)
_door = threading.local()           # .who: the caller of the store's door this thread works for (`acting`)
_state = {"as": None, "memo": None, "person": None, "several": None}


# --- a name and its person ------------------------------------------------------------------------------------------
def valid_person(pid) -> bool:
    """May `pid` be a person's id (`people.id`)?"""
    return isinstance(pid, str) and bool(PERSON_RE.fullmatch(pid)) and pid not in NO_PERSON


def split(ident):
    """A name -> (its person, the name without one). A name that carries none is the first person's."""
    ident = ident if isinstance(ident, str) else ""
    pid, sep, bare = ident.partition(":")
    return (pid, bare) if sep and bare and valid_person(pid) else (FIRST, ident)


def join(pid, bare):
    """The one written form of `pid`'s name `bare`. The first person's has nothing in front, but for a repository whose folder
    is itself called like `ana:x`: without `ve:` it would read as ana's."""
    return bare if pid == FIRST and bare != SYSTEM and split(bare) == (FIRST, bare) else f"{pid}:{bare}"


def canon(ident):
    """A name somebody typed in its written form (`ve:app:x` -> `app:x`); anything that is no string: as is."""
    return join(*split(ident)) if isinstance(ident, str) and ident != SYSTEM else ident


def is_system(ident) -> bool:
    """ccbridge itself signed it, for whomever: `ccbridge`, or `bo:ccbridge`, which weighs no more than a message of bo's."""
    return bare(ident) == SYSTEM


def notice():
    """What signs a notice of this process's: the store's door takes `ccbridge` from nobody, so there it says on whose behalf."""
    from . import store_door_switch
    return join(person(), SYSTEM) if store_door_switch.away() else SYSTEM


def person_of(ident):
    """Whose the name `ident` is (`unknown`, `legacy-unknown`, none: the first person's, whose were all before)."""
    return split(ident)[0]


def bare(ident):
    return split(ident)[1]


def is_app(ident) -> bool:
    """An app chat's name, of any person (its form is not checked: `valid`)."""
    return bare(ident).startswith("app:")


def is_pane(ident) -> bool:
    """A pane's name (1-7), of any person."""
    return not is_app(ident) and bool(PANE_RE.match(bare(ident)))


def is_overview(ident) -> bool:
    return bare(ident) == OVERVIEW


def is_unknown(ident) -> bool:
    """No orchestrator's name: none, or what a plain shell's dossier has as its owner (`nobody`)."""
    return not ident or bare(ident) == UNKNOWN


def several(me=None) -> bool:
    """Does more than one person work here, `me` (default: whose process this is) among them? With the store: `people`; without it: who has acted (`orch/status.json`)."""
    from . import orch_comm, tasks
    now = time.monotonic()
    at = (str(orch_comm.root()), me)
    kept = (_state["several"] or {}).get(at)
    if kept is None or now - kept[0] > SEVERAL_S:
        if tasks.on():
            from . import store_people
            yes = store_people.several()
        else:
            yes = len({person_of(k) for k in orch_comm.statuses() if not is_unknown(k)} | {person() if me is None else me}) > 1
        kept = (now, yes)
        _state["several"] = {**{k: v for k, v in (_state["several"] or {}).items() if k[0] == at[0]}, at: kept}
    return kept[1]


def shown(ident, label=None, me=None):
    """`label` (default: the bare name) as a page shows it: its person in front only when there is more than one, or when it is
    not `me`'s: whom the page is for (default: whose process this is). A look that fails shows the person."""
    pid = person_of(ident)
    label = bare(ident) if label is None else label
    if not ident or not label:
        return label
    try:
        alone = pid == (person() if me is None else me) and not several(me)
    except Exception:  # noqa: BLE001 - a view
        alone = pid == FIRST
    return label if alone else f"{pid}: {label}"


def pane_name(repo, n, pid=None):
    """The name of pane `n` (1-7) of the repository named `repo`, of `pid` (default: whose process this is)."""
    return join(person() if pid is None else pid, f"{repo}/{'eureka' if int(n) == 7 else f'p{n}'}")


def nobody(pid=None):
    """What a dossier made in a plain shell has as its owner: `unknown`, with its person in front. Never a caller's name:
    `whoami` says `unknown` for a plain shell, and `person()` whose shell it is."""
    return join(person() if pid is None else pid, UNKNOWN)


def owner_now():
    """What a new dossier gets as its owner: the caller's name, in a plain shell `nobody`."""
    me = identity()
    return nobody() if me == UNKNOWN else me


@contextlib.contextmanager
def acting(uid, pid, name):
    """This thread works for a caller of the store's door (`store_door`): `whoami`, `person` and `store_people.me` answer for that one.
    `uid` None: for the core itself."""
    was, _door.who = getattr(_door, "who", None), None if uid is None else (uid, pid, name)
    try:
        yield
    finally:
        _door.who = was


def acts_for():
    """(uid, person, name) of the door's caller this thread works for, or None: for this process itself."""
    return getattr(_door, "who", None)


def person():
    """The id of the person this process works for, asked again only when config.json changed. With the store the row in
    `people`; without it the config key `person` ("": the first one). A store that is away, a key nobody can read or a bad one
    raises: it is never taken for the first person."""
    if acts_for():
        return acts_for()[1]
    from . import config, tasks
    at = config.path()
    try:
        st = os.stat(at)
        sig = (str(at), st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = (str(at),)
    kept = _state["person"]
    if kept is None or kept[0] != sig:
        if tasks.on():
            from . import store_people
            pid = store_people.whose()
        else:
            pid = _configured(at) or FIRST
        _state["person"] = kept = (sig, pid)
    return kept[1]


def _configured(at):
    """config.json's `person`. A file that cannot be loaded for another reason (a key of a newer ccbridge) still says whose it is."""
    from . import config
    try:
        return config.load()["person"]
    except SystemExit as e:
        try:
            pid = json.loads(at.read_text(encoding="utf-8")).get("person", "")
        except (OSError, ValueError, AttributeError):
            pid = None
        if pid != "" and not valid_person(pid):
            raise OrchestratorError(str(e)) from None
        return pid


def check_config(cfg):
    """`config.validate`, its last step: a `person` that can be no id is refused. -> cfg."""
    if cfg["person"] != "" and not valid_person(cfg["person"]):
        raise SystemExit(f"ccbridge: person must be a person's id (a-z, then a-z or 0-9, at most 16; not {' or '.join(NO_PERSON)}) "
                         "or \"\" for the first person")
    return cfg


def valid_app(name) -> bool:
    return isinstance(name, str) and canon(name) == name and bool(APP_RE.match(bare(name)))


def valid(ident) -> bool:
    """An orchestrator identity a message may be addressed to (not `unknown`, not `ccbridge`), in its written form."""
    return isinstance(ident, str) and canon(ident) == ident and (valid_app(ident) or is_overview(ident) or is_pane(ident))


def _own_app(name):
    """The app name `name` claims for this process (`app:x`, or with the person in front) in its written form, None when it is
    no such name or carries another person."""
    pid, rest = split(name)
    if not APP_RE.match(rest) or (rest != name and pid != person()):
        return None
    return join(person(), rest)


def _anothers(name):
    """Does `name` say another person than this process's? Without a person in it nobody is asked (a store that is away)."""
    return bare(name) != name and person_of(name) != person()


def set_as(name):
    """`--as NAME` (cli.main, before the handler). OrchestratorError (exit 2) on a bad name."""
    if name is not None and not APP_RE.match(bare(name)):
        raise OrchestratorError(f"refused: --as {name!r} is not app:<name> ({HOW})")
    if name is not None and _anothers(name):
        raise OrchestratorError(f"refused: --as {name!r} is another person's name; this process is {person()}'s")
    _state["as"], _state["memo"] = name, None


def forget():
    """Drop the per-process result, the person and `--as` (tests)."""
    _state["as"], _state["memo"], _state["person"], _state["several"] = None, None, None, None


def _claimed():
    """The app name claimed by `--as` or the environment, or None (a bad env value claims nothing)."""
    name = _state["as"] or os.environ.get(ENV) or None
    return _own_app(name) if name else None


def _workerish():
    return any(os.environ.get(v) for v in _WORKER_VARS)


_ANCESTOR_RE = re.compile(r"(?:^|\s)(" + "|".join(v for v in _WORKER_VARS if v != "CLAUDECODE") + r")=(\S*)")


def worker_above(host_tag=None):
    """True when a process above us runs under a worker (F1: a worker's child that drops its environment): one `ps -E`
    walk of the ppid chain; an ancestor with a beacon run / watchdog variable, or a kill tag other than `host_tag` (the
    pane host's, which a pane's own claude carries), counts. A failed `ps` counts too (fail closed), and
    so does a process above us whose environment could not be read, or whose start time changed between the looks.
    A hidden environment does not: macOS hides that of platform binaries (/bin/sh), Linux that of non-dumpable and
    other users' processes (the residual): `orch_base.job_linked` (a runner above, or its session / group) needs none
    (P10)."""
    withenv, plain = proctree._ps(proctree.PS_CMD), proctree._ps(proctree.PS_NOENV)
    own = procenv.plain(withenv, lambda _env: plain)    # its command lines tell arguments from environment; `plain` is one more look
    if not withenv or plain is None or orch_base.job_linked(plain) or orch_base.reqbg_linked(plain):   # P10, req bg
        return True
    pid, seen = os.getppid(), set()
    while pid in withenv and pid > 1 and pid not in seen:
        seen.add(pid)
        ppid, _pgid, start, text = withenv[pid]
        base = plain.get(pid)
        if pid in getattr(withenv, "unread", ()) or (base and base[2] != start):
            return True
        line = own.get(pid)
        env = text[len(line[3]):] if line and text.startswith(line[3]) else text
        for var, val in _ANCESTOR_RE.findall(env):
            if var != proctree.TAG_VAR or any(t and t != host_tag for t in val.split(",")):
                return True
        pid = ppid
    return False


def pane_of_dir(d, pid=None):
    """A pane dir (of `pid`, default: whose process this is) -> (identity, repo realpath) when its name is pane 1-7 of a repo it records (role.json, state.json,
    spec.json, started.json `repo`) or the Overview pane's (`overview`, its home), else None. The dir name decides (sha of repo key + pane), as `eureka_role`."""
    from . import jobs, overview_ids, termsess, webterm
    ep, pid = getattr(termsess, "EUREKA_PANE", 7), person() if pid is None else pid
    if overview_ids.is_overview_dir(d):                 # the Overview pane: its name is the hash of its fixed key
        return join(pid, OVERVIEW), os.path.realpath(overview_ids.home())
    seen = []
    for name in ("role.json", "state.json", "spec.json", "started.json"):
        doc = jobs.read_json(d / name, {})
        repo = doc.get("repo") if isinstance(doc, dict) else None
        if not isinstance(repo, str) or not repo or repo in seen:
            continue
        seen.append(repo)
        try:
            key = webterm.repo_key(repo)
            for p in range(1, ep + 1):
                if termsess.pane_path(key, p).name == d.name:
                    real = os.path.realpath(repo)
                    base = os.path.basename(real) or real
                    return pane_name(base, p, pid), real
        except Exception:  # noqa: BLE001 - a term_dir refusal or a bad repo: this repo tells nothing
            continue
    return None


def live_panes(pid=None):
    """{identity: repo realpath} of every live pane host's pane 1-7 (a glob of pane states, no `ps`)."""
    out = {}
    for d, _tag, _start in orch_base._known_pane_hosts().values():
        hit = pane_of_dir(d, pid)
        if hit:
            out[hit[0]] = hit[1]
    return out


def _pane_caller():
    """(identity, repo) of the pane whose live PTY host is our ancestor, or None. No live pane host: no `ps`."""
    hosts = orch_base._known_pane_hosts()
    if not hosts:
        return None
    tag = orch_base.pane_host_ancestor()
    if not tag:
        return None
    dirs = [d for d, t, _s in hosts.values() if t == tag]
    hit = pane_of_dir(dirs[0]) if len(dirs) == 1 else None
    return (hit[0], hit[1], tag) if hit else None


def whoami():
    """-> (identity, repo realpath or None, source "pane" | "as" | "env" | "unknown"). Kept per process."""
    if acts_for():
        return acts_for()[2], None, "door"
    if _state["memo"] is not None:
        return _state["memo"]
    hit = _pane_caller()
    if hit:
        res = (hit[0], hit[1], "pane") if not worker_above(hit[2]) else (UNKNOWN, None, "worker")
    elif _workerish():
        res = (UNKNOWN, None, "unknown")
    else:
        name = _claimed()
        res = (name, None, "as" if _state["as"] else "env") if name else (UNKNOWN, None, "unknown")
        if name and worker_above():
            res = (UNKNOWN, None, "worker")
    _state["memo"] = res
    return res


def cached() -> bool:
    return _state["memo"] is not None


def identity() -> str:
    return whoami()[0]


def cheap():
    """The identity for a `last_seen` touch without a `ps`: the resolved one when this process has it, else the
    claimed app name of a caller that is no Claude Code / job process, else None. A touch only stamps a time."""
    if _state["memo"] is not None:
        return _state["memo"][0] if _state["memo"][0] != UNKNOWN else None
    if _workerish():
        return None
    return _claimed()


def require():
    """The caller's identity for a write (`orch msg` / `orch status`): workers and `unknown` refused (exit 2)."""
    orch_base.refuse_inside_worker()
    me, _repo, src = whoami()
    if src == "worker":
        raise OrchestratorError("refused: a process above this one runs under a worker job (or `ps` failed), so this "
                                "is no orchestrator; workers never send or set a status")
    if me == UNKNOWN:
        raise OrchestratorError(f"refused: this caller has no orchestrator identity; {HOW}")
    return me


def require_sender():
    """`require()` for a plain `orch msg` (no `--from-ve`): the Overview pane (by ancestry, `pane_of_dir`) is refused
    (exit 2): it only relays Ve's words. Every other identity: as `require()`."""
    me = require()
    if is_overview(me):
        raise OrchestratorError("refused: the Overview pane only relays Ve's own words: send them with "
                                "`ccbridge orch msg <to> --from-ve \"<Ve's exact words>\"`")
    return me
