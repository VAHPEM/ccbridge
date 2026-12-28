# -*- coding: utf-8 -*-
"""The tests that the box hides, after the merge (docs/ARCHITECTURE.md "Outside the box, after the merge"; `python -m ccbridge.mergeq_outside <queue>`).

A merge suite in the box (`box.suite`) skips what needs the user's systemd or Docker. Those test files are in the list `tests/OUTSIDE_BOX` of
the repository, and config `merge_outside` names the command that runs them ({repo: command}; none: nothing of this happens).

**Outside the box, and only after the merge.** The code on main is what the live bridge runs anyway, with every right of the user: running its
tests there trusts nothing new. A tree that is NOT merged may be anything a worker wrote, so it never runs here: the commit is looked for on
the branch right before it is laid out (`_on_main`), and the list and the files come from that commit alone.

`after` (the runner, once main moved and the tasks are closed) notes in the queue's state what is to run and starts a process of its own; the
runner goes on with the next batch. The state's part `outside`: `want` (what is to run; it stays until there is a result, so a killed run is
taken up again by `mergeq.ensure_all`), `running`, `last`, `red` ({test: since which batch}), `owed` (files that could not be run), `all_ts`
(the last run of the whole list), `skips` (how many tests the last suites skipped because of the box), `listed` (the files on main's list, noted
at every merge). What is not on that list any more is dropped from `want`, `red` and `owed` at a merge and when a run ends (`_unlisted`):
nothing would run it again. Red changes nothing on main."""
import fnmatch
import os
import re
import shlex
import signal
import subprocess
import sys
import time

from . import box, brake_people, config, corehome, jobs, jobstop, mergeq, mergeq_store, proctree, repoid, stopall, store_door_switch, store_freeze, suite_scope
from . import mergeq_patch as mp

LIST = "tests/OUTSIDE_BOX"
LOCK = "outside.lock"                   # held by the process for its life, as `runner.lock`
WHOSE = "outside-people.json"           # whose tests this process runs, as the runner's `people.json` (`brake_people.works`)
BATCH = "outside"                       # what Stop all calls such a run in place of a batch's id
DAY = 86400
LIMIT_S = 1800                          # both runs together; less when `merge_timeout` is less
POLL_S = 2.0
GRACE_S = 20.0                          # the command ends its own processes after a SIGTERM
TRIES = 3                               # starts of one `want` that ended without a word
FILE = re.compile(r"(?![-/])[\w./-]+\.py")
SKIPS = re.compile(r"^skipped because of the box: (\d+)$", re.M)
SKIPPED = re.compile(r"\b(\d+) skipped\b")


def command(cfg, repo):
    return repoid.setting(cfg.get("merge_outside"), repo) or ""


def seen(base, out, cfg=None):
    """What the runner notes of a suite that passed, for `after`: did it run in the box, and how many tests did it skip because of that (None:
    it does not say)?"""
    n = None
    try:
        with open(out, encoding="utf-8", errors="replace") as fh:
            got = SKIPS.findall(fh.read())
        n = sum(map(int, got)) if got else None
    except (OSError, TypeError):
        pass
    return {"base": base, "boxed": box.on(cfg), "skips": n}


# --- which files ---------------------------------------------------------------------------------------------------------
def listed(text):
    """{test file: the path patterns behind it} of the list: `#` begins a comment; a line that names no plain test file is left out."""
    out = {}
    for line in text.splitlines():
        words = line.split("#")[0].split()
        if words and FILE.fullmatch(words[0]) and ".." not in words[0].split("/"):
            out[words[0]] = words[1:]
    return out


def _list_at(repo, head):
    """{} when the commit has no list; a git that fails raises, so it is not taken for an empty list."""
    if not mp._git(["ls-tree", "--name-only", head, "--", LIST], repo).strip():
        return {}
    return listed(mp._git(["show", f"{head}:{LIST}"], repo).decode("utf-8", "replace"))


def _changed(repo, base, head):
    """The paths the batch changed; None: not known, which counts as all."""
    try:
        return mp._git(["diff", "--name-only", "--no-renames", "-z", base, head], repo).decode("utf-8", "replace").split("\0")[:-1] if base else None
    except (mp.worktree.GitError, OSError):
        return None


def due(files, changed, o, now):
    """Of the list, what is to run after this merge: all once a day; else what covers a changed path, is itself changed, was red, or is owed."""
    if changed is None or not 0 <= now - float(o.get("all_ts") or 0) < DAY:
        return sorted(files)
    again = {i.split("::")[0] for i in o.get("red") or ()} | set(o.get("owed") or ())
    return sorted(f for f, pats in files.items() if f in again or f in changed or any(fnmatch.fnmatch(c, p) for c in changed for p in pats))


# --- the runner's side -----------------------------------------------------------------------------------------------------
def after(cfg, name, bid, ff, ids):
    """Main was fast-forwarded to `ff["head"]` and the tasks `ids` are closed. Never raises: the merge is done."""
    try:
        got = ff.get("outside") or {}
        boxed = got.get("boxed")                # outside the box the suite skipped nothing for it: no file is due
        if not boxed and not mergeq.read(name).get("outside"):
            return
        repo, head = ff["repo"], ff["head"]
        files = _list_at(repo, head) if boxed and command(cfg, repo) else {}
        changed, now = _changed(repo, got.get("base"), head) if files else None, time.time()

        def fn(st):
            o = dict(st.get("outside") or {})
            if o.get("seen") == head:           # a batch that is closed a second time, after a restart
                return
            o["seen"] = head
            if got.get("skips") is not None:
                o["skips"] = ((o.get("skips") or []) + [got["skips"]])[-5:]
            else:
                o.pop("skips", None)            # not known of this suite: an older one's number is not "the last suite"'s
            o["listed"] = sorted(files)         # none when this is switched off
            _unlisted(o)
            pick = due(files, changed, o, now)
            if pick:
                w = o.get("want") or {}         # not run yet: this commit holds that one too
                pick = sorted(set(pick) | set(w.get("files") or ()) & set(files))
                o["want"] = {"repo": repo, "branch": ff["branch"], "head": head, "batch": bid, "files": pick, "all": pick == sorted(files),
                             "tasks": list(dict.fromkeys((w.get("tasks") or []) + list(ids))), "tries": 0}
            st["outside"] = o
        mergeq_store.steady(lambda: mergeq.update(name, fn))
        ensure(name)
    except Exception as e:  # noqa: BLE001 - the merge is done and told; what is noted is started by the next tick
        mergeq.log_quiet(name, f"{bid}: tests outside the box not started: {type(e).__name__}: {e}")


def _unlisted(o):
    """Drop what is not on main's list any more: no run would ever clear it. A list that was never noted drops nothing."""
    files = o.get("listed")
    if files is None:
        return
    o["red"] = {i: b for i, b in (o.get("red") or {}).items() if i.split("::")[0] in files}
    o["owed"] = [f for f in o.get("owed") or () if f in files]
    if w := o.get("want"):
        left = [f for f in w["files"] if f in files]
        if left:
            o["want"] = dict(w, files=left, all=bool(w.get("all")) and set(files) <= set(left))
        elif not o.get("running"):              # a run that goes on needs its `want`: Stop all finds it by that; `_result` or `_cut` ends it
            o.pop("want")


def _want(st):
    return (st.get("outside") or {}).get("want")


def ensure(name, st=None):
    """A process for what waits, when none runs. -> output lines"""
    want = _want(st or mergeq.read(name))
    if not want or not mergeq.runner_free(name, LOCK) or brake_people.elsewhere() or brake_people.holds(want.get("tasks")):
        return []
    return [f"merge queue {name}: tests outside the box started (process {mergeq.spawn(name, 'mergeq_outside', 'outside')})"]


# --- the process -------------------------------------------------------------------------------------------------------------
@store_freeze.runner        # its writes wait for the end of an import: what a run found must not be lost
@store_door_switch.as_core
@corehome.merger
def main(name):
    while True:
        fd = mergeq.hold_runner_lock(name, LOCK)
        if fd is None:
            return 0                            # another one does the work
        try:
            suite_scope.end_left(mergeq.qdir(name) / "outside" / "wt")      # of a process that was killed
            mergeq_store.sign(fd, True)         # for Stop all, which freezes and kills this process with all it started
            while (want := _want(_read(name))) and not brake_people.holds(want.get("tasks")):
                if not _one(name, want):
                    return 0                    # cut: `want` stays, a tick starts it again
        finally:
            os.close(fd)
        want = _want(_read(name))
        if not want or brake_people.holds(want.get("tasks")):       # noted while the lock was let go: once more
            return 0


def _read(name):
    with mergeq_store.runner_waits():
        return mergeq.read(name)


def _change(name, fn):
    """`fn(outside)` on the state's part; with the store on it waits for a server that is away."""
    def change(st):
        o = dict(st.get("outside") or {})
        fn(o)
        st["outside"] = o
    with mergeq_store.runner_waits():
        mergeq_store.steady(lambda: mergeq.update(name, change))


def _on_main(want):
    """The commit is on the branch, so it was merged: nothing else is ever run outside the box."""
    p = mp.worktree.git(["merge-base", "--is-ancestor", want["head"], f"refs/heads/{want['branch']}"], want["repo"], check=False)
    return p.returncode == 0


def _one(name, want):
    """Run `want` and write down what came of it. -> False when it was cut by Stop all or a pause."""
    cfg, began = config.load(), time.time()
    cmd, wt = command(cfg, want["repo"]), mergeq.qdir(name) / "outside" / "wt"
    out = mergeq.qdir(name) / "runs" / f"{want['batch']}-0-outside.out"
    with mergeq_store.runner_waits():           # whose pause or Stop all cuts it
        mergeq_store.steady(lambda: brake_people.works(name, want.get("tasks") or [], WHOSE))
    if not cmd:                                 # switched off meanwhile
        _change(name, lambda o: (_taken(o, want), o.update(listed=[]), _unlisted(o)))
        return True

    there = {}

    def start(o):
        there["want"] = o.get("want")
        if not there["want"]:                   # a merge took all of it off the list since it was read
            return
        if there["want"]["head"] == want["head"]:
            o["want"] = dict(o["want"], tries=int(want.get("tries") or 0) + 1)
        o["running"] = {"head": want["head"], "batch": want["batch"], "files": want["files"], "since": jobs.now_iso(), "out": str(out)}
    _change(name, start)
    if not there["want"]:
        return True
    ids, error = [], ""
    try:
        if int(want.get("tries") or 0) >= TRIES:
            raise RuntimeError(f"{TRIES} runs ended without a result")
        if not _on_main(want):
            raise RuntimeError(f"{want['head'][:10]} is not on {want['branch']}: not run")
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        wt.parent.mkdir(exist_ok=True, mode=0o700)
        mp.drop_worktree(want["repo"], wt)
        mp._git(["worktree", "add", "--detach", str(wt), want["head"]], want["repo"])
        ids = _tests(shlex.split(cmd), wt, out, want["files"], time.monotonic() + min(LIMIT_S, float(cfg.get("merge_timeout") or LIMIT_S)))
    except stopall.Halt:
        _change(name, lambda o: _cut(o, want))
        return False
    except Exception as e:  # noqa: BLE001 - said in `merge status` and to the owners; the files are owed to the next merge
        error = " ".join(f"{e}".split())[-300:] or type(e).__name__
    finally:
        mp.drop_worktree(want["repo"], wt)
    _change(name, lambda o: _result(o, want, ids, error, out, began))
    text = f"red: {', '.join(ids[:8])}" if ids else f"not tested: {error}" if error else "passed"
    mergeq.log_quiet(name, f"{want['batch']}: outside the box on {want['head'][:10]}, {len(want['files'])} test file(s): {text} ({out})")
    return True


def _cut(o, want):
    o.pop("running", None)
    if o.get("want") and o["want"]["head"] == want.get("head"):
        o["want"] = dict(o["want"], tries=0)
    _unlisted(o)


def _taken(o, want):
    o.pop("running", None)
    if (o.get("want") or {}).get("head") == want["head"]:       # else a later merge asked for more meanwhile
        o.pop("want")


def _placed(ids, ran, listed):
    """The failed ids as `<listed file>::<test>`, since `red` is kept and cleared by file. The command is the repository's own and may name a file
    from another folder or by its full path; when no file of the run fits, all of them stand for that id, so a red run is never lost."""
    out = []
    for i in ids:
        path, sep, test = i.partition("::")
        if path in ran or path in listed:
            out.append(i)
            continue
        fits = [f for f in sorted(ran) if f.endswith("/" + path) or path.endswith("/" + f)]
        out += [f + sep + test for f in fits] or sorted(ran)
    return list(dict.fromkeys(out))


def _result(o, want, ids, error, out, began):
    _taken(o, want)
    ran, red, listed = set(want["files"]), dict(o.get("red") or {}), set(o.get("listed") or ())
    ids = _placed(ids, ran, listed)
    if error:
        o["owed"] = sorted(set(o.get("owed") or ()) | ran)
    else:
        o["owed"] = sorted(set(o.get("owed") or ()) - ran)
        o["red"] = dict({i: b for i, b in red.items() if i.split("::")[0] not in ran}, **{i: red.get(i) or want["batch"] for i in ids})
        if want.get("all") and listed <= ran:   # not when a merge put a file on the list meanwhile
            o["all_ts"] = began
    _unlisted(o)                                # a merge while this ran may have taken files off the list
    n = SKIPPED.findall(_tail(out))
    o["last"] = {"n": int((o.get("last") or {}).get("n") or 0) + 1, "ok": not ids and not error, "error": error, "failing": ids,
                 "tasks": want["tasks"], "batch": want["batch"], "head": want["head"], "files": len(ran), "skipped": int(n[-1]) if n else 0,
                 "out": str(out), "ts": time.time(), "when": jobs.now_iso()}


def _tail(path):
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - 4000))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _tests(argv, wt, out, files, end):
    """The listed files, and those that failed once more. -> what is still red: ids, or the files when the output names none"""
    open(out, "wb").close()
    ids = stopall.halting(_run, argv, wt, out, files, end)
    return stopall.halting(_run, argv, wt, out, ids, end) if ids else []


def _run(argv, wt, out, what, end):
    """One run in the plain environment of the queue's runner, without a box. -> [] when it passed, else what failed"""
    at, scope = os.path.getsize(out), suite_scope.of(config.load(), wt)
    with open(out, "ab") as fh:
        p = (scope.popen if scope else subprocess.Popen)(argv + list(what), cwd=str(wt), stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while True:
                try:
                    rc = p.wait(timeout=POLL_S)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() > end:
                        raise RuntimeError("the time limit was reached: stopped") from None
                    if stopall.cutting():
                        raise stopall.Halt() from None
        finally:
            try:
                _end(p)
            finally:
                if scope:
                    scope.end()
    if rc == 0:
        return []
    with open(out, "rb") as fh:
        fh.seek(at)
        return list(dict.fromkeys(mp.FAIL_RE.findall(fh.read().decode("utf-8", "replace")))) or list(what)


def _end(p):
    """End what still runs: asked first, so the command can end its own processes in order; then all that is left of its tree is killed, also
    what left its group (looked for before: a parent that has ended names no children)."""
    if p.poll() is not None:
        return
    below = {pid: jobs.proc_start(pid) for pid in jobstop.descendants(p.pid)}
    try:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=GRACE_S)
    except ProcessLookupError:
        p.wait()
    except subprocess.TimeoutExpired:
        proctree.kill_tree(p)
        p.wait()
    for pid, start in below.items():
        if start and jobs.proc_start(pid) == start:         # the same process still, not a stranger with its pid
            proctree.signal_pid(pid, signal.SIGKILL)


# --- what people see ---------------------------------------------------------------------------------------------------------
def lines(st):
    """The lines of `merge status`."""
    o, out = st.get("outside") or {}, []
    if o.get("skips"):
        *old, n = o["skips"]
        out.append(f"skipped because of the box: {n} test(s) of the last suite" + (f" (the ones before: {', '.join(map(str, old))})" if old else ""))
    last, red = o.get("last") or {}, o.get("red") or {}
    if red:
        out.append(f"main is red outside the box: {', '.join(list(red)[:8])}{f' (+{len(red) - 8} more)' if len(red) > 8 else ''}; "
                   f"since {', '.join(dict.fromkeys(red.values()))}; output: {last.get('out')}")
    if last.get("error") and o.get("owed"):
        out.append(f"not tested outside the box on {last['head'][:10]}: {last['error']}; output: {last.get('out')}")
    elif last.get("ok") and not red:
        out.append(f"outside the box: passed on {last['head'][:10]} at {last['when']} ({last['files']} file(s), {last['skipped']} test(s) skipped)")
    if w := o.get("want"):
        out.append(f"outside the box: {len(w['files'])} test file(s) to run on {w['head'][:10]}"
                   + (f"; a run began {o['running']['since']}" if o.get("running") else ""))
    return out


def told(name, st, now, hours):
    """[(task, signal, line)]: a red run, or one that could not test, for the owners of the tasks that were merged before it."""
    o = st.get("outside") or {}
    last = o.get("last") or {}
    failing = [i for i in last.get("failing") or () if i in (o.get("red") or {})]        # what left the list since is not told any more
    if not last or last["ok"] or not (o.get("owed") if last["error"] else failing) or now - float(last["ts"]) > hours * 3600:
        return []
    what = f"not tested outside the box: {last['error']}" if last["error"] else f"main is red outside the box: {', '.join(failing[:8])}"
    return [(t, f"merge:outside:{name}:{last['n']}", f"{t}: merge_outside: {what}; batch {last['batch']} stays merged; output: {last['out']}")
            for t in last["tasks"]]


def add_items(out, name, st, now, hours):
    """`told` among the board items `out` (`mergeq.items`): in the task's own item when its merge has one."""
    for t, sig, line in told(name, st, now, hours):
        mine = next((i for i in out if i["id"] == t), None)
        if mine:
            mine["signals"].append(sig)
            mine["lines"][sig] = line
            mine["attention"] = line
        else:
            out.append({"id": t, "status": "merge", "attention": line, "waits_for_finish": False, "signals": [sig], "lines": {sig: line},
                        "kind": "merge"})


# --- Stop all (`stopall_merge`) ------------------------------------------------------------------------------------------------
def live(name, st):
    """[item of Stop all] while the process runs (its lock is held), or was killed and its tests go on in their scope; the tasks behind it say
    whose it is."""
    w, left = _want(st), suite_scope.still(mergeq.qdir(name) / "outside" / "wt")
    if not (w or left):                     # most queues: the lock is not asked for, asking makes its file
        return []
    try:
        if not left and mergeq.runner_free(name, LOCK):
            return []
    except OSError:                         # not known: listed, `stopall_merge.end` says why; the other batches are found all the same
        pass
    w = w or {"repo": st.get("repo"), "tasks": ((st.get("outside") or {}).get("last") or {}).get("tasks") or []}
    return [{"repo": w["repo"], "batch": BATCH, "name": name, "tasks": w["tasks"]}]


def stopped(name):
    """After Stop all killed the process: `want` stays and is run again after Restart all; that start does not count as a failed one."""
    try:
        mergeq.update(name, lambda st: st.get("outside") and _cut(st["outside"], _want(st) or {}))
    except Exception as e:  # noqa: BLE001 - e.g. the store is away: the run is stopped, only its count stays
        mergeq.log_quiet(name, f"stopped tests outside the box not noted: {e}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
