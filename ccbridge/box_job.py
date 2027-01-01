# -*- coding: utf-8 -*-
"""A job's child in its box (`runner.spawn_child`, only when the box is on): the login's copy first (`box_login`: it refuses a
second runner of the job before that touches the first one's lab), then the lab side (`labside`) or the server of the real screen
(`realscreen`), then the worker (`box.worker`).
One of them missing: nothing is started, what stands is taken down (fail closed)."""
import os

from . import accounts, box, box_login, demo_room, desk, labside


class Beside:
    """What runs for the job beside its child; `stop` at the job's end."""

    def __init__(self):
        self.parts = []

    def stop(self):
        while self.parts:
            try:
                self.parts.pop().stop()
            except Exception:       # noqa: BLE001 - the end of a job never waits for one of its helpers
                pass


def start(job, cmd, state, **kw):
    """`subprocess.Popen` of the worker's `cmd` in its box; `state["beside"]`: what to stop later."""
    meta, cfg = job.meta, state["cfg"]
    up = state["beside"] = Beside()
    try:
        lab = login = None
        account = accounts.of(meta)
        if os.path.exists(box_login.login_file(account)):
            login = box_login.Login(job.id, meta.get("claude"), account)
            up.parts.append(login)
            login.start()
        if labside.needed(meta):
            lab = labside.Lab(job, meta, cfg)
            up.parts.append(lab)
            lab.start(kw["env"])
            cmd = labside.with_relay(cmd, meta, job.id)
        real = None
        if desk.real_given(meta):           # never with a lab side: `desk.refusal`
            from . import realscreen
            real = realscreen.Side(job, meta, cfg)
        room = demo_room.Room()
        up.parts.append(room)
        b = box.worker(job, meta, cfg, login, lab or real, room.path)
        if real:
            real.worker = b
            up.parts.append(real)
            real.start(kw["env"])
            cmd = labside.with_relay(cmd, meta, job.id, desk.REAL)
        if state.get("broker"):
            b.read.append(os.path.dirname(state["broker"].sock))        # `ccbridge test`: a mount of its own, so nobody replaces it
        if state.get("api"):
            b.read.append(state["api"].folder)      # the way to the API: a socket and this job's token (`api_relay`), no key
        if lab:
            b.symlinks[os.path.join(os.path.expanduser("~"), labside.DOWNLOADS)] = str(job.p("downloads"))
        return box.popen(b, cmd, leader=True, **kw)
    except BaseException as e:
        up.stop()
        if isinstance(e, OSError) and not isinstance(e, box.BoxError):
            raise box.BoxError(f"the box did not start: {e}") from e
        raise
