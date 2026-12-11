#!/usr/bin/env python3
"""
A fake Snapmaker U1 for testing the Void Slicer pre-print dialog and upload code. Development tool only.

It imitates the parts of the U1's Moonraker (https://github.com/Snapmaker/u1-moonraker) that the slicer uses:

  GET  /printer/objects/query?print_task_config&filament_detect   toolheads and the print option flags
  GET  /api/version                                               what OctoPrint::test() needs
  GET  /server/info                                               what Moonraker::test() needs
  GET  /server/files/roots                                        storage roots
  POST /api/files/local                                           OctoPrint-style upload   (multipart)
  POST /server/files/upload                                       Moonraker-style upload   (multipart)
  WS   /websocket                                                 JSON-RPC: server.files.start_local_print

Uploads are stored below --root and answered like Moonraker does: a bare {"item": {...}, "print_started": ...}.
Every request is appended as one JSON line to --log (HTTP method, path, query, form fields without the file
bytes, and every JSON-RPC message). With --no-local-print the WebSocket answers server.files.start_local_print
with a JSON-RPC "Method not found" error, like firmware that predates the method.

It binds 127.0.0.1 only and uses nothing but the standard library.

    python fake_u1.py --log requests.jsonl [--port 0] [--root DIR] [--toolheads FILE_OR_JSON]
                      [--no-local-print] [--busy] [--api-key KEY]
"""
import argparse
import ast
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
from email.parser import BytesParser
from email.policy import default as email_default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

DEFAULT_TOOLHEADS = [
    {"exist": True, "type": "PLA", "sub_type": "Silk", "color": "E53935FF", "vendor": "Snapmaker"},
    {"exist": True, "type": "PETG", "sub_type": "NONE", "color": "1E88E5FF", "vendor": "Generic"},
    {"exist": False, "type": "NONE", "sub_type": "NONE", "color": "FFFFFFFF", "vendor": "NONE"},
    {"exist": True, "type": "PLA", "sub_type": "NONE", "color": "FDD835FF", "vendor": "NONE"},
]


class State:
    def __init__(self, args):
        self.args = args
        self.root = os.path.abspath(args.root)
        os.makedirs(self.root, exist_ok=True)
        self.log_lock = threading.Lock()
        self.toolheads = self._load_toolheads(args.toolheads)
        self.flags = {"auto_bed_leveling": True, "flow_calibrate": False,
                      "time_lapse_camera": False, "shaper_calibrate": False}
        self.next_job = 1

    @staticmethod
    def _load_toolheads(spec):
        if not spec:
            return DEFAULT_TOOLHEADS
        text = spec
        if os.path.isfile(spec):
            with open(spec, "r", encoding="utf-8") as f:
                text = f.read()
        data = json.loads(text)
        if not isinstance(data, list) or len(data) != 4:
            raise SystemExit("--toolheads needs a JSON list of 4 objects")
        return data

    def log(self, **entry):
        entry["ts"] = round(time.time(), 3)
        line = json.dumps(entry, ensure_ascii=False)
        with self.log_lock:
            with open(self.args.log, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def print_task_config(self):
        t = self.toolheads
        cfg = {
            "filament_exist": [bool(x.get("exist")) for x in t],
            "filament_type": [x.get("type", "NONE") for x in t],
            "filament_sub_type": [x.get("sub_type", "NONE") for x in t],
            "filament_color_rgba": [x.get("color", "FFFFFFFF") for x in t],
            "filament_vendor": [x.get("vendor", "NONE") for x in t],
        }
        cfg.update(self.flags)
        return cfg

    def authorized(self, headers):
        key = self.args.api_key
        return not key or headers.get("X-Api-Key") == key

    # ---- the firmware's checks of the parameters (print_task_config.cmd_SET_PRINT_TASK_PARAMETERS) ----
    def validate_options(self, options):
        problems = []
        for key in options:
            if key not in ("map_table", "bed_level", "flow_calibrate", "time_lapse_camera", "shaper_calibrate"):
                problems.append("unknown option " + key)
        if "map_table" in options:
            try:
                table = ast.literal_eval(str(options["map_table"]))
                if not isinstance(table, list) or len(table) > 32:
                    raise ValueError("not a list")
                for pair in table:
                    if len(pair) != 2 or not all(isinstance(v, int) for v in pair):
                        raise ValueError("bad pair")
                    if pair[0] >= 32 or pair[1] >= 4 or pair[0] < 0 or pair[1] < 0:
                        raise ValueError("out of range")
            except Exception as e:
                problems.append("[print_task_config] Invalid MAP_TABLE (%s)" % e)
        for key in ("bed_level", "flow_calibrate", "time_lapse_camera", "shaper_calibrate"):
            if key in options:
                try:
                    v = int(str(options[key]))
                    if v not in (0, 1):
                        raise ValueError
                except ValueError:
                    problems.append("%s must be 0 or 1, got %r" % (key.upper(), options[key]))
        return problems

    def start_local_print(self, params):
        path = params.get("path")
        options = params.get("options")
        if not path:
            return {"state": "error", "message": "path parameter is required"}
        if options is not None and not isinstance(options, dict):
            return {"state": "error", "message": "options must be a dictionary"}
        if self.args.busy:
            return {"state": "error", "message": "Printer is busy, cannot start print"}
        full = os.path.abspath(os.path.join(self.root, path))
        if not full.startswith(self.root) or not os.path.exists(full):
            return {"state": "error", "message": "File not found: %s" % path}
        problems = self.validate_options(options or {})
        if problems:
            return {"state": "error", "message": "Failed to start print: " + "; ".join(problems)}
        if os.path.splitext(full)[1].lower() not in (".gcode", ".3mf", ".zip"):
            return {"state": "error", "message": "Unsupported file type: " + os.path.splitext(full)[1]}
        # like start_print_advanced: the options become SDCARD_PRINT_FILE_WITH_PARAMETERS parameters
        script = 'SDCARD_PRINT_FILE_WITH_PARAMETERS FILENAME="%s"' % path
        for k, v in (options or {}).items():
            script += ' %s="%s"' % (str(k).upper(), str(v))
        self.log(kind="print_started", script=script, print_plate=params.get("print_plate", 1))
        # the print flags change what the printer reports next
        for key, flag in (("bed_level", "auto_bed_leveling"), ("flow_calibrate", "flow_calibrate"),
                          ("time_lapse_camera", "time_lapse_camera")):
            if key in (options or {}):
                self.flags[flag] = str(options[key]) == "1"
        return {"state": "success", "message": "Print started", "filename": path}


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "FakeU1/1.0"

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        # ------------------------------------------------------------------ helpers
        def _json(self, code, obj):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _deny(self):
            self._json(401, {"error": {"code": 401, "message": "Unauthorized"}})

        # ------------------------------------------------------------------ GET
        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query, keep_blank_values=True)
            is_ws = self.headers.get("Upgrade", "").lower() == "websocket"
            state.log(kind="http", method="GET", path=parts.path, query=sorted(query.keys()), websocket=is_ws,
                      api_key=self.headers.get("X-Api-Key"))
            if not state.authorized(self.headers):
                return self._deny()
            if parts.path == "/websocket" and is_ws:
                return self._websocket()
            if parts.path == "/api/version":
                return self._json(200, {"api": "0.1", "server": "1.5.0", "text": "OctoPrint (Moonraker) 1.5.0 (fake)"})
            if parts.path == "/server/info":
                return self._json(200, {"result": {"klippy_state": "ready", "klippy_connected": True,
                                                   "moonraker_version": "fake", "components": ["file_manager"]}})
            if parts.path == "/server/files/roots":
                return self._json(200, {"result": [{"name": "gcodes", "path": state.root, "permissions": "rw"}]})
            if parts.path == "/printer/objects/query":
                status = {}
                if "print_task_config" in query:
                    status["print_task_config"] = state.print_task_config()
                if "filament_detect" in query:
                    status["filament_detect"] = {"info": [{"VENDOR": x.get("vendor", "NONE"), "BED_TEMP": 60,
                                                           "FIRST_LAYER_TEMP": 215} for x in state.toolheads]}
                return self._json(200, {"result": {"eventtime": time.time(), "status": status}})
            return self._json(404, {"error": {"code": 404, "message": "Not Found"}})

        # ------------------------------------------------------------------ POST (uploads)
        def do_POST(self):
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length else b""
            if parts.path not in ("/api/files/local", "/server/files/upload"):
                state.log(kind="http", method="POST", path=parts.path, query=sorted(parse_qs(parts.query).keys()))
                return self._json(404, {"error": {"code": 404, "message": "Not Found"}})
            if not state.authorized(self.headers):
                state.log(kind="http", method="POST", path=parts.path, denied=True)
                return self._deny()

            ctype = self.headers.get("Content-Type", "")
            msg = BytesParser(policy=email_default).parsebytes(
                b"Content-Type: " + ctype.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
            fields = {}
            file_name = None
            file_bytes = None
            for part in msg.iter_parts() if msg.is_multipart() else []:
                name = part.get_param("name", header="content-disposition")
                payload = part.get_payload(decode=True) or b""
                fname = part.get_filename()
                if fname is not None:
                    file_name, file_bytes = fname, payload
                else:
                    fields[name] = payload.decode("utf-8", "replace")
            state.log(kind="http", method="POST", path=parts.path, fields=fields,
                      file={"name": file_name, "size": None if file_bytes is None else len(file_bytes),
                            "sha1": None if file_bytes is None else hashlib.sha1(file_bytes).hexdigest()})
            if file_name is None:
                return self._json(400, {"error": {"code": 400, "message": "No file name specifed in upload form"}})

            # like FileManager._parse_upload_args
            root = (fields.get("root") or "gcodes").lower()
            if root != "gcodes":
                return self._json(400, {"error": {"code": 400, "message": "Root %s not available" % root}})
            dir_path = (fields.get("path") or "").lstrip("/")
            rel = file_name.strip().lstrip("/")
            if dir_path:
                rel = os.path.join(dir_path, rel)
            rel = rel.replace("\\", "/")
            dest = os.path.abspath(os.path.join(state.root, rel))
            if not dest.startswith(state.root):
                return self._json(400, {"error": {"code": 400, "message": "Cannot write to path: " + dest}})
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(file_bytes or b"")
            print_requested = fields.get("print") == "true"
            result = {"item": {"path": rel, "root": root, "modified": time.time(), "size": len(file_bytes or b""),
                               "permissions": "rw"},
                      "print_queued": False, "print_started": False, "action": "create_file"}
            if print_requested:
                # a stock Moonraker would start (or queue) the print by itself here, without any mapping
                state.log(kind="plain_print_requested", path=rel)
                result["print_started"] = True
            self.send_response(201)
            body = json.dumps(result).encode("utf-8")
            self.send_header("Content-Type", "application/json; charset=UTF-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        # ------------------------------------------------------------------ WebSocket (RFC 6455)
        def _websocket(self):
            key = self.headers.get("Sec-WebSocket-Key")
            if not key:
                return self._json(400, {"error": {"code": 400, "message": "Missing Sec-WebSocket-Key"}})
            accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            self.wfile.flush()
            self.close_connection = True
            sock = self.connection
            sock.settimeout(120)
            state.log(kind="ws", event="open", api_key=self.headers.get("X-Api-Key"))

            def send_frame(opcode, payload):
                head = bytes([0x80 | opcode])
                n = len(payload)
                if n < 126:
                    head += bytes([n])
                elif n < 65536:
                    head += bytes([126]) + struct.pack(">H", n)
                else:
                    head += bytes([127]) + struct.pack(">Q", n)
                sock.sendall(head + payload)

            def read_exact(n):
                data = b""
                while len(data) < n:
                    chunk = sock.recv(n - len(data))
                    if not chunk:
                        raise ConnectionError("closed")
                    data += chunk
                return data

            def read_frame():
                b1, b2 = read_exact(2)
                fin, opcode = b1 & 0x80, b1 & 0x0F
                masked, n = b2 & 0x80, b2 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", read_exact(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", read_exact(8))[0]
                mask = read_exact(4) if masked else b""
                payload = read_exact(n)
                if masked:
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                return bool(fin), opcode, payload

            try:
                buffer = b""
                while True:
                    fin, opcode, payload = read_frame()
                    if opcode == 0x8:  # close
                        send_frame(0x8, payload[:2])
                        break
                    if opcode == 0x9:  # ping
                        send_frame(0xA, payload)
                        continue
                    if opcode == 0xA:
                        continue
                    buffer += payload
                    if not fin:
                        continue
                    text, buffer = buffer.decode("utf-8", "replace"), b""
                    self._rpc(text, send_frame)
            except (ConnectionError, socket.timeout, OSError):
                pass
            state.log(kind="ws", event="closed")

        def _rpc(self, text, send_frame):
            try:
                req = json.loads(text)
            except ValueError:
                state.log(kind="ws", event="bad_json", text=text)
                send_frame(0x1, json.dumps({"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"},
                                            "id": 0}).encode())
                return
            state.log(kind="ws", event="rpc", payload=req)
            rid = req.get("id")
            method = req.get("method")
            params = req.get("params") or {}

            # a notification in front of every answer, which a client has to ignore
            send_frame(0x1, json.dumps({"jsonrpc": "2.0", "method": "notify_proc_stat_update",
                                        "params": [{"moonraker_stats": {"time": time.time()}}]}).encode())

            if method == "server.connection.identify":
                reply = {"jsonrpc": "2.0", "result": {"connection_id": 1}, "id": rid}
            elif method == "server.files.start_local_print" and not state.args.no_local_print:
                reply = {"jsonrpc": "2.0", "result": state.start_local_print(params), "id": rid}
            else:
                reply = {"jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found"}, "id": rid}
            state.log(kind="ws", event="reply", payload=reply)
            send_frame(0x1, json.dumps(reply).encode())

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=0, help="TCP port on 127.0.0.1 (0 picks a free one)")
    ap.add_argument("--log", required=True, help="file that receives one JSON line per request")
    ap.add_argument("--root", default=os.path.join(tempfile.gettempdir(), "fake_u1_files"),
                    help="folder that stores uploaded files")
    ap.add_argument("--toolheads", help="JSON list of 4 objects {exist,type,sub_type,color,vendor}, or a file with it")
    ap.add_argument("--no-local-print", action="store_true", help="answer server.files.start_local_print with Method not found")
    ap.add_argument("--busy", action="store_true", help="answer start_local_print with 'Printer is busy'")
    ap.add_argument("--api-key", help="require this X-Api-Key header")
    args = ap.parse_args()

    state = State(args)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    server.daemon_threads = True
    print("LISTENING %d" % server.server_address[1], flush=True)
    state.log(kind="server", event="start", port=server.server_address[1], no_local_print=args.no_local_print)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
