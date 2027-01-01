# -*- coding: utf-8 -*-
"""Does a task's change need an independent review (Ve's policy, 2026-12-09)? It does when the change (the task's
working tree vs its base commit, untracked files included, beacon / other tools' wiring and `finish_exclude` left
out) has >= `review_min_lines` added + deleted lines (`git diff --numstat`, `*.md` files not counted) OR touches a
path matching its repo's `review_risk_paths` globs (`repoid.setting`; `**/` = any folders, `*` / `?`
never cross `/`). Docs-only changes, plans, review tasks (`review_of`), `--req` and token-audit tasks never need one.

A task of the short path (`task new --small`) has limits of its own until its first review or skip (`small_path.over`:
fewer lines, few files, `*.md` counted, no binary file; below them no review whatever `review_min_lines` says).

Never blocking: `tick` / `watch` / `board` show one attention line while a settled task needs a review and has none
(no task with `review_of` = it) and no `review skip` for its tree; `merge enqueue` / `task finish` print it. After a
review (or a skip), only the change since its pre-review snapshot (`pre/TREE`) or the skipped tree counts: a fix
round meeting the threshold gets `review new <task> --since-review <rev>`. From the third round on (two
reviewed trees, `late_round`; `review_late_rounds`) the line count asks for one only when the last finished review left
a high or medium finding (`left_severe`); a risk path always does; else one "no further review needed" line per
review. Every count is the task's OWN change: a merge of main brought into the task never counts (`review_delta`).

The tree state is a git tree object: a copy of the worktree's index, everything staged into the copy (only changed files
are hashed: the copy keeps the index's stat data), `git write-tree`; never the real index. Cost per `tick` / `watch`
round: one `git status` (stat only, `wt_sig`) per settled task. `<dossier>/review_need.json` keys it by (workdir,
last job id and status, the index's mtime, that status + its paths' size / mtime): one staging + one
`diff --numstat` per task state (a job, a commit, an edit); `merge enqueue` / `task finish` / `review skip` measure
afresh."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time

from . import gitsafe, jobs, model_table, repoid, review_delta, small_path, tasks, workflow_file

WIRING = (".claude", ".mcp.json", "CLAUDE.md.beacon-bak", "AGENTS.md", ".codex", ".agents")
GIT_TIMEOUT = 120
_RX = {}


class GitError(OSError):
    pass


def _git(args, cwd, index=None, data=None):
    env = dict(os.environ, GIT_INDEX_FILE=index) if index else None
    try:
        p = gitsafe.run(args, cwd, env=env, input=data, timeout=GIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError, gitsafe.Unsafe) as e:
        raise GitError(f"git {' '.join(args[:2])}: {e}")
    if p.returncode != 0:
        raise GitError(f"git {' '.join(args[:2])}: {(p.stderr or p.stdout).decode(errors='replace').strip()[-300:]}")
    return p.stdout


# --- the threshold -------------------------------------------------------------------------------------------------
def glob_re(pat):
    if pat not in _RX:
        out, i = [], 0
        while i < len(pat):
            if pat.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
            elif pat.startswith("**", i):
                out.append(".*")
                i += 2
            else:
                out.append({"*": "[^/]*", "?": "[^/]"}.get(pat[i]) or re.escape(pat[i]))
                i += 1
        _RX[pat] = re.compile("".join(out) + r"\Z")
    return _RX[pat]


def risk_globs(cfg, repo):
    said = workflow_file.get(repo, "review_risk_paths")         # None: its WORKFLOW.md says nothing
    return list(repoid.setting(cfg.get("review_risk_paths"), repo, strict=False) or () if said is None else said)


def min_lines(cfg):
    return int(cfg.get("review_min_lines") or 100)


def measure(cfg, repo, rows):
    """rows: [(added, deleted, path)] -> {"lines", "risk": the first changed path matching a risk glob, "files", "docs_only", "all_lines",
    "any_risk", "eye": lines judged by eye, not in "lines"}. `*.md` files count only for `all_lines` and `any_risk`; WORKFLOW.md is a risk path."""
    code = [r for r in rows if not r[2].endswith(".md") or r[2] == workflow_file.NAME]
    by_eye = workflow_file.by_eye(cfg, repo, [p for _, _, p in code])
    eye, code = sum(a + b for a, b, p in code if p in by_eye), [r for r in code if r[2] not in by_eye]
    rx = [glob_re(g) for g in (*risk_globs(cfg, repo), workflow_file.NAME)]
    risk = [p for _, _, p in rows if any(r.match(p) for r in rx)]
    return {"lines": sum(a + b for a, b, _ in code), "files": len(rows), "docs_only": bool(rows) and not code,
            "risk": next((p for p in risk if not p.endswith(".md") or p == workflow_file.NAME), ""), "eye": eye,
            "all_lines": sum(a + b for a, b, _ in rows), "any_risk": next(iter(risk), "")}      # `small_path.over`


def meets(cfg, m):
    return bool(m and m["files"]) and not m["docs_only"] and (m["lines"] >= min_lines(cfg) or bool(m["risk"]))


def exempt(d):
    """Why a task never needs a review, or ""."""
    for key, why in (("review_of", "a review"), ("req", "an Eureka task"), ("token_audit", "a token-audit task")):
        if d.get(key):
            return why
    return "a plan" if d.get("mode") == "plan" else ""


# --- git trees -----------------------------------------------------------------------------------------------------
def numstat(wd, a, b):
    """[(added, deleted, path)] from tree-ish `a` to `b` (binary files: 0, 0)."""
    out = []
    for rec in _git(["diff", "--numstat", "-z", "--no-renames", a, b], wd).decode(errors="surrogateescape").split("\0"):
        parts = rec.split("\t", 2)
        if len(parts) == 3:
            out.append((int(parts[0]) if parts[0].isdigit() else 0, int(parts[1]) if parts[1].isdigit() else 0,
                        parts[2]))
    return out


def index_path(wd):
    """The worktree's index file (a linked worktree's `.git` is a `gitdir:` file), without running git."""
    g = os.path.join(wd, ".git")
    if os.path.isfile(g):
        with open(g, encoding="utf-8", errors="replace") as fh:
            line = fh.readline().strip()
        if line.startswith("gitdir:"):
            return os.path.join(os.path.join(wd, line[7:].strip()), "index")
    return os.path.join(g, "index")


def tree_of(wd, exclude=(), wiring=WIRING):
    """The working tree as a git tree object (`wiring` and `exclude` left out), the real index untouched. -> sha.
    As `git add -A -- . <_skip>` would stage it; that exits 1 when a path to leave out is there and in .gitignore."""
    tmp = tempfile.mkdtemp(prefix="ccbneed.")
    try:
        idx = os.path.join(tmp, "index")
        if os.path.isfile(index_path(wd)):
            shutil.copy2(index_path(wd), idx)       # with its time: git looks again into a file as new as the index
        if _git(["ls-files", "-z"], wd, idx):               # what git knows: changed, deleted
            _git(["add", "-u", "--", ".", *_skip(exclude, wiring)], wd, idx)
        new = _git(["ls-files", "-o", "--exclude-standard", "-z", "--", ".", *_skip(exclude, wiring)], wd, idx)
        if new:             # a nested repo is listed as `sub/`; --replace: a file where a folder with a left-out path was
            names = b"".join(n.rstrip(b"/") + b"\0" for n in new.split(b"\0") if n)
            _git(["update-index", "--add", "--replace", "--remove", "-z", "--stdin"], wd, idx, data=names)
        return _git(["write-tree"], wd, idx).decode().strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _exclude(cfg):
    return [x for x in cfg.get("finish_exclude") or () if isinstance(x, str)]


def pre_tree(impl, rid, check=False):
    """The tree of review `rid`'s pre-review snapshot: `pre/TREE` (written by `review_snap.take`), else (an older
    snapshot, or its object pruned: `check`) rebuilt from `diff.patch` + `untracked/` on the base and saved. None:
    no snapshot, or it cannot be rebuilt (a binary patch)."""
    pre, d = impl.p("reviews") / rid / "pre", impl.data
    if not (pre / "TAKEN").is_file():
        return None
    try:
        sha = (pre / "TREE").read_text(encoding="utf-8").strip()
        if sha and (not check or _git(["cat-file", "-t", sha], d["workdir"]).strip() == b"tree"):
            return sha
    except (OSError, KeyError):
        pass
    try:
        sha = _rebuild(d["workdir"], d.get("base_commit") or "HEAD", str(pre))
    except (OSError, KeyError):
        return None
    tmp = pre / f"TREE.{os.getpid()}.tmp"
    tmp.write_text(sha + "\n", encoding="utf-8")
    os.replace(str(tmp), str(pre / "TREE"))
    return sha


def _rebuild(wd, base, pre):
    tmp = tempfile.mkdtemp(prefix="ccbpre.")
    try:
        idx = os.path.join(tmp, "index")
        _git(["read-tree", base], wd, idx)
        patch = os.path.join(pre, "diff.patch")
        if os.path.getsize(patch):
            _git(["apply", "--cached", patch], wd, idx)
        root, info = os.path.join(pre, "untracked"), []
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, root)
                if os.path.islink(full):
                    sha = _git(["hash-object", "-w", "--stdin"], wd, data=os.readlink(full).encode()).decode().strip()
                    info.append(f"120000 {sha}\t{rel}")
                else:
                    sha = _git(["hash-object", "-w", "--", full], wd).decode().strip()
                    info.append(f"{'100755' if os.access(full, os.X_OK) else '100644'} {sha}\t{rel}")
        if info:
            _git(["update-index", "--add", "--index-info"], wd, idx, data=("\n".join(info) + "\n").encode())
        return _git(["write-tree"], wd, idx).decode().strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- the check -----------------------------------------------------------------------------------------------------
def _skip(exclude, wiring=WIRING):
    return [f":(exclude){x.rstrip('/')}" for x in (*wiring, *exclude) if x.strip("/")]


def wt_sig(wd, exclude=(), wiring=WIRING):
    """A cheap signature of the working tree's uncommitted state: `git status` (no index write, no file read but
    racy ones) + each listed path's (size, mtime_ns). Changes with any edit after the last job (review F2)."""
    out = _git(["--no-optional-locks", "status", "--porcelain", "-z", "-uall", "--no-renames", "--", ".",
                *_skip(exclude, wiring)], wd)
    h = hashlib.sha256(out)
    for rec in out.split(b"\0"):
        if len(rec) > 3:
            try:
                st = os.lstat(os.path.join(os.fsencode(wd), rec[3:]))
                h.update(b"%d %d\0" % (st.st_size, st.st_mtime_ns))
            except OSError:
                h.update(b"-\0")
    return h.hexdigest()


def _key(cfg, t):
    d, j = t.data, t.last_job
    try:
        mt = os.stat(index_path(d["workdir"])).st_mtime_ns
    except OSError:
        mt = 0
    return [d["workdir"], d.get("base_commit") or "", j.id if j else "", j.status() if j else "", mt,
            wt_sig(d["workdir"], _exclude(cfg))]


def _kept(t):
    return tasks.store_plans().need(t) if tasks.on() else jobs.read_json(t.p("review_need.json"), {}) or {}


def _keep(t, c):
    tasks.store_plans().set_need(t, c) if tasks.on() else jobs.write_json(t.p("review_need.json"), c)


def now_tree(cfg, t, fresh=False):
    """The task's tree now: cached in `review_need.json` by `_key` unless `fresh`."""
    key, c = _key(cfg, t), _kept(t)
    if not fresh and c.get("key") == key and c.get("tree"):
        return c["tree"]
    tree = tree_of(t.data["workdir"], _exclude(cfg))
    _keep(t, {"key": key, "tree": tree})      # atomic: two panes' ticks write the same content
    return tree


def _measured(cfg, t, obase, frm, cbase, to):
    """measure() of the own-change delta (`review_delta.rows`), cached beside the tree (commits and trees are
    immutable: the four shas are the whole key)."""
    pair = f"{frm}..{to}" if obase == cbase else f"{obase}:{frm}..{cbase}:{to}"
    pair += f"@{s}" if (s := workflow_file.stamp(t.data.get("repo") or t.data["workdir"])) else ""      # its settings are part of the answer
    m = (_kept(t).get("m") or {}).get(pair)
    if m is None:
        rows = review_delta.rows(t.data["workdir"], obase, frm, cbase, to)
        if small_path.is_small(t.data):
            rows = small_path.own_rows(t.data["workdir"], frm, to, rows)
        m = measure(cfg, t.data.get("repo") or t.data["workdir"], rows)
        if small_path.is_small(t.data):
            m["binary"] = small_path.binaries(t.data["workdir"], frm, to, rows)
        c = _kept(t)
        if c.get("tree") == to:
            _keep(t, dict(c, m={pair: m}))
    return m


def reviews_of(tid, all_t=None):
    return [r for r in (tasks.all_tasks() if all_t is None else all_t) if r.data.get("review_of") == tid]


def left_severe(t, rid):
    """Why review `rid`'s findings still ask for another round, or "" (only low ones, or none, became problems):
    the worst high / medium finding that `review apply` turned into a problem. What cannot be read (no or a broken
    `findings.json`, an unknown severity, a finding not applied yet) counts as medium: never less review for it."""
    try:
        found = jobs.read_json(t.p("reviews") / rid / "findings.json", None)
    except OSError:
        found = None
    if not isinstance(found, list) or not all(isinstance(f, dict) and isinstance(f.get("id"), str) for f in found):
        return "the last review's findings are unreadable, counted as medium"
    rec = (t.data.get("reviews") or {}).get(rid)
    done = rec.get("findings") if isinstance(rec, dict) else None
    done = done if isinstance(done, dict) else {}
    sev = {f["id"]: f.get("severity") for f in found}
    # no result yet, or undecided: it may still become a problem; a skipped / not reproduced one never did
    left = [fid for fid in {**sev, **done} if re.match(r"P\d|undecided", str(done.get(fid, "P0")))]
    worst = {sev.get(fid) if sev.get(fid) in ("high", "medium", "low") else "unknown" for fid in left}
    for s in ("high", "medium"):
        if s in worst:
            return f"the last review left a {s} finding"
    return "the last review left a finding of unknown severity, counted as medium" if "unknown" in worst else ""


def late_round(t, reviews):
    """None before the late rounds, else (the last finished review, why another one is needed or ""). A round is one
    reviewed tree: finished reviews of the same tree (two focuses) count once and the worst of their findings decides;
    an unfinished or abandoned review is no round. Unreadable snapshots count as one tree together."""
    trees = {}                                      # tree -> [(when, review id)]
    for r in reviews:
        if r.status() == "done":
            taken = t.p("reviews") / r.id / "pre" / "TAKEN"
            when = taken.stat().st_mtime if taken.is_file() else 0
            trees.setdefault(pre_tree(t, r.id), []).append((when, r.id))
    if len(trees) < 2:
        return None
    last = max(trees.values(), key=max)
    whys = [left_severe(t, rid) for _when, rid in last]
    return max(last)[1], max(whys, key=lambda w: (" high " in w, " medium finding" in w, w))


def check(cfg, t, reviews=None, fresh=False):
    """None, or {"kind": "need" | "fix" | "none" (the late-round rule: no further review), "rev", "lines", "risk",
    "tree", "line", "part", "sig"}; "none" too when all is judged by eye. GitError / OSError propagate (`warning` swallows them)."""
    d = t.data
    if exempt(d) or not d.get("workdir") or not d.get("base_commit") or not os.path.isdir(d["workdir"]):
        return None
    now = now_tree(cfg, t, fresh)
    reviews = reviews_of(t.id) if reviews is None else reviews
    refs = []                                       # (when, rev or "", from-tree, its own base)
    for r in reviews:
        taken = t.p("reviews") / r.id / "pre" / "TAKEN"
        if taken.is_file():
            refs.append((taken.stat().st_mtime, r.id, None, review_delta.ref_base(t, r.id)))
    if reviews and not refs:
        return None                                 # reviewed before snapshots existed: nothing to compare with
    skip = d.get("review_skip") or {}
    if skip.get("tree"):
        refs.append((float(skip.get("ts") or 0), "", skip["tree"], skip.get("base") or d["base_commit"]))
    rev = max((x for x in refs if x[1]), key=lambda x: x[0], default=(0, "", None))[1]    # the latest review
    last = max(refs, key=lambda x: x[0], default=None)        # what the change counts from: base, review or skip
    cbase = review_delta.own_base(d)                # main merged in: its code never counts (review_delta)
    obase = cbase if last is None else last[3]
    frm = cbase if last is None else (last[2] or pre_tree(t, last[1]))
    if not frm:
        return None
    try:
        m = _measured(cfg, t, obase, frm, cbase, now)
    except GitError:
        if not (last and last[1]):
            raise
        frm = pre_tree(t, last[1], check=True)      # the snapshot's object was pruned: rebuilt once
        m = _measured(cfg, t, obase, frm, cbase, now) if frm else None
    small = small_path.over(cfg, m) if last is None and small_path.is_small(d) else None
    if not small and (small is not None or not meets(cfg, m)):     # the short path's own limits, until a review or a skip
        return workflow_file.eye_note(t, m, min_lines(cfg), now) if small is None else None
    since = "" if last is None else f" since {last[1]}" if last[1] else " since the skip"
    why = f"{m['lines']} changed lines{since}" + (f"; risk: {m['risk']}" if m["risk"] else "")
    why = f"small path: {small}: the normal path's review" if small else why
    late = late_round(t, reviews) if rev and cfg.get("review_late_rounds", True) else None
    if late:
        judged, severe = late                       # `rev` may be a later review that never finished
        if not severe and not m["risk"]:            # one signal per review, not per tree: said once
            part = f"no further review needed (only low findings left by {judged}, {m['lines']} changed lines{since})"
            return {"kind": "none", "rev": judged, "lines": m["lines"], "risk": "", "tree": now, "part": part,
                    "line": f"{t.id}: {part}", "sig": f"review:none:{judged}"}
        why += f", {severe}" if severe else ""
    part = f"{'fix round needs review' if rev else 'review needed'} ({why}) -> {workflow_file.rounds_note(t, reviews) or model_table.review_cmd(cfg, t, rev)}"
    return {"kind": "fix" if rev else "need", "rev": rev, "lines": m["lines"], "risk": m["risk"], "tree": now,
            "part": part, "line": f"{t.id}: {part}", "sig": f"review:{'fix' if rev else 'need'}:{rev}:{now}"}


def settled(v):
    """A board view whose problems are all settled with nothing open for the worker or the orchestrator's verify."""
    probs = v.get("problems") or []
    return (v["status"] in ("review", "needs_orchestrator") and bool(probs)
            and all(p["status"] in ("done", "abandoned") for p in probs)
            and not (v["questions"] or v["pending"] or v.get("verifying") or v.get("proposed")))


def warning(cfg, t, reviews=None, fresh=False):
    """check() that never raises (the board and a finish never fail for it)."""
    try:
        return check(cfg, t, reviews, fresh)
    except Exception:  # noqa: BLE001 - a warning only: an unreadable tree shows nothing
        return None


def of_view(cfg, t, v, ts, rcache):
    """`warning` of a settled task, else None. `ts`: every task; {impl id: its reviews} is built once
    per board into `rcache` (one task.json read per task, only when a task is settled)."""
    if not settled(v) or exempt(t.data):
        return None
    if "reviews_of" not in rcache:
        rcache["reviews_of"] = {}
        for r in ts:
            of = r.data.get("review_of")
            if of:
                rcache["reviews_of"].setdefault(of, []).append(r)
    return warning(cfg, t, rcache["reviews_of"].get(t.id, []))


def skip(cfg, t, why):
    """`review skip`: record the decision for the current tree (task.json `review_skip`, decisions.md). -> lines."""
    why = (why or "").strip()
    if len(why) < 8:
        raise ValueError("--why must say why (at least 8 characters)")
    d = t.data
    if d.get("mode") == "plan" or not d.get("workdir") or not os.path.isdir(d["workdir"]):
        raise ValueError(f"{t.id} has no working tree to skip a review of")
    tree = now_tree(cfg, t, fresh=True)
    base = review_delta.own_base(d)
    with tasks.together([t]):
        t.update(review_skip={"tree": tree, "base": base, "ts": time.time(), "at": jobs.now_iso(), "why": why})
        t.log_decision("review skip", t.id, f"no independent review for tree {tree[:12]}", why)
    return [f"{t.id}: review skipped for its current tree ({tree[:12]}); a later change meeting the threshold "
            "warns again"]


def check_base(impl, base):
    """`review new --base`: a commit that is an ancestor of the implementer's HEAD. -> its full sha."""
    wd = impl.data["workdir"]
    try:
        if base.startswith("-"):
            raise GitError("an option, not a commit")
        sha = _git(["rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"], wd).decode().strip()
    except OSError:
        raise ValueError(f"--base {base!r} is not a commit in {wd}")
    try:
        _git(["merge-base", "--is-ancestor", sha, "HEAD"], wd)
    except OSError:
        raise ValueError(f"--base {base} is not an ancestor of {impl.id}'s HEAD")
    return sha


def check_since(cfg, impl, rev):
    """`review new --since-review`: a review of `impl` with a pre-review snapshot -> {"rev", "patch" (bytes),
    "lines", "how"}: the fix round's own-change delta from that snapshot to the implementer's tree now."""
    if rev.data.get("review_of") != impl.id:
        raise ValueError(f"{rev.id} is not a review of {impl.id}")
    frm = pre_tree(impl, rev.id, check=True)
    if not frm:
        raise ValueError(f"review {rev.id} has no usable pre-review snapshot ({impl.p('reviews')}/{rev.id}/pre/)")
    wd = impl.data["workdir"]
    try:
        now = tree_of(wd, _exclude(cfg))
        obase, cbase = review_delta.ref_base(impl, rev.id), review_delta.own_base(impl.data)
        patch, rows = review_delta.patch(wd, obase, frm, cbase, now)
        m = measure(cfg, impl.data.get("repo") or wd, rows)
    except OSError as e:
        raise ValueError(f"the fix round's diff failed ({e})")
    if obase == cbase:
        how = (f"`git diff` from {rev.id}'s pre-review snapshot to the implementer's tree when this review started, "
               f"both sides on base {cbase[:12]}")
    else:
        how = (f"main was merged in since: an interdiff of the task's own patch, the one {rev.id} saw (its snapshot "
               f"vs {obase[:12]}) against the one now (the tree vs {cbase[:12]}); main's code is not in it")
    return {"rev": rev.id, "patch": patch, "lines": m["lines"], "how": how, "own_base": cbase}
