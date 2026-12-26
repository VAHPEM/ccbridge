"""deploy/products/ship_timer.py: the timer of `ship` comes and goes by a command. systemctl and loginctl are stand-ins."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"


@unittest.skipUnless(sys.platform.startswith("linux"), "a systemd user timer")
class Timer(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(holder.name).resolve()
        (self.top / "bin").mkdir()
        (self.top / "ho%me").mkdir()
        self.share, self.units = self.top / "ho%me/share", self.top / "ho%me/.config/systemd/user"
        os.symlink(sys.executable, str(self.top / "bin/python3"))
        for name in ("systemctl", "loginctl", "docker", "kubectl", "curl"):
            self.fake(name, 'echo "%s $*" >> "%s/log"' % (name, self.top))
        self.env = {"PATH": "%s:/usr/bin:/bin" % (self.top / "bin"), "HOME": str(self.top / "ho%me"), "PRODUCTS_SHARE": str(self.share),
                    "PRODUCTS_ALERTS": "http://127.0.0.1:1", "TOP_SECRET": "hunter2", "PYTHONDONTWRITEBYTECODE": "1"}

    def fake(self, name, body):
        path = self.top / "bin" / name
        path.write_text("#!/bin/bash\n%s\n" % body, encoding="utf-8")
        path.chmod(0o755)

    def follow(self):
        (self.share / "follow").mkdir(parents=True)
        (self.share / "follow/shop.json").write_text(json.dumps({"repository": "/nowhere"}))

    def ship(self, word, code=0, place=PLACE):
        done = subprocess.run(["bash", str(place / "products.sh"), "ship", word], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=self.env, timeout=60)
        self.assertEqual(done.returncode, code, done.stdout.decode())
        return done.stdout.decode()

    def log(self):
        path = self.top / "log"
        return path.read_text().splitlines() if path.exists() else []

    def test_without_a_product_that_follows_main_nothing_is_installed(self):
        self.assertIn("Nothing was installed", self.ship("--install", 1))
        self.assertEqual(self.log(), [])
        self.assertFalse(self.units.exists() or (self.share / "program").exists())

    def test_it_comes_and_goes(self):
        self.follow()
        self.assertIn("shop", self.ship("--install"))
        service, timer = (self.units / ("products-ship." + kind) for kind in ("service", "timer"))
        said = service.read_text()
        self.assertIn('ExecStart="/', said)
        self.assertIn('ho%%me/share/program/products.sh" ship --all', said)
        self.assertIn('Environment="PRODUCTS_ALERTS=http://127.0.0.1:1"', said)
        self.assertNotIn("hunter2", said)
        self.assertIn("OnCalendar=*-*-* *:*:00", timer.read_text())            # each minute, also after a run that was killed
        self.assertIn("Persistent=true", timer.read_text())
        self.assertIn("systemctl --user enable products-ship.timer", self.log())
        self.assertIn("systemctl --user restart products-ship.timer", self.log())
        copied = self.share / "program"
        self.assertEqual((copied / "ship.py").read_bytes(), (PLACE / "ship.py").read_bytes())
        self.assertTrue((copied / "chart/product/Chart.yaml").exists())
        self.ship("--all", place=copied)               # the copy has all that it needs
        self.ship("--install")                         # a second time: brought up to date
        self.assertIn("systemctl --user stop products-ship.service", self.log())
        self.ship("--install", 1, place=copied)
        self.ship("--uninstall")
        self.assertIn("systemctl --user disable products-ship.timer", self.log())
        self.assertFalse(service.exists() or timer.exists() or copied.exists())
        self.assertTrue((self.share / "ship/shop.json").exists(), "the notes stay")
        self.ship("--uninstall")

    def test_systemd_reads_the_units(self):
        if not shutil.which("systemd-analyze"):
            self.skipTest("systemd-analyze is not here")
        self.follow()
        self.ship("--install")
        done = subprocess.run(["systemd-analyze", "--user", "verify", str(self.units / "products-ship.timer")], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=dict(self.env, XDG_RUNTIME_DIR=str(self.top)), timeout=60)
        self.assertNotIn("products-ship", done.stdout.decode())

    def test_another_system_is_not_supported(self):
        self.follow()
        (self.top / "bin/systemctl").unlink()
        only = self.top / "only"
        only.mkdir()
        for name in ("bash", "dirname"):
            os.symlink(shutil.which(name), str(only / name))
        self.env["PATH"] = "%s:%s" % (self.top / "bin", only)
        for word in ("--install", "--uninstall"):
            self.assertIn("not supported", self.ship(word, 1))
        self.assertFalse(self.units.exists())


if __name__ == "__main__":
    unittest.main()
