# -*- coding: utf-8 -*-
"""ccbridge-mast, in-tree plugin (API_VERSION 1): the Mast modules (`mast`, `mast_guard`, `mast_policy`, `mast_taint`,
`mast_repotest`, `mast_sandbox`, `mast_protect`, `orch_mast`, `logmast`) and every Mast hook `ccbridge.ext` requires.
Core reaches it only through `ext` (`ext.require_mast(...).<hook>`, `untrusted.hook`), never by import (the
`ccbridge/<module>.py` shims alias these modules until W4-T8). The plugin imports only core's plugin API (`tests/
test_mast_fail_closed.py` `api_v1`). A later wave moves this package into its own repo.

Errors: `check`, `wire_bare`, `strip_task` raise MastError / OSError as the code they wrap; core treats any hook
exception as a refusal (`untrusted.HookFailed`)."""
import os

from ccbridge.orch_base import OperationFailed, OrchestratorError

from . import logmast, mast, mast_guard, mast_policy, mast_protect, mast_taint, orch_mast
from .mast import MastError  # noqa: F401  (the hooks' error class)

API_VERSION = 1


# --- starts ----------------------------------------------------------------------------------------------------
def check(cfg, policy, allow_labhand, probe=False):
    """`--mast [POLICY]` -> the `mast` field ({"policy", "bin"}), None without --mast; MastError when refused.
    `probe` (the automatic Mast of `untrusted.auto_decide`): a Python with tomllib is required too, checked now."""
    if policy is None:
        return None
    if not allow_labhand:
        raise MastError("--mast needs --allow-labhand: Mast sits in front of the lab tools")
    info = mast.check(cfg, policy)
    if probe:
        orch_mast._has_tomllib(info.get("bin"))
    return info


def held_by(top, info, beacon_home):
    """The protected paths the project at `top` holds (the task then gets a worktree)."""
    return mast_protect.held_by(top, info["policy"], info.get("bin"), beacon_home)


def link_warning(info, links, linked):
    return orch_mast.link_warning(info, links, linked)


def wire_task(t, job, wd, run):
    """A task's start: Mast in front of the lab tools. A failure fails the job and the start (OrchestratorError)."""
    return orch_mast._wire_mast(t, job, wd, run)


def wire_bare(job, project, run, info):
    """A bare `beacon --mast` job: an ended bare job's entries taken over, then wired. -> lines to print (one per
    take-over line, then the wiring's lines joined). MastError / OSError when the wiring failed."""
    lines = mast_guard.take_over(project, exclude=job.id)
    _, more = mast.wire(project, run, info, None, lambda r: job.update(mast_wiring=r))
    job.update(mast_dir=mast.mast_dir(run))
    return lines + ["\n".join(more)]


def direct_denied_warning(cwd):
    return mast_guard.direct_denied_warning(cwd)


def accept_policy(t):
    """`task continue --accept-policy`: the changed source policy's hash approved for the next start. -> lines."""
    info = t.data.get("mast")
    if not info:
        raise OrchestratorError(f"--accept-policy: task {t.id} has no --mast")
    try:
        new = mast.sha256(info["policy"])
    except OSError as e:
        raise OrchestratorError(f"--accept-policy: cannot read {info['policy']}: {e}")
    old = ((t.data.get("mast_wiring") or {}).get("source_sha256") or info.get("source_sha256") or "")

    def change(d):
        d["mast"] = dict(d.get("mast") or {}, source_sha256=new)
        if d.get("mast_wiring"):
            d["mast_wiring"] = dict(d["mast_wiring"], source_sha256=new)
    t.update(change)
    t.log_decision("accept-policy", t.id, f"source policy {info['policy']} sha256 {old[:12] or '?'} -> {new[:12]}",
                   "the orchestrator read the changed source policy and approved it for the next start")
    return []


def repo_test_paragraph(t):
    """The worker prompt's repo-test rules, or "" without --repo-test (core asks only when the task has Mast)."""
    return orch_mast.repo_test_paragraph(t)


# --- ends ------------------------------------------------------------------------------------------------------
def strip_task(t):
    """Remove exactly the Mast wiring this task added, then forget the record (as `orch_finish.strip_mast`)."""
    try:
        staged = [x for x in [mast_policy.remove_stage(t.id)] if x]
    except OSError as e:
        raise OperationFailed(f"removing the repo-test stage failed: {e}")
    staged += mast_policy.remove_scratch(t.data)
    rec, wd = t.data.get("mast_wiring"), t.data.get("workdir")
    if not rec or not wd or not os.path.isdir(wd):
        return staged
    gone = mast_guard.drift(wd, rec)
    try:
        lines = mast.strip(wd, rec)
    except (mast.MastError, OSError) as e:
        raise OperationFailed(f"removing the Mast wiring failed: {e}")
    if gone:
        lines.insert(0, f"mast: WARNING: {len(gone)} part(s) of the Mast wiring were changed or removed while the "
                        "task ran: " + ", ".join(gone[:5]) + (" …" if len(gone) > 5 else ""))
    t.update(mast_wiring=None)
    return lines + staged


def strip_job(job, why):
    return mast_guard.strip_job(job, why)


def cleanup(dry_run=False):
    """`ccbridge cleanup`: every ended bare --mast job's wiring stripped (dry run: named). -> lines."""
    out = []
    for j in mast_guard.ended_bare():
        if dry_run:
            out.append(f"would strip job {j.id}'s Mast wiring from {j.meta.get('cwd')}")
        else:
            out += mast_guard.strip_job(j, "ccbridge cleanup")
    return out


# --- taint marks -----------------------------------------------------------------------------------------------
def mark_job_text(job, text):
    return mast_taint.mark_job_text(job, text)


def mark_task_text(t, text):
    return mast_taint.mark_task_text(t, text)


def mark_result(job, r):
    return mast_taint.mark_result(job, r)


def show(d):
    """`task show`'s Mast line(s)."""
    line = orch_mast.auto_show(d.get("mast_auto"), d)
    return [line] if line else []


# --- Log tab (`logread`: the "mast" stream) ----------------------------------------------------------------------
def log_sources():
    return logmast.sources()


def log_row(raw):
    return logmast.row(raw)


def log_parsed(raw, fields):
    return logmast.parsed(raw, fields)


def log_match(r):
    return logmast.match_text(r)


def log_text(v):
    return logmast.text(v)


def log_kept(name, build):
    return logmast.kept(name, build)


# --- the --mast sandbox ------------------------------------------------------------------------------------------
def protect_targets():
    """The plugin directories a `--mast` sandbox must not write: this package's `plugins/mast`."""
    return [os.path.dirname(os.path.dirname(os.path.realpath(__file__)))]
