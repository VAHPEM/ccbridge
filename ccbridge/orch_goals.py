# -*- coding: utf-8 -*-
"""Goal briefs: the brainstorm between Ve and the Factory ends in a locked brief (docs/design/EUREKA.md).

A goal is drafting (notes: Ve's answers verbatim; the brief replaced as it grows), then locked once the brief has
every section and each Coverage category is Clear or Partial; a locked goal's brief and clarifications are read-only
(0444). `goal new --supersedes G` marks G superseded. Files are written only through `eureka_store`."""
import os
import re
import time

from . import askq_phase, eureka_store as store, jobs, orch_ident, repoid, repoid_now
from .orch_base import OrchestratorError

BRIEF_SECTIONS = ("Problem", "Users", "Success criteria", "Scope", "Constraints", "Budget",
                  "Risks and open assumptions", "Coverage", "Exit")
EXITS = ("research", "build")   # research: Eureka finds the solution (discovery REQs); build: straight to the Factory
COVERAGE = ("functional scope", "data", "interaction and UX", "non-functional", "integration", "success measurement")
COVERAGE_LEVELS = ("Clear", "Partial", "Missing")
_HEAD = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
# A testable success line (exit build, F03): "SHALL" (upper case, requirement style) AND a measurable part: a number
# ("p95 SHALL stay under 2 s"), a comparison (a standalone <, >, <=, >=, ≤, ≥, == or a word form: at least / at most /
# no more than / less than / more than / fewer than / within / exactly), or a named check / test (a `code span`, or
# the word test(s) / check(s) / pytest naming what decides it).
_SHALL = re.compile(r"\bSHALL\b")
_MEASURE = re.compile(r"\d|(?<![-=<>])(<=?|>=?|==)(?![-=<>])|[≤≥]|`[^`\n]+`|\b(at least|at most|no more than|"
                      r"less than|more than|fewer than|within|exactly|tests?|checks?|pytest)\b", re.I)


def _sections(text):
    """{casefolded heading: body text} for every markdown heading (the first of a name wins). A section's body runs
    to the next heading of the same or a higher level: deeper headings' text belongs to it (F04: "## Scope" with
    "### In scope" / "### Out of scope" is filled); heading lines themselves are not body text."""
    rows = [(_HEAD.match(line), line) for line in (text or "").splitlines()]
    out = {}
    for i, (m, _line) in enumerate(rows):
        if not m:
            continue
        level, body = len(m.group(1)), []
        for m2, line in rows[i + 1:]:
            if m2 and len(m2.group(1)) <= level:
                break
            if not m2:
                body.append(line)
        out.setdefault(m.group(2).strip().casefold(), "\n".join(body))
    return out


def _level(line, category):
    """The Coverage level a line gives `category` ("- data: Clear", "| data | Partial |"), "" when the line does not
    name it, None when it names it without a level."""
    s = line.strip().lstrip("-*+|").strip().strip("*_`").casefold()
    cat = category.casefold()
    if not s.startswith(cat):
        return ""
    rest = s[len(cat):]
    if rest and rest[0].isalnum():          # "data" must not match "database ..."
        return ""
    words = re.findall(r"[a-z]+", rest)
    for w in words:
        for lvl in COVERAGE_LEVELS:
            if w == lvl.casefold():
                return lvl
    return None


def testable(line) -> bool:
    """A success-criteria line a check can decide: it says SHALL (upper case) and holds a measurable part: a digit, a
    standalone comparison (<, >, <=, >=, ==, ≤, ≥; not "->" / "=>"), a word comparison (at least, at most, no more
    than, less than, more than, fewer than, within, exactly), or a named check / test (a `code span`, or the word
    test / tests / check / checks / pytest). "Version 2 is Ve's favourite" (no SHALL) and "it SHALL feel faster" (no
    measurable part) are not testable; "p95 SHALL stay under 2 s" and "it SHALL pass `make check`" are."""
    return bool(_SHALL.search(line) and _MEASURE.search(line))


def brief_exit(text):
    """The exit the brief's `## Exit` section names ("research" | "build"), None when it names none or both."""
    body = _sections(text).get("exit") or ""
    named = {w for w in re.findall(r"[a-z]+", body.casefold()) if w in EXITS}
    return named.pop() if len(named) == 1 else None


def brief_problems(text, exit=None) -> list:
    """Pure: what keeps the brief from being locked; [] = lockable. Every `BRIEF_SECTIONS` heading present and not
    empty; in Coverage, each `COVERAGE` category on a line with a level, none Missing; `## Exit` names exactly one of
    `EXITS` (the lock's `exit` when given); exit build: at least one `testable` line in Success criteria."""
    secs = _sections(text)
    probs = []
    for name in BRIEF_SECTIONS:
        body = secs.get(name.casefold())
        if body is None:
            probs.append(f"missing section: {name}")
        elif not body.strip():
            probs.append(f"empty section: {name}")
    if secs.get("exit", "").strip():
        named = brief_exit(text)
        if named is None:
            probs.append("Exit: name exactly one of " + " | ".join(EXITS))
        elif exit and named != exit:
            probs.append(f"Exit: the brief says {named}, the lock says {exit}")
    if (exit or brief_exit(text)) == "build" and secs.get("success criteria", "").strip() and not any(
            testable(ln) for ln in secs["success criteria"].splitlines()):
        probs.append("Success criteria: exit build needs a testable line (SHALL plus a number, a comparison or a "
                     "named check / test, e.g. 'p95 SHALL be < 2 s')")
    cov = secs.get("coverage")
    if cov is None:
        return probs
    lines = cov.splitlines()
    for cat in COVERAGE:
        found = [lv for lv in (_level(ln, cat) for ln in lines) if lv != ""]
        if not found:
            probs.append(f"Coverage: {cat} absent")
        elif found[0] is None:
            probs.append(f"Coverage: {cat} has no level ({' | '.join(COVERAGE_LEVELS)})")
        elif found[0] == "Missing":
            probs.append(f"Coverage: {cat} is Missing")
    return probs


def _repo(repo):
    real = os.path.realpath(os.path.expanduser(repo or ""))
    if not repo or not os.path.isdir(real) or not os.path.exists(os.path.join(real, ".git")):
        raise OrchestratorError(f"not a git repository: {repo}")
    return repoid.main(real)            # goals and REQs belong to the repository: its first clone stands for all


def _drafting(gid, d, what):
    if d.get("state") != "drafting":
        raise OrchestratorError(f"refused: {gid} is {d.get('state')}; {what} only while drafting")


def _supersedable(gid, d, real):
    """`goal new --supersedes G`: G is a goal of the same repo (F05) not yet superseded."""
    if repoid_now.of(d) != real:
        raise OrchestratorError(f"refused: {gid} is a goal of {d.get('repo')}, not of {real}: a goal supersedes only "
                                "a goal of its own repo")
    if d.get("state") == "superseded":
        raise OrchestratorError(f"refused: {gid} is already superseded by {d.get('superseded_by')}")


def goal_new(cfg, repo, title, supersedes=None):
    """-> (goal.json, lines). `supersedes`: an existing goal not yet superseded; it becomes superseded."""
    real = _repo(repo)
    title = " ".join((title or "").split())
    if not title:
        raise OrchestratorError("a goal needs a title")
    old = store.resolve_goal(supersedes) if supersedes else None
    if old:
        _supersedable(old, store.read_goal(old), real)
    lines = []
    try:
        owner = orch_ident.owner_now()          # its pane settles it with dialogs (`askq_file.phase`)
    except Exception:  # noqa: BLE001 - `ps` failed: the goal still gets made
        owner = orch_ident.nobody()
    with store.together():
        gid = store.next_id("goal")
        if old:
            def mark(d):
                _supersedable(old, d, real)
                d.update(state="superseded", superseded_by=gid)
            store.update_goal(old, mark)
            lines.append(f"{old} superseded by {gid}")
        doc = {"id": gid, "repo": real, "title": title, "owner": owner, "state": "drafting", "created": jobs.now_iso(),
               "created_ts": time.time(), "locked_at": None, "approved_by": None, "approval_words": None, "brief_sha256": None,
               "supersedes": old, "superseded_by": None, "notes": 0, "exit": None}
        store.create_goal(doc)
    askq_phase.refresh(made=owner)
    return doc, [f"goal {gid} created (drafting) · dir {store.goal_dir(gid)}"] + lines


def goal_note(goal_id, question, answer) -> int:
    """Append one Q/A (Ve's answer verbatim) to clarifications.md; -> the number of Q/A after it."""
    gid = store.resolve_goal(goal_id)
    if not (question or "").strip() or not (answer or "").strip():
        raise OrchestratorError("a note needs a question and Ve's answer (not empty)")

    def change(d):
        _drafting(gid, d, "notes")
        store.add_text(gid, "clarifications.md", f"## {jobs.now_iso()}\n**Q:** {question}\n**A (Ve, verbatim):** {answer}\n")
        d["notes"] = int(d.get("notes") or 0) + 1
    return store.update_goal(gid, change)["notes"]


def goal_brief(goal_id, text) -> str:
    """Replace brief.md while drafting; -> its sha256."""
    gid = store.resolve_goal(goal_id)
    if not (text or "").strip():
        raise OrchestratorError("the brief is empty")

    def change(d):
        _drafting(gid, d, "the brief changes")
        store.put_text(gid, "brief.md", text)
    store.update_goal(gid, change)
    return store.sha256_text(text)


def goal_lock(goal_id, approved_by, words, exit=None) -> dict:
    """Lock a drafting goal whose brief has no `brief_problems` for `exit` (research | build, required);
    brief.md and clarifications.md become 0444."""
    gid = store.resolve_goal(goal_id)
    if exit not in EXITS:
        raise OrchestratorError("--exit: research (Eureka looks for the solution) or build (straight to the Factory)")
    if approved_by != "ve":
        raise OrchestratorError("only Ve approves a brief (--approved-by ve)")
    words = (words or "").strip()
    if not words:
        raise OrchestratorError("--words: Ve's approval, in his words")

    def lock():
        store.lock_text(gid, "brief.md")
        store.lock_text(gid, "clarifications.md")

    def change(d):
        if d.get("state") == "locked":
            raise OrchestratorError(f"refused: {gid} is already locked (brief sha256 {d.get('brief_sha256')})")
        _drafting(gid, d, "locking")
        data = store.text(gid, "brief.md")
        if data is None:
            raise OrchestratorError(f"refused: {gid} has no brief yet (`ccbridge goal brief {gid} --file F`)")
        text = store.plain(data)
        probs = brief_problems(text, exit)
        if probs:
            raise OrchestratorError(f"refused: the brief of {gid} cannot be locked: " + "; ".join(probs))
        d.update(state="locked", locked_at=jobs.now_iso(), approved_by="ve", approval_words=words,
                 brief_sha256=store.sha256_text(text), exit=exit)
        if store.on():          # state and locks are one transaction
            lock()
    d = store.update_goal(gid, change)
    if not store.on():
        lock()                  # after the state is written: no write passes `_drafting` now
    askq_phase.refresh()
    return d


def goal_show(goal_id) -> dict:
    gid = store.resolve_goal(goal_id)
    d = dict(store.read_goal(gid))
    gd = store.goal_dir(gid)
    d["dir"] = str(gd)
    d["brief_path"] = None if store.text(gid, "brief.md") is None else store.where(gid, "brief.md")
    d["clarifications"] = int(d.get("notes") or 0)
    d["reqs"] = [r["id"] for r in store.all_reqs() if r.get("goal") == gid]
    return d


def goal_list(repo=None) -> list:
    want = repoid.main(os.path.expanduser(repo)) if repo else None
    return [g for g in store.all_goals() if want is None or repoid_now.of(g) == want]
