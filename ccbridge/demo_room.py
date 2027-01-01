# -*- coding: utf-8 -*-
"""Where a demonstration runs and what it said (`ccbridge review apply`, and the check `verify_cmd` of a finding).

The copy of the tree and what the demonstration builds lie in a folder on the real disk below ccbridge's home, never in
/tmp (a tmpfs that a build fills). One folder per run, named by its owner's pid and start time: it is removed at the end,
and `testenv.sweep` (`ccbridge cleanup`) removes what a killed owner left. In a box the home is empty, so whoever builds
the box makes the folder and hands it in as $CCB_ROOM.

Three outcomes: "defect" (a DEFECT line and exit 0), "fixed" (a FIXED line, the demonstration ended by itself) and
"undecided" (everything else: nothing was shown either way)."""
import contextlib
import os
import shlex
import shutil

from . import config, harness

ENV = "CCB_ROOM"
DEMO_TIMEOUT = 600          # seconds one demo may run in `review apply` (its process group is killed after)
RSYNC = "rsync -a --exclude .claude --exclude .mcp.json --exclude .git"
HIT = "ccb-first-defect:"
MISS = "ccb-first-fixed:"
UNDECIDED = "undecided"     # how the record of a finding that was not decided begins


def root():
    return config.home() / "demo"


def make():
    """A new folder of this process -> its path."""
    from . import testenv
    root().mkdir(parents=True, exist_ok=True, mode=0o700)
    return testenv.own_folder("demo", root())[1]


def drop(path):
    """Remove a folder, also what a build made read-only in it. Never through a link."""
    for d, dirs, _files in os.walk(path):
        for x in dirs:
            p = os.path.join(d, x)
            if not os.path.islink(p):
                with contextlib.suppress(OSError):
                    os.chmod(p, 0o700)
    shutil.rmtree(path, ignore_errors=True)


@contextlib.contextmanager
def held():
    path = make()
    try:
        yield path
    finally:
        drop(path)


class Room:
    """One folder for as long as a job runs (`box_job`)."""

    def __init__(self):
        self.path = make()

    def stop(self):
        drop(self.path)


# What the bridge puts into a worktree for its worker is left out of the copy by name; what the repository tracks is
# added after, whatever its name.
_WIRING = [f for f in harness.WIRED_FILES + (harness.SETUP_RECORD,) if f != harness.RULES_FILE]
_LEFT_OUT = [".git", "*.beacon-bak*", "/.claude/worktrees/", "/target/"] + ["/" + f for f in _WIRING]
_TRACKED = sorted({f.split("/")[0] for f in _WIRING}) + ["*.beacon-bak*", "target"]    # where _LEFT_OUT can hit


def _refusal(tree, handed_in):
    """sh before the copy: exit 2 with one line unless `tree` can be a candidate. It must not hold the folder the copy goes
    to (a home folder, `/`), and it is a work tree's top, or the folder in $BEACON_CANDIDATE (`handed_in`: the caller's
    own word for it)."""
    no = 'no() { echo "ccbridge: not copied: $*" >&2; exit 2; }; '
    real = '$(cd {} 2>/dev/null && pwd -P)'
    out = (f'{no}t={real.format(tree)}; [ -n "$t" ] || no "no such folder:" {tree}; '
           f'q=${{{ENV}:-{shlex.quote(os.path.realpath(root()))}}}; mkdir -p "$q" && q={real.format(chr(34) + "$q" + chr(34))} '
           '|| no "no folder for the copy"; case "$q/" in "${t%/}"/*) no "$t holds the folder the copy goes to";; esac; ')
    if handed_in:
        return out
    return out + ('[ -e "$t/.git" ] || { [ -n "$BEACON_CANDIDATE" ] && [ "$t" = "$(cd "$BEACON_CANDIDATE" 2>/dev/null && pwd -P)" ]; } '
                  '|| no "$t is neither the top of a git work tree nor the candidate"; ')


def on_copy(demo, tree, handed_in=False):
    """sh, to run in a subshell: `demo` with a throw-away copy of `tree` (a shell word) as $1, never the tree itself (a
    demo may write into $1), its temporary files beside the copy; exits with the demo's code (2: no copy). The copy has
    every file the repository tracks. An untracked `target/` is not copied: a demonstration has to work on a fresh copy.
    A tree that cannot be a candidate is refused before anything is copied (`_refusal`)."""
    out = " ".join("--exclude=" + shlex.quote(x) for x in _LEFT_OUT)
    tracked = " ".join(map(shlex.quote, _TRACKED))
    # a room handed in names its owner: a short name in it, as a unix socket's path below TMPDIR has about 107 bytes
    return (_refusal(tree, handed_in) + f'if [ -n "${ENV}" ]; then c=$(mktemp -d "${ENV}/XXXXXX"); else r={shlex.quote(str(root()))}; '
            'mkdir -p "$r" && s=$(cut -d" " -f22 /proc/$$/stat) && c=$(mktemp -d "$r/d-$$-$s-XXXXXX"); fi || exit 2; '
            'trap \'chmod -R u+w "$c" 2>/dev/null; rm -rf "$c"\' EXIT; trap "exit 130" HUP INT TERM; '
            f'mkdir "$c/c" "$c/t" && rsync -a {out} {tree}/ "$c/c"/ && '
            f'( cd {tree} && {{ [ ! -e .git ] || {{ git ls-files -z -- {tracked} > "$c/l" && '
            'rsync -a --ignore-missing-args --from0 --files-from="$c/l" ./ "$c/c"/; }; } ) || exit 2; '
            f'unset CARGO_TARGET_DIR; TMPDIR="$c/t" {shlex.quote(demo)} "$c/c"; exit $?')


def _clean(text, n=120):
    s = "".join(c if c.isprintable() else " " for c in text)
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 3] + "..."


def _first(mark, word):
    return f"printf '%s%s\\n' {mark} \"$(grep -a -m1 -E '^{word}([^A-Za-z0-9_]|$)' \"$o\")\"; "


def run_demo(demo, tree):
    """-> ("defect" | "fixed" | "undecided", one line of what it said). The WHOLE output is scanned for a line starting
    with DEFECT or FIXED (grep, like verify_cmd's check), not just run_check's last lines."""
    from . import ledgerio
    from .runner import child_env
    cmd = (f'o=$(mktemp "${ENV}/out.XXXXXX") || exit 2; ( {on_copy(demo, shlex.quote(tree), handed_in=True)} ) > "$o" 2>&1; r=$?; '
           'tail -n 10 "$o"; echo; ' + _first(MISS, "FIXED") + _first(HIT, "DEFECT") + 'rm -f "$o"; exit $r')
    r = ledgerio.run_check(cmd, os.path.dirname(demo), DEMO_TIMEOUT, env=child_env(), tree=tree)
    if r["timed_out"]:
        return UNDECIDED, f"timed out after {DEMO_TIMEOUT} s"
    lines = r["tail"].splitlines()
    marks = len(lines) >= 2 and lines[-2].startswith(MISS) and lines[-1].startswith(HIT)
    fixed = lines[-2][len(MISS):] if marks else ""
    hit = lines[-1][len(HIT):] if marks else ""
    said = [x.strip() for x in (lines[:-2] if marks else lines) if x.strip()]
    code = r["exit"]
    if hit and not fixed and code == 0:
        return "defect", _clean(hit)
    words = f"exit {code}" + (f", last line {_clean(said[-1])!r}" if said else ", no output")
    if fixed and not hit and code is not None and 0 <= code < 126:      # 126 and up: it could not run, or a signal
        return "fixed", words
    return UNDECIDED, ("both DEFECT and FIXED, " if fixed and hit else "") + words
