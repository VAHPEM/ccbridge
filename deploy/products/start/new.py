#!/usr/bin/env python3
"""new.py NAME FOLDER: a small AI product from template/ as a new folder with its own git repository.

NAME is the product's name in the cluster. FOLDER must not exist or be empty; nothing is written outside of it. The first
commit is made when git knows a name and an address, else the last lines say how to make it."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "template"
NAME = re.compile(r"[a-z]([a-z0-9-]{0,28}[a-z0-9])?")          # name_ok in ../products.sh
TAKEN = ("default", "products", "machine", "watch", "headlamp",  # the chart's own list, and the page of ../headlamp
         "kube-system", "kube-public", "kube-node-lease")
# Set by git for its hooks: with them `git init` would write into another repository.
ELSEWHERE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_NAMESPACE",
             "GIT_TEMPLATE_DIR")


def git(folder, *words):
    env = {key: value for key, value in os.environ.items() if key not in ELSEWHERE}
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(folder)] + list(words), env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


def resolve(folder):
    """The folder that FOLDER will mean once mkdir has made what is missing; ValueError at a link that leads nowhere."""
    real = Path.cwd()
    for part in folder.parts:
        # `full/missing/..` is not there for the system until mkdir makes `missing`: then it is `full`.
        if part == "..":
            real = real.parent
            continue
        real = real / part
        if real.is_symlink():
            if not real.exists():
                raise ValueError("%s is, or goes through, a link that leads nowhere" % folder)
            real = Path(os.path.realpath(str(real)))
    return real


def make(name, folder):
    """Writes the files and the repository; True when the first commit was made."""
    if not NAME.fullmatch(name):
        raise ValueError("a product's name: small letters, digits and -, at most 30, a letter first")
    if name in TAKEN:
        raise ValueError("%s is not a name for a product: the place uses it" % name)
    if not shutil.which("git"):
        raise ValueError("git is not installed")
    given, folder = folder, resolve(folder)
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError("%s is there and is not an empty folder" % given)
    sources = sorted(path for path in TEMPLATE.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    folder.mkdir(parents=True, exist_ok=True)
    for source in sources:
        part = source.relative_to(TEMPLATE)
        # Stored without the dot, so that it does not act on the template itself.
        target = folder / (".gitignore" if part.name == "gitignore" else part)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "xb") as file:
            file.write(source.read_bytes().replace(b"__NAME__", name.encode()))
    # A user's own ignore list must not leave a file of the product out; the product's .gitignore still holds.
    for words in (["init", "--quiet", "--template="], ["symbolic-ref", "HEAD", "refs/heads/main"],
                  ["-c", "core.excludesFile=" + os.devnull, "add", "--all"]):
        done = git(folder, *words)
        if done.returncode:
            raise ValueError("git %s failed: %s" % (" ".join(words), done.stdout.strip()))
    if any(git(folder, "-c", "user.useConfigOnly=true", "var", who).returncode
           for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")):
        return False
    done = git(folder, "commit", "--quiet", "-m", "A new product from the start kit")
    if done.returncode:
        print("git could not commit: %s" % done.stdout.strip(), file=sys.stderr)
    return not done.returncode


def main(words):
    if len(words) != 2 or words[0].startswith("-") or not words[1]:
        print("use: new.py NAME FOLDER", file=sys.stderr)
        return 2
    name, folder = words[0], Path(words[1])
    try:
        committed = make(name, folder)
    except (ValueError, OSError) as error:
        print("new.py: %s" % error, file=sys.stderr)
        return 1
    print("%s is in %s; read its README.md first." % (name, folder))
    if not committed:
        print("Not committed yet: git needs your user.name and user.email (or see what it said above).")
        print("Then, in that folder: git commit -m start")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
