# -*- coding: utf-8 -*-
"""The passages `ccbridge find` shows the model: the words of the question, rg's counts of each, then the best units (a definition with its
body, a section) of the best files, by BM25; of each its first lines and those with the rarest words. Plain code, no model."""
import collections
import concurrent.futures
import math
import re
import subprocess
import time

from .find_tree import ODD

STOP = frozenset("""a about after all also an and any are as at be been before being but by can code could did do does done each file files find
for from function get gets give given goes had has have how if in into is it its just line made make makes may method my name no not of on one
only or other our out over place repo repository show so some such than that the their them then there these they this those to under up use
used uses using via want was way we were what when where whether which while who whose why will with without would you your""".split())
AT_ONCE = 4                     # rg processes of one call
WORDS, FILES, LONG = 16, 150, 60
PARTS, CHARS, LINE = 2, 16_000, 400     # one list a request; characters of a list; of one line (a longer one is cut: it cannot be quoted)
FIRST, HITS = 3, 3              # lines shown of a unit
HEAD, B = 3, 0.5                # a word in a unit's first lines counts so often; how much a long unit loses
DEF = re.compile(r"^\s*(?:(?:export|default|public|private|protected|static|async|final|abstract|pub|unsafe|local)\s+)*"
                 r"(?:def|class|function|func|fn|interface|struct|enum|trait|impl|type|const|let|var|module|CREATE)\b|^#+ |^[A-Z_]{3,} *=|^\w[\w-]*\(\) *\{")
TESTS = re.compile(r"(^|/)(tests?|spec|__tests__|fixtures)(/|$)|(^|/)test_|[._]test\.")
DOCS = re.compile(r"\.(md|rst|txt|adoc)$", re.I)


def stem(w):
    """The part of a word that its other forms share; rg looks for it inside words."""
    for end in ("ations", "ation", "ings", "ing", "ied", "ies", "ers", "ed", "es", "er", "ly", "s", "e", "y"):
        if w.endswith(end) and len(w) - len(end) >= (3 if end == "s" else 4) and not w.endswith("ss"):
            w = w[:-len(end)]
            return w[:-1] if len(w) >= 4 and w[-1] == w[-2] else w
    return w


def words(text):
    """What to look for: every name as it stands, its parts, and the plain words without their endings."""
    out = []
    for w in re.findall(r"[^\W_][\w.-]*\w|\w", text):
        parts = [p for p in re.split(r"[\W_]+|(?<=[a-z0-9])(?=[A-Z])", w) if p]
        if len(parts) > 1:
            out.append(w.lower())
        out += [stem(p.lower()) for p in parts if (len(p) > 1 or p.isdigit()) and p.lower() not in STOP]
    return list(dict.fromkeys(out))[:WORDS]


def _count(tree, word, end):
    """{file: lines with `word`}, files of the tree only."""
    p = subprocess.run(["rg", "--no-config", "--no-messages", "--hidden", "--max-filesize", "1M", "-g", "!.git", "--color", "never", "-i", "-F", "-c", "-0",
                        "--with-filename", "-e", word, "--", *["./" + x for x in tree.paths]],
                       cwd=tree.root, stdin=subprocess.DEVNULL, capture_output=True, timeout=max(0.1, end - time.monotonic()))
    out = {}
    for name, n in re.findall(r"([^\0]+)\0(\d+)\n", p.stdout.decode("utf-8", "surrogateescape")):
        name = name[2:]
        if name in tree.files:
            out[name] = int(n)
    return out


def _units(lines):
    """[(first, end)] line indexes: a definition or heading with what follows it until the next one, the comment above it included; long
    ones and text without any are cut every LONG lines."""
    starts = [i for i, x in enumerate(lines) if DEF.match(x[:200])]
    marks = [0]
    for i in starts:
        while i > marks[-1] + 1 and re.match(r"\s*(#(?!#* \w+$)|//|/?\*|@)", lines[i - 1]):
            i -= 1
        marks.append(i)
    out = []
    for a, b in zip(marks, marks[1:] + [len(lines)]):
        out += [(x, min(x + LONG, b)) for x in range(a, b, LONG)]
    return out


def _file(name, lines, looked):
    """[(name, first, end, {word: weighted count}, length)] of the units of one file that hold a word."""
    low, path, out = [x[:2000].lower() for x in lines], name.lower(), []
    for a, b in _units(lines):
        got = {}
        for i in range(a, b):
            for w in looked:
                if w in low[i]:
                    got[w] = got.get(w, 0) + (HEAD if i < a + 4 else 1)         # its name and what it says of itself
        if got:
            for w in looked:
                if w in path:
                    got[w] = got.get(w, 0) + 1
            out.append((name, a, b, got, sum(len(x.split()) for x in low[a:b])))
    return out


def _rows(lines, a, b, idf):
    """The numbered lines that show a unit: its first ones, then those with the rarest words."""
    ok = [i for i in range(a, b) if lines[i].strip() and not ODD.search(lines[i])]
    value = {i: sum(v for w, v in idf.items() if w in lines[i][:2000].lower()) for i in ok}
    keep = set(ok[:FIRST]) | set(sorted((i for i in ok[FIRST:] if value[i]), key=lambda i: (-value[i], i))[:HITS])
    return ["%d| %s" % (i + 1, lines[i] if len(lines[i]) <= LINE else lines[i][:LINE] + " [cut]") for i in sorted(keep)]


def passages(tree, looked, question, end):
    """`looked`: the words. -> PARTS lists at most, each [(file, [numbered line])], best first; [] when no word is anywhere."""
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        counts = dict(zip(looked, pool.map(lambda w: _count(tree, w, end), looked)))
    asked, n, score = question.lower(), len(tree.files), {}
    for c in counts.values():
        for f, k in c.items():
            score[f] = score.get(f, 0) + math.log(1 + n / len(c)) * k / (k + 1.5)
    low = [] if "test" in asked else [TESTS]
    low += [] if re.search(r"\bdoc|readme|written|described|\.md\b", asked) else [DOCS]
    side = {f: 0.6 if any(p.search(f) for p in low) else 1.0 for f in score}
    units, texts = [], {}
    for f in sorted(score, key=lambda f: (-score[f] * side[f], f))[:FILES]:
        lines = tree.lines(f)
        if lines and time.monotonic() < end:
            texts[f] = lines
            units += _file(f, lines, looked)
    if not units:
        return []
    df = collections.Counter(w for u in units for w in u[3])
    idf = {w: math.log(1 + (len(units) - k + 0.5) / (k + 0.5)) for w, k in df.items()}
    mean = sum(u[4] for u in units) / len(units)

    def worth(u):
        return side[u[0]] * sum(idf[w] * k * 2.2 / (k + 1.2 * (1 - B + B * u[4] / mean)) for w, k in u[3].items())
    out, size = [[]], 0
    for f, a, b, _got, _n in sorted(units, key=lambda u: (-worth(u), u[0], u[1])):
        rows = _rows(texts[f], a, b, idf)
        if not rows:
            continue
        more = sum(len(r) + 1 for r in rows) + len(f) + 32
        if size + more > CHARS and out[-1]:
            if len(out) == PARTS:
                break
            out.append([])
            size = 0
        size += more
        out[-1].append((f, rows))
    return out
