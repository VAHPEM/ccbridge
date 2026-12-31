# -*- coding: utf-8 -*-
"""The five baseline numbers of goal G-9, from ccbridge's own records over a window. Read-only: it prints, nothing else.

    python3 tests/tools/baseline/run.py --days 7 [--end 2026-12-31T18:00] [--json] [--public]

`--public` names only ccbridge's own repositories, pools the others and drops plan ids: what may be published.

What each number counts and leaves out: docs/core/BASELINE.md."""
import argparse
import collections
import datetime
import glob
import json
import math
import os
import re
import statistics
import sys
import time

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, ROOT)

from ccbridge import (config, eureka_store, jobs, jobscan, jobtokens, plan_links, rulepack,  # noqa: E402
                      task_kinds, tasks, termctx, termlaunch, webusage)
from ccbridge.task_kinds import MEASURE, MEASURE_WORDS  # noqa: E402

EUREKA_FIRST = "You are the Eureka orchestrator"      # eureka_launch.initial_prompt
OWN_REPOS = ("ccbridge", "ccbridge-mast", "ccbridge-tokaudit", "beacon")   # the factory's own; public by name
OTHERS = "product repositories"                        # all the other ones together, in the `--public` view
CTX_HIGH, CTX_HIGH_HAIKU, CTX_VERY_HIGH = 150000, 90000, 200000
HOOK_ERROR = re.compile(r"^(?:Error: )?PreToolUse:[\w-]+ hook error:\s*(?:\[[^\]]*\]:\s*)?")
GUARD_NOTICE = re.compile(r"beacon guard \S+ blocked [\w-]+: (.*)", re.DOTALL)
REASONS_SHOWN = 8
# `--public` prints none of a refusal's own text, which can name a repository or a machine: only these labels, for the
# fixed messages of beacon that start like this (`reason` cuts them at 100 characters).
PROTECTED = "That command writes to a path the beacon supervisor protects ("
PUBLIC_REASONS = (
    (PROTECTED + "a write target the guard cannot comput", "protected path: a write target the guard cannot compute"),
    (PROTECTED + "interpreter code that writes and menti", "protected path: interpreter code that writes and mentions it"),
    (PROTECTED + "a shell run on a string computed at ru", "protected path: a shell run on a string computed at run time"),
    (PROTECTED + "a command that feeds data to a shell", "protected path: a command that feeds data to a shell"),
    (PROTECTED + "'…' resolves to <path>, which holds Cl",
     "protected path: resolves to a folder with Claude Code's files"),
    ("This command touches the beacon supervisor", "the command touches the beacon supervisor"),
    ("Starting another Claude Code session is disabled", "starting another Claude Code session"),
    ("Agent definitions (", "agent definitions are off limits"),
)
WITHHELD = "(text withheld)"


# --- records ------------------------------------------------------------------------------------------
def when(text):
    """Seconds of an ISO time ("...+0700", "...Z"), None when it is none."""
    if not isinstance(text, str):
        return None
    text = re.sub(r"\.\d+", "", text).replace("Z", "+0000")
    text = re.sub(r"([+-]\d\d):(\d\d)$", r"\1\2", text)
    for form in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.datetime.strptime(text, form).timestamp()
        except ValueError:
            continue
    return None


def num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def repo_of(data):
    r = data.get("repo")
    return termlaunch.repo_name(r) if isinstance(r, str) and r else None


def implementation(d):
    return d.get("mode") != "plan" and not d.get("review_of") and not d.get("req")


def all_reqs():
    """`eureka_store.all_reqs` without its `root()`, which makes the folder."""
    if eureka_store.on():
        return eureka_store.all_reqs()
    out = []
    for p in glob.glob(os.path.join(glob.escape(str(config.home() / "eureka" / "reqs")), "*", "req.json")):
        r = jobs.read_json(p)
        if isinstance(r, dict) and r.get("id"):
            out.append(r)
    return out


def public_name(name):
    return name if name in OWN_REPOS else OTHERS


def landed(found, lo, hi):
    """{task id: (data, finished)} of the tasks that landed in the window: done, not a plan or review, and merged; in a
    repository that never merged a task, done. -> (that, done in a merging repository without a merge)"""
    merging = {repo_of(d) for d in found.values() if d.get("merged")}
    out, unmerged = {}, 0
    for tid, d in found.items():
        at = when(d.get("finished"))
        if d.get("status") != "done" or d.get("mode") == "plan" or d.get("review_of") or not repo_of(d) \
                or at is None or not lo <= at <= hi:
            continue
        if repo_of(d) in merging and not d.get("merged"):
            unmerged += 1
        else:
            out[tid] = (d, at)
    return out, unmerged


# --- 1: pane tokens per merged task -------------------------------------------------------------------
def first_words(path):
    """The first message a person or launcher sent in a transcript."""
    try:
        with open(path, "rb") as f:
            for _ in range(termctx.HEAD_LINES):
                line = f.readline(termctx.LINE_MAX)
                if not line:
                    break
                try:
                    e = json.loads(line)
                    if e.get("type") != "user" or e.get("isMeta"):
                        continue
                    c = e["message"]["content"]
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    continue
                return c if isinstance(c, str) else text_of(c)
    except OSError:
        pass
    return ""


def pane_tokens(repos, lo, hi):
    """({repo name: tokens}, {"conversations", "eureka_conversations_left_out"}) of the interactive conversations in
    the project folders of `repos` [(name, path)]; a message id counts once."""
    out, seen, folders = collections.Counter(), set(), set()
    n = collections.Counter(conversations=0, eureka_conversations_left_out=0)
    for name, path in sorted(repos):
        folder = str(termctx.project_dir(path, jobscan.config_dir()))
        if folder in folders:
            continue
        folders.add(folder)
        out[name] += 0
        for main in sorted(glob.glob(os.path.join(glob.escape(folder), "*.jsonl"))):
            if termctx.entrypoint(main) != "cli":
                continue
            eureka = first_words(main).startswith(EUREKA_FIRST)
            got = 0
            for p in [main] + glob.glob(os.path.join(glob.escape(main[:-len(".jsonl")]), "subagents", "**", "*.jsonl"),
                                        recursive=True):
                try:
                    if os.path.getmtime(p) < lo:        # nothing in it is as late as the window
                        continue
                except OSError:
                    continue
                rec = jobscan.scan(p)
                for mid, v in (rec.msgs.items() if rec else ()):
                    if v[6] is not None and lo <= v[6] <= hi and mid not in seen:
                        seen.add(mid)
                        got += sum(v[2])
            if got:
                n["eureka_conversations_left_out" if eureka else "conversations"] += 1
                if not eureka:
                    out[name] += got
    return out, dict(n)


def per_task(tokens, done, label=str):
    """Tokens and landed tasks per `label(repository)`."""
    count = collections.Counter(label(repo_of(d)) for d, _ in done.values())
    pooled = collections.Counter()
    for r, t in tokens.items():
        pooled[label(r)] += t
    tokens = pooled
    row = lambda t, c: {"tokens": t, "merged_tasks": c, "tokens_per_task": round(t / c) if c else None}  # noqa: E731
    repos = {r: row(tokens.get(r, 0), count.get(r, 0)) for r in sorted(set(tokens) | set(count))
             if tokens.get(r) or count.get(r)}
    return {"repos": repos, "total": row(sum(tokens.values()), len(done))}


# --- 2: minutes from `task new` to landed -------------------------------------------------------------
def p90(xs):
    """Nearest rank: the smallest value that 90 % of `xs` do not exceed."""
    return sorted(xs)[max(0, math.ceil(0.9 * len(xs)) - 1)]


def minutes(done, label=str):
    by = collections.defaultdict(list)
    for d, at in done.values():
        start = num(d.get("created_ts")) or when(d.get("created"))
        if implementation(d) and start is not None:
            by[label(repo_of(d))].append((at - start) / 60.0)
    return {r: {"tasks": len(v), "median_min": round(statistics.median(v), 1), "p90_min": round(p90(v), 1)}
            for r, v in sorted(by.items())}


# --- 3: context of finished worker jobs ---------------------------------------------------------------
def context(job_list, found, lo, hi):
    """Shares of finished builder / reviewer / small jobs whose context (`usage.ctx`) is above the marks."""
    tally = collections.defaultdict(collections.Counter)
    for j in job_list:
        m = j.meta
        ended, d = num(m.get("ended_ts")), found.get(m.get("task"))
        if d is None or ended is None or not lo <= ended <= hi:
            continue
        role = rulepack.task_node(d)
        ctx = (jobtokens.of_job(j) or {}).get("ctx") or 0
        haiku = "haiku" in str(m.get("model") or d.get("model") or "").lower()
        for key in (role, "all"):
            c = tally[key]
            if not ctx:
                c["unmeasured"] += 1
                continue
            c["jobs"] += 1
            c["above_150k"] += ctx > (CTX_HIGH_HAIKU if haiku else CTX_HIGH)
            c["above_200k"] += ctx > CTX_VERY_HIGH
    return {k: {"jobs": c["jobs"], "unmeasured": c["unmeasured"], "above_150k": c["above_150k"],
                "above_200k": c["above_200k"], "share_above_150k": share(c["above_150k"], c["jobs"]),
                "share_above_200k": share(c["above_200k"], c["jobs"])} for k, c in sorted(tally.items())}


def share(n, of):
    return round(n / of, 4) if of else None


# --- 4: refused worker tool calls ---------------------------------------------------------------------
def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict)) if isinstance(content, list) else ""


def reason(text):
    """A refusal's first line without what varies and what may name a path."""
    line = HOOK_ERROR.sub("", text.strip()).split("\n")[0]
    line = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`", "'…'", line)
    line = re.sub(r"(?:~|\$HOME)?(?:/[\w.@%+-]+){2,}/?|~/[\w./@%+-]*", "<path>", line)
    return line[:100].strip()


def public_reason(line):
    return next((label for start, label in PUBLIC_REASONS if line.startswith(start)), WITHHELD)


def session_calls(path, lo, hi, seen):
    """{tool use id: None, or (kind, reason) when refused} of one session file, the calls inside the window."""
    calls, errors, denied, listed, notices = {}, {}, {}, set(), []
    named = webusage._name_ts(os.path.basename(path))
    try:
        with open(path, "rb") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(e, dict):
                    continue
                kind, sub = e.get("type"), e.get("subtype")
                msg = e.get("message") if isinstance(e.get("message"), dict) else {}
                blocks = [b for b in msg.get("content") if isinstance(b, dict)] \
                    if isinstance(msg.get("content"), list) else []
                if kind == "assistant":
                    at = when(e.get("written_at") or e.get("timestamp")) or named
                    for b in blocks:
                        i = b.get("id")
                        if b.get("type") == "tool_use" and i and i not in seen and at is not None and lo <= at <= hi:
                            seen.add(i)
                            calls[i] = None
                elif kind == "user":
                    for b in blocks:
                        if b.get("type") == "tool_result" and b.get("is_error"):
                            errors[b.get("tool_use_id")] = text_of(b.get("content"))
                elif kind == "system" and sub == "permission_denied":
                    denied[e.get("tool_use_id")] = (str(e.get("decision_reason_type") or ""), str(e.get("message") or ""))
                elif kind == "system" and sub == "informational":
                    got = GUARD_NOTICE.search(str(e.get("content") or ""))
                    if got:
                        notices.append(got.group(1).strip()[:80])
                elif kind == "result" and isinstance(e.get("permission_denials"), list):
                    listed.update(x.get("tool_use_id") for x in e["permission_denials"] if isinstance(x, dict))
    except OSError:
        return {}
    for i in calls:
        calls[i] = refusal(errors.get(i), denied.get(i), i in listed, notices)
    return calls


def refusal(error, denied, listed, notices):
    """(kind, reason) of one call: `error` its error result, `denied` its (decision type, message) event, `listed` in the
    session's `permission_denials`; None when it was not refused (a command that only failed)."""
    text = (error or (denied or ("", ""))[1]).strip()
    how = (denied or ("", ""))[0].lower()
    bare = HOOK_ERROR.sub("", text)
    guard = any(bare.startswith(n) for n in notices if n)
    if guard or how == "hook" or HOOK_ERROR.match(text):
        kind = "beacon hook" if guard or "beacon" in text.lower() else "other hook"
    elif how == "rule" or "blocked by a deny rule" in text or re.search(r"^Permission to use .* has been denied", text, re.DOTALL):
        kind = "deny rule"
    elif how in ("classifier", "mode", "automode") or "auto mode classifier" in text[:300]:
        kind = "auto mode"
    elif error and "Read-only file system" in error:
        kind = "box"
    elif denied or (listed and error):
        kind = "other denial"
    else:
        return None
    return kind, reason(text)


def refusals(runs, lo, hi, label=str):
    seen, total, sessions = set(), 0, 0
    kinds, why = collections.Counter(), collections.Counter()
    for run in sorted(runs):
        for name in jobtokens.session_names(run):
            path = os.path.join(run, "sessions", name)
            try:
                if os.path.getmtime(path) < lo:
                    continue
            except OSError:
                continue
            calls = session_calls(path, lo, hi, seen)
            sessions += bool(calls)
            total += len(calls)
            for r in filter(None, calls.values()):
                kinds[r[0]] += 1
                why[r[0], label(r[1])] += 1
    n = sum(kinds.values())
    return {"sessions": sessions, "tool_calls": total, "refused": n, "share_refused": share(n, total),
            "by_beacon_hook": kinds["beacon hook"], "share_by_beacon_hook": share(kinds["beacon hook"], total),
            "by_kind": dict(sorted(kinds.items())),
            "top_reasons": [{"kind": k, "reason": r, "count": c} for (k, r), c in
                            sorted(why.items(), key=lambda x: (-x[1], x[0]))[:REASONS_SHOWN]]}


# --- 5: REQs -----------------------------------------------------------------------------------------
def reqs_per_plan(found, reqs, lo, hi):
    """Product plans (not the factory's own repositories) made in the window or with a task made in it."""
    out = []
    inside = lambda d: lo <= (num(d.get("created_ts")) or when(d.get("created")) or 0) <= hi  # noqa: E731
    for pid, p in sorted(found.items()):
        if p.get("mode") != "plan" or repo_of(p) in OWN_REPOS + (None,):
            continue
        ids = set(plan_links.ids(p.get("links"))) | {i for i, d in found.items() if d.get("plan") == pid}
        work = [found[i] for i in ids if i in found and found[i].get("mode") != "plan" and not found[i].get("review_of")]
        if not (inside(p) or any(map(inside, work))):
            continue
        linked = {d["req"] for d in work if d.get("req")} | {r["id"] for r in reqs if r.get("plan") == pid}
        out.append({"plan": pid, "repo": repo_of(p), "tasks": len(work), "reqs": len(linked)})
    return out


def plan_counts(plans):
    """`reqs_per_plan` without ids and repositories."""
    rows = [{"tasks": p["tasks"], "reqs": p["reqs"]} for p in plans]
    return {"plans": len(rows), "tasks": sum(p["tasks"] for p in rows), "reqs": sum(p["reqs"] for p in rows),
            "plans_without_req": sum(not p["reqs"] for p in rows),
            "per_plan": sorted(rows, key=lambda p: (-p["tasks"], -p["reqs"]))}


def measuring(found, spec, lo, hi, label=str):
    """Tasks made in the window whose title or spec (`spec(task id)`) has a word of `MEASURE_WORDS`."""
    by = collections.defaultdict(collections.Counter)
    for tid, d in found.items():
        at = num(d.get("created_ts")) or when(d.get("created"))
        if d.get("mode") == "plan" or d.get("review_of") or not repo_of(d) or at is None or not lo <= at <= hi:
            continue
        c = by[label(repo_of(d))]
        title = bool(MEASURE.search(str(d.get("title") or "")))
        hit = title or bool(MEASURE.search(spec(tid)))
        c["tasks"] += 1
        c["measuring"] += hit
        c["measuring_no_req"] += hit and not d.get("req")
        c["measuring_in_title_no_req"] += title and not d.get("req")
    return {r: {k: c[k] for k in ("tasks", "measuring", "measuring_no_req", "measuring_in_title_no_req")}
            for r, c in sorted(by.items())}


def kinds(found, lo, hi, label=str):
    """Tasks made in the window per kind (`task new --kind`), reviews too; "none": made before tasks had one."""
    by = collections.defaultdict(collections.Counter)
    for d in found.values():
        at = num(d.get("created_ts")) or when(d.get("created"))
        if d.get("mode") != "plan" and repo_of(d) and at is not None and lo <= at <= hi:
            by[label(repo_of(d))][task_kinds.of(d) or "none"] += 1
    return {r: dict(sorted(c.items())) for r, c in sorted(by.items())}


# --- all ----------------------------------------------------------------------------------------------
def numbers(lo, hi, public=False):
    label = public_name if public else str
    found = {t.id: t.data for t in tasks.all_tasks()}
    reqs, job_list = all_reqs(), jobs.all_jobs()
    done, unmerged = landed(found, lo, hi)
    paths = {(repo_of(d), d["repo"]) for d in found.values() if repo_of(d)}
    paths |= {(termlaunch.repo_name(r["repo"]), r["repo"]) for r in reqs if isinstance(r.get("repo"), str) and r["repo"]}
    tokens, conversations = pane_tokens(paths, lo, hi)
    runs = {j.meta.get("beacon_run") for j in job_list} | {d.get("beacon_run") for d in found.values()}
    one = dict(per_task(tokens, done, label), **conversations)
    plans = reqs_per_plan(found, reqs, lo, hi)
    return {"window": {"from": iso(lo), "to": iso(hi)},
            "pane_tokens_per_merged_task": one,
            "minutes_new_to_merged": {"repos": minutes(done, label), "done_without_merge_left_out": unmerged},
            "worker_context": context(job_list, found, lo, hi),
            "refused_tool_calls": refusals({r for r in runs if isinstance(r, str) and r}, lo, hi,
                                           public_reason if public else str),
            "reqs": {"product_plans": plan_counts(plans) if public else plans,
                     "measuring_tasks": measuring(found, lambda i: tasks.Task(config.tasks_dir() / i).read("spec.md"),
                                                  lo, hi, label),
                     "words": list(MEASURE_WORDS), "tasks_per_kind": kinds(found, lo, hi, label)}}


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M%z", time.localtime(ts))


def show(n, depth=0):
    for k, v in n.items():
        pad = "  " * depth
        if isinstance(v, dict):
            print(f"{pad}{k}:")
            show(v, depth + 1)
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            print(f"{pad}{k}:")
            for row in v:
                print(f"{pad}  " + "  ".join(f"{a}={b}" for a, b in row.items()))
        else:
            print(f"{pad}{k}: {', '.join(v) if isinstance(v, list) else v}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="The five baseline numbers, read from ccbridge's records.")
    ap.add_argument("--days", type=float, default=7.0, help="length of the window (default 7)")
    ap.add_argument("--end", help="its end, local time, as 2026-12-31T18:00 (default: now)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--public", action="store_true", help="name only ccbridge's own repositories; no plan ids")
    a = ap.parse_args(argv)
    hi = time.time() if a.end is None else when(a.end)
    if hi is None or not 0 < a.days < 3660:
        ap.error("--end is a time like 2026-12-31T18:00; --days is above 0")
    out = numbers(hi - a.days * 86400, hi, a.public)
    if a.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
    else:
        show(out)


if __name__ == "__main__":
    main()
