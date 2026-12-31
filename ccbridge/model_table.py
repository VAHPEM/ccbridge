# -*- coding: utf-8 -*-
"""Which model gets which work, and why: every job that is handed out names both (`--model NAME --model-why TEXT`).

The table stands here once (`ROWS`; `text()` is what a refusal prints). The CLI asks this module before anything exists; below
the CLI nothing is refused for a missing reason: it is stored as "rule: <who>" or empty (`stored`), never invented. Stored as
`model_why` beside `model` in task.json and in a job's meta.json (config `store` on: `routes.reason` too).

- **A new hand-out** (`required`, `new_task`): both options, but not for `task new --small` (it chooses itself) and not when an
  A/B experiment the task may join sets the model (`_drawn`, decided before the draw: a draw is spent at once).
- **What the table forbids** (`forbidden`, `for_review`), by the model's `family`: `local` and haiku for untrusted or lab work
  (`restricted`) and for a review; anything weaker than opus, or of no known family, for a review of a diff that touches a risk
  path or whose files cannot be read.
- **A review's model** (`pick`): opus whenever in doubt, else sonnet. `scope`: what a finish would commit now
  (`merge_own.look`: `*.md` and `.claude/` are in it, main's merged code and beacon's wiring are not), with `base` everything
  from that commit, with `since` only the fix round, and what that review's snapshot leaves out.
- **A continued job** (`continuing`): keeps its model; another one needs a reason.
- **`local` not ready** (`away`): the job starts with the fallback, both reasons kept (`fall_back`, `instead`)."""
import contextlib
import json
import os
import re
import shlex

MIN_WHY = 8                     # characters of a reason
MAX_SHOWN = 160                 # of a path or a sentence that goes into a reason made here
HINT_WHY = 80                   # of the reason in a printed command: `watch` must show the command whole
FAMILIES = ("local", "haiku", "sonnet", "opus", "fable")        # weakest first
WEAK, STRONG = ("local", "haiku"), ("opus", "fable")
TASK_FALLBACK, RUN_FALLBACK = "sonnet", "haiku"
CTX_KEY, HAIKU_CONTEXT, CONTEXT = "max_session_context_tokens", 90_000, 150_000
NO_WHY = "no reason recorded"
FAILED_ROUNDS = 2
HEAD = ("work", "model", "when it fails or is not ready")
ROWS = (
    ("count, list, find an exact name", "no model: rg, wc, a script", "-"),
    ("read, look something up", "local", "haiku"),
    ("a very small change (--small)", "local", "sonnet"),
    ("docs, integration, tests, a bug with a known cause", "sonnet", "opus after 2 failed rounds"),
    ("design, security, a risk file, a bug with an unknown cause", "opus", "-"),
    ("review of a diff that touches security, an invariant, a design or a risk file", "opus", "-"),
    ("review of any other diff", "sonnet", "in doubt: opus"),
    ("web pages, untrusted files, lab work", "sonnet or opus", "never local, never haiku"),
)
OPUS_FOR = {                    # `--opus-for`: the closed list, the only work a task gets opus for (`model_route`)
    "design": "a design others build on",
    "security": "security work",
    "risk-path": "it changes a risk path of the repository; --model-why names the path",
    "unknown-cause": "a bug whose cause is not known",
    "failed-rounds": "two failed rounds on sonnet (`task continue`; ccbridge also does it by itself)",
    "by-eye": "judged by eye, and its evidence pack needs opus"}
HINT = "the model that does the work, by the model table (any refusal prints it): local, haiku, sonnet, opus or a full name"
WHY_HINT = f"why this model: one line, at least {MIN_WHY} characters"


def text():
    """The table as a refusal prints it."""
    rows = (HEAD, *ROWS)
    one, two = (max(len(r[i]) for r in rows) for i in (0, 1))
    return "\n".join(["The model table:"] + [f"  {a:<{one}} | {b:<{two}} | {c}" for a, b, c in rows]
                     + ["A task gets opus only with --opus-for, one of:"] + [f"  {k:<13} | {what}" for k, what in OPUS_FOR.items()])


def add_args(p, what=HINT, why=WHY_HINT):
    p.add_argument("--model", help=what)
    p.add_argument("--model-why", metavar="TEXT", help=why)


def add_opus_arg(p):
    p.add_argument("--opus-for", metavar="ENTRY", help="what this task needs opus for, one of: " + ", ".join(OPUS_FOR))


def refuse(what):
    """A usage refusal (exit 2) with the table."""
    from .orch_base import OrchestratorError
    raise OrchestratorError(f"{what}\n{text()}")


# --- names and reasons -------------------------------------------------------------------------------------------------
def family(name):
    """One of FAMILIES, by the words of an alias or a full name (two of them: the weaker); "" for a name of none."""
    words = set(re.split(r"[^a-z]+", (name or "").lower()))
    return next((f for f in FAMILIES if f in words), "")


def checked_why(why):
    """The reason without blanks around it, or a refusal."""
    why = (why or "").strip()
    if len(why) < MIN_WHY or any(ord(c) < 32 or c in "\x7f\x85\u2028\u2029" for c in why):
        refuse(f"--model-why: one line of at least {MIN_WHY} characters that says why this model")
    try:
        why.encode("utf-8")
    except UnicodeEncodeError:
        refuse("--model-why is not UTF-8 text")
    return why


def required(args):
    """(model, reason) as given; a refusal that names what is missing."""
    model, why = (getattr(args, "model", None) or "").strip(), getattr(args, "model_why", None)
    missing = [o for o, v in (("--model", model), ("--model-why", (why or "").strip())) if not v]
    if missing:
        refuse(f"{' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} missing: every job names its model and why "
               "(--model NAME --model-why TEXT); nothing was started")
    return model, checked_why(why)


def shown(d):
    """"opus (why)" of a task's data or a job's meta."""
    return f"{d.get('model') or 'default'} ({d.get('model_why') or NO_WHY})"


def _clip(s, n=MAX_SHOWN):
    s = " ".join("".join(c if c.isprintable() else " " for c in str(s)).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def columns(d):
    """(model, reason) of a task's data, as the board and `plan show --models` print them: one clean line each."""
    small = d.get("small") if isinstance(d.get("small"), dict) else {}
    why = d.get("model_why") or small.get("model_why")
    return _clip(d.get("model") or "default", 64), _clip(why, 300) if why else NO_WHY


# --- what the table forbids ----------------------------------------------------------------------------------------------
def restricted(d):
    """What makes this work untrusted or lab work, or "". `d`: a task's data, a job's meta, or the same names from the options."""
    from .untrusted import LAB_HOLDS
    auto = d.get("mast_auto") or {}
    auto = auto if isinstance(auto, dict) else {"on": True}         # not readable: in doubt it is
    for hit, what in ((d.get("untrusted") or auto.get("reasons"), "untrusted data"),
                      (d.get("mast") or d.get("mast_wiring") or auto.get("on") or auto.get("repo_test"), "Mast"),
                      (d.get("allow_labhand"), "--allow-labhand"),
                      (d.get("had_labhand"), "lab access it gave back"),        # what its worker read there stays read
                      (LAB_HOLDS & set(d.get("holds") or ()), "a lab hold"),
                      (d.get("had_lab_hold"), "a lab hold it gave back"),       # `gave_back`
                      (d.get("allow_desktop"), "--allow-desktop"),
                      (d.get("want_chrome") is True, "--chrome")):              # asked for; a default of the config is no web work
        if hit:
            return what
    return ""


def forbidden(model, d):
    """Why the table forbids `model` for the work `d`, or "". A review's diff: `for_review`."""
    if family(model) not in WEAK:
        return ""
    if d.get("review_of"):
        return f"a review never runs on the model `{model}`"
    what = restricted(d)
    return f"{model} is never for untrusted or lab work ({what})" if what else ""


def allow(model, d):
    if why := forbidden(model, d):
        refuse(f"--model: {why}; nothing was changed")


def hold(d, new):
    """`task hold`: a lab hold does not come to a task on local or haiku."""
    from .untrusted import LAB_HOLDS
    if (LAB_HOLDS & set(new)) - set(d.get("holds") or ()):
        if why := forbidden(d.get("model"), dict(d, holds=list(new))):
            refuse(f"{why}: give the task another model first (`task continue --model`); nothing was changed")


def gave_back(t):
    """`task hold`, under the start lock: the mark for a task one of whose jobs ran with a lab hold (what its worker read there stays
    read), {} when none did. Not `had_labhand`: that one is about lab tools, and also bars the task from the API and the browser."""
    from . import jobs
    from .untrusted import LAB_HOLDS
    d, mine = t.data_now, t.jobs
    for j in mine:
        m = j.meta
        if LAB_HOLDS & set(m.get("holds") or ()) and (m.get("started_ts") or m.get("runner_pid") or j.runner_pid or m.get("status") in jobs.ACTIVE):
            return {"had_lab_hold": True}
    lost = len(d.get("jobs") or ()) > len(mine)         # a job whose record is gone: in doubt it had the hold
    return {"had_lab_hold": True} if lost and LAB_HOLDS & set(d.get("holds") or ()) else {}


# --- a new hand-out --------------------------------------------------------------------------------------------------------
def _work(args, holds=()):
    """`restricted`'s names from the options of `task new` / `beacon`. An empty `--mast` is given too."""
    return {"untrusted": getattr(args, "untrusted", None), "mast": getattr(args, "mast", None) is not None,
            "mast_auto": {"repo_test": getattr(args, "repo_test", None)}, "allow_labhand": getattr(args, "allow_labhand", False),
            "allow_desktop": getattr(args, "allow_desktop", False), "holds": holds,
            "want_chrome": getattr(args, "chrome", None)}


def new_job(args):
    """`run`, `beacon`: -> (model, reason)."""
    model, why = required(args)
    allow(model, _work(args))
    return model, why


def new_task(cfg, args, holds, extra):
    """`task new`, before anything exists: -> the reason for `create_task` ("": it makes its own)."""
    from . import model_route
    work = _work(args, holds)
    said = getattr(args, "model_why", None)
    if args.small and not args.model:
        if said is not None:
            refuse("--model-why goes with --model; nothing was created")
        return ""
    if args.small:
        allow(args.model, work)
        return model_route.checked(cfg, args, args.repo, "" if said is None else checked_why(said))
    if not args.model and said is None and _drawn(cfg, args, extra, work):
        return ""
    model, why = required(args)
    allow(model, work)
    if getattr(args, "kind", None) == "review":
        return why                          # a review's model: today's rules
    if model_route.open_model(args) and _drawn(cfg, args, extra, work):
        return why                          # the experiment's arm decides
    return model_route.checked(cfg, args, args.repo, why)


def top(repo):
    """The repository of a `--repo` as typed (`.`, `~/x`, a folder inside it): its top folder; no repository: the whole path."""
    from . import config, tasks, worktree
    repo = tasks.utf8_only(config.expand(repo))
    return worktree.toplevel(repo) if os.path.isdir(repo) and worktree.is_repo(repo) else repo


def _drawn(cfg, args, extra, work):
    """An A/B experiment this task will join sets its model, and no arm's model is forbidden for the work."""
    from . import ab_experiment, config
    exps = [x for x in ab_experiment.eligible(cfg, "", args.set or (), getattr(args, "req", None), getattr(args, "after", None),
                                              extra, bool(getattr(args, "no_ab", False)), getattr(args, "kind", None))
            if ab_experiment.sets_model(x)]
    repo = top(args.repo) if exps else ""
    if not os.path.isdir(repo):
        return False
    arms = [a for x in exps if ab_experiment.in_repos(x, repo)for a in x["arms"].values()]
    return bool(arms) and not any(forbidden(a.get("model") or config.worker_model(cfg), work) for a in arms)


def stored(cfg, asked, model, why, ab_all, extra, open_model=False):
    """What `create_task` stores: the arm that decided, the given reason, the short path's, else who chose, or ""."""
    from . import ab_experiment
    extra = extra or {}
    if not asked or open_model:
        for a in ab_all:
            if ab_experiment.sets_model(ab_experiment.find(cfg, a["experiment"]) or {}):
                return f"A/B experiment {a['experiment']}: arm {a['arm']}" + (f" (asked: {asked}, {why})" if asked else "")
    if why:
        return why
    if (extra.get("small") or {}).get("model_why"):
        return extra["small"]["model_why"]
    if extra.get("token_audit"):
        return "rule: the token audit"
    return "rule: the config's default" if model and not asked else ""


# --- a continued job ---------------------------------------------------------------------------------------------------------
def continuing(args, kept):
    """`task continue`, `resume`: -> (model, reason) after the command. `kept`: the task's data, the parent job's meta."""
    model, why = getattr(args, "model", None), getattr(args, "model_why", None)
    if not model:
        if why is not None:
            refuse("--model-why goes with --model; nothing was changed")
        return kept.get("model") or "", kept.get("model_why") or ""
    if why is None and model == kept.get("model"):
        why = kept.get("model_why") or ""
    elif why is None:
        refuse(f"--model-why is missing: --model {model} is another model than {kept.get('model') or 'the default'}; nothing was changed")
    else:
        why = checked_why(why)
    allow(model, kept)
    return model, why


# --- `local` not ready ---------------------------------------------------------------------------------------------------------
def away(d, cfg):
    """Why `local` cannot take the job `d` now, or "". A wrong address: "" (refused where it always was, never replaced)."""
    from . import localmodel
    if not localmodel.is_local(d):
        return ""
    try:
        return localmodel.down(cfg)
    except localmodel.NotSet as e:
        return str(e)
    except localmodel.Refused:
        return ""


def both(why, gone):
    return "; ".join(x for x in (why, f"local not ready: {gone}") if x)


def instead(cfg, d, gone=""):
    """A job without a task: (model, reason), `d`'s own or, `local` not ready, the fallback's. `gone`: why not, where the caller knows it already."""
    gone = gone or away(d, cfg)
    if not gone:
        return d.get("model") or "", d.get("model_why") or ""
    return TASK_FALLBACK if restricted(d) else RUN_FALLBACK, both(d.get("model_why"), gone)


def fallen(d, gone):
    """The task data `d` as its next job gets it: with the fallback when `local` is away (`gone`). Nothing is written."""
    from . import localmodel
    return dict(d, model=TASK_FALLBACK, model_why=both(d.get("model_why"), gone)) if gone and localmodel.is_local(d) else d


@contextlib.contextmanager
def fitted(t, cfg, gone):
    """Around the making of the job: first beacon gets the fallback's session limit, so its refusal leaves no job; a job that is
    not made (its claim is lost) puts the old limit back."""
    from . import localmodel
    back = localmodel.fit(t, cfg, TASK_FALLBACK) if gone and localmodel.is_local(t.data) else lambda: None
    try:
        yield
    except BaseException:
        back()
        raise


def fall_back(t, d, cfg, gone):
    """Under the start lock, once the job has its slot (a start that is queued changes nothing): the task's model as in
    `fallen`, `d` (its data) too. beacon has the limit already (`fitted`)."""
    from . import localmodel
    if gone and localmodel.is_local(d):
        localmodel.set_model(t, cfg, TASK_FALLBACK, rule=both(d.get("model_why"), gone), failed=False, fitted=True)
        d.update(t.data_now)


# --- beacon's session limit ------------------------------------------------------------------------------------------------------
def marks(model, given):
    """`--set` items of a run: haiku gets its own session limit unless one is named."""
    given = list(given or [])
    if family(model) != "haiku" or any(str(kv).partition("=")[0].strip() == CTX_KEY for kv in given):
        return given
    return given + [f"{CTX_KEY}={HAIKU_CONTEXT}"]


# --- a review's model --------------------------------------------------------------------------------------------------------------
def scope(cfg, impl, base="", since=""):
    """The paths the review looks at (module doc). Raises when git cannot say."""
    from . import merge_own, review_delta, review_need
    d, wd = impl.data, impl.data["workdir"]
    work = merge_own.look(cfg, impl)
    if base:
        return sorted(merge_own.changes(wd, base, work.tree))
    if not since:
        return sorted(work.changes)
    frm = review_need.pre_tree(impl, since, check=True)
    if not frm:
        raise ValueError(f"review {since} has no usable snapshot")
    now = review_need.tree_of(wd, review_need._exclude(cfg))
    rows = review_delta.rows(wd, review_delta.ref_base(impl, since), frm, review_delta.own_base(d), now)
    left = [review_need.glob_re(g) for x in (*review_need.WIRING, *review_need._exclude(cfg)) if x.strip("/")
            for g in (x.strip("/"), x.strip("/") + "/**")]
    unseen = [p for p in work.changes if any(r.match(p.replace("\n", " ")) for r in left)]
    return sorted({p for _, _, p in rows} | set(unseen))


def _risk(cfg, impl, base, since):
    """-> (why the reviewed diff needs opus or "", its files)."""
    from . import merge_rule
    try:
        paths = scope(cfg, impl, base, since)
        hit = merge_rule.risky(cfg, impl.data.get("repo") or impl.data["workdir"], paths)
    except Exception as e:  # noqa: BLE001 - in doubt: opus
        return f"the changed files cannot be read ({_clip(e) or type(e).__name__})", []
    if hit:
        return f"risk path {_clip(hit[0])}" + (f" and {len(hit) - 1} more" if len(hit) > 1 else ""), paths
    return "", paths


def pick(cfg, impl, base="", since="", focus=""):
    """The model of a review nobody named one for: -> (model, which rule it was)."""
    from . import review_need, workflow_file
    d = impl.data
    if what := restricted(d):
        return "opus", f"the reviewed task is untrusted or lab work ({what})"
    repo = d.get("repo") or d.get("workdir") or ""
    said = workflow_file.get(repo, "review_model")          # None: the repository has no WORKFLOW.md that counts
    why, paths = _risk(cfg, impl, base, since) if said else ("", [])
    if not why and (eye := workflow_file.by_eye(cfg, repo, paths)) and all(p in eye or p.endswith(".md") for p in paths):
        return "sonnet", "every changed file is judged by eye (WORKFLOW.md)"
    if (focus or d.get("review_focus") or "").strip():
        return "opus", "the review has a focus of its own"
    if said == "opus":
        return "opus", "the repository's WORKFLOW.md says so (review_model)"
    if not said:
        if not review_need.risk_globs(cfg, repo):
            return "opus", "the repository has no list of risk paths (config review_risk_paths)"
        why, paths = _risk(cfg, impl, base, since)
    n = len(paths)
    why = why or ("" if n else "no changed file was found")
    return ("opus", why) if why else ("sonnet", f"no risk path in the {n} changed file{'s' if n != 1 else ''}")


def for_review(cfg, impl, model, why, base="", since="", focus=""):
    """`review_new`: -> (model, reason), picked when none is named; a refusal when the table forbids it for this diff."""
    if not model:
        return pick(cfg, impl, base, since, focus)
    bad = forbidden(model, {"review_of": impl.id})
    if not bad and family(model) not in STRONG:
        risk = _risk(cfg, impl, base, since)[0]
        bad = f"this review needs opus, not {model}: {risk}" if risk else ""
    if bad:
        refuse(f"refused: --model: {bad}; nothing was created")
    return model, why or ""


def on_review(cfg, d, model):
    """`task continue --model` on a review task: the same check for the diff it reviews."""
    from . import tasks
    bad = forbidden(model, d)
    if not bad and family(model) not in STRONG:
        try:
            impl = tasks.resolve(d["review_of"])
        except LookupError as e:
            bad = f"this review needs opus, not {model}: the reviewed task cannot be read ({_clip(e)})"
        else:
            risk = _risk(cfg, impl, d.get("review_base") or "", d.get("review_since") or "")[0]
            bad = f"this review needs opus, not {model}: {risk}" if risk else ""
    if bad:
        refuse(f"--model: {bad}; nothing was changed")


def review_cmd(cfg, t, since=""):
    """The `review new` command that ccbridge itself prints, with the model the table picks. The pick is kept beside
    `review_need`'s measure of the same tree: a tick asks for the diff only once per state of the task. That tree leaves out
    the wiring and `finish_exclude`, `scope` does not: the signature of the whole working tree is part of the key."""
    from . import review_need, workflow_file
    d = t.data
    asks = [since, workflow_file.stamp(d.get("repo") or d.get("workdir") or ""), review_need.risk_globs(cfg, d.get("repo") or d.get("workdir") or ""), bool(d.get("review_focus")), restricted(d)]
    try:
        asks.append(review_need.wt_sig(d["workdir"], wiring=()))
    except review_need.GitError:        # no answer from git: a new pick (it says opus), nothing kept
        asks = None
    kept = review_need._kept(t)
    was = kept.get("pick") or {}
    if asks and was.get("for") == asks:
        model, why = was["got"]
    else:
        model, why = pick(cfg, t, since=since)
        if asks and kept.get("tree"):
            review_need._keep(t, dict(kept, pick={"for": asks, "got": [model, why]}))
    return (f"ccbridge review new {t.id}" + (f" --since-review {since}" if since else "")
            + f" --model {model} --model-why {shlex.quote(_clip(why, HINT_WHY))}")
