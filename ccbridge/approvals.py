# -*- coding: utf-8 -*-
"""What waits for the administrator's approval, and the merge queue's stop for it (docs/design/STORE.md 3.2, "Approvals, as built").

Config `approvals` {repository: true} (off by default): a queued task that touches a risk path of its repository (`review_risk_paths`, `*.md` too, and always `approval_paths.GUARDS`) merges only
when `store_approvals` has the row (`merge:<task>`, its commit). Config `approvals_host` [repository]: the commit its checkout is on waits as `host:<repository>`.

- **The version of a merge is the task's prepared commit**, the one the queue merges. A commit fixes its files and its whole history, so nothing can be put in
  its place after the click; one more commit, a join with main or a repair is another commit. What a batch adds from main is not in it: no second click.
  (The tree of a batch would change with every other merge.)
- **No merge follows a rename** in such a repository (`merge_args`): git would carry an edit of a file that main moved onto a risk path there, under a name that
  the task's own change does not have. It is a conflict instead; after `task join-main` the task's change has the new name, and waits.
- `hold(run, entries)`, in the runner after each preparation and again right before main moves (`merge_gate.last_call`): who lacks the row goes back to
  the queue with `approval` {what, version, files, since, was} and out of the batch. `waiting` keeps it there while it is unchanged and unapproved, so it
  holds up nobody; changed, it is prepared anew under its new commit. What cannot be looked up waits: never a yes.
- **The core with an account of its own** sees no home: it merges in its bare copy, so `_named` finds the settings of a copy's repository, a task is
  unchanged while its entry names the same handed-over commit (`_still`), and a host's version is the commit of its copy's branch.
- `pending()` is the list of the window; `item` the one row a click names, looked at anew. No code here approves."""
import contextlib
import os
import time

from . import approval_paths, config, corehome, mergeq, orch_ident, repoid, review_need, tasks, worktree
from . import mergeq_clones as clones, mergeq_patch as mp

FILES = 60                              # changed risk files kept in the queue's entry and shown (`more`: how many there are besides)
PATCH_MAX = 4 * 1024 * 1024             # bytes of a change that a page gets; a longer one says that it is cut
EMPTY = {40: "4b825dc642cb6eb9a060e54bf8d69288fbee4904", 64: "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"}       # git's empty tree


def _named(repo):
    """-> (the folder that the store and the settings know `repo` by, what else the settings may call it). In the core `repo` may be its bare copy, whose
    own path is in no setting: taken for a repository without approvals, it would be merged without a click."""
    if not corehome.is_core():
        return repo, ()
    from . import mergeq_bare
    p = os.path.normpath(str(repo))
    for rid, r in mergeq_bare.table().items():
        if p in (os.path.normpath(str(r.get("path") or "")), str(config.home() / "repos" / r["dir"])):
            return r.get("path") or repo, _names_of(rid, r)
    if os.path.dirname(p) == str(config.home() / "repos"):
        raise LookupError(f"the core's table does not know its copy {os.path.basename(p)}")
    return repo, ()


def _names_of(rid, r):
    return {rid, r["dir"].removesuffix(".git"), os.path.basename(r.get("path") or "")} - {""}


def on(cfg, repo):
    values = cfg.get("approvals")
    if not repo or not values:
        return False
    path, more = _named(repo)
    return any(values.get(n) is True for n in more) or repoid.setting(values, path) is True


def what_of(task):
    return f"merge:{task}"


def merge_args(cfg, repo):
    """Options of git for every merge of a task into `repo`'s main: with approvals on no file's or directory's rename is followed."""
    return ("-c", "merge.renames=false") if on(cfg, repo) else ()


def _diff(repo, *args):
    """What `git diff` prints; a byte that is not UTF-8 is U+FFFD, in a name too."""
    return mp._git(["diff", "--no-renames", "--no-ext-diff", *args], repo).decode("utf-8", "replace")


def _names(repo, *args):
    return [f for f in _diff(repo, "--name-only", "-z", *args).split("\0") if f]


def risk_files(cfg, repo, branch, head):
    """The files on a risk path that `head` changes on `branch`; its own change alone, a main it took in does not count.
    What guards the approval itself is always one (`approval_paths.GUARDS`), whatever the setting says."""
    rx = [review_need.glob_re(g) for g in (*review_need.risk_globs(cfg, _named(repo)[0]), *approval_paths.GUARDS)] + [approval_paths.ROOT_NAME]
    return [f for f in _names(repo, f"{branch}...{head}") if any(r.match(f.replace("\n", " ")) for r in rx)]     # `**` stops at a line's end


def _line(ex):
    return " ".join(str(ex).split())[:300] or type(ex).__name__


def _missing(pairs):
    """-> ({(what, version)} without a row, why it cannot be told or "")."""
    from . import store, store_approvals
    try:
        return set(pairs) - store_approvals.approved(pairs), ""
    except store.StoreError as e:
        return set(pairs), _line(e)


# --- the queue ---------------------------------------------------------------------------------------------------------
def hold(run, entries):
    """The `entries` (prepared: `head`) that may go on; the others wait in the queue for their approval."""
    cfg = config.load()                 # anew: the switch may have been turned since the batch began
    if not entries or not on(cfg, run.repo):
        return entries
    risky, told = {}, []
    for e in entries:
        try:
            files = risk_files(cfg, run.repo, run.branch, e["head"])
        except Exception as ex:  # noqa: BLE001 - this task only: not known is never a yes, and the others go on
            from . import merge_gate
            why = f"whether it touches a risk path cannot be told ({_line(ex)})"
            merge_gate._leave(run, e, f"finish refused ({run.branch} unchanged; the task stays finishable): {why}", why)
            continue
        told.append(e)
        if files:
            risky[e["task"]] = files
    entries = told
    if not risky:
        return entries
    gone, why = _missing([(what_of(e["task"]), e["head"]) for e in entries if e["task"] in risky])
    out = []
    for e in entries:
        if (what_of(e["task"]), e["head"]) not in gone:
            out.append(e)
            continue
        _park(run, e, risky[e["task"]], why)
    return out


def _park(run, e, files, why):
    had = e.get("approval") or {}
    a = {"what": what_of(e["task"]), "version": e["head"], "files": files[:FILES], "more": max(0, len(files) - FILES), "was": clones.mark(e.get("status")),
         "since": had.get("since") if had.get("version") == e["head"] else time.time()}
    keep = dict(mergeq.unprepared(e), approval=a)

    def fn(st):
        b = st.get("running") or {}
        by_rule = not e.get("rule") or any(x["task"] == e["task"] and x.get("rule") for x in b.get("entries") or ())
        if b:
            b["entries"] = [x for x in b.get("entries") or () if x["task"] != e["task"]]
            b["tasks"] = [x for x in b.get("tasks") or () if x != e["task"]]
        if not by_rule:                 # a command by hand took it over meanwhile
            keep.pop("rule", None)
        st["queue"] = [keep] + [x for x in st["queue"] if x["task"] != e["task"]]
    mergeq.update(run.name, fn)
    run.note(f"{e['task']} waits for approval of {e['head'][:12]} ({len(files)} risk file(s))" + (f": {why}" if why else ""))
    if had.get("version") != e["head"]:
        _tell(_named(run.repo)[0], e["task"])


def _tell(repo, task):
    """The administrator's screen and phone, as for a question; best effort."""
    try:
        from . import termnotify
        name = termnotify.clean(os.path.basename(str(repo).rstrip("/")))
        termnotify.post(termnotify.osascript, f"{name}: {task} waits for your approval", "#/")
    except Exception as ex:  # noqa: BLE001 - a notice never stops the queue
        print(f"approvals: no notice: {ex}", flush=True)


def _same(repo, d, a):
    """Is the task (its task.json `d`) still at the commit that was prepared, with nothing new in its worktree?"""
    try:
        return clones.head(repo, d) == a.get("version") and clones.mark(clones.changed(d)) == a.get("was")
    except Exception:  # noqa: BLE001 - not known: prepared anew, and looked at again before it merges
        return False


def _split():
    return corehome.is_core() or corehome.is_person()


def _still(repo, d, e):
    """`_same` for the queue's entry `e`. The core has no look at the worktree: what was handed over counts, and a later hand-over is another commit."""
    return e.get("head") == e["approval"].get("version") if _split() else _same(repo, d, e["approval"])


def waiting(entries, known=None):
    """The tasks among the queue's `entries` that wait for an approval now. No git and no question of the store unless one of them was stopped for it."""
    held = [e for e in entries if isinstance(e.get("approval"), dict)]
    if not held:
        return set()
    cfg, out = config.load(), {}
    for e in held:
        try:
            # the core's board starts the runner and may not read a task of a private repository: the entry says enough
            d = e if _split() else (known or {}).get(e["task"]) or tasks.resolve(e["task"]).data
            repo = d["repo"] if _split() else clones.first(d["repo"])
            if on(cfg, repo) and _still(repo, d, e):
                out[(what_of(e["task"]), e["approval"]["version"])] = e["task"]
        except Exception:  # noqa: BLE001 - a deleted dossier leaves the queue when it is taken
            continue
    return {out[p] for p in _missing(out)[0]} if out else set()


def ready(entries):
    """The queue's `entries` that a runner may take."""
    wait = waiting(entries)
    return [e for e in entries if e.get("task") not in wait]


def direct(cfg, t):
    """Before `task finish` merges without the queue: refuse what the queue would hold (`t` is prepared, its branch is at the commit).
    -> the commit that was looked at, the one to merge: a later one of the branch is not it. None: approvals are off, the branch."""
    d = t.data
    if not on(cfg, d.get("repo")):
        return None
    from .orch_base import OperationFailed
    head = mp.rev(d["repo"], d["branch"])
    try:
        files = risk_files(cfg, d["repo"], d["base_branch"], head)
    except Exception as ex:  # noqa: BLE001 - not known is never a yes
        raise OperationFailed(f"not merged: whether {t.id} touches a risk path cannot be told ({_line(ex)}). {d['base_branch']} is unchanged, the task stays finishable")
    gone, why = _missing([(what_of(t.id), head)]) if files else ((), "")
    if gone:
        raise OperationFailed(f"not merged: {t.id} touches risk paths ({', '.join(files[:3])}) and nobody approved {head[:12]}" + (f" ({why})" if why else "")
                              + f". {d['base_branch']} is unchanged, the task stays finishable: `ccbridge merge enqueue {t.id}`, and it waits for the approval there")
    return head


# --- the window --------------------------------------------------------------------------------------------------------
def _review(cfg, t, all_t):
    from . import merge_rule
    mine = review_need.reviews_of(t.id, all_t)
    last = merge_rule.last_review(t, mine)
    said = review_need.warning(cfg, t, mine)
    if last is None:
        text = "no finished review" + (" (one is running)" if mine else "")
    else:
        found = (t.data.get("reviews") or {}).get(last.id)
        found = found.get("findings") if isinstance(found, dict) else None
        text = f"reviewed ({last.id})" + (f", {len(found)} finding(s): " + ", ".join(f"{k} {v}" for k, v in list(found.items())[:12]) if isinstance(found, dict) and found
                                          else ", no findings recorded")
        text += f"; {left}" if (left := review_need.left_severe(t, last.id)) else ""
    return text + (f"; {said['line']}" if said and said.get("kind") != "none" else "")


def _merge_item(cfg, name, e, all_t):
    a, t = e["approval"], tasks.resolve(e["task"])
    d, repo = t.data, clones.first(t.data["repo"])
    if not on(cfg, repo):
        return None
    fresh, base = _still(repo, d, e), d["base_branch"]
    at = repo
    if corehome.is_core():
        from . import mergeq_bare
        at, base = mergeq_bare.copy_of(repo)
    try:
        review = _review(cfg, t, all_t)
    except Exception as ex:  # noqa: BLE001 - said, not hidden
        review = f"the review cannot be read ({type(ex).__name__})"
    return {"kind": "merge", "what": a["what"], "version": a["version"], "task": t.id, "title": d.get("title") or "", "whose": orch_ident.person_of(d.get("owner") or ""),
            "repo": mergeq.name_of(repo), "files": a.get("files") or [], "more": a.get("more") or 0, "since": a.get("since"), "review": review,
            "why": "" if fresh else "it changed after this was prepared: the queue prepares it again", "at": [str(at), f"{base}...{a['version']}"]}


def _host_item(name):
    """The row of one host's repository; one that cannot be read says so and hides no other. StoreError: it cannot be told."""
    from . import store
    no = {"kind": "host", "what": f"host:{name}", "version": "", "repo": name, "files": [], "more": 0, "review": "", "since": None, "task": "", "whose": "", "title": "", "at": None}
    if corehome.is_core():
        from . import mergeq_bare, store_repos, store_tasks
        found = {rid: r for rid, r in mergeq_bare.table().items() if name in _names_of(rid, r)}
        if store_repos.closed_to(sorted(found), store_tasks._now.who or orch_ident.FIRST):         # somebody else's private one: not even its name
            return None
        hits = [config.home() / "repos" / r["dir"] for r in found.values()]
    else:
        hits = repoid.named(name)
    if len(hits) != 1:
        return {**no, "why": f"{len(hits)} repositories have this name (config approvals_host)"}
    try:
        return _host_of(name, str(hits[0]))
    except store.StoreError:
        raise
    except Exception as ex:  # noqa: BLE001 - said, not hidden
        return {**no, "why": f"its repository cannot be read ({type(ex).__name__}): has it a commit?"}


def _host_of(name, repo):
    from . import store_approvals
    what = f"host:{name}"
    head = mp.rev(repo, "HEAD^{commit}")
    rows = store_approvals.of(what)
    if any(r["version"] == head for r in rows):
        return None
    last = next((r["version"] for r in rows if worktree.git(["cat-file", "-e", r["version"] + "^{commit}"], repo, check=False).returncode == 0), None)
    files = _names(repo, last or EMPTY[len(head)], head)
    subject = mp._git(["log", "-1", "--format=%s", head], repo).decode("utf-8", "replace").strip()
    return {"kind": "host", "what": what, "version": head, "task": "", "title": subject, "whose": orch_ident.FIRST, "repo": name, "files": files[:FILES], "more": max(0, len(files) - FILES),
            "since": None, "review": f"the change since the approved {last[:12]}" if last else "nothing of this host was approved before: the change is all its files",
            "why": "", "at": [repo, last or EMPTY[len(head)], head]}


def hosts_new():
    """[(id of this wait, repository)] of the hosts whose commit waits: what `plan_notice` tells the administrator once each. A store that is away: none yet."""
    names = config.load().get("approvals_host") or ()
    if not names or orch_ident.person() != orch_ident.FIRST:
        return []
    at = {}
    for n in names:
        with contextlib.suppress(Exception):    # one that cannot be read says so in the window; the other notices go on
            hit, = repoid.named(n)
            at[f"host:{n}", mp.rev(str(hit), "HEAD^{commit}")] = n
    gone, why = _missing(at)
    return [] if why else [(f"approval:{w}:{v}", at[w, v]) for w, v in sorted(gone)]


def merges_new():
    """[(id of this wait, repository, task)] of the merges that wait in the core's queues, for the administrator's own program: the core has no screen."""
    if not corehome.is_person() or orch_ident.person() != orch_ident.FIRST:
        return []
    at = {(e["approval"]["what"], e["approval"]["version"]): (mergeq.name_of(e.get("repo") or ""), e["task"])
          for _, st in mergeq.states() for e in st["queue"] if isinstance(e.get("approval"), dict)}
    gone, why = _missing(at) if at else ((), "")
    return [] if why else [(f"approval:{w}:{v}", *at[w, v]) for w, v in sorted(gone)]


def used(cfg):
    """Is anything here switched on? Without it no page asks for anything more."""
    return any(v is True for v in (cfg.get("approvals") or {}).values()) or bool(cfg.get("approvals_host"))


def pending(states=None):
    """What waits: rows for the window, merges in the queues' order, then hosts. `why`: it cannot be approved as it is. StoreError: it cannot be told."""
    cfg = config.load()
    if not used(cfg):
        return []
    from . import store_approvals
    out, all_t = [], None
    held = [(n, e) for n, st in (mergeq.states() if states is None else states) for e in st["queue"] if isinstance(e.get("approval"), dict)]
    done = store_approvals.approved([(e["approval"]["what"], e["approval"]["version"]) for _, e in held]) if held else ()
    for n, e in held:
        if (e["approval"]["what"], e["approval"]["version"]) in done:
            continue
        all_t = tasks.all_tasks() if all_t is None else all_t
        try:
            out.append(_merge_item(cfg, n, e, all_t))
        except Exception as ex:  # noqa: BLE001 - one broken task hides no other
            print(f"approvals: {e.get('task')}: {type(ex).__name__}: {ex}", flush=True)
    out += [_host_item(n) for n in cfg.get("approvals_host") or ()]
    return [x for x in out if x]


def item(what, version, rows=None):
    """The row that a click names, when exactly that waits and can be approved now, else None."""
    return next((x for x in (pending() if rows is None else rows) if x["what"] == what and x["version"] == version and version and not x["why"]), None)


def patch(x, limit=PATCH_MAX):
    """-> (the change of the row `x` as text, was it cut at `limit`; None: all of it)."""
    repo, *span = x["at"]
    text = _diff(repo, "--no-color", "--no-textconv", *span)
    return text[:limit], limit is not None and len(text) > limit
