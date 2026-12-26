# -*- coding: utf-8 -*-
"""`ccbridge task hold TASK --clear --no-lab --why W`: a task with direct lab access gives it back for its next jobs.

- Only `--allow-labhand` without Mast. A Mast task's marks and wiring, and an untrusted task's, stay as they are: refused.
- Refused while a job of the task lives (its worker has the server): decided under the start lock, so none starts meanwhile,
  and written under the task's own lock.
- `had_labhand` stays for good: billing, the browser, the merge rule and the reviews read it as they read `allow_labhand`, and
  `untrusted.hold_check` gives such a task no lab hold again. Lab access again: a new task.
- What beacon's setup wrote for the lab (the MCP file, the local settings, the CLAUDE.md block) goes at the next start: `unwire`
  takes the task's wiring out, the start sets it up anew without the lab. Wiring from before the task is not ours to change:
  `refuse_leak` refuses a start whose worker would still get the server."""
import subprocess

from . import jobs, resources, tasks, worker_sandbox
from .orch_base import OperationFailed, OrchestratorError, fail_job, refuse_inside_worker
from .orch_finish import teardown

UNTRUSTED = "--untrusted"       # how `untrusted.auto_reasons` begins the reason for foreign data


def _refusal(tid, d):
    """Why the task with the data `d` cannot give lab access back, or ""."""
    rec = d.get("mast_auto") or {}
    if d.get("mast") or d.get("mast_wiring") or rec.get("on"):
        return f"{tid} works behind Mast: its lab access, its marks and its sandbox stay until it ends"
    if d.get("untrusted") or any(str(r).startswith(UNTRUSTED) for r in rec.get("reasons") or []):
        return f"{tid} is marked untrusted: its lab access, its marks and its sandbox stay until it ends"
    if not d.get("allow_labhand"):
        return f"{tid} gave its lab access back already" if d.get("had_labhand") else \
            f"{tid} has no lab access (--allow-labhand); `--clear` alone drops its holds"
    return ""


def give_back_lab(t, holds=(), clear=False, why="", no_mast=False):
    """-> lines. Refused (nothing changed): see the module docstring."""
    refuse_inside_worker()
    if holds or no_mast or not clear:
        raise OrchestratorError("--no-lab goes with --clear alone: `ccbridge task hold TASK --clear --no-lab --why \"...\"`")
    if not (why or "").strip():
        raise OrchestratorError('--no-lab needs --why "<reason>": it is recorded')
    was = []

    def change(d):
        if no := _refusal(t.id, d):
            raise OrchestratorError("refused: " + no)
        was[:] = d.get("holds") or []
        d.update(allow_labhand=False, had_labhand=True, holds=[resources.MAC] if d.get("allow_mac") else [],
                 rewire=bool(d.get("wired") and not d.get("pre_wired")))
        d.pop("hold_amounts", None)
        if d.get("mast_auto"):          # the reasons were the lab alone (`_refusal`): the next job is a normal one
            d["mast_auto"] = dict(d["mast_auto"], reasons=[], given_back=d["mast_auto"].get("reasons") or [])

    with resources.lock():
        d, st = t.data_now, t.status()
        if st in tasks.FINAL:
            raise OrchestratorError(f"task {t.id} is {st}")
        if no := _refusal(t.id, d):
            raise OrchestratorError("refused: " + no)
        live = [j.id for j in jobs.active_jobs() if j.meta.get("task") == t.id]
        if live:
            raise OrchestratorError(f"refused: job {', '.join(live)} of {t.id} is running and still has the lab's server: "
                                    "give the access back when it has ended")
        with tasks.together([t]):
            new = t.update(change)["holds"]
            t.log_decision("hold", t.id, f"lab access given back; holds: {', '.join(new) or '(none)'} "
                                         f"(was {', '.join(was) or '(none)'})", why)
    return [f"task {t.id} gave back its access to the lab; it holds {', '.join(new) or 'nothing'} (was {', '.join(was) or 'nothing'})",
            "takes effect for its next job; it stays barred from the API, and lab access again needs a new task"]


def unwire(cfg, t):
    """At a start, the new job's meta written: the wiring from the time with the lab goes, once. -> is the folder wired now?
    A failure (or a teardown that hangs) counts as a failed beacon step of the start: the task leaves the queue, else every tick
    would start it again; `rewire` stays, so the next try takes the wiring out."""
    if t.data.get("rewire"):
        try:
            lines = teardown(cfg, t)
        except (OrchestratorError, OSError, subprocess.SubprocessError) as e:
            t.update(status="active", queued_reason=None, waiting_for=None)
            if isinstance(e, OrchestratorError):
                raise
            raise OperationFailed(f"beacon teardown failed: {e}") from e
        for line in lines:
            t.note(f"lab access given back: {line}")
        t.update(rewire=False)
    d = t.data
    return bool(d.get("pre_wired") or d.get("wired"))


def refuse_leak(t, job, wd):
    """After the wiring: refuse the start when the worker of a task that gave the lab back would still get labhand."""
    if not t.data.get("had_labhand") or worker_sandbox.LABHAND not in worker_sandbox.worker_mcp_servers(dict(job.meta, cwd=wd)):
        return
    why = (f"{t.id} gave its lab access back, but the wiring of {wd} still names the labhand server, from before this task: "
           "take it out there, or go on in a new task")
    fail_job(job, why)
    t.update(status="failed_to_start", error=why, queued_reason=None, waiting_for=None)
    raise OrchestratorError(why)
