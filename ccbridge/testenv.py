# -*- coding: utf-8 -*-
"""`ccbridge test`: a product's tests in a container that ccbridge starts, so that a worker needs no Docker (whoever
controls Docker has nearly full rights on the machine). Linux only.

The setup (`tests/container/env.json`, `Dockerfile`, the files env.json names as `inputs`) is read from the git objects of
the main branch, never from the tree under test; `env_from_tree` takes the tree's, out of the snapshot. The container has
no network, a read-only root, no capability, not root, and gets the tree as a filtered copy (testenv_files.py).

It always ends: by its own clock; when this process is gone (it holds the container's stdin, and the script inside kills
everything at its end, so a SIGKILL here is enough); by `docker rm -f` at a timeout or a signal. What is left all the same
carries its owner's pid and start time and goes once that owner is gone (`sweep`). State: `~/.ccbridge/testenv/`."""
import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from . import config, demo_room, proctree, repoid, testenv_files as files
from .testenv_setup import (DOCKERFILE, ENV_JSON, ENV_MAX, FOLDER, REFUSED, TIMEOUT, USAGE, Setup, SetupError, differs, doctor_rows,
                            locate, main_commit, parse, run_git, say, tell)  # noqa: F401 - doctor_rows: called here

LABEL, REPO_LABEL, OWNER_LABEL = "ccbridge.test", "ccbridge.test.repo", "ccbridge.test.owner"
IMAGE_LABEL = "ccbridge.test.image"         # the image's own: a container started from it by hand carries it too
REMOVE = ("rm", "-f", "-v")                 # -v: an anonymous volume carries no label, nobody would find it later
KEEP_DAYS = 14
BUILD_S, CALL_S, GRACE_S = 3600, 20, 30     # a build; a short docker call; the container's own clock runs this much longer
LEFT_SHOWN = 50                             # names of left-out files in the output
SIZE = "2g"                                 # each tmpfs; what lies there counts as the container's memory
PROXIES = tuple(v for n in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY") for v in (n, n.lower()))

# In the container. Its stdin ends with the ccbridge that started it: then everything here is killed. The tests get none.
# The watcher's parent ends at once (--init adopts it): the test command, which takes this shell's place, has no child.
INSIDE = """exec 3<&0 </dev/null
( (read -r _ <&3; kill -KILL -1) & )
exec 3<&-
set -e
umask 022
mkdir "$HOME" /ccb/src
cp -RP /ccb-src/. /ccb/src/
cd /ccb/src
if command -v git >/dev/null 2>&1; then git update-index -q --refresh || :; fi
exec "$@"
"""


class Stopped(BaseException):
    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def state_dir():
    d = config.home() / "testenv"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


# --- docker ---------------------------------------------------------------------------------------------------------------
def _docker(*args):
    """One short docker call -> its CompletedProcess; one that hangs or cannot start counts as failed."""
    try:
        return subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, errors="replace", timeout=CALL_S, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 1, "", type(e).__name__)


def docker_problem():
    """Why Docker cannot be used now, or ""."""
    if not shutil.which("docker"):
        return "docker is not installed (not on PATH)"
    p = _docker("version", "--format", "{{.Server.Version}}")
    if p.returncode:
        return "docker does not answer: " + ((p.stderr.strip().splitlines() or ["no daemon"])[-1][:200])
    return ""


def started(pid):
    """The start time of a process in clock ticks since the boot; "" when it is gone (a zombie is), None when unknown."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            rest = fh.read().rpartition(b")")[2].split()
        return "" if rest[0] in (b"Z", b"X") else rest[19].decode()
    except (OSError, IndexError):
        pass
    try:
        proctree.probe(pid)
    except ProcessLookupError:
        return ""
    except OSError:
        pass
    return None


def gone(owner):
    """Is the process `<pid>:<start>` surely over? What cannot be read is not."""
    m = re.fullmatch(r"([1-9][0-9]*):([0-9]+)", owner or "")
    now = started(int(m.group(1))) if m else None
    return now is not None and now != m.group(2)


def sweep(dry_run=False):
    """Remove the containers and snapshots whose owner is gone -> one line for each."""
    out = []
    p = _docker("ps", "-a", "--no-trunc", "--filter", f"label={LABEL}", "--format",
                '{{.ID}}\t{{.Label "%s"}}\t{{.Label "%s"}}' % (OWNER_LABEL, REPO_LABEL))
    for line in p.stdout.splitlines() if p.returncode == 0 else ():
        ident, owner, repo = (line.split("\t") + ["", ""])[:3]
        owner, at, space = owner.partition("@")         # another pid namespace's: its pids say nothing here
        if ident and at + space == proctree.pid_space() and gone(owner) and (dry_run or _docker(*REMOVE, ident).returncode == 0):
            out.append(f"{'would remove' if dry_run else 'removed'} the test container {ident[:12]} of {repo}: its run is gone")
    return out + folders(dry_run)


def folders(dry_run=False):
    """`sweep`'s part without Docker: snapshots, sockets and demonstrations' folders (`demo_room`) whose owner is gone."""
    out, home = [], config.home()
    for d in sorted((home / "testenv").glob("run-*-*-*")) + sorted(home.glob("testsock-*-*-*")) + sorted(home.glob("demo/*-*-*-*")):
        kind, owner = d.name.split("-", 1)              # <kind>-<owner's pid>-<its start>-x
        if gone(owner.rpartition("-")[0].replace("-", ":")):
            if not dry_run:
                demo_room.drop(str(d))
            what = {"run": "test snapshot", "testsock": "test socket"}.get(kind, "demonstration folder")
            out.append(f"{'would remove' if dry_run else 'removed'} the {what} {d.name}: its run is gone")
    return out


def cleanup(dry_run=False):
    """`ccbridge cleanup`'s part; Docker is not asked where this feature never ran."""
    if not (config.home() / "testenv").is_dir():
        return folders(dry_run)
    why = docker_problem()
    return folders(dry_run) + [f"containers of `ccbridge test` not looked at: {why}"] if why else sweep(dry_run)


def _used(tag):
    """The file whose time is the image's last use."""
    d = state_dir() / "used"
    d.mkdir(exist_ok=True, mode=0o700)
    return d / tag.replace(":", "@")


def drop_old(name, keep):
    """Remove the repo's images that no run used for KEEP_DAYS. One without a record gets one now."""
    p = _docker("image", "ls", "--filter", f"label={IMAGE_LABEL}={name}", "--format", "{{.Repository}}:{{.Tag}}")
    for tag in p.stdout.split() if p.returncode == 0 else ():
        if tag == keep or not re.fullmatch(r"ccb-test-[a-z0-9-]+:[0-9a-f]+", tag):
            continue
        rec = _used(tag)
        if not rec.exists():
            rec.touch()
        elif time.time() - rec.stat().st_mtime > KEEP_DAYS * 86400 and _docker("image", "rm", tag).returncode == 0:
            rec.unlink()


@contextlib.contextmanager
def _build_lock(name):
    with open(str(state_dir() / f"build-{name}.lock"), "w") as fh:
        end, told = time.monotonic() + BUILD_S, False
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise SetupError("busy: another run still builds this repository's image") from None
                if not told:
                    say("another run builds this repository's image: waiting for it")
                told = True
                time.sleep(0.2)
        yield


def _client_has_proxies():
    """Does the docker client's own config name proxies? The build does not get them (a password may be in there)."""
    try:
        d = os.environ.get("DOCKER_CONFIG") or os.path.expanduser("~/.docker")
        return bool(json.loads(Path(d, "config.json").read_text(encoding="utf-8")).get("proxies"))
    except (OSError, ValueError, AttributeError):
        return False


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "repo"


def image_tag(name, setup):
    return f"ccb-test-{slug(name)}:{setup.hash}"


def image(name, setup):
    """The setup's image, built when it is not there -> its tag."""
    tag = image_tag(name, setup)
    _used(tag).touch()                          # before the look: nobody's clean-up takes it now
    if _docker("image", "inspect", tag).returncode == 0:
        return tag
    with _build_lock(slug(name)):
        if _docker("image", "inspect", tag).returncode == 0:
            return tag
        drop_old(name, tag)
        log = state_dir() / f"build-{slug(name)}.log"
        say(f"building the image {tag} (output: {log})")
        with tempfile.TemporaryFile() as context, open(str(log), "wb") as out:
            setup.context(context)
            context.seek(0)
            p = subprocess.Popen(["docker", "build", "--no-cache", "-t", tag, "--label", f"{IMAGE_LABEL}={name}",
                                  # as in run_args: the only build arguments, and they are empty. Docker's cache does not
                                  # look at them: a layer that another build made with the proxies would come back
                                  *(x for v in PROXIES for x in ("--build-arg", v + "=")), "-f", DOCKERFILE, "-"],
                                 stdin=context, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = p.wait(timeout=BUILD_S)
            except subprocess.TimeoutExpired:
                code = f"no end after {BUILD_S} s"
            finally:
                if p.poll() is None:            # a timeout, a signal: the build ends with its client
                    p.terminate()
                    try:
                        p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait()
        if code != 0:
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
            tell("\n".join(tail))
            raise SetupError(f"the image could not be built ({code if isinstance(code, str) else f'docker build: exit {code}'})"
                             + ("; the proxies of the docker client's config are not given to a build" if _client_has_proxies()
                                else ""))
    return tag


# --- one run ---------------------------------------------------------------------------------------------------------------
def snapshot(tree, stage, endings, names=()):
    """The tree's files in the new folder `stage`, a git repository of one commit -> [(path, why)] left out."""
    os.mkdir(stage, 0o755)
    c = files.Copy(tree, stage, endings, names)
    try:
        c.add(files.listed(tree))
        c.add(files.listed(tree, new=True), new=True)
    except files.TooBig as e:
        raise SetupError(f"refused: {e}") from None
    except subprocess.CalledProcessError as e:
        raise SetupError(f"git ls-files failed in {tree} (exit {e.returncode})") from None
    except subprocess.TimeoutExpired as e:
        raise SetupError(f"git ls-files did not end within {e.timeout} s in {tree}: is a .gitignore there a FIFO?") from None
    env = files.snapshot_env()
    for args in (["-c", "init.defaultBranch=main", "init", "-q", "--template="], ["config", "user.name", "tester"],
                 ["config", "user.email", "tester@localhost"], ["add", "-A", "-f"],
                 ["commit", "-q", "--allow-empty", "--no-verify", "-m", "snapshot"]):
        p = subprocess.run([*files.GIT, *args], cwd=stage, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=300)
        if p.returncode:
            raise SetupError(f"git {args[0]} failed in the snapshot: {p.stdout.decode('utf-8', 'replace')[-300:]}")
    os.chmod(stage, 0o755)                          # and git's own folder, whatever the umask here
    subprocess.run(["chmod", "-R", "a+rX", os.path.join(stage, ".git")], check=True)
    return c.left


def user():
    """UID:GID in the container: the caller's, never root."""
    uid, gid = os.getuid(), os.getgid()
    return f"{uid or 65534}:{gid or 65534}"


def volumes(tag):
    """The image's VOLUME folders. Each gets a tmpfs: Docker would make a volume, without a size limit, on the host's disk."""
    p = _docker("image", "inspect", tag, "--format", "{{json .Config.Volumes}}")
    try:
        got = sorted({os.path.normpath(v) for v in json.loads(p.stdout) or ()} - {"/tmp"})
    except (ValueError, TypeError):
        raise SetupError(f"docker does not tell the volumes of the image {tag}") from None
    for v in got:
        if not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", v) or v.split("/")[1] in ("ccb", "ccb-src"):
            raise SetupError(f"refused: the image has the VOLUME {files.shown(v)}")
    return got


def run_args(name, repo, owner, stage, tag, env, argv, over=()):
    """`over`: the image's folders that get a tmpfs of their own."""
    ids = user()
    own = "uid={},gid={}".format(*ids.split(":"))
    tmpfs = f"rw,exec,nosuid,nodev,size={SIZE},{own}"
    return ["run", "--rm", "--init", "--interactive", "--pull", "never", "--name", name,
            "--label", f"{LABEL}=1", "--label", f"{REPO_LABEL}={repo}", "--label", f"{OWNER_LABEL}={owner}{proctree.pid_space()}",
            "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "1024", "--shm-size", "256m", "--log-driver", "none",
            "--memory", env["memory"], "--memory-swap", env["memory"], "--cpus", str(env["cpus"]), "--user", ids,
            "--tmpfs", f"/ccb:{tmpfs},mode=0755", "--tmpfs", f"/tmp:{tmpfs},mode=1777",
            *(x for v in over for x in ("--tmpfs", f"{v}:{tmpfs},mode=0755")),
            "--mount", f"type=bind,source={stage},target=/ccb-src,readonly", "--workdir", "/", "--env", "HOME=/ccb/home",
            # the docker client puts the proxies of its own config (a password may be in there) into a container
            *(x for v in PROXIES for x in ("--env", v + "=")),
            "--entrypoint", "timeout", tag,
            "-s", "KILL", str(env["timeout"] + GRACE_S), "/bin/sh", "-c", INSIDE, "ccbridge-test", *argv]


def _remove(name, client):
    """End the container `name` for sure, also one the daemon is still creating: until its client ends, then once more."""
    end = time.monotonic() + 15
    while True:
        _docker(*REMOVE, name)
        if client is not None and client.poll() is None:
            if time.monotonic() < end:
                time.sleep(0.2)
                continue
            client.kill()
            client.wait()
        break
    for _ in range(10):                             # the client is gone, the daemon may not have finished
        p = _docker("ps", "-aq", "--filter", f"name=^/?{name}$")
        if p.returncode or not p.stdout.strip():
            return p.returncode == 0
        _docker(*REMOVE, name)
        time.sleep(0.3)
    return False


def _container(args, name, timeout):
    """Run it -> the exit code. The write end of its stdin stays here: the container ends when this process does."""
    client, over = None, False
    try:
        client = subprocess.Popen(["docker", *args], stdin=subprocess.PIPE, start_new_session=True)
        try:
            code = client.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise SetupError(f"stopped after {timeout} s (timeout in {ENV_JSON})", TIMEOUT) from None
        over = code not in (REFUSED,) and code >= 0
    finally:
        if not over:
            _ignore()                               # a second signal does not cut this off
            if not _remove(name, client):
                say(f"the container {name} may still be there; `ccbridge cleanup` removes it")
        if client is not None:
            client.stdin.close()
    if code == REFUSED or code < 0:
        raise SetupError("docker could not run the container, or the test command itself ended with 125" if code > 0
                           else f"the docker client was killed (signal {-code})")
    if code in (126, 127):
        say(f"exit {code}: a program is missing in the image (the test command's, or sh, cp, timeout)")
    elif code == 137:
        say(f"exit 137: killed; out of its {args[args.index('--memory') + 1]} memory? (memory in {ENV_JSON})")
    return code


SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def _ignore():
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)


@contextlib.contextmanager
def _signals():
    """A signal ends the run by Stopped, so every `finally` runs; one the caller ignores (nohup) stays ignored."""
    def stop(signum, _frame):
        _ignore()                                   # a second one now would skip the `finally` that the first has begun
        raise Stopped(signum)
    old = {s: signal.getsignal(s) for s in SIGNALS}
    try:
        for s, h in old.items():
            if h != signal.SIG_IGN:
                signal.signal(s, stop)
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h if h is not None else signal.SIG_DFL)


def run(path=None, argv=(), env_from_tree=False):
    """The whole command for a caller that may use Docker -> the exit code: the test command's own, else SetupError."""
    return stoppable(_run, path, list(argv), env_from_tree)


def stoppable(fn, *args):
    """`fn(*args)`; a signal ends it with every `finally` run -> its result, or 128 + the signal."""
    with _signals():
        try:
            return fn(*args)
        except Stopped as e:
            say(f"stopped by signal {e.signum}")
            return 128 + e.signum


def _run(path, argv, env_from_tree):
    tree, repo = locate(path)
    name = repoid.name(repo)
    if not repoid.listed(config.load()["test_env"], repo):
        raise SetupError(f"{name} is not in ccbridge's config test_env: no container for its tests", USAGE)
    commit = main_commit(repo)
    try:
        main = Setup(repo, commit, "on main")
    except SetupError:
        if not env_from_tree:
            raise
        main = None                                 # the tree brings the first one, or repairs main's
    why = docker_problem()
    if why:
        raise SetupError(why)
    sweep()
    return run_tree(tree, name, main, argv, env_from_tree)


def own_folder(kind, where=None):
    """-> (this process as an owner, a new folder of it, in the state folder or `where`; `sweep` removes it once we are gone)."""
    owner = f"{os.getpid()}:{started(os.getpid())}"
    return owner, tempfile.mkdtemp(prefix=f"{kind}-{owner.replace(':', '-')}-", dir=str(where or state_dir()))


def run_tree(tree, name, main, argv, env_from_tree=False, tag=None):
    """One run for the `tree` of repository `name` with main's setup. `tag`: its image is there already (a broker's)."""
    owner, work = own_folder("run")
    notes = []
    try:
        stage = os.path.join(work, "src")
        env = main.env if not env_from_tree else parse(files.read(tree, ENV_JSON, ENV_MAX), "in the tree")
        left = snapshot(tree, stage, env["new"], (ENV_JSON, DOCKERFILE))
        tip = run_git(stage, "rev-parse", "HEAD").decode().strip()
        if main is None or differs(main, stage, tip, tree, left):
            notes.append(f"the setup of this tree ({FOLDER}, inputs) is not main's; used: "
                         + ("the TREE's (--env-from-tree)" if env_from_tree else "main's"))
            say(notes[0])
        if left:                                    # last but one: the setup's line stays the last
            notes.insert(0, f"{len(left)} file(s) of the tree were left out:" + "".join(
                f"\n  {files.shown(p)} ({reason})" for p, reason in left[:LEFT_SHOWN])
                + (f"\n  and {len(left) - LEFT_SHOWN} more" if len(left) > LEFT_SHOWN else ""))
        setup = Setup(stage, tip, "in the tree", main) if env_from_tree else main
        tag = tag or image(name, setup)
        box = f"ccb-test-{slug(name)}-{os.getpid()}-{secrets.token_hex(4)}"
        args = run_args(box, name, owner, stage, tag, setup.env, setup.env["command"] + (argv or setup.env["default"]),
                        volumes(tag))
        return _container(args, box, setup.env["timeout"])
    except Stopped as e:
        notes.insert(0, f"stopped by signal {e.signum}")
        return 128 + e.signum
    except SetupError as e:
        notes.insert(0, str(e))
        return e.code
    finally:
        _ignore()
        shutil.rmtree(work, ignore_errors=True)
        for n in notes:
            say(n)
