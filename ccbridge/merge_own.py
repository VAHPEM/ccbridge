# -*- coding: utf-8 -*-
"""The task's own patch as `task finish` would commit it, and whether a review saw exactly that (`merge_rule`).

`look`: the commit finish would make (`mergetry.commit_of`: `.claude/` and `*.md` are in it, the wiring a finish removes
is not) against the task's own base (`review_delta.own_base`: main's code is not in it, a side branch the worker merged in
is). `unseen`: the files where this differs from what the review's snapshot (`pre/TREE` on `pre/BASE`) held. A file main
did not touch since must be the same file. One main changed too must have the same own lines, added and removed, in the same
order, and be what git's own merge of the reviewed file with main gives (a line of the task moved to another place has the
same lines); where that merge has a conflict it counts as not seen. What the snapshot leaves out (`review_need.WIRING`) and finish would commit
counts as not seen. `hidden`: what the reviewer of a fix round was not shown."""
import bisect
import collections
import hashlib
import json
import os
import subprocess
import tempfile

from . import harness, mergetry, review_delta, review_need
from .review_need import _git

# base, tree: shas; changes: {path: (old mode, new mode, old blob, new blob)}; files: `review_delta.files` of the same two
Work = collections.namedtuple("Work", "base tree changes files")


def changes(wd, a, b):
    """{path: (old mode, new mode, old blob, new blob)} from tree-ish `a` to `b`; a rename is a file gone and a new one."""
    raw = _git(["diff-tree", "-r", "-z", "--raw", "--no-abbrev", "--no-renames", a, b], wd)
    parts, out = raw.decode("utf-8", "surrogateescape").split("\0"), {}
    for head, path in zip(parts[::2], parts[1::2]):
        om, nm, old, new = head.lstrip(":").split(" ")[:4]
        out[path] = (om, nm, old, new)
    return out


def tree_sha(wd, ref):
    return _git(["rev-parse", "--verify", "-q", f"{ref}^{{tree}}"], wd).decode().strip()


def look(cfg, t):
    """-> Work: what finish would commit now. Raises when git cannot say."""
    d = t.data
    wd, base = d["workdir"], review_delta.own_base(d)
    if not base:
        raise ValueError("the task has no base commit")
    tree = tree_sha(wd, mergetry.commit_of(wd, d, cfg))
    return Work(base, tree, changes(wd, base, tree), review_delta.files(wd, base, tree))


def fingerprint(work):
    """The own patch alone, by file, its lines in order: the same on another base when main was merged in cleanly."""
    text = json.dumps([[p, *work.files[p]] for p in sorted(work.files)])        # ASCII: odd file names too
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def same_tree(wd, a, b):
    """The trees are equal, but for blank lines at the end of CLAUDE.md, which only beacon's teardown decides."""
    if a == b:
        return True
    diff = changes(wd, a, b)
    if set(diff) != {harness.RULES_FILE}:
        return False
    om, nm, old, new = diff[harness.RULES_FILE]
    return om == nm == "100644" and harness._same(_blob(wd, old), _blob(wd, new))


def _blob(wd, sha):
    return b"" if not sha.strip("0") else _git(["cat-file", "blob", sha], wd)


def _wiring(wd, d, path, entry):
    """A change in the review's snapshot that is only wiring a finish takes away (`entry`: `changes`)."""
    if path == harness.RULES_FILE:
        old, new = (_blob(wd, sha) for sha in entry[2:])
        return harness._same(harness.BLOCK.sub(b"", old), harness.BLOCK.sub(b"", new))
    return harness.left_out(path) or ".beacon-bak" in os.path.basename(path) or (
        entry[1] == "120000" and path in (d.get("linked") or ()))


def _merged(wd, seen, now):
    """git's own merge of the reviewed file with main's -> its content, or None: a conflict. Raises for what it cannot merge
    (a binary file)."""
    with tempfile.TemporaryDirectory(prefix="ccbown.") as tmp:
        names = []
        for name, sha in (("mine", seen[3]), ("base", seen[2]), ("main", now[2])):
            names.append(os.path.join(tmp, name))
            with open(names[-1], "wb") as fh:
                fh.write(_blob(wd, sha))
        p = subprocess.run(["git", "merge-file", "-p", "-q", *names], cwd=tmp, capture_output=True,
                           timeout=review_need.GIT_TIMEOUT)
    if p.returncode < 0 or p.returncode > 127:      # 1..127: that many conflicts; else an error
        raise ValueError("git cannot merge the file")
    return None if p.returncode else p.stdout


def _merges_to(wd, seen, now):
    """git's own merge of the reviewed file with main's gives the file as it is now. A conflict: the worker settled it by
    hand, nothing proves where the own lines belong, so no."""
    if not all(x.strip("0") for x in (*seen[2:], *now[2:])) or seen[0] != now[0] or seen[1] != now[1]:
        return seen[:2] == now[:2]          # new or gone in both: the lines say it all
    try:
        merged = _merged(wd, seen, now)
    except ValueError:
        return False
    return merged is not None and merged == _blob(wd, now[3])


def unseen(t, rid, work):
    """The files whose own change now is not the one review `rid` saw, [] = it saw exactly this work."""
    d = t.data
    wd, tree, base = d["workdir"], review_need.pre_tree(t, rid, check=True), review_delta.ref_base(t, rid)
    if not tree or not base:
        raise ValueError(f"the snapshot of review {rid} cannot be read")
    seen, seen_files, out = changes(wd, base, tree), None, []
    for p in sorted(set(seen) | set(work.changes)):
        o, n = seen.get(p), work.changes.get(p)
        if n is None:
            same = _wiring(wd, d, p, o)
        elif o is None:
            same = False
        elif (o[0], o[2]) == (n[0], n[2]):          # main did not touch it
            same = o == n
        else:
            seen_files = review_delta.files(wd, base, tree) if seen_files is None else seen_files
            same = p in work.files and seen_files.get(p) == work.files[p] and _merges_to(wd, o, n)
        if not same:
            out.append(p)
    return out


def _in_order(old, new):
    """The lines both have (as multisets) stand in the same order in both: the longest common subsequence holds them all."""
    at, tails = collections.defaultdict(list), []
    for i in range(len(new) - 1, -1, -1):
        at[new[i]].append(i)
    for x in old:
        for i in at.get(x, ()):
            k = bisect.bisect_left(tails, i)
            tails[k:k + 1] = [i]
    return len(tails) == sum((collections.Counter(old) & collections.Counter(new)).values())


def _all_shown(wd, seen, now, old, new):
    """The interdiff of a file's own patches `old` and `new` (`review_delta.files`) shows every line that differs between the
    file now and git's own merge of the reviewed file with main's. A line that only moved past main's code is in that
    difference and not in the interdiff. A conflict: nobody can say, so no."""
    if not now[3].strip("0") or (seen[2] == now[2] and "binary" in new[0]):     # gone now, or named as a whole
        return True
    if not (seen[2].strip("0") or now[2].strip("0")):       # new in both: all its lines are own ones, `_in_order` says it
        return True
    if seen[2] == now[2]:                                   # main did not touch it
        merged = seen[3]
    else:
        try:
            text = _merged(wd, seen, now)
        except ValueError:
            return False
        if text is None:
            return False
        merged = _git(["hash-object", "-w", "--stdin"], wd, data=text).decode().strip()
    if merged == now[3]:
        return True
    if not merged.strip("0"):
        return False
    o, n = collections.Counter(old[1]), collections.Counter(new[1])
    shown = n - o
    for x, k in (o - n).items():            # an own line taken back is the opposite change of the file
        shown["-+"[x[0] == "-"] + x[1:]] += k
    differs = collections.Counter(x for _m, body in review_delta.files(wd, merged, now[3]).values() for x in body)
    return bool(differs) and not differs - shown            # none: two blobs git shows no lines of


def hidden(t, older, newer):
    """The files whose own lines changed their order or place between the snapshots of two reviews without a word of it in
    the patch the later reviewer got (`review_delta.interdiff`: lines as multisets, once main was merged in)."""
    wd = t.data["workdir"]
    (abase, atree), (bbase, btree) = ((review_delta.ref_base(t, r), review_need.pre_tree(t, r, check=True))
                                      for r in (older, newer))
    if not (abase and atree and bbase and btree):
        raise ValueError(f"the snapshot of review {older} or {newer} cannot be read")
    if abase == bbase:                  # a plain diff of the two trees: it shows everything
        return []
    was, now, out = changes(wd, abase, atree), changes(wd, bbase, btree), []
    fwas, fnow = review_delta.files(wd, abase, atree), review_delta.files(wd, bbase, btree)
    shown = review_delta.interdiff(wd, abase, atree, bbase, btree)[0]
    for p in sorted(set(was) & set(now)):       # one of a single side is in the patch, all its lines
        o, n = was[p], now[p]
        if p in shown:
            same = _in_order(fwas[p][1], fnow[p][1]) and _all_shown(wd, o, n, fwas[p], fnow[p])
        elif (o[0], o[2]) == (n[0], n[2]):      # main did not touch it
            same = o == n
        else:
            same = fwas.get(p) == fnow.get(p) and _merges_to(wd, o, n)
        if not same:
            out.append(p)
    return out
