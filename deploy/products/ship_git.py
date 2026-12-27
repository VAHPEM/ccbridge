"""The product's repository: only what was merged comes out of it. Used by ship.py and follow.py."""
import contextlib
import os
import re
import subprocess
import threading

import scan
from ship_base import FILES, OTHER, Stop

MAIN = "refs/heads/main"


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
