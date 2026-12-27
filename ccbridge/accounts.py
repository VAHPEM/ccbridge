# -*- coding: utf-8 -*-
"""Which Claude account a repository uses, and where that account's folder is: the one source (docs/ARCHITECTURE.md "Claude accounts").

`<home>/accounts.json` {"version", "main": {"set": the CLAUDE_CONFIG_DIR of the first `account add`, or null for unset}, "accounts": {name: {"added", "id"}},
"default", "repos": {`repoid.key`: name}, "talks": {conversation id: [account id, when]} (not of `main`)}; written under `accounts.lock`.
An account beside `main` lives in `<home>/accounts/<name>/`: what `LINKED` names is a link into main's folder, its login is its own.

- No state file: no second account was ever added. Then nothing is checked, written or changed, and the folder is the one the environment names.
- With one, no code learns the folder from its own environment: a pane of a second account hands its environment to what it starts.
- Whatever is missing or not as it was made raises `AccountError`: no start, never another account. Only `main_dir`, for the conversations,
  which all accounts share, answers then too.
- Whose a conversation or a job is, is told by the account's id: a name that was removed and added again is another account. A record of a
  second account without an id is nobody's (`UNKNOWN`).
- No token is read here, and no error holds anything but names and paths."""
import contextlib
import json
import os
import re
import stat
import time
from pathlib import Path

from . import config

VAR = "CLAUDE_CONFIG_DIR"
TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"        # it would sign in every folder as the same account
MAIN = "main"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
NAME_MAX = 24
LINKED = ("projects", "file-history", "skills", "plugins", "settings.json", "settings.local.json", "keybindings.json", "CLAUDE.md", "rules",
          "agents", "commands", "hooks", "output-styles", "workflows")
OWN = (".credentials.json", ".claude.json", "backups")     # the login, and what tells whose it is
VERSION = 1
ID = re.compile(r"[0-9a-f]{16}")
UNKNOWN = "unknown"                     # neither an id nor `main`: equal to no account's
NOWHERE = "/dev/null/ccbridge-account-unknown"              # no folder can be made there: a shell whose account is not known
TALKS_MAX = 500                         # above it, conversations whose transcript has gone are dropped


class AccountError(OSError):
    """The account of a start is not certain: the start is refused (an OSError, as any program that did not start)."""


def state_path():
    return config.home() / "accounts.json"


def accounts_dir():
    return config.home() / "accounts"


def valid_name(name):
    return isinstance(name, str) and len(name) <= NAME_MAX and bool(NAME.fullmatch(name))


# --- the state ---------------------------------------------------------------------------------------------------------
def _well_formed(st):
    main = st.get("main") if isinstance(st, dict) else None
    if not isinstance(main, dict) or "set" not in main or not all(isinstance(st.get(k), dict) for k in ("accounts", "repos", "talks")):
        return False
    at = main["set"]
    ids = [a.get("id") if isinstance(a, dict) else None for a in st["accounts"].values()]
    if not all(isinstance(i, str) and ID.fullmatch(i) for i in ids) or len(set(ids)) != len(ids):
        return False
    return (at is None or isinstance(at, str) and os.path.isabs(at)) and all(valid_name(n) and n != MAIN for n in st["accounts"]) \
        and st.get("default") in names(st)


def state():
    """The state, or None when no second account was ever added; AccountError when it cannot be told."""
    try:
        with open(state_path(), encoding="utf-8") as fh:
            st = json.load(fh)
    except FileNotFoundError:
        if os.path.lexists(accounts_dir()):
            raise AccountError(f"{state_path()} is missing, but {accounts_dir()} is there: no Claude Code starts until the file is back") from None
        return None
    except (OSError, ValueError, RecursionError) as e:
        raise AccountError(f"{state_path()} cannot be read ({type(e).__name__}): no Claude Code starts until it is repaired") from None
    if isinstance(st, dict) and (type(st.get("version")) is not int or st["version"] != VERSION):
        raise AccountError(f"{state_path()} is not of version {VERSION}, the one this ccbridge knows (written by another ccbridge?): "
                           "no Claude Code starts until it is repaired")
    if not _well_formed(st):
        raise AccountError(f"{state_path()} is damaged: no Claude Code starts until it is repaired")
    return st


@contextlib.contextmanager
def changing(new=None):
    """The state to change, written at the end of the block. `new`: what to begin with when there is none."""
    from .jobs import locked, write_json
    with locked(config.home() / "accounts.lock"):
        st = state()
        if st is None:
            if new is None:
                raise AccountError("there is no second account: `ccbridge account add NAME` makes one")
            st = new
        was = json.dumps(st, sort_keys=True)
        yield st
        if json.dumps(st, sort_keys=True) != was or not state_path().exists():
            write_json(state_path(), st)


def names(st):
    return [MAIN, *sorted(st["accounts"])] if st else [MAIN]


def several(st=None):
    st = st or state()
    return bool(st and st["accounts"])


def ident(name):
    """The id of the account `name`, `main` for main."""
    if name == MAIN:
        return MAIN
    st = state()
    if name not in names(st):
        raise AccountError(f"there is no Claude account {name!r} (`ccbridge account list`)")
    return st["accounts"][name]["id"]


def fields(name):
    """What a job's meta and a pane's started.json say of their account."""
    return {"account": name} if name == MAIN else {"account": name, "account_id": ident(name)}


def owner(rec):
    """The id of the account a record with `fields` is of; without an account it is from before the second one: main's."""
    if (rec.get("account") or MAIN) == MAIN:
        return MAIN
    got = rec.get("account_id")
    return got if isinstance(got, str) and ID.fullmatch(got) else UNKNOWN


# --- which account -------------------------------------------------------------------------------------------------------
def key(repo):
    """`repoid.key`: a worktree and a clone count as their repository."""
    from . import repoid
    try:
        return repoid.key(str(repo))
    except Exception as e:  # noqa: BLE001 - the list of repositories or the store is away: whose folder this is is not known
        raise AccountError(f"which repository {repo} is cannot be told now ({type(e).__name__}), so neither its Claude account") from e


def for_repo(repo):
    """The name of the account the repository `repo` uses."""
    st = state()
    if st is None:
        return MAIN
    name = st["repos"].get(key(repo), st["default"])
    if name not in names(st):
        raise AccountError(f"{repo} is to use the Claude account {name!r}, which is not there: `ccbridge account use NAME --repo {repo}`")
    return name


def of(where):
    """The account of a job's meta (`account`; a job from before the second account: main's), of a job still to be made (a dict without
    `id`) or of a repository's path; None: main."""
    if where is None:
        return MAIN
    if not isinstance(where, dict):
        return for_repo(where)
    if where.get("account") or where.get("id"):
        name = where.get("account") or MAIN
        if owner(where) != ident(name):
            raise AccountError(f"the job was made for another Claude account {name!r} than the one there is now: start a new job")
        return name
    at = where.get("repo") or where.get("cwd")
    return for_repo(at) if at else MAIN


def start_for(repo):
    """The account of a start on `repo` now, its folder checked; None when there is no second one. The default becomes the repository's
    own choice here, so that a later change of the default does not move it."""
    st = state()
    if st is None:
        return None
    name = for_repo(repo)               # also with an empty list of accounts: a choice that names none of them is refused
    if not several(st):
        return None
    rid = key(repo)
    if rid not in st["repos"]:
        with changing() as now:
            name = now["repos"].setdefault(rid, now["default"])
    ready(name)
    return name


# --- its folder ----------------------------------------------------------------------------------------------------------
def session_dir(env=None):
    """The folder the environment `env` names (default: ours): for who made it with `env_for`, or runs inside that session."""
    return Path((os.environ if env is None else env).get(VAR) or os.path.expanduser("~/.claude"))


def folder(name=MAIN):
    st = state()
    if name == MAIN:
        return session_dir() if st is None else session_dir({VAR: st["main"]["set"]})
    ident(name)                         # it is on the list
    return accounts_dir() / name


def main_dir():
    """Main's folder, for what all accounts share (`LINKED`: the conversations, the settings): it never starts anything, so a state that
    cannot be read does not stop it."""
    try:
        return folder()
    except AccountError:
        at = session_dir()
        inside = os.path.realpath(at).startswith(os.path.realpath(accounts_dir()) + os.sep)
        return session_dir({}) if inside or str(at) == NOWHERE else at


def user_settings():
    """The settings file `worker_sandbox` looks at for what the user allows of a project's MCP servers."""
    return "~/.claude/settings.json" if state() is None else str(folder() / "settings.json")


def user_file(name=MAIN, st=None):
    """Claude Code's own `.claude.json`: in the folder, but beside it when main's variable is unset."""
    st = st or state()
    at = (os.environ.get(VAR) if st is None else st["main"]["set"]) if name == MAIN else str(folder(name))
    return os.path.join(at, ".claude.json") if at else os.path.expanduser("~/.claude.json")


def user_config(where=None):
    """The content of that file for a job's meta or a repository (`of`); {} when unreadable. Read only."""
    path = user_file(of(where))
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return {}
    return d if isinstance(d, dict) else {}


def _link(at, target, name):
    """`at` is a link to `target`; made when main has it and the account has nothing there."""
    if not os.path.lexists(at):
        if not os.path.lexists(target):
            return
        with contextlib.suppress(FileExistsError):              # another start made it just now
            os.symlink(target, at)
    if os.path.islink(at):
        if os.readlink(at) != str(target):
            raise AccountError(f"the Claude account {name!r} does not start: {at} is a link to another place than {target}")
    elif os.path.lexists(target):                               # main has none: the account's own hides nothing
        raise AccountError(f"the Claude account {name!r} does not start: {at} is no longer a link to {target}; look at it, then move it away")


def ready(name):
    """-> the folder of `name`, checked before a start: it is there, the user's alone, every link is still one to its place, and what is the
    account's own (the login first of all) is no link."""
    at = folder(name)
    if name == MAIN:
        if not at.is_dir():
            raise AccountError(f"the folder of the Claude account main is missing: {at}")
        return at
    try:
        st = os.lstat(at)
    except OSError:
        raise AccountError(f"the folder of the Claude account {name!r} is missing: {at}") from None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise AccountError(f"{at} is not a folder of yours alone (0700): the Claude account {name!r} does not start")
    try:
        own = [n for n in sorted(os.listdir(at)) if (n in OWN or n == "sessions" or "cache" in n) and os.path.islink(at / n)]
    except OSError as e:
        raise AccountError(f"the folder of the Claude account {name!r} cannot be read ({type(e).__name__}): {at}") from None
    if own:
        raise AccountError(f"the Claude account {name!r} does not start: {at / own[0]} is a link, but this is the account's own; take the link away")
    for n in LINKED:
        _link(at / n, folder() / n, name)
    return at


# --- the environment of a start ---------------------------------------------------------------------------------------------
def env_for(name, env=None):
    """`env` (default: ours) for a program of the account `name`: the variable set or removed, whatever the caller had."""
    st, env = state(), dict(os.environ if env is None else env)
    at = folder(name)
    if st is None:
        return env
    env.pop(VAR, None)
    if name != MAIN or st["main"]["set"]:
        env[VAR] = str(at)
    if several(st):
        env.pop(TOKEN, None)
    return env


def env_start(where, env):
    """`env_for` of a start for a job's meta or a repository, its folder checked."""
    name = of(where)
    if several():
        ready(name)
    return env_for(name, env)


def env_pane(repo, env, removed, added, shell=False):
    """-> (the pane's environment, its account or None without a second one); what changed goes to `removed` and `added`. A plain shell starts
    also when the account is not certain, as that is repaired in one: Claude Code then finds no folder in it."""
    try:
        name = start_for(repo)
        new = env_for(name or MAIN, env)
    except AccountError:
        if not shell:
            raise
        name, new = None, {**{k: v for k, v in env.items() if k != TOKEN}, VAR: NOWHERE}
    removed += [k for k in (VAR, TOKEN) if k in env and k not in new]
    added += [VAR] if VAR in new and new[VAR] != env.get(VAR) else []
    return new, name


# --- jobs -------------------------------------------------------------------------------------------------------------------
def job_fields(meta):
    """For the meta of a new job: {} without a second account, else `fields`, and `fork` (the id of the conversation's account) when it
    resumes one of another account. OrchestratorError when the account is not certain."""
    from .orch_base import OrchestratorError
    try:
        if state() is None:
            return {}
        name = start_for(meta.get("repo") or meta.get("cwd"))
        was = _job_talk(meta) if meta.get("resume") else None
        return {**(fields(name) if name else {}), **({"fork": was} if was and was != ident(name or MAIN) else {})}
    except AccountError as e:
        raise OrchestratorError(f"no job was started: {e}") from e


def _job_talk(meta):
    """The id of the account the conversation `meta` resumes belongs to. A fork that ended before it had an id of its own left its parent's."""
    from . import jobs
    try:
        pm = jobs.resolve(meta["parent"]).meta
    except (KeyError, LookupError, TypeError, AttributeError):
        return talk(meta.get("session_id"))
    return pm["fork"] if pm.get("fork") and pm.get("session_id") == meta.get("session_id") else owner(pm)


# --- conversations of panes ---------------------------------------------------------------------------------------------------
def talk(sid):
    """The id of the account the conversation `sid` was held on; one that is not noted is main's."""
    talks = (state() or {}).get("talks") or {}
    if sid not in talks:
        return MAIN
    got = talks[sid][0] if isinstance(talks[sid], list) and talks[sid] else None
    return got if isinstance(got, str) and ID.fullmatch(got) else UNKNOWN


def _stored(repo, pane):
    """The pane's conversation, when Claude Code has it."""
    from . import termlaunch
    try:
        sid = json.loads((termlaunch.term_dir() / "sessions.json").read_text(encoding="utf-8"))[f"{os.path.realpath(str(repo))}#{pane}"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return sid if isinstance(sid, str) and termlaunch.conversation_exists(sid) else None


def pane_start(repo, pane, d, fresh, restart, prelude, asked=None):
    """The one check of every start of a Claude pane (`termsess.start`) -> (account or None, fresh, restart, prelude). A conversation of another
    account is never resumed: a new one starts, with the message that arms its watch. `d`/started.json `account` is the pane's own word:
    it can only make a conversation new."""
    if state() is None:
        return None, fresh, restart, prelude
    name = start_for(repo)
    sid = None if fresh or (restart or {}).get("mode") == "summary" else _stored(repo, pane)
    if sid is None:
        return name, fresh, restart, prelude
    try:
        rec = json.loads((Path(d) / "started.json").read_text(encoding="utf-8"))
        label = owner(rec) if rec.get("account") else talk(sid)
    except (OSError, ValueError, AttributeError):
        label = talk(sid)
    if {talk(sid), label} == {ident(name or MAIN)}:
        return name, fresh, restart, prelude
    from . import termrestart
    note = (restart or {}).get("message") or termrestart.rearm(pane, "its repository uses another Claude account now", asked, d)
    return name, True, {"mode": "summary", "handoff": "", "message": note}, \
        prelude and prelude.replace(b"same conversation", b"new conversation: another Claude account")


def pane_started(cmd, name):
    """Before the host of the pane starts, under the lock `account remove` takes: the account is looked at again, and whose conversation it is
    noted -> what started.json says of it ({} without a second account). From here on `remove` sees the start by the pane's own lock."""
    changed = AccountError("the repository's Claude account was changed during the start: start the pane again")
    argv = list(cmd["argv"]) if name or cmd.get("account") else []
    how, sid = next(((a, argv[i + 1]) for i, a in enumerate(argv[:-1]) if a in ("--session-id", "--resume")), (None, None))
    if name is None and not sid:                                # no second account, or a plain shell
        return {}
    if cmd.get("account", name) != name:
        raise changed
    with changing() as st:
        ready(name)
        mine = ident(name)
        if sid and talk(sid) != mine:
            if how == "--resume":                               # the name was removed and added again meanwhile
                raise changed
            if name == MAIN:                                    # opened on another account and never used there: main's from now on
                st["talks"].pop(sid, None)
            else:
                st["talks"][sid] = [mine, int(time.time())]
                _prune(st["talks"])
        return fields(name)


def _prune(talks):
    if len(talks) <= TALKS_MAX:
        return
    there = {p.stem for p in (main_dir() / "projects").glob("*/*.jsonl")}
    for sid, (_id, at) in list(talks.items()):
        if sid not in there and time.time() - at > 86400:
            del talks[sid]


# --- what a pane or a worker may not touch -------------------------------------------------------------------------------------
def denied(settings, where):
    """The `--settings` object of a session of the account of `where` (`of`), with the rules against the state, the logins and the other
    accounts' folders. Best effort, as `worker_sandbox.term_secret_rules`: without the box a session runs as the same user."""
    st = state()
    if st is None:
        return settings
    from .worker_sandbox import _home_form, _rule_paths, both
    own, files, bash = of(where), [str(state_path()), str(config.home() / "accounts.lock")], []
    for n in names(st):
        if n == own == MAIN:
            continue                                            # as without a second account
        at = str(folder(n))
        files += [at] if n not in (own, MAIN) else [os.path.join(at, x) for x in OWN]
        files += [user_file(MAIN, st)] if n == MAIN else []
    deny = []
    for p in dict.fromkeys(q for f in files for q in both(f)):
        deny += [f"{t}({r}{s})" for r in _rule_paths(p) for t in ("Read", "Edit", "Write") for s in ("", "/**")]
        home = _home_form(p)
        bash += [p] + ([home, "$HOME" + home[1:]] if home else [])
    if own != MAIN:                                             # the conversations by this account's own path (`relay_rules`)
        deny += [f"{t}({r}/**/*.jsonl)" for r in _rule_paths(str(folder(own) / "projects")) for t in ("Edit", "Write")]
    deny += [f"Bash(*{p}*)" for p in dict.fromkeys(bash)]
    old = settings.get("permissions") or {}
    return dict(settings, permissions=dict(old, deny=list(dict.fromkeys(list(old.get("deny") or []) + deny))))


def sign_in(name):
    """The command Ve signs `name` in with."""
    home, st = os.path.expanduser("~"), state()
    if name == MAIN and not (st and st["main"]["set"]):
        return f"env -u {VAR} claude auth login"
    at = str(folder(name))
    return f"{VAR}={'~' + at[len(home):] if at.startswith(home + os.sep) else at} claude auth login"
