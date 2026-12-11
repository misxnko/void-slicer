import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
import uuid
import zipfile

import helpers  # noqa: F401
import auth
import server

os.environ["VOID_REMOTE_QUIET"] = "1"


class Base(unittest.TestCase):
    PIN = "123456"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.app_dir = os.path.join(t, "app")
        cls.profile = os.path.join(t, "profile")
        cls.ws = os.path.join(t, "ws")
        cls.browse = os.path.join(t, "browse")
        os.makedirs(os.path.join(cls.app_dir, "resources", "profiles"))
        os.makedirs(cls.profile)
        os.makedirs(os.path.join(cls.browse, "sub"))
        with open(os.path.join(cls.browse, "cube.stl"), "wb") as h:
            h.write(b"solid x")
        with open(os.path.join(t, "outside.stl"), "wb") as h:
            h.write(b"top secret")
        cls.start()

    @classmethod
    def start(cls):
        cls.app = server.App(cls.app_dir, cls.profile, cls.ws, [cls.browse], pin=cls.PIN)
        cls.httpd = server.make_server(cls.app, "127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def stop(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.app.close()

    @classmethod
    def tearDownClass(cls):
        cls.stop()
        cls.tmp.cleanup()

    def call(self, method, path, body=None, headers=None, cookie=None, csrf=True, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {}
        if csrf and method in ("POST", "DELETE"):
            h["X-Void-Remote"] = "1"
        if cookie:
            h["Cookie"] = "void_remote=" + cookie
        if host is not None:
            h["Host"] = host
        h.update(headers or {})
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        out = (r.status, data, r)
        conn.close()
        return out

    def jcall(self, *a, **k):
        status, data, resp = self.call(*a, **k)
        try:
            return status, json.loads(data), resp
        except ValueError:
            return status, data, resp

    def pair(self, pin=None):
        status, data, resp = self.jcall("POST", "/api/pair", json.dumps({"pin": pin or self.PIN}).encode(), {"Content-Type": "application/json"})
        cookie = None
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                cookie = v
        return status, cookie

    def token(self):
        status, cookie = self.pair()
        self.assertEqual(status, 200, cookie)
        return cookie.split(";")[0].split("=", 1)[1]

    def multipart(self, fields, files):
        b = uuid.uuid4().hex
        out = b""
        for k, v in fields.items():
            out += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode()
        for name, data in files:
            out += ('--%s\r\nContent-Disposition: form-data; name="files"; filename="%s"\r\n\r\n' % (b, name)).encode() + data + b"\r\n"
        out += ("--%s--\r\n" % b).encode()
        return out, {"Content-Type": "multipart/form-data; boundary=" + b}


class AuthTests(Base):
    def test_01_cookie_required(self):
        for path in ("/api/jobs", "/api/printers", "/api/files/roots", "/api/files/list?root=0"):
            self.assertEqual(self.call("GET", path)[0], 401, path)
        self.assertEqual(self.call("GET", "/api/jobs", cookie="forged")[0], 401)

    def test_02_static_is_public(self):
        status, data, resp = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Void Remote", data)
        self.assertEqual(self.call("GET", "/app.js")[0], 200)
        self.assertEqual(self.call("GET", "/manifest.webmanifest")[0], 200)
        self.assertEqual(self.call("GET", "/../server.py")[0], 404)
        self.assertEqual(self.call("GET", "/%2e%2e/server.py")[0], 404)
        self.assertEqual(self.call("GET", "/static/../server.py")[0], 404)

    def test_03_csrf_header(self):
        status, data, _ = self.jcall("POST", "/api/pair", json.dumps({"pin": self.PIN}).encode(), csrf=False)
        self.assertEqual(status, 403)
        tok = self.token()
        self.assertEqual(self.call("DELETE", "/api/jobs/" + "a" * 24, cookie=tok, csrf=False)[0], 403)
        self.assertEqual(self.call("DELETE", "/api/jobs/" + "a" * 24, cookie=tok)[0], 404)

    def test_04_host_check(self):
        for bad in ("evil.example.com", "evil.example.com:8765", "attacker.test", "127.0.0.1.evil.com"):
            self.assertEqual(self.call("GET", "/", host=bad)[0], 400, bad)
        for good in ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port, "192.168.1.5:8765", "[::1]:8765"):
            self.assertEqual(self.call("GET", "/", host=good)[0], 200, good)
        self.assertEqual(self.call("GET", "/", headers={"Origin": "http://evil.example.com"})[0], 403)

    def test_05_cookie_flags_and_hashed_storage(self):
        status, cookie = self.pair()
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        token = cookie.split(";")[0].split("=", 1)[1]
        self.assertGreaterEqual(len(token), 43)  # 32 random bytes, urlsafe
        with open(os.path.join(self.ws, "paired.json"), encoding="utf-8") as handle:
            stored = handle.read()
        self.assertNotIn(token, stored)
        self.assertEqual(self.call("GET", "/api/jobs", cookie=token)[0], 200)

    def test_06_pairing_survives_restart(self):
        token = self.token()
        type(self).stop()
        type(self).start()
        self.assertEqual(self.call("GET", "/api/jobs", cookie=token)[0], 200)

    def test_99_lockout(self):
        # runs last (name order): five wrong codes are 401, then the client is locked even with the right one
        codes = [self.pair("000000")[0] for _ in range(5)]
        self.assertEqual(codes, [401] * 5)
        status, _ = self.pair("000000")
        self.assertEqual(status, 429)
        status, _ = self.pair(self.PIN)
        self.assertEqual(status, 429)


class LockoutClockTests(unittest.TestCase):
    def test_window_expires(self):
        now = [0.0]
        with tempfile.TemporaryDirectory() as tmp:
            p = auth.Pairing(tmp, pin="111111", clock=lambda: now[0])
            for _ in range(5):
                self.assertEqual(p.try_pair("1.2.3.4", "000000")[0], "wrong")
            self.assertEqual(p.try_pair("1.2.3.4", "111111")[0], "locked")
            self.assertEqual(p.try_pair("5.6.7.8", "111111")[0], "ok")  # other clients unaffected
            now[0] = 301
            self.assertEqual(p.try_pair("1.2.3.4", "111111")[0], "ok")


class ApiTests(Base):
    def setUp(self):
        self.tok = self.token()

    def test_files_roots_and_list(self):
        status, roots, _ = self.jcall("GET", "/api/files/roots", cookie=self.tok)
        self.assertEqual(status, 200)
        self.assertEqual([r["name"] for r in roots], ["browse", "Inbox (from phone)"])
        status, listing, _ = self.jcall("GET", "/api/files/list?root=0&path=", cookie=self.tok)
        self.assertEqual([e["name"] for e in listing["entries"]], ["sub", "cube.stl"])
        for bad in ("..", "..\\..\\Windows", "../outside.stl", "C:\\Windows", "/etc", "cube.stl:stream", "sub/../.."):
            from urllib.parse import quote
            status, data, _ = self.jcall("GET", "/api/files/list?root=0&path=" + quote(bad), cookie=self.tok)
            self.assertEqual(status, 404, bad)
            self.assertNotIn("secret", json.dumps(data))
        self.assertEqual(self.jcall("GET", "/api/files/list?root=9&path=", cookie=self.tok)[0], 404)

    def test_inbox_upload_list_delete(self):
        body, h = self.multipart({}, [("from phone.stl", b"solid phone"), ("from phone.stl", b"solid again")])
        status, data, _ = self.jcall("POST", "/api/inbox", body, h, cookie=self.tok)
        self.assertEqual(status, 200, data)
        names = [s["name"] for s in data["saved"]]
        self.assertEqual(len(set(n.lower() for n in names)), 2)  # never overwritten
        status, listing, _ = self.jcall("GET", "/api/files/list?root=1&path=", cookie=self.tok)
        listed = [e["name"] for e in listing["entries"]]
        for n in names:
            self.assertIn(n, listed)
        bad, h = self.multipart({}, [("evil.exe", b"MZ")])
        self.assertEqual(self.jcall("POST", "/api/inbox", bad, h, cookie=self.tok)[0], 400)
        from urllib.parse import quote
        self.assertEqual(self.jcall("DELETE", "/api/inbox/" + quote(names[0]), cookie=self.tok)[0], 200)
        self.assertFalse(os.path.exists(os.path.join(self.app.inbox, names[0])))
        # no delete anywhere else
        self.assertEqual(self.jcall("DELETE", "/api/inbox/" + quote("../browse/cube.stl", safe=""), cookie=self.tok)[0], 404)
        self.assertEqual(self.jcall("DELETE", "/api/inbox/cube.stl", cookie=self.tok)[0], 404)
        self.assertTrue(os.path.exists(os.path.join(self.browse, "cube.stl")))
        self.assertEqual(self.jcall("DELETE", "/api/files/list?root=0&path=cube.stl", cookie=self.tok)[0], 404)

    def test_job_validation_errors_are_plain(self):
        body, h = self.multipart({"settings": "{}"}, [("a.stl", b"solid")])
        status, data, _ = self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "Choose a printer first.")
        body, h = self.multipart({"settings": "{}"}, [])
        self.assertEqual(self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)[0], 400)
        body, h = self.multipart({"settings": "{}", "pc_files": json.dumps([{"root": 0, "path": "..\\..\\Windows"}])}, [])
        self.assertEqual(self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)[0], 404)
        body, h = self.multipart({"settings": "{}", "pc_files": json.dumps([{"root": 0, "path": "C:\\Windows\\notepad.exe"}])}, [])
        self.assertEqual(self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)[0], 404)
        self.assertEqual(os.listdir(os.path.join(self.ws, "jobs")) if os.path.isdir(os.path.join(self.ws, "jobs")) else [], [])  # nothing left behind

    def test_project_job_fails_politely_without_slicer(self):
        body, h = self.multipart({"settings": "{}"}, [("proj.3mf", b"PK not really")])
        status, data, _ = self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)
        self.assertEqual(status, 201, data)
        jid = data["id"]
        for _ in range(100):
            status, job, _ = self.jcall("GET", "/api/jobs/" + jid, cookie=self.tok)
            if job["state"] in ("failed", "done"):
                break
            time.sleep(0.1)
        self.assertEqual(job["state"], "failed")
        self.assertTrue(job["error"].startswith("Could not slice:"))
        self.assertNotIn("Traceback", job["error"])
        self.assertNotIn(self.ws, json.dumps(job))
        self.assertEqual(self.jcall("DELETE", "/api/jobs/" + jid, cookie=self.tok)[0], 200)
        self.assertEqual(self.jcall("GET", "/api/jobs/" + jid, cookie=self.tok)[0], 404)

    def test_pc_files_job_is_copied(self):
        body, h = self.multipart({"settings": "{}", "pc_files": json.dumps([{"root": 0, "path": "cube.stl"}])}, [])
        status, data, _ = self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)
        self.assertEqual(status, 400, data)  # accepted the file, but an STL needs a printer
        self.assertEqual(data["error"], "Choose a printer first.")

    def test_zip_upload_rules(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("readme.txt", "hi")
        body, h = self.multipart({"settings": "{}"}, [("junk.zip", buf.getvalue())])
        status, data, _ = self.jcall("POST", "/api/jobs", body, h, cookie=self.tok)
        self.assertEqual(status, 400)
        self.assertIn("No printable models", data["error"])

    def test_bad_ids_and_methods(self):
        for path in ("/api/jobs/..", "/api/jobs/short", "/api/jobs/%2e%2e%2f%2e%2e", "/api/jobs/" + "a" * 24 + "/plate/1.png"):
            self.assertEqual(self.jcall("GET", path, cookie=self.tok)[0], 404, path)
        self.assertEqual(self.call("PUT", "/api/jobs", cookie=self.tok)[0], 405)


if __name__ == "__main__":
    unittest.main()
