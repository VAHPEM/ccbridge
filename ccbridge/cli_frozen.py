# -*- coding: utf-8 -*-
"""CLI: `refresh-frozen [--dry-run] [--source DIR]`: copy the source repo's `beacon/` and `labhand/` (config
`frozen_source`, default: labhand beside the main checkout, else ~/labhand) into beacon_home (the frozen copy every job runs) with
`rsync -a --exclude __pycache__` (no --delete), and record `<beacon_home>/FROZEN.json` (source, commit, dirty,
time); then beacon_home's `.env` and `.ssh_keys` become links to the source's where missing or dead (`_links`).
Refused inside a worker and while any ccbridge job is live (starting included); the check and the copy
run under `resources.lock()`, which every job start holds from its checks until its meta is written, so no job
starts mid-copy. `frozen_row` is doctor's INFO line."""
import json
import os
import shutil
import subprocess
import time

from . import config, jobs, labcheck, orchestrator, resources, siblings
from .orchestrator import OperationFailed, OrchestratorError
from .cli_base import UsageError

PARTS = ("beacon", "labhand")
FROZEN = "FROZEN.json"


def _paths(cfg, source=None):
    src = os.path.realpath(config.expand(source or cfg.get("frozen_source") or siblings.locate("~/labhand")))
    dst = os.path.realpath(config.expand(cfg["beacon_home"]))
    missing = [p for p in PARTS if not os.path.isdir(os.path.join(src, p))]
    if missing:
        raise UsageError(f"source {src} has no {', '.join(p + '/' for p in missing)} (config key frozen_source "
                         "or --source)")
    if not os.path.isdir(dst):
        raise UsageError(f"beacon_home {dst} is not a directory")
    if orchestrator.inside(dst, src) or orchestrator.inside(src, dst):
        raise UsageError(f"source {src} and beacon_home {dst} overlap")
    return src, dst


def _rsync(src, dst, part, dry):
    rsync = shutil.which("rsync")
    if not rsync:
        raise OperationFailed("rsync not found on PATH")
    cmd = [rsync, "-a", "--exclude", "__pycache__"] + (["--dry-run", "--itemize-changes"] if dry else []) + \
        [os.path.join(src, part) + "/", os.path.join(dst, part) + "/"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise OperationFailed(f"rsync {part}/ failed: {e}")
    if p.returncode != 0:
        raise OperationFailed(f"rsync {part}/ exited {p.returncode}: {(p.stderr or p.stdout).strip()[-800:]}"
                              + ("" if dry else f"; {dst}/{part} may be partly copied, FROZEN.json not written"))
    return [ln for ln in p.stdout.splitlines() if ln.strip()]


def source_state(src):
    """(commit, dirty) of the source checkout's copied parts; (None, None) when it is not a git checkout."""
    def git(*a):
        return subprocess.run(["git", "-C", src, *a], capture_output=True, text=True, timeout=60)
    try:
        head = git("rev-parse", "HEAD")
        if head.returncode != 0:
            return None, None
        st = git("status", "--porcelain", "--", *PARTS)
        return head.stdout.strip(), bool(st.stdout.strip()) if st.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None, None


def _links(src, dst, dry=False):
    """beacon_home's `.env` and `.ssh_keys` lead to the source's (beacon's VM check finds the lab by them): a missing or
    dead link is made anew, a link that works stays, a real file or folder is never replaced. -> lines to print"""
    out = []
    for name in labcheck.LINKS:
        link, target = os.path.join(dst, name), os.path.join(src, name)
        if os.path.lexists(link) and not os.path.islink(link):
            out.append(f"{link} is a real {'folder' if os.path.isdir(link) else 'file'}, not a link: left as it is")
        elif os.path.exists(link):
            continue
        elif not os.path.exists(target):
            out.append(f"{link} not linked: {target} does not exist")
        elif dry:
            out.append(f"would link {link} -> {target}")
        else:
            try:
                if os.path.islink(link):
                    os.unlink(link)         # dead
                os.symlink(target, link)    # never over anything: fails when something is there meanwhile
            except OSError as e:
                raise OperationFailed(f"beacon/ and labhand/ were copied, but {link} could not be linked: {e}")
            out.append(f"linked {link} -> {target}")
    return out


def _live():
    return jobs.active_jobs()     # starting included: a start that wrote its meta before we took the lock


def cmd_refresh_frozen(args):
    orchestrator.refuse_inside_worker()
    cfg = config.load()
    src, dst = _paths(cfg, getattr(args, "source", None))
    commit, dirty = source_state(src)
    what = f"{src} ({commit[:10] if commit else 'not a git checkout'}{', dirty' if dirty else ''})"
    if args.dry_run:
        live = _live()
        print(f"dry run: would copy {what} -> {dst} (rsync -a --exclude __pycache__, no --delete)")
        if live:
            print(f"would be refused now: {len(live)} live job(s): {', '.join(j.id for j in live)}")
        for part in PARTS:
            lines = _rsync(src, dst, part, dry=True)
            print(f"{part}/: {len(lines)} change(s)" + "".join(f"\n  {ln}" for ln in lines))
        for ln in _links(src, dst, dry=True):
            print(ln)
        return 0
    with resources.lock():      # every job start holds it from its checks until its meta is written
        live = _live()
        if live:
            raise OrchestratorError(f"refused: {len(live)} ccbridge job(s) live ({', '.join(j.id for j in live)}): "
                                    "the frozen copy may only change while no job runs. Nothing was copied")
        counts = {part: len(_rsync(src, dst, part, dry=False)) for part in PARTS}
        rec = {"source": src, "commit": commit, "dirty": dirty, "time": jobs.now_iso(), "ts": time.time(),
               "parts": list(PARTS), "beacon_home": dst}
        jobs.write_json(os.path.join(dst, FROZEN), rec)
        links = _links(src, dst)
    print(f"copied {what} -> {dst} ({', '.join(p + '/' for p in counts)}; rsync -a --exclude __pycache__)")
    print(json.dumps(rec, indent=2, ensure_ascii=False))
    for ln in links:
        print(ln)
    return 0


def frozen_row(cfg):
    """doctor's INFO about the frozen copy: (detail) from <beacon_home>/FROZEN.json."""
    p = os.path.join(config.expand(cfg["beacon_home"]), FROZEN)
    try:
        with open(p, encoding="utf-8") as fh:
            rec = json.load(fh)
    except FileNotFoundError:
        return "no FROZEN.json (never refreshed by `ccbridge refresh-frozen`)"
    except (OSError, ValueError) as e:
        return f"{p} unreadable: {e}"
    if not isinstance(rec, dict):
        return f"{p} unreadable: not an object"
    c = rec.get("commit")
    return (f"{(c or '?')[:10]}{' (dirty)' if rec.get('dirty') else ''} from {rec.get('source')} at "
            f"{rec.get('time')}")
