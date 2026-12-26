# -*- coding: utf-8 -*-
"""A test's folder on the disk, for what a container mounts. Not below /tmp: the Docker daemon looks a path up in the machine's own
/tmp, and a suite may have a private one (tests/suite_tmp.py); there the mount fails, or the daemon makes the folder, as root.

    with disk_dir.folder() as d: ...

It is removed at the end. A killed run's goes with the next `folder()`; a running one's never does: its lock is held."""
import contextlib
import fcntl
import glob
import os
import shutil
import tempfile
import time

PREFIX = "/var/tmp/ccb-disk-test-"


def held(d):
    """The folder `d` with its lock held (an open fd), None when another run holds it or it is gone."""
    fd = None
    try:
        fd = os.open(d, os.O_RDONLY | os.O_NOFOLLOW)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        if fd is not None:
            os.close(fd)
        return None


def own(d):
    """The lock of a folder this run has just made. It waits: another run's sweep may hold it for a moment, to look at its age."""
    fd = os.open(d, os.O_RDONLY | os.O_NOFOLLOW)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def sweep():
    """The folders of killed runs: nobody holds them, and they are older than the moment between making and locking one."""
    for d in glob.glob(PREFIX + "*"):
        fd = held(d)
        if fd is not None:
            st = os.fstat(fd)
            if st.st_uid == os.getuid() and time.time() - st.st_mtime > 60:
                shutil.rmtree(d, ignore_errors=True)
            os.close(fd)


@contextlib.contextmanager
def folder():
    sweep()
    d = tempfile.mkdtemp(prefix=os.path.basename(PREFIX), dir=os.path.dirname(PREFIX))
    lock = own(d)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)
        os.close(lock)
