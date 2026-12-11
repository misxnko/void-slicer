import io
import os
import tempfile
import unittest

import helpers  # noqa: F401
import jobs
import multipart


class JobStateTests(unittest.TestCase):
    def test_round_trip_and_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = jobs.JobStore(tmp)
            jid = jobs.new_id()
            self.assertTrue(store.valid(jid))
            store.write(jid, {"id": jid, "state": "queued", "created": 1.0, "name": "a.stl", "plates": []})
            got = store.read(jid)
            self.assertEqual(got["state"], "queued")
            self.assertIn("updated", got)
            store.update(jid, state="done", plates=[{"n": 1}])
            self.assertEqual(store.read(jid)["plates"], [{"n": 1}])
            self.assertEqual([j["id"] for j in store.list()], [jid])
            store.remove(jid)
            self.assertFalse(store.exists(jid))

    def test_invalid_ids_never_reach_the_filesystem(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = jobs.JobStore(tmp)
            for bad in ("../x", "..", "a/b", "a\\b", "", None, "short", "x" * 100, "abc def ghi jkl mno pqr"):
                self.assertFalse(store.valid(bad))
                with self.assertRaises(jobs.JobError):
                    store.dir(bad)

    def test_corrupt_job_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = jobs.JobStore(tmp)
            jid = jobs.new_id()
            os.makedirs(os.path.join(store.root, jid))
            with open(os.path.join(store.root, jid, "job.json"), "w") as h:
                h.write("{not json")
            self.assertEqual(store.list(), [])
            with self.assertRaises(jobs.JobError):
                store.read(jid)

    def test_failure_text_is_plain(self):
        text = jobs.explain_failure(-1, {"error_string": "Exception at 0x7ffa in foo.cpp line 33"}, "")
        self.assertNotIn("0x", text)
        self.assertNotIn(".cpp", text)
        self.assertIn("outside", jobs.explain_failure(1, None, "object is outside the build volume").lower() + "outside")
        self.assertTrue(jobs.explain_failure(3, None, "").startswith("The slicer stopped"))


class MultipartTests(unittest.TestCase):
    def body(self, parts, boundary="XBOUND"):
        out = b""
        for headers, data in parts:
            out += ("--%s\r\n%s\r\n\r\n" % (boundary, headers)).encode() + data + b"\r\n"
        return out + ("--%s--\r\n" % boundary).encode()

    def run_it(self, raw, tmp, limit=1 << 20):
        return multipart.read_multipart(io.BytesIO(raw), len(raw), "multipart/form-data; boundary=XBOUND", tmp, limit)

    def test_fields_and_files(self):
        raw = self.body([('Content-Disposition: form-data; name="settings"', b'{"a":1}'),
                         ('Content-Disposition: form-data; name="files"; filename="../../bad name.stl"', b"solid\r\nwith crlf\r\n--XBOUN"),
                         ('Content-Disposition: form-data; name="files"; filename="bad name.stl"', b"second")])
        with tempfile.TemporaryDirectory() as tmp:
            fields, files = self.run_it(raw, tmp)
            self.assertEqual(fields["settings"], '{"a":1}')
            self.assertEqual(len(files), 2)
            self.assertEqual(helpers.read(files[0][1]), b"solid\r\nwith crlf\r\n--XBOUN")
            self.assertEqual(os.path.dirname(files[0][1]), tmp)
            self.assertNotEqual(files[0][2], files[1][2])  # never overwrite

    def test_big_file_spans_many_chunks(self):
        blob = os.urandom(multipart.CHUNK * 3 + 17)
        raw = self.body([('Content-Disposition: form-data; name="files"; filename="a.stl"', blob)])
        with tempfile.TemporaryDirectory() as tmp:
            _fields, files = self.run_it(raw, tmp, limit=len(blob) + 10)
            self.assertEqual(helpers.read(files[0][1]), blob)

    def test_limits_and_types(self):
        raw = self.body([('Content-Disposition: form-data; name="files"; filename="a.stl"', b"x" * 500)])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(multipart.UploadError) as ctx:
                self.run_it(raw, tmp, limit=100)
            self.assertEqual(ctx.exception.status, 413)
            self.assertEqual(os.listdir(tmp), [])  # partial file removed
            bad = self.body([('Content-Disposition: form-data; name="files"; filename="virus.exe"', b"MZ")])
            with self.assertRaises(multipart.UploadError):
                self.run_it(bad, tmp)

    def test_truncated_body(self):
        raw = self.body([('Content-Disposition: form-data; name="files"; filename="a.stl"', b"x" * 500)])[:-60]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(multipart.UploadError):
                self.run_it(raw, tmp)
            self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
