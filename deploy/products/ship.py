"""What was merged into a product's main is built, scanned, pushed and checked, and Flux brings it. Called by products.sh.

    products.sh ship NAME [REPOSITORY] [--commit COMMIT] [--again] [--without-copy]
    products.sh ship --all          every product that follows its main; what the timer runs
    products.sh ship --install      the timer, each minute        --uninstall   takes it away

docs/design/PRODUCTS-DEPLOY.md, section 2, has the steps; 8 and 9 are in deploy.py. A product that does not follow its main (`follow`) is
only built and checked: `up` owns it.
What comes from the repository was merged by somebody, but nothing here relies on its being well formed.
"""
import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import cluster
import deploy
import release
import scan
import sealed
from ship_base import (BUILD, BUILDS, BUSY, CHECK, HELD, HISTORY, IMAGE_IS_BAD, LONGEST_WAIT, NOTES, OTHER, SCAN, SHARE, USE,
                       Stop, few, followed, followers, lock, looked, now, paused, plain, read_json, run, unusable, up_lock, usable,
                       write_note)
from ship_git import Repository, own_file
from ship_tell import failing, tell
from ship_timer import install, uninstall

HERE = Path(__file__).resolve().parent
HOLES = "deploy/holes.txt"             # the product's own exceptions for the scan

# --- the steps

class Work:
    """One commit of one product on its way. Each step stops with Stop, and then none after it runs."""

    def __init__(self, name, repository, commit, folder, held_lock, again, deploys, copy):
        self.name, self.repository, self.commit, self.folder = name, repository, commit, folder
        self.lock, self.again = held_lock, again
        self.tag = "%s:%s" % (name, commit[:12])
        self.deploys, self.copy = deploys, copy
        self.own = folder.with_name(folder.name + ".own")            # our files, not those of the commit
        self.digest = self.entry = self.raw = self.keeps = None

    def say(self, text):
        print("%s %s: %s" % (self.name, self.commit[:12], text), flush=True)

    def unpack(self):                  # step 3, and the look at the secrets file: before the build, so that no open value gets into an image
        self.folder.mkdir()
        self.own.mkdir()
        self.repository.unpack(self.commit, self.folder)
        own_file(self.folder, "Dockerfile")
        self.values = own_file(self.folder, "deploy/values.yaml")
        self.holes = own_file(self.folder, HOLES, needed=False)
        secrets = own_file(self.folder, sealed.FILE, needed=False)
        if not secrets:
            return
        self.raw = secrets.read_bytes()
        try:
            sealed.check(self.raw, self.name)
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
        # The digest comes from the scan itself: the tag in the registry is open to every program of this machine.
        with tempfile.TemporaryFile() as told:
            code = subprocess.run(["bash", str(HERE / "products.sh"), "push", self.tag] + ([str(self.holes)] if self.holes else []),
                                  stdin=subprocess.DEVNULL, pass_fds=(self.lock, told.fileno()),
                                  env=dict(os.environ, PRODUCTS_DIGEST_FD=str(told.fileno()))).returncode
            told.seek(0)
            self.digest = told.read().decode("ascii", "replace")
        if code:
            raise Stop(SCAN, "scan", "the image has serious holes, so it was not pushed" if code == scan.HOLES else
                       "the image was not scanned or not pushed", lasting=code in IMAGE_IS_BAD)
        if not re.fullmatch("sha256:[0-9a-f]{64}", self.digest):
            raise Stop(SCAN, "scan", "the scan does not say which image it pushed", lasting=False)

    def check(self):                   # step 6; the secrets file was looked at before the build
        self.helm = release.helm()
        self.complete = release.complete(release.read_values(self.helm, self.values, self.own),
                                         "%s/%s@%s" % (scan.REGISTRY, self.name, self.digest), self.raw)
        shown = release.render(self.helm, self.name, self.complete, self.own)
        self.keeps = cluster.keeping(shown)
        if self.deploys:
            cluster.keeps(self.name, {"keeps": self.keeps})

    def pack(self):                    # step 7
        if not self.deploys:
            self.say("built, scanned, pushed and checked. NOTHING WAS DEPLOYED: it does not follow main (products.sh follow)")
            return
        pushed, chart = release.pack(self.helm, self.name, self.commit[:12], self.complete, self.raw, self.copy, self.own)
        self.entry = {"commit": self.commit, "release": pushed, "chart": chart, "image": self.complete["image"],
                      "keeps": self.keeps}


def ship(name, path=None, asked=None, again=False, timer=False, copy=True):
    """All steps for one product; gives its exit code. The note says afterwards what was done."""
    with lock(name) as held_lock:
        note = read_json(NOTES / (name + ".json"))
        follows, commit = followed(name), None
        if follows and paused(name):
            if timer:
                look_worked(name, note)
                return 0
            raise Stop(HELD, "read", "its automatic is off", "products.sh auto %s on" % name, noted=False)
        try:
            try:
                ending = None
                if note.get("result") == cluster.MOVING and follows:                         # what an earlier run began ends first
                    with up_lock(name):
                        cluster.point(name, note["told"]["release"])
                    ending = deploy.finish(name, note, follows, wait=not timer)
                    if note["result"] == cluster.MOVING:
                        return ending
                if follows and deploy.not_taken(note):     # main must not be the first version Flux gets: it could not go back
                    ending = deploy.look(name, note, follows) if ending is None else ending
                    look_worked(name, note)
                    if deploy.not_taken(note):
                        way = "auto %s off, then the repair, then products.sh auto %s on" % (name, name)
                        if note.get("live") == deploy.CHANGED:
                            way = "follow %s %s again compares once more and names the way back" % (name, follows)
                        print("products: %s: main does not come, because Flux has not taken over the version that runs\n"
                              "  products.sh %s" % (name, way), file=sys.stderr, flush=True)
                        return ending or OTHER
                path = one_repository(name, path, follows)
                repository = Repository(path)
                head = repository.main()                                                     # step 1
                commit = head if asked is None else in_main(repository, asked, head)
                held = repository.held(head) or repository.held(commit)
                seen = note.get("commit") == commit and not again and (handled(note, follows) or note.get("result") == "failed"
                                                                       and (note.get("lasting") or timer and not due(note)))
                if held or not seen or ending is not None:           # else the look goes on: seen_before asks the cluster
                    look_worked(name, note)
                if held:
                    print("%s: held, there is a file deploy/HOLD on main" % name)
                    tell(name, note, None if note.get("live") in (None, cluster.RUNS) else deploy.key(note["told"]), follows)
                    return HELD
                if seen:
                    return seen_before(name, note, follows) if ending is None else ending
                shipped = note.get("shipped")
                if shipped and not repository.comes_after(str(shipped), commit):             # step 2
                    raise Stop(HISTORY, "history", "main does not come after what was shipped last (%s): it was rewritten" % str(shipped)[:12],
                               "a person looks at main. If it is right: delete %s, then ship again" % (NOTES / (name + ".json")),
                               noted=asked is None)
                work = steps(Work(name, repository, commit, BUILDS / name, held_lock, again, bool(follows), copy))
                done = {"commit": commit, "shipped": commit, "digest": work.digest}
                if not work.entry:
                    note.update(done, result="built", step=None, why=None, code=0, lasting=True, tries=0, at=now().timestamp())
                    write_note(name, note)
                    tell(name, note, None, follows)
                    return 0
                with up_lock(name):
                    if paused(name):
                        raise Stop(HELD, "deploy", "its automatic was turned off meanwhile", noted=False)
                    if cluster.owner(name) == "off":
                        raise Stop(OTHER, "deploy", "Flux is stopped for it", "products.sh auto %s on" % name, lasting=False)
                    deploy.start(name, note, work.entry, **done)
                return deploy.finish(name, note, follows, wait=not timer)
            except (OSError, subprocess.SubprocessError, sealed.Stop) as error:              # a full disk, no git: ours, not the product's
                raise Stop(OTHER, "ship", "ship itself failed", error, lasting=False)
        except Stop as stop:
            print("products: %s: %s (step %s)%s" % (name, plain(stop.why), stop.step, "\n  " + plain(stop.detail) if stop.detail else ""),
                  file=sys.stderr, flush=True)
            if stop.noted:
                failed(name, note, stop, commit, follows)
            return stop.code
        finally:
            looked(name)


def failed(name, note, stop, commit, follows):
    if note.get("result") == cluster.MOVING:       # Flux has it already: the note stays, so the next run looks for the end again
        note.update(tries=note.get("tries", 0) + 1, why=plain(stop.why), at=now().timestamp())
        write_note(name, note)
        tell(name, note, deploy.key(note["told"]) if note["tries"] > 1 else note.get("alert"), follows)
        return
    if note.get("result") in deploy.CODES and (commit is None or commit == note.get("commit") and stop.step not in STEPS):
        # Only the look failed (no cluster, no git): what is noted is still true. At the second time the phone hears of it, for
        # as long as it lasts: this alert ends by itself.
        note["misses"] = note.get("misses", 0) + 1
        note["missed"] = note.get("missed") or now().timestamp()
        write_note(name, note)
        if note["misses"] > 1:
            tell(name, dict(note, step=stop.step, why=plain(stop.why), at=note["missed"]), "unknown", follows, keep=False)
        return
    tries = note.get("tries", 0) + 1 if note.get("commit") == commit and note.get("result") == "failed" else 1
    note.update(commit=commit, result="failed", step=stop.step, why=plain(stop.why), code=stop.code, lasting=stop.lasting,
                tries=tries, at=now().timestamp(), digest=None)
    write_note(name, note)
    tell(name, note, failing(note), follows)


def look_worked(name, note):
    """The trouble with looking is over: the next one counts from its own first time."""
    if [note.pop(key) for key in ("misses", "missed") if key in note]:
        write_note(name, note)


STEPS = ("read", "history", "secrets", "build", "scan", "check", "pack", "ship")      # these say something about the commit itself


def handled(note, follows):
    """Was this commit brought to its end? `built` is one only while nobody deploys: after `follow` the commit goes through."""
    return note.get("result") == "built" and not follows or note.get("result") in deploy.CODES


def steps(work):
    clear(work)                        # what a killed run left
    try:
        for step in (work.unpack, work.build, work.push, work.check, work.pack):
            step()
        return work
    finally:
        clear(work)


def clear(work):
    for folder in (work.folder, work.own):
        if folder.is_symlink() or folder.exists():
            shutil.rmtree(str(folder))
    with contextlib.suppress(FileNotFoundError):
        work.folder.with_name(work.folder.name + ".tar").unlink()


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
    if note["result"] in deploy.CODES:
        code = deploy.look(name, note, follows)
        look_worked(name, note)
        return code
    if note["result"] == "built":
        print("%s %s: was built and checked before; nothing was deployed" % (name, commit))
        tell(name, note, None, follows)
        return 0
    print("%s %s: failed before at step %s: %s\n  once more: products.sh ship %s --again" % (name, commit, note["step"], note["why"], name))
    tell(name, note, failing(note), follows)
    return note.get("code") or OTHER


# --- the words

def every():
    """One round of the timer. A product that fails has its note and its alert; only ship's own failure is one of the unit."""
    worst = 0
    for name in followers():
        try:
            ship(name, timer=True)
            usable(name)
            continue
        except Stop as stop:
            if stop.code == BUSY:
                continue
            why, detail = stop.why, stop.detail
        except Exception as error:     # one product must not keep the others from their turn
            why, detail = "ship itself failed", "%s %s" % (type(error).__name__, error)
        print("products: %s: %s: %s" % (name, why, plain(detail)), file=sys.stderr)
        # Its note cannot be used, so it is left as it is, and this alert ends by itself.
        tell(name, {"step": "ship", "why": why, "at": unusable(name)}, "unknown", True, keep=False)
        worst = OTHER
    return worst


def one(words):
    use = Stop(USE, "read", "use: products.sh ship NAME [REPOSITORY] [--commit COMMIT] [--again] [--without-copy] | "
               "--all | --install | --uninstall", noted=False)
    asked, again, copy, rest = None, False, True, []
    words = list(words)
    while words:
        word = words.pop(0)
        if word == "--again":
            again = True
        elif word == "--without-copy":
            copy = False
        elif word == "--commit" and words and re.fullmatch(r"[0-9a-f]{7,64}", words[0]):
            asked = words.pop(0)
        elif word.startswith("-"):
            raise use
        else:
            rest.append(word)
    if not 1 <= len(rest) <= 2 or not sealed.NAME.fullmatch(rest[0]) or rest[1:] and not os.path.isdir(rest[1]):
        raise use
    return ship(rest[0], rest[1] if rest[1:] else None, asked, again, copy=copy)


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
