# -*- coding: utf-8 -*-
"""The usage limit of each Claude account: whose limit a pane, a job or a start is at, what `account use` frees, and what "Needs you" says of it.

- **A pane's account** (`pane_on`): what its started.json says, only while that is also the choice of its repository (`termaccount._choice`: the
  folder's own name proves the repository). The pane can write that file: another label makes its failures and good turns count for nobody, so
  it delays that pane alone. A pane that is to change its account needs no proof: `termaccount` starts it on the new one.
- **A job at the limit** (`orch_board.usage_waits`) holds back starts on its own account only (`behind`): a start counts for the account its
  repository has now. One billed to the API holds what it always held. An account that cannot be told: every job at the limit holds, as before
  there were accounts. `per_task` is the same for what rules do (`next_step.held`).
- **The switch frees waiting jobs** (`free`, after Ve's `account use`): `standing` are the jobs at the limit of an account their repository no
  longer uses, by beacon's own record (`digest.usage_limit`), told after the job began. Each is looked at again under its lock right before its stop
  (`_stands`), then the task goes on with a fresh session on the new account. What is not certain counts as working. Nothing is stopped
  in a Pause or Stop all, or while the new account could not start (`termaccount.unready`). Nothing here changes an account.
- **A job that ended there** (`accountended`: beacon does not wait for a weekly limit) counts like one that waits, in all but `behind`: its task goes on by the
  same `free`, with nothing to stop.
- **"Needs you"** (`items`): one item per account at its limit that holds something, one per account that cannot start. Which panes stand and which
  account is broken is found by the terminal server's round (`tell`) and kept in `termlimit`'s file as `told`; the board only reads that file,
  the state of the accounts and the jobs' records: no process, no probe and no login file in a request.

With one account every function answers as there was none. Accounts are compared by their id, never by their name. Standard library only."""
import os
import shlex
import time

from . import accountended, accounts, billing, digest

TOLD_S = 600.0              # s that the round's word on panes and broken accounts is good for: its server may have gone
KNOWN_S = 3600.0            # s that a proof says something about an account on which nothing stands
END_S = 20.0                # s a stopped job has to write its end down
UNTIL_UNKNOWN = "reset time not known"
MOVED = "its task goes on"   # in the line of a job that `free` left behind and whose task has the next one
BY = "Ve's `ccbridge account use`"
WAITS, ENDED = "waits", "ended"    # the two shapes of a wait (`_stands`)
SAYS = {True: "at its limit", False: "has usage", None: "not known"}


def second():
    """Is there a second account? False when that cannot be told."""
    try:
        return accounts.several()
    except accounts.AccountError:
        return False


def ids(st=None):
    """{id: name} of the accounts there are."""
    st = st or accounts.state()
    return {accounts.MAIN: accounts.MAIN, **({a["id"]: n for n, a in st["accounts"].items()} if st else {})}


# --- whose limit -----------------------------------------------------------------------------------------------------------
def pane_on(rec):
    """The id of the account whose limit the pane with this started.json is at, None: nobody's."""
    from . import termaccount
    try:
        if not accounts.several():
            return accounts.MAIN
        name, other = termaccount._choice(rec)
        return None if name is None or other else accounts.ident(name)
    except accounts.AccountError:
        return None


def of_meta(meta):
    """What a job's meta says of its account, for a row of `usage_waits`; {} without a second account."""
    return {k: meta[k] for k in ("account", "account_id") if meta.get(k)}


def behind(waits, repo):
    """Those of `waits` (`orch_board.usage_waits`) at whose limit a start on `repo` would stand too."""
    try:
        if not waits or not accounts.several():
            return waits
        mine = accounts.ident(accounts.for_repo(repo))
    except accounts.AccountError:
        return waits
    return [w for w in waits if w.get("billing") == billing.API or accounts.owner(w) == mine]


def per_task(cfg, said):
    """`said`: why no rule acts now (`next_step.blocked`) -> f(task): the same for that task, a usage limit only when it is its account's."""
    from . import orch_board, pause, stopall
    if not said or not second() or stopall.stopped() or pause.line(cfg):
        return lambda t: said
    waits = orch_board.usage_waits(cfg)

    def why(t):
        mine = behind(waits, t.data.get("repo"))
        return digest.usage_text(mine[0]["usage"]) if mine else ""
    return why


def warning(views):
    """The board header's and doctor's warning while live jobs wait for a usage limit."""
    def part(rows, whose, new):
        last = max(rows, key=lambda v: v["usage"]["until"])
        return (f"{len(rows)} job(s) waiting for the usage limit{whose} (" + ", ".join(v["id"] for v in rows)
                + f"; resets {last['usage']['when']}): {new}")
    if not second():
        return "WARNING: " + part(views, "", "new jobs would hit the same limit, start none before then")
    known, groups = ids(), {}
    for v in views:
        groups.setdefault(None if v.get("billing") == billing.API else accounts.owner(v), []).append(v)
    return "WARNING: " + "; ".join(
        part(rows, " of the API" if acc is None else f" of the Claude account {known.get(acc, 'not known')}",
             "new jobs billed to it would hit the same limit" if acc is None else "new jobs of its repositories would hit the same limit, start none there before then")
        for acc, rows in groups.items())


# --- the switch frees the jobs that only wait --------------------------------------------------------------------------------
def _began(run):
    """When beacon wrote the event `digest.usage_limit` goes by."""
    path = os.path.join(run, "watch.jsonl")
    evs = [e for e in digest._jsonl_tail(path, 40) if isinstance(e, dict) and e.get("event") in ("session", "wait", "end")]
    ts = evs[-1].get("ts") if evs else None
    try:
        return float(ts) if type(ts) in (int, float) else os.stat(path).st_mtime
    except OSError:
        return 0.0


def _stands(t, job, meta, repo, name):
    """Does this job only wait, for the limit of an account that `repo` does not use when it uses `name`? WAITS: it stands there; ENDED: it ended there
    and its task waits (`accountended`); "": no, or not certain."""
    from . import jobs
    last, run = t.last_job, t.data.get("beacon_run")
    try:
        if last is None or last.id != job.id or meta.get("kind") != "beacon" or meta.get("billing") == billing.API or not run:
            return ""
        was = accounts.owner(meta)
        if was not in ids() or was == accounts.ident(name) or accounts.key(t.data.get("repo") or "") != accounts.key(repo):
            return ""
    except accounts.AccountError:
        return ""
    if accountended.last(t, meta):
        return ENDED
    began = meta.get("started_ts") or meta.get("created_ts")
    return WAITS if job.status(meta) == "running" and digest.usage_limit(run) is not None \
        and type(began) in (int, float) and _began(run) >= began else ""     # else it is the wait of a job before this one


def standing(repo, name=None):
    """[(task, job)]: this person's jobs of the repository `repo` that stand, or ended, at the limit of an account it no longer uses
    (`name`: once it uses that one). AccountError when its choice cannot be told."""
    from . import orch_person, tasks, termlimit, watch_round
    if not accounts.several():
        return []
    name, out, now = name or accounts.for_repo(repo), [], time.time()
    with watch_round.one():
        every = tasks.all_tasks()
        for t in every:
            if t.data.get("mode") != "plan" and t.status() in ("running", "needs_orchestrator") and (j := t.last_job) and _stands(t, j, j.meta, repo, name) \
                    and orch_person.mine(t):
                out.append((t, j))
        if any(is_over(j) for _t, j in out):                # a later job that worked to its end: the account works again, as after a pane's good turn
            doc = accountended.proven(termlimit.read(), accountended.read_tasks([t for t in every if orch_person.mine(t)], now), now)
            out = [(t, j) for t, j in out if not is_over(j) or accountended.last(t, j.meta, now, doc)]
    return out


def is_over(job):
    """Of a job of `standing`: did it end at the limit (else it stands there)?"""
    return job.meta.get("status") == "ended"


def kept(cfg, repo, name):
    """Why no waiting job of `repo` may be stopped, and none of its tasks may go on now, else ""."""
    from . import pause, stopall, termaccount
    if stopall.stopped():
        return stopall.line() or "Stop all is on"
    return pause.line(cfg) or termaccount.unready(name, repo, headless=True)


def offer(cfg, repo, name):
    """Before Ve confirms `account use NAME`: -> (the ids of the jobs it frees, what is said of them)."""
    rows = standing(repo, name)
    if not rows:
        return set(), ""
    why, said = kept(cfg, repo, name), ""
    over = {j.id for _t, j in rows if is_over(j)}
    for some, head, then in (
            ([r for r in rows if r[1].id not in over], "These jobs only wait at the usage limit of the account they have.",
             f"They are stopped and their tasks go on with {name}:"),
            ([r for r in rows if r[1].id in over], "The last jobs of these tasks ended at the usage limit of the account they had.",
             f"Nothing is stopped; the tasks go on with {name}:")):
        if some:
            said += f"\n{head} " + (f"They stay as they are now ({why}):" if why else then) + "".join(
                f"\n  job {j.id} ({t.id}: {t.data.get('title') or ''})" for t, j in some)
    return {j.id for _t, j in rows}, said


def free(repo, cfg, only=None):
    """After Ve chose the account of `repo`: stop each job of `standing` that has not ended and go on with its task on the new account. `only`: the ids Ve has seen; others are left
    alone. -> what was done, one line per job. The caller has checked who asks."""
    name, out = accounts.for_repo(repo), []
    for t, j in standing(repo):
        if only is not None and j.id not in only:
            out.append(f"job {j.id} ({t.id}) came to its limit meanwhile and was not on the list: it stays; the same command again frees it")
        elif why := kept(cfg, repo, name):              # asked for each: a pause may begin while another job stops
            out.append(f"job {j.id} ({t.id}) " + ("ended at the limit and its task does not go on" if is_over(j) else "was not stopped") + f": {why}. Afterwards the same command again frees it")
        else:
            out.append(_move(t, j, repo, name, cfg))
    return out


def _still(t, j, repo, name):
    """`_stands` once more under the job's lock, "" also when the choice is no longer `name`."""
    from . import watch_round
    got = []

    def look(meta):
        got.append(accounts.ident(accounts.for_repo(repo)) == accounts.ident(name) and _stands(t, j, meta, repo, name) or "")
        return False                                                # nothing is written
    with watch_round.fresh():
        try:
            j.change(look)
        except accounts.AccountError:
            return ""
    return got[0] if got else ""


class _Left(Exception):
    """Somebody else has moved the task since it was looked at."""


def _move(t, j, repo, name, cfg):
    with accountended.claimed(t, j) as mine:
        return _go_on(t, j, repo, name, cfg) if mine else f"job {j.id} ({t.id}): its task is being continued right now, it was left alone"


def _stop(t, j):
    """Stop a job that stands. -> what went wrong, else ""."""
    from . import jobs, watch_round
    try:
        jobs.stop(j)
        end = time.monotonic() + END_S
        with watch_round.fresh():
            while j.status() in jobs.ACTIVE and time.monotonic() < end:
                time.sleep(0.2)
            if j.status() in jobs.ACTIVE:
                return f"job {j.id} ({t.id}) did not end: look at it, then `ccbridge stop {j.id}` and `ccbridge task continue {t.id}`"
    except Exception as e:  # noqa: BLE001 - the store away, `ps` failed: the other jobs are still looked at
        return f"job {j.id} ({t.id}) could not be stopped ({_line(e)}): `ccbridge stop {j.id}`, then `ccbridge task continue {t.id}`"
    return ""


def _go_on(t, j, repo, name, cfg):
    from . import jobtokens, orch_trigger, orchestrator
    was, left = ids().get(accounts.owner(j.meta)), f"job {j.id} ({t.id}) no longer waits: it was left alone"
    shape = _still(t, j, repo, name)
    if not shape:
        return left
    if shape == WAITS and (why := _stop(t, j)):
        return why
    did = "ended at the limit" if shape == ENDED else "was stopped"

    def again():                                            # after all that `continue_task` asks, right before its start
        if shape == ENDED and _still(t, j, repo, name) != ENDED:
            raise _Left
    try:
        if shape == WAITS:
            jobtokens.mark_cut(j, by="account use")         # the stop is a fact, whatever becomes of the start
            t.log_decision("account", t.id, f"job {j.id} only waited at the usage limit of the Claude account {was}: stopped, so that the task can go on with {name}", BY)
        with orch_trigger.given("account-changed", job=j.id):
            job, lines = orchestrator.continue_task(t, cfg, window=False, apply=again)
    except _Left:
        return left
    except Exception as e:  # noqa: BLE001 - said on the task: it stays open
        return _failed(t, j, name, _line(e), did)
    lost = ""
    if shape == ENDED:                                      # only now is it so
        try:
            t.log_decision("account", t.id, f"job {j.id} ended at the usage limit of the Claude account {was}: the task "
                           + (f"goes on with {name}" if job else f"waits in the queue and starts later with {name}"), BY)
        except Exception as e:  # noqa: BLE001 - the store is away: it goes on all the same
            lost = f" (not written on the task: {_line(e)})"
    if job is None:                                         # no slot, a resource is taken, a pause began: `tick` starts it
        return f"job {j.id} ({t.id}) {did}; its task waits in the queue and starts later with {name}: " + "; ".join(map(str.strip, lines)) + lost
    return f"job {j.id} ({t.id}) {did}; {MOVED} with {name}: job {job.id}{lost}"


def _failed(t, j, name, why, did):
    from . import tasks
    said = f"job {j.id} {did}" + (f" for the Claude account {name}" if did == "was stopped" else f"; Ve chose the Claude account {name}") \
        + f", but the task did not go on: {why}. Next: `ccbridge task continue {t.id}`"
    try:
        last = t.last_job
        if t.status() == "running" and last.id != j.id:
            return f"job {j.id} ({t.id}) {did}; {MOVED} already: job {last.id}"
        if t.status() not in tasks.FINAL:
            t.update(error=said)
        t.log_decision("account", t.id, said, "")
    except Exception as e:  # noqa: BLE001 - the store is away: the person who asked reads it at least
        said += f" (not written on the task: {_line(e)})"
    return f"{t.id}: {said}"


def _line(e):
    return " ".join(str(e).split())[:300] or type(e).__name__


# --- "Needs you" -------------------------------------------------------------------------------------------------------------
def _mine(pane):
    """Is it a pane of this home's person? An Eureka pane may belong to another one."""
    from . import eureka_ids, orch_ident
    return not eureka_ids.is_owned(pane) or orch_ident.person_of(eureka_ids.owner_of_pid(pane)) == orch_ident.person()


def tell(stand, now):
    """The round's word for the board. `stand`: [(account id, started.json)] of the panes that wait for usage. -> {} when there is nothing to say."""
    from . import cli_account
    st = accounts.state()
    if not st:
        return {}
    panes, broken, lost = {}, {}, {}
    for acc, rec in stand if st["accounts"] else ():
        if _mine(rec["pane"]):
            row, at = panes.setdefault(acc, {}), os.path.realpath(rec["repo"])
            row[at] = row.get(at, 0) + 1
    for name, repos in cli_account._repos_of(st).items():
        if name not in accounts.names(st):                  # `accounts.for_repo` refuses each start there
            lost.update((r, name) for r in repos if os.path.isdir(r))
        elif st["accounts"] and (missing := cli_account.look(name, st, [])["missing"]):
            why = "it is not signed in" if missing[0].startswith("sign-in: ") else missing[0]
            broken[accounts.ident(name)] = {"why": why, "repos": repos}
    return {"at": now, "panes": panes, "broken": broken, "lost": lost} if panes or broken or lost else {}


def _told(doc, now):
    got = doc.get("told")
    if not isinstance(got, dict) or type(got.get("at")) not in (int, float) or not -60 < now - got["at"] < TOLD_S:
        return {}, {}, {}
    return tuple(got[k] if isinstance(got.get(k), dict) else {} for k in ("panes", "broken", "lost"))


def _jobs(facts, person, doc):
    """[(account id, repository, until or None, WAITS or ENDED)] of the person's jobs that wait at a limit of an account, or ended there."""
    from . import boardrows, orch_ident
    out = []
    for run in facts.doc["runs"]:
        d = facts.data.get(run["id"], {})
        if run["status"] not in ("running", "needs_orchestrator") or run["kind"] == "plan" or not d.get("jobs") or not d.get("beacon_run"):
            continue
        m = boardrows.meta(d["jobs"][-1])
        if not isinstance(m, dict) or m.get("kind") != "beacon" or m.get("billing") == billing.API:
            continue
        if run["status"] == "running":
            shape, lim = WAITS, digest.usage_limit(d["beacon_run"], now=facts.now)
        elif m.get("status") == "ended":
            shape, lim = ENDED, accountended.over(m, (boardrows.result(d["jobs"][-1]) or {}).get("why"), d["beacon_run"], facts.now, doc)
        else:
            continue
        if lim and orch_ident.person_of(facts.governs(run)) == person:
            out.append((accounts.owner(m), os.path.realpath(d.get("repo") or ""), lim["until"], shape))
    return out


def proved(doc, acc, now, refused=()):
    """What is known of an account on which nothing stands: at its limit, not, or None: not known. `refused` (`accountended`): the accounts at whose limit
    jobs ended, else the last proof in `termlimit`'s file."""
    from . import termlimit
    if acc in refused:
        return True
    has = termlimit.of(doc, acc)
    back, gone = has.get("back", 0), has.get("gone", 0)
    return gone > back if 0 <= now - max(back, gone) < KNOWN_S else None


def limits(cfg, now, person):
    """{account id: (at its limit: True, False or None (not known), until when or None)}, for the app's list of the accounts."""
    from . import orch_board, orch_person, tasks, termlimit
    doc, every = termlimit.read(), [t for t in tasks.all_tasks() if orch_person.mine(t, person)]
    doc, until = accountended.of_tasks(every, now, doc) if second() else (doc, {})
    for w in orch_board.usage_waits(cfg, every):
        if w.get("billing") != billing.API:
            acc = accounts.owner(w)
            until[acc] = max(until.get(acc) or 0, w["usage"]["until"])
    panes = _told(doc, now)[0]
    return {i: (True, until.get(i)) if i in until or panes.get(i) else (proved(doc, i, now), None) for i in ids()}


def _need(iid, kind, title, why, command, **more):
    return dict({"id": iid, "kind": kind, "title": title, "why": why, "since": None, "link": None, "action": None, "command": command,
                 "plan": None, "ask": None}, **more)


def items(facts, person):
    """What `boardfacts.needs_you` shows of the accounts (its docstring has the fields): of the person whose home this is."""
    from . import boardpeople, termlimit
    if not boardpeople.is_here(person):
        return []
    try:
        st = accounts.state()
        if not st:
            return []
        return _items(facts, person, ids(st), termlimit.read(), termlimit)
    except accounts.AccountError as e:
        return [_need("account_broken", "account_broken", "No Claude Code starts: the accounts cannot be read", str(e), None,
                      account=None, repositories=[])]


def _items(facts, person, known, doc, termlimit):
    from . import cli_account
    (panes, broken, lost), now, rows, until, out = _told(doc, facts.now), facts.now, {}, {}, []
    for acc, repos in panes.items() if len(known) > 1 else ():
        for at, n in repos.items() if acc in known and isinstance(repos, dict) else ():
            if type(n) is int and n > 0:
                rows.setdefault(acc, {})[at] = {"panes": n, WAITS: 0, ENDED: 0}
    waits, refused = _jobs(facts, person, doc) if len(known) > 1 else [], ()
    if waits or rows:
        doc, refused = accountended.of_facts(facts, person, doc)
        if any(w[3] == ENDED for w in waits):               # a later job may have shown that the account works again
            waits = _jobs(facts, person, doc)
    for acc, at, ends, shape in waits:
        if acc in known:
            rows.setdefault(acc, {}).setdefault(at, {"panes": 0, WAITS: 0, ENDED: 0})[shape] += 1
            if ends:
                until[acc] = max(until.get(acc, 0), ends)

    for acc, held in rows.items():
        name, repos = known[acc], [{"name": os.path.basename(at), "path": at, "panes": h["panes"], "jobs": h[WAITS],
                                     **({"ended": h[ENDED]} if h[ENDED] else {})} for at, h in sorted(held.items())]
        others = [{"name": n, "at_limit": i in rows or proved(doc, i, now, refused)} for i, n in known.items() if i != acc]
        resets = f"resets {accountended.clock(until[acc], now)}" if acc in until else UNTIL_UNKNOWN
        work = "; ".join(f"{r['name']}: " + ", ".join(f"{r[k]} {w if r[k] == 1 else w + 's'}" for k, w in (("panes", "pane"), ("jobs", "job"), ("ended", "ended job")) if r.get(k))
                         for r in repos)
        out.append(_need(f"account_limit:{acc}", "account_limit", f"The Claude account {name} is at its usage limit",
                         f"waiting in {work} · {resets} · other accounts: " + ", ".join(
                             f"{o['name']} ({SAYS[o['at_limit']]})" for o in others),
                         f"ccbridge account use {others[0]['name'] if len(others) == 1 else 'NAME'}",
                         account=name, repositories=repos, until=until.get(acc), resets=resets, accounts=others))
    for acc, b in broken.items():
        if acc in known and isinstance(b, dict) and isinstance(b.get("why"), str) and isinstance(b.get("repos"), list):
            used = [str(r) for r in b["repos"]]
            step = (cli_account.chrome if b["why"].startswith(cli_account.NOTICE) else accounts.sign_in)(known[acc])
            out.append(_need(f"account_broken:{acc}", "account_broken", f"The Claude account {known[acc]} cannot start",
                             f"{b['why']} · used by {', '.join(os.path.basename(r) for r in used)}", step,
                             account=known[acc], repositories=used))
    for at, name in lost.items():
        if isinstance(name, str) and name not in known.values():
            out.append(_need(f"account_broken:{at}", "account_broken", f"No Claude Code starts on {os.path.basename(at)}: its account is not there",
                             f"{at} is to use the Claude account {name}, which is not there",
                             f"ccbridge account use {'NAME' if len(known) > 1 else accounts.MAIN} --repo {shlex.quote(at)}",
                             account=name, repositories=[at]))
    return out
