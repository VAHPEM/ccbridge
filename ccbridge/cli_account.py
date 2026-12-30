# -*- coding: utf-8 -*-
"""CLI: `account list|add|use|remove` (which Claude account a repository uses: `accounts`) and the login rows of `doctor`.

`add`, `use` and `remove` are for a person in a plain shell alone (`only_ve`), who types a name again on a terminal. ccbridge never signs in or
out, never answers a question of Claude Code's and never opens a login: it prints the commands. `list` is free; the email of an account is
shown to that person's shell only."""
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit

from . import accountlimit, accounts, config, orch_ident, proctree, repoid
from .cli_base import UsageError
from .orch_base import OrchestratorError, refuse_inside_worker

SECRET_WORD = re.compile(r"key|token|secret|pass|auth|credential|header", re.I)
OPTION = re.compile(r"-[A-Za-z]|--[a-z]{1,16}(?:-[a-z]{1,16}){0,4}")
PACKAGE = re.compile(r"(?:@[a-z0-9][a-z0-9._-]{0,40}/)?[a-z0-9][a-z0-9._-]{0,60}(?:@[a-z0-9^~.-]{1,20})?")
NOTICE = "Chrome notice: "
RUNNERS = ("npx", "bunx", "pnpx", "uvx")
BEFORE_PACKAGE = ("-y", "--yes", "-q", "--quiet", "--package", "--from")


# --- who ----------------------------------------------------------------------------------------------------------------
def only_ve():
    """Refused for everybody but a person in a plain shell: `refuse_inside_worker` lets every pane pass, this does not."""
    refuse_inside_worker()
    me, _repo, src = orch_ident.whoami()
    if src != "unknown" or me != orch_ident.UNKNOWN or orch_ident._workerish() or orch_ident.worker_above():
        raise OrchestratorError("refused: only Ve changes the Claude accounts, in a plain shell outside the panes")


def _is_ve():
    try:
        only_ve()
    except OrchestratorError:
        return False
    return True


def confirm(word, what):
    """`word` typed again on a terminal, else refused."""
    if not sys.stdin.isatty():
        raise OrchestratorError("refused: this asks for a word typed on a terminal, and there is none")
    print(what)
    try:
        said = input(f"Type {word} to go on: ")
    except EOFError:
        said = ""
    if said.strip() != word:
        raise OrchestratorError("refused: not confirmed, nothing was changed")


def _name(name):
    if not accounts.valid_name(name):
        raise UsageError(f"an account's name is 1 to {accounts.NAME_MAX} small letters, digits and single dashes between them")
    return name


def _repo(path):
    real = os.path.realpath(os.path.expanduser(path or os.getcwd()))
    if not os.path.isdir(real):
        raise UsageError(f"{real} is no folder")
    return repoid.top(real)


# --- list ---------------------------------------------------------------------------------------------------------------
def _clean(text, n=80):
    return "".join(c for c in str(text) if c.isprintable())[:n]


def look(name, st, repos, email=False):
    """What `list` says of an account: names, paths and what is missing. Whether there is a login file is asked, never what is in it."""
    out = {"name": name, "folder": str(accounts.folder(name)), "default": bool(st) and st["default"] == name, "repos": repos, "missing": []}
    try:
        accounts.ready(name)
    except accounts.AccountError as e:
        return dict(out, missing=[str(e)])
    if not os.path.lexists(os.path.join(out["folder"], accounts.OWN[0])):
        out["missing"].append(f"sign-in: {accounts.sign_in(name)}")
    try:
        with open(accounts.user_file(name), encoding="utf-8") as fh:
            own = json.load(fh)
        own = own if isinstance(own, dict) else {}
    except (OSError, ValueError, RecursionError):
        own = {}
    if own.get("hasCompletedOnboarding") is not True:
        out["missing"].append(f"setup: start claude once ({_start(name)})")
    elif name != accounts.MAIN and config.load()["term_chrome"] and own.get("hasCompletedClaudeInChromeOnboarding") is not True:
        out["missing"].append(f"{NOTICE}start claude once and press Enter at it ({chrome(name)})")
    rows = own.get("projects") if isinstance(own.get("projects"), dict) else {}
    out["missing"] += [f"trust of {r}: start claude there once" for r in repos
                       if not (isinstance(rows.get(r), dict) and rows[r].get("hasTrustDialogAccepted") is True)]
    who = own.get("oauthAccount")
    if email and isinstance(who, dict) and isinstance(who.get("emailAddress"), str):
        out["email"] = _clean(who["emailAddress"])
    return out


def _start(name):
    return accounts.sign_in(name).replace(" auth login", "")


def chrome(name):
    """The command that shows Claude Code's one-time notice about Chrome: a pane, which starts with `--chrome`, would stand at it unseen."""
    return f"{_start(name)} --chrome"


def token_places():
    """Where a sign-in token is set that every folder would use; its value is never kept."""
    out = ["the environment"] if os.environ.get(accounts.TOKEN) else []
    for n in ("settings.json", "settings.local.json"):
        p = accounts.main_dir() / n
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(d, dict) and isinstance(d.get("env"), dict) and d["env"].get(accounts.TOKEN):
            out.append(str(p))
    return out


def _repos_of(st):
    """{account: [first folder that is still there (else the first) of each repository that chose it]}"""
    out, table = {}, repoid.table()
    for rid, name in st["repos"].items() if st else ():
        paths = table.clones(table.rows[rid]) if rid in table.rows else []
        paths = [p for p in paths if os.path.isdir(p)] or paths
        name = name if isinstance(name, str) else f"(a wrong value: {json.dumps(name)})"
        out.setdefault(name, []).append(paths[0] if paths else f"(a repository not on the list: {_clean(rid, 40)})")
    return {k: sorted(v) for k, v in out.items()}


def cmd_list(args):
    st, ve = accounts.state(), _is_ve()
    repos = _repos_of(st)
    rows = [look(n, st, repos.get(n, []), ve) for n in accounts.names(st)]
    tokens = token_places() if accounts.several(st) else []
    unknown = {n: r for n, r in repos.items() if n not in accounts.names(st)}
    if getattr(args, "json", False):
        print(json.dumps({"accounts": rows, "token_in": tokens, "unknown": unknown}, ensure_ascii=False))
        return 0
    if st is None:
        print("one Claude account, main; `ccbridge account add NAME` adds another")
    for r in rows:
        print(f"{r['name']}{' (default for new repositories)' if r['default'] else ''}{' · ' + r['email'] if r.get('email') else ''} · {r['folder']}")
        for p in r["repos"]:
            print(f"  used by {p}")
        for m in r["missing"]:
            print(f"  missing: {m}")
    for n, r in unknown.items():
        print(f"no account {_clean(n)!r}, but chosen by {', '.join(r)}: nothing starts there")
    for p in tokens:
        print(f"{accounts.TOKEN} is set in {p}: it would sign in every account as the same one; take it out")
    return 0


# --- add ----------------------------------------------------------------------------------------------------------------
def _odd(text):
    """A long run of letters and digits: it may be a key."""
    return any(re.search("[0-9]", run) for run in re.findall(r"[A-Za-z0-9_+-]{20,}", text)) or bool(re.search(r"[A-Za-z0-9+]{24,}", text))


def _url(text):
    """-> (what may be shown of a URL, whether something is left out): the scheme and the host; a path may hold a key."""
    try:
        u = urlsplit(text)
        port = f":{u.port}" if u.port else ""
    except ValueError:
        return "<url>", True
    host = u.hostname or ""
    if u.scheme not in ("http", "https", "ws", "wss") or not re.fullmatch(r"[a-z0-9.-]+", host) or any(_odd(x) or len(x) > 24 for x in host.split(".")):
        return "<url>", True
    more = "@" in u.netloc or u.path not in ("", "/") or u.query or u.fragment or "?" in text or "#" in text
    return f"{u.scheme}://{host}{port}{'/<url path>' if more else u.path}", bool(more)


def _args(command, args):
    """An MCP server's arguments -> (what may be shown, [what was left out]): plain options, and the package a package runner starts. Any other
    word may be a key, also a short one."""
    out, left, hide = [], [], False
    package = os.path.basename(command) in RUNNERS              # the next word that is no option is the package's name
    for i, a in enumerate(map(str, args)):
        word, eq, _value = a.partition("=")
        if OPTION.fullmatch(word) and not hide:
            out.append(f"{word}=<argument {i + 1}>" if eq else a)
            left += [f"argument {i + 1} ({word})"] if eq else []
            hide = not eq and bool(SECRET_WORD.search(word))
            package = package and a in BEFORE_PACKAGE
            continue
        shown = package and not hide and PACKAGE.fullmatch(a) and not _odd(a)
        out.append(a if shown else f"<argument {i + 1}>")
        left += [] if shown else [f"argument {i + 1}"]
        package = hide = False
    return out, left


def _masked(entry):
    """An MCP server's entry, only what is known to be harmless in it -> (entry, [what was left out])."""
    out, left = {}, []
    for k, v in entry.items():
        if k in ("env", "headers") and isinstance(v, dict):
            out[k] = {n: f"<{n}>" for n in v}
            left += [f"{k} {n}" for n in v]
        elif k == "args" and isinstance(v, list):
            out[k], gone = _args(str(entry.get("command") or ""), v)
            left += gone
        elif k == "url" and isinstance(v, str):
            out[k], gone = _url(v)
            left += ["url path" if out[k] != "<url>" else "url"] if gone else []
        elif k == "type" and isinstance(v, str) and re.fullmatch(r"[a-z-]{1,20}", v):
            out[k] = v
        elif k == "command" and isinstance(v, str):
            plain = re.fullmatch(r"[\w./+~@-]+", v) and not _odd(v)
            out[k] = v if plain else "<command>"
            left += [] if plain else ["command"]
        else:                           # a field this does not know: named, not shown
            left.append(str(k))
    return out, left


def mcp_lines(name):
    """The commands that register main's user-scope MCP servers in the account `name` too."""
    import shlex
    servers, out = accounts.user_config().get("mcpServers"), []
    for n, e in (servers if isinstance(servers, dict) else {}).items():
        if isinstance(e, dict):
            entry, left = _masked(e)
            out.append(f"  {_start(name)} mcp add-json --scope user {shlex.quote(_clean(n))} {shlex.quote(json.dumps(entry))}"
                       + (f"\n    left out, may be keys: {', '.join(map(_clean, left))}" if left else ""))
    return out


def _make(name):
    """The folder with its links. One that an interrupted `add` left is used again: it holds links of `LINKED` into main's folder only."""
    at = accounts.accounts_dir() / name
    accounts.accounts_dir().mkdir(mode=0o700, exist_ok=True)
    try:
        at.mkdir(mode=0o700)
    except FileExistsError:
        main = accounts.folder()
        if at.is_symlink() or not at.is_dir() or not all(
                p.name in accounts.LINKED and p.is_symlink() and os.readlink(p) == str(main / p.name) for p in at.iterdir()):
            raise OrchestratorError(f"refused: {at} is there already and holds more than links into main's folder") from None
    os.chmod(at, 0o700)


def cmd_add(args):
    only_ve()
    name = _name(args.name)
    if not proctree._linux():
        raise OrchestratorError("refused: a second Claude account is for Linux only")
    st, at = accounts.state(), os.environ.get(accounts.VAR) or None
    if name in accounts.names(st):
        raise UsageError(f"the account {name} is there already")
    if st is None and at and not os.path.isabs(at):
        raise OrchestratorError(f"refused: {accounts.VAR} is {at!r}, which is not a full path")
    main = accounts.main_dir()
    if not main.is_dir():
        raise OrchestratorError(f"refused: main's folder {main} is not there")
    confirm(name, f"A second Claude account {name}. The account you use today is called main from now on: {main}"
            + ("" if st else f" ({accounts.VAR} {'= ' + at if at else 'is not set'} here; panes and jobs on main get the same)."))
    new = {"version": accounts.VERSION, "main": {"set": at}, "accounts": {}, "default": accounts.MAIN, "repos": {}, "talks": {}}
    with accounts.changing(new):        # first alone: a folder without a state would stop every start
        pass
    with accounts.changing() as st:
        if name in st["accounts"]:
            raise UsageError(f"the account {name} is there already")
        (main / "projects").mkdir(mode=0o700, exist_ok=True)
        _make(name)
        st["accounts"][name] = {"added": int(time.time()), "id": secrets.token_hex(8)}
    accounts.ready(name)
    notice = f"  3. once more for its notice about Chrome, press Enter at it: {chrome(name)}\n" if config.load()["term_chrome"] else ""
    print(f"account {name}: {accounts.folder(name)}\nYour steps, once:\n  1. sign in: {accounts.sign_in(name)}\n"
          f"  2. setup: {_start(name)}\n{notice}  {4 if notice else 3}. in each repository "
          "that is to use it: start claude the same way and answer whether you trust the folder")
    lines = mcp_lines(name)
    if lines:
        print("Your MCP servers are registered per account. For the same ones:\n" + "\n".join(lines))
    print(f"Then: ccbridge account use {name} --repo PATH")
    for p in token_places():
        print(f"{accounts.TOKEN} is set in {p}: it would sign in every account as the same one; take it out")
    return 0


# --- use, remove -----------------------------------------------------------------------------------------------------------
def _known():
    """The ids of the repositories ccbridge knows."""
    from . import termrepos
    return set(repoid.table().rows) | {accounts.key(r["path"]) for r in termrepos.registered() if isinstance(r, dict) and r.get("path")}


def cmd_use(args):
    only_ve()
    name = _name(args.name)
    if args.default and args.repo:
        raise UsageError("--default or --repo, not both")
    accounts.folder(name)
    accounts.ready(name)
    if args.default:
        confirm(name, f"New repositories will use the Claude account {name}; those ccbridge knows keep theirs.")
        known = _known()
        with accounts.changing() as st:
            _there(st, name)
            for rid in known:
                st["repos"].setdefault(rid, st["default"])
            st["default"] = name
        print(f"new repositories use {name}")
        return 0
    repo, cfg = _repo(args.repo), config.load()
    seen, said = accountlimit.offer(cfg, repo, name)
    confirm(name, f"{repo} will use the Claude account {name}.{said}")
    for line in switch(cfg, repo, name, seen):
        print(line)
    return 0


def switch(cfg, repo, name, seen, ident=None):
    """The change itself, for this command and the app (`webterm_accounts`), which have asked Ve before: `repo` uses `name`, then the waiting jobs
    `seen` are freed. Yields what was done; once the first line is there the choice is written. `ident`: the id of the account Ve was shown."""
    rid = repoid.meet(repo)
    with accounts.changing() as st:
        _there(st, name)
        if ident not in (None, accounts.ident(name)):
            raise OrchestratorError(f"the account {name} is another one than the one you were shown")
        st["repos"][rid] = name
    yield f"{repo} uses {name} from its next start on; what runs now ends on the account it has"
    yield from (f"  missing: {m}" for m in look(name, accounts.state(), [repo])["missing"])
    yield from accountlimit.free(repo, cfg, seen)


def _there(st, name):
    if name not in accounts.names(st):
        raise UsageError(f"there is no account {name}")


def _running(name):
    """What runs on the account now: a job, a pane by its own word, or a pane that is just starting (on which account is not known yet)."""
    from . import boardrows, jobs, termsess
    for j in jobs.all_jobs():
        if j.meta.get("account") == name and j.status() in jobs.ACTIVE:
            return f"{'a job' if j.id in boardrows.away_jobs() else f'job {j.id}'} runs on {name}"
    for p in sorted(termsess.term_dir().glob("*/lock")):    # held through a whole start; before the look at what runs: a start may end now
        try:
            with open(p, "rb") as fh:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return "a pane is starting or stopping now, try again in a moment"
        except FileNotFoundError:
            continue
    for d in sorted(termsess.term_dir().glob("*/started.json")):
        try:
            rec = json.loads(d.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("account") == name and termsess.status(rec["key"], rec["pane"])["state"] == "running":
            return f"pane {rec['pane']} of {rec.get('repo')} runs on {name}"
    return None


def cmd_remove(args):
    from . import resources, termdelete
    only_ve()
    name = _name(args.name)
    if name == accounts.MAIN:
        raise UsageError("main stays")
    at = accounts.folder(name)

    def check(st):
        _there(st, name)
        users = _repos_of(st).get(name)
        if users or st["default"] == name:
            raise OrchestratorError(f"refused: {name} is used by {', '.join(users) if users else 'new repositories (the default)'}: choose another first")
        busy = _running(name)
        if busy:
            raise OrchestratorError(f"refused: {busy}")
        if os.path.islink(at / accounts.OWN[0]):        # signing out there would be main's sign-out, or whose it is
            raise OrchestratorError(f"refused: the login {at / accounts.OWN[0]} is a link to another one: take the link away first")
        if os.path.lexists(at / accounts.OWN[0]):       # else a login would lie in the Trash
            raise OrchestratorError(f"refused: {name} is signed in. Sign out first: {accounts.sign_in(name).replace('login', 'logout')}")
    check(accounts.state())
    confirm(name, f"The Claude account {name} goes; its folder moves to the Trash. The conversations stay, they are main's.")
    with resources.lock(), accounts.changing() as st:       # no job starts on it meanwhile
        check(st)
        del st["accounts"][name]
    if os.path.lexists(at):
        print(f"{at} is in the Trash: {termdelete.trash(str(at))}")
    print(f"account {name} removed")
    return 0


# --- doctor -------------------------------------------------------------------------------------------------------------------
def doctor_rows(claude, row, linux):
    """One login row per account; without a second one the row there always was."""
    try:
        st = accounts.state()
    except accounts.AccountError as e:
        return row("FAIL", "accounts", str(e))
    for name in accounts.names(st):
        what = f"login {name}" if accounts.several(st) else "login"
        try:
            accounts.ready(name) if accounts.several(st) else None
            a = subprocess.run([claude, "auth", "status"], capture_output=True, text=True, timeout=30, env=accounts.env_for(name)).stdout
        except accounts.AccountError as e:
            row("FAIL", what, str(e))
            continue
        except (OSError, subprocess.SubprocessError) as e:
            if not accounts.several(st):
                raise                   # as before: doctor's row of the program
            row("FAIL", what, type(e).__name__)
            continue
        try:
            d = json.loads(a)
            fix = accounts.sign_in(name) if accounts.several(st) else "claude auth login"
            row("OK" if d.get("loggedIn") else "FAIL", what,
                f"{d.get('authMethod')} · {d.get('subscriptionType') or ''} · expires {d.get('loginExpiresAt')}"
                + (f": {fix}" if linux and not d.get("loggedIn") else ""))
        except (ValueError, AttributeError):
            row("WARN", what, "could not read `claude auth status`")


def add_parser(sub):
    p = sub.add_parser("account", help="Claude accounts per repository: list, add, use, remove (all but list: Ve's plain shell)")
    s = p.add_subparsers(dest="account_cmd", required=True)
    r = s.add_parser("list", help="each account, the repositories that use it and what is missing")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_list)
    r = s.add_parser("add", help="make the folder of another account and print the steps that are yours (sign-in, setup, trust)")
    r.add_argument("name")
    r.set_defaults(fn=cmd_add)
    r = s.add_parser("use", help="the account a repository uses from its next start on")
    r.add_argument("name")
    r.add_argument("--repo", metavar="PATH", help="default: the current folder's")
    r.add_argument("--default", action="store_true", help="for repositories ccbridge has not seen yet")
    r.set_defaults(fn=cmd_use)
    r = s.add_parser("remove", help="take away an account nothing uses, once it is signed out")
    r.add_argument("name")
    r.set_defaults(fn=cmd_remove)
