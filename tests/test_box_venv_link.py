# -*- coding: utf-8 -*-
"""A repository that is itself one of the box's tools, so its folder is in every box, and whose `.venv` is a link to a folder elsewhere:
the box starts, both spellings are read, nothing more is open. And a box that does not start says why (`ccbridge/box_bind.py`)."""
import json
import os
import signal
import subprocess
import time

import pytest

from box_world import KEY, ask, cfg, real_box, run
from ccbridge import box, box_bind
from test_box_wall import READS, WRITES, make, wall  # noqa: F401

pytestmark = real_box
KINDS = ("worker", "checked", "helper", "suite")
WAYS = ("absolute", "relative", "two links")


def linked(w, way="absolute", tool=True):
    """The main checkout's `.venv` leads out of the repository; -> the real folder."""
    real = w.user / "elsewhere" / "env"
    w.file(real / "x", "lib")
    w.file(real.parent / "beside", KEY)
    to = real
    if way == "relative":
        to = os.path.relpath(real, w.repo)
    if way == "two links":
        to = w.user / "current" / "env"
        to.parent.mkdir()
        to.symlink_to(real)
    (w.repo / ".venv").symlink_to(to)
    (w.wt / ".venv").symlink_to(w.repo / ".venv")
    if tool:
        w.set(box="on", worktree_links=[".env", ".venv"], box_tools=[str(w.repo)])
    return real


def binds(b):
    """[(option, source, place)] of the box's arguments."""
    a = b.argv("/", 9, lambda text: 9)
    return [tuple(a[i:i + 3]) for i, x in enumerate(a) if x in box_bind.BINDS]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind", KINDS)
def test_box_venv_link_starts_when_the_folder_is_a_tool(wall, kind, way):  # noqa: F811
    linked(wall, way)
    b, _ = make(wall, kind)
    assert run(b, ["/bin/sh", "-c", "exit 7"], wall.wt)[0] == 7


@pytest.mark.parametrize("first", ("the repository", "the middle link"))
@pytest.mark.parametrize("kind", KINDS)
def test_box_venv_link_starts_when_the_middle_link_is_bound_already(wall, kind, first):  # noqa: F811
    """`.venv` leads through a second link, and an earlier bind put the folder at that link's name: read there too, never writable."""
    real = linked(wall, "two links")
    middle = wall.user / "current" / "env"
    tools = [wall.repo, wall.repo / ".venv"] if first == "the repository" else [middle, wall.repo]
    wall.set(box="on", worktree_links=[".env", ".venv"], box_tools=[str(t) for t in tools])
    b, own = make(wall, kind)
    names = [str(d / "x") for d in (wall.wt / ".venv", wall.repo / ".venv", middle, real)]
    assert ask(b, READS, names + [str(real.parent / "beside")]) == [[n, "lib"] for n in names]
    mine = str(own / "mine.txt")
    assert ask(b, WRITES, [mine] + names) == [mine]


@pytest.mark.parametrize("part", ("a folder", "a link"))
@pytest.mark.parametrize("kind", KINDS)
def test_box_venv_link_starts_when_a_folder_below_the_middle_link_is_bound_already(wall, kind, part):  # noqa: F811
    """A tool is `bin` below the second link's name, so bwrap made that name as an empty folder: the whole folder goes there."""
    real = linked(wall, "two links")
    middle = wall.user / "current" / "env"
    tool = real / "bin"
    if part == "a link":                        # as a venv's own `python`: the tool's real place is elsewhere
        tool = wall.user / "other" / "bin"
        tool.mkdir(parents=True)
        (real / "bin").symlink_to(tool)
    wall.file(tool / "t", "tool")
    wall.set(box="on", worktree_links=[".env", ".venv"], box_tools=[str(middle / "bin"), str(wall.repo)])
    b, own = make(wall, kind)
    tops = (wall.wt / ".venv", wall.repo / ".venv", middle, real)
    want = [[str(d / "x"), "lib"] for d in tops] + [[str(d / "bin" / "t"), "tool"] for d in tops]
    names = [n for n, _ in want]
    assert ask(b, READS, names + [str(real.parent / "beside")]) == want
    mine = str(own / "mine.txt")
    assert ask(b, WRITES, [mine] + names) == [mine]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind", KINDS)
def test_box_venv_link_both_spellings_are_read(wall, kind, way):  # noqa: F811
    real = linked(wall, way)
    b, _ = make(wall, kind)
    names = [str(d / ".venv" / "x") for d in (wall.wt, wall.repo)] + [str(real / "x")]
    assert ask(b, READS, names + [str(real.parent / "beside")]) == [[n, "lib"] for n in names]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind", KINDS)
def test_box_venv_link_nothing_is_writable(wall, kind, way):  # noqa: F811
    real = linked(wall, way)
    b, own = make(wall, kind)
    names = [str(d / ".venv" / "x") for d in (wall.wt, wall.repo)] + [str(real / "x"), str(wall.repo / "a.py")]
    mine = str(own / "mine.txt")
    assert ask(b, WRITES, [mine] + names + [str(d / ".venv" / "new") for d in (wall.wt, wall.repo)]) == [mine]
    assert (real / "x").read_text() == "lib" and os.listdir(real) == ["x"]


def test_box_venv_link_only_the_second_bind_is_left_out(wall):  # noqa: F811
    real = linked(wall, tool=False)
    spelled = ("--ro-bind", str(real), str(wall.repo / ".venv"))
    outside = binds(make(wall, "suite")[0])         # the folder is not in the box: the link is not there, both binds stay
    assert spelled in outside and ("--ro-bind", str(real), str(real)) in outside
    wall.set(box="on", worktree_links=[".env", ".venv"], box_tools=[str(wall.repo)])
    repo = ("--ro-bind", str(wall.repo), str(wall.repo))
    assert [x for x in binds(make(wall, "suite")[0]) if x != repo] == [x for x in outside if x != spelled]


def test_box_venv_link_a_workers_own_link_opens_nothing(wall):  # noqa: F811
    linked(wall)
    (wall.wt / ".venv").unlink()
    (wall.wt / ".venv").symlink_to(wall.user / ".ssh")
    b, _ = make(wall, "suite")
    assert ask(b, READS, [str(wall.wt / ".venv" / "id_ed25519"), str(wall.user / ".ssh" / "id_ed25519")]) == []


def test_box_venv_link_inside_a_written_tree(wall):  # noqa: F811
    """The link lies in a tree the box writes: what it leads to keeps its own option, read-only here."""
    real = linked(wall)
    (wall.wt / "l").symlink_to(real)
    a = [box.BWRAP, "--ro-bind", "/", "/", "--tmpfs", str(wall.user), "--bind", str(wall.wt), str(wall.wt)]
    assert box_bind.places(a, str(wall.wt / "l")) == [str(real)]
    for how, wrote in ((["--ro-bind"], []), (["--bind"], [str(wall.wt / "l" / "x")])):
        cmd = a + [x for p in box_bind.places(a, str(wall.wt / "l")) for x in how + [str(real), p]]
        code = "import json, sys\nA = json.loads(sys.argv[1])\n" + WRITES
        cmd += ["--", box.PYTHON, "-I", "-c", code, json.dumps([[str(wall.wt / "l" / "x")]])]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and json.loads(out.stdout) == wrote, out.stderr


@pytest.mark.parametrize("seen", (True, False))
def test_box_venv_link_a_hidden_folder_stays_hidden(wall, seen):  # noqa: F811
    """`hide` named through a link: hidden at both spellings, whether the box shows the link or not."""
    real = wall.user / "elsewhere" / "run"
    wall.file(real / "mast" / "x", KEY)
    top = wall.user / "top"
    top.mkdir()
    (top / "run").symlink_to(real)
    b = box.Box(cfg(), write=([str(top)] if seen else []) + [str(top / "run")], hide=[str(top / "run" / "mast")])
    assert ask(b, READS, [str(real / "mast"), str(real / "mast" / "x"), str(top / "run" / "mast"), str(top / "run" / "mast" / "x")]) == [
        [str(real / "mast"), []], [str(top / "run" / "mast"), []]]


def test_box_venv_link_places(tmp_path):
    """Where the second bind goes, by what the box shows at that moment."""
    d = tmp_path.resolve()
    real, repo = d / "real", d / "repo"
    real.mkdir()
    repo.mkdir()
    link = repo / "l"
    link.symlink_to(real)
    root, empty, shown = ["--ro-bind", "/", "/"], ["--tmpfs", str(d)], ["--ro-bind", str(repo), str(repo)]
    both, one = [str(real), str(link)], [str(real)]
    assert box_bind.places(root, str(real)) == one
    assert box_bind.places(root, str(link)) == one
    assert box_bind.places(root + empty, str(link)) == both
    assert box_bind.places(root + empty + shown, str(link)) == one
    assert box_bind.places(root + shown + empty, str(link)) == both                         # covered again: the link is gone
    assert box_bind.places(root + empty + shown + ["--tmpfs", str(link)], str(link)) == both    # something else lies there
    two, mid = repo / "two", d / "mid"                                                      # through a second link, `mid / "l"`
    mid.mkdir()
    (mid / "l").symlink_to(real)
    two.symlink_to(mid / "l")
    at_mid = [str(real), str(mid / "l")]
    assert box_bind.places(root + empty + shown, str(two)) == at_mid                        # the name is free
    assert box_bind.places(root + empty + shown + ["--ro-bind", str(real), str(mid / "l")], str(two)) == at_mid     # the folder is there
    for other in (["--ro-bind", "/usr", str(mid / "l")], ["--tmpfs", str(mid / "l")]):      # something else is: not covered
        assert box_bind.places(root + empty + shown + other, str(two)) == [str(real), str(two)]
    # only something below that name is there: free when it shows the same afterwards, else not covered
    (real / "sub").mkdir()
    (real / "usr").symlink_to("/usr")
    base, sub = root + empty + shown, str(mid / "l" / "sub")
    parts = ["--ro-bind", str(real / "sub"), sub, "--ro-bind", "/usr", str(mid / "l" / "usr")]
    assert box_bind.places(base + parts, str(two)) == at_mid
    foreign = ["--ro-bind", "/usr", sub]
    for other in (foreign, ["--tmpfs", sub], ["--ro-bind", str(real / "sub"), str(mid / "l" / "none")]):
        assert box_bind.places(base + parts + other, str(two)) == [str(real), str(two)]
    assert box_bind.places(base + foreign + ["--tmpfs", str(mid)] + parts, str(two)) == at_mid      # covered before: no matter
    # another folder of the disk lies at the repository's place, and its link leads elsewhere: not to the bound folder
    fake = d / "fake"
    fake.mkdir()
    (fake / "l").symlink_to("/usr")
    assert box_bind.places(root + empty + ["--bind", str(fake), str(repo)], str(link)) == both
    (fake / "l").unlink()
    (fake / "l").symlink_to("l")                                                            # a circle
    assert box_bind.places(root + empty + ["--bind", str(fake), str(repo)], str(link)) == both


# --- why it did not start ----------------------------------------------------------------------------------------------
def fake_bwrap(w, monkeypatch, script):
    f = w.file(w.tmp / "fake-bwrap.sh", "#!/bin/sh\n" + script + "\n")
    f.chmod(0o755)
    monkeypatch.setattr(box, "BWRAP", str(f))


def refused(w, **kw):
    with pytest.raises(box.BoxError) as e:
        box.popen(box.Box(cfg(), tool_paths=[]), ["true"], "/", **kw)
    assert len(str(e.value)) <= 300
    return str(e.value)


PIPE, STDOUT = subprocess.PIPE, subprocess.STDOUT


@pytest.mark.parametrize("kw", ({"stderr": PIPE}, {"stdout": PIPE, "stderr": PIPE, "text": True}, {"stdout": PIPE, "stderr": STDOUT}))
def test_box_venv_link_refusal_says_bwraps_words(wall, monkeypatch, kw):  # noqa: F811
    fake_bwrap(wall, monkeypatch, "echo first >&2; echo 'bwrap: the reason' >&2; echo >&2; exit 1")
    assert refused(wall, **kw) == "the box did not start: bwrap ended (exit 1): bwrap: the reason"


def test_box_venv_link_refusal_of_the_real_bwrap(wall):  # noqa: F811
    b = box.Box(cfg(), tool_paths=[], at=[("/nonexistent/here", "/tmp/x")])
    with pytest.raises(box.BoxError, match=r"exit 1\): bwrap: .*/nonexistent/here.*No such file"):
        run(b, ["true"])


def test_box_venv_link_refusal_is_short_and_ends_with_the_reason(wall, monkeypatch):  # noqa: F811
    fake_bwrap(wall, monkeypatch, "printf 'bwrap: %02000d\\033[31m: No such file\\n' 7 >&2; exit 1")
    text = refused(wall, stderr=PIPE)
    assert text.startswith("the box did not start: bwrap ended (exit 1): bwrap: 0") and text.endswith("?[31m: No such file")


@pytest.mark.parametrize("words", ("echo 'bwrap: the reason' >&2; ", ""))
def test_box_venv_link_refusal_does_not_wait_for_an_open_pipe(wall, monkeypatch, words):  # noqa: F811
    holder = wall.tmp / "holder"
    fake_bwrap(wall, monkeypatch, "/usr/bin/python3 -c 'import os, time; os.closerange(3, 256); time.sleep(60)' & "
               f"echo $! > {holder}; {words}sleep 0.3; exit 3")
    t = time.monotonic()
    try:
        text = refused(wall, stderr=PIPE)
        assert time.monotonic() - t < 30
    finally:
        os.kill(int(holder.read_text()), signal.SIGKILL)        # it was still there, with the pipe open
    assert ("exit 3): bwrap: the reason" if words else "its own words are in the error output") in text


def test_box_venv_link_refusal_without_a_pipe(wall, monkeypatch, tmp_path):  # noqa: F811
    fake_bwrap(wall, monkeypatch, "echo 'bwrap: the reason' >&2; exit 3")
    with open(tmp_path / "log", "w") as fh:
        assert "its own words are in the error output" in refused(wall, stderr=fh)
    assert "the reason" in (tmp_path / "log").read_text()
