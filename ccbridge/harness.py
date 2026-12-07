# -*- coding: utf-8 -*-
"""The files the harness (beacon's setup-project, ccbridge's wiring) puts into a worktree, and the repo-test
snapshot's filter over them (G-9b T39): they are not the repo and never go to a VM.

`mast_repotest.snapshot_cmd` runs this file as a script (`python3 -I`, so standard library only, no package imports),
from the worktree top, the changed and untracked paths NUL-separated on stdin: `paths` writes the ones to add to the
snapshot's index; `rules <base>` then takes beacon's worker-rules block out of CLAUDE.md in that index
($GIT_INDEX_FILE). The command names none of these files itself: beacon's guard refuses a Bash command that does."""
import os
import re
import subprocess
import sys

# Files beacon's setup-project changes; its backups sit next to them as <file>.beacon-bak.
WIRED_FILES = ("CLAUDE.md", ".mcp.json", ".claude/settings.local.json", ".claude/settings.json", ".claude/beacon")
SETUP_RECORD = ".claude/beacon-setup.json"   # beacon's record of what its setup added
RULES_FILE = "CLAUDE.md"                     # the one wired file that is the repo's own: only the block is beacon's
BEGIN, END = b"<!-- beacon:worker-rules:begin -->", b"<!-- beacon:worker-rules:end -->"
BLOCK = re.compile(rb"(?:^[ \t]*\r?\n)?^" + re.escape(BEGIN) + rb"(?:(?!" + re.escape(BEGIN) + rb").)*?^"
                   + re.escape(END) + rb"[ \t]*(?:\r?\n|\Z)", re.M | re.S)


def left_out(path):
    """True for a harness file (CLAUDE.md apart) or a beacon backup of a wired file. Case ignored, like APFS."""
    p, files = path.lower(), [f.lower() for f in WIRED_FILES + (SETUP_RECORD,)]
    return any(p.startswith(f + ".beacon-bak") for f in files) or (p in files and p != RULES_FILE.lower())


def visible(path):
    """False when lstat is refused (a folder the sandbox hides): no visible change, so it stays as in the base."""
    try:
        os.lstat(path)
    except PermissionError:
        print(repr(path), file=sys.stderr)
        return False
    except OSError:
        pass
    return True


def _git(*args, data=b""):
    return subprocess.run(("git",) + args, input=data, stdout=subprocess.PIPE, check=True).stdout


def _same(a, b):
    return a.replace(b"\r\n", b"\n").rstrip(b"\n") == b.replace(b"\r\n", b"\n").rstrip(b"\n")


def strip_rules(base, path):
    """Put `path` into the index without the worker-rules block: as in `base` when the block is its only change,
    not at all when beacon created the file. A file without the block is left as `git update-index` added it."""
    if os.path.islink(path) or not os.path.isfile(path):
        return
    with open(path, "rb") as fh:
        now = fh.read()
    new, found = BLOCK.subn(b"", now)
    if not found:
        return
    entry = _git("ls-tree", "-z", base, "--", path).split(b"\t", 1)[0].split()
    if entry and entry[0] != b"120000" and _same(BLOCK.sub(b"", _git("cat-file", "blob", entry[2].decode())), new):
        mode, blob = entry[0].decode(), entry[2].decode()
    elif not entry and not new.strip():
        _git("update-index", "--force-remove", "--", path)
        return
    else:
        mode = "100755" if os.stat(path).st_mode & 0o100 else "100644"
        blob = _git("hash-object", "-w", "--stdin", "--path=" + path, data=new).decode().strip()
    _git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")


def rules_paths():
    """CLAUDE.md, and the file in the worktree it links to (beacon writes through the link)."""
    out = [RULES_FILE.lower()]
    if os.path.islink(RULES_FILE):
        out.append(os.path.relpath(os.path.realpath(RULES_FILE), os.path.realpath(".")).lower())
    return out


def main(argv):
    listed = [os.fsdecode(p) for p in sys.stdin.buffer.read().split(b"\0") if p]
    if argv == ["paths"]:
        for p in listed:
            if not left_out(p) and visible(p):
                sys.stdout.buffer.write(os.fsencode(p) + b"\0")
    elif len(argv) == 2 and argv[0] == "rules":
        rules = rules_paths()
        for p in dict.fromkeys(listed):
            if p.lower() in rules and visible(p):
                strip_rules(argv[1], p)
    else:
        sys.exit("usage: harness.py paths | rules <base>")


if __name__ == "__main__":
    main(sys.argv[1:])
