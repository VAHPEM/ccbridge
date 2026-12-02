# -*- coding: utf-8 -*-
"""`--mast` for tasks: the policy check at creation and the wiring after setup-project (moved out of `orch_tasks`,
which imports both back by name, so `orchestrator.check_mast` keeps working)."""
import contextlib
import subprocess
import sys

from . import mast, mast_guard, mast_policy
from .orch_base import OrchestratorError, fail_job
from .runner import LAB_HOLDS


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


# --- Mast turns on by itself for untrusted work (`task new`, the bare `beacon` job) ---------------------------------
# Untrusted: `--allow-labhand` (lab tools on hostile samples), a lab hold (`kali`, `windows-desktop`, `utm`) or
# `--untrusted "<what>"` (foreign data: samples, files from a USB drive, downloaded archives, web content to analyse).
# Such a start gets `--mast` without being asked; `--no-mast --why "<reason>"` turns it off, the reason recorded
# (task.json `mast_auto`, decisions.md). Fail closed: when Mast is required but cannot be set up, the start is refused
# with the reason and the opt-out, never started without Mast. Every check runs before anything exists.
MIN_WHY = 8        # characters of a --no-mast reason
OPT_OUT = 'or opt out with --no-mast --why "<reason, at least 8 characters>"'


class MastRefused(Exception):
    """A refused start (usage): nothing was created."""


def auto_args(p, bare=False):
    """The Mast flags of `task new` / `beacon` (one place, so both parsers say the same)."""
    p.add_argument("--mast", nargs="?", const="", metavar="POLICY",
                   help="with --allow-labhand: the lab tools go through the Mast gateway (mast serve --config POLICY; "
                        "default: config mast_policy, ~/mast/examples/policy-labhand.toml); the direct labhand tools "
                        "are denied" + ("" if bare else "; digest / result mark sample-derived text")
                        + ". On by itself for --allow-labhand, a lab hold or --untrusted")
    p.add_argument("--untrusted", metavar="WHAT",
                   help="the work reads foreign data (samples, files from a USB drive, downloaded archives, "
                        "web content to analyse): Mast turns on (needs --allow-labhand)")
    p.add_argument("--no-mast", action="store_true",
                   help="turn the automatic Mast off; needs --why (recorded in task.json and decisions.md)")
    p.add_argument("--why", metavar="REASON", help=f"--no-mast: why (at least {MIN_WHY} characters)")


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
                chrome=None):
    """-> (mast_policy for create_task / check_mast: None = no Mast, "" = config policy, else a path; the record for
    task.json / job meta `mast_auto`, or None when nothing is untrusted and nothing was asked; lines to print).
    MastRefused for a refused start: the caller turns it into a usage refusal before anything exists."""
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
    if mast_arg is not None:          # asked for explicitly: the existing --mast path, recorded with its reasons
        return mast_arg, {"on": True, "auto": False, "reasons": why_on, "opt_out": None}, \
            [f"Mast on: {'; '.join(why_on)}"]
    reason = "; ".join(why_on)
    if chrome is True:
        raise MastRefused(f"Mast is required ({reason}) and --chrome is never given with it: drop --chrome, {OPT_OUT}")
    if not allow_labhand:
        raise MastRefused(f"Mast is required ({reason}) but runs only in front of the lab tools: add "
                          f"--allow-labhand, {OPT_OUT}")
    try:
        info = mast.check(cfg, "")
        _has_tomllib(info.get("bin"))   # the wiring checks its policy copy with it: refused now, before anything exists
    except (mast.MastError, OSError) as e:
        raise MastRefused(f"Mast is required ({reason}) but cannot be set up: {e}; fix it, {OPT_OUT}")
    return "", {"on": True, "auto": True, "reasons": why_on, "opt_out": None}, [f"Mast on: {reason}"]


def _has_tomllib(binary):
    """MastError unless this Python or the mast CLI's has tomllib (`mast_policy._checked` needs one; never skipped)."""
    for py in mast_policy._interpreters(binary):
        try:
            if subprocess.run([py, "-I", "-c", "import tomllib"], capture_output=True, timeout=30,
                              stdin=subprocess.DEVNULL).returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            continue
    raise mast.MastError("no Python with tomllib to check the policy copy (needs Python 3.11+ here or in the "
                         "mast CLI)")


def auto_log(t, rec):
    """The task's decisions.md gets the automatic decision (on, or the recorded opt-out)."""
    if not rec:
        return
    if rec["on"]:
        t.log_decision("mast", "on", f"Mast on{' (automatic)' if rec['auto'] else ''}: {'; '.join(rec['reasons'])}", "")
    else:
        t.log_decision("mast", "off", "--no-mast: Mast off" + (f" for untrusted work ({'; '.join(rec['reasons'])})"
                                                               if rec["reasons"] else ""), rec["opt_out"])


def auto_show(rec, d):
    """`task show`'s Mast line, or "" when nothing was decided."""
    if rec and not rec.get("on"):
        return f"mast off: --no-mast, why: {rec.get('opt_out')}" + (
            f" (untrusted: {'; '.join(rec.get('reasons') or [])})" if rec.get("reasons") else "")
    if d.get("mast"):
        return "mast on" + (f": {'; '.join(rec.get('reasons') or [])}" if rec and rec.get("reasons") else " (--mast)") \
            + (" (automatic)" if rec and rec.get("auto") else "")
    return ""


def hold_check(t, new, no_mast=False, why=""):
    """`task hold` adding a lab hold is untrusted work like `task new --hold`: a task without Mast gets it only with
    `--no-mast --why` (recorded in task.json `mast_auto` and decisions.md) or an opt-out recorded before.
    Mast itself is wired at creation only, so it cannot be turned on here. Runs before the holds change. -> lines."""
    d = t.data
    added = sorted((LAB_HOLDS & set(new)) - set(d.get("holds") or ()))
    rec = d.get("mast_auto") or None
    if no_mast and len((why or "").strip()) < MIN_WHY:
        raise OrchestratorError(f'--no-mast needs --why "<reason>" (at least {MIN_WHY} characters): the opt-out is '
                                "recorded")
    if not added or d.get("mast"):
        if no_mast:
            raise OrchestratorError("--no-mast is for adding a lab hold to a task without Mast" if not added else
                                    f"task {t.id} runs with Mast (set at creation): --no-mast cannot turn it off")
        return []
    reason = f"lab hold {', '.join(added)}"
    if not no_mast:
        if rec and rec.get("on") is False:      # opted out with a recorded reason at creation (or an earlier hold)
            return [f"Mast off: {reason} under the recorded opt-out ({rec.get('opt_out')})"]
        raise OrchestratorError(f"Mast is required ({reason}) and is set only at creation: create the task with the "
                                f"hold (Mast turns on by itself), {OPT_OUT}")
    reasons = list((rec or {}).get("reasons") or []) + [reason]
    rec = {"on": False, "auto": True, "reasons": reasons, "opt_out": why.strip()}
    t.update(mast_auto=rec)
    auto_log(t, rec)
    return [f"Mast off: --no-mast ({why.strip()}); untrusted: {reason}"]
