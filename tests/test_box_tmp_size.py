# -*- coding: utf-8 -*-
"""The box's own `/tmp` and `/var/tmp` have a size (`box.ROOM`)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from box_world import ask, real_box  # noqa: E402
from join_base import JoinBase  # noqa: E402

from ccbridge import box  # noqa: E402


@real_box
class Size(JoinBase):
    def test_tmp_has_a_size_seen_from_inside(self):
        self.write_cfg(box="on")
        b = self.a_box(self.task("a", {}))
        got = ask(b, "print(json.dumps([os.statvfs(p).f_blocks * os.statvfs(p).f_frsize for p in A[0]]))", ["/tmp", "/var/tmp"])
        self.assertEqual(got, [4 * 2 ** 30] * 2)
        with mock.patch.dict(box.ROOM, {"/tmp": 2 ** 20}):                   # a full one: "No space left", and only there
            code = """import errno
out = []
for p in ("/tmp/x", "/var/tmp/x"):
    try:
        with open(p, "wb") as fh:
            fh.write(b"x" * (2 << 20))
        out.append(0)
    except OSError as e:
        out.append(e.errno == errno.ENOSPC)
print(json.dumps(out))"""
            self.assertEqual(ask(self.a_box(self.task("b", {})), code), [True, 0])

    def test_a_bwrap_without_size_goes_without(self):
        self.write_cfg(box="on")
        t = self.task("a", {})
        with mock.patch.object(box, "_HELP", ["--tmpfs DEST"]):
            self.assertNotIn("--size", self.a_box(t).argv("/", 3, lambda text: "4"))
        self.assertIn("--size", self.a_box(t).argv("/", 3, lambda text: "4"))


if __name__ == "__main__":
    unittest.main()
