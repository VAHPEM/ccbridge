# -*- coding: utf-8 -*-
"""`--mast` for tasks: the policy check at creation and the wiring after setup-project (moved out of `orch_tasks`,
which imports both back by name, so `orchestrator.check_mast` keeps working)."""
import contextlib
import sys

from . import mast, mast_guard
from .orch_base import OrchestratorError, fail_job


def check_mast(cfg, policy, allow_labhand):
    """`--mast [POLICY]` -> the task's / job's `mast` field ({"policy", "bin"}), None without --mast."""
    if policy is None:
        return None
    if not allow_labhand:
        raise OrchestratorError("--mast needs --allow-labhand: Mast sits in front of the lab tools")
    try:
        return mast.check(cfg, policy)
    except (mast.MastError, OSError) as e:
        raise OrchestratorError(str(e))


def link_warning(mast_info, links, linked):
    """`task new --mast --link`: the sandbox refuses writes through a symlink that leaves the worktree. -> the
    warning lines naming the `--link` paths that were linked, [] without --mast or without such a link."""
    names = [n for n in linked if n in links]
    if not (mast_info and names):
        return []
    return [f"WARNING: --mast with --link: read-only for the worker: {', '.join(names)} (a symlink out of the "
            "worktree; the Mast sandbox blocks writes through it). For output, have the worker use a real "
            "git-ignored directory inside the worktree and copy the results out before `task finish`."]


@contextlib.contextmanager
def kept_on_failure(lines):
    """A failed first start discards create_task's lines: its warning `lines` still reach stderr."""
    try:
        yield
    except BaseException:
        if lines:
            print("\n".join(lines), file=sys.stderr)
        raise


def _wire_mast(t, job, wd, run):
    """Put Mast in front of the lab tools (after setup-project); a failure refuses the start like a mac leak."""
    from .orch_tasks import _race_lock      # orch_tasks imports this module
    try:
        lines = mast_guard.take_over(wd, exclude=job.id)     # an ended bare --mast job's entry here (pol-rev3 F9)
        _, more = mast.wire(wd, run, t.data["mast"], t.data.get("mast_wiring"), lambda r: t.update(mast_wiring=r))
        lines += more
    except (mast.MastError, OSError) as e:
        why = f"--mast wiring failed: {e}"
        fail_job(job, why)
        with _race_lock(t):
            if t.data.get("status") != "lost":
                t.update(status="failed_to_start", error=why, queued_reason=None, waiting_for=None)
        raise OrchestratorError(why)
    t.update(mast_dir=mast.mast_dir(run))
    return lines
