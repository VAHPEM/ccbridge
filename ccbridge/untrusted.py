# -*- coding: utf-8 -*-
"""Untrusted work: the half of `--mast` that must work even when the Mast plugin (`ccbridge_mast`, `ext.mast()`) is
absent or broken: which start needs Mast (`auto_reasons` / `auto_decide`, `hold_check`), the decision's record and
log (`auto_log` / `auto_show`), `--repo-test`'s arguments, and the gates in front of every Mast hook.

FAIL CLOSED: work that needs Mast never starts without it, and the text of a Mast-marked task or job is never shown
unmarked. A missing or broken plugin raises `ext.MastUnavailable`, a `MastRefused` (defined in `ext`, the base of
`MastUnavailable`, so this module imports `ext` and never the reverse); a hook that raises is a refusal too
(`HookFailed`), never "no Mast". Imports only config, the standard library and ext (moved out of `orch_mast`, which
re-exports every name: tests patch `orch_mast.X` / `orchestrator.X`)."""
import contextlib
import os
import re
import subprocess
import sys

from . import ext, labcheck
from .ext import MastRefused, MastUnavailable  # noqa: F401  (MastRefused: the one class every refusal shares)

# Untrusted: `--allow-labhand` (lab tools on hostile samples), a lab hold (`LAB_HOLDS`) or
# `--untrusted "<what>"` (foreign data: samples, files from a USB drive, downloaded archives, web content to analyse).
# Such a start gets `--mast` without being asked; `--no-mast --why "<reason>"` turns it off, the reason recorded
# (task.json `mast_auto`, decisions.md). Fail closed: when Mast is required but cannot be set up, the start is refused
# with the reason and the opt-out, never started without Mast. Every check runs before anything exists.
MIN_WHY = 8        # characters of a --no-mast reason
OPT_OUT = 'or opt out with --no-mast --why "<reason, at least 8 characters>"'
LAB_HOLDS = frozenset(("windows-desktop", "utm", "kali", "ubuntu-desktop"))     # = runner.LAB_HOLDS (a test keeps them equal)
SCRATCH = "tmp/repo-test"    # a --repo-test worktree's snapshot scratch (index, objects, tars): never committed
# a repo-test host -> the holds that cover it (the last one: the machine's own, which free mode needs)
HOST_HOLDS = {"kali": ("kali",), "windows": ("utm", "windows-desktop"), "ubuntu": ("ubuntu-desktop",)}


class HookFailed(MastRefused):
    """A Mast hook raised: a refusal, never "no Mast". `error`: the hook's exception."""

    def __init__(self, hook, error):
        self.hook, self.error = hook, error
        super().__init__(f"the ccbridge-mast plugin's {hook} hook failed: {type(error).__name__}: {error}")


def _safe(s):
    """Text for a refusal: control characters escaped (facts only, nothing echoed raw)."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(s))


# --- the gates in front of Mast's hooks ---------------------------------------------------------------------------
def hook(reasons, name, *a, keep=(), **kw):
    """Mast hook `name`(*a, **kw) -> its result. Mast required: an absent / broken plugin raises MastUnavailable
    (the fixed text naming `reasons`); a hook exception raises HookFailed, or itself when an instance of `keep`."""
    mod = ext.require_mast(_safe(reasons if isinstance(reasons, str) else ", ".join(map(str, reasons))))
    try:
        return getattr(mod, name)(*a, **kw)
    except MastRefused:
        raise
    except Exception as e:  # noqa: BLE001 - any failure of plugin code is a refusal
        if keep and isinstance(e, keep):
            raise
        raise HookFailed(name, e) from e


def check_mast(cfg, policy, allow_labhand, reasons="--mast"):
    """`--mast [POLICY]` -> the task's / job's `mast` field ({"policy", "bin"}), None without --mast. MastRefused
    when refused (no --allow-labhand, the plugin unavailable, the check failed: its text as before)."""
    if policy is None:
        return None
    if not allow_labhand:
        raise MastRefused("--mast needs --allow-labhand: Mast sits in front of the lab tools")
    try:
        return mast_info(hook(reasons, "check", cfg, policy, allow_labhand))
    except HookFailed as e:
        raise MastRefused(str(e.error)) from e


def mast_info(v):
    """The check hook's result -> itself when it is the Mast info (a dict with a non-empty string `policy`), else
    MastRefused: a plugin answering None or a wrong type is a refusal, never "no Mast"."""
    if isinstance(v, dict) and isinstance(v.get("policy"), str) and v["policy"]:
        return v
    raise MastRefused(f"the ccbridge-mast plugin's check hook returned {type(v).__name__}, not the Mast info")


def require_info(rec, info, allow_labhand=False, cwd=None):
    """Defence in depth before a start: Mast required (`mast_auto.on`) but no Mast info -> MastRefused; so is direct lab
    access (`allow_labhand`, no Mast) when a worker in `cwd` would get no labhand server (`labcheck.refusal`)."""
    if (rec or {}).get("on") and not info:
        raise MastRefused("Mast is required but the start has no Mast info: refused")
    why = labcheck.refusal(allow_labhand, info, cwd)
    if why:
        raise MastRefused(why)


def task_text(t, text):
    """questions / problems of a task: a Mast task's text marked by the plugin; refused when it cannot be."""
    if not t.data.get("mast") and ext.mast() is None:
        return text
    return hook(f"task {t.id} carries Mast taint", "mark_task_text", t, text)


def withheld(t, text):
    """`task show`'s questions: shown as before while the plugin works; a Mast task's withheld when it does not."""
    if t.data.get("mast") and ext.mast() is None:
        return (f"(questions not shown: task {t.id} carries Mast taint and the ccbridge-mast plugin is not available "
                f"({_safe(ext.status('mast')[1])}))")
    return text


def job_tainted(job, task_data=None):
    """Whether the job's text may carry Mast taint: --mast in its meta (a task job mirrors its task) or its task's."""
    m = job.meta
    return bool(m.get("mast") or m.get("mast_dir") or m.get("mast_wiring") or (task_data or {}).get("mast"))


def job_text(job, text, task_data=None):
    """digest: a Mast job's text marked by the plugin (it decides, as before); refused when it cannot be."""
    if not job_tainted(job, task_data) and ext.mast() is None:
        return text
    return hook(f"job {job.id} carries Mast taint", "mark_job_text", job, text)


def job_result(job, r, task_data=None):
    """result: -> (header or None, the result) marked by the plugin; refused when it cannot be."""
    if not job_tainted(job, task_data) and ext.mast() is None:
        return None, r
    return hook(f"job {job.id} carries Mast taint", "mark_result", job, r)


def direct_denied_warning(cwd):
    """allow_labhand without Mast (opted out): the plugin's warning line, or None (no plugin: no warning)."""
    if ext.mast() is None:
        return None
    return hook("--allow-labhand", "direct_denied_warning", cwd)


def strip_job(job, why):
    """A bare --mast job's end: the plugin strips its wiring -> lines; never raises (`ccbridge cleanup` retries)."""
    mod = ext.mast()
    if mod is None:
        return [f"mast: wiring not stripped: the ccbridge-mast plugin is not available ({_safe(ext.status('mast')[1])})"
                "; `ccbridge cleanup` strips it once the plugin is back"]
    try:
        return mod.strip_job(job, why)
    except Exception as e:      # noqa: BLE001 - `ccbridge cleanup` strips it later
        return [f"mast: wiring not stripped: {type(e).__name__}: {e}"]


def cleanup(dry_run=False):
    """`ccbridge cleanup`: ended bare --mast jobs' wiring stripped by the plugin -> lines; never raises, and an absent
    or failing plugin deletes nothing (one line says so)."""
    mod = ext.mast()
    if mod is None:
        return [f"mast: ended bare --mast jobs not checked: the ccbridge-mast plugin is not available "
                f"({_safe(ext.status('mast')[1])}); nothing stripped"]
    try:
        return list(mod.cleanup(dry_run=dry_run))
    except Exception as e:      # noqa: BLE001
        return [f"mast: cleanup failed, nothing more stripped: {type(e).__name__}: {_safe(e)}"]


@contextlib.contextmanager
def kept_on_failure(lines):
    """A failed first start discards create_task's lines: its warning `lines` still reach stderr."""
    try:
        yield
    except BaseException:
        if lines:
            print("\n".join(lines), file=sys.stderr)
        raise


# --- Mast turns on by itself for untrusted work (`task new`, the bare `beacon` job) ---------------------------------
def auto_args(p, bare=False):
    """The Mast flags of `task new` / `beacon` (one place, so both parsers say the same)."""
    p.add_argument("--mast", nargs="?", const="", metavar="POLICY",
                   help="with --allow-labhand: the lab tools go through the Mast gateway (mast serve --config POLICY; "
                        "default: config mast_policy, examples/policy-labhand.toml of the mast checkout); the direct labhand tools "
                        "are denied" + ("" if bare else "; digest / result mark sample-derived text")
                        + ". On by itself for --allow-labhand, a lab hold or --untrusted")
    p.add_argument("--untrusted", metavar="WHAT",
                   help="the work reads foreign data (samples, files from a USB drive, downloaded archives, "
                        "web content to analyse): Mast turns on (needs --allow-labhand)")
    p.add_argument("--no-mast", action="store_true",
                   help="turn the automatic Mast off; needs --why (recorded in task.json and decisions.md)")
    p.add_argument("--why", metavar="REASON", help=f"--no-mast: why (at least {MIN_WHY} characters)")
    if not bare:
        p.add_argument("--repo-test", metavar="HOSTS",
                       help="Mast's repo-test mode (needs --allow-labhand; held hosts, e.g. kali,windows): on those "
                            "hosts any run_cmd / run_script / job_start, vm_start (not disposable), download_file, "
                            "and uploads of `git archive` tars of the base commit, a --repo-test-commit or a worktree "
                            "snapshot on the base; every other lab tool denied")
        p.add_argument("--repo-test-commit", metavar="SHA", action="append", default=[],
                       help="--repo-test: one more commit whose `git archive` may be uploaded (repeatable)")


def auto_reasons(allow_labhand, holds, untrusted):
    """Why this start is untrusted work -> list of short reasons ([] = trusted)."""
    out = ["--allow-labhand (lab tools on hostile samples)"] if allow_labhand else []
    lab = sorted(LAB_HOLDS & set(holds or ()))
    if lab:
        out.append(f"lab hold {', '.join(lab)}")
    if untrusted:
        out.append(f"--untrusted: {untrusted.strip()}")
    return out


def auto_decide(cfg, mast_arg=None, no_mast=False, why=None, untrusted=None, allow_labhand=False, holds=(),
                chrome=None, repo_test=None, repo_commits=()):
    """-> (mast_policy for create_task / check_mast: None = no Mast, "" = config policy, else a path; the record for
    task.json / job meta `mast_auto`, or None when nothing is untrusted and nothing was asked; lines to print).
    MastRefused for a refused start: the caller turns it into a usage refusal before anything exists. Mast absent or
    broken: MastUnavailable (a MastRefused). `repo_test` / `repo_commits`: `--repo-test HOSTS` / `--repo-test-commit`."""
    rt = repo_test_args(repo_test, repo_commits, mast_arg, no_mast, allow_labhand, holds)
    if untrusted is not None and not untrusted.strip():
        raise MastRefused("--untrusted needs a description of the foreign data (what is read)")
    if why is not None and not no_mast:
        raise MastRefused("--why goes with --no-mast (the reason Mast is off)")
    if no_mast and mast_arg is not None:
        raise MastRefused("--no-mast with --mast is refused: choose one")
    if no_mast and len((why or "").strip()) < MIN_WHY:
        raise MastRefused(f'--no-mast needs --why "<reason>" (at least {MIN_WHY} characters): the opt-out is recorded')
    why_on = auto_reasons(allow_labhand, holds, untrusted)
    if no_mast:
        rec = {"on": False, "auto": bool(why_on), "reasons": why_on, "opt_out": why.strip()}
        return None, rec, [f"Mast off: --no-mast ({why.strip()})"
                           + (f"; untrusted: {'; '.join(why_on)}" if why_on else "")]
    if not why_on:
        return mast_arg, None, []
    more = {"repo_test": rt} if rt else {}
    if mast_arg is not None:          # asked for explicitly: the existing --mast path, recorded with its reasons
        return mast_arg, {"on": True, "auto": False, "reasons": why_on, "opt_out": None, **more}, \
            [f"Mast on: {'; '.join(why_on)}{_rt_text(rt)}"]
    reason = "; ".join(why_on)
    if chrome is True:
        raise MastRefused(f"Mast is required ({reason}) and --chrome is never given with it: drop --chrome, {OPT_OUT}")
    if not allow_labhand:
        raise MastRefused(f"Mast is required ({reason}) but runs only in front of the lab tools: add "
                          f"--allow-labhand, {OPT_OUT}")
    try:    # the plugin's check with its probe (tomllib for the policy copy): refused now, before anything exists
        mast_info(hook(reason, "check", cfg, "", True, probe=True))
    except HookFailed as e:
        raise MastRefused(f"Mast is required ({reason}) but cannot be set up: {e.error}; fix it, {OPT_OUT}") from e
    return "", {"on": True, "auto": True, "reasons": why_on, "opt_out": None, **more}, [f"Mast on: {reason}{_rt_text(rt)}"]


def auto_log(t, rec):
    """The task's decisions.md gets the automatic decision (on, or the recorded opt-out)."""
    if not rec or (rec.get("repo_test") and not rec["repo_test"].get("base")):    # repo-test: once the base is known
        return
    if rec["on"]:
        t.log_decision("mast", "on", f"Mast on{' (automatic)' if rec['auto'] else ''}{_rt_text(rec.get('repo_test'))}"
                       f": {'; '.join(rec['reasons'])}", "")
    else:
        t.log_decision("mast", "off", "--no-mast: Mast off" + (f" for untrusted work ({'; '.join(rec['reasons'])})"
                                                               if rec["reasons"] else ""), rec["opt_out"])


def auto_show(rec, d):
    """`task show`'s Mast line, or "" when nothing was decided."""
    if rec and not rec.get("on"):
        return f"mast off: --no-mast, why: {rec.get('opt_out')}" + (
            f" (untrusted: {'; '.join(rec.get('reasons') or [])})" if rec.get("reasons") else "")
    if d.get("mast"):
        return "mast on" + _rt_text((rec or {}).get("repo_test")) \
            + (f": {'; '.join(rec.get('reasons') or [])}" if rec and rec.get("reasons") else " (--mast)") \
            + (" (automatic)" if rec and rec.get("auto") else "")
    return ""


def hold_check(t, new, no_mast=False, why=""):
    """`task hold` adding a lab hold is untrusted work like `task new --hold`: a task without Mast gets it only with
    `--no-mast --why` (recorded in task.json `mast_auto` and decisions.md) or an opt-out recorded before.
    Mast itself is wired at creation only, so it cannot be turned on here. Runs before the holds change. -> lines.
    MastRefused when refused (the caller: a usage refusal)."""
    d = t.data
    added = sorted((LAB_HOLDS & set(new)) - set(d.get("holds") or ()))
    rec = d.get("mast_auto") or None
    if added and d.get("had_labhand") and not d.get("allow_labhand"):
        raise MastRefused(f"task {t.id} gave its lab access back: lab work again needs a new task")
    if no_mast and len((why or "").strip()) < MIN_WHY:
        raise MastRefused(f'--no-mast needs --why "<reason>" (at least {MIN_WHY} characters): the opt-out is '
                          "recorded")
    rt_hosts = ((rec or {}).get("repo_test") or {}).get("hosts") or []
    dropped = [h for h in rt_hosts if not set(new) & set(HOST_HOLDS.get(h, ()))]
    note = [f"repo-test: no exec on {', '.join(dropped)} from the next job on (the task no longer holds it)"] \
        if dropped else []
    if not added or d.get("mast"):
        if no_mast:
            raise MastRefused("--no-mast is for adding a lab hold to a task without Mast" if not added else
                              f"task {t.id} runs with Mast (set at creation): --no-mast cannot turn it off")
        return note
    reason = f"lab hold {', '.join(added)}"
    if not no_mast:
        if rec and rec.get("on") is False:      # opted out with a recorded reason at creation (or an earlier hold)
            return [f"Mast off: {reason} under the recorded opt-out ({rec.get('opt_out')})"]
        raise MastRefused(f"Mast is required ({reason}) and is set only at creation: create the task with the "
                          f"hold (Mast turns on by itself), {OPT_OUT}")
    reasons = list((rec or {}).get("reasons") or []) + [reason]
    rec = {"on": False, "auto": True, "reasons": reasons, "opt_out": why.strip()}
    t.update(mast_auto=rec)
    auto_log(t, rec)
    return [f"Mast off: --no-mast ({why.strip()}); untrusted: {reason}"]


# --- `--repo-test HOSTS`: the arguments and record of Mast's gate plugin `mast_repotest` (policy only) ------------
def repo_test_args(hosts, commits, mast_arg, no_mast, allow_labhand, holds):
    """-> None (no --repo-test) or {"hosts", "commits"} (commits as given; resolved by `repo_test_check`)."""
    commits = [c.strip() for c in commits or () if c.strip()]
    if hosts is None:
        if commits:
            raise MastRefused("--repo-test-commit goes with --repo-test")
        return None
    if no_mast:
        raise MastRefused("--repo-test with --no-mast is refused: repo-test mode is a Mast gate")
    if mast_arg:
        raise MastRefused("--repo-test with --mast POLICY is refused: it derives its own policy from the default one")
    if not allow_labhand:
        raise MastRefused("--repo-test needs --allow-labhand (the lab tools it gates)")
    names = list(dict.fromkeys(h.strip() for h in hosts.split(",") if h.strip()))
    if not names:
        raise MastRefused("--repo-test needs hosts, e.g. --repo-test kali,windows")
    for h in names:
        if h not in HOST_HOLDS:
            raise MastRefused(f"--repo-test: unknown host {h!r} (known: {', '.join(HOST_HOLDS)})")
        if not set(HOST_HOLDS[h]) & set(holds or ()):
            raise MastRefused(f"--repo-test: the task does not hold host {h} (add --hold {' or '.join(HOST_HOLDS[h])})")
    for c in commits:
        if not re.match(r"^[0-9a-fA-F]{4,40}$", c):
            raise MastRefused(f"--repo-test-commit {c!r} is not a commit id")
    return {"hosts": names, "commits": commits}


def _rt_text(rt):
    if not rt:
        return ""
    cs = list(dict.fromkeys(([rt["base"]] if rt.get("base") else []) + list(rt.get("commits") or [])))
    return f" (repo-test: hosts {', '.join(rt['hosts'])}" + (f"; commits {', '.join(c[:7] for c in cs)}" if cs else "") + ")"


def repo_test_check(rec, top, is_git):
    """Before the task exists: the named commits resolved to full ids in the repo -> the record (a copy).
    MastRefused when refused (the caller: a usage refusal)."""
    if not (rec or {}).get("repo_test"):
        return rec
    if not is_git:
        raise MastRefused("--repo-test needs a git repo with a commit (uploads are `git archive` tars of its commits)")
    full = []
    for c in rec["repo_test"]["commits"]:
        p = subprocess.run(["git", "-C", top, "rev-parse", "--verify", "--quiet", c + "^{commit}"], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=60)
        if p.returncode != 0:
            raise MastRefused(f"--repo-test-commit {c}: no such commit in {top}")
        full.append(p.stdout.strip())
    return dict(rec, repo_test=dict(rec["repo_test"], commits=list(dict.fromkeys(full))))


def repo_test_fill(t):
    """Once the worktree exists: the base commit joins the record (task.json `mast_auto.repo_test`), then logged."""
    rec = t.data.get("mast_auto") or {}
    if not rec.get("repo_test"):
        return
    base = t.data.get("base_commit") or ""
    rt = dict(rec["repo_test"], base=base, commits=list(dict.fromkeys([base] + list(rec["repo_test"]["commits"]))),
              git_dir=common_git_dir(t.data.get("workdir") or ""))
    t.update(mast_auto=dict(rec, repo_test=rt))
    auto_log(t, t.data["mast_auto"])


def gate_options(t):
    """The repo-test gate plugin's options (`mast_repotest.RepoTestGate`), or None without --repo-test."""
    rt = (t.data.get("mast_auto") or {}).get("repo_test")
    if not rt or not rt.get("base"):
        return None
    return {"hosts": held_hosts(t, rt["hosts"]), "commits": list(rt["commits"]), "base": rt["base"],
            "worktree": t.data.get("workdir") or "", "task": t.id, "vm_dir": f"ccb-{t.id}",
            "downloads": os.path.expanduser("~/labhand-downloads"), "git_dir": rt.get("git_dir") or ""}


def held_hosts(t, hosts):
    """The repo-test hosts the task holds NOW (R6 P6): `gate_options` runs at every job start, from the holds that
    job takes, so `task hold --clear` / another hold drops a host from the next job's gate, never drifts."""
    held = set(t.data.get("holds") or ())
    return [h for h in hosts if held & set(HOST_HOLDS.get(h, ()))]


def check_free(t, job):
    """After the wiring: free lab mode only on machines this very JOB holds. The plugin decides from task.json, which a
    `task hold` may have changed since the start's checks. MastRefused: the start is refused."""
    lab, held = t.data.get("mast_lab") or {}, set(job.meta.get("holds") or ())
    if lab.get("mode") == "free":
        gone = [h for h in lab.get("hosts") or [] if HOST_HOLDS.get(h, ("",))[-1] not in held]
        if gone:
            raise MastRefused(f"the task's holds changed while it started: this job does not hold {', '.join(gone)}, so it "
                              "gets no free lab mode; continue the task")


def common_git_dir(workdir):
    """The worktree's common git dir, absolute, read once at task creation (before any worker ran in it): the gate's
    git uses it instead of the worktree's `.git` file, which the worker may rewrite (R6 P5). "" when not a repo."""
    if not workdir:
        return ""
    try:
        p = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=workdir,
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return os.path.realpath(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else ""


def _repo_test(d):
    return bool((d.get("mast_auto") or {}).get("repo_test"))


def scratch_exclude(d):
    """What a finish commit of the task (`d`: task.json) never stages: its snapshot scratch, when --repo-test is on
    (plugin or not). Both forms: the prefix of the files in the folder, and the name itself (a link or file)."""
    return [SCRATCH, SCRATCH + "/"] if _repo_test(d) else []
