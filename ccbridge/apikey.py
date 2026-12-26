# -*- coding: utf-8 -*-
"""The Anthropic API key on Linux, and `ccbridge apikey set|status|remove` (Ve, 25 Dec 2026).

The key lies encrypted in `<CCBRIDGE_HOME>/ccbridge-anthropic-api.cred` (0600), made by `systemd-creds --user
--name=ccbridge-anthropic-api` (systemd 256 and newer): bound to this machine, this user and that name, with no login
keyring and no administrator rights. Without such a systemd-creds nothing is stored and jobs use the subscription:
never a plain file. On macOS the login Keychain keeps the key (`billing`).

The key goes to and from systemd-creds by its standard input and output only: never in argv, an environment, a file, a
log or an error text. An API job's Claude Code gets `helper()`, the decrypt command, as its `apiKeyHelper` and runs it
itself (`billing.key_helper`). `deny_bash` / `paths` are what a worker is refused (`worker_sandbox`): by command text,
so best effort; a process of the same user can always decrypt. Why not secret-tool or pass: both need an unlocked
keyring or an agent, which a machine without a desktop login does not have."""
import os
import re
import shlex
import shutil
import subprocess
import sys

from . import config, store_freeze

NAME = "ccbridge-anthropic-api"
CREDS = "/usr/bin/systemd-creds"
TEST_CREDS = "CCBRIDGE_TEST_CREDS"      # test seam: a fake `systemd-creds` (tests never use the real one)
SINCE = 256                             # the first systemd with `systemd-creds --user`
LOOKS = re.compile(r"sk-ant-(?:api|usr|svc)\d{0,4}-[A-Za-z0-9_-]{16,400}")  # no login token, no admin key: neither is for a job
SET = "`ccbridge apikey set` in your own terminal"


def path():
    return os.path.abspath(str(config.home() / f"{NAME}.cred"))


def stamp():
    """Which file holds the key now: another value after each `store`, whatever the clock does. None: there is none."""
    try:
        st = os.stat(path())
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns


def paths():
    """The encrypted file and its real path."""
    return list(dict.fromkeys((path(), os.path.realpath(path()))))


def deny_bash():
    """Texts no worker's Bash command may hold (`*` anywhere). The file's name holds NAME, so its path is covered."""
    return (NAME, "systemd-creds*decrypt", "io.systemd.Credentials")


def tool():
    """The systemd-creds to call: a fixed path first, so that no PATH chooses it."""
    own = os.environ.get(TEST_CREDS)
    return own or (CREDS if os.access(CREDS, os.X_OK) else shutil.which("systemd-creds") or CREDS)


def trouble():
    """Why this machine cannot keep the key, in one sentence, or ""."""
    try:
        r = subprocess.run([tool(), "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        m = re.match(r"systemd (\d+)", r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        m = None
    if not m:
        return f"no working systemd-creds here (systemd {SINCE} or newer has it), so jobs use the subscription"
    if int(m.group(1)) < SINCE:
        return f"systemd {m.group(1)} is too old to keep the key ({SINCE} or newer is needed), so jobs use the subscription"
    return ""


def _argv(op, src):
    return [tool(), "--user", f"--name={NAME}", op, src, "-"]


def _creds(op, src, text=None, timeout=30):
    """systemd-creds' output, None when it failed. Its error text is dropped: nothing of a key can come through it."""
    how = {"stdin": subprocess.DEVNULL} if text is None else {"input": text}
    try:
        r = subprocess.run(_argv(op, src), capture_output=True, text=True, timeout=timeout, **how)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return r.stdout if r.returncode == 0 else None


def read(timeout=10):
    """The key, None without a readable one. Never logged, never raised with."""
    if not os.path.isfile(path()):
        return None
    key = (_creds("decrypt", path(), timeout=timeout) or "").strip()
    return key if LOOKS.fullmatch(key) else None


def helper():
    """The command that prints the key, for Claude Code's `apiKeyHelper` (never the key)."""
    return " ".join(shlex.quote(a) for a in _argv("decrypt", path()))


def state():
    """(a readable key is stored, one sentence without any part of it)."""
    if why := trouble():
        return False, why
    if not os.path.isfile(path()):
        return False, f"no key stored: {SET}"
    if read() is None:
        return False, f"a key is stored but cannot be read (another machine's or user's?): {SET}"
    return True, "a key is stored and readable"


def wrong(value):
    """Why `value` is no key to store, or "". Never repeats it."""
    if not value:
        return "the value is empty"
    if any(c.isspace() for c in value):
        return "the value has spaces or line breaks"
    return "" if LOOKS.fullmatch(value) else "the value does not look like an Anthropic API key (sk-ant-api..., sk-ant-usr... or sk-ant-svc...)"


def store(value):
    """Encrypt `value` into `path()`, atomically, once the encrypted text was read back. Raises without the value."""
    from .orchestrator import OperationFailed, OrchestratorError
    if why := wrong(value):
        raise OrchestratorError(f"refused: {why}; nothing was stored")
    if why := trouble():
        raise OperationFailed(f"nothing was stored: {why}")
    blob = _creds("encrypt", "-", value)
    if not blob or value in blob or _creds("decrypt", "-", blob) != value:
        raise OperationFailed("nothing was stored: systemd-creds could not encrypt the key and read it back")
    config.home().mkdir(parents=True, exist_ok=True)
    tmp = f"{path()}.{os.getpid()}.tmp"
    with store_freeze.write(path()):
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(blob)
            os.replace(tmp, path())
        except OSError:
            if os.path.lexists(tmp):
                os.unlink(tmp)
            raise


# --- the command -------------------------------------------------------------------------------------------------
def _ask():
    """The key from a hidden prompt, or from standard input when that is no terminal (one line end at its end is fine)."""
    if not sys.stdin.isatty():
        return re.sub(r"\r?\n\Z", "", sys.stdin.read(4096))
    import getpass
    import warnings
    from .orchestrator import OperationFailed
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)      # it would show what is typed: rather no prompt
        try:
            return getpass.getpass("Anthropic API key (not shown): ")
        except (getpass.GetPassWarning, EOFError):
            raise OperationFailed("nothing was stored: no hidden prompt here") from None


def cmd_apikey(args):
    from . import api_rest, billing
    from .orchestrator import OrchestratorError, refuse_inside_worker
    refuse_inside_worker()
    mac = billing.keychain()
    if args.op == "status":
        if mac:
            ok = billing.key_present()
            line = "a key is in the Keychain" if ok else f"no key in the Keychain: {billing.STORE_CMD}"
        else:
            ok, line = state()
        print("\n".join(filter(None, (f"API key: {line}", api_rest.line()))))
        return 0 if ok else 1
    if mac:
        do = billing.STORE_CMD if args.op == "set" else f"security delete-generic-password -s {NAME}"
        raise OrchestratorError(f"on macOS the Keychain keeps the key: {do}")
    if args.op == "set":
        if why := trouble():                # before anybody types a key
            raise OrchestratorError(f"nothing was stored: {why}")
        store_freeze.look()                 # an import under way refuses it: also before
        store(_ask())
        api_rest.over()                     # what the API said was about the key before
        print("API key: stored, encrypted for this user on this machine (jobs use it with `ccbridge config api_billing=true`)")
        return 0
    try:
        with store_freeze.write(path()):
            os.unlink(path())
        print("API key: removed; jobs use the subscription")
    except FileNotFoundError:
        print("API key: none was stored")
    return 0


def add_parser(sub):
    p = sub.add_parser("apikey", help="the Anthropic API key of API-billed jobs: set (hidden prompt, or standard input), "
                       "status (stored or not, never the key), remove; Linux: encrypted by systemd-creds, macOS: Keychain")
    p.add_argument("op", choices=("set", "status", "remove"))
    p.set_defaults(fn=cmd_apikey)
