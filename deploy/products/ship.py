"""What was merged into a product's main becomes an image that is scanned and pushed, and files that are checked. Called by products.sh.

    products.sh ship NAME [REPOSITORY] [--commit COMMIT] [--again]
    products.sh ship --all          every product that follows its main; what the timer runs
    products.sh ship --install      the timer, each minute        --uninstall   takes it away

docs/design/PRODUCTS-DEPLOY.md, section 2, has the steps. This is 1 to 6: NOTHING IS DEPLOYED yet, see `go_on`.
What comes from the repository was merged by somebody, but nothing here relies on its being well formed.
"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import scan
import sealed
from ship_timer import install, uninstall

HERE = Path(__file__).resolve().parent
SHARE = sealed.SHARE
NOTES, FOLLOWS, BUILDS = SHARE / "ship", SHARE / "follow", SHARE / "build"
DUMPS = os.environ.get("PRODUCTS_DUMPS") or "/backup/postgres/products"
ALERTS = os.environ.get("PRODUCTS_ALERTS") or "http://127.0.0.1:9093"
MAIN = "refs/heads/main"
HOLES = "deploy/holes.txt"             # the product's own exceptions for the scan

OTHER, USE, HELD, BUSY, HISTORY, FILES, BUILD, SCAN, CHECK = 1, 2, 40, 41, 42, 43, 44, 45, 46
# Codes of scan.py that say something about the image itself. The others (no network, no registry) may be gone in a minute.
IMAGE_IS_BAD = {scan.HOLES, scan.EXCEPTIONS, scan.BAD_REPORT, scan.NOTHING_SEEN}
LONGEST_WAIT = 600                     # s between two tries of something that may pass by itself
ALERT_HOURS = 3                        # an alert ends by itself after this, when nobody repeats it: longer than any build


class Stop(Exception):
    """why: one fixed sentence, it also goes to the phone. detail: words of other programs, only printed.
    lasting: the same commit fails the same way again, so only --again tries it once more."""

    def __init__(self, code, step, why, detail="", lasting=True, noted=True):
        super().__init__(why)
        self.code, self.step, self.why, self.detail, self.lasting, self.noted = code, step, why, detail, lasting, noted


def plain(text):                       # for the terminal: no control characters out of a repository
    return "".join(one if one.isprintable() or one == "\n" else "?" for one in str(text))


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def few(*names):
    """An environment with only these variables of the account, for programs that work on what was merged."""
    return {name: os.environ[name] for name in ("PATH", "HOME", "LANG") + names if name in os.environ}


def run(words, step, code, why, lasting=True, timeout=600, **more):
    """A program that must succeed; gives what it printed."""
    try:
        done = subprocess.run([str(word) for word in words], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, **more)
    except subprocess.TimeoutExpired:
        raise Stop(code, step, why, "no end after %d minutes" % (timeout // 60), lasting)
    except OSError as error:
        raise Stop(code, step, why, error, lasting=False)
    if done.returncode:
        raise Stop(code, step, why, scan.last_words(done.stderr or done.stdout) or "exit code %d" % done.returncode, lasting)
    return done.stdout


# --- the repository

class Repository:
    def __init__(self, path):
        self.path = path
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")

    def git(self, *words):
        return subprocess.run(["git", "-C", str(self.path)] + list(words), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env, timeout=600)

    def commit(self, name):
        done = self.git("rev-parse", "--verify", "--quiet", name + "^{commit}")
        said = done.stdout.decode("ascii", "replace").strip()
        return said if not done.returncode and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", said) else None

    def main(self):
        found = self.commit(MAIN)
        if not found:
            raise Stop(OTHER, "read", "its repository or the branch main in it cannot be read",
                       "%s: %s" % (self.path, scan.last_words(self.git("rev-parse", "--verify", MAIN).stderr)), lasting=False)
        return found

    def comes_after(self, older, newer):           # or is the same; a commit that is gone is before nothing
        return self.git("merge-base", "--is-ancestor", older, newer).returncode == 0

    def held(self, commit):
        done = self.git("ls-tree", "--name-only", "-z", "--full-tree", commit, "--", "deploy/HOLD")
        if done.returncode:
            raise Stop(OTHER, "read", "its repository cannot be read", scan.last_words(done.stderr), lasting=False)
        return bool(done.stdout)

    def unpack(self, commit, folder):
        """The commit alone, from git's own store: what lies uncommitted in the working tree is not looked at. Not with `git archive`:
        it changes files as a checkout does, by the configuration of this machine and by .gitattributes, and leaves some out."""
        listed = self.git("ls-tree", "-r", "-z", "--full-tree", commit)
        if listed.returncode:
            raise Stop(FILES, "unpack", "git cannot give out the files of the commit", scan.last_words(listed.stderr), lasting=False)
        with subprocess.Popen(["git", "-C", str(self.path), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=self.env) as store:
            late = threading.Timer(600, store.kill)
            late.daemon = True
            late.start()
            try:
                unpack(blobs(listed.stdout, store), folder)
            except (OSError, ValueError) as error:
                raise Stop(FILES, "unpack", "the files of the commit cannot be unpacked", error, lasting=not no_room(error))
            finally:
                late.cancel()
                store.kill()           # it only reads, and all that was wanted is here
                with contextlib.suppress(OSError):
                    store.stdin.close()


def no_room(error):
    return isinstance(error, OSError) and not isinstance(error, (FileExistsError, NotADirectoryError, IsADirectoryError))


def blobs(listed, store):
    """Mode, name and content (in pieces) of each file that `git ls-tree -r -z` named, out of `git cat-file --batch`."""
    for line in listed.split(b"\0")[:-1]:
        about, name = line.split(b"\t", 1)
        mode, kind, number = about.split()
        yield mode.decode("ascii"), os.fsdecode(name), pieces(store, number) if kind == b"blob" else ()


def pieces(store, number):
    store.stdin.write(number + b"\n")
    store.stdin.flush()
    said = store.stdout.readline().split()
    if len(said) != 3 or said[:2] != [number, b"blob"]:
        raise OSError("git does not give out %s" % number.decode("ascii"))
    left = int(said[2])
    while left:
        piece = store.stdout.read(min(left, 1 << 20))
        if not piece:
            raise OSError("git gave out only a part of %s" % number.decode("ascii"))
        left -= len(piece)
        yield piece
    store.stdout.read(1)               # the line end behind each file


def unpack(files, folder):
    """Files first, links last, so that nothing is written through a link; then no link may lead out."""
    root, links = os.path.realpath(str(folder)), []
    for mode, name, content in files:
        parts = name.split("/")
        if {"", ".", ".."} & set(parts):
            raise Stop(FILES, "unpack", "a file in the commit has a name that leads elsewhere", ascii(name))
        if mode == "160000":
            raise Stop(FILES, "unpack", "the commit holds a submodule, and its files are not in this repository", ascii(name))
        if mode not in ("100644", "100755", "100664", "120000"):         # 100664: from very old versions of git
            raise Stop(FILES, "unpack", "the commit holds something that is no file, folder or link", ascii(name))
        path = os.path.join(root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if mode == "120000":
            links.append((path, name, os.fsdecode(b"".join(content))))
            continue
        with open(path, "xb") as out:
            for piece in content:
                out.write(piece)
        os.chmod(path, 0o755 if mode == "100755" else 0o644)
    for path, _, target in links:
        os.symlink(target, path)
    for path, name, target in links:
        end = os.path.realpath(path)
        if os.path.isabs(target) or not (end + "/").startswith(root + "/"):
            raise Stop(FILES, "unpack", "a link in the commit leads out of the repository", ascii(name))


def own_file(folder, name, needed=True):
    """A file of the commit that we read or hand to a program ourselves: a real one, on no way through a link."""
    path = folder / name
    if os.path.realpath(str(path)) == os.path.join(os.path.realpath(str(folder)), name) and path.is_file():
        return path
    if needed or path.is_symlink() or path.exists():
        raise Stop(FILES, "unpack", "%s is %s" % (name, "no plain file" if path.is_symlink() or path.exists() else "not in the commit"))
    return None


# --- notes: what was done last with each product, and who follows main

def read_json(path):
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(said, dict):
            return said
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    raise Stop(OTHER, "note", "the note about it cannot be read", "%s: a person looks at it; without it the next run builds main again"
               % path, lasting=False, noted=False)


def write_note(name, note):
    path = NOTES / (name + ".json")
    new = path.with_name(path.name + ".new")
    with open(str(new), "w", encoding="utf-8") as file:
        json.dump(note, file, indent=1, sort_keys=True)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(str(new), str(path))


def followed(name):
    """The repository whose main this product follows, or None. The command that writes this file (`follow`) comes with Flux."""
    said = read_json(FOLLOWS / (name + ".json")).get("repository")
    return said if isinstance(said, str) and said.startswith("/") else None


def followers():
    names = sorted(path.name[:-5] for path in FOLLOWS.glob("*.json")) if FOLLOWS.is_dir() else []
    return [name for name in names if sealed.NAME.fullmatch(name)]


@contextlib.contextmanager
def lock(name):
    """One ship per product. The build and the push hold it too: when only this program is killed, no second one starts beside them."""
    for folder in (NOTES, BUILDS):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(str(NOTES / (name + ".lock")), "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(BUSY, "lock", "another ship of it is running", noted=False)
        yield file.fileno()


# --- the steps

class Work:
    """One commit of one product on its way. Each step stops with Stop, and then none after it runs."""

    def __init__(self, name, repository, commit, folder, held_lock, again):
        self.name, self.repository, self.commit, self.folder = name, repository, commit, folder
        self.lock, self.again = held_lock, again
        self.tag = "%s:%s" % (name, commit[:12])
        self.digest = None

    def say(self, text):
        print("%s %s: %s" % (self.name, self.commit[:12], text), flush=True)

    def unpack(self):                  # step 3, and the look at the secrets file: before the build, so that no open value gets into an image
        self.folder.mkdir()
        self.repository.unpack(self.commit, self.folder)
        own_file(self.folder, "Dockerfile")
        self.values = own_file(self.folder, "deploy/values.yaml")
        self.holes = own_file(self.folder, HOLES, needed=False)
        secrets = own_file(self.folder, sealed.FILE, needed=False)
        if not secrets:
            return
        try:
            sealed.check(secrets.read_bytes(), self.name)
            good = sealed.is_encrypted(secrets)
        except sealed.Stop as stop:
            if stop.lasting:
                raise Stop(CHECK, "secrets", str(stop))
            raise Stop(CHECK, "secrets", "SOPS is not here to look at the secrets file", stop, lasting=False)
        if not good:
            raise Stop(CHECK, "secrets", "%s is not encrypted" % sealed.FILE)

    def build(self):                   # step 4
        self.say("building ...")
        fresh = ["--pull", "--no-cache"] if self.again else []
        words = ["docker", "build"] + fresh + ["--tag", scan.REGISTRY + "/" + self.tag, "--file", str(self.folder / "Dockerfile"), str(self.folder)]
        # What docker needs, and no more: the build itself gets no variable, no secret and no ssh key.
        env = few("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "XDG_RUNTIME_DIR", "TERM")
        env.update(BUILDX_NO_DEFAULT_ATTESTATIONS="1", BUILDX_GIT_INFO="false")
        run(["docker", "version"], "build", BUILD, "docker does not answer", lasting=False, timeout=60, env=env)
        try:
            code = subprocess.run(words, stdin=subprocess.DEVNULL, env=env, timeout=3600, pass_fds=(self.lock,)).returncode
        except subprocess.TimeoutExpired:
            raise Stop(BUILD, "build", "the build has no end after an hour")
        except OSError as error:
            raise Stop(BUILD, "build", "docker does not start", error, lasting=False)
        if code:
            raise Stop(BUILD, "build", "the image does not build")

    def push(self):                    # step 5
        if not self.repository.comes_after(self.commit, self.repository.main()):
            raise Stop(HISTORY, "history", "main was rewritten during the build")
        code = subprocess.run(["bash", str(HERE / "products.sh"), "push", self.tag] + ([str(self.holes)] if self.holes else []),
                              stdin=subprocess.DEVNULL, pass_fds=(self.lock,)).returncode
        if code:
            raise Stop(SCAN, "scan", "the image has serious holes, so it was not pushed" if code == scan.HOLES else
                       "the image was not scanned or not pushed", lasting=code in IMAGE_IS_BAD)
        try:
            manifest, _ = scan.registry(self.name, self.commit[:12])
        except scan.Stop as stop:
            raise Stop(SCAN, "scan", "the registry does not give the image back", stop, lasting=False)
        self.digest = "sha256:" + hashlib.sha256(manifest).hexdigest()

    def check(self):                   # step 6; the secrets file was looked at before the build
        helm = run(["bash", HERE / "products.sh", "helm"], "check", CHECK, "helm is not here", lasting=False).decode().strip().split("\n")[-1]
        shown = run([helm, "template", self.name, HERE / "chart/product", "--namespace", "products", "--values", self.values,
                     "--set-string", "image=%s/%s@%s,database.dump.folder=%s" % (scan.REGISTRY, self.name, self.digest, DUMPS),
                     "--set", "database.dump.user=%d,database.dump.group=%d" % (os.getuid(), os.getgid())],
                    "check", CHECK, "the chart does not take deploy/values.yaml", timeout=120, env=few())
        if b"\nkind: Deployment\n" not in b"\n" + shown:
            raise Stop(CHECK, "check", "the chart makes nothing to run out of deploy/values.yaml")

    def go_on(self):
        """HERE `ship` GOES ON with steps 7 to 9 of the design (pack the release, give Flux its digest, wait for the end).

        They need self.commit, self.digest, self.values and the secrets file in self.folder. Until they are there the result is
        `built`; a note that says so means: checked, but never deployed. The builder of step 7 must let such a commit pass again."""
        self.say("built, scanned, pushed and checked. NOTHING WAS DEPLOYED: that part of ship is not there yet")
        return "built"


def ship(name, path=None, asked=None, again=False, timer=False):
    """Steps 1 to 6 for one product; gives its exit code. The note says afterwards what was done."""
    with lock(name) as held_lock:
        note = read_json(NOTES / (name + ".json"))
        follows, commit = followed(name), None
        try:
            try:
                path = one_repository(name, path, follows)
                repository = Repository(path)
                head = repository.main()                                                     # step 1
                commit = head if asked is None else in_main(repository, asked, head)
                if repository.held(head) or repository.held(commit):
                    print("%s: held, there is a file deploy/HOLD on main" % name)
                    tell(name, note, None, follows)
                    return HELD
                if note.get("commit") == commit and not again and (note.get("result") == "built" or timer and not due(note)
                                                                  or note.get("lasting")):
                    return seen_before(name, note, follows)
                shipped = note.get("shipped")
                if shipped and not repository.comes_after(str(shipped), commit):             # step 2
                    raise Stop(HISTORY, "history", "main does not come after what was shipped last (%s): it was rewritten" % str(shipped)[:12],
                               "a person looks at main. If it is right: delete %s, then ship again" % (NOTES / (name + ".json")),
                               noted=asked is None)
                result, digest = steps(Work(name, repository, commit, BUILDS / name, held_lock, again))
            except (OSError, subprocess.SubprocessError, sealed.Stop) as error:              # a full disk, no git: ours, not the product's
                raise Stop(OTHER, "ship", "ship itself failed", error, lasting=False)
        except Stop as stop:
            print("products: %s: %s (step %s)%s" % (name, plain(stop.why), stop.step, "\n  " + plain(stop.detail) if stop.detail else ""),
                  file=sys.stderr, flush=True)
            if stop.noted:
                tries = note.get("tries", 0) + 1 if note.get("commit") == commit and note.get("result") == "failed" else 1
                note.update(commit=commit, result="failed", step=stop.step, why=plain(stop.why), code=stop.code, lasting=stop.lasting,
                            tries=tries, at=now().timestamp(), digest=None)
                write_note(name, note)
                tell(name, note, failing(note), follows)
            return stop.code
        note.update(commit=commit, shipped=commit, result=result, digest=digest, step=None, why=None, code=0, lasting=True, tries=0,
                    at=now().timestamp())
        write_note(name, note)
        tell(name, note, None, follows)
        return 0


def steps(work):
    clear(work.folder)                 # what a killed run left
    try:
        for step in (work.unpack, work.build, work.push, work.check):
            step()
        return work.go_on(), work.digest
    finally:
        clear(work.folder)


def clear(folder):
    if folder.is_symlink() or folder.exists():
        shutil.rmtree(str(folder))
    with contextlib.suppress(FileNotFoundError):
        folder.with_name(folder.name + ".tar").unlink()


def one_repository(name, path, follows):
    if path and follows and os.path.realpath(path) != os.path.realpath(follows):
        raise Stop(USE, "read", "it follows another repository", follows, noted=False)
    if not path and not follows:
        raise Stop(USE, "read", "it follows no repository", "name it: products.sh ship %s REPOSITORY" % name, noted=False)
    return os.path.realpath(path or follows)


def in_main(repository, asked, head):
    commit = repository.commit(asked)
    if not commit or not commit.startswith(asked):             # a branch may be called `deadbeef`
        raise Stop(HISTORY, "history", "there is no such commit", asked, noted=False)
    if not repository.comes_after(commit, head):
        raise Stop(HISTORY, "history", "the commit is not in main", "merge it first: only main is shipped", noted=False)
    return commit


def due(note):                         # is it time to try again what may have passed by itself?
    return now().timestamp() - note.get("at", 0) >= min(45 * 2 ** min(note.get("tries", 1) - 1, 10), LONGEST_WAIT)


def seen_before(name, note, follows):
    commit = str(note["commit"])[:12]
    if note["result"] == "built":
        print("%s %s: was built and checked before; nothing was deployed" % (name, commit))
        tell(name, note, None, follows)
        return 0
    print("%s %s: failed before at step %s: %s\n  once more: products.sh ship %s --again" % (name, commit, note["step"], note["why"], name))
    tell(name, note, failing(note), follows)
    return note.get("code") or OTHER


# --- the message

def failing(note):
    """The commit to ring about. What may pass by itself rings only when it failed twice: after a boot much is not there yet."""
    return note["commit"] or "unknown" if note["lasting"] or note["tries"] > 1 else None


def tell(name, note, bad, follows, keep=True):
    """Alertmanager gets the alert while the product is bad (again each minute, the phone rings once), and its end after the repair.

    Only for a product that follows main: for another one a person sits at the terminal, and nobody would end the alert."""
    before = note.get("alert")
    if not follows or not (bad or before):
        return
    alerts = []
    if before and before != bad:
        alerts.append(alert(name, before, "%s: this failure is over" % name, "", now()))
    if bad:
        alerts.append(alert(name, bad, "%s: ship stopped at step %s" % (name, note["step"]),
                            "Commit %s: %s. The version that runs was not touched. Next: merge a repair, or `products.sh ship %s --again`; "
                            "the whole output: journalctl --user -u products-ship" % (bad[:12], note["why"], name),
                            now() + datetime.timedelta(hours=ALERT_HOURS)))
    asked = urllib.request.Request(ALERTS.rstrip("/") + "/api/v2/alerts", data=json.dumps(alerts).encode("utf-8"),
                                   headers={"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked, timeout=10):
            pass
    except (OSError, ValueError) as error:         # the note still has the old alert, so the next minute tries again
        print("products: %s: Alertmanager was not told: %s" % (name, error), file=sys.stderr)
        return
    if keep and before != bad:
        note["alert"] = bad
        write_note(name, note)


def alert(name, commit, summary, description, end):
    return {"labels": {"alertname": "ProductShip", "severity": "critical", "product": name, "commit": commit[:12]},     # who it is: never changes
            "annotations": {"summary": summary, "description": description}, "endsAt": end.strftime("%Y-%m-%dT%H:%M:%SZ")}


# --- the words

def every():
    """One round of the timer. A product that fails has its note and its alert; only ship's own failure is one of the unit."""
    worst = 0
    for name in followers():
        try:
            ship(name, timer=True)
            continue
        except Stop as stop:
            if stop.code == BUSY:
                continue
            why, detail = stop.why, stop.detail
        except Exception as error:     # one product must not keep the others from their turn
            why, detail = "ship itself failed", "%s %s" % (type(error).__name__, error)
        print("products: %s: %s: %s" % (name, why, plain(detail)), file=sys.stderr)
        # Its note cannot be used, so it is left as it is, and this alert ends by itself.
        tell(name, {"step": "ship", "why": why}, "unknown", True, keep=False)
        worst = OTHER
    return worst


def one(words):
    use = Stop(USE, "read", "use: products.sh ship NAME [REPOSITORY] [--commit COMMIT] [--again] | --all | --install | --uninstall", noted=False)
    asked, again, rest = None, False, []
    words = list(words)
    while words:
        word = words.pop(0)
        if word == "--again":
            again = True
        elif word == "--commit" and words and re.fullmatch(r"[0-9a-f]{7,64}", words[0]):
            asked = words.pop(0)
        elif word.startswith("-"):
            raise use
        else:
            rest.append(word)
    if not 1 <= len(rest) <= 2 or not sealed.NAME.fullmatch(rest[0]) or rest[1:] and not os.path.isdir(rest[1]):
        raise use
    return ship(rest[0], rest[1] if rest[1:] else None, asked, again)


def main(words):
    for number in (signal.SIGTERM, signal.SIGHUP):                 # so that the folder of this run goes too
        signal.signal(number, lambda number, _: sys.exit(128 + number))
    try:
        if words == ["--all"]:
            return every()
        if words == ["--install"]:
            return install(HERE, SHARE, followers())
        if words == ["--uninstall"]:
            return uninstall(SHARE)
        return one(words)
    except Stop as stop:
        sys.stdout.flush()
        print("products: %s%s" % (plain(stop.why), "\n  " + plain(stop.detail) if stop.detail else ""), file=sys.stderr)
        return stop.code
    except OSError as error:
        print("products: %s" % error, file=sys.stderr)
        return OTHER
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
