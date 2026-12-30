# -*- coding: utf-8 -*-
"""The merge queue of a core that has an account of its own (docs/design/STORE.md 3.2, "Repositories"): it cannot read a home, so it works on its bare
copies `repos/<name>.git` alone. A person's own program has made the finish commit and handed the branch over (`mergeq_hand`); here it is taken in,
tested, merged by moving the copy's branch, and pushed. The person's program closes the task then.

Nothing that a person hands over is believed: the file is looked for under the account of the task's owner and must be theirs, git checks every object,
and a commit that names another person as its author is refused unless the core has it already. `split` puts these in the place of
`mergeq_run`'s own functions when this process is the core's."""
import contextlib
import functools
import os
import re
import stat
import time
from pathlib import Path

from . import (approvals, boardpeople, commit_author, config, corehome, factory_core, jobs, mergeq, mergeq_store, orch_person, store, store_people, tasks)

IN = "/srv/factory-in"
HAND = "refs/factory-hand/"        # + the task: the one name in a bundle that is handed over
NAME = "`ccbridge person ID --name NAME --email ADDRESS`"
MOST = 2 * 2 ** 30                  # bytes of one bundle
HEX = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?\Z")
git = factory_core.git


class Refused(Exception):
    """Why this task's branch is not taken in."""


def table():
    """{the repository's id: {"dir", "branch", "origin", "path"}} of the core's copies."""
    d = jobs.read_json(config.home() / "copies.json", {})
    return d if isinstance(d, dict) else {}


def copy_of(repo):
    """(the bare copy, its branch) of the repository that the store knows by the folder `repo`."""
    from . import repoid
    r = table().get(repoid.key(repo))
    if r is None:
        raise Refused(f"the core has no copy of {repoid.name(repo)}: `ccbridge factory repo` gives it one")
    return config.home() / "repos" / r["dir"], r["branch"]


def rev(d, ref):
    try:
        return git(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], d).strip()
    except store.StoreError:
        return None


# --- take in -----------------------------------------------------------------------------------------------------------
def _fetch_file(account, task):
    """The bundle of `task` as a file of the core's own: whole, a plain file, made by `account`. -> its path"""
    uid = corehome.uid_of(account)
    src, dest = os.path.join(IN, account, f"{task}.bundle"), config.home() / "mergeq" / f".{task}.bundle"
    try:
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise Refused(f"its branch was not handed over ({e.strerror}): `ccbridge merge enqueue {task}` again") from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != uid or st.st_size > MOST:
            raise Refused("what was handed over is no plain file of its owner, or it is too big")
        left = st.st_size
        with open(dest, "wb") as out:
            while left > 0 and (part := fh.read(min(left, 2 ** 20))):
                out.write(part)
                left -= len(part)
    return dest


def _strangers(d, base, ref, mine):
    """The addresses of other people of this store among the authors of the commits that `ref` brings and no branch of the copy has."""
    with store.reader() as r:
        others = {a["email"].lower(): pid for pid, a in store_people.authors(r).items() if a.get("email") and pid != mine}
    seen = git(["log", "--format=%ae", ref, f"^{base}", "--not", "--branches"], d).split()
    return sorted({others[x.lower()] for x in seen if x.lower() in others})


def take_in(e, t, d, branch):
    """The branch of `t` is in the copy `d` as `refs/factory/<task>`, exactly the commit its entry names. `Refused` says why not."""
    head, owner = e.get("head"), orch_person.known(t)
    if not isinstance(head, str) or not HEX.match(head):
        raise Refused(f"its branch was not handed over: `ccbridge merge enqueue {t.id}` again")
    account = boardpeople.accounts().get(owner)
    if not account:
        raise Refused(f"its owner {owner} has no account here")
    if commit_author.of(t) is None:
        raise Refused(f"{owner} has no git name and address on record, so the merge would have no author: {NAME}")
    if (commit := e.get("commit")) is not None and not (isinstance(commit, str) and HEX.match(commit)):
        raise Refused("its entry names no commit")
    ref = f"refs/factory/{t.id}"
    if rev(d, ref) != head:
        p = _fetch_file(account, t.id)
        try:
            git(["-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-write-fetch-head", str(p), f"+{HAND}{t.id}:refs/factory-new/{t.id}"], d)
        except store.StoreError as ex:
            raise Refused(f"its branch cannot be read: {ex}") from None
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(p)
        got, base = rev(d, f"refs/factory-new/{t.id}"), rev(d, f"refs/heads/{branch}")
        try:
            if got != head:
                raise Refused(f"what was handed over is {str(got)[:10]}, its entry says {head[:10]}: `ccbridge merge enqueue {t.id}` again")
            if names := _strangers(d, base, got, owner):
                raise Refused(f"it holds a commit whose author is {', '.join(names)}, and its owner is {owner}")
            git(["update-ref", ref, head], d)
        finally:
            git(["update-ref", "-d", f"refs/factory-new/{t.id}"], d)
    if commit is not None and (rev(d, commit) is None or git(["rev-list", "-n", "1", commit, "--not", head], d).strip()):
        raise Refused(f"its entry names the commit {commit[:10]}, which is not in what was handed over")        # it is written into the task's record


# --- in the place of mergeq_run's functions ------------------------------------------------------------------------------
def why_not(t):
    """What the core can see of a task that may not be merged now. The rest was checked at its owner's (`finish_checks`)."""
    state = t.status()
    return f"task {t.id} is running" if state == "running" else f"task {t.id} is already {state}" if state in tasks.FINAL else None


def _prepare(run, entries):
    from .mergeq_run import _result
    out = []
    for e in entries:
        try:
            run.known, (run.repo, run.branch) = e["repo"], copy_of(e["repo"])
            t = tasks.resolve(e["task"])
            if why := why_not(t):
                raise Refused(why)
            mergeq_store.steady(lambda e=e, t=t: take_in(e, t, run.repo, run.branch))
            out.append(dict(e, msg=str(e.get("msg") or f"Merge ccbridge task {t.id}")[:4000]))
        except mergeq_store.gave_up():
            raise
        except Exception as ex:  # noqa: BLE001 - one task's failure: that task only
            _result(run.name, e, "refused", f"refused before any merge ({run.branch} unchanged; the task stays finishable): {ex}")
    return out


def _merge(run, base, entries, tested):
    """As `mergeq_run._merge`: the branch moves once, from `base` to the tested commit, or not at all."""
    from . import mergeq_run
    refused = []
    for e in entries:
        if why := why_not(tasks.resolve(e["task"])):
            mergeq_run._result(run.name, e, "refused", f"finish refused ({run.branch} unchanged; the task stays finishable): {why}")
            refused.append(e)
    if refused:
        return [e for e in entries if e not in refused]
    if git(["rev-parse", f"{tested['head']}^{{tree}}"], run.repo).strip() != tested["tree"]:
        run.note(f"the merge result is not the tested tree: {run.branch} unchanged, re-test")
        return entries
    ff = {"head": tested["head"], "tree": tested["tree"], "ts": time.time(), "repo": str(run.repo), "branch": run.branch, "out": tested["out"],
          "commits": {e["task"]: e.get("commit") for e in entries}}
    mergeq_store.about_to(run.name, ff)                     # before the branch moves, so a merge is never repeated
    if len(stay := approvals.hold(run, entries)) < len(entries):        # the approval of exactly these commits, looked at once more
        mergeq_store.about_to(run.name)
        return stay
    try:
        git(["update-ref", "-m", f"batch {run.id}", f"refs/heads/{run.branch}", tested["head"], base], run.repo)
    except store.StoreError:                                # it is no longer at `base`
        mergeq_store.about_to(run.name)
        run.note(f"{run.branch} moved since the test: re-test")
        return entries
    run.ff = ff
    mergeq.update(run.name, lambda st: st["running"] and st["running"].update(ff=ff))
    _close(run.cfg, run.name, run.id, entries, ff, len(entries))
    return []


def _close(cfg, name, bid, entries, ff, n, after=""):
    """Every entry is told; its owner's program closes the task (`mergeq_hand.settle`) by what is written into it here."""
    from .mergeq_run import _result
    err = None
    for e in entries:
        line = f"merged into {ff['branch']} (batch {bid}, {n} task(s), {ff['branch']} moved to the tested {ff['head'][:10]}{after})"

        def tell(e=e, line=line):
            t = tasks.resolve(e["task"])
            if t.status() not in tasks.FINAL:
                t.update(queue_merged={"line": line, "commit": ff["commits"].get(e["task"]), "head": ff["head"], "branch": ff["branch"]})
        try:
            mergeq_store.steady(tell)
            _result(name, e, "done", line)
        except Exception as ex:  # noqa: BLE001 - the others are told all the same; raised at the end: the recovery comes back to it
            err = err or ex
    with contextlib.suppress(store.StoreError):
        for e in entries:
            git(["update-ref", "-d", f"refs/factory/{e['task']}"], ff["repo"])
    if err:
        raise err


def split(*functions):
    """Each function of `mergeq_run`, or in the core's process the one of the same name here."""
    def one(fn):
        @functools.wraps(fn)
        def run(*args, **kw):
            return (globals()[fn.__name__] if corehome.is_core() else fn)(*args, **kw)
        return run
    return tuple(one(f) for f in functions)


# --- push ----------------------------------------------------------------------------------------------------------------
def push(d, branch, origin):
    """The copy's branch to its `origin`, with that repository's own key. -> the commit pushed, None: nothing to do. StoreError: refused there."""
    head = rev(d, f"refs/heads/{branch}")
    if not origin or not head or rev(d, "refs/factory-pushed/last") == head:
        return None
    key = config.home() / "keys" / Path(d).name[:-len(".git")]
    ssh = (f"ssh -F /dev/null -i '{key}' -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o ConnectTimeout=20 "
           f"-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile='{config.home() / 'keys' / 'known_hosts'}'")
    git(["push", "-q", origin, f"{head}:refs/heads/{branch}"], d, env={"GIT_SSH_COMMAND": ssh}, timeout=300)
    git(["update-ref", "refs/factory-pushed/last", head], d)
    return head
