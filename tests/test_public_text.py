"""This repository is public: no tracked text file names the machine the test runs on, or its user's home folder.

The failure message gives only `file:line`, never the name, so that the test's output can be passed on."""
import os
import re
import socket
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# host names that say nothing about one machine and are ordinary words of the docs and the code
GENERAL = frozenset(("localhost", "ubuntu", "debian", "fedora", "linux", "kali", "raspberrypi", "macbook", "macbook-pro",
                     "macbook-air", "imac", "mac-mini", "server", "desktop", "laptop", "computer", "host", "runner",
                     "docker", "container", "sandbox", "build", "test", "main", "home", "work"))


def this_host():
    """The first label of this machine's name; "" when it is too short or too general to look for."""
    name = socket.gethostname().split(".")[0]
    return name if len(name) >= 4 and name.lower() not in GENERAL else ""


def this_home():
    """The home folder of the password file (a test run has a HOME of its own); "" for `/` and `/root`."""
    try:
        import pwd
        home = pwd.getpwuid(os.getuid()).pw_dir.rstrip("/")
    except (ImportError, KeyError):
        return ""
    return "" if home in ("", "/root") else home


def tracked(root):
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [f for f in out.decode("utf-8", "surrogateescape").split("\0") if f]


def text_of(path):
    """A file's text (a link's target, as git stores it); "" for a binary or a deleted file and a sub-repository."""
    if os.path.islink(path):
        return os.readlink(path)
    if not os.path.isfile(path):
        return ""
    with open(path, "rb") as fh:
        data = fh.read()
    return "" if b"\0" in data else data.decode("utf-8", "replace")


def found(root, host, home):
    """-> ["file:line: what"] for every tracked line that holds `host` (a whole word, any case) or the path `home`."""
    looks = []
    if host:
        looks.append(("this machine's name", re.compile(r"(?<![^\W_])%s(?![^\W_])" % re.escape(host), re.I)))
    if home:
        looks.append(("the home folder's path", re.compile(r"%s(?![\w-])" % re.escape(home))))
    hits = []
    for name in tracked(root):
        for number, line in enumerate(text_of(os.path.join(root, name)).split("\n"), 1):
            hits += ["%s:%d: %s" % (name, number, what) for what, pattern in looks if pattern.search(line)]
    return hits


def test_public_text_names_no_machine():
    if not tracked(ROOT):
        pytest.skip("no git checkout: nothing is tracked here")
    host, home = this_host(), this_home()
    if not (host or home):
        pytest.skip("neither this machine's name nor its home folder says anything about it")
    hits = found(ROOT, host, home)
    assert not hits, "a public repository names this machine:\n" + "\n".join(hits)


def test_public_text_finds_a_planted_name(tmp_path):
    host, home = "Zeta-Forge7", "/home/planted-user"
    lines = ["ran on zeta-forge7 today", "ssh ZETA-FORGE7.local", "log_zeta-forge7_1", "zeta-forge70 and azeta-forge7",
             "see /home/planted-user/notes", "/home/planted-username", "nothing here"]
    (tmp_path / "doc.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (tmp_path / "blob.bin").write_bytes(b"\0zeta-forge7\n")
    (tmp_path / "untracked.md").write_text("zeta-forge7\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "doc.md", "blob.bin"]):
        subprocess.run(["git", *args], cwd=str(tmp_path), check=True, timeout=60)
    hits = found(str(tmp_path), host, home)
    assert [h.split(":")[1] for h in hits] == ["1", "2", "3", "5"]
    assert all(h.startswith("doc.md:") for h in hits)
    assert not any("zeta" in h.lower() or "planted" in h for h in hits)
    assert found(str(tmp_path), "", "") == []


@pytest.mark.parametrize("full, looked_for", [("Zeta-Forge7.local", "Zeta-Forge7"), ("abc", ""), ("LocalHost", ""),
                                              ("MacBook-Pro.local", ""), ("ubuntu", "")])
def test_public_text_skips_a_name_that_says_nothing(monkeypatch, full, looked_for):
    monkeypatch.setattr(socket, "gethostname", lambda: full)
    assert this_host() == looked_for
