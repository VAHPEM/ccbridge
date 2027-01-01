# -*- coding: utf-8 -*-
"""A repository's own settings: the YAML front matter of the `WORKFLOW.md` at its top (README "WORKFLOW.md", docs/ARCHITECTURE.md the same).

- **What is read** is the file as committed at HEAD of the repository's first clone here (`repoid.main`), never a working tree: neither a worker's
  edit in its worktree nor an open edit in the checkout changes how that very work is reviewed or merged.
- **Who wins**: a key of the file, then the configuration, then the key's default. A `false` in the configuration (`merge_queue`,
  `auto_round`) stays the person's switch: no file turns on what they turned off. No file, or one without a front matter: the configuration alone.
- **What it may say** is `KEYS` and nothing else. No key names a program that runs outside the box (`suite` gives the merge suite only while
  the box is on), Mast, a model for untrusted work (`model_table.restricted` is asked before this file) or billing. One unknown key, or
  anything that is not read for certain, refuses the whole front matter: one line on the board (`board_items`), the configuration counts.
- **The reader** knows a small part of YAML: `key: value`, a list in `[a, b]` or as `- item` lines, quotes, comments. The rest is refused, not guessed.

Nothing here raises: a file that cannot be read never stops the repository."""
import collections
import hashlib
import os
import re
import shlex
import subprocess
import time

from . import box, gitsafe, repoid
from .repoaddr import top

NAME = "WORKFLOW.md"
FRONT = "---"
MAX_BYTES, MAX_SUITE, MAX_GLOBS, MAX_GLOB, MAX_STARS, MAX_LIMIT = 200_000, 900, 200, 200, 6, 20
FRESH = 5.0             # s an answer is kept when HEAD's commit cannot be read without git
GIT_S = 20
MODELS = ("sonnet", "opus")
ROUNDS = 3              # `review_rounds_max` of a file that does not say
_KEY = re.compile(r"([A-Za-z_][\w-]*)[ \t]*:(?:[ \t]+(.*))?\Z")
_READ = {}              # first clone -> (HEAD's commit or "", when, File)

# settings: {key: value} of what the file says; trouble: why it is refused, or ""; found: it has a front matter that is good
File = collections.namedtuple("File", "found settings trouble digest")
NONE = File(False, {}, "", "")


class Refused(ValueError):
    """The front matter is not used; the text says why."""


# --- the front matter -----------------------------------------------------------------------------------------------------
def _show(s):
    return ascii(str(s)[:40])


def _scalar(s, line):
    s = s.strip()
    if s[:1] in ("'", '"'):
        q = s[0]
        end = s.find(q, 1)
        rest = s[end + 1:].strip() if end > 0 else ""
        if end < 0 or (rest and not (rest.startswith("#") and s[end + 1] in " \t")) or (q == '"' and "\\" in s[:end]):
            raise Refused(f"line {line}: a quoted text that is not read")
        return s[1:end]
    s = re.split(r"(?:^|[ \t])#", s, maxsplit=1)[0].strip()
    if s[:1] and s[0] in "*&!|>%@`{}[],?" or s[:2] in ("- ", "? ") or s == "-" or re.search(r":(?:\s|\Z)", s):
        raise Refused(f"line {line}: put {_show(s)} in quotes")
    if s in ("true", "false"):
        return s == "true"
    return int(s) if re.fullmatch(r"[0-9]{1,9}", s) else None if s in ("", "~", "null") else s


def _flow(s, line):
    """`[a, "b"]` in one line."""
    out, rest = [], s[1:].strip()
    while not rest.startswith("]"):
        m = re.match(r"""("[^"]*"\s*|'[^']*'\s*|[^,\[\]"'#]+)(,|(?=\]))\s*""", rest)     # no blank may match two ways: a long run would take minutes
        if not m or len(out) >= MAX_GLOBS:
            raise Refused(f"line {line}: a list that is not read")
        out.append(_scalar(m.group(1), line))
        rest = rest[m.end():]
    if rest[1:].strip() and not re.match(r"[ \t]+#", rest[1:]):
        raise Refused(f"line {line}: a list that is not read")
    return out


def front(text):
    """The front matter of `text` as {key: value}, None without one. Refused: it cannot be read for certain."""
    rows = text.split("\n")
    if rows[0].rstrip() != FRONT:
        return None
    out, key = {}, None             # key: the one whose `- item` lines may follow
    for n, raw in enumerate(rows[1:], 2):
        s = raw.rstrip()
        if s == FRONT:
            return out
        if not s.strip() or s.lstrip().startswith("#"):
            continue
        if m := re.match(r"[ ]*-(?:[ \t]+(.*))?\Z", s):
            if key is None:
                raise Refused(f"line {n}: a list item without its key")
            if out[key] is None:
                out[key] = []
            out[key].append(_scalar(m.group(1) or "", n))
            continue
        m = _KEY.match(s)
        if not m:
            raise Refused(f"line {n}: not `key: value`")
        name, value = m.group(1), (m.group(2) or "").strip()
        if name in out:
            raise Refused(f"line {n}: {_show(name)} stands there twice")
        out[name] = _flow(value, n) if value.startswith("[") else _scalar(value, n)
        key = name if out[name] is None else None
    raise Refused(f"no line `{FRONT}` ends it")


# --- what a key may say -----------------------------------------------------------------------------------------------------
def _suite(v):
    try:
        ok = isinstance(v, str) and v.isprintable() and len(v) <= MAX_SUITE and bool(shlex.split(v))
    except ValueError:
        ok = False
    return ok


def _globs(v):
    return isinstance(v, list) and len(v) <= MAX_GLOBS and all(
        isinstance(g, str) and g.isprintable() and 0 < len(g) <= MAX_GLOB and len(re.findall(r"\*+", g)) <= MAX_STARS
        and not g.startswith("/") and ".." not in g.split("/") for g in v)


KEYS = {
    "merge_suite": (_suite, f"one command line of at most {MAX_SUITE} characters"),
    "auto_round": (lambda v: isinstance(v, bool), "true or false"),
    "review_risk_paths": (_globs, "a list of path globs from the repository's top"),
    "review_model": (lambda v: v in MODELS, " or ".join(MODELS)),
    "review_rounds_max": (lambda v: type(v) is int and v <= MAX_LIMIT, f"a whole number, 0 (no limit) to {MAX_LIMIT}"),
    "judged_by_eye": (_globs, "a list of path globs from the repository's top"),
}
DEFAULTS = {"auto_round": True, "review_model": "sonnet", "review_rounds_max": ROUNDS, "judged_by_eye": []}


def parse(data):
    """The bytes of a WORKFLOW.md -> File."""
    digest = hashlib.sha256(data).hexdigest()[:12]
    try:
        if len(data) > MAX_BYTES:
            raise Refused(f"it is larger than {MAX_BYTES} bytes")
        try:
            got = front(data.decode("utf-8-sig").replace("\r\n", "\n"))
        except UnicodeDecodeError:
            raise Refused("it is not UTF-8") from None
        if got is None:
            return NONE
        if unknown := [k for k in got if k not in KEYS]:
            raise Refused(f"unknown key {_show(unknown[0])}" + (f" and {len(unknown) - 1} more" if len(unknown) > 1 else ""))
        for k, v in got.items():
            if not KEYS[k][0](v):
                raise Refused(f"{k} must be {KEYS[k][1]}")
    except Refused as e:
        return File(False, {}, str(e), digest)
    return File(True, got, "", digest)


# --- the file of a repository -----------------------------------------------------------------------------------------------
def _head(root):
    """HEAD's commit read from `.git` without a process, "" when it does not stand there."""
    g = os.path.join(root, ".git")
    try:
        with open(os.path.join(g, "HEAD"), encoding="utf-8") as fh:
            text = fh.read(4096).strip()
        if not text.startswith("ref: "):
            return text
        ref = text[5:]
        try:
            with open(os.path.join(g, ref), encoding="utf-8") as fh:
                return fh.read(100).strip()
        except FileNotFoundError:
            with open(os.path.join(g, "packed-refs"), encoding="utf-8") as fh:
                return next((ln.split(" ", 1)[0] for ln in fh if ln.rstrip("\n").endswith(f" {ref}")), "")
    except (OSError, ValueError):
        return ""


def _load(root, head):
    try:
        p = gitsafe.run(["cat-file", "--batch"], root, input=f"{head or 'HEAD'}:{NAME}\n".encode(), timeout=GIT_S)
        line, _, rest = p.stdout.partition(b"\n")
        if p.returncode:
            return File(False, {}, "git cannot read it", "git")
        if line.endswith(b" missing"):
            return NONE
        _sha, kind, size = line.split(b" ")
        return parse(rest[:int(size)]) if kind == b"blob" else File(False, {}, "it is not a file", "kind")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return File(False, {}, f"it cannot be read ({type(e).__name__})", "error")


def of(repo):
    """The File of a repository, given by any of its folders."""
    try:
        root = repoid.main(top(str(repo))) if repo else ""
        if not root or not os.path.lexists(os.path.join(root, ".git")):
            return NONE
        head, was, now = _head(root), _READ.get(root), time.monotonic()
        # by commit it is good for ever, unless git gave no answer: that is asked again
        if was and was[0] == head and (now - was[1] < FRESH or head and was[2].digest not in ("git", "error")):
            return was[2]
        got = _load(root, head)
        _READ[root] = (head, now, got)
        return got
    except Exception as e:  # noqa: BLE001 - the configuration counts, and the board says why
        return File(False, {}, f"it cannot be read ({type(e).__name__})", "error")


def get(repo, key):
    """What the file says for `key`, else its default; None: no good file, or neither says anything."""
    f = of(repo)
    return f.settings.get(key, DEFAULTS.get(key)) if f.found else None


def stamp(repo):
    """Changes with the settings; "" without a good file."""
    f = of(repo)
    return f.digest if f.found else ""


# --- what each caller asks ---------------------------------------------------------------------------------------------------
class Boxed(str):
    """A command that a repository's file names: `mergeq_patch` starts it in the box or not at all."""


def suite(cfg, repo, own=""):
    """The merge suite of the file, `own` (the configuration's) without one or while the box is off: a file never names a program that runs
    outside it. `own` also when it is the same command with this machine's part before it (`env PATH=... <the file's command>`)."""
    said = (get(repo, "merge_suite") or "") if box.on(cfg) else ""
    return own if not said or _ends_with(own, said) else Boxed(said)


def _ends_with(own, said):
    try:
        a, b = shlex.split(own), shlex.split(said)
    except ValueError:
        return False
    return a[-len(b):] == b


def rounds_over(t, reviews):
    """How many review rounds of task `t` are closed (as `merge_rule` counts them) once its file allows no more, else 0."""
    from . import review_need
    most = get(t.data.get("repo") or "", "review_rounds_max")
    if not most:
        return 0
    n = len({review_need.pre_tree(t, r.id) or r.id for r in reviews if r.status() == "done"})
    return n if n >= most else 0


def rounds_note(t, reviews):
    """What the board says instead of the command for one more review, "" while the file allows one."""
    n = rounds_over(t, reviews)
    return f"Ve decides: it has had {n} review round{'s' * (n != 1)}, the most {NAME} allows (`ccbridge ask`)" if n else ""


def rounds_ask(cfg, t, n, reviews):
    """The question for Ve past the limit: (text, options, parks) (`askq_text.rounds_question`). One more review is recommended when the
    last round left a high or medium finding (`review_need.late_round`) or the change is on a risk path (`merge_rule.risky`), also when
    either cannot be read; else the merge."""
    from . import askq_text, merge_own, review_check, merge_rule, review_need
    found, more = None, True
    try:
        judged, severe = review_need.late_round(t, reviews, least=1)
        tree, found = review_need.pre_tree(t, judged), collections.Counter()
        for r in reviews:
            if r.status() == "done" and review_need.pre_tree(t, r.id) == tree:
                for f in review_check.listed(t.p("reviews") / r.id):      # None (unreadable) raises: "nothing found" is never guessed
                    found[f.get("severity") if f.get("severity") in ("high", "low") else "medium"] += 1
    except Exception:  # noqa: BLE001 - not readable: never less review for it
        found = None
    if found is not None and not severe:
        try:
            more = bool(merge_rule.risky(cfg, t.data["repo"], sorted(merge_own.look(cfg, t).changes)))
        except Exception:  # noqa: BLE001 - the same
            pass
    return askq_text.rounds_question(" ".join(str(t.data.get("title") or t.id).split())[:200], n, found, more)


def by_eye(cfg, repo, paths):
    """Those of `paths` that are judged by eye: named in `judged_by_eye`, and on no risk path."""
    globs = get(repo, "judged_by_eye")
    if not globs:
        return set()
    from . import merge_rule, review_need
    rx = [review_need.glob_re(g) for g in globs]
    hit = [p for p in paths if any(r.match(p.replace("\n", " ")) for r in rx)]
    return set(hit) - set(merge_rule.risky(cfg, repo, hit)) if hit else set()


def eye_note(t, m, least, tree):
    """`review_need.check`'s answer for a change that would need a review if its files judged by eye counted, else None."""
    if not m or not m.get("eye") or m["lines"] + m["eye"] < least:
        return None
    part = f"no code review: {m['eye']} changed lines are judged by eye ({NAME}); show evidence of the result (pictures, a film)"
    return {"kind": "none", "rev": "", "lines": m["lines"], "risk": "", "tree": tree, "part": part, "line": f"{t.id}: {part}",
            "sig": f"review:eye:{t.id}"}


def trouble(cfg, repo):
    """Why (a part of) the repository's file is not used, or ""."""
    f = of(repo)
    if f.trouble:
        return f"its front matter is not used, the configuration counts: {f.trouble}"
    if f.settings.get("merge_suite") and not box.on(cfg):
        return "merge_suite is not used, the configuration counts: a repository's suite runs only in the box, and the box is off"
    return ""


def board_items(cfg, live):
    """One board item for each repository of the open tasks `live` whose file is refused."""
    out = {}
    for repo in dict.fromkeys(t.data.get("repo") for t in live):
        if repo and (why := trouble(cfg, repo)):
            key = repoid.key(str(repo))
            out[key] = {"id": f"workflow:{repoid.name(repo)}", "status": "workflow", "waits_for_finish": False, "attention": f"{NAME} of {repoid.name(repo)}: {why}",
                        "signals": [f"workflow:{key}:{of(repo).digest}"]}
    return list(out.values())
