#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The host's side of `tests/vm/run.sh`: checks the image, starts the machine, carries this tree into it, runs `guest/` there as root, writes the
result. The machine, its disk and its port go at every end. Nothing of this host's ccbridge is read or touched. Standard library only."""
import datetime
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import review_need  # noqa: E402

SITE = "https://cloud-images.ubuntu.com/releases/resolute/release"
IMAGE = "ubuntu-26.04-server-cloudimg-amd64.img"
KEYRING = "/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg"
PARTS = {"quick": 300, "attacks": 0, "hour": 3600}          # part -> seconds of work of both people
CPUS, MEMORY, DISK = 4, 8192, "24G"


def say(text):
    print(f"{datetime.datetime.now():%H:%M:%S} {text}", flush=True)


def sh(*argv, **kw):
    return subprocess.run([str(a) for a in argv], check=True, **{"stdin": subprocess.DEVNULL, **kw})


# --- the image --------------------------------------------------------------------------------------------------------------
def image(cache):
    """The distribution's image, its sum checked against the list that the distribution signed."""
    cache.mkdir(parents=True, exist_ok=True)
    given = os.environ.get("VM_IMAGE")
    p = Path(given).resolve() if given else cache / IMAGE
    for name in ("SHA256SUMS", "SHA256SUMS.gpg"):
        sh("curl", "-fsS", "-m", "60", "-o", cache / name, f"{SITE}/{name}")
    sh("gpgv", "--keyring", KEYRING, cache / "SHA256SUMS.gpg", cache / "SHA256SUMS", stderr=subprocess.DEVNULL)
    want = [ln.split()[0] for ln in (cache / "SHA256SUMS").read_text().splitlines() if ln.split()[1].lstrip("*") == IMAGE]
    if not p.exists():
        say(f"fetching {IMAGE}")
        sh("curl", "-fsS", "-m", "3000", "-o", f"{p}.part", f"{SITE}/{IMAGE}")
        os.rename(f"{p}.part", p)
    got = sh("sha256sum", p, stdout=subprocess.PIPE, text=True).stdout.split()[0]
    if [got] != want:
        raise SystemExit(f"{p} is not the image that the distribution signed: nothing was started")
    return p, got


# --- the machine ------------------------------------------------------------------------------------------------------------
class Machine:
    def __init__(self, tmp, back, log):
        self.tmp, self.log, self.proc = tmp, log, None
        self.kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
        self.key = tmp / "key"
        sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "trial", "-f", self.key)
        pub = Path(f"{self.key}.pub").read_text().strip()
        (tmp / "user-data").write_text("#cloud-config\ndisable_root: false\nssh_pwauth: false\nusers:\n  - name: root\n    ssh_authorized_keys:\n"
                                       f"      - {pub}\npackage_update: false\n")
        (tmp / "meta-data").write_text(f"instance-id: trial-{tmp.name}\nlocal-hostname: trial\n")
        sh("cloud-localds", tmp / "seed.img", tmp / "user-data", tmp / "meta-data")
        self.disk = tmp / "disk.qcow2"
        sh("qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", back, self.disk, DISK)

    def start(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))                            # a free one
            self.port = s.getsockname()[1]
        accel = ["-accel", "kvm", "-cpu", "host"] if self.kvm else ["-accel", "tcg,thread=multi", "-cpu", "max"]
        self.proc = subprocess.Popen(["qemu-system-x86_64", *accel, "-smp", str(CPUS), "-m", str(MEMORY), "-display", "none", "-monitor", "none",
                                      "-serial", f"file:{self.tmp / 'console.log'}", "-drive", f"file={self.disk},if=virtio,cache=unsafe",
                                      "-drive", f"file={self.tmp / 'seed.img'},if=virtio,format=raw,readonly=on",
                                      "-netdev", f"user,id=n,hostfwd=tcp:127.0.0.1:{self.port}-:22", "-device", "virtio-net-pci,netdev=n",
                                      "-device", "virtio-rng-pci"], stdin=subprocess.DEVNULL)

    def ssh(self, command, limit=None, **kw):
        argv = ["ssh", "-F", "/dev/null", "-i", str(self.key), "-p", str(self.port), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8", "-o", "StrictHostKeyChecking=no",
                "-o", f"UserKnownHostsFile={self.tmp / 'known_hosts'}", "-o", "LogLevel=ERROR", "root@127.0.0.1", command]
        return subprocess.run(argv, timeout=limit, **{"stdin": subprocess.DEVNULL, "stdout": self.log, "stderr": self.log, **kw}).returncode

    def read(self, command, limit=60):
        """What `command` prints, or ""."""
        with tempfile.TemporaryFile(dir=self.tmp) as fh:
            code = self.ssh(command, limit, stdout=fh, stderr=subprocess.DEVNULL)
            fh.seek(0)
            return fh.read().decode(errors="replace").strip() if code == 0 else ""

    def wait(self, limit=900, other_boot=None):
        """Until the machine answers (and has another boot id than `other_boot`). -> its boot id"""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                raise SystemExit(f"qemu ended: {self.proc.returncode}")
            try:
                got = self.read("cat /proc/sys/kernel/random/boot_id", 40)
                if got and got != other_boot:
                    return got
            except subprocess.TimeoutExpired:
                pass
            time.sleep(2)
        raise SystemExit("the machine does not answer")

    def put(self, folder):
        with subprocess.Popen(["tar", "-C", str(folder), "-cf", "-", "."], stdout=subprocess.PIPE) as tar:
            code = self.ssh("rm -rf /root/trial && mkdir -m 0700 /root/trial && tar -C /root/trial --no-same-owner -xf -", 300, stdin=tar.stdout)
        if tar.returncode or code:
            raise SystemExit("the trial's files did not arrive")

    def off(self):
        """Down in order, for a disk that is kept."""
        self.ssh("sync; systemctl poweroff", 60)
        self.proc.wait(300)

    def end(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


# --- what goes into it --------------------------------------------------------------------------------------------------------
def load(dest):
    """This tree as `task finish` would commit it, as a repository with one commit on `main`; and the guest's programs."""
    dest.mkdir()
    tree, objects = dest / "tree", dest / "objects"
    tree.mkdir()
    objects.mkdir()                                             # git writes there, not into this repository
    real = sh("git", "-C", ROOT, "rev-parse", "--path-format=absolute", "--git-path", "objects", stdout=subprocess.PIPE, text=True).stdout.strip()
    mine = {"GIT_OBJECT_DIRECTORY": str(objects), "GIT_ALTERNATE_OBJECT_DIRECTORIES": real}
    os.environ.update(mine)
    try:
        sha = review_need.tree_of(str(ROOT))
        sh("git", "-C", ROOT, "archive", "--format=tar", "-o", dest / "tree.tar", sha)
    finally:
        for k in mine:
            del os.environ[k]
    sh("tar", "-C", tree, "-xf", dest / "tree.tar")
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    for a in (["init", "-q", "-b", "main"], ["add", "-A", "-f"], ["-c", "user.name=Trial", "-c", "user.email=trial@example.invalid", "commit", "-q", "-m", "the tree under trial"]):
        sh("git", "-C", tree, *a, env=env)
    sh("git", "-C", tree, "bundle", "create", "-q", dest / "ccbridge.bundle", "main", env=env)
    shutil.copytree(tree / "deploy", dest / "deploy")
    shutil.copytree(HERE / "guest", dest / "guest", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.rmtree(tree)
    shutil.rmtree(objects)
    os.unlink(dest / "tree.tar")


def prepared(tmp, img, log):
    """The disk with the packages: `VM_PREPARED`, made once. None: the packages are installed in the trial's own disk."""
    want = os.environ.get("VM_PREPARED")
    if not want or Path(want).exists():
        return Path(want).resolve() if want else None
    say("a disk with the packages is made")
    d = tmp / "prepare"
    d.mkdir()
    m = Machine(d, img, log)
    try:
        m.start()
        m.wait()
        load(d / "load")
        m.put(d / "load")
        if m.ssh("sh /root/trial/guest/packages.sh && rm -rf /root/trial && cloud-init clean --logs --machine-id", 5400):
            raise SystemExit("the packages could not be installed (see the log)")
        m.off()
    finally:
        m.end()
    sh("qemu-img", "convert", "-O", "qcow2", m.disk, f"{want}.part")
    os.rename(f"{want}.part", want)
    return Path(want).resolve()


def trial(part, m, res):
    slow = 1 if m.kvm else 6

    def step(what, command, limit):
        say(what)
        t = time.monotonic()
        code = m.ssh(f"cd /root/trial/guest && SLOW={slow} {command}", limit * slow)
        res["steps"][what] = round(time.monotonic() - t)
        if code:
            raise SystemExit(f"{what}: failed with {code} (see the log)")
    m.start()
    boot = m.wait(900 * slow)
    load(m.tmp / "load")
    m.put(m.tmp / "load")
    step("packages", "sh packages.sh", 1800)
    step("setup and switch", "python3 -u setup.py", 1800)
    if PARTS[part]:
        seconds = 3600 if part == "hour" else PARTS[part] * slow            # the hour is an hour, emulated or not; only the limits are longer
        step(f"both people work, {seconds} s", f"python3 -u work.py {seconds}", seconds + 1800)
        say("the machine starts anew")
        m.ssh("systemctl reboot", 60)
        m.wait(900 * slow, boot)
        try:
            step("after the reboot", "python3 -u work.py after", 1800)
        except SystemExit as e:                                 # the attacks are tried all the same; `ok` needs both
            res["error"] = str(e)
    step("attacks", "python3 -u attacks.py", 1200)


def stop(*_):
    raise SystemExit("stopped")


def main(argv):
    if len(argv) != 1 or argv[0] not in PARTS:
        print("usage: tests/vm/run.sh quick|attacks|hour", file=sys.stderr)
        return 2
    part = argv[0]
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, stop)
    out = Path(os.environ.get("VM_OUT") or ROOT / "tmp" / "vm").resolve()
    out.mkdir(parents=True, exist_ok=True)
    began = f"{datetime.datetime.now():%Y%m%d-%H%M%S}"
    raw, result = out / f"{part}-{began}.log", out / f"{part}-{began}.json"
    res, m, tmp = {"part": part, "began": began, "ok": False, "steps": {}}, None, Path(tempfile.mkdtemp(prefix="trial-", dir=out))
    log = open(raw, "w")
    try:
        img, sha = image(Path(os.environ.get("VM_CACHE") or out / "image"))
        res.update(image=IMAGE, sha256=sha, cpus=CPUS, memory_mb=MEMORY)
        disk = prepared(tmp, img, log)
        m = Machine(tmp, disk or img, log)
        res["kvm"] = m.kvm
        say(f"{part}: the machine starts, with {'KVM' if m.kvm else 'emulation (slow)'}; raw log: {raw}")
        try:
            trial(part, m, res)
        finally:
            if m.proc and m.proc.poll() is None:
                guest = m.read("cat /root/result.json")
                res.update(json.loads(guest) if guest else {})
        res["ok"] = "error" not in res and all(res.get(k, {}).get("ok") is True for k in (["counts"] if PARTS[part] else []) + ["backup", "attacks"])
    except SystemExit as e:
        res["error"] = str(e)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        res["error"] = f"{type(e).__name__}: {e}"
    finally:
        if m:
            m.end()
        if (tmp / "console.log").exists():
            log.write("\n--- console, its last lines ---\n" + "\n".join((tmp / "console.log").read_text(errors="replace").splitlines()[-60:]) + "\n")
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)
        res["ended"] = f"{datetime.datetime.now():%Y%m%d-%H%M%S}"
        result.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
    say(f"{'right' if res['ok'] else 'WRONG'}: {res.get('error') or 'see the result'}\n  {result}\n  {raw}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
