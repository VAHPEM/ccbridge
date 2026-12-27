# -*- coding: utf-8 -*-
"""The short path (`task new --small`): a very small change in a repository (a typo, one line of configuration) goes to a
worker with ONE check, this machine's own model first.

Start (`prepare`): the dossier is made from `--title`, `--do`, `--verify`: a short spec and a checklist with one problem.
Refused before anything exists: what belongs to the normal path (`REFUSED`), a verify that passes on the base (the verify
lint). task.json: `node` = "small" (its rules: `rulepack.pack("small")`), `small` = {"model_why", "fallback"}, always a
worktree of its own, never an arm of an A/B experiment (`extra` is set), no browser.

Model (`choose`): `--model`, else `local` when it is set up and its server answers now, else `sonnet`.

Second try (`fallback`, in every Factory `tick` / `watch` round): a local attempt that ended without a candidate that
passed the check goes on ONCE with `sonnet`, in the same beacon run: the attempt's edits are kept as
`local-attempt.patch` in the dossier, the worktree is put back to the task's base commit, open questions of the ended
attempt are answered "decide from the specification", a blocked problem is reopened; logged in decisions.md. Claimed
once per task and, with `orch_trigger.CLAIM`, once per job end, so a manual `task continue` and the automatic round never
start it too; given back when Stop all or a pause comes before its job exists. Left to the orchestrator: a stopped or lost
job, a candidate that waits for a verdict (never accepted or rejected here), a task that waits for Ve, a second failure, and
a task with work that was accepted already (a done problem, an earlier job that ended done): a reset would wipe it.

Size (`over`, asked by `review_need.check`): the change has at most `small_max_lines` changed lines in at most
`small_max_files` files, `*.md` counted, no binary file (it has no lines to count), and
touches no `review_risk_paths`; else it needs the normal path's review, which only the orchestrator starts (`next_step`
leaves these tasks out)."""
import difflib
import os
import shutil
import time

from . import harness, jobs, localmodel, model_table, orch_trigger, resources, store_freeze, tasks

NODE, SECOND = "small", "sonnet"
PATCH = "local-attempt.patch"
ENDED = ("needs_human", "ended", "failed")       # job states of an attempt that ended by itself
ANSWER = ("The attempt that asked this has ended. A new attempt by another model starts from the unchanged code: decide from "
          "the task's specification; when that is not possible, set the problem blocked and say why.")
NOTE = ("A first attempt by the local model ended without passing the check. Its edits are not in this worktree any more: "
        "start from the code as it is; what the ledger says about that attempt is a report, not a fact.")
# (argparse name, the option as typed): the normal path's, never with --small
REFUSED = (("spec", "--spec"), ("checklist", "--checklist"), ("allow_labhand", "--allow-labhand"),
           ("untrusted", "--untrusted"), ("chrome", "--chrome"), ("req", "--req"), ("allow_mac", "--allow-mac"), ("allow_desktop", "--allow-desktop"),
           ("mast", "--mast"), ("repo_test", "--repo-test"), ("allow_passing", "--allow-passing"),
           ("review_focus", "--review-focus"), ("review_focus_file", "--review-focus-file"))


def is_small(d):
    return (d or {}).get("node") == NODE


def check_config(cfg):
    for key in ("small_max_lines", "small_max_files"):
        if type(cfg[key]) is not int or cfg[key] < 1:
            raise SystemExit(f"ccbridge: {key} must be a whole number >= 1")


# --- the start ---------------------------------------------------------------------------------------------------
def add_args(p):
    p.add_argument("--spec", help="spec.md: request, Ve's answers, scope, done criteria (- = stdin)")
    p.add_argument("--checklist", help="beacon checklist")
    p.add_argument("--small", action="store_true", help="the short path for a very small change: --title, --do and --verify "
                   "instead of --spec and --checklist; the local model first, then sonnet")
    p.add_argument("--do", metavar="TEXT", help="--small: what to change")
    p.add_argument("--verify", metavar="COMMAND", help="--small: the one check; it must fail on the code as it is")


def check_args(args):
    """ValueError when the options of `task new` do not go together. Reads and creates nothing."""
    if not args.small:
        if args.do is not None or args.verify is not None:
            raise ValueError("--do and --verify go only with --small")
        missing = [o for k, o in REFUSED[:2] if getattr(args, k) is None]
        if missing:
            raise ValueError("the following arguments are required: " + ", ".join(missing))
        return
    # an empty value or `--mast` without a policy is given too; False: --no-chrome, a flag that is not given
    bad = [o for k, o in REFUSED if getattr(args, k, None) not in (None, False, [])]
    bad += ["--worktree no"] if args.worktree == "no" else []
    if bad:
        raise ValueError(f"--small does not go with {', '.join(bad)}: that is the normal path (--spec, --checklist)")
    for key in ("title", "do", "verify"):
        if not (getattr(args, key) or "").strip():
            raise ValueError(f"--small needs --{key}")
    if len(args.verify.strip().splitlines()) > 1:
        raise ValueError("--verify is one line: put a longer check into a script")


def dossier(cfg, title, do, verify):
    """-> (title, spec.md, checklist.md)."""
    title, verify = " ".join(title.split()), verify.strip()
    spec = (f"# {title}\n\n## What to change\n{do.strip()}\n\n## Done\nThis command exits 0 (it fails on the code as it is); run it "
            f"in the working tree's top folder:\n\n    {verify}\n\n## Limits\n"
            f"- At most {cfg['small_max_lines']} changed lines in at most {cfg['small_max_files']} files. Change nothing else, and "
            "never the check itself.\n- More is needed, or the text above does not fit the code: change nothing, set the problem "
            "blocked and say why.\n")
    return title, spec, f"# {title}\n- [ ] P1: {title}\n  verify: {verify}\n"


def choose(cfg, model=None, billing=None, work=""):
    """-> (model, why it was taken). `work`: what makes it untrusted or lab work (`model_table.restricted`)."""
    if model:
        return model, "--model"
    if billing == "api":
        return SECOND, "--billing api never goes to the local model"
    if work:
        return SECOND, f"untrusted or lab work ({work}): never the local model"
    why = localmodel.why_not(cfg)
    return (SECOND, why) if why else (localmodel.NAME, "the local model server answers")


def prepare(cfg, args):
    """`task new --small`: sets what the start reads from `args`. -> (spec, checklist, extra task.json fields)."""
    args.title, spec, checklist = dossier(cfg, args.title, args.do, args.verify)
    args.worktree, args.chrome = "yes", False
    args.model, why = choose(cfg, args.model, getattr(args, "billing", None),
                             model_table.restricted({"holds": resources.asked(getattr(args, "hold", None) or ())[0]}))
    return spec, checklist, {"node": NODE, "small": {"model_why": why}}


def _fallback(d):
    return (d.get("small") or {}).get("fallback")


def mark(d):
    """" · small", with how the second try came about, for a task's line; "" for any other task."""
    if not is_small(d):
        return ""
    return " · small" + (" (the local attempt did not pass)" if _fallback(d) else "")


def show(d):
    """`task show`'s line, or None."""
    if not is_small(d):
        return None
    f, head = _fallback(d), f"small: one check, model {d.get('model')} "
    if not f:
        return head + f"({d.get('model_why') or (d.get('small') or {}).get('model_why') or '-'})"
    return head + f"(the local attempt ended without passing: {f.get('why')}; its edits: {f.get('patch') or 'none'})"


def printable(name):
    """A path for a log or a screen: bytes that are not UTF-8 and control characters escaped (a strict writer refuses the
    first, a line break would forge a line)."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in name)


# --- the second try ----------------------------------------------------------------------------------------------
class _NotNow(RuntimeError):
    """Nothing may start now, or the task is not free any more: the claim is given back, the one retry is not used up."""


def _held(cfg):
    from . import pause, stopall
    return stopall.line() or pause.line(cfg)


def _free(d):
    return not (d.get("needs_ve") or d.get("finish_error") or d.get("status") in tasks.FINAL)


def _claimed(d, j):
    c = d.get(orch_trigger.CLAIM)
    return isinstance(c, dict) and c.get("job") == j.id and not orch_trigger.void(c)


def _ended(t):
    """The local job whose end calls for the second try, or None. Reads no ledger."""
    d = t.data
    if not is_small(d) or d.get("model") != localmodel.NAME or _fallback(d) or not _free(d) or not d.get("worktree"):
        return None
    j = t.last_job
    if j is None or not localmodel.is_local(j.meta) or j.status() not in ENDED \
            or t.status() not in ("needs_orchestrator", "failed_to_start") or _claimed(d, j) \
            or any(x.status() == "done" for x in t.jobs[:-1]):       # its work was accepted once: a reset would wipe it
        return None
    return j


def _ledger(cfg, t):
    """The run's state; None: a start that failed before beacon made the run. Else an unreadable ledger raises."""
    from .ledgerio import LedgerOpError
    from .orch_base import ledger_state
    try:
        return ledger_state(cfg, t)
    except LedgerOpError:
        if t.status() == "failed_to_start":
            return None
        raise


def _open(s):
    """The problem still needs a worker, no candidate waits for a verdict, and no problem is done: accepted work is in the
    worktree then, and the reset would wipe it."""
    from .orch_base import WORKER_OPEN
    if s is None:
        return True
    states = [p["status"] for p in s["problems"]]
    return not s.get("pending") and "done" not in states and any(x in (*WORKER_OPEN, "blocked") for x in states)


def _claim(t, j, why):
    got = []

    def change(d):
        if _fallback(d) or _claimed(d, j):
            return
        d[orch_trigger.CLAIM] = {"job": j.id, "pid": os.getpid(), "ts": time.time()}
        d["small"] = dict(d.get("small") or {}, fallback={"job": j.id, "at": jobs.now_iso(), "why": why, "model_why": d.get("model_why")})
        got.append(1)
    t.update(change)
    return bool(got)


def _give_back(t, j, why):
    """The claim of a second try that made no job is taken back: a later round tries again."""
    def change(d):
        if (_fallback(d) or {}).get("job") != j.id:
            return
        d["model_why"] = _fallback(d).get("model_why")
        d["small"] = {k: v for k, v in d["small"].items() if k != "fallback"}
        d["model"] = localmodel.NAME                # `continue_task` may have set the second one already
        if (d.get(orch_trigger.CLAIM) or {}).get("job") == j.id:
            d.pop(orch_trigger.CLAIM)
    t.update(change)
    t.log_decision("small path", t.id, f"the second try did not start and is not used up: {why}", "a later round tries again")


def _open_nested(wd, base):
    """Git repositories the attempt made inside the worktree lose their `.git`: their files are then plain untracked files,
    which the patch holds and `git clean` removes. The folder of a submodule of the base is emptied, as in a new worktree.
    -> the folders."""
    from .review_need import _git
    out, root = [], os.path.realpath(wd)
    for rec in _git(["ls-tree", "-r", "-z", base], wd).split(b"\0"):
        if rec.startswith(b"160000 "):
            rel = os.fsdecode(rec.split(b"\t", 1)[1])
            p = os.path.join(root, rel)
            # never through a link: what it points to is not the worktree's
            if os.path.isdir(p) and os.path.realpath(p) == p and os.listdir(p):
                shutil.rmtree(p)
                os.mkdir(p)
                out.append(rel + " (a submodule: its files are not in the patch)")
    for folder, dirs, files in os.walk(root):
        if folder != root and ".git" in (*dirs, *files):
            git = os.path.join(folder, ".git")
            if os.path.isdir(git) and not os.path.islink(git):
                shutil.rmtree(git)
            else:
                os.unlink(git)
            out.append(os.path.relpath(folder, root))
        dirs[:] = [x for x in dirs if x != ".git"]
    return out


def _stage_all(wd, base):
    """The attempt's edits into the index, on top of what it staged or committed itself: only that knows the ignored files
    it added on purpose. A nested repository it recorded (a commit id the base does not have) becomes its files."""
    from .review_need import _git

    def links(args):
        return {rec.split(b"\t", 1)[1] for rec in _git([*args, "-z"], wd).split(b"\0") if rec.startswith(b"160000 ")}
    made = sorted(links(["ls-files", "-s"]) - links(["ls-tree", "-r", base]))
    if made:
        _git(["update-index", "-z", "--force-remove", "--stdin"], wd, data=b"".join(x + b"\0" for x in made))
    _git(["add", "-A"], wd)
    for name in made:
        spec, p = ":(literal)" + os.fsdecode(name), os.path.join(os.path.realpath(wd), os.fsdecode(name))
        if not os.path.isdir(p) or os.path.realpath(p) != p:
            continue
        ignored = _git(["ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory", "--", spec], wd).split(b"\0")
        if any(x and (name + b"/").startswith(x) for x in ignored):     # the folder itself, not files of its own .gitignore
            _git(["add", "-f", "--", spec], wd)


def keep_and_reset(cfg, t):
    """Under the start lock: the attempt's edits into the dossier (`PATCH`), the worktree back to the base commit on the
    task's branch, without beacon's wiring (the next start wires it again). -> (the patch's name, "" without edits;
    what `_open_nested` found)."""
    from . import orch_finish, worktree
    from .review_need import _git
    d = t.data
    wd, base = d["workdir"], d["base_commit"]
    if not d.get("worktree") or os.path.realpath(wd) == os.path.realpath(d["repo"]):
        raise RuntimeError("the task has no worktree of its own")
    orch_finish.teardown(cfg, t)
    worktree.unlink_links(wd, d.get("linked"))          # the start links them again
    nested = _open_nested(wd, base)
    _stage_all(wd, base)
    _git(["reset", "-q", base, "--", ":(glob)**/*.beacon-bak*"], wd)       # a kept backup is nobody's edit: never touched here
    patch = _git(["diff", "--cached", "--binary", "--no-renames", "--no-color", "--no-ext-diff", base], wd)
    if patch:
        tmp = t.p(PATCH + ".tmp")
        tmp.write_bytes(patch)
        os.replace(str(tmp), str(t.p(PATCH)))
    _git(["reset", "-q", "--hard", base], wd)
    if d.get("branch") and worktree.current_branch(wd) != d["branch"]:
        _git(["checkout", "-q", "-B", d["branch"], base], wd)
    _git(["clean", "-ffdxq", "-e", "*.beacon-bak*"], wd)       # an ignored file of the attempt could make the check pass
    return (PATCH if t.p(PATCH).exists() else ""), nested      # there already: a try that was given back after its reset


@store_freeze.whole
def _settle_ledger(cfg, t, s):
    """What stands in the next session's way: the ended attempt's open questions and its blocked problem."""
    from .orch_base import ledger_op
    if s is None:
        return
    for q in s.get("questions") or ():
        ledger_op(cfg, t, "answer", qid=int(q["id"]), text=ANSWER)
        t.log_decision(f"answer #{q['id']}", q.get("node_id") or "", f"Q ({q.get('kind')}): {q.get('question')}\nA: {ANSWER}",
                       "small path: the local attempt that asked it has ended")
    for p in _ledger(cfg, t)["problems"]:
        if p["status"] == "blocked":
            ledger_op(cfg, t, "reopen", node=p["id"], note=NOTE)
            t.log_decision("reopen", p["id"], NOTE, "small path: the local attempt blocked it")


def _second_try(cfg, t, j, s, why, window):
    """-> the line that says what happened. Raises what a refused start raises."""
    from . import orchestrator, resources, watch_round
    with resources.lock():          # nothing starts in the worktree while it is put back
        with watch_round.anew():
            if (busy := jobs.active_job_in(t.data["workdir"])) or t.last_job.id != j.id:
                raise orchestrator.OrchestratorError(f"job {(busy or t.last_job).id} was started meanwhile")
        if held := _held(cfg):
            raise _NotNow(held)
        if not _free(t.data_now):
            raise _NotNow("the task waits for Ve or is being finished")
        patch, nested = keep_and_reset(cfg, t)
    t.update(lambda d: d["small"]["fallback"].update(patch=patch))
    t.log_decision("small path", t.id, f"the local attempt (job {j.id}) ended without passing the check: {why}\ncontinued once with "
                   f"{SECOND} from the unchanged base {t.data['base_commit'][:12]}; the attempt's edits: "
                   + (f"{patch} in this dossier" if patch else "none")
                   + (f"\ngit repositories inside the worktree, removed with their history: {printable(', '.join(nested))}" if nested else ""),
                   "the short path: one local try, then sonnet; what comes after is the orchestrator's decision")
    _settle_ledger(cfg, t, s)
    with orch_trigger.given("small path: local attempt failed", job=j.id):
        job, out = orchestrator.continue_task(t, cfg, note=NOTE, window=window, apply=localmodel.change(t, cfg, SECOND, rule="the short path: the local attempt failed"))
    return f"auto: the local attempt did not pass ({why}); continued with {SECOND}" + (
        f": job {job.id}" if job else ": " + "; ".join(out)[:200])


def fallback(cfg, window=True):
    """One round of the second try. -> (tick lines, watch items). One task's trouble never stops the round."""
    from . import accountlimit, orch_auto, orch_board, orch_person, stopall
    lines, items, ready = [], [], [(t, j) for t in tasks.all_tasks() if (j := _ended(t)) and orch_person.mine(t)]
    if not ready or _held(cfg):
        return lines, items
    waits = orch_board.usage_waits(cfg)
    ready = [(t, j) for t, j in ready if not accountlimit.behind(waits, t.data.get("repo"))]
    if not ready:                       # later: nothing is claimed
        return lines, items
    for t, j in ready:
        key, claimed = (t.id, j.id, NODE), False
        if orch_auto._later(key):
            continue
        try:
            s = _ledger(cfg, t)
            if not _open(s):
                orch_auto._later(key, mark=True)
                continue
            r = j.result or {}
            why = " ".join(str(r.get("error") or r.get("why") or t.data.get("error") or j.status()).split())[:200]
            if _held(cfg):              # it came since the round began: nothing is claimed
                break
            if _ended(t) is None:       # so did a question for Ve, a finish, a continue
                continue
            claimed = _claim(t, j, why)
            if not claimed:
                continue
            line = _second_try(cfg, t, j, s, why, window)
        except Exception as e:  # noqa: BLE001 - recorded, never retried by itself: the orchestrator decides
            if not claimed:             # the ledger cannot be read now: looked at again later, the board names the error
                orch_auto._later(key, mark=True)
                continue
            if isinstance(e, _NotNow) or (stopall.stopped() and t.last_job.id == j.id):
                _give_back(t, j, " ".join(str(e).split())[:300])
                continue
            line = f"auto: the second try with {SECOND} did not start: {' '.join(str(e).split())[:300]}"
        orch_auto._result(t, orch_trigger.CLAIM, line)
        lines.append(f"{t.id}: {line}")
        items.append({"id": t.id, "status": "auto", "waits_for_finish": False, "attention": line,
                      "signals": [f"auto:small:{j.id}"]})
    return lines, items


# --- the size of the finished change -------------------------------------------------------------------------------
def own_rows(wd, base, tree, rows):
    """`rows` (numstat) without what beacon's worker-rules block adds to CLAUDE.md while the task runs."""
    from .review_need import _git

    def blob(rev):
        try:
            return _git(["show", f"{rev}:{harness.RULES_FILE}"], wd)
        except OSError:
            return b""
    out = []
    for a, b, path in rows:
        if path == harness.RULES_FILE and harness.BLOCK.search(new := blob(tree)):
            old, new = (harness.BLOCK.sub(b"", x).rstrip().splitlines() for x in (blob(base), new))
            ops = [o for o in difflib.SequenceMatcher(None, old, new, False).get_opcodes() if o[0] != "equal"]
            if not ops:
                continue
            a, b = sum(o[4] - o[3] for o in ops), sum(o[2] - o[1] for o in ops)
        out.append((a, b, path))
    return out


def binaries(wd, base, tree, rows):
    """The paths of `rows` that git counts no lines of."""
    from .review_need import _git
    recs = (r.split(b"\t", 2) for r in _git(["diff", "--numstat", "-z", "--no-renames", base, tree], wd).split(b"\0"))
    found = {r[2].decode(errors="surrogateescape") for r in recs if len(r) == 3 and r[0] == b"-"}
    return [p for _, _, p in rows if p in found]


def over(cfg, m):
    """Why the measured change (`review_need.measure`) is not small any more, or ""."""
    n, k = cfg["small_max_lines"], cfg["small_max_files"]
    why = [f"{m['all_lines']} changed lines, the limit is {n}"] if m["all_lines"] > n else []
    why += [f"{m['files']} files, the limit is {k}"] if m["files"] > k else []
    why += [f"a binary file: {printable(m['binary'][0])}"] if m.get("binary") else []
    return ", ".join(why + ([f"risk: {m['any_risk']}"] if m["any_risk"] else []))
