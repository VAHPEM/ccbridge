"""The git half of outgoing.py: which commits a plain `git push` would send, and their text line by line. It refuses
(CannotScan) every setting that would make the push send something else."""
import hashlib
import os
import re
import subprocess

FETCH_SECONDS = 300
SEPARATOR = b"~~~~"         # between two pieces of text that do not touch in the repository
MESSAGE = "commit message"
HEADER = "commit header"
FILE_NAME = "file name"
BRANCH_NAME = "branch name"


class CannotScan(Exception):
    """Exit 2. The text is printed: it must never hold scanned text or a remote's URL."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args, **kw):
    """git's output as bytes. Failing raises, with the subcommand only: git's own words may hold a URL with a password."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                        "GIT_NAMESPACE", "GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF")}
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    command = ["git", "--no-replace-objects", "-c", "diff.suppressBlankEmpty=false", "-C", repo]
    ok = kw.get("ok", (0,))
    try:
        done = subprocess.run(command + list(args), input=kw.get("input", b""),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=kw.get("timeout"))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CannotScan("git %s did not run to its end (%s)" % (args[0], type(e).__name__))
    if done.returncode not in ok:
        raise CannotScan("git %s failed with exit code %d" % (args[0], done.returncode))
    return done.stdout


def git_line(repo, *args):
    return git(repo, *args, ok=(0, 1, 128)).decode("utf-8", "replace").strip()


def settings(repo, name, *options):
    """Every value of a git setting, the one that counts last."""
    return git(repo, "config", *options, "--get-all", name, ok=(0, 1)).decode("utf-8", "replace").split("\n")[:-1]


def refuse_other_pushes(repo, branch, remote):
    """This script knows one kind of push: one branch to the address it was fetched from. Any setting that makes a plain
    `git push` send more, or to another place, ends the scan."""
    def refuse(name, why):
        raise CannotScan("the git setting %s makes `git push` %s: that is not scanned" % (name, why))
    push_to = settings(repo, "branch.%s.pushRemote" % branch) or settings(repo, "remote.pushDefault")
    if push_to and push_to[-1] != remote:
        refuse("branch.<name>.pushRemote or remote.pushDefault", "send to another remote than the upstream's")
    if settings(repo, "remote.%s.pushurl" % remote):
        refuse("remote.<name>.pushurl", "send to an address of its own")
    if git(repo, "remote", "get-url", "--push", "--all", remote) != git(repo, "remote", "get-url", remote):
        refuse("remote.<name>.url or url.<base>.pushInsteadOf", "send to another or a second address")
    if settings(repo, "remote.%s.push" % remote):
        refuse("remote.<name>.push", "choose the branches itself")
    if settings(repo, "remote.%s.mirror" % remote, "--type=bool")[-1:] == ["true"]:
        refuse("remote.<name>.mirror", "send every branch and tag")
    if not set(settings(repo, "push.default")[-1:]) <= {"nothing", "current", "upstream", "tracking", "simple"}:
        refuse("push.default", "send more than the current branch")
    if settings(repo, "push.followTags", "--type=bool")[-1:] == ["true"]:
        refuse("push.followTags", "send tags too")
    if not set(settings(repo, "push.recurseSubmodules")[-1:]) <= {"check", "no", "false"}:
        refuse("push.recurseSubmodules", "send commits of submodules")
    if settings(repo, "submodule.recurse", "--type=bool")[-1:] == ["true"]:
        refuse("submodule.recurse", "send commits of submodules")


def upstream_of(repo):
    """(branch, upstream's name, its commit, HEAD's commit, is the upstream's branch named differently), after a fetch of
    the upstream's remote. No name is in the messages: nothing has looked at the names yet."""
    if not git_line(repo, "rev-parse", "--git-dir"):
        raise CannotScan("not a git repository")
    branch = git_line(repo, "symbolic-ref", "-q", "--short", "HEAD")
    if not branch:
        raise CannotScan("no branch is checked out")
    remote, merge = settings(repo, "branch.%s.remote" % branch)[-1:], settings(repo, "branch.%s.merge" % branch)
    if not remote or not merge:
        raise CannotScan("no upstream for this branch")
    if remote == ["."]:
        raise CannotScan("the upstream of this branch is a local branch: what a push sends is unknown")
    if len(merge) > 1:
        raise CannotScan("this branch has more than one upstream")
    remote, merge = remote[0], merge[0]
    refuse_other_pushes(repo, branch, remote)
    try:
        git(repo, "fetch", "-q", remote, timeout=FETCH_SECONDS)
        there = git(repo, "ls-remote", remote, merge, timeout=FETCH_SECONDS).decode("utf-8", "replace")
    except CannotScan:
        raise CannotScan("the fetch failed: try `git fetch` in that folder")
    # a fetch keeps the local copy of a branch that is gone at the remote: ask the remote what it really has
    there = [line.split("\t")[0] for line in there.splitlines() if line.split("\t")[1:] == [merge]]
    if not there:
        raise CannotScan("the upstream branch is not at the remote (any more): a push would send all of this branch again")
    base = git_line(repo, "rev-parse", "-q", "--verify", "@{upstream}^{commit}")
    if not base:
        raise CannotScan("no upstream for this branch")
    if there != [base]:
        raise CannotScan("the local copy of the upstream is not what the remote has now: try again")
    head = git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    return (branch, git_line(repo, "rev-parse", "--abbrev-ref", "@{upstream}"), base, head, merge != "refs/heads/" + branch)


# -a: a file git calls binary (or an attribute hides) is text here too. -U1: with -U0 git (2.53) prints the start of some
# hunks of a merge one line too low.
DIFF = ("diff-tree", "-r", "-p", "-a", "-U1", "-M", "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short",
        "--full-index", "--src-prefix=a/", "--dst-prefix=b/")
ESCAPES = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r", b'"': b'"',
           b"\\": b"\\"}
HUNK = re.compile(rb"(@@+) ((?:-\d+(?:,\d+)? )+)\+(\d+)(?:,(\d+))? \1")


LFS_LINE = re.compile(rb"\s*(?:version|ext-\d\S*|oid|size) ")
LFS_POINTER = re.compile(rb"\s*version https?://(?:git-lfs|hawser)\.[^\n]*\n(?:.*\n)*?\s*oid ")


def unquoted(name):
    if not (name.startswith(b'"') and name.endswith(b'"')):
        return name
    return re.sub(rb"\\([0-7]{3}|.)",
                  lambda m: ESCAPES[m.group(1)] if m.group(1) in ESCAPES else bytes([int(m.group(1), 8)]), name[1:-1])


def header_path(line):
    """The path of `diff --git a/P b/P` (both the same: a rename has its own lines) or `diff --cc P`."""
    if not line.startswith(b"diff --git "):
        return unquoted(line.split(b" ", 2)[2])
    both = line[len(b"diff --git "):]
    return unquoted(both[(len(both) + 1) // 2:])[2:]


def read_patch(data, commits=()):
    """Yield ("commit", id), ("file", path), ("new", path) and ("run", path, first line, [added lines],
    id of the file's new content)."""
    lines, i, path, blob = data.split(b"\n"), 0, b"", ""
    while i < len(lines):
        line = lines[i]
        i += 1
        if line in commits:
            yield ("commit", line.decode())
        elif line.startswith(b"diff --"):
            path = header_path(line)
            yield ("file", path)
        elif line.startswith((b"rename to ", b"copy to ")):
            path = unquoted(line.split(b" to ", 1)[1])
            yield ("new", path)
        elif line.startswith(b"index "):
            blob = line.split(b"..")[1].split(b" ")[0].decode()
        elif line.startswith(b"new file mode "):
            yield ("new", path)
        elif line.startswith(b"@@"):
            m = HUNK.match(line)
            if not m:
                raise CannotScan("git's diff could not be read")
            old = [int((r.split(b",") + [b"1"])[1]) for r in m.group(2).split()]
            number, left = int(m.group(3)), int(m.group(4) or 1)
            run, first = [], 0
            while left > 0 or any(n > 0 for n in old):
                if i >= len(lines):
                    raise CannotScan("git's diff could not be read")
                marks, text = lines[i][:len(old)], lines[i][len(old):]
                i += 1
                if marks.startswith(b"\\"):         # "\ No newline at end of file"
                    continue
                if len(marks) < len(old) or marks.strip(b" +-"):
                    raise CannotScan("git's diff could not be read")
                if b"-" in marks:
                    old = [n - (marks[k:k + 1] == b"-") for k, n in enumerate(old)]
                    continue
                old = [n - (marks[k:k + 1] == b" ") for k, n in enumerate(old)]
                if b"+" in marks:
                    if run and first + len(run) != number:
                        yield ("run", path, first, run, blob)
                        run = []
                    first = first if run else number
                    run.append(text)
                number += 1
                left -= 1
            if run:
                yield ("run", path, first, run, blob)
        elif line.startswith(b"Binary files ") and line != b"Binary files differ":
            # the short form is --cc's, which shows no binary file even with -a: the merge's second look has the content
            raise CannotScan("git did not show the content of a file")


class Outgoing:
    """The outgoing text, line by line, and where each line comes from: (commit or range, path, line number)."""

    def __init__(self, repo, base, head, new_branch=None):
        self.repo, self.base = repo, base
        self.lines, self.places = [], []
        self.subjects, self.new_files, self.unscanned = [], {}, []
        self.files, self._sent, self.scanned = set(), set(), 0
        if new_branch:
            self.add([new_branch.encode()], "this branch", BRANCH_NAME, None)
        self.commits = git(repo, "rev-list", "--reverse", "--topo-order", base + ".." + head).decode().split()
        if not self.commits:
            return
        merges = set(git(repo, "rev-list", "--merges", base + ".." + head).decode().split())
        self.add_commit_texts()
        self.add_patch(self.diffs(self.commits, "--cc", "--root"), "", self.commits)
        # what --cc leaves out, lines a merge took whole from one side: "<commit> <other>" compares it with that one
        pairs = []
        for c in self.commits:
            if c in merges:
                fork = git_line(repo, "merge-base", base, c)
                if fork:
                    pairs.append(c + " " + fork)
                else:                                   # no common history: everything the merge holds
                    self.add_patch(git(repo, *DIFF, self.empty_tree(), c), "merge " + c[:10])
        self.add_patch(self.diffs(pairs), "merge ", self.commits)
        self.add_patch(git(repo, *DIFF, base, head), "upstream..HEAD")
        for path, where in self.new_files.items():
            self.add([path.replace(b"\n", b" ")], where, FILE_NAME, None)

    def diffs(self, wanted, *options):
        return git(self.repo, *DIFF, *options, "--stdin", input="".join(w + "\n" for w in wanted).encode())

    def empty_tree(self):
        return git(self.repo, "hash-object", "-t", "tree", "--stdin").decode().strip()

    def add(self, lines, where, path, first):
        self.scanned += len(lines)
        forms = [lines]
        if any(b"\0" in line for line in lines):
            # UTF-16 text has a NUL byte in each letter and at least two between strings; in other data a NUL stands
            # between two values; UTF-32 text reads only without any
            forms = [[re.sub(rb"\0{2,}", b" ", line).replace(b"\0", b"") for line in lines],
                     [re.sub(rb"\0+", b" ", line) for line in lines]]
            if any(b"\0\0" in line for line in lines):
                forms.append([line.replace(b"\0", b"") for line in lines])
        for form in forms:
            self.lines += form + [SEPARATOR]
            self.places += [(where, path, None if first is None else first + k) for k in range(len(form))] + [None]

    def is_lfs_pointer(self, blob):
        text = git(self.repo, "cat-file", "blob", blob)
        return len(text) < 1024 and LFS_POINTER.match(text)     # Git LFS itself takes nothing longer for a pointer

    def add_commit_texts(self):
        """Each commit object as it is sent: names, addresses, headers, message; not its hashes and signature."""
        data = git(self.repo, "cat-file", "--batch", input="".join(c + "\n" for c in self.commits).encode())
        at = 0
        for c in self.commits:
            end = data.index(b"\n", at)
            size = int(data[at:end].split()[2])
            head, _, message = data[end + 1:end + 1 + size].partition(b"\n\n")
            at = end + 1 + size + 1
            kept, skip = [], False
            for line in head.split(b"\n"):
                if not line.startswith(b" "):
                    skip = line.split(b" ")[0] in (b"tree", b"parent", b"gpgsig", b"gpgsig-sha256")
                if not skip:
                    kept.append(line)
            self.add(kept, c[:10], HEADER, None)
            self.add(message.split(b"\n"), c[:10], MESSAGE, 1)
            self.subjects.append((c[:10], message.split(b"\n")[0]))

    def add_patch(self, data, label, commits=()):
        """`label` names the place; with `commits` it goes before the commit each diff belongs to."""
        where = label
        for item in read_patch(data, {c.encode() for c in commits}):
            if item[0] == "commit":
                where = label + item[1][:10]
            elif item[0] == "file":
                self.files.add(item[1])
            elif item[0] == "new":
                self.files.add(item[1])
                self.new_files.setdefault(item[1], where)
            else:
                _, path, first, run, blob = item
                key = (path, sha256(b"\n".join(run)))
                if key not in self._sent:               # the diffs of merges repeat most lines
                    self._sent.add(key)
                    self.add(run, where, path, first)
                    if any(LFS_LINE.match(line) for line in run) and self.is_lfs_pointer(blob):
                        self.unscanned.append((where, path))
