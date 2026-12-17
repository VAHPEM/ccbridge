# -*- coding: utf-8 -*-
"""Pane ids (G-13 design "Sessions", `ccbridge/eureka_ids.py`): validation, `norm`, `kind`, `of_owner` /
`owner_of_pid` round trip, int dir names unchanged, and the role.json scans (`live`, `open_pids`, `pids_of`) that
trust a role.json only in the dir named by its repo key and owner. Temp home (CCBRIDGE_HOME); no pane is started."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from term_helpers import key_of

from ccbridge import eureka_ids, termsess

GOOD_OWNERS = ("repo/p1", "my repo.x/p6", "app:bob", "app:a-1", "r.1/p3", "app:bob/p1")   # the last: a repo "app:bob"
BAD_OWNERS = ("", "repo", "repo/p0", "repo/p7", "repo/p1/", "/p1", "a/b/p1", " repo/p1", "re\npo/p1", "re\0po/p2",
              "app:", "app:Bob", "app:-x", "app:" + "a" * 41, "app:bob/p", "../x/p1", "app:bob\n", "x" * 201 + "/p1",
              "r#1/p3", "my#tool/p1", "#/p1")   # "#": the sessions.json key separator


class Ids(unittest.TestCase):
    def test_eureka_ids_validation(self):
        for o in GOOD_OWNERS:
            self.assertTrue(eureka_ids.valid_owner(o), o)
            self.assertTrue(eureka_ids.valid("e:" + o), o)
        for o in BAD_OWNERS:
            self.assertFalse(eureka_ids.valid_owner(o), repr(o))
            self.assertFalse(eureka_ids.valid("e:" + o), repr(o))
        for p in range(8):
            self.assertTrue(eureka_ids.valid(p))
        for p in (8, -1, True, False, 7.0, None, "7", "e:", "x:repo/p1", ["e:app:bob"]):
            self.assertFalse(eureka_ids.valid(p), repr(p))

    def test_eureka_ids_norm(self):
        for p in (0, 1, 7, 12):                    # ints as before (int(pane)); eureka_role hashes up to 15
            self.assertIs(type(eureka_ids.norm(p)), int)
            self.assertEqual(eureka_ids.norm(p), p)
        self.assertEqual(eureka_ids.norm("3"), 3)
        self.assertEqual(eureka_ids.norm("e:app:bob"), "e:app:bob")
        for p in ("e:../../x/p1", "e:app:Bob", "../x", "3 ", "e:repo/p1\n", "", None, True, -1, 3.0, "١"):
            with self.assertRaises(ValueError, msg=repr(p)):
                eureka_ids.norm(p)

    def test_eureka_ids_kind(self):
        self.assertEqual([eureka_ids.kind(p) for p in range(8)], ["shell"] + ["claude"] * 6 + ["eureka"])
        self.assertEqual(eureka_ids.kind("e:repo/p2"), "eureka")
        self.assertEqual(eureka_ids.kind("e:bad"), "claude")       # never a Eureka unless valid
        self.assertIs(termsess.kind, eureka_ids.kind)

    def test_eureka_ids_of_owner_round_trip(self):
        self.assertEqual(eureka_ids.of_owner(None), 7)
        self.assertEqual(eureka_ids.SHARED, 7)
        self.assertIsNone(eureka_ids.owner_of_pid(7))
        for o in GOOD_OWNERS:
            self.assertEqual(eureka_ids.of_owner(o), "e:" + o)
            self.assertEqual(eureka_ids.owner_of_pid(eureka_ids.of_owner(o)), o)
        for o in BAD_OWNERS:
            with self.assertRaises(ValueError):
                eureka_ids.of_owner(o)
        for p in (0, 1, 6, True, "e:bad", "7", 7.0):
            with self.assertRaises(ValueError, msg=repr(p)):
                eureka_ids.owner_of_pid(p)

    def test_eureka_ids_closable_slug_label_session_split(self):
        self.assertEqual([p for p in range(8) if eureka_ids.closable(p)], list(range(8)))   # the last Claude pane: termclose
        self.assertTrue(eureka_ids.closable("e:app:bob"))
        self.assertFalse(eureka_ids.closable("e:../x"))
        self.assertTrue(eureka_ids.slug("repo/p2").startswith("repo-p2-"))
        self.assertTrue(eureka_ids.slug("app:bob").startswith("app-bob-"))
        self.assertEqual(eureka_ids.label("repo", 7), "repo:eureka")
        self.assertEqual(eureka_ids.label("repo", "e:app:bob"), "repo:eureka:app:bob")
        self.assertEqual(eureka_ids.session_split("/a/b#3"), ("/a/b", "3"))
        self.assertEqual(eureka_ids.session_split("/a#b#e:r/p3"), ("/a#b", "e:r/p3"))
        self.assertEqual(eureka_ids.session_split("/r#e:x#e:y/p1"), ("/r#e:x", "e:y/p1"))   # a "#e:" path: its own
        self.assertEqual(eureka_ids.session_split("/a#e:app:bob"), ("/a", "e:app:bob"))
        self.assertEqual(eureka_ids.session_split("nohash"), (None, None))

    def test_eureka_ids_slug_injective(self):
        owners = ["app:x-p1", "app-x/p1", "a:b/p1", "a-b/p1", "a b/p1", "a.b/p1", "repo/p2", "app:bob", "app-bob/p1"]
        slugs = [eureka_ids.slug(o) for o in owners]
        self.assertEqual(len(set(slugs)), len(owners), slugs)
        for s in slugs:
            self.assertRegex(s, r"\A[A-Za-z0-9._-]+\Z")
            self.assertNotIn("..", s.replace("-", ""))

    def test_eureka_ids_owner_with_hash_invalid(self):
        for o in ("my#tool/p1", "r#1/p3", "app:a#b"):
            self.assertFalse(eureka_ids.valid_owner(o), o)
            with self.assertRaises(ValueError):
                eureka_ids.of_owner(o)


class Dirs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ccbi", dir="/tmp"))
        self.home = self.tmp / "h"
        self.home.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        p.start()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(p.stop)
        self.repo = os.path.realpath(self.tmp)
        self.key = key_of(self.repo)

    def test_eureka_ids_int_dir_names_unchanged(self):
        for p in range(8):
            want = hashlib.sha256(f"k\0{p}".encode()).hexdigest()[:16]
            self.assertEqual(termsess.pane_path("k", p).name, want)
        want = hashlib.sha256("k\0e:app:bob".encode()).hexdigest()[:16]
        self.assertEqual(termsess.pane_path("k", "e:app:bob").name, want)
        names = {termsess.pane_path("k", p).name for p in list(range(8)) + ["e:app:bob", "e:repo/p1"]}
        self.assertEqual(len(names), 10)
        with self.assertRaises(ValueError):
            termsess.pane_path("k", "e:../../etc/p1")       # a bad pid never reaches a path

    def role(self, pid, owner=None, repo=None, state=True, name=None):
        d = termsess.term_dir() / (name or termsess.pane_path(self.key, pid).name)
        d.mkdir(parents=True, exist_ok=True)
        doc = {"role": "eureka", "repo": repo or self.repo, **({"owner": owner} if owner is not None else {})}
        (d / "role.json").write_text(json.dumps(doc))
        if state:
            (d / "state.json").write_text("{}")
        return d

    def test_eureka_ids_live_ignores_role_whose_owner_does_not_hash_to_its_dir(self):
        self.role(7)
        self.role("e:app:bob", "app:bob")
        self.role("e:repo/p2", "repo/p2", state=False)                    # stopped: not live, still a pid of the key
        # a role.json naming an owner whose dir it is not in (a pane rewrote its own role.json): ignored
        self.role("e:app:eve", "app:mallory")
        self.role(3, "app:carol")                                         # a Claude pane's dir claiming a role
        self.role("e:app:dan", "app:dan", name="0123456789abcdef")        # any dir name
        self.role("e:app:zed", "app:zed", repo=str(self.tmp / "other"))   # another repo's role in this key's dir
        (termsess.term_dir() / "junk").mkdir()
        (termsess.term_dir() / "junk" / "role.json").write_text("not json")
        self.assertEqual(sorted(map(str, eureka_ids.live(self.key))), ["7", "e:app:bob"])
        self.assertEqual(sorted(map(str, eureka_ids.live(self.key, self.repo))), ["7", "e:app:bob"])
        self.assertEqual(eureka_ids.live(self.key, str(self.tmp / "elsewhere")), [])
        # rename / delete move a dir by its name alone (e:app:zed's dir is this key's, whatever its role.json says)
        self.assertEqual(eureka_ids.pids_of(self.key), list(range(8)) + ["e:app:bob", "e:app:zed", "e:repo/p2"])
        self.assertEqual(sorted((rp, str(p)) for rp, p, _ in eureka_ids.open_pids()),
                         [(self.repo, "7"), (self.repo, "e:app:bob")])

    def test_eureka_ids_owner_dir_moves_without_role_json(self):
        """The pane can delete or rewrite its own role.json: its dir is still the key's by started.json or by a
        sessions.json key, both checked against the dir name; a record naming another dir adds nothing."""
        a = self.role("e:app:bob", "app:bob")
        (a / "started.json").write_text(json.dumps({"pane": "e:app:bob"}))
        (a / "role.json").unlink()
        b = self.role("e:repo/p2", "repo/p2")
        (b / "role.json").write_text(json.dumps({"role": "eureka", "repo": self.repo, "owner": "app:other"}))
        (termsess.term_dir() / "sessions.json").write_text(json.dumps({
            self.repo + "#e:repo/p2": "x", "/elsewhere#e:app:nodir": "y", "/x#3": "z"}))
        c = self.role("e:app:eve", "app:eve", name="0123456789abcdef")      # a dir not named by (key, pid)
        (c / "started.json").write_text(json.dumps({"pane": "e:app:eve"}))
        for bad in ({"pane": ["e:app:bob"]}, ["x"], "s", {"pane": "e:../x/p1"}):       # malformed records: skipped
            self.role("e:app:bad", "app:bad", name="j" + str(len(str(bad))))
            (termsess.term_dir() / ("j" + str(len(str(bad)))) / "started.json").write_text(json.dumps(bad))
        self.assertEqual(eureka_ids.pids_of(self.key), list(range(8)) + ["e:app:bob", "e:repo/p2"])

    def test_eureka_ids_scans_create_nothing(self):
        self.assertEqual(eureka_ids.live(self.key), [])
        self.assertEqual(eureka_ids.open_pids(), [])
        self.assertEqual(eureka_ids.pids_of(self.key), list(range(8)))
        self.assertFalse((self.home / "term").exists())


if __name__ == "__main__":
    unittest.main()


class TestOneOfOwner(unittest.TestCase):
    def test_eureka_ids_of_owner_is_eureka_owner_of_owner(self):
        """One definition (G-13 W1-T2 x W1-T3): `eureka_owner.of_owner` is `eureka_ids.of_owner`, validation included."""
        from ccbridge import eureka_owner
        self.assertIs(eureka_owner.of_owner, eureka_ids.of_owner)
        self.assertEqual(eureka_owner.of_owner(None), 7)
        with self.assertRaises(ValueError):
            eureka_owner.of_owner("a#b/p1")
