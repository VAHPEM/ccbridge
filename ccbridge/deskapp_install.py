# -*- coding: utf-8 -*-
"""`ccbridge app install | uninstall | status` (Linux): the launcher in the app menu, the icon on the desktop and the
icon files, all in the user's own folders.

`<data>/applications/APP_ID.desktop` (its name is the window's app id, so the dock groups the window under this icon),
the same file in `xdg-user-dir DESKTOP`, executable and `metadata::trusted` (Ubuntu's desktop icons start it then
without a question), and `<data>/icons/hicolor/<size>/apps/APP_ID.{png,svg}` from `ccbridge/icons/`. The launcher
runs this checkout's `bin/ccbridge app`; a checkout in `worktrees_dir` is refused: its folder goes away."""
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import config, graphserver
from .cli_base import UsageError
from .deskapp import APP_ID

ICONS = Path(__file__).resolve().parent / "icons"
NAME = f"{APP_ID}.desktop"


def data_dir():
    d = os.environ.get("XDG_DATA_HOME") or ""
    return Path(d) if os.path.isabs(d) else Path.home() / ".local" / "share"


def _run(*argv):
    """-> (exit code, output); a missing program is 127."""
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, f"{type(e).__name__}: {e}"
    return p.returncode, (p.stdout + p.stderr).strip()


def desktop_dir():
    """The user's desktop folder, or None (none set: xdg-user-dir then answers the home folder)."""
    rc, out = _run("xdg-user-dir", "DESKTOP")
    p = Path(out) if rc == 0 and os.path.isabs(out) else Path.home() / "Desktop"
    return p if p.is_dir() and p.resolve() != Path.home().resolve() else None


def program():
    return str(config.repo_root() / "bin" / "ccbridge")


def quoted(arg):
    """One Exec argument, by the Desktop Entry rules: quoted, then the string escape of the file; % doubled."""
    inner = re.sub(r'(["`$\\])', r"\\\1", arg).replace("\\", "\\\\").replace("%", "%%")
    return f'"{inner}"'


def entry():
    if re.search(r"[\x00-\x1f]", program()):
        raise UsageError(f"the checkout's path has a control character: {program()!r}")
    return ("[Desktop Entry]\nType=Application\nVersion=1.5\nName=ccbridge\nGenericName=Run board\n"
            "Comment=The ccbridge run board in its own window\n"
            f"Exec={quoted(program())} app\nIcon={APP_ID}\nTerminal=false\nCategories=Development;\n"
            f"StartupNotify=true\nStartupWMClass={APP_ID}\n")


def icon_files():
    """[(source, installed path)]: `icons/<N>.png` and `icons/ccbridge.svg`."""
    base = data_dir() / "icons" / "hicolor"
    out = [(ICONS / "ccbridge.svg", base / "scalable" / "apps" / f"{APP_ID}.svg")]
    for f in sorted(ICONS.glob("*.png"), key=lambda f: int(f.stem)):
        out.append((f, base / f"{f.stem}x{f.stem}" / "apps" / f"{APP_ID}.png"))
    return out


def _put(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ccbridge-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def trusted(path):
    rc, out = _run("gio", "info", "-a", "metadata::trusted", str(path))
    return rc == 0 and re.search(r"metadata::trusted:\s*true\b", out) is not None


def _refresh():
    """The menu's icon cache, only where one exists: a cache older than its folder hides new icons."""
    base = data_dir() / "icons" / "hicolor"
    if (base / "icon-theme.cache").exists():
        _run("gtk-update-icon-cache", "-f", "-t", str(base))


def install():
    if not os.access(program(), os.X_OK):
        raise UsageError(f"{program()} is not executable")
    if not graphserver.main_checkout(config.load()):
        raise UsageError(f"{config.repo_root()} is not the main ccbridge checkout (a worktree's folder goes away): "
                         "run it from the main one")
    text = entry().encode()
    for src, dst in icon_files():
        _put(dst, src.read_bytes())
    _refresh()
    menu = data_dir() / "applications" / NAME
    _put(menu, text)
    print(f"app menu: {menu}")
    desk = desktop_dir()
    if desk is None:
        print("no desktop folder (xdg-user-dir DESKTOP): only the app menu has it")
        return 0
    icon = desk / NAME
    _put(icon, text, 0o755)
    rc, out = _run("gio", "set", str(icon), "metadata::trusted", "true")
    print(f"desktop icon: {icon}")
    if rc or not trusted(icon):
        print(f"not marked as trusted ({out or 'gio kept no mark'}): run this in a terminal of the desktop, or "
              "right-click the icon and choose \"Allow Launching\"")
        return 1
    return 0


def _paths():
    desk = desktop_dir()
    return [data_dir() / "applications" / NAME] + ([desk / NAME] if desk else []) + [d for _s, d in icon_files()]


def uninstall():
    gone = 0
    for p in _paths():
        if os.path.lexists(p):
            p.unlink()
            gone += 1
    _refresh()
    print(f"removed {gone} files (an open window and the board keep running)" if gone else "not installed")
    return 0


def status():
    """0 when the launcher, the trusted desktop icon and every icon file are there and current, else 1."""
    text, ok = entry().encode(), True

    def row(what, good, detail):
        nonlocal ok
        ok = ok and good
        print(f"{'ok ' if good else 'no '} {what}: {detail}")

    def same(p, data):
        try:
            return "there" if p.read_bytes() == data else "there, but not what this checkout installs"
        except OSError:
            return "missing"

    menu, desk = data_dir() / "applications" / NAME, desktop_dir()
    how = same(menu, text)
    row("app menu", how == "there", f"{menu} ({how})")
    if desk is None:
        print("--  desktop icon: no desktop folder")
    else:
        icon = desk / NAME
        how = same(icon, text)
        if how == "there" and not (os.access(icon, os.X_OK) and trusted(icon)):
            how = "there, not trusted"
        row("desktop icon", how == "there", f"{icon} ({how})")
    bad = [str(d) for s, d in icon_files() if same(d, s.read_bytes()) != "there"]
    row("icon files", not bad, f"{len(bad)} missing or old" if bad else "all there")
    return 0 if ok else 1
