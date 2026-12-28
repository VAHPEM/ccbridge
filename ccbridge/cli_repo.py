# -*- coding: utf-8 -*-
"""CLI: `repo new|add|list|rename|delete` — Terminal tab repos (`termrepos`, Contract C).

`repo new [--parent DIR]` creates the first free `DIR/new-repository[-N]` (default DIR: ~), git init + one empty
commit authored as Ve, registered for the Terminal tab; prints its name and path. `repo add PATH ...` puts existing
git repositories (each given by its top folder only) on the Terminal tab: every path is resolved and checked before
any is registered, and nothing is written inside a repository. `repo list` prints the registered
repos whose folder exists (`--json`: as JSON). `repo rename <path-or-name> <new-name>` renames a registered / known
repo once Ve agreed the product's kebab-case name: refused while an open task or a live job uses it; from one of the
repo's own panes the stop + move + migrate run detached after this command returns (its panes stop once and resume
the same conversations in the new path; the outcome is the repo's rename status, shown by `repo list` and the
Terminal tab, and a line in ~/.ccbridge/term/rename.log). `repo delete <path-or-name> --confirm <name>` moves the
folder to the macOS Trash (`termdelete`: refusals, panes stopped, registry and pane state cleaned; refused from one of
the repo's own panes), and moves the repo's task history too. `repo forget <path> [--confirm NAME]` moves the task
history of a repo whose folder is gone (`termforget`; no --confirm: prints what would move). `repo restore <manifest>` takes either
back (`termback`: every path of the manifest is checked, nothing is written over). `repo private <path-or-name>` and
`repo share` set in the store whose a repository is (`store_people`; refused while config store is off). `repo clones [REPO]` prints the
folders of each repository on this machine with its id, `repo join <clone> <repo>` makes a folder a clone of a repository, `repo leave <clone>`
takes it out again (`repoid`; both are refused for a clone whose repository's first clone was once deleted or moved by hand,
and for the first clone while others are on the list). `add`, `new`, `rename`, `delete`,
`forget`, `restore`, `join` and `leave` write, so they are guarded like every orchestrator command that
writes (`refuse_inside_worker`)."""
import json
import os
import shlex

from . import corehome, mergeq, mergeq_hand, orchestrator, orch_ident, proctree, repoid, store_people, termback, termdelete, termforget, termguard, termrepos
from .cli_base import UsageError


FIXED = ("Refused when the first clone of the repository it is in now was once deleted or moved by hand: whose the work is could not be told. A "
         "`git clone --origin source` of the folder at a new path works instead. Refused too for the first clone while others are on its repository's list.")


def cmd_repo(args):
    try:
        if args.op == "list":
            rows = termrepos.extra_repos()
            if args.json:
                print(json.dumps(rows, indent=1, ensure_ascii=False))
            else:
                for r in rows:
                    st = r.get("rename") or {}
                    tail = f"\t{st.get('state')}" + (f": {st['reason']}" if st.get("reason") else "") if st else ""
                    print(f"{r['name']}\t{r['path']}{tail}")
                if not rows:
                    print("no Terminal repos registered (ccbridge repo add or ccbridge repo new)")
            return 0
        if args.op == "clones":
            return _clones(args.repo, args.json)
        orchestrator.refuse_inside_worker()
        if args.op == "add":
            return _add(args.paths)
        if args.op == "new":
            r = termrepos.create(args.parent)
            print(f"created {r['name']}: {r['path']}")
            return 0
        if args.op == "join":
            return _join(args.clone, args.repo)
        if args.op == "leave":
            return _leave(args.clone)
        if args.op in ("share", "private"):
            return _share(args.repo, args.op == "private")
        if args.op == "delete":
            r = termdelete.delete(args.repo, confirm_name=args.confirm, from_cli=True)
            print(f"deleted {r['name']}: {r['path']} moved to the Trash ({r['trashed_to']})" if r["trashed_to"] else
                  f"deleted {r['name']}: {r['path']} went before, in a run that died")
            if r.get("history_trashed_to"):
                print(f"  its task history moved to {r['history_trashed_to']}\n  back again: ccbridge repo restore "
                      + shlex.quote(os.path.join(r["history_trashed_to"], "manifest.json")))
            if r.get("history_error"):
                print(f"  history NOT moved: {r['history_error']}")
            return 0
        if args.op == "forget":
            if args.confirm is None:
                p = termforget.preview(args.path)
                h = p["history"]
                print(f"{p['name']}: {p['path']} ({p['unlisted'] or 'folder exists'}): {h['tasks']} dossier(s), "
                      f"{h['open']} open")
                print(f"refused: {p['refusal']}" if p["refusal"] else
                      f"would move to {'the Trash: ' if proctree._linux() else '~/.Trash/'}ccbridge history {p['name']} ...; repeat with --confirm {p['name']}")
                return 0
            r = termforget.forget(args.path, confirm_name=args.confirm)
            print(f"forgot {r['name']}: {r['moved']} item(s) moved to {r['trashed_to']}\n  back again: ccbridge repo restore "
                  + shlex.quote(os.path.join(r["trashed_to"], "manifest.json")))
            return 0
        if args.op == "restore":
            r = termback.restore(args.manifest)
            print(f"restored {r['name']}: {r['moved']} folder(s) are where they were" + (f", {r['shown']} dossier(s) are on the lists again" if r["shown"] else ""))
            for n in r["notes"]:
                print(f"  note: {n}")
            return 0
        r = termrepos.rename(args.repo, args.new_name)
    except ValueError as e:
        raise UsageError(str(e))
    if r.get("detached"):
        print(f"renaming {r['old_path']} -> {r['path']} after this command returns: this repo's panes stop now "
              "and resume the same conversation in the new path when started again. The outcome (renamed / failed "
              "with the reason) shows on the repo in the Terminal tab and in `ccbridge repo list` "
              "(log: ~/.ccbridge/term/rename.log)")
    else:
        print(f"renamed {r['old_path']} -> {r['path']}")
        for k in r.get("kept") or []:
            print(f"  note: {k}")
    return 0


def _add(paths):
    reals = []
    for p in paths:
        if not p:
            raise ValueError("not a directory: empty path")
        real = os.path.realpath(os.path.expanduser(p))
        if not os.path.isdir(real):
            raise ValueError(f"not a directory: {p}")
        dotgit = os.path.join(real, ".git")
        if os.path.isfile(dotgit):
            raise ValueError("not the top of a git repository (.git is a file: a linked worktree, a submodule "
                             f"or a separate git dir): {p}")
        if not os.path.isdir(dotgit):
            raise ValueError(f"not the top of a git repository (no .git directory): {p}")
        if not all(os.path.exists(os.path.join(dotgit, n)) for n in ("HEAD", "objects", "refs")):
            raise ValueError(f"not a git repository (incomplete .git directory): {p}")
        if not termguard.listable(real):
            raise ValueError(f"not listable on the Terminal tab: {p}")
        reals.append(real)
    termrepos.extra_repos()                                # finishes a delete that died: later it would drop the row of the same path
    for real in reals:
        print(f"{'added' if termrepos.register(real) else 'already listed'} {os.path.basename(real) or real}: {real}")
    return 0


def _clones(ref, as_json):
    t = repoid.table()
    if ref is not None:
        path = termrepos.resolve(ref)
        rid = repoid.key(path)
        if rid not in t.rows:
            if not os.path.isdir(path):
                raise ValueError(f"no repository ccbridge knows is {ref}")
            print(f"{rid}\t{path}\tnot recorded yet")
            return 0
        ids = [rid]
    else:
        ids = [k for k, r in t.rows.items() if not r.get("gone")]
    out = [{"id": k, "origin": t.rows[k].get("origin"), "clones": t.rows[k].get("clones") or []} for k in ids]
    if as_json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0
    for r in out:
        for c in r["clones"]:
            here = c.get("machine") in (None, t.here)
            tail = "" if here and os.path.isdir(c["path"]) else "\tfolder missing" if here else f"\ton {c['machine']}"
            print(f"{r['id']}\t{c['path']}{tail}")
    if not out:
        print("no repository recorded yet")
    return 0


def _checkout(ref):
    """The main checkout a person names as a clone."""
    real = termrepos.resolve(ref)
    if not os.path.isdir(os.path.join(real, ".git")):
        raise ValueError(f"not the top of a git repository's main checkout: {ref}")
    return real


def _idle(clone):
    """Refuse while something that goes by the repository's id runs for this folder: it would lose it halfway."""
    panes = [k for k, p in orch_ident.live_panes().items() if os.path.realpath(p) == clone]
    if panes:
        raise ValueError(f"close its panes first: {', '.join(sorted(panes))}. Nothing was changed")
    st = mergeq.read(mergeq.folder_of(clone))
    ids = [e.get("task") for e in list(st.get("queue") or []) + mergeq.in_batch(st)]
    from . import tasks
    ids = [i for i in ids if i and termguard.same(tasks.Task(tasks.config.tasks_dir() / i).data.get("repo") or "", clone)]
    if ids:
        raise ValueError(f"tasks of it are in the merge queue: {', '.join(ids)}. Nothing was changed")


def _join(ref, repo):
    clone, first = _checkout(ref), _checkout(repo)
    if repoid.key(clone) != repoid.key(first):
        repoid.may_go(clone, join=True)
        if len(repoid.clones(clone)) > 1:
            raise ValueError(f"{clone} is one of several clones already: `ccbridge repo leave` first")
        _idle(clone)
    new = repoid.join(clone, first)
    print(f"{clone} {'is now' if new else 'was already'} a clone of {repoid.main(first)} ({repoid.key(first)})")
    if new:
        print("  short names both have (P3, T2) are ambiguous now: use the full id for those")
    return 0


def _leave(ref):
    clone = _checkout(ref)
    repoid.may_go(clone)
    if not repoid.further(clone):
        raise ValueError(f"{clone} is the first or only clone of its repository: take another one out. Nothing was changed")
    _idle(clone)
    print(f"{clone} is a repository of its own now ({repoid.leave(clone)})")
    return 0


def _share(ref, private):
    w, me = store_people.writer("private repositories")
    path = termrepos.resolve(ref)
    if not termrepos.known(path) and not repoid.table().find(path)[1]:       # a further clone may have no task yet
        raise ValueError(f"no repo ccbridge knows is {ref}: nothing was changed")
    if corehome.is_person():
        rid = repoid.meet(path)                 # the core cannot look into this home for the folder's `origin`
        if private and mergeq_hand.has_copy(rid):
            raise ValueError(f"the core has a copy of {os.path.basename(path)} to merge in, and everybody here can read it: it cannot be private. Nothing was changed")
    with w.transaction() as tx:
        new = (store_people.private_repo if private else store_people.share_repo)(tx, path, me)
        whose = store_people.person(tx, me)["name"]
    now = f"private to {whose}: on nobody else's lists, and nobody else works in it" if private else "shared: everybody here sees it and works in it"
    print(f"{os.path.basename(path)} {'is' if new else 'was already'} {now}")
    return 0


def add_repo_parsers(rsub):
    """`repo add` (`cli_parser.build_parser` calls it)."""
    r = rsub.add_parser("add", help="put existing git repositories on the Terminal tab")
    r.add_argument("paths", nargs="+", metavar="PATH", help="existing git repository top folders")


def add_more_parsers(rsub, one):
    """`repo restore`, `repo share` and `repo private` (`cli_parser.build_parser` calls it)."""
    rsub.add_parser("restore", help="take a `repo forget` / `repo delete` back: the folders go where they were, the tasks are on the lists "
                    "again").add_argument("manifest", help="manifest.json in the Trash's folder `ccbridge history <name> <time>`")
    p = rsub.add_parser("clones", help="every repository's fixed id and its folders")
    p.add_argument("repo", nargs="?", help=one)
    p.add_argument("--json", action="store_true")
    p = rsub.add_parser("join", help="make a folder a clone of a repository: one id, one merge queue, one set of short names",
                       description="Make a folder a clone of a repository. " + FIXED)
    p.add_argument("clone", help="the folder of the clone")
    p.add_argument("repo", help=one)
    rsub.add_parser("leave", help="make a clone a repository of its own again", description="Make a clone a repository of its own again. " + FIXED).add_argument("clone", help="the folder of the clone")
    for op, text in (("share", "everybody's again"), ("private", "yours alone: on nobody else's lists")):
        rsub.add_parser(op, help=f"make a repo {text} (store on)").add_argument("repo", help=one)
