# -*- coding: utf-8 -*-
"""Whose tokens: `webusage`'s sums apart by person and, per person, by repository, for the run board (runs.json `usage.people`) and
`ccbridge usage`. Reads no transcript: it folds the sums `webusage.annotate` has just made (`webusage._sums`).

- A run is its task's person's (`orch_person.known`); the interactive conversations of this home are its person's; so is a job without a
  task (`ccbridge run`, a bare beacon job), counted whole at its end from its stored usage (`jobtokens`). No repository's total on
  the board has those jobs, so what the people used can be more than `total_7d`. A bare beacon job whose run a task or a plan has
  (`plan new --run`, `beacon --run`) is not one of them: its sessions are the run's. With config `store` on such a job is the person's
  who started it, as its row says (`store_jobs.bare`).
- Nobody can be named: `unknown`.
- One repository is one id (`repoid.key`), whatever clone it was used in.
- One person known here: `annotate` adds nothing. `known` looks only at what the build has read already, so it costs that home nothing."""
import contextlib
import os

from . import config, jobs, jobtokens, repoid, tasks, termalias, webparts, websums, webusage
from .orch_base import OperationFailed
from .webread import read_json

UNKNOWN = "unknown"
WINDOWS = (("total_7d", 7 * websums.DAY), ("total_24h", websums.DAY), ("total_1h", websums.HOUR))
OF = {"d7": "total_7d", "h24": "total_24h", "h1": "total_1h"}         # `websums.spans`' name of a window -> ours
_whose = {}             # task id -> (the task.json, its implementer's, its plan's; as read), its person): asked again when one changed
_folded = {}            # (root, person, repository id) -> ([websums.Run], their {window: sums}) of the last `annotate`
_tasked = set()         # the folders of jobs with a task: that never changes, so their meta.json is not read again


def home_person():
    """Whose home this is; `UNKNOWN` when that cannot be told."""
    from . import orch_ident
    try:
        return orch_ident.person()
    except Exception:  # noqa: BLE001 - a store that is away, a bad key: a page goes on, under nobody's name
        return UNKNOWN


def known(recs, home):
    """Is more than one person known here: by the owners of the tasks `recs` (`webparts.records`), or by who has acted."""
    from . import orch_ident, orch_owner
    seen = {home} - {UNKNOWN}
    for o in {o for r in recs if isinstance(o := r["d"].get("owner"), str)} - {"", orch_owner.LEGACY}:
        seen.add(orch_ident.person_of(o))
    if len(seen) > 1:
        return True
    try:
        return home != UNKNOWN and orch_ident.several(home)
    except Exception:  # noqa: BLE001 - as `home_person`
        return False


class _Whose:
    """The person of each task, kept between builds while the documents that decide it are the same."""

    def __init__(self, recs):
        self.docs, self.now = {r["id"]: r["d"] for r in recs}, {}

    def of(self, tid):
        from . import orch_person
        d = self.docs[tid]
        impl = self.docs.get(d.get("review_of")) if isinstance(d.get("review_of"), str) else None
        plan = (impl or d).get("plan")
        by = (d, impl, self.docs.get(plan) if isinstance(plan, str) else None)
        hit = self.now.get(tid) or _whose.get(tid)
        if hit is None or any(a is not b for a, b in zip(hit[0], by)):
            try:
                pid = orch_person.known(tasks.Task(config.tasks_dir() / tid)) or UNKNOWN
            except Exception:  # noqa: BLE001 - one dossier that cannot be read
                pid = UNKNOWN
            hit = (by, pid)
        self.now[tid] = hit
        return hit[1]

    def keep(self):
        global _whose
        _whose = self.now


class _Sums:
    """{person: {repository id: {window: sums}}}"""

    def __init__(self, windows, now):
        self.windows, self.now, self.by, self.ids, self.names = windows, now, {}, {}, {}

    def repo(self, path):
        """The id of the repository in `path` ("": none)."""
        if path not in self.ids:
            rid = self.ids[path] = repoid.key(path) if path else ""
            self.names.setdefault(rid, repoid.label(path) if path else "other")
        return self.ids[path]

    def row(self, pid, rid):
        return self.by.setdefault(pid, {}).setdefault(rid, {w: websums.empty() for w, _ in self.windows})

    def fold(self, parts):
        """{window: sums} of the sessions of `parts` ([websums.Run], as good for `now`)."""
        out = {w: websums.empty() for w, _ in self.windows}
        if self.windows is WINDOWS:
            got = ((OF[w], c, usd) for p in parts for adds in p.adds for w, c, usd in adds if w in OF)
        else:
            got = ((w, *x) for p in parts for s in p.series for w, age in self.windows if (x := s.window(self.now - age)))
        for w, c, usd in got:
            websums.add(out[w], c, usd)
        return out

    def rows(self):
        """[{"person", window: sums, "repos": [{"repo": id, "name", window: sums}]}], most of the first window first."""
        first, out = self.windows[0][0], []
        for pid, repos in self.by.items():
            row = {"person": pid, **{w: websums.empty() for w, _ in self.windows}, "repos": []}
            for rid, sums in repos.items():
                row["repos"].append({"repo": "" if rid.startswith("?") else rid, "name": self.names[rid], **sums})
                for w, t in sums.items():
                    websums.merge(row[w], t)
            row["repos"].sort(key=lambda r: (-r[first]["total"], r["name"], r["repo"]))
            out.append(row)
        return sorted(out, key=lambda r: (-r[first]["total"], r["person"]))


class _Runs:
    """`path in _Runs(root, recs)`: does a task or plan of `recs` have the run in `path`? Looks at `recs` only when first asked."""

    def __init__(self, root, recs):
        self.root, self.recs, self.ids = root, recs, None

    def __contains__(self, path):
        if self.ids is None:
            self.ids = {r["run"]["id"] for r in self.recs if r["run"]}              # as the board reads them: folders in `root`
            self.paths = {os.path.normpath(p) for r in self.recs if isinstance(p := r["d"].get("beacon_run"), str) and p}
            self.real = os.path.realpath(self.root)
        path = os.path.normpath(path)
        folder, name = os.path.split(path)
        return path in self.paths or (name in self.ids and os.path.realpath(folder) == self.real)


def _bare_jobs(home, now, oldest, runs):
    """(ids of other people's private repositories, [(person, cwd, end, usage, the repository's id in the job's row)]) of the ended jobs without a
    task since `oldest`; not those on a run of `runs` (`_Runs`), nor another person's on another machine whose row names no repository: its
    folder says nothing here."""
    out, (private, got) = [], jobs._store().bare(oldest) if tasks.on() else (set(), _bare_files(home, oldest))
    for pid, end, cwd, run, u, rid, here in got:
        u = jobtokens.clean(u)
        if u and u["total"] and oldest < end <= now and not (isinstance(run, str) and run and run in runs) and (here or rid or pid == home):
            out.append((pid or UNKNOWN, cwd if isinstance(cwd, str) else "", end, u, rid))
    return private, out


def _bare_files(home, oldest):
    """`store_jobs.bare` from the jobs' files: they name nobody, so whoever's home it is."""
    base = str(config.jobs_dir())
    try:
        names = os.listdir(base)
    except OSError:
        names = []
    for jid in names:
        if f"{base}/{jid}" in _tasked:
            continue
        m = read_json(f"{base}/{jid}/meta.json")
        if m is None or m.get("task"):
            _tasked.update([f"{base}/{jid}"] if m else ())
            continue
        end = webparts.ts_of(m.get("ended_ts"))
        if end is not None and end > oldest:
            r = read_json(f"{base}/{jid}/result.json")
            yield home, end, m.get("cwd"), m.get("beacon_run"), r.get("usage") if r else None, None, True


def people(root, recs, shown, others, home, now, windows=WINDOWS, into=None):
    """`_Sums.rows` right after `webusage.annotate(root, ...)`. `recs`: every task's record; `shown`: those whose runs it was given, with
    `repo` (real path); `others`: its `other_repos`. `into` (`people_tokens.Into`): gets the parts themselves too, whose each is said once, here."""
    global _folded
    sums, whose, folders, groups = _Sums(windows, now), _Whose(recs), {}, {}        # groups: (person, repository id) -> [websums.Run]
    for t in shown:
        folders.setdefault(t["run"]["project"], {})[t["repo"]] = True
        part = webusage._sums.get((root, t["run"]["id"]))
        if part and part.series:
            groups.setdefault((whose.of(t["id"]), sums.repo(t["repo"])), []).append(part)
    whose.keep()
    for o in others:
        folders.setdefault(o["project"], {})[o["repo"]] = True
    for project, paths in folders.items():
        part = webusage._sums.get((root, project, "panes"))
        if not (part and part.series):
            continue
        ids = {sums.repo(p) for p in paths}
        rid = next(iter(ids)) if len(ids) == 1 else f"?{project}"       # folders of one name, not told apart by `webusage` either
        sums.names.setdefault(rid, project)
        groups.setdefault((home, rid), []).append(part)
    kept = {}
    for (pid, rid), parts in groups.items():
        if into is not None:
            into.parts.append((pid, rid, sums.names[rid], [s for p in parts for s in p.series]))
        had = _folded.get((root, pid, rid)) if windows is WINDOWS else None
        if had is None or len(had[0]) != len(parts) or any(a is not b for a, b in zip(had[0], parts)):
            had = (parts, sums.fold(parts))
        kept[(root, pid, rid)] = had
        if had[1][windows[0][0]]["sessions"]:           # the first window is the longest
            sums.by.setdefault(pid, {})[rid] = {w: dict(t) for w, t in had[1].items()}
    if windows is WINDOWS:
        _folded = kept
    renames, tops = None, {"": ""}                      # folder -> its repository's: many jobs start in one
    private, bare = _bare_jobs(home, now, now - max(age for _, age in windows), _Runs(root, recs))
    for pid, cwd, end, u, had in bare:
        renames = termalias.renames() if renames is None else renames
        at = termalias.current(cwd, end, renames) if cwd else ""
        if at not in tops:
            tops[at] = repoid.table().inside(at)
        rid = sums.repo(tops[at])
        if rid in private:                              # by the folder as it is now
            if had not in repoid.table().rows:
                continue
            rid = sums.repo("")                         # its row knows better, and names none of these: it counts, without that name
        if into is not None:
            into.bare.append((pid, rid, sums.names[rid], end, u))
        for w, age in windows:
            if end > now - age:
                websums.add(sums.row(pid, rid)[w], [u[k] for k in websums.KEYS], u["usd"] or 0.0, u["sessions"])
    return sums.rows()


def annotate(usage, root, recs, shown, now, home=None):
    """`usage` (runs.json's) with `people` when more than one person is known here, else as it is; also when the store does not answer: the
    page goes on, and shows no sums that lack a part. `home`: whose home this is (the board: `boardpeople.own`; default: `home_person`),
    not who reads the page."""
    home = home_person() if home is None else home
    if known(recs, home):
        with contextlib.suppress(OperationFailed):
            usage["people"] = people(root, recs, shown, usage["other_repos"], home, now)
    return usage


def look(days, now):
    """`people` for the last `days` days (window `tokens`), read now: what `ccbridge usage` prints. Also for one person."""
    from .webruns import RUNS_MAX
    root, reals = os.path.normpath(config.expand(config.load()["beacon_runs"])), webparts.Reals()
    recs = webparts.records(root, reals)
    shown = [dict(t, repo=reals[t["run"]["repo"]]) for t in webparts.newest(recs, reals)[:RUNS_MAX]]
    runs = [{"id": t["run"]["id"], "project": t["run"]["project"], "repo": t["repo"], "status": None} for t in shown]
    usage = webusage.annotate(root, runs, [], now, reals)
    return people(root, recs, shown, usage["other_repos"], home_person(), now, (("tokens", days * websums.DAY),))
