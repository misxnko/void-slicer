"""Job storage and the single slicing worker."""
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
import zipfile
import xml.etree.ElementTree as ET

import presets as presets_mod
import winjob
from ziputil import safe_name

ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
STATES = ("queued", "slicing", "done", "failed")
TIMEOUT_SECONDS = 30 * 60
MAX_COPIES = 50
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class JobError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def new_id():
    return secrets.token_urlsafe(18)


class JobStore:
    def __init__(self, workspace):
        self.root = os.path.join(workspace, "jobs")
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.RLock()

    def valid(self, job_id):
        return isinstance(job_id, str) and bool(ID_RE.match(job_id))

    def dir(self, job_id):
        if not self.valid(job_id):
            raise JobError("That job was not found.", 404)
        return os.path.join(self.root, job_id)

    def exists(self, job_id):
        return self.valid(job_id) and os.path.isfile(os.path.join(self.root, job_id, "job.json"))

    def read(self, job_id):
        path = os.path.join(self.dir(job_id), "job.json")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            raise JobError("That job was not found.", 404)
        if not isinstance(data, dict) or data.get("state") not in STATES:
            raise JobError("That job was not found.", 404)
        return data

    def write(self, job_id, data):
        data = dict(data)
        data["updated"] = time.time()
        directory = self.dir(job_id)
        os.makedirs(directory, exist_ok=True)
        tmp = os.path.join(directory, "job.json.tmp")
        with self._lock:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=1)
            os.replace(tmp, os.path.join(directory, "job.json"))

    def update(self, job_id, **changes):
        with self._lock:
            data = self.read(job_id)
            data.update(changes)
            self.write(job_id, data)
            return data

    def list(self):
        rows = []
        try:
            names = os.listdir(self.root)
        except OSError:
            names = []
        for name in names:
            if self.valid(name):
                try:
                    rows.append(self.read(name))
                except JobError:
                    pass
        rows.sort(key=lambda r: r.get("created", 0), reverse=True)
        return rows

    def remove(self, job_id):
        directory = self.dir(job_id)
        for attempt in range(5):
            try:
                shutil.rmtree(directory)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.4)
        shutil.rmtree(directory, ignore_errors=True)


# ---- result reading ------------------------------------------------------------------------
def _num(text, default=0.0):
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def read_result_3mf(path):
    """Plates from a sliced 3MF: [{n, time_s, weight_g, length_m, gcode, thumbnail, filaments}]."""
    plates = {}
    with zipfile.ZipFile(path) as archive:
        names = {i.filename: i for i in archive.infolist()}
        for name in names:
            m = re.fullmatch(r"Metadata/plate_(\d+)\.gcode", name)
            if m:
                plates.setdefault(int(m.group(1)), {})["gcode"] = True
            m = re.fullmatch(r"Metadata/plate_(\d+)\.png", name)
            if m:
                plates.setdefault(int(m.group(1)), {})["thumbnail"] = True
        info = names.get("Metadata/slice_info.config")
        if info is not None and info.file_size < 4 * 1024 * 1024:
            try:
                root = ET.fromstring(archive.read(info))
                for plate in root.findall("plate"):
                    meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
                    try:
                        index = int(meta.get("index", ""))
                    except ValueError:
                        continue
                    entry = plates.setdefault(index, {})
                    entry["time_s"] = int(_num(meta.get("prediction")))
                    entry["weight_g"] = round(_num(meta.get("weight")), 1)
                    fils = []
                    length = 0.0
                    for f in plate.findall("filament"):
                        used_m = _num(f.get("used_m"))
                        length += used_m
                        fils.append({"type": f.get("type", ""), "colour": f.get("color", ""),
                                     "grams": round(_num(f.get("used_g")), 1), "metres": round(used_m, 2)})
                    entry["length_m"] = round(length, 2)
                    entry["filaments"] = fils
            except ET.ParseError:
                pass
    out = []
    for n in sorted(plates):
        p = plates[n]
        if not p.get("gcode"):
            continue
        out.append({"n": n, "time_s": p.get("time_s"), "weight_g": p.get("weight_g"), "length_m": p.get("length_m"),
                    "filaments": p.get("filaments", []), "gcode": True, "thumbnail": bool(p.get("thumbnail"))})
    return out


def extract_thumbnails(sliced_path, plates, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(sliced_path) as archive:
        for plate in plates:
            if not plate["thumbnail"]:
                continue
            try:
                info = archive.getinfo("Metadata/plate_%d.png" % plate["n"])
                if info.file_size > 8 * 1024 * 1024:
                    plate["thumbnail"] = False
                    continue
                with open(os.path.join(dest_dir, "plate_%d.png" % plate["n"]), "wb") as handle:
                    handle.write(archive.read(info))
            except (KeyError, OSError):
                plate["thumbnail"] = False


def explain_failure(returncode, result, log_text):
    """Plain-language reason from the CLI's result.json and log. Never a stack trace."""
    message = ""
    if isinstance(result, dict):
        message = str(result.get("error_string") or result.get("error_message") or "")
    text = (message + "\n" + (log_text or "")).lower()
    rules = [
        ("fully inside the print volume", "The model does not fit on this printer's bed. Try another printer or a smaller model."),
        ("not supported by current cli version", "This project was saved by a newer slicer than the one on the PC. Update Void Slicer or re-save the project."),
        ("outside the build volume", "The model does not fit on this printer's bed."),
        ("exceeds the build volume", "The model does not fit on this printer's bed."),
        ("out of the build", "The model does not fit on this printer's bed."),
        ("too large", "The model is too big for this printer."),
        ("empty layer", "The model has nothing to print at some layers. Check the model."),
        ("nothing to print", "The slicer found nothing to print."),
        ("no objects", "The slicer found no models in the files."),
        ("can not find setting file", "The printer settings could not be loaded."),
        ("unsupported", "The slicer could not read one of the files."),
        ("failed to load", "The slicer could not read one of the files."),
        ("is not valid", "One of the settings is not valid."),
    ]
    for needle, human in rules:
        if needle in text:
            return human
    if message and len(message) < 160 and "\n" not in message and not re.search(r"(0x[0-9a-f]+|exception|traceback|\.cpp)", message, re.I):
        return message.rstrip(".") + "."
    return "The slicer stopped without a result (code %s)." % returncode


class JobManager:
    def __init__(self, workspace, app_dir, index):
        self.store = JobStore(workspace)
        self.app_dir = os.path.realpath(app_dir)
        self.exe = os.path.join(self.app_dir, "orca-slicer.exe")
        self.index = index
        self._queue = queue.Queue()
        self._stop = threading.Event()
        self._cancelled = set()
        self._current = None  # (job_id, Popen)
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._worker, name="slicer-worker", daemon=True)
        self._recover()
        self._thread.start()

    # ---- lifecycle ---------------------------------------------------------------------
    def _recover(self):
        for job in reversed(self.store.list()):
            if job["state"] == "slicing":
                self.store.update(job["id"], state="failed", error="The server stopped while slicing. Try again.")
            elif job["state"] == "queued":
                self._queue.put(job["id"])

    def shutdown(self):
        self._stop.set()
        with self._lock:
            current = self._current
        if current:
            self._kill(current[1])
        self._queue.put(None)
        self._thread.join(timeout=10)

    @staticmethod
    def _kill(proc):
        try:
            if proc.poll() is None:
                proc.kill()
        except OSError:
            pass
        if proc.poll() is None and os.name == "nt":
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                               creationflags=CREATE_NO_WINDOW, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass

    # ---- creating ----------------------------------------------------------------------
    def normalize_settings(self, raw, filenames):
        """Validate client settings. Returns the stored settings dict or raises JobError."""
        raw = raw if isinstance(raw, dict) else {}
        lone_project = len(filenames) == 1 and filenames[0].lower().endswith(".3mf")
        if any(n.lower().endswith(".3mf") for n in filenames) and not lone_project:
            raise JobError("Send a 3MF project on its own, without other files.")
        printer_id = raw.get("printer")
        if not printer_id:
            if lone_project:
                return {"mode": "project"}
            raise JobError("Choose a printer first.")
        printer = self.index.printer(printer_id) if isinstance(printer_id, str) else None
        if printer is None:
            raise JobError("That printer is not available.")
        try:
            options = self.index.options(printer["id"])
        except KeyError:
            raise JobError("That printer is not available.")
        process = raw.get("process") or next((p["id"] for p in options["processes"] if p["default"]), None)
        filament = raw.get("filament") or next((f["id"] for f in options["filaments"] if f["default"]), None)
        if not process or not filament:
            raise JobError("There are no matching quality or filament presets for this printer.")
        try:
            self.index.resolve_choice(printer["id"], process, filament)
        except presets_mod.PresetError as err:
            raise JobError(str(err))
        colour = raw.get("colour") or ""
        if colour and not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(colour)):
            raise JobError("The colour must look like #80e7bb.")
        overrides = raw.get("overrides") if isinstance(raw.get("overrides"), dict) else {}
        allowed = {"enable_support", "sparse_infill_density", "wall_loops", "brim_type", "layer_height"}
        overrides = {k: v for k, v in overrides.items() if k in allowed}
        try:
            presets_mod.apply_overrides({}, overrides)
        except presets_mod.PresetError as err:
            raise JobError(str(err))
        try:
            copies = int(raw.get("copies", 1))
        except (TypeError, ValueError):
            raise JobError("Copies must be a whole number.")
        if not 1 <= copies <= MAX_COPIES:
            raise JobError("Copies must be between 1 and %d." % MAX_COPIES)
        if lone_project and copies > 1:
            raise JobError("Copies cannot be used with a 3MF project.")
        return {"mode": "settings", "printer": printer["id"], "process": process, "filament": filament,
                "colour": colour, "overrides": overrides, "arrange": bool(raw.get("arrange", True)),
                "orient": bool(raw.get("orient", False)), "copies": copies}

    def create(self, job_id, settings, display_name=None):
        """Job dir already has input/ filled. Writes job.json and queues it."""
        input_dir = os.path.join(self.store.dir(job_id), "input")
        files = sorted(os.listdir(input_dir))
        if not files:
            raise JobError("No models were found to slice.")
        info = {"id": job_id, "state": "queued", "created": time.time(), "files": files, "settings": settings,
                "name": display_name or (files[0] if len(files) == 1 else "%s and %d more" % (files[0], len(files) - 1)),
                "error": "", "plates": []}
        if settings.get("mode") == "settings":
            printer = self.index.printer(settings["printer"])
            options = self.index.options(settings["printer"])
            info["printer"] = printer["name"]
            info["process_name"] = next(p["name"] for p in options["processes"] if p["id"] == settings["process"])
            info["filament_name"] = next(f["name"] for f in options["filaments"] if f["id"] == settings["filament"])
        else:
            info["printer"] = "Settings in the file"
        self.store.write(job_id, info)
        self._queue.put(job_id)
        return info

    def reslice(self, old_id, raw):
        old = self.store.read(old_id)
        inputs = os.path.join(self.store.dir(old_id), "input")
        files = sorted(os.listdir(inputs)) if os.path.isdir(inputs) else []
        if not files:
            raise JobError("The original files are no longer available.", 410)
        merged = dict(old.get("settings") or {})
        merged.pop("mode", None)
        merged.update({k: v for k, v in (raw or {}).items() if v not in (None, "")})
        if "printer" in (raw or {}) and ("process" not in raw or "filament" not in raw):
            merged.pop("process", None)
            merged.pop("filament", None)  # re-pick defaults for the new printer
            if "colour" not in raw:
                merged.pop("colour", None)
        settings = self.normalize_settings(merged, files)
        new_id_ = new_id()
        os.makedirs(self.store.dir(new_id_))
        try:
            shutil.copytree(inputs, os.path.join(self.store.dir(new_id_), "input"))
            return self.create(new_id_, settings, old.get("name"))
        except BaseException:
            self.store.remove(new_id_)
            raise

    def delete(self, job_id):
        self.store.read(job_id)
        with self._lock:
            self._cancelled.add(job_id)
            current = self._current
        if current and current[0] == job_id:
            self._kill(current[1])
            for _ in range(50):
                with self._lock:
                    if not self._current or self._current[0] != job_id:
                        break
                time.sleep(0.1)
        self.store.remove(job_id)

    # ---- worker ------------------------------------------------------------------------
    def _worker(self):
        while not self._stop.is_set():
            job_id = self._queue.get()
            if job_id is None:
                return
            with self._lock:
                skip = job_id in self._cancelled
            if skip or not self.store.exists(job_id):
                continue
            try:
                self._run(job_id)
            except Exception as err:  # never let the worker die
                try:
                    if self.store.exists(job_id):
                        self.store.update(job_id, state="failed", error="Could not slice: something went wrong inside the server.")
                except Exception:
                    pass
                print("Job %s crashed: %r" % (job_id[:6], err), flush=True)

    def _build_command(self, job, job_dir):
        settings = job["settings"]
        input_dir = os.path.join(job_dir, "input")
        out_dir = os.path.join(job_dir, "out")
        os.makedirs(out_dir, exist_ok=True)
        os.makedirs(os.path.join(job_dir, "profile"), exist_ok=True)
        inputs = [os.path.join(input_dir, n) for n in sorted(os.listdir(input_dir))]
        cmd = [self.exe, "--datadir", os.path.join(job_dir, "profile")]
        if settings.get("mode") == "settings":
            machine, process, filament = self.index.resolve_choice(settings["printer"], settings["process"], settings["filament"])
            process = presets_mod.apply_overrides(process, settings.get("overrides"))
            sdir = os.path.join(job_dir, "settings")
            os.makedirs(sdir, exist_ok=True)
            mpath = presets_mod.write_preset(machine, "machine", sdir, "machine.json")
            ppath = presets_mod.write_preset(process, "process", sdir, "process.json")
            fpath = presets_mod.write_preset(filament, "filament", sdir, "filament.json", settings.get("colour") or None)
            for p in (mpath, ppath, fpath):
                if ";" in p:
                    raise JobError("The workspace folder name cannot contain a semicolon.")
            cmd += ["--load-settings", "%s;%s" % (mpath, ppath), "--load-filaments", fpath]
            lone_project = len(inputs) == 1 and inputs[0].lower().endswith(".3mf")
            if settings.get("arrange", True):
                cmd += ["--arrange", "1"]
            if settings.get("orient"):
                cmd += ["--orient", "1"]
            if settings.get("copies", 1) > 1 and not lone_project:
                cmd += ["--clone-objects", ",".join([str(settings["copies"])] * len(inputs))]
        cmd += ["--slice", "0", "--debug", "1", "--outputdir", out_dir, "--export-3mf", "sliced.gcode.3mf"]
        cmd += inputs
        return cmd, out_dir

    def _run(self, job_id):
        job = self.store.update(job_id, state="slicing", started=time.time(), error="")
        job_dir = self.store.dir(job_id)
        try:
            cmd, out_dir = self._build_command(job, job_dir)
        except (JobError, presets_mod.PresetError) as err:
            self.store.update(job_id, state="failed", error="Could not slice: %s" % err)
            return
        log_path = os.path.join(job_dir, "cli.log")
        with open(log_path, "wb") as log:
            try:
                proc = subprocess.Popen(cmd, cwd=job_dir, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                        creationflags=CREATE_NO_WINDOW)
            except OSError:
                self.store.update(job_id, state="failed", error="Could not slice: the slicer could not be started.")
                return
            winjob.attach(proc)
            with self._lock:
                self._current = (job_id, proc)
            deadline = time.monotonic() + TIMEOUT_SECONDS
            timed_out = False
            while True:
                try:
                    proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    pass
                with self._lock:
                    gone = job_id in self._cancelled
                if gone or self._stop.is_set():
                    self._kill(proc)
                    proc.wait()
                    break
                if time.monotonic() > deadline:
                    timed_out = True
                    self._kill(proc)
                    proc.wait()
                    break
        with self._lock:
            self._current = None
            cancelled = job_id in self._cancelled
        if cancelled or self._stop.is_set():
            if self._stop.is_set() and not cancelled and self.store.exists(job_id):
                self.store.update(job_id, state="failed", error="The server was stopped while slicing.")
            return
        if timed_out:
            self.store.update(job_id, state="failed", error="Could not slice: it took longer than 30 minutes.")
            return
        sliced = os.path.join(out_dir, "sliced.gcode.3mf")
        result = None
        try:
            with open(os.path.join(out_dir, "result.json"), "r", encoding="utf-8") as handle:
                result = json.load(handle)
        except (OSError, ValueError):
            pass
        plates = []
        if proc.returncode == 0 and os.path.isfile(sliced):
            try:
                plates = read_result_3mf(sliced)
                extract_thumbnails(sliced, plates, os.path.join(job_dir, "plates"))
            except (zipfile.BadZipFile, OSError):
                plates = []
        if plates:
            self.store.update(job_id, state="done", plates=plates, error="", finished=time.time(),
                              download_bytes=os.path.getsize(sliced))
            return
        try:
            with open(log_path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 20000))
                tail = handle.read().decode("utf-8", "replace")
        except OSError:
            tail = ""
        reason = explain_failure(proc.returncode, result, tail)
        self.store.update(job_id, state="failed", error="Could not slice: %s" % reason, finished=time.time())

    # ---- file access for the HTTP layer ---------------------------------------------------
    def sliced_path(self, job_id):
        job = self.store.read(job_id)
        if job["state"] != "done":
            raise JobError("This job is not finished.", 409)
        path = os.path.join(self.store.dir(job_id), "out", "sliced.gcode.3mf")
        if not os.path.isfile(path):
            raise JobError("The sliced file is no longer available.", 410)
        return path, job

    def public(self, job):
        """Client-facing copy of a job (no paths, no internals)."""
        keys = ("id", "state", "created", "updated", "name", "printer", "process_name", "filament_name", "files",
                "error", "plates", "download_bytes", "started", "finished")
        out = {k: job.get(k) for k in keys if k in job}
        s = job.get("settings") or {}
        out["settings"] = {k: s[k] for k in ("mode", "copies", "orient", "arrange", "colour", "overrides") if k in s}
        return out
