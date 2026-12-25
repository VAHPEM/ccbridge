# -*- coding: utf-8 -*-
"""The independent review loop in two commands. `review new IMPL`: a review task (fresh context, its own worktree,
the implementer's plan, `--no-ab`) whose generated spec and checklist hold the findings contract
(`review_check`). `review apply IMPL --review REV`: the review's folder copied into the implementer's dossier,
each demo run on the implementer's tree, a reproduced finding becomes a problem (`add_problem`: its verify runs
the demo copy and must fail now), `## Round N` appended to the implementer's spec, the task continued, the review
finished with --no-commit. Idempotent by finding id (task.json `reviews`)."""
import hashlib
import os
import re
import shlex
import shutil

from . import box, config, jobs, ledgerio, localmodel, review_check, review_need, review_snap, rulepack, tasks
from .orch_base import OperationFailed, OrchestratorError, refuse_inside_worker
from .orch_finish import droppings_in, finish_task
from .orch_problems import _norm, _state, add_problem, set_verify
from .orch_tasks import continue_task, create_task

DEMO_TIMEOUT = 600          # seconds one demo may run in `review apply` (its process group is killed after)
RSYNC = "rsync -a --exclude .claude --exclude .mcp.json --exclude .git"
CHECKER = os.path.abspath(review_check.__file__)
CANDIDATE = '"${BEACON_CANDIDATE:-$PWD}"'

CONTRACT_TEXT = """## Findings contract (`ccbridge review apply` reads exactly these files; anything else is refused)
- `review/SUMMARY.md`: every finding (or "no findings") and what you checked.
- `review/findings.json`: a JSON list, `[]` when there are no findings, else one object per finding:
  `{"id": "F1", "severity": "high|medium|low", "title": "...", "where": "file:line", "demo": "F1_demo.sh",
  "tests": ["tests/x.py::name", ...]}`. `tests`: the tests that must pass once it is fixed (existing or ones the
  fix must add; `[]` when none); ids F1, F2, ... in order.
- `review/F<n>.md`: what is wrong, where (`file:line`), severity, why it matters, how to fix it.
- `review/F<n>_demo.sh` (executable): hermetic (temp dirs, `HOME` / `CCBRIDGE_HOME` pointing at temp dirs, fakes;
  never the real `~/.ccbridge`, `~/beacon-runs` or any real repo), takes the tree to test as `$1` (default
  `review/tree`), finds its own helper files from `$(dirname "$0")` (it is run from a copy of `review/` in another
  folder), prints a line starting with `DEFECT` (details may follow) and exits 0 while the defect exists,
  prints `FIXED` and exits 1 once it is fixed.
  It must print that line on the implementer's tree today: `review apply` runs it with a throw-away copy of that tree
  as `$1` (the rsync excludes above; `git init` it if needed) and only such a line becomes a problem."""

# The rules of a review, for a reviewer without a pack (which holds them): in its spec, else added at the job's start.
RULES_TEXT = f"""\
Run only these and the existing tests of every changed file, in your copy; never the whole suite.

{CONTRACT_TEXT}

## Constraints
Do not commit; never push; do not edit the implementer's worktree or its repo checkout. Never open the \
board's Terminal tab. You may propose problems (`propose_problem`): they wait for the orchestrator."""

CHECKLIST = """# Independent review
- [ ] P1: review/SUMMARY.md lists every finding (or says "no findings") and what was checked
  verify: cd "${{BEACON_CANDIDATE:-$PWD}}" && test -s review/SUMMARY.md && grep -Eiq 'finding|high|medium|low' review/SUMMARY.md
- [ ] P2: every finding has review/F<n>.md and an executable hermetic demo review/F<n>_demo.sh that prints DEFECT and exits 0 on the implementer's tree
  verify: cd "${{BEACON_CANDIDATE:-$PWD}}" && test -d review && for f in review/F*.md; do [ -e "$f" ] || exit 0; d="${{f%.md}}_demo.sh"; test -x "$d" || {{ echo "missing $d"; exit 1; }}; done
  note: "no findings" is a valid outcome; then this passes with no F files
- [ ] P3: review/findings.json keeps the findings contract (a list, [] when none; id / severity / title / where / demo / tests per finding; each F<n>.md and executable F<n>_demo.sh exists)
  verify: cd "${{BEACON_CANDIDATE:-$PWD}}" && python3 {checker} review
"""


def _open_impl(impl):
    st = impl.status()
    if st in tasks.FINAL:
        raise OrchestratorError(f"refused: task {impl.id} is already {st}; nothing was changed")
    if impl.data.get("mode") == "plan":
        raise OrchestratorError(f"refused: {impl.id} is a plan, not an implementer task")
    if not impl.data.get("workdir"):
        raise OrchestratorError(f"refused: task {impl.id} has no working tree yet")


def _diff_lines(d):
    wd, repo = d["workdir"], d.get("repo") or d["workdir"]
    out = [f"- uncommitted: `git -C {wd} diff` plus the untracked files of `git -C {wd} status --porcelain`"]
    if d.get("base_commit"):
        out.append(f"- everything since the task's start (committed too): `git -C {wd} diff {d['base_commit']}`")
    if d.get("worktree") and d.get("branch") and d.get("base_branch"):
        out.append(f"- the branch's commits: `git -C {repo} diff {d['base_branch']}...{d['branch']}`")
    return out


def _scope(impl, base="", since=None):
    """What the reviewer reviews: the task's change (`_diff_lines`), the joined change since `base`, or the fix round
    `since` ({"rev", "patch", "lines"}) with the full diff for context."""
    d, wd = impl.data, impl.data["workdir"]
    if since:
        return [f"ONLY the fix round since review {since['rev']}: `{since['patch']}` ({since['how']}; untracked files "
                f"included; {since['lines']} changed lines outside *.md). That review's findings: "
                f"`{impl.p('reviews') / since['rev']}/` (SUMMARY.md, F<n>.md). Hunt for defects the fix itself added "
                "and findings it did not fix. The full change, for context only:", *_diff_lines(d),
                *([f"- the task's own change (main's merged code left out): `git -C {wd} diff {since['own_base']}`"]
                  if since.get("own_base", d.get("base_commit")) != d.get("base_commit") else [])]
    if base:
        return ["ONLY this change:", f"- the joined change since {base} (tasks merged since then included): "
                f"`git -C {wd} diff {base}` plus the untracked files of `git -C {wd} status --porcelain`"]
    return ["ONLY this change:", *_diff_lines(d)]


def review_spec(impl, focus="", tests=(), base="", since=None, spec=None):
    """The review task's spec: the facts, and RULES_TEXT without a `reviewer` pack (gone at a start: `missing_rules`)."""
    d, wd = impl.data, impl.data["workdir"]
    tl = " ".join(tests) if tests else "(none named: find them with `grep -rl` of the changed files' names in tests/)"
    return "\n".join([
        f"# Independent review of task {impl.id}: {d.get('title') or ''}", "",
        "## Goal and done criteria",
        "You are an independent reviewer with a fresh context: nothing of the implementer's session is yours. Review",
        *_scope(impl, base, since),
        "Ignore `CLAUDE.md` wiring lines added by beacon (the \"worker rules\" block), `.claude/`, `.mcp.json`, "
        "`AGENTS.md`, `.codex/`, `*.beacon-bak`.",
        f"The implementer's spec: `{spec or impl.p('spec.md')}`.",
        f"The implementer's worktree `{wd}` is READ-ONLY for you: copy it to run anything:",
        f"`{RSYNC} {wd}/ review/tree/` (inside your own working directory) and run tests there (`git init` the copy "
        "if a test needs git).", "",
        "## Focus", (focus or "").strip() or "Correctness bugs against the implementer's spec: edge cases, refusals "
        "that change something, lost work, races, invariants of the project's CLAUDE.md, tests that pass without "
        "the change, 3.9 compatibility.", "",
        f"## Related tests\n{tl}", *([] if rulepack.pack("reviewer") else [RULES_TEXT]), ""])


def missing_rules(spec):
    """What `contract.beacon_prompt` adds after `spec` for a reviewer without a pack; "" when the spec has the rules."""
    has = any(line.startswith("## Findings contract (") for line in (spec or "").splitlines())
    return "" if has else "\n\n## Rules of this review (\"these\": the related tests above)\n" + RULES_TEXT


def stable_checker():
    """A copy of review_check.py under ccbridge's home, named by its content hash, written once (atomically): the
    review checklist's verify runs it, so it keeps working after the checkout that ran `review new` moves or goes."""
    data = open(CHECKER, "rb").read()
    d = config.home() / "review_check"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = d / f"review_check-{hashlib.sha256(data).hexdigest()[:16]}.py"
    if not dest.is_file() or dest.read_bytes() != data:
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        os.replace(str(tmp), str(dest))
    return str(dest)


def review_checklist():
    return CHECKLIST.format(checker=shlex.quote(stable_checker()))


def review_new(cfg, impl, focus="", tests=(), model="", window=True, base="", since_review=None, billing=None):
    """`ccbridge review new`: create and start the review task of `impl` (`base`: review the joined change since
    that commit; `since_review`: the review task whose fix round to review). -> (task, report lines)."""
    refuse_inside_worker()
    _open_impl(impl)
    if base and since_review:
        raise OrchestratorError("refused: --base and --since-review exclude each other; nothing was created")
    try:
        localmodel.not_for_review(model)
        base = review_need.check_base(impl, base) if base else ""
        since = review_need.check_since(cfg, impl, since_review) if since_review else None
    except ValueError as e:
        raise OrchestratorError(f"refused: {e}; nothing was created")
    d, title = impl.data, f"Review {impl.id}"
    rid = _free_id(impl, title)
    if since:
        since["path"] = impl.p("reviews") / rid / "pre" / f"since-{since['rev']}.patch"
    spec = review_spec(impl, focus, tests, base, since and dict(since, patch=since["path"]),
                       spec=impl.p("reviews") / rid / "pre" / "spec.md" if box.on(cfg) or tasks.on() else None)     # no path to it: the box, the store
    try:        # REQ-20: the implementer's pre-review state, before the review job starts
        review_snap.take(impl, rid, spec, droppings_in(cfg, d["workdir"]))
        if since:
            since["path"].write_bytes(since["patch"])
    except FileExistsError:             # another `review new` took this id meanwhile: its snapshot stays
        raise OrchestratorError(f"refused: another review new is taking {rid} right now; nothing was created")
    except OSError as e:
        review_snap.drop(impl, rid)
        raise OrchestratorError(f"refused: the pre-review snapshot failed ({e}); nothing was created")
    try:
        t, lines = create_task(cfg, d.get("repo") or d["workdir"], title, spec, review_checklist(), worktree_mode="yes",
                               model=model or "", window=window, plan=d.get("plan"), no_ab=True, task_id=rid,
                               extra={"review_of": impl.id, **({"review_base": base} if base else {}),
                                      **({"review_since": since["rev"]} if since else {}),
                                      **({"billing": billing} if billing else {})})
    except BaseException:
        if not (config.tasks_dir() / rid).exists():     # no review task: no snapshot either
            review_snap.drop(impl, rid)
        raise
    what = f" of the change since {base[:12]}" if base else f" of the fix round since {since['rev']}" if since else ""
    impl.log_decision("review new", t.id, f"independent review {t.id}{what} started" + (
        f" (focus: {focus.strip()[:200]})" if focus else ""), "review loop")
    return t, lines + [f"review of {impl.id}: when it ends, `ccbridge review apply {impl.id} --review {t.id}`"]


def review_skip(cfg, impl, why):
    """`ccbridge review skip`: no independent review for `impl`'s current tree (`review_need.skip`). -> lines."""
    refuse_inside_worker()
    try:
        return review_need.skip(cfg, impl, why)
    except (ValueError, OSError) as e:
        raise OrchestratorError(f"refused: {e}; nothing was changed")


def _free_id(impl, title):
    base = tasks.new_id_base(title)
    for i in range(100):
        rid = base if i == 0 else f"{base}-{i}"
        if not (config.tasks_dir() / rid).exists() and not (impl.p("reviews") / rid).exists():
            return rid
    raise OrchestratorError(f"no free task id for {title!r}")


# --- apply ---------------------------------------------------------------------------------------------------------
def _source(rev):
    wd = rev.data.get("workdir")
    return os.path.join(wd, "review") if wd else ""


def _copied(dest):
    """The review folder is in the dossier: `findings.json` is copied last (`pre/`, `review new`'s snapshot, is not)."""
    return os.path.isfile(os.path.join(dest, "findings.json"))


def _copy(src, dest):
    """review/ without the reviewer's copy of the tree (`review/tree/`) and a `pre/` into the dossier, once, next to
    the pre-review snapshot (`review_snap`); `findings.json` last, as the marker."""
    if _copied(dest):
        return False
    shutil.copytree(src, dest, symlinks=True, dirs_exist_ok=True, ignore=lambda d, names: [
        n for n in names if os.path.samefile(d, src) and n in ("tree", "pre", "findings.json")])
    tmp = os.path.join(dest, "findings.json.tmp")
    shutil.copy2(os.path.join(src, "findings.json"), tmp)
    os.replace(tmp, os.path.join(dest, "findings.json"))
    return True


def _round_no(spec):
    nums = [int(n) for n in re.findall(r"(?m)^## Round (\d+)", spec)]
    return max(nums + [1]) + 1


def _short(text, n=600):
    s = " ".join(text.split())
    return s if len(s) <= n else s[:n - 1] + "…"


def on_copy(demo, tree):
    """sh: run `demo` with a throw-away rsync copy of `tree` (a shell word) as $1, never the tree itself (a demo
    may write into $1); exits with the demo's code (2: the copy could not be made)."""
    return (f'c=$(mktemp -d "${{TMPDIR:-/tmp}}/ccbreview.XXXXXX") || exit 2; {RSYNC} {tree}/ "$c"/ || '
            f'{{ rm -rf "$c"; exit 2; }}; {shlex.quote(demo)} "$c"; r=$?; rm -rf "$c"; exit $r')


# sh, run inside the candidate when the check runs: $py = its .venv / venv python that can run pytest, else python3
REPO_PYTHON = ("py=python3; for v in .venv venv; do "
               "if $v/bin/python -m pytest --version >/dev/null 2>&1; then py=$v/bin/python; break; fi; done")


def verify_cmd(demo, tests):
    cmd = f"( {on_copy(demo, CANDIDATE)} ) | grep -q '^FIXED'"
    if tests:
        cmd += (f" && cd {CANDIDATE} && {{ {REPO_PYTHON}; $py -m pytest -q -p no:cacheprovider "
                + " ".join(map(shlex.quote, tests)) + "; }")
    return cmd


HIT = "ccb-first-defect:"


def _clean(text, n=120):
    s = "".join(c if c.isprintable() else " " for c in text)
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 3] + "..."


def run_demo(demo, tree):
    """-> (reproduced?, one line of what it said, <= 120 chars). The WHOLE output is scanned for a line starting
    with DEFECT (grep, like verify_cmd's FIXED check), not just run_check's last lines."""
    cmd = (f'o=$(mktemp "${{TMPDIR:-/tmp}}/ccbdemo.XXXXXX") || exit 2; ( {on_copy(demo, shlex.quote(tree))} ) > "$o" 2>&1; r=$?; '
           f'tail -n 10 "$o"; printf \'%s%s\\n\' {HIT} "$(grep -a -m1 -E \'^DEFECT([^A-Za-z0-9_]|$)\' "$o")"; '
           f'rm -f "$o"; exit $r')
    r = ledgerio.run_check(cmd, os.path.dirname(demo), DEMO_TIMEOUT, tree=tree)
    if r["timed_out"]:
        return False, f"timed out after {DEMO_TIMEOUT} s"
    lines = r["tail"].splitlines()
    hit = lines[-1][len(HIT):] if lines and lines[-1].startswith(HIT) else ""
    said = [x.strip() for x in lines[:-1] if x.strip()]
    if r["exit"] == 0 and hit:
        return True, _clean(hit)
    return False, f"exit {r['exit']}" + (f", last line {_clean(said[-1])!r}" if said else ", no output")


def _check_pair(impl, rev, skips):
    if rev.id == impl.id:
        raise OrchestratorError("refused: a task cannot review itself")
    of = rev.data.get("review_of")
    if not of:
        raise OrchestratorError(f"refused: {rev.id} is not a review task (no review_of; `ccbridge review new {impl.id}` starts one); nothing was changed")
    if of != impl.id:
        raise OrchestratorError(f"refused: {rev.id} reviews {of}, not {impl.id}; nothing was changed")
    if rev.status() == "running":
        raise OrchestratorError(f"refused: the review {rev.id} is still running; apply it once it has ended")
    bad = [f for f in skips if not review_check.ID_RE.match(f)]
    if bad:
        raise OrchestratorError(f"refused: --skip {bad[0]!r} is not F<n>; nothing was changed")
    nowhy = [f for f, w in skips.items() if len((w or "").strip()) < 8]
    if nowhy:
        raise OrchestratorError(f"refused: --skip {nowhy[0]} needs --why saying why (at least 8 characters)")


def review_apply(cfg, impl, rev, skips=None, window=True):
    """`ccbridge review apply`. `skips`: {finding id: why}. -> report lines. Refusals change nothing."""
    refuse_inside_worker()
    skips = dict(skips or {})
    _open_impl(impl)
    _check_pair(impl, rev, skips)
    dest = str(impl.p("reviews") / rev.id)
    src = dest if _copied(dest) else _source(rev)
    if not src or not os.path.isdir(src):
        raise OrchestratorError(f"refused: no review folder of {rev.id} ({src or 'it has no working directory'})")
    found, errs = review_check.check(src)
    if errs:
        raise OrchestratorError(f"refused: {src} breaks the findings contract; nothing was changed:\n  " + "\n  ".join(errs))
    unknown = sorted(set(skips) - {f["id"] for f in found})
    if unknown:
        raise OrchestratorError(f"refused: --skip {', '.join(unknown)}: no such finding in {rev.id}; nothing was changed")
    with jobs.locked(impl.p("review.lock")):     # two applies at once: one after the other
        return _apply(cfg, impl, rev, src, dest, found, skips, window)


def _apply(cfg, impl, rev, src, dest, found, skips, window):
    out = [f"review folder copied to {dest}" if _copy(src, dest) else f"review folder already in {dest}"]
    done = dict(((impl.data.get("reviews") or {}).get(rev.id) or {}).get("findings") or {})
    tree, new, added, failed = impl.data["workdir"], [], [], []
    if not found:
        out.append(f"{rev.id}: no findings: no round")
    for f in found:
        fid, head = f["id"], f"{f['id']} ({f['severity']}): {f['title']}"
        if fid in done:
            out.append(f"{fid}: already applied ({done[fid]}); nothing added")
            continue
        demo = os.path.join(dest, f["demo"])
        if fid in skips:
            res, line = f"skipped: {skips[fid].strip()}", f"{fid}: skipped ({skips[fid].strip()})"
        else:
            yes, said = run_demo(demo, tree)
            if not yes:
                res, line = f"not reproduced ({said})", f"{fid}: not reproduced on {tree} ({said}); no problem"
            else:
                why = f"review {rev.id} finding {fid}: its demo printed {said!r} on {tree}"
                rat = (f"Independent review {rev.id}, finding {fid} ({f['severity']}) at {f['where']}: "
                       f"{_short(open(os.path.join(dest, fid + '.md'), encoding='utf-8').read())} Full text: "
                       f"{dest}/{fid}.md; demo `{demo} <tree>` prints DEFECT on the current code.")
                pid, note, live = _add(cfg, impl, head, rat, verify_cmd(demo, f["tests"]), why)
                if not pid or note.startswith("NOT finished"):      # not recorded: a retry finishes it
                    failed.append(fid)
                    out.append(f"{fid}: NOT added: {note}" if not pid else f"{fid}: {pid} {head}: {note}")
                    continue
                res, line = pid, f"{fid}: DEFECT -> {pid} {head}" + (f" ({note})" if note else "") + (f" [demo: {said}]" if said != "DEFECT" else "")
                if live:
                    added.append(pid)
        _record(impl, rev, f, res)
        new.append((f, res))
        out.append(line)
    if new:
        n = _round_no(impl.read("spec.md"))
        with tasks.together([impl]):
            impl.append("spec.md", _round_text(n, rev, dest, tree, new))
            _record(impl, rev, None, None, round_no=n)
            impl.log_decision("review apply", rev.id, f"Round {n}: " + "; ".join(f"{f['id']} {res}" for f, res in new), f"independent review {rev.id}")
        out.append(f"## Round {n} appended to {impl.where('spec.md')}")
    elif found and not failed:
        out.append(f"{rev.id}: every finding was already applied; no new round")
    return _after(cfg, impl, rev, out, added, failed, n if new else None, window)


def _find(cfg, impl, head):
    try:
        return next((p for p in _state(cfg, impl)["problems"] if _norm(p["title"]) == _norm(head)), None)
    except OrchestratorError:
        return None


def _add(cfg, impl, head, rat, verify, why):
    """The finding's problem: added, or adopted when it already exists under its title (a partly added one: the
    helper died after the write, a later step failed, a crash before it was recorded). A verify it lacks is set.
    -> (problem id or None, note, open?)."""
    p = _find(cfg, impl, head)
    if p is None:
        try:
            r, _ = add_problem(cfg, impl, head, rat, verify=verify, why=why)
            return r["id"], "", True
        except OrchestratorError as e:      # OperationFailed included: what exists now decides
            p = _find(cfg, impl, head)
            if p is None:
                return None, " ".join(str(e).split())[:400], False
    live, note = p["status"] not in ("done", "abandoned"), f"adopted the existing {p['id']} ({p['status']})"
    if live and not p.get("verify_cmd"):
        try:
            set_verify(cfg, impl, p["id"], verify, why=why)
            note += "; its verify set"
        except OrchestratorError as e:
            note = (f"NOT finished: its verify is not set ({' '.join(str(e).split())[:300]}): `ccbridge problem "
                    f"set-verify {impl.id} {p['id']} {shlex.quote(verify)} --why '...'`; " + note)
    if p["status"] == "proposed" and not note.startswith("NOT finished"):
        note = f"NOT finished: it waits for approval: `ccbridge accept {impl.id} {p['id']} --why '...'`; " + note
    return p["id"], note, live


def _record(impl, rev, f, res, round_no=None):
    def change(d):
        r = d.setdefault("reviews", {}).setdefault(rev.id, {})
        if f:
            r.setdefault("findings", {})[f["id"]] = res
        if round_no:
            r["round"] = round_no
    with tasks.together([impl]):
        impl.update(change)
        if f:
            impl.finding(rev, f, res)


def _round_text(n, rev, dest, tree, new):
    lines = [f"\n## Round {n} (independent review {rev.id})"]
    for f, res in new:
        lines.append(f"- {f['id']} ({f['severity']}) {f['title']} at {f['where']}: " + (
            f"problem {res}. Read `{dest}/{f['id']}.md`; its demo `{dest}/{f['demo']} <tree>` prints DEFECT now "
            f"and must print FIXED" + (f"; tests {' '.join(f['tests'])} must pass" if f["tests"] else "") + "."
            if res.startswith("P") else f"{res}; no problem."))
    return "\n".join(lines) + "\n"


def _after(cfg, impl, rev, out, added, failed, n, window):
    """Continue the implementer when problems were added, finish the review (--no-commit); a failure of either is
    reported with its next step, never undoes what was added."""
    nxt = []
    if added:
        note = (f"Round {n}: the independent review {rev.id} added {', '.join(added)}. Read `## Round {n}` in "
                f"{'your spec' if tasks.on() else impl.p('spec.md')}; each verify runs the review's demo (it must print FIXED) and the named tests.")
        if impl.status() == "running":
            out.append(f"{impl.id} is running: its worker sees {', '.join(added)} in its ledger")
        else:
            try:
                _job, lines = continue_task(impl, cfg, note=note, window=window)
                out += lines + [f"{impl.id} continued"]
            except OrchestratorError as e:
                nxt.append(f"`ccbridge task continue {impl.id} --note ...` ({' '.join(str(e).split())[:300]})")
    if rev.status() not in tasks.FINAL:
        try:
            out += finish_task(rev, cfg, commit=False) + [f"review {rev.id} finished (--no-commit)"]
        except OrchestratorError as e:
            nxt.append(f"`ccbridge task finish {rev.id} --no-commit` ({' '.join(str(e).split())[:300]})")
    if failed:
        nxt.append(f"retry {', '.join(failed)}: `ccbridge review apply {impl.id} --review {rev.id}` (applied ones are kept)")
    if nxt:
        raise OperationFailed("\n".join(out + ["next: " + x for x in nxt]))
    return out + [f"next: wait for {impl.id} (`ccbridge tick --wait`), then verify its new problems" if added
                  else f"next: check {impl.id} and `ccbridge task finish {impl.id}` when it is done"]
