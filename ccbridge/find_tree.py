# -*- coding: utf-8 -*-
"""What `ccbridge find` may read: the files of one git tree that git tracks or would add. Never one outside it (a `..`, an absolute path
elsewhere, a link), never a binary or big one, never one named like a secret (`testenv_files.secret`, MORE, config `worktree_links`), tracked
or not. Every file is read through `Tree.lines`, the one door. Nothing here writes."""
import fnmatch
import os
import re
import subprocess
import time

from . import testenv_files
from .cli_base import UsageError

MORE = (".env*", "*.crt", "*.cer", "*.der", "*.p8", "*.p7b", "*.p7c", "*.gpg", "*.asc", "*.kdb", "*.keystore",
        "*.key.*", "*_rsa", "*_dsa", "*_ecdsa", "*.token", "*.pass", ".htpasswd", "*vault_pass*", "secrets.y*ml",
        "service?account*json", ".dockerconfigjson")      # beside testenv_files.SECRET
MAX_BYTES = 1 << 20
ODD = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\ud800-\udfff]")      # a control character, or a byte that is not UTF-8: never printed
PLACE = re.compile(r":\d+(:|$)")    # in a name it would read as a line of another file: `a.py:1: text`, or `a.py:1` before the `:7: ` of an answer
COPY = re.compile(r"(~|[._-]((bak|backup|old|orig|save|copy)\d*|sw[a-p]|\d+))+$")       # `x.crt.bak` is as secret as `x.crt`


def git(folder, end, *args):
    p = subprocess.run([*testenv_files.GIT, "-C", folder, *args], env=testenv_files.git_env(), stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=max(0.1, end - time.monotonic()))
    if p.returncode:
        raise UsageError("find: git cannot read %s: %s" % (folder, " ".join(p.stderr.decode("utf-8", "replace").split())[-200:]))
    return os.fsdecode(p.stdout)


def top(folder, end):
    """The real path of the git top level at or above `folder`: the nearest folder with a `.git`. Git's answer must be the same, because
    `core.worktree` in the tree's own config can name any folder."""
    said = os.path.realpath(git(folder, end, "rev-parse", "--show-toplevel").rstrip("\n"))
    near = os.path.realpath(folder)
    while not os.path.lexists(os.path.join(near, ".git")) and near != "/":
        near = os.path.dirname(near)
    if said != near:
        raise UsageError("find: refused: git takes %s for the top level of %s, not %s" % (said, folder, near))
    return near


def secret(path, links=()):
    """Is a part of `path` named like a secret, or by `links` (config `worktree_links`: names or relative paths)?"""
    parts = path.lower().split("/")
    whole = "/" + "/".join(parts) + "/"
    names = {*parts, *(COPY.sub("", part) for part in parts)}
    return any(testenv_files.secret(n) or any(fnmatch.fnmatchcase(n, s) for s in MORE) for n in names) \
        or any("/" + x.lower().strip("/") + "/" in whole for x in links if x.strip("/"))


class Tree:
    def __init__(self, root, paths, end, here="", links=()):
        """`paths`: what the caller named, relative to `here` (its folder's place below its own top level)."""
        self.root = root
        self.paths = [self._inside(p, here) for p in paths] or [""]
        spec = [":(literal)" + p if p else "." for p in self.paths]
        names = git(root, end, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *spec).split("\0")
        self.files = {n for n in names if n and not n.endswith("/") and not ODD.search(n) and not PLACE.search(n)
                      and not secret(n, links)}

    def _inside(self, path, here):
        if ".." in path.split("/") or "\0" in path or not path:
            raise UsageError("find: refused: %r: a path must lie inside the repository, without `..`" % path)
        full = path if os.path.isabs(path) else os.path.join(self.root, here, path)
        full = os.path.normpath(full)
        real = os.path.realpath(full)
        if real != self.root and not real.startswith(self.root + "/"):
            raise UsageError("find: refused: %s is outside the repository %s" % (path, self.root))
        if not os.path.exists(real):
            raise UsageError("find: there is no %s in %s" % (path, self.root))
        return "" if real == self.root else os.path.relpath(real, self.root)

    def lines(self, name):
        """The lines of a file as they are now, or None: not one of ours, a link, not a plain file, binary, too big, gone."""
        data = testenv_files.read(self.root, name, MAX_BYTES) if name in self.files else None      # no link followed, in no part of the path
        if data is None or b"\0" in data:
            return None
        return [x[:-1] if x.endswith("\r") else x for x in data.decode("utf-8", "surrogateescape").split("\n")]
