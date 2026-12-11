import os
import tempfile
import unittest

import helpers  # noqa: F401
import pcfiles


class PathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = os.path.realpath(self.tmp.name)
        self.root = os.path.join(base, "root")
        self.secret = os.path.join(base, "secret")
        os.makedirs(os.path.join(self.root, "sub"))
        os.makedirs(self.secret)
        helpers.write(os.path.join(self.root, "a.stl"), b"solid")
        helpers.write(os.path.join(self.root, "notes.txt"), b"x")
        helpers.write(os.path.join(self.root, ".hidden.stl"), b"x")
        helpers.write(os.path.join(self.root, "sub", "b.3mf"), b"x")
        helpers.write(os.path.join(self.secret, "key.stl"), b"top secret")
        self.inbox = os.path.join(base, "inbox")
        os.makedirs(self.inbox)
        helpers.write(os.path.join(self.inbox, "phone.stl"), b"x")
        self.b = pcfiles.Browser([("Root", self.root), ("Inbox", self.inbox)], inbox=self.inbox)

    def tearDown(self):
        self.tmp.cleanup()

    def test_roots_are_ids(self):
        roots = self.b.root_list()
        self.assertEqual([r["id"] for r in roots], [0, 1])
        self.assertEqual([r["inbox"] for r in roots], [False, True])
        self.assertTrue(all("path" not in r for r in roots))

    def test_listing_filters_and_sorts(self):
        out = self.b.listing(0, "")
        names = [(e["kind"], e["name"]) for e in out["entries"]]
        self.assertEqual(names, [("dir", "sub"), ("file", "a.stl")])  # folders first, no txt, no hidden
        self.assertEqual(self.b.listing("0", "sub")["entries"][0]["name"], "b.3mf")

    def test_refused_paths(self):
        bad = ["..", "../secret", "..\\secret", "sub/../../secret", "/etc", "\\\\server\\share", "C:\\Windows", "C:", "c:/windows",
               "a.stl:stream", "a.stl::$DATA", "sub/..", ".", "./sub", "CON", "sub/NUL.stl", "aux", "COM1", "lpt1.txt", "x\x00y",
               "..\\..\\Windows", "con.", "sub ", "a<b", "a|b", "a?b", "a*b", "a" * 2000]
        for rel in bad:
            with self.assertRaises(pcfiles.PathRefused, msg=repr(rel)):
                self.b.resolve(0, rel)
            with self.assertRaises(pcfiles.PathRefused, msg=repr(rel)):
                self.b.listing(0, rel)

    def test_bad_roots(self):
        for root in (-1, 2, "x", None, True, 1.5, "../0"):
            with self.assertRaises(pcfiles.PathRefused, msg=repr(root)):
                self.b.resolve(root, "")

    def test_missing_path_refused(self):
        with self.assertRaises(pcfiles.PathRefused):
            self.b.resolve(0, "nope")

    def test_symlink_escape_refused(self):
        link = os.path.join(self.root, "link")
        try:
            os.symlink(self.secret, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not permitted here")
        with self.assertRaises(pcfiles.PathRefused):
            self.b.resolve(0, "link")
        with self.assertRaises(pcfiles.PathRefused):
            self.b.resolve_file(0, "link/key.stl")
        names = [e["name"] for e in self.b.listing(0, "")["entries"]]
        self.assertNotIn("link", names)

    def test_junction_escape_refused(self):
        if os.name != "nt":
            self.skipTest("junctions are Windows only")
        import subprocess
        link = os.path.join(self.root, "junc")
        r = subprocess.run(["cmd", "/c", "mklink", "/J", link, self.secret], capture_output=True)
        if r.returncode != 0:
            self.skipTest("cannot create a junction here")
        with self.assertRaises(pcfiles.PathRefused):
            self.b.resolve_file(0, "junc/key.stl")
        self.assertNotIn("junc", [e["name"] for e in self.b.listing(0, "")["entries"]])
        os.rmdir(link)

    def test_resolve_file_type(self):
        self.assertTrue(self.b.resolve_file(0, "a.stl").endswith("a.stl"))
        with self.assertRaises(pcfiles.PathRefused):
            self.b.resolve_file(0, "notes.txt")
        with self.assertRaises(pcfiles.PathRefused):
            self.b.resolve_file(0, "sub")

    def test_inbox_delete_only_flat_inbox_files(self):
        self.assertTrue(self.b.inbox_file("phone.stl").endswith("phone.stl"))
        for bad in ("../root/a.stl", "sub/x.stl", "..", "nope.stl", "C:\\x.stl", ""):
            with self.assertRaises(pcfiles.PathRefused, msg=repr(bad)):
                self.b.inbox_file(bad)
        plain = pcfiles.Browser([("Root", self.root)])
        with self.assertRaises(pcfiles.PathRefused):
            plain.inbox_file("a.stl")

    def test_entry_cap(self):
        many = os.path.join(self.root, "many")
        os.makedirs(many)
        for i in range(pcfiles.MAX_ENTRIES + 20):
            helpers.write(os.path.join(many, "f%04d.stl" % i), b"")
        out = self.b.listing(0, "many")
        self.assertEqual(len(out["entries"]), pcfiles.MAX_ENTRIES)
        self.assertTrue(out["truncated"])


if __name__ == "__main__":
    unittest.main()
