# -*- coding: utf-8 -*-
"""`ccbridge app install | uninstall | status` in a temporary HOME, with fake `gio` and `xdg-user-dir`."""
import argparse
import contextlib
import io
import os
import struct
import sys
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskapp_fakes as f  # noqa: E402
from ccbridge import cli_app, deskapp_install as di, graphserver, orch_base, proctree  # noqa: E402
from ccbridge.cli_base import UsageError  # noqa: E402

GIO = """#!/bin/sh
# set FILE metadata::trusted true / info -a metadata::trusted FILE; the mark is a file beside the test's home
[ -e "$FAKE/broken" ] && { echo "gio: no session bus"; exit 1; }
if [ "$1" = set ]; then echo "$2 $3 $4" > "$FAKE/mark"
else echo "attributes:"; [ "$(cat "$FAKE/mark" 2>/dev/null)" = "$4 metadata::trusted true" ] && echo "  metadata::trusted: true"
fi
exit 0
"""


class Install(f.Case):
    def setUp(self):
        super().setUp()
        self.desk, self.fake = self.home / "Màn hình", self.tmp / "bin"
        self.desk.mkdir()
        self.fake.mkdir()
        for name, text in (("gio", GIO), ("xdg-user-dir", '#!/bin/sh\ncat "$FAKE/desk"\n')):
            (self.fake / name).write_text(text, encoding="utf-8")
            (self.fake / name).chmod(0o755)
        (self.fake / "desk").write_text(str(self.desk), encoding="utf-8")
        os.environ.update(FAKE=str(self.fake), PATH=f"{self.fake}:/usr/bin:/bin")
        self.main = self.patch(mock.patch.object(graphserver, "main_checkout", return_value=True))
        self.menu = self.home / ".local/share/applications/com.vahpem.ccbridge.desktop"
        self.icon = self.desk / "com.vahpem.ccbridge.desktop"

    def run_op(self, op):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_app.cmd_app(argparse.Namespace(op=op))
        return rc, out.getvalue()

    def files(self):
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*") if p.is_file())

    def test_desktop_app_install_menu_trusted_icon_and_icon_files(self):
        self.assertEqual(self.run_op("status")[0], 1)
        rc, out = self.run_op("install")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.menu.read_bytes(), self.icon.read_bytes())
        self.assertEqual(self.icon.stat().st_mode & 0o777, 0o755)          # not writable by others: GNOME refuses that
        self.assertIn(f"{self.icon} metadata::trusted true", (self.fake / "mark").read_text(encoding="utf-8"))
        text = self.menu.read_text()
        self.assertIn(f'Exec="{di.program()}" app\n', text)
        for line in ("Icon=com.vahpem.ccbridge", "StartupWMClass=com.vahpem.ccbridge", "Terminal=false"):
            self.assertIn(line + "\n", text)
        icons = [p for p in self.files() if "/icons/hicolor/" in p]
        self.assertEqual(len(icons), 9)
        self.assertIn(".local/share/icons/hicolor/48x48/apps/com.vahpem.ccbridge.png", icons)
        self.assertEqual(self.run_op("status")[0], 0)
        self.assertEqual(self.run_op("install")[0], 0)                     # again: the same files, nothing left over
        self.assertEqual(len(self.files()), 11)

    def test_desktop_app_install_uninstall_removes_only_its_files(self):
        other = self.home / ".local/share/applications/other.desktop"
        other.parent.mkdir(parents=True)
        other.write_text("x")
        self.run_op("install")
        self.assertEqual(self.run_op("uninstall")[0], 0)
        self.assertEqual(self.files(), [".local/share/applications/other.desktop"])
        self.assertIn("not installed", self.run_op("uninstall")[1])

    def test_desktop_app_install_status_names_what_is_wrong(self):
        self.run_op("install")
        (self.fake / "mark").unlink()
        rc, out = self.run_op("status")
        self.assertEqual(rc, 1)
        self.assertIn("not trusted", out)
        self.menu.write_text("old")
        self.assertIn("not what this checkout installs", self.run_op("status")[1])

    def test_desktop_app_install_says_when_the_icon_is_not_trusted(self):
        (self.fake / "broken").touch()
        rc, out = self.run_op("install")
        self.assertEqual(rc, 1)
        self.assertIn("gio: no session bus", out)
        self.assertIn("Allow Launching", out)
        self.assertTrue(self.icon.exists())

    def test_desktop_app_install_without_a_desktop_folder(self):
        (self.fake / "desk").write_text(str(self.home))                    # what xdg-user-dir says when none is set
        rc, out = self.run_op("install")
        self.assertEqual(rc, 0)
        self.assertIn("no desktop folder", out)
        self.assertFalse((self.home / "com.vahpem.ccbridge.desktop").exists())
        self.assertEqual(self.run_op("status")[0], 0)

    def test_desktop_app_install_refused_in_a_worker_a_worktree_and_on_macos(self):
        for op in ("install", "uninstall"):
            with self.in_worker(), self.assertRaises(orch_base.OrchestratorError):
                self.run_op(op)
        self.main.return_value = False
        with self.assertRaisesRegex(UsageError, "not the main ccbridge checkout"):
            self.run_op("install")
        for op in ("install", "uninstall", "status"):
            with mock.patch.object(proctree, "_linux", lambda: False), self.assertRaisesRegex(UsageError, "Linux only"):
                self.run_op(op)
        self.assertEqual(self.files(), [])

    def test_desktop_app_install_exec_line_quoted(self):
        self.assertEqual(di.quoted("/a b/c"), '"/a b/c"')
        self.assertEqual(di.quoted('/a"$`%\\'), '"/a\\\\"\\\\$\\\\`%%\\\\\\\\"')

    def test_desktop_app_install_icons_are_the_sizes_they_say(self):
        svg = ET.parse(di.ICONS / "ccbridge.svg").getroot()
        self.assertEqual(svg.get("viewBox"), "0 0 96 96")
        sizes = []
        for src, _dst in di.icon_files():
            if src.suffix == ".png":
                head = src.read_bytes()[:24]
                self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack(">II", head[16:]), (int(src.stem),) * 2)
                sizes.append(int(src.stem))
        self.assertEqual(sizes, [16, 24, 32, 48, 64, 128, 256, 512])


if __name__ == "__main__":
    unittest.main()
