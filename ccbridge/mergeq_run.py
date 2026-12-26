# -*- coding: utf-8 -*-
"""The merge queue's runner (`python -m ccbridge.mergeq_run <repo name>`; docs/ARCHITECTURE.md "Merge queue"): a plain
detached process, one per repo (`runner.lock`), no model. It takes up to `merge_batch` queued tasks FIFO and runs each
through `orchestrator.finish_prepare` (every refusal check, teardown, the finish commit: finish's own code), merges
those commits onto main in ONE temp worktree exactly as finish merges, runs the repo's full suite there once (first the
short list, config `merge_shortlist`: red there = red, no full suite), and only
then moves main, once, by fast-forwarding it to that tested commit; `finish_close` ends each task. Main is never moved
for part of a batch: a refusal or error leaves main as it was, that task leaves the batch, the rest are re-tested. Red:
the failing tests alone, then (passing) with the batch's changed test files in one session (pass / no changed test
file: a flake, counted, re-run once; fail: order-dependent, red); one task fails, of several the one at fault is named
by the failed tests alone on main + each task (`mergeq_patch.culprits`), unclear: they are bisected; innocent ones
merge after a passing run of exactly what is merged. Main moved, or a task changed since its test: re-test first. A
prepared task not merged stays in review (worktree and branch kept). Stop all (`stopall`): no batch starts; one whose
suite it killed goes back to the queue's front (`stopall.halting`) and the runner exits."""
import os
import sys
import time
import traceback

from . import commit_author, config, jobs, merge_gate, mergeq, mergeq_yield, orchestrator, pause, resources, stopall, tasks, worktree
from . import mergeq_clones as clones, mergeq_patch as mp
from .mergeq import requeue_front

RETESTS = 5         # re-tests of one batch (main moved, a patch changed, a refusal) before it goes back to the queue


class Run:
    """One batch: its repo, base branch, temp worktree and run counter (each suite output: runs/<batch>-<n>.out)."""

    def __init__(self, cfg, name, bid, repo, branch):
        self.cfg, self.name, self.id, self.repo, self.branch = cfg, name, bid, repo, branch
        self.dir = mergeq.qdir(name)
        self.wt, self.n, self.out, self.order_dep, self.ff = self.dir / "wt", 0, None, None, None
        (self.dir / "runs").mkdir(parents=True, exist_ok=True, mode=0o700)

    def note(self, text):
        mergeq.log_event(self.name, f"{self.id}: {text}")

    def test(self, base, entries, check_flake=False):
        """Suite on base + entries' prepared commits, merged in order. -> (passed, {"head": the tested commit,
        "tree": the tree the suite ran on} or None, failing ids, {task: why it did not merge})."""
        self.out = None                          # this run's suite output (none: it did not run)
        merged, conflicts, head = mp.build(self.repo, self.wt, base,
                                           [(e["task"], e["head"], e["msg"]) for e in entries], commit_author.batch(self.cfg, entries))
        if conflicts and not check_flake:        # a subset of a batch that merged together: a failure
            return False, None, [], conflicts
        self.n += 1
        self.show(base, merged)
        if conflicts:
            return None, None, [], conflicts
        tested = {"head": head, "tree": mp.tree_of(self.wt)}        # before the suite can touch the index
        cmd, limit = mergeq.suite_to_run(self.cfg, self.repo), float(self.cfg.get("merge_timeout") or 3600)
        ok, ids = mp.short_then_suite(self, cmd, limit, base, merged, head)
        tested["out"] = str(self.out)
        if check_flake:
            self.order_dep = None
        if not ok and check_flake and ids:
            alone = self.dir / "runs" / f"{self.id}-{self.n}-alone.out"
            passed = stopall.halting(mp.run_suite, cmd, self.wt, alone, limit, ids)[0]      # Stop all: Halt too
            if passed and self._together(cmd, limit, ids, base, head):
                self.note(f"flake: {len(ids)} failing test(s) passed alone ({', '.join(ids[:5])}); batch re-run once")
                mergeq.update(self.name, lambda st: st.update(flakes=int(st.get("flakes") or 0) + 1))
                return self.test(base, entries)
        return ok, (tested if ok else None), ids, {}

    def show(self, base, merged, kind=""):
        """The next run's output file (`self.out`), also in the state (`merge status`)."""
        n = f"{self.n}{kind}"
        self.out = self.dir / "runs" / f"{self.id}-{n}.out"
        mergeq.update(self.name, lambda st: st["running"] and st["running"].update(
            out=str(self.out), base=base, tasks=list(merged)))

    def _together(self, cmd, limit, ids, base, head):
        """Failing tests that passed alone, again in ONE session with the batch's changed test files (path order).
        -> True: a flake (they pass, only other tests fail, or no test file changed); False: order-dependent
        (`self.order_dep` names the ids that failed again)."""
        try:
            files = mp.changed_tests(self.wt, base, head)
        except (worktree.GitError, OSError) as ex:      # no list: today's flake handling (red is not hidden)
            self.note(f"changed test files unknown ({ex}): no order-dependence check")
            files = []
        if not files:
            return True
        out = self.dir / "runs" / f"{self.id}-{self.n}-together.out"
        ok, failing = stopall.halting(mp.run_suite, cmd, self.wt, out, limit, mp.together_ids(ids, files))
        again = [i for i in ids if i in failing]        # only the ids that failed: another failure says nothing
        if ok or not again:
            return True                                 # (the batch re-run still gates the merge)
        self.order_dep = (f"order-dependent: {len(again)} failing test(s) pass alone ({', '.join(again[:5])}) "
                          f"but fail in one session with the batch's changed test files ({', '.join(files[:5])}"
                          f"{', ...' if len(files) > 5 else ''}): not a flake (output {out})")
        self.note(self.order_dep + "; no batch re-run")
        return False

    def why(self, text):
        return f"{self.order_dep}; {text}" if self.order_dep else text     # first: DETAIL_MAX keeps the head


def _result(name, e, state, detail, **extra):
    mergeq.update(name, lambda st: mergeq.add_result(st, e["task"], state, detail, **merge_gate.mark(st, e), **extra))


def take(name, n):
    """A running batch whose runner is gone goes back to the front; then up to `n` entries (`_arbiter`; fifo: FIFO;
    one base branch) become the running batch. -> its entries ([] = nothing to do)."""
    cfg = config.load()

    def fn(st):
        front, datas = set(), {}
        if st.get("running"):
            back = mergeq.in_batch(st)                               # a result since it began: its owner was told
            ids = {e["task"] for e in back}
            st["queue"] = back + [e for e in st["queue"] if e["task"] not in ids]
            st["running"], front = None, ids
        live = []
        for e in st["queue"]:
            try:
                t = tasks.resolve(e["task"])
            except Exception:  # noqa: BLE001 - a deleted dossier leaves the queue
                continue
            if t.status() not in tasks.FINAL:
                datas[t.id] = d = t.data
                live.append(dict(e, base_branch=d.get("base_branch"), repo=clones.first(d.get("repo"))))
        live = _arbiter(live, datas, front, cfg)
        batch = []
        for e in live:
            if len(batch) < max(1, n) and (not batch or (e["base_branch"], e["repo"]) == (batch[0]["base_branch"],
                                                                                         batch[0]["repo"])):
                batch.append(e)
        st["queue"] = [e for e in live if e not in batch]
        if batch:
            st["seq"] = int(st.get("seq") or 0) + 1
            st["running"] = {"id": f"b{st['seq']}", "entries": batch, "since": jobs.now_iso(), "since_ts": time.time(),
                             "tasks": [e["task"] for e in batch], "base": None, "out": None}
            gone = mergeq.prune_runs(name, st)          # under the state's flock: no batch starts meanwhile
            if gone:
                mergeq.log_event(name, f"runs/ pruned: {len(gone)} old suite output(s)")
        return batch, (st["running"] or {}).get("id")
    return mergeq.update(name, fn)


def _arbiter(live, datas, front, cfg):
    """`live` in `resources.arbiter_order` (plan priority, aging); a lost batch (`front`) first; fifo: as is."""
    rest = [e for e in live if e["task"] not in front]
    if resources.is_fifo(cfg) or len(rest) < 2:
        return live
    alld = dict({t.id: t.data for t in tasks.all_tasks()}, **datas)
    last = resources.owner_last_starts(alld)
    ws = [dict(resources.waiter(datas[e["task"]], e.get("enqueued_ts"), alld, last), entry=e) for e in rest]
    return [e for e in live if e["task"] in front] + [w["entry"] for w in resources.arbiter_order(ws, time.time(), cfg)]


def run_batch(run, entries):
    for _ in range(RETESTS):
        entries = _prepare(run, entries)
        if not entries:
            return
        base = mp.rev(run.repo, run.branch)
        ok, tested, ids, conflicts = run.test(base, entries, check_flake=True)
        while conflicts:
            for e in [e for e in entries if e["task"] in conflicts]:
                _result(run.name, e, "conflict", f"does not merge on {run.branch} {base[:10]}: merge {run.branch} in "
                        f"its worktree, then `ccbridge merge enqueue {e['task']}` again ({conflicts[e['task']]})")
            entries = [e for e in entries if e["task"] not in conflicts]
            if not entries:
                return
            ok, tested, ids, conflicts = run.test(base, entries, check_flake=True)
        if not ok:
            entries, tested = _red(run, base, entries, ids)
            if not entries:
                return
        entries = _merge(run, base, entries, tested)
        if not entries:
            return
    run.note(f"{RETESTS} re-tests in a row: {', '.join(e['task'] for e in entries)} left the queue")
    for e in entries:
        _result(run.name, e, "failed", f"re-tested {RETESTS} times ({run.branch} kept moving or the task kept "
                f"changing): `ccbridge merge enqueue {e['task']}` again once it is still")


def _changed(t):
    return worktree.git(["status", "--porcelain", "-uall"], t.data["workdir"]).stdout


def _prepare(run, entries):
    """Each entry's finish up to its merge (`finish_prepare`: every refusal check, teardown, the finish commit on
    its branch; again on a prepared task: nothing new). A refusal or an error: that task leaves the batch with its
    reason, its work as finish left it (finishable later), main untouched. -> entries with the commit to merge."""
    out = []
    for e in merge_gate.staying(run, entries):      # a rule's entry is asked again first; one by hand passes
        try:
            t = tasks.resolve(e["task"])
            lines, res = orchestrator.finish_prepare(t, run.cfg, commit=True, message=e.get("message"),
                                                     trailers=e.get("trailers"), queued=True)
            head = clones.head(run.repo, t.data)
            if res["commit"]:
                t.update(queue_commit=res["commit"])
                t.note(f"merge queue: prepared (batch {run.id}): " + " | ".join(lines))
            out.append(dict(e, head=head, msg=orchestrator.merge_message(t, res["trailers"]), status=_changed(t),
                            commit=res["commit"] or t.data.get("queue_commit")))
        except Exception as ex:  # noqa: BLE001 - one task's refusal or failure: that task only, nothing merged
            _result(run.name, e, "refused", f"finish refused or failed before any merge ({run.branch} unchanged; "
                    f"the task stays finishable): {ex}")
    return out


def _red(run, base, entries, ids):
    """A red batch. -> (the entries whose exact set passed, its test), the culprits failed, the untested rest queued.
    Several tasks: `mp.culprits` names those at fault by small runs, the rest is a new batch (its own whole suite
    run); nobody named (an order-dependent failure passes alone: not asked): `_isolate`."""
    if len(entries) == 1:
        _result(run.name, entries[0], "failed", run.why(f"suite failed: {', '.join(ids[:8]) or 'see the output'}"),
                failing=ids, **({"out": str(run.out)} if run.out else {}))
        return [], None
    fail = (ids, run.out)               # the batch's own output: each small run moves `run.out`
    named = [] if run.order_dep else mp.culprits(run, base, entries, ids)
    for e, (fids, out) in named:
        _result(run.name, e, "failed", f"suite failed with it (its failed tests fail on {run.branch} {base[:10]} + this "
                f"task alone): {', '.join(fids[:8])}", failing=fids, out=str(out))
    if named:
        at_fault = [e["task"] for e, _ in named]
        rest = [e for e in entries if e["task"] not in at_fault]
        run.note(f"at fault: {', '.join(at_fault)}; back to the queue: {', '.join(e['task'] for e in rest) or '-'}")
        requeue_front(run.name, rest)
        return [], None
    ok, tested, culprits, rest = _isolate(run, base, [], None, entries, fail)
    for e, (fids, out) in culprits:
        _result(run.name, e, "failed", run.why(f"suite failed with it (bisected): "
                                              f"{', '.join(fids[:8]) or 'see the output'}"),
                failing=fids, **({"out": str(out)} if out else {}))
    if rest:
        run.note(f"untested after bisection, back to the queue: {', '.join(e['task'] for e in rest)}")
        requeue_front(run.name, rest)
    return ok, tested


def _isolate(run, base, ok, ok_tested, cands, fail):
    """base + ok passes (ok_tested; ok empty: nothing to merge), base + ok + cands fails: `fail` = (failing ids,
    that run's suite output). -> (ok entries, their test, [(culprit, (ids, output))], untested entries)."""
    if len(cands) == 1:
        return ok, ok_tested, [(cands[0], fail)], []
    half = len(cands) // 2
    left, right = cands[:half], cands[half:]
    passed, tested, ids, _ = run.test(base, ok + left)
    if passed:
        return _isolate(run, base, ok + left, tested, right, fail)
    ok2, tested2, culprits, rest = _isolate(run, base, ok, ok_tested, left, (ids, run.out))
    return ok2, tested2, culprits, rest + right


@merge_gate.locking
def _merge(run, base, entries, tested):
    """The gate, then main moves once. Only while main is still `base`, every task still passes finish's checks, its branch and
    worktree are as prepared, and the tested commit holds the tree the suite ran on, main is fast-forwarded to it (nothing else
    can land with it) and each task closed. Else main stays: a refused task leaves with its reason, the rest are re-tested.
    -> entries still to (re-)test, [] when done."""
    if mp.rev(run.repo, run.branch) != base:
        run.note(f"{run.branch} moved since the test: re-test ({run.branch} not moved by the queue)")
        return entries
    refused, changed = [], []
    for e in entries:
        t = tasks.resolve(e["task"])
        why = orchestrator.merge_refusal(t, run.cfg) or merge_gate.why(run, e, t)
        if why:
            _result(run.name, e, "refused", f"finish refused ({run.branch} unchanged; the task stays finishable): "
                    f"{why}")
            refused.append(e)
        elif clones.head(run.repo, t.data) != e["head"] or _changed(t) != e["status"]:
            changed.append(e["task"])
    if refused or changed:
        run.note(f"not merged ({run.branch} unchanged), re-test: " + "; ".join(
            [f"{e['task']} refused" for e in refused] + [f"{x} changed after the test" for x in changed]))
        return [e for e in entries if e not in refused]
    if (got := mp.rev(run.repo, f"{tested['head']}^{{tree}}")) != tested["tree"]:
        run.note(f"the merge result's tree {got[:10]} is not the tested tree {tested['tree'][:10]}: {run.branch} "
                 "unchanged, re-test")
        return entries
    if len(stay := merge_gate.last_call(run, entries)) < len(entries):
        return stay
    cur = worktree.current_branch(run.repo)         # right before: a fast-forward moves the checked-out branch
    p = worktree.git(["merge", "--ff-only", "-q", tested["head"]], run.repo, check=False) if cur == run.branch else None
    if p is None or p.returncode != 0:
        if mp.rev(run.repo, run.branch) != base:
            run.note(f"{run.branch} moved before the fast-forward: re-test")
            return entries
        why = (f"the checkout is on {cur or 'a detached HEAD'}" if p is None else
               " ".join((p.stderr or p.stdout or "git merge --ff-only failed").split())[-300:])
        for e in entries:   # the checkout's state, not the tasks': no suite re-run until the owner re-enqueues
            _result(run.name, e, "refused", f"{run.branch} not fast-forwarded to the tested {tested['head'][:10]} "
                    f"({why}); {run.branch} unchanged, the task stays finishable: fix the checkout, then "
                    f"`ccbridge merge enqueue {e['task']}` again")
        return []
    if mp.rev(run.repo, run.branch) != tested["head"]:
        run.note(f"{run.branch} is not the tested {tested['head'][:10]} after the fast-forward: check {run.branch}")
    ff = run.ff = {"head": tested["head"], "tree": tested["tree"], "ts": time.time(), "repo": str(run.repo),
                   "branch": run.branch, "out": tested["out"], "commits": {e["task"]: e["commit"] for e in entries}}
    try:                                # `run.ff`: a runner error from here on: finish, never `failed` (`_work`)
        mergeq.update(run.name, lambda st: st["running"] and st["running"].update(ff=ff))  # a restart: finish
    except Exception as ex:  # noqa: BLE001 - the record only serves crash recovery: close now all the same
        mergeq.log_quiet(run.name, f"{run.id}: fast-forward record not written ({ex}): closing the batch now")
    _close(run.cfg, run.name, run.id, entries, ff, len(entries))
    return []


def _close(cfg, name, bid, entries, ff, n, after=""):
    """Each entry finished after main was fast-forwarded to `ff["head"]` (a task already done: only told)."""
    err = clones.follow(name, bid, ff)      # None
    for e in entries:
        line = (f"merged into {ff['branch']} (batch {bid}, {n} task(s), {ff['branch']} fast-forwarded to "
                f"the tested {ff['head'][:10]}{after}, suite {ff['out']})")
        try:
            t = tasks.resolve(e["task"])
            if t.status() not in tasks.FINAL:
                lines = orchestrator.finish_close(t, cfg, ["merge queue: " + line],
                                                  {"commit": ff["commits"][e["task"]], "merged": True}, queued=True)
                mergeq.log_quiet(name, f"{bid}: {e['task']} finished: " + " | ".join(lines)[:600])
        except Exception as ex:  # noqa: BLE001 - the tested tree is on main: report, never undo
            line += f"; WARNING: closing the task failed: {ex}"
            mergeq.log_quiet(name, f"{bid}: {e['task']}: {line}")
        try:
            _result(name, e, "done", line)
        except Exception as ex:  # noqa: BLE001 - the next entries are closed all the same; raised at the end
            err = err or ex
    for ln in orchestrator.restart_board(cfg, ff["repo"]):      # once per batch
        mergeq.log_quiet(name, f"{bid}: {ln}")
    if err:
        raise err


def recover_ff(name, cfg):
    """A batch lost AFTER its fast-forward (`running.ff`, written right after `--ff-only`): its tasks are finished
    without a suite re-run when `ff.head` still holds the tested tree and is on the branch; otherwise the record is
    dropped and `take` re-queues the batch (re-test, as before the fast-forward). The batch's other entries (left
    untold, e.g. untested after a bisection) go back to the queue's front. -> True when the batch was finished."""
    st = mergeq.read(name)
    lost = st.get("running") or {}
    ff = lost.get("ff")
    if not ff:
        return False
    bid = lost.get("id")
    why = mp.ff_gone(ff) if isinstance(ff, dict) and isinstance(ff.get("commits"), dict) else "bad record"
    if why:
        mergeq.log_event(name, f"{bid}: found after its fast-forward, but {why}: re-test")
        mergeq.update(name, lambda st: st["running"] and st["running"].pop("ff", None))
        return False
    left = mergeq.in_batch(st)
    done = [e for e in left if e["task"] in ff["commits"]]
    if not left:                        # killed after the last result: nothing left to finish or tell
        mergeq.update(name, lambda st: st.update(running=None))
        return True
    _close(cfg, name, bid, done, ff, len(ff["commits"]), ", before the restart; not re-tested")
    mergeq.ff_finished(name, bid, ff, [e["task"] for e in done])
    requeue_front(name, [e for e in left if e["task"] not in ff["commits"]])
    mergeq.update(name, lambda st: st.update(running=None))
    return True


def main(name):
    """Run batches while work is queued (queued as the lock is released: lock again); code changed: `exec_runner`."""
    start = mergeq.code_fingerprint()       # the code this process runs, read once: each fresh process takes its own
    while True:
        fd = mergeq.hold_runner_lock(name)
        if fd is None:
            return 0                        # another runner holds the repo's lock: it does the work
        try:
            stale = _work(name, start)
        finally:
            mergeq.update(name, lambda st: st.update(runner=None))
            os.close(fd)
        if pause.no_merge() or not mergeq.needs_runner(mergeq.read(name)):
            return 0
        start = mergeq.exec_runner(name, stale, start)  # stale: a fresh process; back: not, or exec failed


def _work(name, start=None):
    mergeq.claim_runner(name)
    run = None
    while not pause.no_merge():             # Stop all, a pause, an open app of `pause_apps`: no batch starts
        if mergeq.own_code(getattr(run, "ff", None)) or mergeq.code_changed(start):
            return True                     # its batch moved its code, or ccbridge / a plugin changed since start
        cfg = config.load()
        try:
            recover_ff(name, cfg)           # a batch lost after its fast-forward: finished, not re-tested
        except Exception as ex:  # noqa: BLE001 - `take` re-queues it: re-tested, as before the fast-forward
            traceback.print_exc()
            mergeq.log_event(name, f"recovery of a fast-forwarded batch failed ({ex}): re-test")
        entries, bid = mergeq_yield.wait(name, cfg) or take(name, int(cfg.get("merge_batch") or 3))  # W5-T8
        if not entries:
            return
        since, run, keep = time.time(), None, False
        try:
            run = Run(cfg, name, bid, entries[0]["repo"], entries[0]["base_branch"])
            run.note(f"started: {', '.join(e['task'] for e in entries)}")
            run_batch(run, entries)
        except stopall.Halt:                # Stop all killed its suite: back to the queue's front, main unchanged
            requeue_front(name, mergeq.in_batch(mergeq.read(name)))
            run.note(f"{pause.cut_by()}: back to the queue's front")
            return
        except Exception as ex:  # noqa: BLE001 - a broken batch must not loop the runner forever
            traceback.print_exc()
            mergeq.log_quiet(name, f"{bid}: runner error: {ex}")
            ff = getattr(run, "ff", None)
            keep = _after_ff_error(name, cfg, bid, entries, since, ff, ex) if ff else False
            if not ff:
                _fail_pending(name, entries, since, f"merge queue error: {ex}")
        finally:
            if run is not None:
                mp.drop_worktree(run.repo, run.wt)
            if not keep:
                mergeq.update(name, lambda st: st.update(running=None))


def _after_ff_error(name, cfg, bid, entries, since, ff, ex):
    """A runner error AFTER main was fast-forwarded to the tested tree: its tasks are merged, never `failed`; the batch
    keeps `running.ff` for the next loop's `recover_ff` (-> True: keep `running`), or (not writable) is closed here."""
    try:
        mergeq.update(name, lambda st: st["running"] and st["running"].update(ff=ff))
        mergeq.log_quiet(name, f"{bid}: error after the fast-forward ({ex}): finished by the recovery, not re-tested")
        return True
    except Exception as ex2:  # noqa: BLE001 - the state is not writable: close what is left directly
        mergeq.log_quiet(name, f"{bid}: fast-forward record not written ({ex2}): closing the batch now")
    try:
        st = mergeq.read(name)
        told = mergeq.told_since(st, since)
        _close(cfg, name, bid, [e for e in entries if e["task"] in ff["commits"] and e["task"] not in told], ff,
               len(ff["commits"]))          # only the merged entries: a bisection's untested rest is queued
    except Exception as ex3:  # noqa: BLE001 - main holds the tested tree: report, never undo or fail the tasks
        mergeq.log_quiet(name, f"{bid}: closing after the fast-forward failed ({ex3}): re-enqueue to finish")
    return False


def _fail_pending(name, entries, since, why):
    """After a runner error: `failed` for each batch task with no result since `since`, not queued, not finished."""
    st = mergeq.read(name)
    told = mergeq.told_since(st, since)
    queued = {e["task"] for e in st["queue"]}
    for e in entries:
        if e["task"] in told or e["task"] in queued:
            continue
        try:
            if tasks.resolve(e["task"]).status() in tasks.FINAL:
                continue
        except Exception:  # noqa: BLE001
            continue
        _result(name, e, "failed", why)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
