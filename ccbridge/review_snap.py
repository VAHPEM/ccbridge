# -*- coding: utf-8 -*-
"""`review new` saves the implementer's pre-review state BEFORE the review job starts (Eureka REQ-20), in
`<impl dossier>/reviews/<review id>/pre/`, the layout of the hand helper `g11_snap.sh`:

    diff.patch       `git diff <task base> -- .` of the implementer's working tree
    untracked/       copies of `git ls-files -o --exclude-standard` minus beacon / other tools' wiring and droppings
    spec.md          the implementer's spec
    review-spec.md   the review task's spec
    TAKEN            `taken <ISO UTC>, review job not started; base <sha>; worktree <path>`
    BASE             the task's own base then (`review_delta.own_base`: MERGE_HEAD / the merged main commit / base)
    TREE             the same state as a git tree object (`review_need.tree_of`; absent when that failed: then
                     `review_need.pre_tree` rebuilds it from diff.patch + untracked/); `--since-review` counts from it

`review apply` copies the review's own folder next to it (`orch_review._copy`: `findings.json` last, as its marker)."""
import os
import re
import shutil
import stat
import subprocess
import time

from . import review_delta, review_need

WIRING = re.compile(r"^(\.claude/|\.mcp\.json$|CLAUDE\.md\.beacon-bak|AGENTS\.md$|\.codex/|\.agents/)")


def _git(args, cwd):
    try:
        p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise OSError(f"git {' '.join(args[:2])}: no answer in 300 s")
    if p.returncode != 0:
        raise OSError(f"git {' '.join(args[:2])}: {(p.stderr or p.stdout).decode(errors='replace').strip()[-300:]}")
    return p.stdout


def special(folder, names):
    """Those of `names` in `folder` no copy can bring: sockets (a test board leaves `run/board.sock`), FIFOs, devices.
    A symbolic link is a link, whatever it names."""
    out = []
    for n in names:
        try:
            mode = os.lstat(os.path.join(folder, n)).st_mode
        except OSError:                          # gone, or not ours to see: the copy itself says so
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            out.append(n)
    return out


def take(impl, rid, review_spec, droppings=()):
    """Write `<impl>/reviews/<rid>/pre/`. -> its path. OSError when git or a copy fails (the caller removes the
    partial folder and refuses the review)."""
    d = impl.data
    wd, base = d.get("workdir") or "", d.get("base_commit") or ""
    pre = impl.p("reviews") / rid / "pre"
    pre.mkdir(parents=True, mode=0o700)          # FileExistsError: never over another snapshot
    if not os.path.isdir(wd):
        raise OSError(f"the implementer's working directory {wd!r} does not exist")
    (pre / "diff.patch").write_bytes(_git(["diff", *([base] if base else []), "--", "."], wd))
    skip = set(droppings or ())
    names = [n for n in _git(["ls-files", "-o", "--exclude-standard", "-z"], wd).decode(errors="surrogateescape")
             .split("\0") if n and not WIRING.match(n) and n not in skip
             and not any(n.startswith(x.rstrip("/") + "/") for x in skip)]
    (pre / "untracked").mkdir(mode=0o700)
    left_out = set(special(wd, names))
    for n in names:
        if n in left_out:
            continue
        dest = pre / "untracked" / n.rstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if n.endswith("/"):         # git lists an untracked nested repo as `sub/`: its files, not its .git
            shutil.copytree(os.path.join(wd, n), str(dest), symlinks=True,
                            ignore=lambda d, inside: [".git", *special(d, inside)])
        else:
            shutil.copy2(os.path.join(wd, n), str(dest), follow_symlinks=False)
    (pre / "spec.md").write_text(impl.read("spec.md"), encoding="utf-8")
    (pre / "review-spec.md").write_text(review_spec, encoding="utf-8")
    (pre / "BASE").write_text(review_delta.own_base(d) + "\n", encoding="utf-8")
    try:            # best effort: a review never fails for it (review_need.pre_tree rebuilds it)
        (pre / "TREE").write_text(review_need.tree_of(wd, droppings) + "\n", encoding="utf-8")
    except OSError:
        pass
    (pre / "TAKEN").write_text(f"taken {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}, review job not "
                               f"started; base {base}; worktree {wd}\n", encoding="utf-8")
    return pre


def drop(impl, rid):
    """Remove the snapshot of a review that was not created (a refused `review new` changes nothing)."""
    shutil.rmtree(str(impl.p("reviews") / rid), ignore_errors=True)
