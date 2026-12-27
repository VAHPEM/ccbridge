# -*- coding: utf-8 -*-
"""`plan take`, `plan refuse`, `plan keep`: a free pane goes on with the next plan of its repository (`orch_nextplan.choose`).

- **take**: under `adopt.lock`, then `resources.lock()` (every job start checks under it), the choice is made again and the
  first candidate moves: so two free panes never get one plan, and an owner that has just started a job keeps it. A plan
  moves by `orch_adopt.move` with its open tasks, the collision threads and the waiting messages (`orch_give.move_mail`), whole
  or not at all; a goal gets `claimed` in goal.json, checked again under its own lock. The former owner gets one message;
  decisions.md and the Log carry a line. What is printed is what the new owner needs first, not whole files.
- **refuse**: this pane gives a plan or goal back at once and is not offered it again (`refused`: {pane: {why, ts, at; a goal: sum}}). It goes to
  the owner before when that one lives; else nobody holds it and it is an orphan at once (`given`, as `plan give` leaves it). Every
  other pane is offered it only after something in it changed; `--clear` (its owner, Ve) takes the refusals back.
- **keep**: the owner takes a plan out of what other panes may take (`keep`: {why, by, ts}), `--clear` puts it back.
- Neither is work on the plan: its activity from before stays (`orch_adopt.aside`; `took`: from before a take).
Lock order: `adopt.lock`, `resources.lock()`, then the dossiers' (`orch_adopt.move`) or the goal's."""
import contextlib
import os
import re
import time

from . import askq, config, eureka_store, jobs, logs, orch_adopt, orch_comm, orch_give, orch_ident, orch_nextplan, orch_owner, orch_person, resources, tasks, watch_round
from .orch_base import OrchestratorError, refuse_inside_worker

WATCH = ("start one `ccbridge watch --once` in the background (Bash run_in_background): it ends with a line when there is "
         "something for this pane")
_HIDDEN = ("this pane is not offered it again, another one only when something in it changed; `ccbridge plan refuse PLAN|GOAL --clear` by its owner "
           "or Ve offers it again; next: ccbridge plan take")
SHOWN = 12                      # steps and open tasks named by `take`; `plan show` and `task show` list all
_LIMITS = re.compile(r"^#{1,6}\s+(?:.*\b)?(limits?|out of scope|constraints?|stop conditions?|rules)\b", re.I)
_STEP = re.compile(r"^\s*(?:[-*]\s*(?:\[.\]\s*)?|#{1,6}\s+)P\d+\b")


def _why(text):
    from .orch_problems import MIN_REASON
    text = orch_adopt._strip(text)
    if len(text) < MIN_REASON:
        raise OrchestratorError(f"refused: --why needs at least {MIN_REASON} characters")
    return text[:orch_adopt.NEXT_MAX]


def _pane():
    """-> (identity, repo) of the calling pane; a worker, an app chat, a shell or another kind of pane: refused."""
    refuse_inside_worker()
    me, repo, src = orch_ident.whoami()
    if src != "pane" or not repo or not orch_nextplan.is_pane(me):
        raise OrchestratorError("refused: only a repository's Claude pane (1-6) takes the next plan; an app chat or a shell names a plan: "
                                "`ccbridge plan adopt PLAN --why \"...\"`")
    return me, repo


def _free(me, every=None):
    held = orch_nextplan.open_work(me, every)
    plans = [t.id for t in held if t.data.get("mode") == "plan"]
    if plans:
        raise OrchestratorError(f"refused: {me} still owns {', '.join(plans)}: end it first (`ccbridge task finish PLAN`)")
    asked = askq.holds(me)
    if asked:
        read = [e["id"] for e in asked if e["state"] == askq.ANSWERED]
        raise OrchestratorError(f"refused: {me} is not free: " + (f"Ve answered {', '.join(read)}: read it and act on it first (`ccbridge ask take "
                                f"{read[0]}`)" if read else f"{', '.join(e['id'] for e in asked)} still waits for Ve's answer (`ccbridge ask list`)"))


# --- take ---------------------------------------------------------------------------------------------------------------
def listing(cfg, me, repo):
    """`--dry-run`: the candidates in order and what was left out, each with its reason."""
    took, left = orch_nextplan.choose(cfg, me, repo)
    halt = orch_nextplan.halted(cfg, repo=repo)
    out = [f"nothing is offered now: {halt}"] if halt else []
    out += [f"{len(took)} candidate(s) for {me}, in this order (dry run: nothing changed):"] if took else [f"nothing for {me} to take now"]
    out += [f"  {i}. {orch_nextplan.line(c)}" for i, c in enumerate(took, 1)]
    return out + (["left out:"] + [f"  {orch_nextplan.line(c)}" for c in left] if left else [])


def take(cfg, dry_run=False):
    """`plan take [--dry-run]`. -> lines."""
    me, repo = _pane()
    if dry_run:
        with watch_round.one():                         # one process list for all it looks at
            _free(me)
            return listing(cfg, me, repo)
    _free(me)
    with jobs.locked(orch_comm._dir() / "adopt.lock"):
        ended = [s for s in orch_give.finish()[0] if s[2] == me]        # a move that was cut off goes first
        if ended:
            got, how = {"kind": "plan"}, ""
            p, old = ended[0][:2]
        else:
            with resources.lock():
                with watch_round.anew():                # nothing seen before the locks counts
                    every = orch_nextplan.records()
                    halt = orch_nextplan.halted(cfg, every, repo)
                    if halt:
                        raise OrchestratorError(f"refused: nothing is offered now: {halt}")
                    _free(me, every)
                    got = next(iter(orch_nextplan.choose(cfg, me, repo, every=every)[0]), None)
                    active = orch_nextplan.activity(cfg, me, orch_adopt.plan_of(got["id"]), every) if got and got["kind"] == "plan" else None
                if got is None:
                    return [f"no plan or goal of this repository waits for a pane now; {WATCH}", "why: ccbridge plan take --dry-run"]
                how = got["why"]
                if got["kind"] == "goal":
                    _claim(cfg, got["id"], me, repo)
                else:
                    p, old = orch_adopt.plan_of(got["id"]), got["owner"]
                    sets = orch_adopt.move([(p, old, me)], f"next plan of a free pane: {how}", orch_owner.boot_ts(), last=orch_give.move_mail,
                                           extra={p.id: {"took": {"by": me, "active": active}}})[1]
        orch_comm._update_status(me, last_seen=time.time())
    _taken(me, repo)
    if got["kind"] == "goal":
        _log(f"{me} was free and begins the goal {_title(got)}", repo)
        return _goal_brief(got) + _long(cfg, repo, me)
    if not ended:
        _told(sets[0], how, repo, not got["orphan"])
    return [f"plan {p.id} is yours now (was {old})" + (f": {how}" if how else "")] + brief(p) + _long(cfg, repo, me)


def _told(moved, how, repo, alive):
    """decisions.md, one message to the former owner when it lives, the Log line: views, task.json holds the record."""
    p, old, me, members = moved
    with contextlib.suppress(Exception):
        p.log_decision("take", p.id, f"owner {old} -> {me} (a free pane takes the next plan)\ntasks: " + (", ".join(t.id for t in members) or "none"), how)
    with contextlib.suppress(Exception):
        if alive:
            orch_comm.post(old, f"{me} was free and took over plan {p.id}, with its open tasks and waiting messages: {how}. Leave it to {me}; "
                                "to keep a plan next time: `ccbridge plan keep PLAN --why \"...\"`"[:orch_comm.TEXT_MAX])
    _log(f"{me} was free and goes on with the plan {_title(p.data)}, which was {old}'s", repo)


def _log(text, repo, kind="milestone"):
    """One line for Ve: a kind that is kept with the store off too (`logs.READ`)."""
    with contextlib.suppress(Exception):
        logs.write(" ".join(text.split())[:logs.MSG_CHARS], repo=repo, source="ccbridge", kind=kind)


def _title(d):
    return f"\"{orch_adopt.clean_text(d.get('title'))[:80]}\""


def _claim(cfg, gid, me, repo):
    """Goal `gid` is `me`'s until its plan is there; checked again under the goal's lock."""
    look = orch_nextplan._Look(cfg, me, repo, time.time())

    def change(d):
        ok, why = orch_nextplan.goal_state(look, d)
        if not ok:
            raise OrchestratorError(f"refused: {gid}: {why}")
        if (d.get("claimed") or {}).get("by") != me:
            d["claimed"] = {"by": me, "ts": jobs.now_iso()}
    eureka_store.update_goal(gid, change)


def _long(cfg, repo, me):
    """A conversation past the size at which its pane is restarted: that restart, with its hand-over, comes first."""
    from . import termctx, termctxrestart, termguard
    try:
        pane = int(me.rpartition("/p")[2])
        limit = termctxrestart.threshold(cfg, repo, pane) if cfg.get("pane_auto_restart") else None
        if not limit:
            return []
        tokens = termctx.usage(repo, pane)["context_tokens"]
        if not tokens or tokens < limit or termctxrestart.marked(termguard.repo_key(repo), pane, termctx.session_id(repo, pane)):
            return []
    except Exception:  # noqa: BLE001 - the size is not known: go on here
        return []
    return [f"FIRST: this conversation is long ({tokens} tokens, limit {limit}). Do not begin the work here: start one `ccbridge watch --once` "
            "in the background and end the turn; ccbridge starts this pane again with a hand-over, and there you go on with this"]


# --- what the new owner needs first -----------------------------------------------------------------------------------------
def _section(text, head):
    """Up to six lines, cut, of the first section of `text` whose heading matches `head`, up to the first step."""
    out, on = [], False
    for ln in text.splitlines():
        if ln.lstrip().startswith("#") or on and _STEP.match(ln):
            if on:
                break
            on = bool(head.match(ln))
        elif on and ln.strip():
            out.append("  " + orch_adopt._strip(ln)[:200])
    return out[:6]


def _intro(text):
    """The first lines of a checklist before its steps: what the plan is for."""
    out = []
    for ln in text.splitlines():
        if _STEP.match(ln) or len(out) == 4:
            break
        if ln.strip() and not ln.lstrip().startswith("#"):
            out.append("  " + orch_adopt._strip(ln)[:200])
    return out


def brief(p):
    """Goal, limits, state, next action, open tasks, the hand-over's note, and where the rest is."""
    from . import webread
    d, text = p.data, p.read("checklist.md") or ""
    out = [f"goal: {orch_adopt.clean_text(d.get('title'))}" + (f" ({d['goal']}: `ccbridge goal show {d['goal']}`)" if d.get("goal") else "")] + _intro(text)
    limits = _section(text, _LIMITS)
    out += ["limits:"] + limits if limits else ["limits: none written down apart; read the checklist's notes"]
    g = webread.read_graph(os.path.join(d["beacon_run"], "graph.json")) if d.get("beacon_run") else None
    steps = [n for n in (g or {}).get("nodes") or () if n["status"] not in orch_nextplan.CLOSED]
    out.append("state: " + (f"{len(steps)} open step(s)" if g else "its ledger could not be read: `ccbridge task show " + p.id + "`"))
    out += [f"  {n['id']} [{n['status']}] {orch_adopt.clean_text(n['title'])[:160]}" for n in steps[:SHOWN]]
    out.append(orch_adopt.next_line(d))
    members = orch_adopt.plan_members(p)
    out += [f"  task {t.id} ({t.status()}) \"{orch_adopt.clean_text(t.data.get('title'))[:80]}\"" for t in members[:SHOWN]] or ["  no open tasks"]
    if max(len(steps), len(members)) > SHOWN:
        out.append(f"  and more: ccbridge task show {p.id}")
    out += orch_give.show_lines(p)
    out += [f"checklist: {p.where('checklist.md')}", f"decisions: {p.where('decisions.md')}"]
    return out + ["next: `ccbridge orch inbox`, then `ccbridge tick --wait 0`, arm the watch, and run the plan to its end under its rules",
                  f"it only waits for Ve? `ccbridge plan refuse {p.id} --why \"...\"`, then `ccbridge plan take` again"]


def _goal_brief(c):
    gid = c["id"]
    text = eureka_store.plain(eureka_store.text(gid, "brief.md") or b"")
    out = [f"goal {gid} \"{orch_adopt.clean_text(c['title'])}\" is yours now: Ve locked it, and it has no plan yet"]
    problem, limits = _section(text, re.compile(r"^#{1,6}\s+problem\b", re.I)), _section(text, _LIMITS)
    out += (["problem:"] + problem if problem else []) + (["limits:"] + limits if limits else [])
    return out + [f"exit: {eureka_store.read_goal(gid).get('exit')}", f"brief: {eureka_store.where(gid, 'brief.md')}",
                  f"next: read the brief, write the checklist, `ccbridge plan new --goal {gid} --title \"...\" --checklist F`, then do the plan",
                  f"it only waits for Ve? `ccbridge plan refuse {gid} --why \"...\"`, then `ccbridge plan take` again"]


# --- a plan made for a goal ---------------------------------------------------------------------------------------------------
def for_goal(ref, workdir):
    """`plan new --goal G`: the goal's id when a plan may be made for it by this caller, else refused."""
    from . import repoid, repoid_now
    gid = eureka_store.resolve_goal(ref)
    g = eureka_store.read_goal(gid)
    if g.get("state") != "locked":
        raise OrchestratorError(f"refused: {gid} is {g.get('state')}: only a goal Ve has locked gets a plan")
    if repoid.main(workdir) != repoid_now.of(g):
        raise OrchestratorError(f"refused: {gid} is a goal of {repoid_now.of(g)}, not of {workdir}")
    by, me = (g.get("claimed") or {}).get("by"), orch_ident.identity()
    if by and by != me and orch_ident.is_pane(by) and orch_owner.pane_hosts().get(by):
        raise OrchestratorError(f"refused: {by} makes the plan of {gid}")
    return gid


# --- refuse, keep -------------------------------------------------------------------------------------------------------------
def _one_of(why, clear):
    if clear == bool(why):
        raise OrchestratorError("refused: give --why \"...\" or --clear")
    return None if clear else _why(why)


def refuse(cfg, ref, why=None, clear=False):
    """`plan refuse PLAN|GOAL --why | --clear`. -> lines."""
    if clear:
        _one_of(why, clear)
        return _clear(cfg, ref)
    me, repo = _pane()
    why = _one_of(why, clear)
    rec = {"why": why, "ts": jobs.now_iso(), "at": time.time()}
    gid = _goal(ref)
    if gid:
        def change(d):
            d["refused"] = dict(_refused(d), **{me: dict(rec, sum=orch_nextplan.goal_sum(d))})
            if (d.get("claimed") or {}).get("by") == me:
                d.pop("claimed")
        held = (eureka_store.read_goal(gid).get("claimed") or {}).get("by") == me
        title = _title(eureka_store.update_goal(gid, change))
        _free_again(me, repo, gid if held else None)
        _log(f"{me} gives back the goal {title}: {why}", repo, "needs-ve")
        return [f"goal {gid} given back: {why}", _HIDDEN]
    p, to, lives, sets = orch_adopt.plan_of(ref), None, False, []
    orch_person.refuse(p)
    with jobs.locked(orch_comm._dir() / "adopt.lock"):
        orch_give.finish()
        if p.status() in tasks.FINAL:
            raise OrchestratorError(f"refused: plan {p.id} is closed ({p.status()})")
        active = orch_nextplan.activity(cfg, me, p)
        if orch_owner.derived_owner(p)[0] != me:
            p.update(lambda d: d.update(refused=dict(_refused(d), **{me: rec})))
        else:
            prev, took = p.data.get("owner_prev"), p.data.get("took")
            if not prev or (p.data.get("adopted") or {}).get("by") != me:
                raise OrchestratorError(f"refused: plan {p.id} was always {me}'s: there is nobody to give it back to (`ccbridge plan handoff --mine`)")
            if isinstance(took, dict) and took.get("by") == me and isinstance(took.get("active"), (int, float)):
                active = took["active"]                 # what this pane did meanwhile is no work of the owner before
            lives = orch_nextplan._Look(cfg, me, repo, time.time()).alive(prev)
            to = prev if lives else orch_ident.nobody()
            more = {"refused": dict(_refused(p.data), **{me: rec}), "took": None, "idle": orch_adopt.aside_rec(active)}
            if not lives:
                more.update(given={"to": orch_ident.person(), "from": me, "at": time.time()}, handoff=None)
            sets = orch_adopt.move([(p, me, to)], f"given back: {why}", orch_owner.boot_ts(), last=orch_give.move_mail,
                                   extra={p.id: more})[1]          # in the move: a kill in it cannot lose the refusal
        with contextlib.suppress(Exception):
            p.log_decision("refuse", p.id, f"{me} gives it back" + (f": owner {me} -> {to}\ntasks: " + (", ".join(t.id for t in sets[0][3]) or "none") if to else ""), why)
        orch_adopt.aside(p, active)
    if to and lives:
        with contextlib.suppress(Exception):
            orch_comm.post(to, f"{me} gives plan {p.id} back to you: {why}"[:orch_comm.TEXT_MAX])
    _free_again(me, repo, p.id if to else None)
    _log(f"{me} gives back the plan {_title(p.data)}: {why}", repo, "needs-ve")
    return [f"plan {p.id} given back" + (f" to {to}" if to and lives else ": nobody holds it now" if to else f": it stays {orch_owner.derived_owner(p)[0]}'s")
            + f": {why}", _HIDDEN]


def _refused(d):
    return d["refused"] if isinstance(d.get("refused"), dict) else {}


def _goal(ref):
    """The id of the goal `ref` names, None: it names none."""
    with contextlib.suppress(LookupError, OrchestratorError):
        return eureka_store.resolve_goal(ref)
    return None


def _clear(cfg, ref):
    """`plan refuse PLAN|GOAL --clear`, by its owner or by Ve in a shell: every refusal of it goes, the own one of a pane too."""
    refuse_inside_worker()
    who, gid, was = orch_give._caller(), _goal(ref), {}

    def may(owner):
        if who != owner and not orch_give._shell(who):
            raise OrchestratorError(f"refused: only its owner or Ve (in a shell) clears a refusal; {ref} is {owner or 'nobody'}'s")

    def drop(d):
        may((d.get("claimed") or {}).get("by"))
        was.update(_refused(d))
        d.pop("refused", None)
    if gid:
        eureka_store.update_goal(gid, drop)
    else:
        p = orch_adopt.plan_of(ref)
        orch_person.refuse(p)
        with jobs.locked(orch_comm._dir() / "adopt.lock"):
            orch_give.finish()
            may(orch_owner.derived_owner(p)[0])
            was = dict(_refused(p.data))
            if was:
                active = orch_nextplan.activity(cfg, who, p)
                p.update(lambda d: d.pop("refused", None))
                p.log_decision("refuse", p.id, f"cleared: free panes are offered it again (refused by {', '.join(sorted(was))})", "")
                orch_adopt.aside(p, active)
    return [f"{gid or p.id}: " + (f"the refusal of {', '.join(sorted(was))} is cleared: free panes are offered it again" if was else "nobody refused it")]


def keep(ref, why=None, clear=False):
    """`plan keep PLAN --why | --clear`, by its owner only. -> lines."""
    refuse_inside_worker()
    why = _one_of(why, clear)
    p, me = orch_adopt.plan_of(ref), orch_ident.identity()
    orch_person.refuse(p)
    with jobs.locked(orch_comm._dir() / "adopt.lock"):              # no take between the look at the owner and the write
        orch_give.finish()
        owner = orch_owner.derived_owner(p)[0]
        if me != owner:
            raise OrchestratorError(f"refused: only its owner keeps plan {p.id}: that is {owner}")
        if p.status() in tasks.FINAL:
            raise OrchestratorError(f"refused: plan {p.id} is closed ({p.status()})")
        active = orch_nextplan.activity(config.load(), me, p)
        p.update(lambda d: d.pop("keep", None) if clear else d.update(keep={"why": why, "by": me, "ts": jobs.now_iso()}))
        p.log_decision("keep", p.id, "cleared: a free pane may take it once it waits" if clear else "no other pane takes it", why or "")
        orch_adopt.aside(p, active)
    return [f"plan {p.id}: a free pane may take it once it waits" if clear else f"plan {p.id} stays with {me}: {why}"]


# --- the pane's state for the Stop hook and the watch (`termnext`) -------------------------------------------------------------
def _taken(me, repo):
    from . import termnext
    termnext.forget(me, repo)


def _free_again(me, repo, ident):
    """The pane gave back what it held (`ident`; None: it held nothing): free as after a plan's end."""
    from . import termnext
    with contextlib.suppress(Exception):
        if ident and not orch_nextplan.open_work(me):
            termnext.note(me, repo, ident)


def ended(t, cfg):
    """After `task finish` / `task abandon` closed `t`: a pane's plan is noted for `termnext`; when it was the pane's last open
    work, what to do next. -> lines. Never raises: the plan is closed."""
    from . import termnext
    try:
        me, repo, src = orch_ident.whoami()
        if t.data.get("mode") != "plan" or src != "pane" or not repo or not orch_nextplan.is_pane(me) or orch_owner.effective_owner(t) != me:
            return []
        termnext.note(me, repo, t.id)
        with watch_round.one():
            every = orch_nextplan.records() if cfg.get("pane_next_plan") else None
            if every is None or orch_nextplan.open_work(me, every) or askq.holds(me) or orch_nextplan.halted(cfg, every, repo):
                return []
        return ["this was this pane's last open plan. Give Ve the final report first; then run `ccbridge plan take` and go on with the plan it "
                f"gives you. If it has none: {WATCH}"]
    except Exception:  # noqa: BLE001 - only a hint
        return []
