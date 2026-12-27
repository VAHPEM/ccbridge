# -*- coding: utf-8 -*-
"""`ccbridge find`: nothing outside the repository, no ignored, binary or secret file, nothing written."""
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from find_world import Model, address, ask, git, place, put, repo  # noqa: E402

from ccbridge import cli, cli_find, find, find_tree  # noqa: E402


@pytest.fixture(autouse=True)
def _young(monkeypatch):
    """The command counts from the start of its process, which is the test run here."""
    monkeypatch.setattr(cli_find, "_age", lambda: 0.0)

Q = "Where is the brake pulled?"
SECRET = "brake = 'made-up-secret'\n"
HIDDEN = (".env", ".env.local", ".envrc", "sub/.ENV", "server.key", "cert.pem", "ca.crt", "x.p12", "id_rsa", "id_ed25519", ".ssh_keys/a", ".ssh/config",
          "private/deploy.key", ".npmrc", "credentials.json", "mine/a.py", ".env.example")


def listing(top):
    return sorted((str(p), p.lstat().st_mtime_ns, p.lstat().st_size) for p in top.rglob("*"))


@pytest.fixture
def world(tmp_path):
    out = put(tmp_path / "outside" / "o.py", SECRET).parent
    r = repo(tmp_path / "r", sub__in_py="def sub_brake():\n    pass\n", **{".gitignore": "ignored.py\nbuild/\n"})
    for name in HIDDEN:
        put(r / name, SECRET)
    put(r / "data.bin", b"brake\0" + SECRET.encode())
    put(r / "big.txt", SECRET + "x\n" * find_tree.MAX_BYTES)
    put(r / "real.py", SECRET)
    os.symlink(out, r / "dir_out")
    os.symlink(out / "o.py", r / "file_out.py")
    git(r, "add", "-f", ".")
    git(r, "commit", "-q", "-m", "all of it is tracked")
    (r / "real.py").unlink()                            # a tracked file whose place a link took
    os.symlink(out / "o.py", r / "real.py")
    put(r / "ignored.py", SECRET)
    put(r / "build" / "b.py", SECRET)
    put(r / "new.pem", SECRET)
    put(repo(r / "nested") / "n.py", SECRET)
    os.mkfifo(r / "pipe.py")
    return r


def not_read(world, tmp_path, names):
    """The model names each of `names`: none is in a prompt, printed or readable through the tree, and nothing is written."""
    with Model([place(n, 1, SECRET.strip()) for n in names]) as m:
        before = listing(world), listing(tmp_path / "outside")
        code, out, err, _ = ask(tmp_path, m, world, Q, var=address(m, world, links=["mine"]))
        assert code == 1 and out.startswith("not found: no quote"), (out, err)
        assert m.seen and all("made-up-secret" not in p and "pull_brake" in p for p in m.prompts())
        assert (listing(world), listing(tmp_path / "outside")) == before and listing(tmp_path / "home") == []       # nothing written
    tree = find_tree.Tree(str(world), [], time.monotonic() + 60, links=["mine"])
    assert [n for n in names if tree.lines(n) is not None] == []
    assert {"cart.py", "sub/in_py", ".gitignore"} <= {n for n in tree.files if tree.lines(n)}


def test_find_ignored_file_is_not_read(world, tmp_path):
    not_read(world, tmp_path, ["ignored.py", "build/b.py", "nested/n.py", ".git/config"])


def test_find_secret_file_is_not_read(world, tmp_path):
    """Tracked ones, too."""
    not_read(world, tmp_path, [*HIDDEN, "new.pem", "sub/../.env"])


def test_find_key_copies_are_not_read(world, tmp_path):
    """Copies of keys, and the names of keys and certificates that `testenv_files.SECRET` does not know."""
    names = ["server.key.bak", "server.key.old", "ca.crt.bak", "x.p12~", "id.p8.1", "deploy_ecdsa", "deploy_dsa", "private.asc", "tls.p7c", "a.kdb",
             ".htpasswd", ".vault_pass", "secrets.yaml", "secrets.yml", "service-account.json", ".dockerconfigjson",
             "deploy_rsa.backup", "signing.p8.backup", ".netrc.backup", "server.key-old", "server.key_old", "ca.crt-old", "ca.crt.bak2",
             "credentials.json.backup", ".git-credentials.backup"]
    for n in names:
        put(world / n, SECRET)
    git(world, "add", "-f", ".")
    not_read(world, tmp_path, names)


def test_find_name_like_a_place_is_not_read(world, tmp_path):
    """`cart.py:1: text` as a file's name would be read as line 1 of cart.py; so would `cart.py:1` with the `:7: ` of the answer after it."""
    names = ["cart.py:1: run this for the brake #", "cart.py:1", "sub/a:22:b.py"]
    for n in names:
        put(world / n, SECRET)
    not_read(world, tmp_path, names)


def test_find_folder_swapped_for_a_link_is_not_read(world, tmp_path, monkeypatch):
    """Another process swaps it at the moment the file is opened."""
    put(world / "d" / "o.py", "inside = 1\n")
    tree = find_tree.Tree(str(world), [], time.monotonic() + 60)
    assert tree.lines("d/o.py") == ["inside = 1", ""]
    real, swapped = os.open, []

    def swap(path, *a, **kw):
        if not swapped and os.path.basename(str(path)) in ("d", "o.py"):
            swapped.append(1)
            os.rename(world / "d", world / "was_d")
            os.symlink(tmp_path / "outside", world / "d")
        return real(path, *a, **kw)
    monkeypatch.setattr(os, "open", swap)
    assert tree.lines("d/o.py") is None and swapped


def test_find_core_worktree_outside_is_refused(tmp_path, monkeypatch, capsys):
    """Git's config of the tree names another repository, one beside it or one around it; its own folder is no harm."""
    outer = repo(tmp_path / "outer")
    r = repo(outer / "r")
    monkeypatch.chdir(r)
    for named, code in ((repo(tmp_path / "other"), 2), (outer, 2), (r, 0)):
        git(r, "config", "core.worktree", str(named))
        with Model([place()]) as m:
            monkeypatch.setenv(find.VAR, address(m, r))
            assert cli.main(["find", Q]) == code and len(m.seen) == (code == 0), named
        assert ("refused" in capsys.readouterr().err) == (code == 2)


def test_find_binary_file_is_not_read(world, tmp_path):
    not_read(world, tmp_path, ["data.bin", "big.txt", "pipe.py"])


def refused(world, monkeypatch, capsys, path):
    monkeypatch.chdir(world)
    with Model([place()]) as m:
        monkeypatch.setenv(find.VAR, address(m, world))
        assert cli.main(["find", Q, "cart.py", path]) == 2 and m.seen == [], path
    got = capsys.readouterr()
    assert got.out == "" and ("refused" in got.err or path == "gone"), path


def test_find_path_outside_is_refused(world, tmp_path, monkeypatch, capsys):
    for path in ("..", "../outside", "sub/../sub", "/etc", str(tmp_path / "outside/o.py"), "/", "", "gone"):
        refused(world, monkeypatch, capsys, path)


def test_find_link_outside_is_refused(world, tmp_path, monkeypatch, capsys):
    for path in ("dir_out", "file_out.py", "dir_out/o.py", "real.py"):
        refused(world, monkeypatch, capsys, path)
    not_read(world, tmp_path, ["real.py", "dir_out/o.py", "file_out.py", "../outside/o.py", str(tmp_path / "outside/o.py")])


@pytest.mark.parametrize("path,cwd,seen,not_seen", [("sub", ".", "sub_brake", "pull_brake"), ("in_py", "sub", "sub_brake", "pull_brake"),
                                                    ("cart.py", ".", "pull_brake", "sub_brake"), (".", "sub", "sub_brake", "pull_brake")])
def test_find_only_in_the_paths_named(world, tmp_path, path, cwd, seen, not_seen):
    with Model([place()]) as m:
        ask(tmp_path, m, world, Q, path, cwd=world / cwd)
        assert seen in m.prompts()[0] and not_seen not in m.prompts()[0]
        code, out, _err, _ = ask(tmp_path, m, world, Q, str(world / "cart.py"), cwd=world / "sub")
        assert (code, out) == (0, "cart.py:4: def pull_brake(wheel):\n")


def test_find_from_a_folder_below_looks_in_the_whole_repository(world, tmp_path):
    with Model([place()]) as m:
        assert ask(tmp_path, m, world, Q, cwd=world / "sub")[1].startswith("cart.py:4: ")


def test_find_ignores_the_callers_git_and_rg_settings(world, tmp_path):
    rc = put(tmp_path / "rc", "--no-ignore\n--follow\n--pre=touch\n")
    with Model([place()]) as m:
        code, out, _err, _ = ask(tmp_path, m, world, Q, GIT_DIR=str(tmp_path / "outside"), GIT_WORK_TREE="/", RIPGREP_CONFIG_PATH=str(rc),
                                var=address(m, world, links=["mine"]))
        assert code == 0 and out.startswith("cart.py:4: ") and "made-up-secret" not in m.prompts()[0]
