# -*- coding: utf-8 -*-
"""The area rules, .claude/rules/<area>.md: Claude Code loads one only when a file matching its `paths:` is opened. Each
is small and has `paths:`, every pattern matches a file of the repository, and the rules that once stood in CLAUDE.md
are where they belong."""
import glob
import os
import re
import subprocess
import unittest

from test_claude_md import PATH_RE, ROOT, read, strip_beacon

AREA_LIMIT = 2500
RULES = {os.path.basename(p)[:-3]: p for p in glob.glob(os.path.join(ROOT, ".claude", "rules", "*.md"))}
# a review's copy of the tree comes without `.claude` and `.git`: nothing to check there; in a checkout the rules must exist
PLAIN_COPY = not RULES and not os.path.exists(os.path.join(ROOT, ".git"))


def patterns(text):
    """The `paths:` list of the front matter: quoted globs, one per line. Any other line in the list is an error."""
    front = re.match(r"---\n(.*?\n)---\n", text, re.S)
    out, inside = [], False
    for line in front.group(1).splitlines() if front else []:
        if re.match(r"\S+:", line):
            inside = line.strip() == "paths:"
        elif inside and line.strip():
            item = re.fullmatch(r'\s*- "([^"\[\]{}?!]+)"', line)
            if not item:
                raise ValueError(f'write each path as `  - "..."`, with * and ** only: {line!r}')
            out.append(item.group(1))
    return out


def glob_re(pattern):
    """`**/` = any directories or none, `**` = anything, `*` = within one name."""
    special = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    return re.compile("".join(special.get(p, re.escape(p)) for p in re.split(r"(\*\*/|\*\*|\*)", pattern)))


def dead(pats, files):
    return [p for p in pats if not any(glob_re(p).fullmatch(f) for f in files)]


def repo_files():
    """Tracked files and new ones that are not ignored; a tree without git (a review's copy): every file in it."""
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape").split("\0")
        return [f for f in out if f and os.path.isfile(os.path.join(ROOT, f))]
    except (OSError, subprocess.CalledProcessError):
        return [os.path.relpath(os.path.join(d, n), ROOT).replace(os.sep, "/") for d, _, names in os.walk(ROOT)
                for n in names]


# area -> phrases of the rules that were in CLAUDE.md, or in ARCHITECTURE "Rules moved from CLAUDE.md"
KEPT = {
    "commands": ("cmd_*", "build_parser", "orchestrator.X", "refuse_inside_worker()", "pid + start time",
                 "no tag but its own", "no env secret counts", "never env", "~/.ccbridge/logs/"),
    "jobs": ("One job per working tree", "derive from live jobs, never stored", "resources.lock()", "Lock order",
             "mac-desktop", "outlive it", "beacon_home never", "--bare", "Model API only by choice",
             "panes 0-6"),
    "tasks": ("never swept into a task commit", "paths changed after the last job", "finish_exclude", "abort on conflict",
              "never pushes", "only wiring this task added", "--no-commit", "A refused finish changes nothing",
              "only tested trees"),
    "ledger": ("never `human`", "ledgerio", "problem_approval=human", "MIN_REASON", "must fail on current code",
               "never cut off", "auto_round", "logged with its trigger"),
    "plans": ("never touch a checkout", "decision:"),
    "panes": ("never types into a pane", "only when idle", "never blocks its restart", "validated values",
              "only once its host is gone", "Trash", "st_dev, st_ino"),
    "macos": ("runs its tests", "Never import `ccbridge.macos` at the top", "never by title", "stays refused on Linux"),
    "board": ("only via `/api/term/*`", "read-only", "CSP", "private socket", "`person(uid)`", "X-CCB-Login", "refuse_inside_worker()",
              "app's window", "term logout", "shownNow"),
    "eureka": ("process ancestry", "never sees worker wiring", "req_wiring", "sandboxed", "AppleEvents", "never run",
               "`tick` and `watch`"),
    "mast": ("Untrusted work gets Mast", "--no-mast --why", "fail closed", "config `plugins`", "API_VERSION", "loopback"),
    "big-output": ("Never read a large file whole", "offset/limit", "tail -n 20"),
    "store": ("docs/design/STORE.md", "one short transaction", "tasks.together"),
    "rules": ("orchestrator_rules/src",),
    "tests": ("docs/LESSONS.md", "120 lines", "tests/test_web_terminal.py"),
}
KEPT_IN_CORE = ("Standard library only", "its own python", "Single writer per file", "write_json", "flock", "450 lines",
                "start_new_session", "no inherited pipes", "ccbridge/macos/", "refuse_inside_worker()",
                "never `human`", "resources.lock()", "web/vendor/xterm", "20k characters",
                "tests/run_suite.sh", "tests/run_linux.sh", "/usr/bin/python3", "Co-Authored-By", "never commit",
                "the orchestrator does", ".env")


def flat(text):
    return " ".join(text.split())


@unittest.skipIf(PLAIN_COPY, "a plain copy without .claude")
class AreaRules(unittest.TestCase):
    def test_area_rules_size(self):
        over = {n: len(read(p)) for n, p in RULES.items() if len(read(p)) > AREA_LIMIT}
        self.assertEqual(over, {}, f"area rules over {AREA_LIMIT} characters")

    def test_area_rules_every_pattern_matches_a_file(self):
        files = repo_files()
        for name, path in RULES.items():
            pats = patterns(read(path))
            self.assertTrue(pats, f"{name}: no `paths:`, so it would load into every session")
            self.assertEqual(dead(pats, files), [], f"{name}: patterns that match no file")

    def test_area_rules_pattern_check_catches_a_dead_pattern(self):
        files = ["ccbridge/a.py", "tests/x/y/z.py"]
        self.assertEqual(dead(["ccbridge/*.py", "ccbridge/**/*.py", "tests/**"], files), [])
        gone = ["ccbridge/gone.py", "tests/*.py", "a.py"]
        self.assertEqual(dead(gone, files), gone)
        self.assertEqual(patterns("# no front matter\n"), [])
        self.assertEqual(patterns('---\npaths:\n  - "a"\n\n  - "b"\nname: x\n---\n  - "c"\n'), ["a", "b"])
        for bad in ("  - a", '  - "a{b,c}"', '  "a"'):
            with self.assertRaises(ValueError):
                patterns(f"---\npaths:\n{bad}\n---\n")

    def test_area_rules_every_module_group_has_its_area(self):
        """The file where a rule is enforced loads the area that states it."""
        for path, areas in {"ccbridge/orch_tasks.py": {"commands", "jobs", "tasks", "ledger", "mast", "store"},
                            "ccbridge/orch_finish.py": {"commands", "tasks", "mast"},
                            "ccbridge/runner.py": {"jobs", "mast"}, "ccbridge/ledgerio.py": {"ledger", "jobs"},
                            "ccbridge/termdelete.py": {"panes", "jobs"}, "ccbridge/webterm.py": {"board", "panes"},
                            "ccbridge/reqbg_bwrap.py": {"eureka"}, "ccbridge/macos/windows.py": {"macos"}, "ccbridge/view.py": {"macos"}, "ccbridge/web/board.js": {"board"},
                            "ccbridge/orch_plans.py": {"plans", "ledger", "store"}, "ccbridge/untrusted.py": {"mast"},
                            # the billing gate; making and ending a login; who passes the guard; Eureka wiring
                            "ccbridge/cli_tasks.py": {"jobs", "tasks", "ledger", "mast"},
                            "ccbridge/cli_review.py": {"jobs", "ledger"}, "ccbridge/next_step.py": {"jobs", "ledger", "store"},
                            "ccbridge/cli_reqs.py": {"jobs", "eureka"}, "ccbridge/cli_term.py": {"board", "panes"},
                            "ccbridge/deskapp.py": {"board", "commands"}, "ccbridge/deskapp_win.py": {"board"},
                            "ccbridge/eureka_pane.py": {"board", "eureka", "panes"},
                            "ccbridge/ptyhost.py": {"jobs", "commands", "panes"},
                            "ccbridge/termsess.py": {"commands", "panes"}, "ccbridge/proctree.py": {"commands", "jobs"},
                            "ccbridge/eureka_role.py": {"commands", "eureka"},
                            "ccbridge/reqbg_proc.py": {"commands", "eureka"},
                            "ccbridge/cli_jobs.py": {"eureka", "jobs", "mast"},
                            "ccbridge/termrestart.py": {"eureka", "panes"},
                            # `tasks.together`: a block that is one transaction of the store
                            "ccbridge/tasks.py": {"tasks", "store"}, "ccbridge/review_need.py": {"tasks", "store"},
                            "ccbridge/orch_adopt.py": {"plans", "store"}, "ccbridge/orch_give.py": {"plans", "store"},
                            "ccbridge/orch_decisions.py": {"plans", "store"},
                            "ccbridge/orch_review.py": {"ledger", "store"}}.items():
            loaded = {n for n, p in RULES.items() if any(glob_re(g).fullmatch(path) for g in patterns(read(p)))}
            self.assertLessEqual(areas, loaded, path)

    def test_area_rules_named_paths_exist(self):
        for name, path in RULES.items():
            for token in re.findall(r"`([^`\s*<]+)`", read(path)):
                if PATH_RE.match(token) and token != "decisions.md":          # a file of a task's dossier
                    self.assertTrue(any(os.path.exists(os.path.join(ROOT, d, token)) for d in ("", "ccbridge")),
                                    f"{name}: {token}")

    def test_area_rules_keep_every_rule(self):
        lost = [(n, w) for n, words in KEPT.items() for w in words
                if n not in RULES or w not in flat(read(RULES[n]))]
        core = flat(strip_beacon(read("CLAUDE.md")))
        self.assertEqual(lost + [("CLAUDE.md", w) for w in KEPT_IN_CORE if w not in core], [])


if __name__ == "__main__":
    unittest.main()
