# -*- coding: utf-8 -*-
"""Short names for plans and tasks, the single source every view calls (Ve, 11 Dec 2026): plans `P3` per repo, tasks
`P3 · T2` per plan, reviews `T2 review`, Eureka `--req` tasks `REQ-38 · T1`, no-plan tasks `T12 (no plan)` (ref
`P0.T12`); plan steps `S4`, a task's checklist problems `C2` (beacon's ledger keeps `P<n>`).

Pure reads of the store `names_store` writes (`~/.ccbridge/names.json`): the index is built once and reused while
the store's stamp and the rename record's (mtime, size) stay the same, so a board poll opens no file. Plan states and owners
(`plans_order`, `owner_label`) come from the plans' task.json, each re-read only when its (mtime, size) changed.
Something not numbered yet shows its full id. Standard library only."""
import contextlib
import os
import re
import threading
import time
from pathlib import Path

from . import config, names_store, repoid, termalias

TITLE_MAX = 60
_lock = threading.Lock()
_cache = {"key": None, "ix": None}
_dossiers = {}          # plan id -> ((mtime_ns, size), task.json data)


class RefError(NameError, LookupError):
    """An unknown or ambiguous name; the message lists the candidates (the CLI exits 2)."""


# --- the index ------------------------------------------------------------------------------------------------
def _stat(p):
    try:
        st = os.stat(p)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def _build(doc):
    from . import tasks
    items, repos, files = doc["items"], names_store.Repos(), not tasks.on()
    info, keys, rnames = {}, {}, {}
    kids, plans_of = {}, {}         # plan id -> the tasks and reviews that may be its own (`work_of` decides)

    def repo_of(e):
        """(display name, identity: the root path now); refs are keyed by the identity, never the name alone."""
        n = repoid.name(rk) if (rk := repos.key(e.get("path"), e.get("created"))) else ""
        rnames.setdefault(n.lower(), set()).add(rk)
        return n, rk

    def add(key, tid):
        keys.setdefault(key.lower(), set()).add(tid)

    for tid, e in items.items():
        if e.get("kind") == "plan" and isinstance(e.get("n"), int):
            r, rk = repo_of(e)
            info[tid] = {"kind": "plan", "repo": r, "rk": rk, "plan": f"P{e['n']}", "task": None, "review": None,
                         "req": None, "title": e.get("title") or "", "head": f"P{e['n']}"}
            add(f"{rk}:P{e['n']}", tid)
    for tid, e in items.items():
        if e.get("kind") != "task" or not e.get("nums"):
            continue
        for i, num in enumerate(e["nums"]):
            if not isinstance(num.get("n"), int):
                continue
            t = f"T{num['n']}"
            if "plan" in num:
                p = info.get(num["plan"])
                if not p:
                    continue        # its plan is not numbered yet
                row = {"repo": p["repo"], "rk": p["rk"], "plan": p["plan"], "req": None, "head": p["plan"]}
            else:
                r, rk = repo_of(e)
                row = ({"repo": r, "rk": rk, "plan": None, "req": num["req"], "head": num["req"]} if "req" in num
                       else {"repo": r, "rk": rk, "plan": "P0", "req": None, "head": "P0"})
            add((f"{row['rk']}:" if not row["req"] else "") + f"{row['head']}.{t}", tid)
            if i == len(e["nums"]) - 1:
                info[tid] = dict(row, kind="task", task=t, review=None, title=e.get("title") or "")
        ps = {num["plan"] for num in e["nums"] if "plan" in num}      # every plan it was ever numbered in
        if files and any("req" in num for num in e["nums"]):          # numbered under its REQ: ask the dossier (store: `works_of` does)
            p = _file(tid, config.tasks_dir()).get("plan")
            if isinstance(p, str):
                ps.add(p)
        plans_of[tid] = ps
        for p in ps:
            kids.setdefault(p, []).append(tid)
    for tid, e in items.items():
        im = info.get(e.get("of")) if e.get("kind") == "review" else None
        if im and im["kind"] == "task" and isinstance(e.get("r"), int):
            info[tid] = dict(im, kind="review", review=e["r"], title="")
            add((f"{im['rk']}:" if not im["req"] else "") + f"{im['head']}.{im['task']}.R{e['r']}", tid)
            for p in plans_of.get(e["of"], ()):
                kids[p].append(tid)
    return {"info": info, "keys": keys, "names": rnames, "kids": kids, "unread": not items and names_store.unread()}


def index():
    """The index, rebuilt only when the store, the rename files or the list of repositories changed (stats only, no open)."""
    term = config.home() / "term"       # what `termalias.renames()` reads: the record, the status, the log
    key = (names_store.stamp(), _stat(termalias.record_path()), _stat(term / "rename_status.json"),
           _stat(term / "rename.log"), repoid.table(), names_store.reader())
    with _lock:
        if _cache["key"] != key or _cache["ix"] is None:
            _cache["ix"], _cache["key"] = _build(names_store.read()), key
        return _cache["ix"]


# --- numbers, refs, labels ------------------------------------------------------------------------------------
def number_of(task_id):
    i = index()["info"].get(task_id)
    if not i:
        return None
    return {"repo": i["repo"], "plan": i["plan"], "task": i["task"], "review": i["review"], "req": i["req"]}


def ref(task_id):
    i = index()["info"].get(task_id)
    if not i:
        return task_id
    if i["kind"] == "plan":
        return i["plan"]
    return f"{i['head']}.{i['task']}" + (f".R{i['review']}" if i["kind"] == "review" else "")


def cut(title, n=TITLE_MAX):
    title = " ".join(str(title or "").split())
    return title if len(title) <= n else title[:n - 1].rstrip() + "…"


def _short(i):
    if i["kind"] == "plan":
        return i["plan"]
    s = f"{i['task']} (no plan)" if i["plan"] == "P0" else f"{i['head']} · {i['task']}"
    if i["kind"] == "review":
        s += " review" + (f" {i['review']}" if i["review"] > 1 else "")
    return s


def label(task_id, *, title=True, repo=False):
    i = index()["info"].get(task_id)
    if not i:
        return task_id + (f": {cut(_title_of(task_id))}" if title and _title_of(task_id) else "")
    s = _short(i)
    if title and i["kind"] != "review" and i["title"]:
        s += f": {cut(i['title'])}"
    return f"{i['repo']} {s}" if repo and i["repo"] else s


def _title_of(tid):
    """An unnumbered dossier's title (its task.json, cached by stat)."""
    return (_dossier(tid) or {}).get("title") or ""


# --- plan steps S<n>, checklist problems C<n> --------------------------------------------------------------------
NODE = re.compile(r"^[PSC]([0-9]+)((?:\.[A-Za-z]?[0-9]+)*)$")


def _to_short(node, letter):
    m = NODE.match(node or "")
    if not m or not node.startswith("P"):
        return node
    segs = [s[1:] if s[:1] == "S" else s for s in m.group(2).split(".")[1:]]
    return letter + m.group(1) + "".join("." + s for s in segs)


def _to_ledger(node, letter):
    m = NODE.match(node or "")
    if not m or node[:1] not in ("P", letter):
        return node
    if node.startswith("P"):
        return node
    segs = ["S" + s if s.isdigit() else s for s in m.group(2).split(".")[1:]]
    return "P" + m.group(1) + "".join("." + s for s in segs)


def step_label(node):
    return _to_short(node, "S")


def check_label(node):
    return _to_short(node, "C")


def step_id(text):
    return _to_ledger((text or "").strip().upper(), "S")


def check_id(text):
    return _to_ledger((text or "").strip().upper(), "C")


# --- resolve ------------------------------------------------------------------------------------------------------
REF = re.compile(r"^(?:(?P<repo>[^\s:]+?)(?::\s*|\s+))?(?P<head>p\d+|req-\d+)"
                 r"(?:\.t(?P<t>\d+)(?:\.r(?P<r>\d+)|(?P<rv>\s+review(?:\s+(?P<rn>\d+))?))?)?$", re.IGNORECASE)


def _norm(text):
    s = " ".join(str(text or "").replace("·", " · ").split())
    s = re.sub(r"\s*[.·]\s*", ".", s)
    return re.sub(r"(?i)\b(p\d+|req-\d+)\s+(t\d+)", r"\1.\2", s)


def parse(text):
    """-> (repo or None, key without repo, e.g. "P3.T2.R1") for a short ref, else None."""
    m = REF.match(_norm(text))
    if not m:
        return None
    head, key = m.group("head").upper(), m.group("head").upper()
    if m.group("t"):
        key += f".T{int(m.group('t'))}"
        r = m.group("r") or m.group("rn") or ("1" if m.group("rv") else None)
        if r:
            key += f".R{int(r)}"
    elif head.startswith("REQ"):
        return None             # a REQ itself is no task
    return m.group("repo"), key


def is_short(text):
    return isinstance(text, str) and parse(text) is not None


def _repo_here():
    try:
        root = names_store.repo_root(os.getcwd())
    except OSError:
        return None
    if not root or not os.path.exists(os.path.join(root, ".git")):
        return None
    return names_store.Repos().key(root, time.time())


def _repo_of_caller():
    from . import orch_ident
    try:
        me, repo, _src = orch_ident.whoami()
    except Exception:  # noqa: BLE001 - no identity: refuse below
        return None
    if repo:
        return names_store.Repos().key(names_store.repo_root(repo), time.time())
    if orch_ident.is_app(me):
        from . import orch_comm
        r = (orch_comm.statuses().get(me) or {}).get("repo")
        return names_store.Repos().key(names_store.repo_root(r), time.time()) if isinstance(r, str) and r else None
    m = re.match(r"^(.+)/(p[1-6]|eureka)$", orch_ident.bare(me))
    return m.group(1) if m else None


def _rks(where):
    """Repo identities (root paths) meant by `where`: a path (or a path inside a repo) -> its repo; a name -> every
    numbered repo of that name (two folders may share one)."""
    where = str(where)
    if os.sep in where or where.startswith("~"):
        p = os.path.abspath(os.path.expanduser(where))
        return [names_store.Repos().key(names_store.repo_root(p), time.time())]
    return sorted(index()["names"].get(where.lower(), ())) or [where]


def _where(i):
    """'name' or, when another numbered repo has the same name, 'name (path)'."""
    shared = len(index()["names"].get(str(i.get("repo") or "").lower(), ())) > 1
    return f"{i['repo']} ({i['rk']})" if shared else i["repo"]


def _cands(keys, key, rks=None):
    """'repo:KEY (label)' for every repo holding `key` (only `rks` when given)."""
    out, info = [], index()["info"]
    for k, ids in sorted(keys.items()):
        if ":" in k and k.rsplit(":", 1)[1] == key.lower() and (rks is None or k.rsplit(":", 1)[0] in rks):
            out += [f"{_where(info.get(t) or {'repo': k.rsplit(':', 1)[0]})}:{key} ({label(t)})" for t in sorted(ids)]
    return out


def _known(tid):
    from . import tasks
    if tasks.on():
        from . import store_tasks
        return store_tasks.exists(tid)
    return (config.tasks_dir() / tid).is_dir()


def resolve(text, *, repo=None):
    """A task / plan id from a full id or a short ref (see the module doc); RefError lists candidates."""
    text = (text or "").strip()
    if not text:
        raise RefError("no task or plan given")
    if "/" not in text and not text.startswith(".") and _known(text):
        return text
    p = parse(text)
    if p is None:
        from . import tasks
        try:
            return tasks.resolve(text).id
        except LookupError as e:
            raise RefError(str(e)) from None
    given, key = p
    keys = index()["keys"]
    if key.startswith("REQ-"):
        ids = sorted(keys.get(key.lower(), ()))
    else:
        where = given or repo or _repo_here() or _repo_of_caller()
        if not where:
            one = {t for k, v in keys.items() if ":" in k and k.rsplit(":", 1)[1] == key.lower() for t in v}
            if len(one) == 1:           # outside any repo: a ref held by exactly one repo is that one
                return next(iter(one))
            c = _cands(keys, key)
            raise RefError(f"{text}: say which repo, e.g. ccbridge:{key}" + (f"; candidates: {', '.join(c)}" if c else ""))
        rks = {r.lower() for r in _rks(where)}
        ids = sorted({t for r in rks for t in keys.get(f"{r}:{key}".lower(), ())})
        if not ids:
            c = _cands(keys, key)
            shown = os.path.basename(where) if os.sep in str(where) else where
            raise RefError(f"no {key} in repo {shown}" + (f"; candidates: {', '.join(c)}" if c else ""))
        if len(ids) > 1:
            raise RefError(f"{text} is ambiguous: " + ", ".join(_cands(keys, key, rks)))
    if not ids:
        raise RefError(f"no task is named {key}")
    if len(ids) > 1:
        raise RefError(f"{text} is ambiguous: " + ", ".join(f"{t} ({label(t)})" for t in ids))
    return ids[0]


# --- plans: order and owners ---------------------------------------------------------------------------------------
def _dossier(tid):
    from . import tasks
    return tasks.Task(tid).data if tasks.on() else _file(tid, config.tasks_dir())


def _file(tid, root):
    """task.json of `tid`, re-read only when its (mtime, size) changed. Store off only: who reads many asks `tasks.on` once."""
    p = f"{root}/{tid}/task.json"       # a string: a Path per file costs the poll
    st = _stat(p)
    hit = _dossiers.get(tid)
    if hit and hit[0] == st:
        return hit[1]
    from . import jobs
    d = jobs.read_json(Path(p), {}) if st else {}
    d = d if isinstance(d, dict) else {}
    _dossiers[tid] = (st, d)
    return d


def _plans(repo=None, rk=None):
    info = index()["info"]
    return [(tid, i) for tid, i in info.items() if i["kind"] == "plan" and (repo is None or i["repo"] == repo)
            and (rk is None or i["rk"] == rk)]


def _with_dossier(plans):
    """[(id, info, task.json)] of `plans`; store on: only of those on this person's lists, asked for together."""
    from . import tasks
    if not tasks.on():
        root = str(config.tasks_dir())
        return [(tid, i, _file(tid, root)) for tid, i in plans]
    from . import store_names
    have = store_names.states([tid for tid, _i in plans])
    return [(tid, i, have[tid]) for tid, i in plans if tid in have]


def _pn(i):
    return int(i["plan"][1:])


def plans_order(repo):
    """Plan ids of `repo` (a name or a path): running first, then finished / abandoned; newest P first in each."""
    if repo and os.sep in str(repo):
        ps = _plans(rk=_rks(repo)[0])
    else:
        ps = _plans(repo)
    return [tid for tid, _i, _d in sorted(_with_dossier(ps), key=lambda x: (x[2].get("status") in names_store.FINAL, -_pn(x[1])))]


PANE = re.compile(r"^(?P<repo>.+)/p(?P<n>[1-6])$")


def owner_label(identity, *, repo=False, me=None):
    """An orchestrator's display name (Terminal pane, log, messages) for person `me`; see the contract in docs/ARCHITECTURE.md."""
    from . import orch_ident
    return orch_ident.shown(identity, _owner_label(str(identity or ""), orch_ident.bare(identity), repo), me)


def _owner_label(full, ident, repo):        # `full`: with its person, as in the plans; `ident`: without
    pane, app = PANE.match(ident), ident[4:] if ident.startswith("app:") else None
    if not pane and not app:
        return f"{ident[:-7]} · Eureka" if ident.endswith("/eureka") and len(ident) > 7 else ident
    owned = [x for x in _with_dossier(_plans()) if x[2].get("owner") == full]
    live = sorted((x for x in owned if x[2].get("status") not in names_store.FINAL), key=lambda x: _pn(x[1]))
    pre = lambda i: f"{i['repo']} " if repo and i["repo"] else ""   # noqa: E731
    if live:
        return _joined(live, repo) if len(live) > 1 else pre(live[0][1]) + label(live[0][0])
    if owned:
        last = max(owned, key=lambda x: (str(x[2].get("finished") or x[2].get("updated") or ""), _pn(x[1])))
        return "✓ " + pre(last[1]) + label(last[0])
    return f"{pane.group('repo')} · pane {pane.group('n')}" if pane else f"app {app}"


def open_plans(identity):
    """Short names ("P3") of the open plans `identity` owns, by number, as `owner_label` joins them (Eureka names)."""
    return [i["plan"] for _tid, i in owned_live(identity)]


def owned_live(identity):
    """[(plan id, index row)] of the open plans `identity` owns, by number."""
    ident = str(identity or "")
    live = [(tid, i) for tid, i, d in _with_dossier(_plans())
            if d.get("owner") == ident and d.get("status") not in names_store.FINAL]
    return sorted(live, key=lambda x: _pn(x[1]))


def looking():
    """Around the many names of one poll. Store on: the index's stamp and the plans are asked once, not per name."""
    from . import tasks
    if not tasks.on():
        return contextlib.nullcontext()
    from . import store_names
    return store_names.looking()


def works_of(plans):
    """{plan id: `work_of`}. Store on: one question for all of them, of each task what a pane's name asks (`store_names.WORK`)."""
    from . import tasks
    if not tasks.on():
        ix, root = index(), str(config.tasks_dir())
        return {p: _work(p, ix, root) for p in plans}
    from . import store_names
    return store_names.works(plans)


def work_of(plan_id):
    """[(id, task.json)] of a plan's tasks and their reviews, each dossier re-read only when it changed. The plan is
    the dossier's `plan` (a release takes it away, no number changes); a review has its task's (`orch_owner`)."""
    return works_of([plan_id])[plan_id]


def _work(plan_id, ix, root):
    out = []
    for tid in ix["kids"].get(plan_id, ()):
        d = _file(tid, root)
        of = d.get("review_of")
        if ((isinstance(of, str) and _file(of, root)) or d).get("plan") == plan_id:
            out.append((tid, d))
    return out


def _joined(live, repo):
    """"P3 + P4"; with `repo`, each repo named once before its first plan ("ccbridge P3 + P4")."""
    out, seen = [], None
    for _t, i, _d in live:
        out.append((f"{i['repo']} " if repo and i["repo"] and i["repo"] != seen else "") + i["plan"])
        seen = i["repo"]
    return " + ".join(out)
