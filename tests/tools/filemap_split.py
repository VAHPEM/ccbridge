#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Moves the table "File map (full)" of docs/ARCHITECTURE.md to docs/map/<area>.md, one `##` heading per row.

    python3 tests/tools/filemap_split.py                 split the table of the working docs/ARCHITECTURE.md
    python3 tests/tools/filemap_split.py --from REV      split REV's table (after `git merge main`: --from main); the
                                                         area files and docs/ARCHITECTURE.md are written anew
    python3 tests/tools/filemap_split.py --check REV     are the words of REV's table, row by row, those of docs/map?
    python3 tests/tools/filemap_split.py --carry MAIN    on a branch that still wrote into the old table: put the rows
                                                         it added, changed or removed into the area files of MAIN

Exit 0: done. 1: it stopped and says why (a row no pattern fits, a difference). It only reads git."""
import argparse
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ARCH = "docs/ARCHITECTURE.md"
MAPDIR = "docs/map"
HEAD = "## File map (full)"
WIDTH = 200
STUB = ["The table is now one file per area in `docs/map/`: a `##` heading per module with its names, seams and tests.",
        "Find a name with `rg -n NAME docs/map/`; the short map, one row per group of files, is `docs/MAP.md`."]

# (file, what belongs there, pattern at the start of the row's first name without `ccbridge/`); the first that fits
AREAS = (
    ("tests", "The tests and their fakes.", r"tests/"),
    ("eureka", "Eureka, goals, requests (REQ), ideas and their background runs.",
     r"eureka|req|orch_(goals|req|ideas)|cli_(goals|reqs|ideas|parser_eureka)|webeureka|webterm_eureka"),
    ("repos", "Repositories and projects: ids, clones, adding, renaming, deleting.",
     r"term(repos|delete|guard|forget|rename|back|alias|project)|repo|store_repos|mergeq_clones|cli_repo"),
    ("terminal", "Terminal panes, ptys, pane restart and sleep, notifications.",
     r"term|pty|askq|cli_ask|autocompact|ctxsched|plan_notice|ntfy|web/(term|transport)"),
    ("store", "The PostgreSQL store.", r"store|holdroom|cli_store"),
    ("logs", "`ccbridge log`, `read` and `find`, the watch, the Overview feed, the quiet mark.",
     r"log|helper_|find|overview_|watch_|cli_(log|read|find|overview|watch)"),
    ("board", "The run board's server and page.",
     r"web|board|usage_|machine_|graphserver|mapfacts"),
    ("merge", "git and the merge queue.",
     r"merge(?!_marks)|joinmerge|gitsafe|worktree|commit_author|orch_merge|cli_merge"),
    ("review", "Reviews, beacon's ledger, what comes next after a task.",
     r"review|next|merge_marks|small_path|ledgerio|ab_experiment|orch_(review|auto|trigger|vlint|problems)|"
     r"cli_(review|next|ledger|ab)"),
    ("jobs", "Jobs, the start lock, holds, billing, traces, the test environment.",
     r"job|runner|resources|arbiter|stream|digest|leanstart|billing|apikey|api_relay|apiday|localmodel|otlp|trace|"
     r"harness|testenv|suite_scope|api_rest|model_table|cli_(jobs|test)"),
    ("recovery", "Stop, pause, restart recovery, processes and the machine.",
     r"proctree|bootinfo|procenv|tmpspace|health|recover|stopall|pause|launchlog"),
    ("sandbox", "Rules and texts for each role, the sandbox, the box, plugins.",
     r"box|worker_sandbox|ext\.|untrusted|contract|rulepack|handoff_wrap|orchestrator_rules|~/ccbridge"),
    ("tasks", "The task dossier and its lifecycle, plans, names.",
     r"tasks|names|labcheck|desk\.|orch_(tasks|finish|incommit|trailers|plans|labback|files|board|quiet|decisions)|"
     r"cli_(tasks|plans|names)"),
    ("commands", "The CLI, the desktop app, the orchestrator's facade and helpers, messages and owners, config.",
     r"__init__|cli|deskapp|autostart|orchestrator\.py|orch_|config|accounts|siblings"),
)

SPLIT = re.compile(r"(?<=[.;]) (?=[A-Za-z`(\"\[]|\*\*)")
SHORT = ("e.g.", "i.e.", "vs.", "cf.", "incl.", "approx.")       # a point here ends no sentence
CODE = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")               # a code span: kept on one line when it fits, for `rg`
MARKER = re.compile(r"^([-+*]|[-=]{2,}|=|#{1,6}|\d{1,9}[.)]|>.*|```.*|~~~.*|<[A-Za-z/!].*)$")


class Stop(Exception):
    pass


def git(root, *args):
    p = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=60)
    if p.returncode != 0:
        raise Stop(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()[-300:]}")
    return p.stdout.decode("utf-8")


def read(root, rel):
    with open(os.path.join(root, rel), encoding="utf-8") as f:
        return f.read()


def write(root, rel, text):
    path = os.path.join(root, rel)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def section(lines):
    """(first, end) of the lines of the "File map (full)" section, its heading included."""
    try:
        a = lines.index(HEAD)
    except ValueError:
        raise Stop(f'{ARCH} has no heading "{HEAD[3:]}"')
    return a, next((i for i in range(a + 1, len(lines)) if lines[i].startswith("## ")), len(lines))


def plain(text):
    return " ".join(text.replace("\\|", "|").split())


def rows(text):
    """[(names, text)] of the table in ARCHITECTURE's text, escapes made plain; [] when there is no table."""
    lines = text.split("\n")
    if HEAD not in lines:
        return []
    a, b = section(lines)
    table = [ln for ln in lines[a:b] if ln.startswith("|")]
    out, seen = [], set()
    for ln in table[2:]:                                   # after `| file | role |` and `|---|---|`
        m = re.match(r"\|(.*?)(?<!\\)\|(.*)\|\s*$", ln)
        if not m or not plain(m[1]) or not plain(m[2]):
            raise Stop(f"a row of the table is not `| names | text |`: {ln[:120]}")
        names = plain(m[1])
        if names in seen:
            raise Stop(f"two rows of the table have the same names: {names}")
        seen.add(names)
        out.append((names, plain(m[2])))
    return out


def area_of(names):
    first = re.search(r"`([^`]+)`", names)
    first = first[1] if first else names
    first = first[len("ccbridge/"):] if first.startswith("ccbridge/") else first
    for area, _, pattern in AREAS:
        if re.match(pattern, first):
            return area
    raise Stop(f"no area pattern fits the row {names}: add one to AREAS in tests/tools/filemap_split.py")


def parts(text):
    """The text cut after `.` or `;` where no backtick or bracket is open."""
    out, start = [], 0
    for m in SPLIT.finditer(text):
        head = re.sub(r"`[^`]*`", "", text[:m.start()])
        if not head.endswith(SHORT) and "`" not in head and all(head.count(o) <= head.count(c) for o, c in ("()", "[]", "{}")):
            out.append(text[start:m.start()])
            start = m.end()
    return out + [text[start:]]


def whole_spans(text, words):
    """The words, those of one code span joined where the result fits a line (after the longest mark, `## `)."""
    spans = [m.span() for m in CODE.finditer(text)]
    out, at = [], 0
    for word in words:
        gap = text.index(word, at) - 1                     # the blank before this word
        at = gap + 1 + len(word)
        if out and len(out[-1]) + 1 + len(word) <= WIDTH - 3 and any(a < gap < b for a, b in spans):
            out[-1] += " " + word
        else:
            out.append(word)
    return out


def wrap(text, first="", rest=""):
    """Lines of at most WIDTH, broken at blanks; no line starts with a word markdown reads as a mark."""
    text, chunks = " ".join(text.split()), []
    for word in text.split():
        if chunks and MARKER.match(word):
            chunks[-1] += " " + word
        else:
            chunks.append(word)
    lines, line = [], None
    for chunk in whole_spans(text, chunks):
        if line is not None and len(line) + 1 + len(chunk) <= WIDTH:
            line += " " + chunk
            continue
        if line is not None:
            lines.append(line)
        line = (rest if lines else first) + chunk
    return lines + [line]


def render(names, text):
    head = wrap(names, "## ", "## ")                       # names too long for one line: headings one after the other
    cut = parts(text)
    if len(cut) == 1:
        body = wrap(text)
    else:
        body = [ln for part in cut for ln in wrap(part, "- ", "  ")]
    for ln in head + body:
        if len(ln) > WIDTH and len(ln.split()) > (2 if ln.startswith(("## ", "- ")) else 1):
            raise Stop(f"the row {names} has a line that cannot be wrapped to {WIDTH} characters: {ln[:120]}")
    return [*head, "", *body, ""]


def preamble(area):
    return [f"# {area}", "", next(what for name, what, _ in AREAS if name == area), ""]


def files(table):
    """{area: text} for the rows of the table, in the table's order."""
    out = {}
    for names, text in table:
        area = area_of(names)
        out.setdefault(area, preamble(area)).extend(render(names, text))
    return {a: "\n".join(lines).rstrip("\n") + "\n" for a, lines in out.items()}


def sections(text):
    """[[heading words, body words, its lines]] of an area file; headings with no body between them are one."""
    out = []
    for ln in text.split("\n"):
        if ln.startswith("## "):
            if not out or out[-1][1]:
                out.append([[], [], []])
            out[-1][0] += ln[3:].split()
        elif out:
            out[-1][1] += (ln[2:] if ln.startswith("- ") else ln).split()
        else:
            continue
        out[-1][2].append(ln)
    return out


def area_files(root):
    top = os.path.join(root, MAPDIR)
    if not os.path.isdir(top):
        return {}
    return {n[:-3]: read(root, f"{MAPDIR}/{n}") for n in sorted(os.listdir(top)) if n.endswith(".md")}


def difference(table, texts):
    """The first difference between the table's rows and the area files' sections, in words; None when none."""
    have = {}
    for area, text in texts.items():
        for head, body, _ in sections(text):
            key = " ".join(head)
            if key in have:
                return f"two headings {key}: in {MAPDIR}/{have[key][0]}.md and {MAPDIR}/{area}.md"
            have[key] = (area, body)
    for names, text in table:
        if names not in have:
            return f"no heading in {MAPDIR} for the row {names}"
        area, new = have.pop(names)
        old = text.split()
        if old != new:
            i = next((i for i, (x, y) in enumerate(zip(old, new)) if x != y), min(len(old), len(new)))
            return (f"row {names} ({MAPDIR}/{area}.md): word {i + 1} differs\n  table: {' '.join(old[i:i + 8]) or '(end)'}"
                    f"\n  file:  {' '.join(new[i:i + 8]) or '(end)'}")
    if have:
        return f"a heading that no row of the table has: {next(iter(have))}"
    return None


def split(root, rev=None):
    """Writes the area files and ARCHITECTURE.md without the table. -> {area: characters}."""
    source = git(root, "show", f"{rev}:{ARCH}") if rev else read(root, ARCH)
    if re.search(r"^(<{7}|>{7}) ", source, re.M):
        raise Stop(f"{ARCH} has conflict markers: name the revision with the table, `--from main`")
    table = rows(source)
    if not table:
        raise Stop(f"{rev or 'the working'} {ARCH} has no table (moved already?): `--from REV` names one that has it")
    out = files(table)                                     # every row has an area before anything is written
    wrong = difference(table, out)
    if wrong:
        raise Stop(f"the files would not hold the table's words: {wrong}")
    os.makedirs(os.path.join(root, MAPDIR), exist_ok=True)
    for name in area_files(root):
        if name not in out:
            os.remove(os.path.join(root, MAPDIR, f"{name}.md"))
    for area, text in out.items():
        write(root, f"{MAPDIR}/{area}.md", text)
    lines = source.split("\n")
    a, b = section(lines)
    at = [i for i in range(a, b) if lines[i].startswith("|")]
    lines[at[0]:at[-1] + 1] = STUB
    write(root, ARCH, "\n".join(lines))
    return {area: len(text) for area, text in out.items()}


def free_text(text):
    """The section without its table and stub."""
    lines = text.split("\n")
    a, b = section(lines)
    return [ln for ln in lines[a:b] if ln.strip() and not ln.startswith("|") and ln not in STUB]


def carry(root, main):
    """The rows this branch wrote into the old table go into the area files. -> what was done, a line each."""
    base = git(root, "merge-base", "HEAD", main).strip()
    old_text, main_text = git(root, "show", f"{base}:{ARCH}"), git(root, "show", f"{main}:{ARCH}")
    if rows(main_text):
        raise Stop(f"{main} still has the table: there is nothing to carry over")
    if not os.path.isdir(os.path.join(root, MAPDIR)):
        raise Stop(f"no {MAPDIR} here: run `git merge --no-commit --no-ff {main}` first")
    mine = read(root, ARCH)
    if re.search(r"^(<{7}|>{7}) ", mine, re.M) or not rows(mine):    # a conflicted file holds both tables
        mine = git(root, "show", f"HEAD:{ARCH}")
    new, old = dict(rows(mine)), dict(rows(old_text))
    if not new:
        raise Stop(f"neither {ARCH} here nor HEAD's has a table: nothing to carry over")
    if free_text(mine) != free_text(old_text):            # also after a committed merge, when the base has no table
        raise Stop(f'this branch changed the text under "{HEAD[3:]}" too: move that by hand into {main}\'s section first')
    texts = area_files(root)
    done = []
    for names in dict.fromkeys([*old, *new]):
        was, now = old.get(names), new.get(names)
        if was == now:
            continue
        found = next(((a, s) for a, t in texts.items() for s in sections(t) if " ".join(s[0]) == names), None)
        have = " ".join(found[1][1]) if found else None
        if have == now:
            continue                                       # carried already
        if old and have != was:
            raise Stop(f"the row {names} was changed on both sides: put this branch's change into {MAPDIR} by hand")
        if not old and found:
            raise Stop(f"the row {names} differs from its heading and no old table says who changed it: edit it by hand")
        area = found[0] if found else area_of(names)
        block = "\n".join(render(names, now)) if now is not None else ""
        if found:
            gone = "\n".join(found[1][2]).rstrip("\n") + "\n"
            if not block and gone + "\n" in texts[area]:
                gone += "\n"                                 # its blank line goes with it
            texts[area] = texts[area].replace(gone, block, 1)
        else:
            texts[area] = texts.get(area, "\n".join(preamble(area))).rstrip("\n") + "\n\n" + block
        texts[area] = texts[area].rstrip("\n") + "\n"
        done.append(f"{'removed' if now is None else 'changed' if found else 'added'} {names} in {MAPDIR}/{area}.md")
    for area, text in texts.items():
        write(root, f"{MAPDIR}/{area}.md", text)
    lines, theirs = read(root, ARCH).split("\n"), main_text.split("\n")
    (a, b), (c, d) = section(lines), section(theirs)
    lines[a:b] = theirs[c:d]
    write(root, ARCH, "\n".join(lines))
    return done + [f'"{HEAD[3:]}" of {ARCH} is {main}\'s again']


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(prog="filemap_split.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--from", dest="rev", help="split the table of this revision")
    mode.add_argument("--check", metavar="REV", help="compare REV's table with docs/map, write nothing")
    mode.add_argument("--carry", metavar="MAIN", help="move this branch's rows into MAIN's area files")
    a = ap.parse_args(argv)
    try:
        if a.check:
            table = rows(git(root, "show", f"{a.check}:{ARCH}"))
            if not table:
                raise Stop(f"{a.check}'s {ARCH} has no table: name a commit from before the move")
            wrong = difference(table, area_files(root))
            if wrong:
                raise Stop(wrong)
            print(f"filemap: {len(table)} rows of {a.check}: the same words in {MAPDIR}")
        elif a.carry:
            print("\n".join(f"filemap: {line}" for line in carry(root, a.carry)))
        else:
            sizes = split(root, a.rev)
            print("\n".join(f"filemap: {MAPDIR}/{area}.md {n} characters" for area, n in sorted(sizes.items())))
    except (Stop, OSError, subprocess.SubprocessError) as e:
        print(f"filemap: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
