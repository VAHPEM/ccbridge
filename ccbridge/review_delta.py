# -*- coding: utf-8 -*-
"""The task's OWN change, never main's (review_need's fix-round delta, `review new --since-review`).

When main moved, a worker merges it into the task (a staged `git merge --no-commit --no-ff main`: MERGE_HEAD), or the
merge queue's finish_prepare commits that merge on the task branch. The tree then holds main's code too, so a plain
tree diff since the last review would count it. The task's own patch is its tree against its OWN base (`own_base`):
MERGE_HEAD while a merge of the base branch is staged (a merge of anything else, a side branch of the worker's own, is the
task's change), else the merge-base of HEAD with the task's base branch when the branch already
holds a merge of it, else the task's base commit. A review records that base in `pre/BASE` (older snapshots: the base
commit, the base of their `diff.patch`), a `review skip` in `review_skip.base`.

Same base on both sides: the tree diff, as before. Different bases: an interdiff by file of the two own patches
(`git diff -U0`), compared as multisets: only the added / removed lines that differ between them count, so main's
code never does, nor own hunks main merely reordered. A binary
file counts (0 lines) when its post-image differs; a mode change when its mode lines differ."""
import os
import re
from collections import Counter

from . import review_need

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_META = ("new file mode", "deleted file mode", "old mode", "new mode", "Binary files", "GIT binary patch")


def own_base(d):
    """The commit the task's own patch is taken against now (module doc)."""
    wd, base = d["workdir"], d.get("base_commit") or ""
    try:
        with open(os.path.join(os.path.dirname(review_need.index_path(wd)), "MERGE_HEAD"), encoding="ascii",
                  errors="replace") as fh:
            mh = fh.readline().strip()
        if _SHA.match(mh) and d.get("base_branch"):
            review_need._git(["merge-base", "--is-ancestor", mh, d["base_branch"]], wd)     # else: not main's code
            return mh
    except OSError:                     # no merge, not of the base branch, or git cannot say: count more, never less
        pass
    if not (base and d.get("worktree") and d.get("base_branch")):
        return base
    try:
        mb = review_need._git(["merge-base", "HEAD", d["base_branch"]], wd).decode().strip()
        if mb and mb != base:
            review_need._git(["merge-base", "--is-ancestor", base, mb], wd)      # else: main was rewritten
            return mb
    except OSError:
        pass
    return base


def ref_base(impl, rid):
    """The own base of review `rid`'s pre-review snapshot."""
    try:
        sha = (impl.p("reviews") / rid / "pre" / "BASE").read_text(encoding="utf-8").strip()
        if _SHA.match(sha):
            return sha
    except OSError:
        pass
    return impl.data.get("base_commit") or ""


def _unquote(s):
    if s.startswith('"') and s.endswith('"'):
        import codecs
        return codecs.escape_decode(s[1:-1].encode("utf-8", "surrogateescape"))[0].decode("utf-8", "surrogateescape")
    return s


def _path(header):
    """`diff --git a/P b/P` (no renames: both names equal) -> P, quoted names too."""
    rest = header[len("diff --git "):]
    return _unquote(rest[:(len(rest) - 1) // 2])[2:]


def files(wd, a, b):
    """{path: (meta, [+/- lines])}: the patch from tree-ish `a` to `b`, by file."""
    out, cur, hunk = {}, None, False
    raw = review_need._git(["-c", "core.quotepath=off", "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff",
                            "--no-textconv", "--full-index", "--src-prefix=a/", "--dst-prefix=b/", a, b], wd)
    for line in raw.decode("utf-8", "surrogateescape").split("\n"):
        if line.startswith("diff --git "):
            cur, hunk = ([], []), False
            out[_path(line)] = cur
        elif cur is None:
            continue
        elif line.startswith("@@"):
            hunk = True
        elif hunk and line[:1] in "+-" and line:
            cur[1].append(line)
        elif hunk and line.startswith("\\") and cur[1]:
            cur[1][-1] += "\n\\ no newline"
        elif line.startswith(_META):
            cur[0].append(line)
        elif line.startswith("index "):
            cur[0].append("post " + line.split("..", 1)[-1].split(" ")[0])      # kept for binary files only
    for meta, _body in out.values():
        if not any(m.startswith(("Binary", "GIT binary")) for m in meta):
            meta[:] = [m for m in meta if not m.startswith("post ")]
        else:
            meta[:] = [m for m in meta if not m.startswith(("Binary", "GIT binary"))] + ["binary"]
    return out


def _moved_out(o, n):
    """Own +/- lines as multisets, so hunks main reordered never count: -> (deleted, added), in patch order."""
    co, cn = Counter(o), Counter(n)
    gone, came = co - cn, cn - co
    return _take(o, gone), _take(n, came)


def _take(seq, want):
    out, want = [], Counter(want)
    for x in seq:
        if want[x] > 0:
            want[x] -= 1
            out.append(x)
    return out


def interdiff(wd, obase, otree, cbase, ctree):
    """-> ({path: (old, new)} of the files whose own change differs, rows [(added, deleted, path)])."""
    old, new = files(wd, obase, otree), files(wd, cbase, ctree)
    empty, diffs, rows = ([], []), {}, []
    for p in sorted(set(old) | set(new)):
        o, n = old.get(p, empty), new.get(p, empty)
        if o == n:
            continue
        gone, came = _moved_out(o[1], n[1])
        if not (gone or came) and o[0] == n[0]:
            continue                                  # the same own lines, only reordered by main's moves
        diffs[p] = (o, n)
        rows.append((len(came), len(gone), p))
    return diffs, rows


def rows(wd, obase, otree, cbase, ctree):
    """The own-change delta from (`obase`, `otree`) to (`cbase`, `ctree`): [(added, deleted, path)]."""
    if obase == cbase:
        return review_need.numstat(wd, otree, ctree)
    return interdiff(wd, obase, otree, cbase, ctree)[1]


def patch(wd, obase, otree, cbase, ctree):
    """The reviewer's delta patch: the tree diff (same base), else the interdiff text. -> (bytes, rows)."""
    if obase == cbase:
        return (review_need._git(["diff", "--binary", "--no-renames", otree, ctree], wd),
                review_need.numstat(wd, otree, ctree))
    diffs, rws = interdiff(wd, obase, otree, cbase, ctree)
    out = []
    for p, (o, n) in diffs.items():
        out.append(f"interdiff {p}  (-: the patch the review saw vs {obase[:12]}; +: the own patch now vs "
                   f"{cbase[:12]})")
        out += [f"  {m}" for m in sorted(set(o[0]) ^ set(n[0]))]
        gone, came = _moved_out(o[1], n[1])
        out += [f"-{x.split(chr(10))[0]}" for x in gone] + [f"+{x.split(chr(10))[0]}" for x in came]
    return ("\n".join(out) + "\n").encode("utf-8", "surrogateescape"), rws
