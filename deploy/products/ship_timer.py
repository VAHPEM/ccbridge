"""The systemd user timer that runs `products.sh ship --all` each minute; ship.py has the words --install and --uninstall.

It runs a copy of the scripts, as watch/nightly.sh does: the repository may stand on another branch at any minute."""
import os
import pwd
import shutil
import subprocess
import sys
from pathlib import Path

UNIT = "products-ship"
PARTS = ("products.sh", "cluster.py", "controllers.py", "deploy.py", "follow.py", "release.py", "scan.py", "sealed.py", "ship.py", "ship_base.py", "ship_git.py", "ship_tell.py", "ship_timer.py",
         "chart", "flux")
PROGRAMS = ("bash", "python3", "git", "docker", "kubectl", "curl")
# What the person's settings say about the place goes along; nothing else of the account does.
KEPT = ("KUBECONFIG", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "PRODUCTS_SHARE", "PRODUCTS_DUMPS", "PRODUCTS_REGISTRY",
        "PRODUCTS_ALERTS", "PRODUCTS_HELM", "PRODUCTS_GRYPE", "PRODUCTS_SOPS", "PRODUCTS_FLUX")
TIMER = """[Unit]
Description=Look each minute whether a product has a new version on main

[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=5s
Persistent=true

[Install]
WantedBy=timers.target
"""


def units():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"


def complain(text, code=1):
    print("products: %s" % text, file=sys.stderr)
    return code


def systemd():
    """systemctl for this user, or None where there is no such thing."""
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        return None
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())

    def call(*words, quiet=False):
        return subprocess.run(["systemctl", "--user"] + list(words), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL if quiet else None).returncode == 0
    return call


NOT_HERE = "the timer needs systemd, which this system does not have: not supported here. By hand: products.sh ship NAME"


def quoted(text, command=False):       # inside a unit file % starts a specifier, and in ExecStart $ a variable
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"%s"' % (text.replace("$", "$$") if command else text)


def install(here, share, names):
    call = systemd()
    if not call:
        return complain(NOT_HERE)
    if not names:
        return complain("no product follows its main, so there is nothing for a timer to do. Nothing was installed.")
    paths = {name: shutil.which(name) for name in PROGRAMS}
    missing = [name for name in PROGRAMS if not paths[name]]
    if missing:
        return complain("not on the PATH: %s" % ", ".join(missing))
    if not call("show-environment"):
        return complain("no systemd user manager to talk to")
    folders = list(dict.fromkeys([os.path.dirname(os.path.abspath(path)) for path in paths.values()] + ["/usr/local/bin", "/usr/bin", "/bin"]))
    settings = {"PATH": ":".join(folders)}
    settings.update((name, os.environ[name]) for name in KEPT if os.environ.get(name))
    program = share / "program"
    if any(ord(one) < 32 for one in "".join(settings.values()) + str(program)):
        return complain("a folder or a setting has a line break in it")
    if Path(here).resolve() == program.resolve():
        return complain("run --install from the repository, not from the timer's own copy")
    copy(here, program, call)
    units().mkdir(parents=True, exist_ok=True)
    (units() / (UNIT + ".service")).write_text(
        "[Unit]\nDescription=Build what was merged into the products' main\n\n[Service]\nType=oneshot\n"
        + "".join("Environment=%s\n" % quoted("%s=%s" % one) for one in settings.items())
        + "ExecStart=%s %s ship --all\n" % (quoted(paths["bash"], True), quoted(str(program / "products.sh"), True))
        + "Nice=10\nTimeoutStartSec=2h\n", encoding="utf-8", errors="surrogateescape")
    (units() / (UNIT + ".timer")).write_text(TIMER, encoding="utf-8")
    if not (call("daemon-reload") and call("enable", UNIT + ".timer") and call("restart", UNIT + ".timer")):
        return complain("systemd did not take the timer")
    linger = subprocess.run(["loginctl", "show-user", pwd.getpwuid(os.getuid()).pw_name, "-p", "Linger", "--value"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) if shutil.which("loginctl") else None
    if not linger or linger.stdout.strip() != b"yes":
        print("note: the timer runs only while you are logged in; 'loginctl enable-linger' changes that", file=sys.stderr)
    print("installed: each minute a look at the main of %s\n  after a change of these scripts: --install again" % ", ".join(names))
    return 0


def copy(here, program, call):
    """The scripts into the timer's own folder. A run that is going on is ended: the next minute makes up for it."""
    new = program.with_name(program.name + ".new")
    if new.exists():
        shutil.rmtree(str(new))
    new.mkdir(parents=True, mode=0o700)
    for part in PARTS:
        if (here / part).is_dir():
            shutil.copytree(str(here / part), str(new / part))
        else:
            shutil.copy2(str(here / part), str(new / part))
    stop(call)
    if program.exists():
        shutil.rmtree(str(program))
    new.rename(program)


def stop(call):
    if (units() / (UNIT + ".timer")).exists():
        call("stop", UNIT + ".timer", quiet=True)
        call("stop", UNIT + ".service", quiet=True)


def uninstall(share):
    call = systemd()
    if not call:
        return complain(NOT_HERE)
    stop(call)
    if (units() / (UNIT + ".timer")).exists():
        call("disable", UNIT + ".timer")
    for kind in (".timer", ".service"):
        if (units() / (UNIT + kind)).exists():
            (units() / (UNIT + kind)).unlink()
    call("daemon-reload")
    call("reset-failed", UNIT + ".service", quiet=True)
    for folder in (share / "program", share / "program.new"):
        if folder.exists():
            shutil.rmtree(str(folder))
    print("uninstalled: nothing is built by itself any more; the notes and the images stay")
    return 0
