# -*- coding: utf-8 -*-
"""The snapshot of a working tree that a test container gets (`ccbridge test`, and `tests/run_linux.sh`, which runs this
file as a script: `python3 -I testenv_files.py SRC DST tracked|new PREFIX`).

In go the tracked files as they are now and, of the new ones, source files (`NEW`, more endings by the caller). Never: an
ignored file, a name that looks like a secret (`SECRET`), a run's wiring (harness.py; of CLAUDE.md only beacon's block).
The tree belongs to a worker that may change it meanwhile, so every folder of a path is opened by its own name under the
one before it (`dir_fd`, `O_NOFOLLOW`), and a file is read from the descriptor that was checked: a folder that is, or
becomes, a link leads nowhere. A link that is itself the file is copied as a link. The same holds for the copy: a copied
link is never written through.
Standard library only; no import of the package when run as a script."""
import fnmatch
import itertools
import os
import stat
import subprocess
import sys

try:
    from . import harness
except ImportError:                     # run as a script, isolated: the file beside this one
    import importlib.util
    sys.dont_write_bytecode = True      # nothing is written into the checkout
    _spec = importlib.util.spec_from_file_location(
        "ccbridge_harness", os.path.join(os.path.dirname(os.path.abspath(__file__)), "harness.py"))
    harness = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(harness)

SECRET = ("*.env", "*.env.*", "*.env~", ".envrc*", "*.pem", "*.pem.*", "*.key", "*.p12", "*.pfx", "*.ppk",
          "*.jks", "*.kdbx", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*_ed25519", ".docker", ".kube",
          "hosts.yml", ".pgpass", ".token", "*secret*.json", ".ssh", ".ssh_keys", ".gnupg", ".aws", ".netrc",
          ".npmrc", ".pypirc", ".git-credentials", "credentials*.json", ".credentials*.json", "board.secret")
NEW = (".py", ".js", ".css", ".html", ".md", ".sh", ".toml", ".webmanifest", ".dockerfile", ".gitignore")
MAX_FILES, MAX_BYTES = 50_000, 512 * 1024 * 1024
LIST_S = 15             # for `git ls-files`: it opens each .gitignore, and one that is a FIFO would hold it for ever
GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false")    # fsmonitor: a program the tree's config names
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class TooBig(Exception):
    """The tree is over the limit on files or bytes: no part of it is used."""


def git_env(**more):
    """The environment without any GIT_* of the caller's (it would name another repository); no lock taken, no prompt, no
    replaced object, nothing fetched on demand."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               LC_ALL="C", **more)
    return env


def snapshot_env():
    """For git in the snapshot: also no config of the machine or the user, which could name filter programs."""
    return git_env(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", HOME="/nonexistent", XDG_CONFIG_HOME="/nonexistent")


def secret(path, tracked=False):
    """Does a part of `path` look like a secret's name? A tracked `*.example` is a template: only its folders count."""
    parts = path.lower().split("/")
    if tracked and parts[-1].endswith(".example"):
        parts.pop()
    return any(fnmatch.fnmatchcase(part, s) for part in parts for s in SECRET)


def shown(path):
    """`path` for a line of output: a name with a line break or an escape code cannot look like another line."""
    return path if path.isprintable() else ascii(path)


def listed(src, new=False):
    """The tracked paths of the tree `src`, or its new ones that are not ignored (`new`)."""
    what = ["-o", "--exclude-standard"] if new else ["-c"]
    out = subprocess.run([*GIT, "ls-files", "-z", *what], cwd=src, env=git_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, check=True, timeout=LIST_S).stdout
    return list(dict.fromkeys(os.fsdecode(p) for p in out.split(b"\0") if p))


def _folder(root, parts, make=False):
    """A descriptor of the folder `parts` below the descriptor `root`, no link followed; `make`: missing ones are made."""
    fd = os.dup(root)
    try:
        for name in parts:
            if make:
                made = False
                try:
                    os.mkdir(name, 0o755, dir_fd=fd)
                    made = True
                except FileExistsError:
                    pass
            deeper = os.open(name, _DIR, dir_fd=fd)
            os.close(fd)
            fd = deeper
            if make and made:
                os.fchmod(fd, 0o755)        # whatever the umask: the container's user may be another one
        return fd
    except BaseException:
        os.close(fd)
        raise


def _parts(path):
    parts = path.split("/")
    return None if any(p in ("", ".", "..") or p.lower() == ".git" for p in parts) else parts


def _open_file(folder, name):
    """The regular file `name` in the folder descriptor -> (its descriptor, stat), or None for anything else."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode):
        return fd, st
    os.close(fd)
    return None


def look(src, path, most):
    """One file of the tree as git would list it: (mode, bytes), a link with its target, by the same rule as the copy. None
    when it is not there as a file or a link, or longer than `most`."""
    parts = _parts(path)
    if not parts:
        return None
    try:
        root = os.open(src, _DIR)
        try:
            folder = _folder(root, parts[:-1])
        finally:
            os.close(root)
        try:
            if stat.S_ISLNK(os.stat(parts[-1], dir_fd=folder, follow_symlinks=False).st_mode):
                return "120000", os.fsencode(os.readlink(parts[-1], dir_fd=folder))
            got = _open_file(folder, parts[-1])
        finally:
            os.close(folder)
        if not got:
            return None
        with os.fdopen(got[0], "rb") as fh:
            data = fh.read(most + 1)
    except OSError:
        return None
    return ("100755" if got[1].st_mode & 0o100 else "100644", data) if len(data) <= most else None


def read(src, path, most):
    """The bytes of one regular file of the tree, or None."""
    got = look(src, path, most)
    return got[1] if got and got[0] != "120000" else None


def _rules(src):
    """CLAUDE.md, and the file of the tree that it links to: beacon writes its block of worker rules through the link."""
    top, name = os.path.realpath(src), harness.RULES_FILE
    return {name.lower(), os.path.relpath(os.path.realpath(os.path.join(top, name)), top).lower()}


class Copy:
    """One snapshot: `add` the paths; `left`: [(path, why)] of what stayed out; the limits hold over all calls."""

    def __init__(self, src, dst, endings=(), names=(), max_files=MAX_FILES, max_bytes=MAX_BYTES):
        self.src, self.dst, self.names = src, dst, frozenset(names)     # names: new files that go in whatever their ending
        self.endings = NEW + tuple(e.lower() for e in endings)
        self.files, self.bytes, self.max_files, self.max_bytes = 0, 0, max_files, max_bytes
        self.left, self.rules = [], _rules(src)

    def add(self, paths, new=False):
        roots = []
        try:
            for d in (self.src, self.dst):
                roots.append(os.open(d, _DIR))
            for p in paths:
                why = self._one(roots[0], roots[1], p, new)
                if why:
                    self.left.append((p, why))
        finally:
            for fd in roots:
                os.close(fd)

    def _one(self, src, dst, path, new):
        """Copy one path. -> why it stayed out; None when it is copied, wiring, or not there any more."""
        if harness.left_out(path):
            return None
        if secret(path, tracked=not new):
            return "looks like a secret"
        if new and path.endswith("/"):
            return "a repository of its own"
        if new and path not in self.names and not path.lower().endswith(self.endings):
            return "new and not a source file; git add takes it in"
        parts = _parts(path)
        if not parts:
            return "not a path of this tree"
        try:
            folder = _folder(src, parts[:-1])
        except FileNotFoundError:
            return None                                     # deleted in the tree
        except OSError:
            return "its folder is a link, or cannot be opened"
        try:
            return self._file(folder, dst, parts, new)
        finally:
            os.close(folder)

    def _file(self, folder, dst, parts, new):
        name, fd, head = parts[-1], None, b""
        try:
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                link = os.readlink(name, dir_fd=folder)
            elif stat.S_ISREG(st.st_mode):
                got = _open_file(folder, name)
                if not got:
                    return "not a regular file"
                fd, st = got
            else:
                return "not a regular file"
        except FileNotFoundError:
            return None
        except OSError:
            return "changed while it was copied, or cannot be read"
        try:
            if fd is not None and "/".join(parts).lower() in self.rules:    # beacon's block there is a run's wiring
                head, found = harness.BLOCK.subn(b"", os.read(fd, 1 << 20))
                if new and found and not head.strip():
                    return None                             # beacon alone made the file
            self.files += 1
            if self.files > self.max_files:
                raise TooBig(f"the tree has more than {self.max_files} files")
            try:
                into = _folder(dst, parts[:-1], make=True)
            except OSError:                                 # a file or a link lies there already: the tree changed
                return "changed while it was copied"
            try:
                if fd is None:
                    os.symlink(link, name, dir_fd=into)
                else:
                    self._bytes(fd, st, into, name, head)
            except FileExistsError:
                return "changed while it was copied"
            finally:
                os.close(into)
        finally:
            if fd is not None:
                os.close(fd)
        return None

    def _bytes(self, fd, st, into, name, head):
        """`head`: what goes in before the rest of the descriptor."""
        out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=into)
        try:
            for chunk in itertools.chain((head,), iter(lambda: os.read(fd, 1 << 20), b"")):
                self.bytes += len(chunk)
                if self.bytes > self.max_bytes:
                    raise TooBig(f"the tree has more than {self.max_bytes >> 20} MB")
                view = memoryview(chunk)
                while view:
                    view = view[os.write(out, view):]
            os.fchmod(out, 0o755 if st.st_mode & 0o100 else 0o644)      # the container's user may be another one
            os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns))
        finally:
            os.close(out)


def main(argv):
    if len(argv) != 4 or argv[2] not in ("tracked", "new"):
        sys.exit("usage: testenv_files.py SRC DST tracked|new PREFIX")
    src, dst, kind, prefix = argv
    src, dst = os.path.realpath(src), os.path.realpath(dst)     # the caller's choice; no link is followed below them
    c = Copy(src, dst)
    try:
        c.add(listed(src, kind == "new"), kind == "new")
    except (OSError, subprocess.SubprocessError, TooBig) as e:
        sys.exit(f"{prefix}: {e}")
    for path, why in c.left:
        print(f"{prefix}: left out ({why}): {shown(path)}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1:])
