"""The host's side of `run.sh`: starts the machine of tests/vm/host.py, puts guest/ into it, runs the cases, resets it hard between two steps, and
writes result.json from what the guest measured. The machine and its disk go at every end; the image and the raw log stay in the output folder."""
import datetime
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.append(str(HERE / "guest"))
import check  # noqa: E402
import host  # noqa: E402
import spin  # noqa: E402

host.CPUS, host.MEMORY = 8, 12288
PY = "/opt/venv/bin/python -u /opt/trial/"
RESULT = HERE / check.RESULT


def step(m, what, command, limit, fetch=None):
    """`fetch` brings what the guest has recorded so far, so that a machine that dies later cannot take it along."""
    host.say(what)
    t = time.monotonic()
    code = m.ssh(command, limit)
    host.say(f"  {'done' if code == 0 else f'ENDED WITH {code}'} after {time.monotonic() - t:.0f} s")
    if fetch:
        fetch()
    if code:
        raise RuntimeError(f"{what}: ended with {code} (see the raw log)")


def crash(m, key, boot, silent):
    """The kernel's own way to stop at once: nothing is flushed, no service is told. `b` starts anew, `o` switches off."""
    host.say(f"hard {'reset' if key == 'b' else 'power off'}; nobody signs in for {silent:.0f} s")
    m.ssh(f"(sleep 0.2; echo {key} > /proc/sysrq-trigger) >/dev/null 2>&1 &", 60)
    if key == "o":
        m.proc.wait(120)
    time.sleep(max(0, silent))
    if key == "o":
        m.start()
    return m.wait(3000, boot)


def run_case(m, case, boot, fetch):
    """-> the boot id afterwards"""
    drive = PY + "drive.py "
    if case == "access":
        step(m, case, PY + "access.py", 3600, fetch)
    elif case == "reboot":
        for n in (1, 2, 3):
            step(m, f"reboot {n}: before", f"{drive}reboot_before {n}", 1800)
            boot = crash(m, "b", boot, 180 if m.kvm else 480)
            step(m, f"reboot {n}: after", f"{drive}reboot_after {n}", 5400, fetch)
    elif case == "limit":
        step(m, "limit: the machine on", drive + "limit_on", 5400, fetch)
        for n in (1, 2):
            step(m, f"limit {n}: before", f"{drive}limit_off_before {n}", 1800)
            over = json.loads(m.read(f"cat /root/out/plan-limit{n}.json"))["over"]
            boot = crash(m, "o", boot, over - time.time())
            step(m, f"limit {n}: after", f"{drive}limit_off_after {n}", 5400, fetch)
    else:
        step(m, case, drive + case, 6 * 3600, fetch)
    return boot


def collect(m, case):
    """The runs the guest has recorded; [] also when it does not answer."""
    out = []
    for ln in m.read(f"cat /root/out/{case}.jsonl", 300).splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:                      # cut off by a reset: a run that went wrong, not one to leave out
            out.append({"run": "a line that cannot be read", "ok": False, "numbers": {"readable": False}, "evidence": ln[:200]})
    return out


def alternative():
    """Read, not run: what today's recovery does in the same cases. Each row's quoted words must stand in the file it names."""
    runs = []
    for row in json.loads((HERE / "alternative.json").read_text()):
        found, missing = [], []
        for file, text in row["cites"]:
            nums = [i for i, ln in enumerate((host.ROOT / file).read_text().splitlines(), 1) if text in ln]
            (found if nums else missing).append(f"{file}:{nums[0]}" if nums else f"{file}: {text}")
        runs.append({"run": f"{row['case']}: {row['what']}", "ok": not missing, "numbers": {"covered": row["covered"], "lines_needed": row["lines"]},
                     "evidence": row["why"] + " " + ", ".join(found) + (" NOT FOUND: " + ", ".join(missing) if missing else "")})
    return runs


def code_lines(name):
    out, doc = 0, False
    for ln in (HERE / "guest" / name).read_text().splitlines():
        ln = ln.strip()
        quotes = ln.count('"""')
        if not doc and not quotes and ln and not ln.startswith("#"):
            out += 1
        doc = doc != (quotes % 2 == 1)
    return out


def load(sha, out):
    """The result so far while the files are the same: new runs are added to it. One of other files is copied to `out` before it is replaced."""
    if RESULT.exists():
        old = json.loads(RESULT.read_text())
        if old.get("sha256") == sha:
            return old
        out.mkdir(parents=True, exist_ok=True)
        aside = out / f"result-{str(old.get('sha256'))[:12]}.json"
        shutil.copyfile(RESULT, aside)
        host.say(f"the files have changed since {RESULT.name} was measured; it is kept as {aside}")
    return {"cases": {}}


def save(result, case, runs, error=None):
    """Adds the runs to those the case has: a case that is run again does not lose a run that failed."""
    if error or not runs:
        runs = runs + [{"run": "the case itself", "ok": False, "numbers": {"completed": False}, "evidence": error or "it ended without a result: see the raw log"}]
    now = f"{datetime.datetime.now():%Y-%m-%d %H:%M}"
    earlier = [] if case == "alternative" else result["cases"].get(case, {}).get("runs", [])        # that one is read, not measured
    runs = earlier + [{**r, "recorded": now} for r in runs]
    numbers = {"runs": len(runs), "passed": sum(r["ok"] for r in runs)}
    if case == "cost":
        numbers.update(worker_code_lines=code_lines("worker.py"), claim_and_runner_code_lines=code_lines("job.py"), new_services=2, new_databases=2, host_loop_s=spin.seconds(),
                       certificates_to_renew=3, authorities_to_renew=2)
    result["cases"][case] = {"verdict": check.verdict(runs), "numbers": numbers, "runs": runs,
                             "evidence": f"{numbers['passed']} of {len(runs)} runs passed" + "".join(f"; failed: {r['run']}" for r in runs if not r["ok"])[:500]}
    tmp = RESULT.with_name(".result.part")
    tmp.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, RESULT)


def stop(*_):
    raise SystemExit("stopped")


def main(argv):
    if len(argv) > 1 or (argv and argv[0] not in check.CASES):
        print("usage: run.sh [" + "|".join(check.CASES) + "]", file=sys.stderr)
        return 2
    cases, sha = argv or list(check.CASES), check.digest()
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    out = Path(os.environ.get("VM_OUT") or host.ROOT / "tmp" / "vm-temporal").resolve()
    result = load(sha, out)
    result.update(sha256=sha, date=f"{datetime.date.today()}", releases={
        "temporal": "1.33.0", "temporalio (Python)": "1.38.0", "postgres": "18.7 (image postgres:18.7-trixie)", "machine": host.IMAGE})
    inside = [c for c in cases if c != "alternative"]
    if not inside:
        save(result, "alternative", alternative())
        return 0
    out.mkdir(parents=True, exist_ok=True)
    tmp, m = Path(tempfile.mkdtemp(prefix="trial-", dir=out)), None
    raw = out / f"{argv[0] if argv else 'all'}-{datetime.datetime.now():%Y%m%d-%H%M%S}.log"
    log, todo, stopped = open(raw, "w"), list(inside), False
    try:
        img, _ = host.image(out / "image")
        m = host.Machine(tmp, img, log)
        result["machine"] = {"cpus": host.CPUS, "memory_mb": host.MEMORY, "kvm": m.kvm}
        host.say(f"the machine starts, {'with KVM' if m.kvm else 'emulated (slow)'}; raw log: {raw}")
        m.start()
        boot = m.wait(3000)
        m.put(HERE / "guest")
        step(m, "setup", "sh /root/trial/setup.sh", 4 * 3600)
        while todo:
            case, error, over, runs = todo.pop(0), None, None, []

            def fetch(case=case, runs=runs):
                got = collect(m, case)
                if len(got) >= len(runs):               # the guest's file only grows; no answer is no news
                    runs[:] = got
            try:
                boot = run_case(m, case, boot, fetch)
            except (Exception, SystemExit) as e:  # noqa: BLE001 - the case has failed; the next ones are measured all the same
                error, over = f"{type(e).__name__}: {e}", e if isinstance(e, SystemExit) else None
                try:
                    fetch()
                except (Exception, SystemExit) as e2:  # noqa: BLE001 - what came earlier is kept
                    host.say(f"nothing more came from the machine: {type(e2).__name__}: {e2}")
                    over = over or (e2 if isinstance(e2, SystemExit) else None)
            save(result, case, runs, error)
            host.say(f"{case}: {result['cases'][case]['verdict']}, {result['cases'][case]['evidence']}")
            if over:
                raise over
            if error:
                boot = m.wait(600)                      # a machine that is gone must not fail the cases that were never started
        if "alternative" in cases:
            save(result, "alternative", alternative())
    except (Exception, SystemExit) as e:  # noqa: BLE001
        stopped = True
        print(f"stopped by {type(e).__name__}: {e}; not started, so nothing is written for: {', '.join(todo) or 'none'}", file=sys.stderr, flush=True)
    finally:
        if m:
            with_log = "journalctl -b -u temporal -u trial-worker@1 -u docker --no-pager | tail -n 300"
            if m.proc and m.proc.poll() is None:
                try:
                    m.ssh(with_log, 60)
                except Exception:  # noqa: BLE001 - only words for the log
                    pass
            m.end()
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)
    host.say(f"the machine and its files are gone; kept: {out} (the image and the raw logs)")
    return 1 if stopped or check.faults(result, cases, sha) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
