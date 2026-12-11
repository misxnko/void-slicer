"""Void Remote: a small local web server so a phone can slice with Void Slicer on this PC.

Standard library only. Nothing here talks to a printer.
"""
import argparse
import json
import mimetypes
import os
import re
import shutil
import socket
import sys
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import auth  # noqa: E402
import jobs as jobs_mod  # noqa: E402
import multipart  # noqa: E402
import pcfiles  # noqa: E402
import presets as presets_mod  # noqa: E402
import ziputil  # noqa: E402

MAX_UPLOAD = 512 * 1024 * 1024
MAX_JSON = 1 << 20
STATIC_DIR = os.path.join(HERE, "static")
MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".webmanifest": "application/manifest+json", ".png": "image/png", ".ttf": "font/ttf", ".txt": "text/plain; charset=utf-8",
        ".svg": "image/svg+xml"}
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
       "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class App:
    """Everything the request handlers share."""

    def __init__(self, application, profile, workspace, browse=None, pin=None):
        self.workspace = os.path.realpath(workspace)
        os.makedirs(self.workspace, exist_ok=True)
        self.inbox = os.path.join(self.workspace, "inbox")
        os.makedirs(self.inbox, exist_ok=True)
        self.pairing = auth.Pairing(self.workspace, pin=pin)
        self.index = presets_mod.PresetIndex(application, profile)
        self.jobs = jobs_mod.JobManager(self.workspace, application, self.index)
        self.browser = pcfiles.Browser(self._roots(browse), inbox=self.inbox)
        self.static = self._scan_static()

    def _roots(self, browse):
        roots, used = [], set()

        def add(name, path):
            base, n = name, 2
            while name.lower() in used:
                name = "%s (%d)" % (base, n)
                n += 1
            used.add(name.lower())
            roots.append((name, path))

        if browse:
            for path in browse:
                add(os.path.basename(os.path.normpath(path)) or path, path)
        else:
            home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
            for folder in ("Desktop", "Documents", "Downloads"):
                path = os.path.join(home, folder)
                if os.path.isdir(path):
                    add(folder, path)
        add("Inbox (from phone)", self.inbox)
        return roots

    @staticmethod
    def _scan_static():
        found = {}
        for base, _dirs, names in os.walk(STATIC_DIR):
            for name in names:
                full = os.path.join(base, name)
                rel = os.path.relpath(full, STATIC_DIR).replace(os.sep, "/")
                if os.path.splitext(name)[1].lower() in MIME:
                    found["/" + rel] = full
        return found

    def close(self):
        self.jobs.shutdown()


class Handler(BaseHTTPRequestHandler):
    server_version = "VoidRemote"
    sys_version = ""
    app = None  # set on the subclass

    # ---- plumbing ----------------------------------------------------------------------
    def log_message(self, fmt, *args):
        if os.environ.get("VOID_REMOTE_QUIET") != "1":
            sys.stderr.write("%s %s\n" % (self.address_string(), (fmt % args)[:200]))

    def _send(self, status, body=b"", ctype="application/json", extra=None, length=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body) if length is None else length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        if self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        for key, value in (extra or []):
            self.send_header(key, value)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, data, extra=None):
        self._send(status, json.dumps(data).encode("utf-8"), extra=extra)

    def _error(self, status, message, extra=None):
        self.close_connection = True
        self._json(status, {"error": message}, extra=extra)

    def _body_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise jobs_mod.JobError("Bad request.")
        if length < 0 or length > MAX_JSON:
            raise jobs_mod.JobError("That request is too large.", 413)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise jobs_mod.JobError("Bad request.")
        if not isinstance(data, dict):
            raise jobs_mod.JobError("Bad request.")
        return data

    # ---- entry points ------------------------------------------------------------------
    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def do_PUT(self):
        self._error(405, "Not allowed.")

    do_PATCH = do_PUT

    def _dispatch(self):
        try:
            if not auth.host_allowed(self.headers.get("Host", "")):
                return self._error(400, "Open this page using the PC's IP address.")
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host", ""):
                return self._error(403, "Not allowed.")
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if not path.startswith("/api/"):
                if self.command not in ("GET", "HEAD"):
                    return self._error(405, "Not allowed.")
                return self._static(path)
            if self.command in ("POST", "DELETE") and self.headers.get("X-Void-Remote") != "1":
                return self._error(403, "Missing request header.")
            if path == "/api/pair" and self.command == "POST":
                return self._pair()
            token = auth.cookie_value(self.headers.get("Cookie"))
            if not self.app.pairing.valid(token):
                return self._error(401, "Pair this phone first.")
            self._api(path, urllib.parse.parse_qs(parsed.query, keep_blank_values=True))
        except jobs_mod.JobError as err:
            self._error(err.status, str(err))
        except multipart.UploadError as err:
            self._error(err.status, str(err))
        except pcfiles.PathRefused as err:
            self._error(404, str(err))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as err:  # never show internals to the phone
            sys.stderr.write("Request failed: %r\n" % (err,))
            try:
                self._error(500, "Something went wrong on the PC.")
            except OSError:
                pass

    # ---- static ------------------------------------------------------------------------
    def _static(self, path):
        if path == "/":
            path = "/index.html"
        full = self.app.static.get(path)
        if full is None:
            return self._error(404, "Not found.")
        ext = os.path.splitext(full)[1].lower()
        cache = "public, max-age=86400" if ext in (".png", ".ttf") else "no-cache"
        self._file(full, MIME[ext], extra=[("Cache-Control", cache)])

    def _file(self, path, ctype, extra=None, download_name=None, start=None, size=None):
        try:
            handle = open(path, "rb")
        except OSError:
            return self._error(404, "Not found.")
        with handle:
            total = os.fstat(handle.fileno()).st_size if size is None else size
            headers = list(extra or [])
            if download_name:
                ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", download_name)
                headers.append(("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s"
                                % (ascii_name, urllib.parse.quote(download_name))))
            self._send(200, b"", ctype, extra=headers, length=total)
            if self.command == "HEAD":
                return
            left = total
            while left > 0:
                chunk = handle.read(min(256 * 1024, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    # ---- pairing -----------------------------------------------------------------------
    def _pair(self):
        ip = self.client_address[0]
        body = self._body_json()
        pin = body.get("pin")
        status, value = self.app.pairing.try_pair(ip, str(pin).strip() if pin is not None else "")
        if status == "locked":
            return self._error(429, "Too many wrong codes. Try again in a few minutes.", extra=[("Retry-After", str(value))])
        if status == "wrong":
            return self._error(401, "That code is not right.")
        cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (auth.COOKIE, value, 365 * 24 * 3600)
        self._json(200, {"ok": True}, extra=[("Set-Cookie", cookie)])

    # ---- api ---------------------------------------------------------------------------
    def _api(self, path, query):
        parts = [urllib.parse.unquote(p) for p in path.split("/")[2:]]
        method = self.command
        app = self.app
        head = parts[0] if parts else ""
        if head == "printers" and method in ("GET", "HEAD"):
            if len(parts) == 1:
                return self._json(200, [{k: p[k] for k in ("id", "name", "model", "nozzle", "bed", "user")} for p in app.index.printers()])
            if len(parts) == 3 and parts[2] == "options":
                try:
                    return self._json(200, app.index.options(parts[1]))
                except KeyError:
                    return self._error(404, "That printer is not available.")
        elif head == "jobs":
            return self._jobs_api(parts[1:], method)
        elif head == "files" and method in ("GET", "HEAD"):
            if parts[1:] == ["roots"]:
                return self._json(200, app.browser.root_list())
            if parts[1:] == ["list"]:
                root = query.get("root", [""])[0]
                rel = query.get("path", [""])[0]
                return self._json(200, app.browser.listing(root, rel))
        elif head == "inbox":
            if len(parts) == 1 and method == "POST":
                return self._inbox_upload()
            if len(parts) == 2 and method == "DELETE":
                real = app.browser.inbox_file(parts[1])
                os.remove(real)
                return self._json(200, {"ok": True})
        self._error(404, "Not found.")

    def _read_upload(self, dest_dir):
        ctype = self.headers.get("Content-Type", "")
        if not ctype.lower().startswith("multipart/form-data"):
            raise jobs_mod.JobError("Send the files as a form upload.")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise jobs_mod.JobError("The upload needs a size.", 411)
        if length <= 0 or length > MAX_UPLOAD + (2 << 20):
            self.close_connection = True
            raise jobs_mod.JobError("The files are larger than the 512 MB limit.", 413)
        return multipart.read_multipart(self.rfile, length, ctype, dest_dir, MAX_UPLOAD)

    def _inbox_upload(self):
        fields, files = self._read_upload(self.app.inbox)
        if not files:
            raise jobs_mod.JobError("Choose at least one file.")
        self._json(200, {"saved": [{"name": saved, "size": size} for (_o, _p, saved, size) in files]})

    def _jobs_api(self, parts, method):
        app = self.app
        store = app.jobs.store
        if not parts:
            if method in ("GET", "HEAD"):
                return self._json(200, [app.jobs.public(j) for j in store.list()])
            if method == "POST":
                return self._create_job()
            return self._error(405, "Not allowed.")
        job_id = parts[0]
        if not store.valid(job_id):
            return self._error(404, "That job was not found.")
        rest = parts[1:]
        if not rest:
            if method in ("GET", "HEAD"):
                return self._json(200, app.jobs.public(store.read(job_id)))
            if method == "DELETE":
                app.jobs.delete(job_id)
                return self._json(200, {"ok": True})
        elif rest == ["download"] and method in ("GET", "HEAD"):
            path, job = app.jobs.sliced_path(job_id)
            base = os.path.splitext(ziputil.safe_name(job.get("name") or "job"))[0] or "job"
            return self._file(path, "application/octet-stream", download_name=base + ".gcode.3mf")
        elif len(rest) == 2 and rest[0] == "plate" and method in ("GET", "HEAD"):
            m = re.fullmatch(r"(\d{1,4})\.(png|gcode)", rest[1])
            if m:
                return self._plate(job_id, int(m.group(1)), m.group(2))
        elif rest == ["reslice"] and method == "POST":
            body = self._body_json()
            info = app.jobs.reslice(job_id, body)
            return self._json(201, app.jobs.public(info))
        self._error(404, "Not found.")

    def _plate(self, job_id, n, kind):
        jobs = self.app.jobs
        job = jobs.store.read(job_id)
        plate = next((p for p in job.get("plates", []) if p["n"] == n), None)
        if job["state"] != "done" or plate is None:
            return self._error(404, "That plate was not found.")
        if kind == "png":
            if not plate.get("thumbnail"):
                return self._error(404, "No preview for this plate.")
            path = os.path.join(jobs.store.dir(job_id), "plates", "plate_%d.png" % n)
            return self._file(path, "image/png", extra=[("Cache-Control", "private, max-age=3600")])
        import zipfile
        sliced, _job = jobs.sliced_path(job_id)
        try:
            archive = zipfile.ZipFile(sliced)
        except (zipfile.BadZipFile, OSError):
            return self._error(410, "The sliced file is no longer available.")
        with archive:
            try:
                info = archive.getinfo("Metadata/plate_%d.gcode" % n)
            except KeyError:
                return self._error(404, "No G-code for this plate.")
            base = os.path.splitext(ziputil.safe_name(job.get("name") or "job"))[0] or "job"
            name = "%s_plate_%d.gcode" % (base, n)
            ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", name)
            self._send(200, b"", "text/plain; charset=utf-8", length=info.file_size, extra=[
                ("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name)))])
            if self.command == "HEAD":
                return
            with archive.open(info) as src:
                shutil.copyfileobj(src, self.wfile, 256 * 1024)

    def _create_job(self):
        app = self.app
        job_id = jobs_mod.new_id()
        job_dir = app.jobs.store.dir(job_id)
        input_dir = os.path.join(job_dir, "input")
        os.makedirs(input_dir)
        try:
            fields, files = self._read_upload(input_dir)
            try:
                settings_raw = json.loads(fields.get("settings") or "{}")
                pc_files = json.loads(fields.get("pc_files") or "[]")
            except ValueError:
                raise jobs_mod.JobError("Bad request.")
            if not isinstance(pc_files, list) or len(pc_files) > 200:
                raise jobs_mod.JobError("Too many files from the PC.")
            total = sum(f[3] for f in files)
            for item in pc_files:
                if not isinstance(item, dict):
                    raise jobs_mod.JobError("Bad request.")
                real = app.browser.resolve_file(item.get("root"), item.get("path"))
                size = os.path.getsize(real)
                total += size
                if total > MAX_UPLOAD:
                    raise jobs_mod.JobError("The files are larger than the 512 MB limit.", 413)
                dest, _name = ziputil.unique_path(input_dir, os.path.basename(real))
                shutil.copyfile(real, dest)
            # unpack zips
            for name in sorted(os.listdir(input_dir)):
                if name.lower().endswith(".zip"):
                    zpath = os.path.join(input_dir, name)
                    try:
                        ziputil.extract(zpath, input_dir)
                    except ziputil.ZipProblem as err:
                        raise jobs_mod.JobError(str(err))
                    os.remove(zpath)
            names = sorted(os.listdir(input_dir))
            if not names:
                raise jobs_mod.JobError("Add at least one model file.")
            settings = app.jobs.normalize_settings(settings_raw, names)
            display = None
            uploaded = [f[0] for f in files]
            if len(uploaded) == 1 and not pc_files and uploaded[0].lower().endswith(".zip"):
                display = os.path.splitext(ziputil.safe_name(uploaded[0]))[0]
            elif len(pc_files) == 1 and not uploaded and str(pc_files[0].get("path", "")).lower().endswith(".zip"):
                display = os.path.splitext(ziputil.safe_name(os.path.basename(str(pc_files[0]["path"]))))[0]
            info = app.jobs.create(job_id, settings, display)
        except BaseException:
            self.close_connection = True
            app.jobs.store.remove(job_id)
            raise
        self._json(201, app.jobs.public(info))


# ---- startup helpers -----------------------------------------------------------------------
def lan_addresses():
    found = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the outgoing interface
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and ip not in found:
                found.append(ip)
    except OSError:
        pass
    return [ip for ip in found if not ip.startswith("127.") and not ip.startswith("169.254.")]


def make_server(app, host, port):
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Void Remote: slice from your phone using Void Slicer on this PC.")
    parser.add_argument("--application", required=True, help="Void Slicer application folder (has orca-slicer.exe)")
    parser.add_argument("--profile", required=True, help="Void Slicer user data folder (read only)")
    parser.add_argument("--workspace", required=True, help="Folder for jobs, the inbox and pairing data")
    parser.add_argument("--browse", action="append", help="Folder the phone may browse (repeatable). Default: Desktop, Documents, Downloads")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if not os.path.isfile(os.path.join(args.application, "orca-slicer.exe")):
        parser.error("orca-slicer.exe was not found in --application")
    app = App(args.application, args.profile, args.workspace, args.browse)
    server = make_server(app, args.host, args.port)
    port = server.server_address[1]
    print("Void Remote is running. Pairing code: %s" % app.pairing.pin, flush=True)
    if args.host in ("0.0.0.0", "::"):
        for ip in lan_addresses():
            print("  Open on your phone: http://%s:%d/" % (ip, port), flush=True)
        print("  On this PC:         http://127.0.0.1:%d/" % port, flush=True)
    else:
        print("  Open: http://%s:%d/" % (args.host, port), flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("Stopping...", flush=True)
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
