import os
import tempfile
import unittest
import zipfile

import helpers  # noqa: F401
import ziputil


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)


class ClassifyTests(unittest.TestCase):
    def test_classify(self):
        c = ziputil.classify
        self.assertEqual(c("a/b/part.STL"), "model")
        self.assertEqual(c("part.step"), "model")
        self.assertEqual(c("proj.3mf"), "project")
        self.assertEqual(c("__MACOSX/part.stl"), "skip")
        self.assertEqual(c("dir/.hidden.stl"), "skip")
        self.assertEqual(c("notes.txt"), "skip")
        self.assertEqual(c("folder/"), "skip")
        self.assertEqual(c("../evil.stl"), "skip")
        self.assertEqual(c("noext"), "skip")
        self.assertEqual(c("x.zip.amf"), "skip")

    def test_plan_limits(self):
        entries = [("a.stl", 10), ("b.stl", 0), ("c.txt", 5), ("d.stl", ziputil.MAX_FILE_BYTES + 1)]
        p = ziputil.plan(entries)
        self.assertEqual(p["models"], [0])
        self.assertEqual(p["skipped"], 2)
        self.assertEqual(p["too_large"], 1)
        many = [("f%d.stl" % i, 1) for i in range(ziputil.MAX_FILES + 5)]
        p = ziputil.plan(many)
        self.assertEqual(len(p["models"]), ziputil.MAX_FILES)
        self.assertEqual(p["too_large"], 5)

    def test_safe_name_and_unique(self):
        self.assertEqual(ziputil.safe_name("../../x:y.stl"), "x_y.stl")
        self.assertEqual(ziputil.safe_name("C:\\dir\\a.stl"), "a.stl")
        self.assertTrue(ziputil.safe_name("CON.stl").startswith("_"))
        self.assertTrue(ziputil.safe_name(".hidden").startswith("model"))
        with tempfile.TemporaryDirectory() as tmp:
            a, na = ziputil.unique_path(tmp, "a.stl")
            b, nb = ziputil.unique_path(tmp, "A.stl")  # same file on Windows
            c, nc = ziputil.unique_path(tmp, "a.stl")
            self.assertEqual(len({a.lower(), c.lower()}), 2)
            self.assertEqual(nc, "a (2).stl") if os.name != "nt" else self.assertNotEqual(nc, "a.stl")
            self.assertNotEqual(na, nc)


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.out = os.path.join(self.dir, "out")
        os.mkdir(self.out)

    def tearDown(self):
        self.tmp.cleanup()

    def z(self, entries):
        path = os.path.join(self.dir, "t.zip")
        make_zip(path, entries)
        return path

    def test_traversal_names_are_flattened_or_skipped(self):
        path = self.z([("../../escape.stl", b"solid x"), ("ok/../inner.stl", b"solid y"), ("..\\win.stl", b"solid z"),
                       ("deep/dir/fine.stl", b"solid ok")])
        written = ziputil.extract(path, self.out)
        names = sorted(n for n, _ in written)
        self.assertEqual(names, ["fine.stl"])  # traversal entries are skipped, safe ones are flattened
        for n in names:
            self.assertEqual(os.path.dirname(os.path.join(self.out, n)), self.out)
        self.assertEqual(sorted(os.listdir(self.out)), names)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "escape.stl")))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.dir), "escape.stl")))

    def test_macosx_dotfiles_and_junk_skipped(self):
        path = self.z([("__MACOSX/._a.stl", b"x"), (".DS_Store", b"x"), ("a.stl", b"solid"), ("readme.txt", b"hi"), ("sub/", b"")])
        written = ziputil.extract(path, self.out)
        self.assertEqual([n for n, _ in written], ["a.stl"])

    def test_duplicate_names_get_unique(self):
        path = self.z([("a/part.stl", b"one"), ("b/part.stl", b"two"), ("c/PART.stl", b"three")])
        written = ziputil.extract(path, self.out)
        self.assertEqual(len(written), 3)
        self.assertEqual(len({n.lower() for n, _ in written}), 3)

    def test_empty_result_is_an_error(self):
        path = self.z([("readme.txt", b"hi")])
        with self.assertRaises(ziputil.ZipProblem):
            ziputil.extract(path, self.out)

    def test_not_a_zip(self):
        path = os.path.join(self.dir, "bad.zip")
        helpers.write(path, b"not a zip")
        with self.assertRaises(ziputil.ZipProblem):
            ziputil.extract(path, self.out)

    def test_declared_size_limit(self):
        path = self.z([("a.stl", b"x" * 100)])
        with self.assertRaises(ziputil.ZipProblem):
            ziputil.extract(path, self.out, {"file": 50})
        self.assertEqual(os.listdir(self.out), [])

    def test_actual_size_limit_with_forged_header(self):
        path = self.z([("a.stl", b"x" * 5000)])
        # forge the declared uncompressed size in both headers so only the real byte count can catch it
        data = bytearray(helpers.read(path))
        import struct
        size = struct.pack("<I", 5000)
        fake = struct.pack("<I", 10)
        for sig in (b"PK\x03\x04", b"PK\x01\x02"):
            at = data.find(sig)
            off = at + (22 if sig == b"PK\x03\x04" else 24)
            self.assertEqual(bytes(data[off:off + 4]), size)
            data[off:off + 4] = fake
        helpers.write(path, bytes(data))
        with self.assertRaises(ziputil.ZipProblem):
            ziputil.extract(path, self.out, {"file": 100, "total": 100})
        self.assertEqual(os.listdir(self.out), [])  # partial file removed

    def test_total_limit(self):
        path = self.z([("a.stl", b"x" * 60), ("b.stl", b"y" * 60)])
        with self.assertRaises(ziputil.ZipProblem):
            ziputil.extract(path, self.out, {"total": 100})

    def test_file_count_limit(self):
        path = self.z([("f%d.stl" % i, b"x") for i in range(6)])
        with self.assertRaises(ziputil.ZipProblem):
            ziputil.extract(path, self.out, {"files": 5})


if __name__ == "__main__":
    unittest.main()
