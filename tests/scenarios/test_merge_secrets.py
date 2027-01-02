# -*- coding: utf-8 -*-
"""What a check, a demonstration and the tests of a batch can read (docs/core/spec/merge.md, MERGE-36)."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, over, suite  # noqa: E402
from byrule import proven  # noqa: E402
from marks import checks, differs  # noqa: E402
from merges import landed  # noqa: E402
from world import HOME, TOP  # noqa: E402


MARK = "s3cret-mark"
# What a check, a demonstration and a test see: the scenario's marks in the environment and in files, and which sockets let them in.
PROBE = f"""import os, socket, sys
seen = [k for k, v in os.environ.items() if "{MARK}" in v]
for name in sys.argv[2:]:
    try:
        if name.endswith(".sock") or "/.s.PGSQL." in name:
            socket.socket(socket.AF_UNIX).connect(name)
            seen.append("open: " + name)
        elif "{MARK}" in open(name).read():
            seen.append("read: " + name)
    except OSError:
        pass
print("PROBE", sys.argv[1], seen)
sys.exit(0)
"""
KEYS = [HOME + x for x in ("/.ssh/id_ed25519", "/.claude/.credentials.json", "/.netrc", "/.config/gh/hosts.yml", "/.git-credentials")]
LOUD = {"GITHUB_TOKEN": MARK, "ANTHROPIC_API_KEY": MARK, "PGPASSWORD": MARK, "SSH_AUTH_SOCK": f"/run/{MARK}.sock"}


def seen(loud, **room):
    """What a check, a demonstration and a batch's test saw of the files, sockets and variables with the mark: {who: list as text}."""
    with world.World(config=dict(CONFIG, max_parallel=4), env=loud, **room) as w:
        for name in KEYS:
            w.write(name, MARK + "\n")
        socks = w.sh(f"find {TOP} /run /tmp -type s 2>/dev/null || true").split()
        names = " ".join(KEYS + socks)
        w.write(f"{TOP}/probe.py", PROBE)
        here = w.sh(f"python3 {TOP}/probe.py outside {names}")
        assert all(x in here for x in (*loud, *KEYS, *socks)), f"the probe does not see what is there: {here}"
        suite(w, **{"probe.py": PROBE, "tests/test_probe.sh": f"python3 probe.py suite {names}\n"})
        a, b = proven(w, "Alpha"), proven(w, "Beta", check=f"test -e proof.txt && python3 probe.py check {names} && false")
        said = w.cc("verify-all", b, code=1).out                # only a red check is shown with its last words
        w.cc("verify-all", a)
        w.cc("merge", "enqueue", a)
        over(w)
        assert landed(w, "Alpha")
        said += "".join(p.read_text() for p in w.path(world.STATE + "/mergeq").glob("*/runs/*.out"))
        r = reviews.begin(w, b)
        reviews.back(w, r, reviews.finding(1, f"echo DEFECT $(python3 {folder(w, b)}/probe.py demo {names} 2>&1)"))
        said += reviews.apply(w, b, r)
        said += w.sh(f"grep -rhs PROBE {world.STATE}/tasks/{b} || true")
        return {who: re.findall(rf"PROBE {who} (\[.*?(?:\]|\.\.\.))", said)[-1] for who in ("check", "demo", "suite")}


@checks("MERGE-36")
def test_checks_demonstrations_and_tests_read_no_key_and_reach_no_door():
    got = seen({})
    assert set(got.values()) == {"[]"}, got


@differs("MERGE-36", "merge", "a password of the caller is in the environment")
def test_checks_demonstrations_and_tests_have_no_password_in_their_environment():
    got = seen(LOUD)
    assert set(got.values()) == {"[]"}, f"a password of the caller is in the environment: {got}"


@differs("MERGE-36", "merge", "a key was read without the box")
def test_a_repository_without_the_store_has_its_tests_in_the_box_too():
    got = seen({}, store=False)
    assert set(got.values()) == {"[]"}, f"a key was read without the box: {got}"
