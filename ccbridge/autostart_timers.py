# -*- coding: utf-8 -*-
"""`ccbridge store timers install | uninstall | status`: the systemd USER timers of the store's backup (docs/design/STORE.md 8), on Linux:

    ccbridge-store-backup   daily 02:30, a base backup (incremental; full on Sunday)
    ccbridge-store-dump     daily 03:00, before the restic run of 03:17
    ccbridge-store-drill    on the 1st of each month 04:00, the restore drill

A run missed while the machine was off comes at the next start (Persistent). Each runs `<this checkout>/bin/ccbridge store <command> --timer`;
its output is in the user's journal. Without lingering they run only while the user is signed in (`autostart_linux.linger`)."""
import os
import re
import sys

from . import autostart_linux as al, proctree

TIMERS = {"backup": ("*-*-* 02:30:00", "a base backup of ccbridge's store"),
          "dump": ("*-*-* 03:00:00", "a dump of ccbridge's store for the nightly restic run"),
          "drill": ("*-*-01 04:00:00", "restore drill of ccbridge's store")}
INSTALL = "ccbridge store timers install"


def unit(name, kind="timer"):
    return f"ccbridge-store-{name}.{kind}"


def folder():
    return al.unit_path().parent


def texts(name):
    """{file name: text} of one timer and its service. ValueError for a path a unit file cannot hold."""
    from . import cli_autostart as ca
    when, what = TIMERS[name]
    env = {k: v for k, v in al.unit_env().items() if k != al.MARK}
    for s in (ca.program(), *env.values()):
        if re.search(r"[\x00-\x1f\x7f]", s):
            raise ValueError(f"a path holds a control character: {s!r}")
    if re.search(r"""["'\\]""", ca.program()):
        raise ValueError(f"systemd runs no program with a quote or a backslash in its path: {ca.program()}")
    head = f"# Written by `{INSTALL}`; remove it with `ccbridge store timers uninstall`."
    return {unit(name, "service"): "\n".join([
                head, "[Unit]", f"Description=ccbridge: {what}", "", "[Service]", "Type=oneshot", "Nice=19", "IOSchedulingClass=idle",
                "TimeoutStartSec=5h", *(f"Environment={al._quote(f'{k}={v}')}" for k, v in env.items()),
                f"ExecStart={al._quote(':' + ca.program())} store {name} --timer", ""]),
            unit(name): "\n".join([head, "[Unit]", f"Description=ccbridge: {what}", "", "[Timer]", f"OnCalendar={when}", "Persistent=true", "",
                                   "[Install]", "WantedBy=timers.target", ""])}


def install():
    """Write the six files, turn the timers on. -> exit code."""
    from . import cli_autostart as ca
    if not proctree._linux():
        print("ccbridge: refused: the store and its timers are for Linux with systemd", file=sys.stderr)
        return 2
    if not ca._program_ok():
        return 2
    try:
        files = {f: t for name in TIMERS for f, t in texts(name).items()}
    except ValueError as e:
        print(f"ccbridge: refused: {e}", file=sys.stderr)
        return 2
    folder().mkdir(parents=True, exist_ok=True)
    for f, text in files.items():
        tmp = folder() / (f + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, folder() / f)
    for args in (("daemon-reload",), ("enable", "--now", *map(unit, TIMERS))):
        rc, out = al.systemctl(*args)
        if rc:
            return al._failed(" ".join(args), rc, out)
    print(f"timers: {', '.join(f'{n} ({TIMERS[n][0]})' for n in TIMERS)} in {folder()}")
    print(f"without a login: {al.linger()[1]}")
    return 0


def uninstall():
    """Turn the timers off and remove their files; the backups and Barman stay. Idempotent. -> exit code."""
    here = [n for n in TIMERS if (folder() / unit(n)).exists()]
    if here:
        rc, out = al.systemctl("disable", "--now", *map(unit, here))
        if rc:
            return al._failed("disable --now", rc, out)
    gone = 0
    for f in (unit(n, kind) for n in TIMERS for kind in ("timer", "service")):
        if (folder() / f).exists():
            (folder() / f).unlink()
            gone += 1
    if gone:
        al.systemctl("daemon-reload")
    print(f"removed {gone} files of the timers; the backups and Barman's container stay" if gone else "no timer was installed")
    return 0


def _off():
    """The timers that will not run: {name: what systemd says}."""
    out = {}
    for n in TIMERS:
        rc, text = al.systemctl("show", "-p", "ActiveState", "-p", "UnitFileState", unit(n))
        st = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln) if rc == 0 else {}
        if st.get("ActiveState") != "active" or st.get("UnitFileState") != "enabled":
            out[n] = f"{st.get('ActiveState') or 'no answer'}, {st.get('UnitFileState') or 'not installed'}"
    return out


def row():
    """(level, "timers", text) for `store check` and `doctor`."""
    if off := _off():
        return "WARN", "timers", f"{', '.join(f'{n}: {t}' for n, t in off.items())}: {INSTALL}"
    on, words = al.linger()
    return ("WARN" if on is False else "OK", "timers", f"{', '.join(TIMERS)} are on" + ("" if on else f"; without a login: {words}"))


def cmd(op):
    if op == "status":
        level, _, text = row()
        print(f"timers: {text}")
        return 0 if level == "OK" else 1
    return install() if op == "install" else uninstall()
