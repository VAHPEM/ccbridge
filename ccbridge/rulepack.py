# -*- coding: utf-8 -*-
"""Rule packs: each role ("node") gets only its own rules, a step's rules come with that step's command (`cli_rules`).

Source: `orchestrator_rules/src/NN-<topic>.md`, read at every use, in file order. A file is a list of blocks:

    ## <id>                        kebab-case, unique over all files
    nodes: orchestrator, app       one or more of NODES
    step: always                   or one of STEPS
    <the text, until the next line that starts with "## ">

Text before the first block is for people. `pack(node)`: its `always` blocks, texts only (the header lines are left out),
one empty line between two; `card(node, step)`: its blocks of that step; "" when there are none. A faulty block (or a
file that cannot be read) is skipped there and named by `check()` and doctor: a mistake in a text never stops a pane, a
worker or a command. **The switch**: a node without a pack (`src/` absent, empty, or nothing valid in it for that
node) gets the old texts, exactly as before. Same files, same bytes (prompt cache). Standard library only."""
import re

NODES = ("orchestrator", "app", "builder", "small", "reviewer", "eureka", "reader")
ALWAYS = "always"
STEPS = ("plan", "spec", "supervise", "questions", "verify", "review", "merge", "merge-trouble", "push", "report", "lab",
         "req", "req-done", "brainstorm", "messages", "recover", "browser", "rename", "pause", "bugfix")
PACK_MAX = {"orchestrator": 6000, "app": 7000, "builder": 2200, "small": 1500, "reviewer": 4000, "eureka": 5000,
            "reader": 2500}
CARD_MAX = 2500
NO_CARDS = ("small", "reviewer", "reader")
SAME_MIN = 30                   # characters: a shorter sentence may stand in two blocks ("Never push.")
_FILE = re.compile(r"\d\d-[a-z0-9][a-z0-9-]*\.md")
_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_FIELD = re.compile(r"(nodes|step):(.*)")
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+|\n\s*\n|\n\s*(?=[-*|] |\d+[.)] )")


def src():
    from . import termlaunch
    return termlaunch.RULES_DIR / "src"


def files():
    """The Markdown files of `src/`, by name; [] when it is absent or empty."""
    try:
        return sorted(p for p in src().iterdir() if p.suffix == ".md")
    except OSError:
        return []


def present():
    return bool(files())


def _parse(name, text):
    """(blocks, faults) of one file; a block: {"id", "nodes", "step", "text", "file", "line"}."""
    good, faults, lines = [], [], text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("## ")]
    for at, end in zip(starts, starts[1:] + [len(lines)]):
        bid, i, field, why = lines[at][3:].strip(), at + 1, {}, []
        while i < end and _FIELD.match(lines[i]):
            key, value = _FIELD.match(lines[i]).groups()
            why += [f"two `{key}:` lines"] if key in field else []
            field[key] = value.strip()
            i += 1
        nodes = [n.strip() for n in field.get("nodes", "").split(",") if n.strip()]
        step, body = field.get("step", ""), "\n".join(lines[i:end]).strip()
        why += [] if _ID.fullmatch(bid) else ["the id is not kebab-case"]
        why += [f"unknown node {n!r}" for n in nodes if n not in NODES] or ([] if nodes else ["no `nodes:` line"])
        why += [] if step == ALWAYS or step in STEPS else [f"unknown step {step!r}" if step else "no `step:` line"]
        why += [] if body else ["no text"]
        if why:
            faults.append(f"{name}:{at + 1}: block {bid!r}: {', '.join(why)}: skipped")
        else:
            good.append({"id": bid, "nodes": list(dict.fromkeys(nodes)), "step": step, "text": body, "file": name,
                         "line": at + 1})
    return good, faults


def _scan():
    """(blocks that count, faults that skip a block or a file)."""
    out, faults, seen = [], [], {}
    for path in files():
        if not _FILE.fullmatch(path.name):
            faults.append(f"{path.name}: the name is not NN-<topic>.md: skipped")
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as e:
            faults.append(f"{path.name}: cannot be read ({type(e).__name__}): skipped")
            continue
        good, bad = _parse(path.name, text)
        faults += bad
        for b in good:
            if b["id"] in seen:
                faults.append(f"{b['file']}:{b['line']}: block {b['id']!r}: the id is taken by {seen[b['id']]}: skipped")
            else:
                seen[b["id"]] = f"{b['file']}:{b['line']}"
                out.append(b)
    return out, faults


def blocks():
    """Every block that counts, in file order."""
    return _scan()[0]


def _text(bs, node, step):
    return "\n\n".join(b["text"] for b in bs if node in b["nodes"] and b["step"] == step)


def pack(node):
    """What `node` gets at the start of a session; "" (also for a name that is no node): the old texts are used."""
    return _text(blocks(), node, ALWAYS)


def card(node, step):
    """The rules of `step` for `node`, "" when there are none."""
    return "" if step == ALWAYS else _text(blocks(), node, step)


def task_node(data):
    """The node of a task's worker (`data`: task.json): a review's `reviewer`; `small` when the task was made for the
    short path ("node": "small"); else `builder`."""
    return "reviewer" if data.get("review_of") else "small" if data.get("node") == "small" else "builder"


def _sentences(text):
    out = (" ".join(re.sub(r"^\s*(?:[-*|]|\d+[.)])\s+", "", s).split()) for s in _SENTENCE.split(text))
    return [s for s in out if len(s) >= SAME_MIN]


def check():
    """Every fault of the source, one line each: skipped files and blocks, a pack or card over its cap or for a node
    that has no cards, a sentence that stands in two blocks."""
    bs, faults = _scan()
    for node in NODES:
        n = len(_text(bs, node, ALWAYS))
        if n > PACK_MAX[node]:
            faults.append(f"pack {node}: {n} characters, the cap is {PACK_MAX[node]}")
        for step in STEPS:
            n = len(_text(bs, node, step))
            if n and node in NO_CARDS:
                ids = ", ".join(b["id"] for b in bs if node in b["nodes"] and b["step"] == step)
                faults.append(f"card {node} / {step}: {node} gets no cards ({ids})")
            elif n > CARD_MAX:
                faults.append(f"card {node} / {step}: {n} characters, the cap is {CARD_MAX}")
    where = {}
    for b in bs:
        for s in dict.fromkeys(_sentences(b["text"])):
            first = where.setdefault(s.lower(), b["id"])
            if first != b["id"]:
                faults.append(f"the same sentence in {first!r} and {b['id']!r}: {s[:80]}")
    return faults


def doctor_row(cfg=None):
    """(level, "rules", detail): which texts are in use, their sizes, the faults."""
    from . import leanstart, termlaunch
    lean = leanstart.doctor_text(cfg)
    if not present():
        old = ", ".join(f"{n} {len(termlaunch._read(termlaunch.RULES_DIR / n))}" for n in ("rules.md", "eureka.md"))
        return "OK", "rules", f"old texts ({old} characters); no packs in {src()}; {lean}"
    sizes = {n: len(pack(n)) for n in NODES}
    faults = [f"no pack for {n}" for n in NODES if not sizes[n]] + check()
    more = f"; and {len(faults) - 5} more" if len(faults) > 5 else ""
    return ("WARN" if faults else "OK", "rules",
            "packs, characters / cap: " + ", ".join(f"{n} {sizes[n]}/{PACK_MAX[n]}" for n in NODES if sizes[n]) + f"; {lean}"
            + (f"; {len(faults)} fault(s) (`ccbridge rules check`): " + "; ".join(faults[:5]) + more if faults else ""))
