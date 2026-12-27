# -*- coding: utf-8 -*-
"""A boxed merge suite keeps the times of its files from run to run: without them the long ones start last. That folder is the only place it
got for it (`box_bind.suite_times`)."""
import os

import pytest

from box_world import ask, cfg, real_box, world  # noqa: F401  (world: a fixture)
from ccbridge import box, box_bind

WRITES = """got = []
for d in A[0]:
    try:
        with open(d + '/new', 'w') as fh:
            fh.write('x')
        got.append(d)
    except OSError:
        pass
print(json.dumps(got))"""


@pytest.fixture
def cache(world, monkeypatch):  # noqa: F811
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    return world.user / ".cache"


@real_box
def test_the_suite_writes_its_times_and_nothing_else(world, cache):  # noqa: F811
    (cache / "ccbridge" / "pg-18").mkdir(parents=True)
    times = cache / "ccbridge" / "suite-times"
    b = box.suite(cfg(), str(world.wt))
    asked = [str(p) for p in (world.wt, times, cache / "ccbridge", cache / "ccbridge" / "pg-18", world.dotgit, world.other)]
    assert ask(b, WRITES, asked) == [str(world.wt), str(times)]
    assert (times / "new").read_text() == "x"                   # on the disk: the next run's box shows it
    assert ask(box.suite(cfg(), str(world.wt)), "print(json.dumps(os.listdir(A[0])))", str(times)) == ["new"]
    assert sorted(p.parent for p in world.user.rglob("new")) == sorted([times, world.wt])       # what else it wrote was the box's own


@real_box
def test_no_other_box_writes_the_times(world, cache):  # noqa: F811
    times = cache / "ccbridge" / "suite-times"
    times.mkdir(parents=True)
    assert ask(box.checked(cfg(), str(world.wt)), WRITES, [str(world.wt), str(times)]) == [str(world.wt)]


def test_only_that_folder_is_added(world, cache):  # noqa: F811
    assert box.suite(cfg(), str(world.wt)).write == [str(world.wt), os.path.realpath(cache / "ccbridge" / "suite-times")]


@pytest.mark.parametrize("name", ["ccbridge", "ccbridge/suite-times"])
def test_a_link_is_not_followed(world, cache, name):  # noqa: F811
    aim = world.user / "aim"
    aim.mkdir()
    link = cache / name
    link.parent.mkdir(parents=True)
    link.symlink_to(aim)
    assert box_bind.suite_times() == [] and not list(aim.iterdir())
    assert box.suite(cfg(), str(world.wt)).write == [str(world.wt)]


def test_a_cache_elsewhere_and_one_that_cannot_be_made(world, cache, monkeypatch):  # noqa: F811
    monkeypatch.setenv("XDG_CACHE_HOME", str(world.tmp / "x"))
    want = os.path.join(os.path.realpath(world.tmp), "x", "ccbridge", "suite-times")
    assert box_bind.suite_times() == [want] and os.path.isdir(want)
    monkeypatch.setenv("XDG_CACHE_HOME", str(world.file(world.tmp / "file", "")))
    assert box_bind.suite_times() == []
