# -*- coding: utf-8 -*-
"""Short command outputs for an orchestrator or Eureka pane: text filters over today's output; `--full` gives today's.
Panes only, by process ancestry (`cli_rules.caller`); an app chat, Ve's shell, the Overview pane and a worker keep
today's. A line a filter does not know is kept, and the last line says what was left out. Standard library only."""
import re

BUDGET = 800            # characters: optional lines fill up to this; lines that need action are never dropped
TASK_ID = re.compile(r"(?<![\w/.-])(t\d{4}-\d{6})-[a-z0-9-]*[a-z0-9](?![\w/-])")
NOTHING = "  no open questions, nothing to verify"
IDEAS = re.compile(r"\d+ idea\(s\) ")
DIGEST_HEAD = ("project ", "cwd ", "tokens", "local", "resumes job", "brief: ", "activity: ", "files edited", "API retries")
INFO = ("repo ", "run ", "run board:", "holds nothing", "access ", "browser ", "billing ", "links ", "tokens")


def on(args) -> bool:
    """Is the short form what this caller gets? Never raises: in doubt, today's output."""
    if getattr(args, "full", False) is True or getattr(args, "json", False):
        return False
    try:
        from . import cli_rules
        who = cli_rules.caller()
        return bool(who) and who[0] != "app"
    except Exception:  # noqa: BLE001 - fail to the whole output
        return False


def ids(text, known=()):
    """Task ids cut to their time stamp (`tasks.resolve` takes a prefix), only where no second task in `known` shares it."""
    if known is None:
        return text

    def cut(m):
        return m.group(0) if sum(k.startswith(m.group(1)) for k in known) > 1 else m.group(1)
    return TASK_ID.sub(cut, text)


def known_ids():
    """Every task's id, for `ids`; None when they cannot be read (then nothing is cut)."""
    try:
        from . import tasks
        return [t.id for t in tasks.all_tasks()]
    except Exception:  # noqa: BLE001 - a whole id is always right
        return None


def clip(line, n):
    return line if len(line) <= n else line[:n - 1].rstrip() + "…"


def fit(must, more, left, command, budget=BUDGET):
    """`must` whole, then `more` while they fit; `left` lines are already gone. -> text, with the pointer if any."""
    out, size = list(must), sum(len(x) + 1 for x in must)
    for i, line in enumerate(more):
        if size + len(line) + 1 > budget:
            left += len(more) - i
            break
        out.append(line)
        size += len(line) + 1
    if left:
        out.append(f"({left} line(s) left out: `{command} --full`)")
    return "\n".join(out)


def task_show(doc, ref, spec_lines=None, tail=None):
    """`task show`: `doc` {"head", "end", "spec", "decisions", "progress"}. The spec and longer tails only when asked."""
    head = doc["head"].splitlines()
    top = 2 if head[:1] and head[0].startswith("(a copy ") else 1      # the box's age line, then `TASK`
    # of the jobs the last one, and each with lines of its own under it (its ideas): these say nothing without their job
    jobs = [i for i, x in enumerate(head) if x.startswith("  job ")]
    gone = {i for i in jobs[:-1] if not head[i + 1].startswith("    ")}
    kept = [x for i, x in enumerate(head) if i >= top and i not in gone and not x.startswith(INFO)]
    end = doc["end"].strip("\n").splitlines()
    need = [x for x in end if x.startswith("NEEDS YOU:")]
    title = "task " + "".join(head[top - 1:top]).partition(" ")[2].partition(" ")[0] + " · "
    at = next((i for i, x in enumerate(end) if x.startswith(title)), None)     # the header only, never a question's line
    rest = [x for i, x in enumerate(end) if i != at and x not in need and x != NOTHING]
    must = head[:top] + need + rest + kept
    left = len(head) - top - len(kept)
    more = []
    if spec_lines is not None:
        must += ["SPEC (head):"] + doc["spec"].splitlines()[:spec_lines]
    else:
        left += len(doc["spec"].splitlines())
    for name, key in (("DECISIONS", "decisions"), ("PROGRESS", "progress")):
        lines = [x for x in doc[key].splitlines() if x.strip()]
        if tail is not None:
            must += [f"{name} (tail):"] + lines[-tail:] if tail else []
            continue
        last = lines[-3:]
        left += len(lines) - len(last)
        more += [f"{name} (tail):"] + [clip(x, 160) for x in last] if last else []
    return ids(fit(must, more, left, f"ccbridge task show {ref}"), known_ids())


def board(text, own, known=()):
    """`board` / `tick`: what needs the orchestrator first, then the rows of the tasks in `own`, one count for the rest."""
    lines = text.split("\n")
    at = next((i for i, x in enumerate(lines) if x.startswith(("NEEDS YOU (", "Nothing needs the orchestrator"))), None)
    if at is None:
        return ids(text, known)
    end = next((i for i in range(at, len(lines)) if not lines[i]), len(lines))
    head, needs, after = lines[:at], lines[at:end], [x for x in lines[end:] if x]
    mine, top, others = [], [], 0
    for line in head:
        m = re.search(r"t\d{4}-\d{6}-[a-z0-9-]+", line) if line.startswith("  ") else None
        if not m:
            top += [line] if line else []
        elif m.group(0) in own:
            parts = [p for p in " ".join(line.split()).split(" · ")
                     if not re.match(r"(ctx |model |q0 v0 p0$|API$|prio |[\d.]+[kM]? (tok|in\b))", p)]
            mine.append("  " + " · ".join(parts))
        else:
            others += 1
    if others:
        after.append(f"  {others} other task(s) not shown: `ccbridge board --all`")
    return ids(fit(top + needs + after, mine, 0, "ccbridge board"), known)


def quiet(text):
    """One task's `questions` text with nothing open: its header and `NOTHING`."""
    return text.split("\n")[1:] == [NOTHING]


def message(head, text, msgid):
    """One inbox message, whole unless clearly longer than `orch msg` accepts (only ccbridge's own texts are): then its
    lines and sentences up to that limit, every later line that asks something, and where the whole is."""
    from .orch_comm import TEXT_MAX
    if len(text) <= TEXT_MAX * 3 // 2:
        return head + "\n  " + "\n  ".join(text.splitlines() or [""])
    ends = [m.end() for m in re.finditer(r"\n|[.!?](?=\s)", text[:TEXT_MAX + 1])]
    start = text[:ends[-1] if ends else TEXT_MAX].rstrip()
    asked = [x.strip() for x in text[len(start):].splitlines() if "?" in x]
    return (head + "\n  " + "\n  ".join(start.splitlines() + ["…"] + asked)
            + f"\n  (cut: `ccbridge orch thread {msgid}`)")


def req_show(d, label, sleep, used):
    """`req show` from its document: the question, what was decided, what is open and where it stands."""
    out = [f"{d['id']} {d['state']} · {d['kind']}{' (fast)' if d.get('fast') else ''} · {d['repo']}"] + ([sleep] if sleep else [])
    out += [f"{k}: {d[k]}" for k in ("question", "decision", "verdict", "default", "owner") if d.get(k)]
    out.append(used)
    out += [f"{k}: " + ", ".join(d[k]) for k in ("blocks", "tasks") if d.get(k)]
    out += [f"open question {i}: {q.get('question')}" for i, q in enumerate(d.get("input") or [], 1) if not q.get("answer")]
    ack = d.get("ack")
    out.append(f"ack: {ack.get('task') or 'none'}: {ack.get('why')}" if ack else label)
    out += [clip(f"last: {h.get('at')} {h.get('bg') or h.get('to')} {h.get('why') or ''}".rstrip(), 200)
            for h in (d.get("history") or [])[-1:]]
    out += [f"dir: {d['dir']}", f"(plan, answers and history: `ccbridge req show {d['id']} --full`)"]
    return "\n".join(x for x in out if x)


def digest(text, ref):
    """`digest` of a job: how it ended, what went wrong, what waits, and the start of its final message."""
    lines = text.split("\n")
    must, more, part, sessions, events, block = lines[:1], [], "", [], [], False
    for line in lines[1:]:
        if block and line.startswith("  "):
            must.append(line)
            continue
        block = bool(IDEAS.match(line))     # the worker's ideas may follow any section, also the final message
        if block:
            must.append(line)
        elif line.startswith(("TIMELINE:", "LEDGER (", "LATEST SESSION", "FINAL MESSAGE:", "REPORT.md (", "stderr (")):
            part = line
            if line.startswith("REPORT.md ("):
                must.append(clip(line.rstrip(":"), 200))
        elif line.startswith(("USAGE LIMIT", "runner error", "permission denials", "tool errors:")):
            must.append(clip(line, 200))
            block = line.startswith("tool errors:")     # the last errors, indented, name what failed
        elif line.startswith("  session "):
            sessions.append(clip(line, 200))
        elif line.startswith(("  end:", "  wait:", "  warning:")):
            events.append(clip(line, 200))
        elif part.startswith("LEDGER") and re.search(r"(?i)pending|question|candidate|blocked|waiting|proposed", line):
            must.append(clip(line, 200))
        elif part.startswith("stderr") and line.strip():
            must.append(clip(line, 200))
        elif "FINAL MESSAGE" in part and line.strip():
            more.append(clip(line, 200))
        elif not part and line.strip() and not line.startswith((" ",) + DIGEST_HEAD):
            must.append(line)               # a head line this filter does not know, with its indented lines
            block = True
    # every warning (it asks for action, whatever ends the run after it) and the last event
    must[1:1] = sessions[-1:] + [x for i, x in enumerate(events) if i == len(events) - 1 or x.startswith("  warning:")]
    more = ["final message:"] + more if more else []
    return ids(fit(must, more, len(lines) - len(must) - max(0, len(more) - 1), f"ccbridge digest {ref}"), known_ids())


def merge_status(text):
    """`merge status`: the queue, its running batch and what failed stay; merged and passed lines are counted."""
    out, done, passed = [], 0, 0
    for line in text.split("\n"):
        if re.match(r"  \S+(?: \S+)? \S+: merge_done:", line) and "WARNING" not in line:     # merged, not closed
            done += 1
        elif line.startswith(("  outside the box: passed", "  log: ")):
            passed += 1
        else:
            out.append(line)
    if done:
        out.append(f"  {done} merged")
    known = known_ids()
    return fit([ids(x, known) for x in out], [], done + passed, "ccbridge merge status")
