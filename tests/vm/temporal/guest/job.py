"""The fake job. `job.py FOLDER ATTEMPT` is its runner: detached, of its own session, it outlives whoever started it. What it does is counted in
two append-only files, never in what Temporal says.

The part that makes a start safe to repeat is here and is ours, not Temporal's: a kernel lock that lives as long as the runner, and one claim
file for each attempt, made once (O_EXCL). A second runner for the same attempt ends before it has written "started"."""
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path("/srv/trial")
JOBS, STARTS, ENDS, NOTICED = HOME / "jobs", HOME / "starts.log", HOME / "ends.log", HOME / "noticed.log"


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()[:8]


def append(path, *words):
    """One line, on the disk before anything else happens: a hard reset must not take it back."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (" ".join(str(w) for w in words) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, obj):
    tmp = path.with_name(path.name + f".{os.getpid()}")
    with open(tmp, "w") as fh:
        json.dump(obj, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


def read(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def create(job_id, seconds, limits=()):
    """The job's folder. `limits`: for each attempt in turn, the time at which its usage limit is over."""
    d = JOBS / job_id
    d.mkdir()
    write(d / "job.json", {"seconds": seconds, "limits": list(limits)})
    sync_dir(JOBS)


def locked(d):
    """Does a runner of this job live? The kernel says it: a dead process holds no lock, and no reused pid can lie."""
    with open(d / "lock", "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def state(job_id, n):
    """Of attempt n: (what, at), what = new | runs | done | limit | died."""
    d = JOBS / job_id
    for last in (False, True):              # the end is read again after the lock was free: the runner may have ended in between
        end = read(d / f"end-{n}.json")
        if end:
            return end["what"], end.get("at", 0)
        if not last and locked(d):
            return "runs", 0
    return ("died" if (d / f"claim-{n}").exists() else "new"), 0


def spawn(job_id, n):
    """Detached as `jobs._DETACH` does it: a session of its own, no inherited pipe, its parent gone at once."""
    code = "import subprocess, sys; p = subprocess.Popen(sys.argv[1:], start_new_session=True); p.returncode = 0"
    subprocess.run([sys.executable, "-I", "-S", "-c", code, "/usr/bin/python3", "-I", "-S", __file__, str(JOBS / job_id), str(n)], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/", timeout=60)


def main(folder, n):
    d, n = Path(folder), int(n)
    lock = open(d / "lock", "a")
    until = time.monotonic() + 20
    while True:                             # whoever looks takes it for a moment, so one refusal says nothing
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() > until or (d / f"claim-{n}").exists():
                return 3
            time.sleep(0.05)
    if (d / f"claim-{n + 1}").exists():     # a start that comes much too late
        return 5
    try:
        os.close(os.open(d / f"claim-{n}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return 4
    sync_dir(d)
    write(d / "runner.json", {"pid": os.getpid(), "attempt": n})
    append(STARTS, "started", d.name, n, f"{time.time():.3f}", boot())
    job = read(d / "job.json")
    done = (read(d / "progress.json") or {}).get("done", 0)          # it goes on where the one before it stopped
    limit = job["limits"][n - 1] if len(job["limits"]) >= n else None
    while done < (job["seconds"] / 2 if limit else job["seconds"]):
        time.sleep(1)
        done += 1
        write(d / "progress.json", {"done": done})
    end = {"what": "limit", "at": limit} if limit else {"what": "done"}
    append(ENDS, "ended", d.name, n, f"{time.time():.3f}", end["what"], done)
    write(d / f"end-{n}.json", end)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
