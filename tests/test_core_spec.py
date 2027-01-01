# -*- coding: utf-8 -*-
"""The form of the core's specification (docs/core/SPEC.md and docs/core/spec/*.md): sections, requirement ids, one SHALL and one `Seen by:` each,
state tables that close, named commands and config keys that exist (or are marked `(new)`), line limits, nothing private.

It checks the form, not whether a sentence is true. The form itself is described in docs/core/SPEC.md, "How to read a part"."""
import argparse
import re
import unittest
from pathlib import Path

from ccbridge import cli_parser, config

ROOT = Path(__file__).resolve().parent.parent
SPEC = "docs/core/SPEC.md"
PARTS = {"store": "STORE", "door": "DOOR", "dispatcher": "DISP", "queue": "QUEUE", "merge": "MERGE", "runner": "RUN", "terminal": "TERM",
         "control": "CTRL", "ledger": "LEDG", "plugins": "PLUG"}
PREFIX = dict({SPEC: "CORE"}, **{f"docs/core/spec/{name}.md": p for name, p in PARTS.items()})
SECTIONS = ["Purpose", "Owns", "Interface", "State machine", "Requirements", "Failure and recovery", "Limits and settings", "Security", "Left open"]
SPEC_SECTIONS = ["What the core is", "Processes", "Words", "Trust boundaries", "Rules for all parts", "Python and Rust side by side", "Parts",
                 "How to read a part", "Left open"]
LIMIT = {SPEC: 600}
PART_LIMIT = 700
ID = re.compile(r"\b(%s)-(\d+)\b" % "|".join(PREFIX.values()))
DEFINES = re.compile(r"^- \*\*([A-Z]+-\d+)\*\* ")
WITHDRAWN = re.compile(r"^Withdrawn: (.*)$", re.M)
STATE_HEAD = ["state", "event", "condition", "next state", "effects"]
NEW = "(new)"
PRIVATE = [(r"/home/\w", "a home path"), (r"/Users/\w", "a home path"), (r"[\w.+-]+@[\w-]+\.[a-z]{2,}", "an e-mail address"),
           (r"\b(?!127\.|0\.0\.0\.0)\d{1,3}(?:\.\d{1,3}){3}\b", "an address")]


def part_path(name):
    return f"docs/core/spec/{name}.md"


def texts(names=None):
    """{path: text} of the files that exist; `names`: only these parts ("overview" = SPEC.md)."""
    want = [SPEC if n == "overview" else part_path(n) for n in names] if names else list(PREFIX)
    return {p: (ROOT / p).read_text(encoding="utf-8") for p in want if (ROOT / p).is_file()}


def sections(text):
    """[(title, body)] of the `## ` headings."""
    bits = re.split(r"^## (.+)$", text, flags=re.M)
    return [(bits[i].strip(), bits[i + 1]) for i in range(1, len(bits), 2)]


def requirements(text):
    """[(id, body)]: a list item that begins with a bold id, up to the next empty line, heading or item that is not indented."""
    out, cur = [], None
    for line in text.split("\n"):
        m = DEFINES.match(line)
        if m:
            cur = [m.group(1), line[m.end():]]
            out.append(cur)
        elif cur and line.startswith("  ") and line.strip():
            cur[1] += "\n" + line
        else:
            cur = None
    return [tuple(c) for c in out]


def commands():
    """{"task": {"new", ...}, "log": set()} of today's command line."""
    def sub(p):
        for a in p._actions:
            if isinstance(a, argparse._SubParsersAction):
                return a.choices
        return {}
    out = {}

    def walk(p, path):
        for name, q in sub(p).items():
            out[path + (name,)] = bool(sub(q))
            walk(q, path + (name,))
    walk(cli_parser.build_parser(), ())
    return out


def modules():
    return {p.stem for p in (ROOT / "ccbridge").glob("*.py") if not p.stem.startswith("__")}


def _rows(body):
    """The tables of a text -> [[cells of the head], [cells], ...] each."""
    tables, cur = [], None
    for line in body.split("\n"):
        if line.startswith("|"):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
            if cur is None:
                cur = []
                tables.append(cur)
            if not all(re.fullmatch(r":?-+:?", c) for c in cells):
                cur.append(cells)
        else:
            cur = None
    return tables


def check_sections(path, text):
    want = SPEC_SECTIONS if path == SPEC else SECTIONS
    have = [t for t, _ in sections(text)]
    bad = [] if have == want else [f"{path}: sections are {have}, want {want}"]
    bad += [f"{path}: section '{t}' is empty" for t, b in sections(text) if not b.strip()]
    n, limit = len(text.splitlines()), LIMIT.get(path, PART_LIMIT)
    return bad + ([f"{path}: {n} lines (limit {limit})"] if n > limit else [])


def check_ids(path, text):
    """The ids of one file: its own prefix, 1..n without a hole (a dropped one stands in a `Withdrawn:` line), none twice."""
    bad, prefix = [], PREFIX[path]
    ids = [i for i, _ in requirements(text)]
    gone = [f"{a}-{b}" for w in WITHDRAWN.findall(text) for a, b in ID.findall(w)]
    for i in sorted(set(ids + gone)):
        if (ids + gone).count(i) > 1:
            bad.append(f"{path}: {i} is used more than once")
        if not i.startswith(prefix + "-"):
            bad.append(f"{path}: {i} does not begin with {prefix}-")
    nums = {int(i.split("-")[1]) for i in ids + gone}
    hole = sorted(set(range(1, max(nums, default=0) + 1)) - nums)
    if hole:
        bad.append(f"{path}: {prefix}-{hole[0]} is missing: a dropped id is named in a line `Withdrawn: {prefix}-{hole[0]}`")
    if not ids:
        bad.append(f"{path}: no requirement")
    return bad


def check_requirements(path, text):
    bad, mods = [], modules()
    for i, body in requirements(text):
        said, sep, seen = body.partition("Seen by:")
        if body.count("Seen by:") != 1 or not seen.strip():
            bad.append(f"{path}: {i} needs one `Seen by:` with text")
        if body.count("SHALL") != 1 or "SHALL" not in said:
            bad.append(f"{path}: {i} needs one SHALL, before `Seen by:`")
        if re.search(r"\b\w+\.(py|rs)\b", body) or re.search(r"\bccbridge[./][a-z_]+", body):
            bad.append(f"{path}: {i} names a source file (put it in a line of its own, `Today: ...`)")
        for m in re.finditer(r"`([a-z_]+)\.([a-z_]+)(\(\))?`", body):
            if m.group(1) in mods and m.group(2) not in ("json", "db", "log", "lock", "sock", "txt", "jsonl", "md"):
                bad.append(f"{path}: {i} names a Python module ({m.group(0)})")
    if text.count("SHALL") > sum(b.count("SHALL") for _, b in requirements(text)) + (1 if path == SPEC else 0):
        bad.append(f"{path}: a SHALL stands outside a requirement")
    return bad


def check_states(path, text):
    """Each table of "State machine" has the five columns, and every next state is a state of the same table."""
    if path == SPEC:
        return []
    body = dict(sections(text)).get("State machine", "")
    tables = [t for t in _rows(body) if t and t[0][0].lower() == "state"]
    bad = [] if tables or "No state of its own" in body else [f"{path}: no state table"]
    for t in tables:
        if [c.lower() for c in t[0]] != STATE_HEAD:
            bad.append(f"{path}: a state table has the columns {t[0]}, want {STATE_HEAD}")
            continue
        states = {s for r in t[1:] for s in re.findall(r"`([^`]+)`", r[0])}
        for r in t[1:]:
            if len(r) != 5:
                bad.append(f"{path}: a row of a state table has {len(r)} cells: {r[0]}")
                continue
            for s in re.findall(r"`([^`]+)`", r[3]):
                if s not in states:
                    bad.append(f"{path}: next state `{s}` has no row of its own")
    return bad


def check_names(path, text):
    """Commands (`ccbridge x y`) and config keys (config `key`, first column of a settings table) exist or are marked `(new)`."""
    bad, cmds = [], commands()
    keys = set(config.DEFAULTS)
    for m in re.finditer(r"`ccbridge ([^`]+)`( \(new\))?", text):
        words, path_, marked = m.group(1).split(), (), m.group(2)
        if marked or not re.match(r"[a-z]", words[0]):
            continue
        for alt in words[0].split("|"):
            path_ = (alt,)
            if path_ not in cmds:
                bad.append(f"{path}: no command `ccbridge {alt}`: mark it {NEW}")
                continue
            if cmds[path_] and len(words) > 1 and re.match(r"[a-z]", words[1]):
                for s in words[1].split("|"):
                    if path_ + (s,) not in cmds:
                        bad.append(f"{path}: no command `ccbridge {alt} {s}`: mark it {NEW}")
    for m in re.finditer(r"[Cc]onfig `([a-z_]+)`( \(new\))?", text):
        if m.group(1) not in keys and not m.group(2):
            bad.append(f"{path}: no config key `{m.group(1)}`: mark it {NEW}")
    for t in _rows(dict(sections(text)).get("Limits and settings", "")):
        if t and t[0][0].lower() == "config key":
            for r in t[1:]:
                for k, new in re.findall(r"`([^`]+)`( \(new\))?", r[0]):
                    if k not in keys and not new:
                        bad.append(f"{path}: no config key `{k}`: mark it {NEW}")
    return bad


def check_open(path, text):
    """Each item of "Left open" names a recommendation and what it costs to be wrong."""
    bad = []
    for item in re.split(r"^(?=- |\d+\. )", dict(sections(text)).get("Left open", ""), flags=re.M):
        if re.match(r"- |\d+\. ", item):
            for word in ("Recommendation:", "If wrong:"):
                if word not in " ".join(item.split()):  # the line may break inside the words
                    bad.append(f"{path}: an item of 'Left open' has no '{word}': {item[:60].strip()}")
    return bad


def check_private(path, text):
    return [f"{path}: {what}: {m.group(0)}" for rx, what in PRIVATE for m in re.finditer(rx, text)]


CHECKS = [check_sections, check_ids, check_requirements, check_states, check_names, check_open, check_private]


def check(files):
    return [b for p, t in files.items() for c in CHECKS for b in c(p, t)]


def unknown_ids(files, among):
    """Ids named in `files` that no file of `among` defines (or withdraws)."""
    have = {i for t in among.values() for i, _ in requirements(t)}
    have |= {f"{a}-{b}" for t in among.values() for w in WITHDRAWN.findall(t) for a, b in ID.findall(w)}
    written = {PREFIX[p] for p in among}
    return [f"{p}: {a}-{b} is defined nowhere" for p, t in files.items() for a, b in ID.findall(t) if a in written and f"{a}-{b}" not in have]


GOOD = "\n".join(f"## {s}\n\n" + {
    "State machine": "| state | event | condition | next state | effects |\n|---|---|---|---|---|\n| `a` | go | - | `b` | - |\n| `b` | - | - | - | - |",
    "Requirements": "- **DOOR-1** The door SHALL answer.\n  Seen by: ask it.\n- **DOOR-2** It SHALL end.\n  Seen by: wait.",
    "Left open": "- What? Recommendation: this. If\n  wrong: a day."}.get(s, "Text.") + "\n" for s in SECTIONS)


class CoreSpec(unittest.TestCase):
    def form(self, *names):
        files = texts(names)
        self.assertEqual(len(files), len(names), f"a file of {names} is missing")
        self.assertEqual(check(files) + unknown_ids(files, texts()), [])

    def test_overview_form(self):
        self.form("overview")

    def test_overview_index_names_every_part(self):
        body = dict(sections(texts(["overview"])[SPEC]))["Parts"]
        self.assertEqual([n for n, p in PARTS.items() if f"`spec/{n}.md`" not in body or f"`{p}`" not in body], [])

    def test_overview_checker_passes_good_text(self):
        self.assertEqual(check({part_path("door"): GOOD}), [])

    def test_overview_checker_finds_each_fault(self):
        faults = {
            "sections are": ("## Owns", "## Has"), "is empty": ("## Owns\n\nText.", "## Owns\n"),
            "lines (limit": ("Text.", "Text.\n" * 701), "more than once": ("DOOR-2", "DOOR-1"), "does not begin with": ("DOOR-2", "STORE-2"),
            "is missing: a dropped": ("DOOR-2", "DOOR-3"), "one SHALL": ("SHALL end", "ends"), "`Seen by:`": ("Seen by: wait.", "So it is."),
            "outside a requirement": ("Text.", "It SHALL."), "source file": ("SHALL end", "SHALL end like jobs.py"),
            "Python module": ("SHALL end", "SHALL end as `resources.hold`"), "has no row": ("| `b` | -", "| `c` | -"),
            "the columns": ("next state", "then"), "no state table": ("| state |", "| what |"),
            "no command `ccbridge nope`": ("Text.", "`ccbridge nope`"), "no command `ccbridge task nope`": ("Text.", "`ccbridge task nope`"),
            "no config key": ("Text.", "config `nope_key`"), "no 'If wrong:'": ("If\n  wrong: a day.", ""),
            "a home path": ("Text.", "/home/" + "someone"), "an e-mail": ("Text.", "a" + "@example.org"), "an address": ("Text.", "10.0." + "0.1")}
        for want, (old, new) in faults.items():
            with self.subTest(want):
                self.assertIn(old, GOOD)
                found = check({part_path("door"): GOOD.replace(old, new, 1)})
                self.assertTrue([f for f in found if want in f], found)

    def test_overview_checker_takes_marked_new_names_and_withdrawn_ids(self):
        text = GOOD.replace("Text.", "`ccbridge nope` (new), config `nope_key` (new).", 1).replace("DOOR-2", "DOOR-3") + "\nWithdrawn: DOOR-2\n"
        self.assertEqual(check({part_path("door"): text}), [])

    def test_overview_checker_finds_an_id_nobody_defines(self):
        files = {part_path("door"): GOOD.replace("Text.", "See DOOR-9 and DOOR-1.", 1)}
        self.assertEqual(unknown_ids(files, files), [f"{part_path('door')}: DOOR-9 is defined nowhere"])

    def test_store_and_door_form(self):
        self.form("store", "door")

    def test_dispatcher_form(self):
        self.form("dispatcher")

    def test_dispatcher_says_for_each_event_who_decides(self):
        """The table of events names, for each, code or an agent, the agent's input and whether a pane wakes."""
        body = dict(sections(texts(["dispatcher"])[part_path("dispatcher")]))["Interface"]
        heads = [[c.lower() for c in t[0]] for t in _rows(body)]
        self.assertIn(["event", "decided by code", "agent node and its input", "wakes a pane"], heads)
        self.assertIn("shadow", body.lower())

    def test_queue_and_merge_form(self):
        self.form("queue", "merge")

    def test_runner_and_plugins_form(self):
        self.form("runner", "plugins")

    def test_terminal_and_control_form(self):
        self.form("terminal", "control")

    def test_ledger_form(self):
        self.form("ledger")

    def test_whole_specification(self):
        files = texts()
        self.assertEqual(sorted(files), sorted(PREFIX))
        extra = [p.name for p in (ROOT / "docs/core/spec").glob("*") if p.name[:-3] not in PARTS]
        self.assertEqual(extra, [], "a file that is no part")
        self.assertEqual(check(files) + unknown_ids(files, files), [])


if __name__ == "__main__":
    unittest.main()
