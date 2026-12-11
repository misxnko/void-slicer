"""Safe zip unpacking and file-name rules (mirrors src/slic3r/GUI/ZipDrop.hpp)."""
import os
import re
import zipfile

MODEL_EXT = {"stl", "stp", "step", "obj", "oltp", "drc", "glb", "fbx", "amf"}
UPLOAD_EXT = {".stl", ".step", ".stp", ".obj", ".3mf", ".zip"}
MAX_FILE_BYTES = 1 << 30
MAX_TOTAL_BYTES = 4 << 30
MAX_FILES = 500
_CHUNK = 1 << 20
_DEVICE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.I)


class ZipProblem(Exception):
    pass


def classify(entry_name):
    """'model', 'project' or 'skip' for a zip entry name (same rules as zip_drop_classify)."""
    name = entry_name.replace("\\", "/")
    if not name or name.endswith("/"):
        return "skip"
    parts = name.split("/")
    for part in parts:
        if part in ("__MACOSX", ".."):
            return "skip"
    file_name = parts[-1]
    if not file_name or file_name.startswith("."):
        return "skip"
    if "." not in file_name:
        return "skip"
    ext = file_name.rsplit(".", 1)[1].lower()
    if ext in MODEL_EXT:
        if ext == "amf" and file_name.lower().endswith(".zip.amf"):
            return "skip"
        return "model"
    if ext == "3mf":
        return "project"
    return "skip"


def safe_name(name):
    """A file name that is safe on Windows: no separators or reserved characters or device names."""
    name = os.path.basename(name.replace("\\", "/"))
    name = "".join("_" if (ord(c) < 32 or ord(c) == 127 or c in '<>:"/\\|?*') else c for c in name)
    name = name.strip().rstrip(". ")
    if not name or name.startswith("."):
        name = "model" + name
    if _DEVICE.match(name):
        name = "_" + name
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:100] + dot + ext[:10]) if dot else name[:120]
    return name


def unique_path(directory, name):
    """Create-and-reserve a new file path; never overwrites. Returns (path, final_name)."""
    name = safe_name(name)
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    else:
        ext = "." + ext
    n = 1
    candidate = name
    while True:
        path = os.path.join(directory, candidate)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
            os.close(fd)
            return path, candidate
        except FileExistsError:
            n += 1
            candidate = "%s (%d)%s" % (stem, n, ext)


def plan(entries):
    """entries: [(name, size)]. Returns dict with models, projects (indexes) and counts."""
    out = {"models": [], "projects": [], "skipped": 0, "too_large": 0}
    total = 0
    accepted = 0
    for i, (name, size) in enumerate(entries):
        kind = classify(name)
        if kind == "skip" or size == 0:
            out["skipped"] += 1
            continue
        if size > MAX_FILE_BYTES or total + size > MAX_TOTAL_BYTES or accepted >= MAX_FILES:
            out["too_large"] += 1
            continue
        total += size
        accepted += 1
        out["models" if kind == "model" else "projects"].append(i)
    return out


def extract(zip_path, dest_dir, limits=None):
    """Unpack printable files from zip_path into dest_dir (flat, safe names). Returns [(name, size)].

    Declared sizes are checked up front and the real bytes written are counted and capped, so a
    forged header cannot cause more than the limit to be written.
    """
    max_file = (limits or {}).get("file", MAX_FILE_BYTES)
    max_total = (limits or {}).get("total", MAX_TOTAL_BYTES)
    max_files = (limits or {}).get("files", MAX_FILES)
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise ZipProblem("That zip file could not be opened.")
    written = []
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > 20000:
            raise ZipProblem("That zip file has too many entries.")
        chosen = plan([(i.filename, i.file_size) for i in infos])
        if chosen["too_large"]:
            raise ZipProblem("That zip file is too large or has too many files.")
        for index in chosen["models"] + chosen["projects"]:
            info = infos[index]
            if info.flag_bits & 0x1:
                raise ZipProblem("Encrypted zip files are not supported.")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue  # symlink entry
            if info.file_size > max_file:
                raise ZipProblem("A file in the zip is too large.")
            if len(written) >= max_files:
                raise ZipProblem("That zip file has too many files.")
            path, final = unique_path(dest_dir, os.path.basename(info.filename.replace("\\", "/")))
            size = 0
            try:
                with archive.open(info) as src, open(path, "wb") as dst:
                    while True:
                        chunk = src.read(_CHUNK)
                        if not chunk:
                            break
                        size += len(chunk)
                        total += len(chunk)
                        if size > max_file or total > max_total:
                            raise ZipProblem("That zip file expands to more than the allowed size.")
                        dst.write(chunk)
            except (zipfile.BadZipFile, RuntimeError, OSError, NotImplementedError):
                _silent_remove(path)
                raise ZipProblem("That zip file is damaged.")
            except ZipProblem:
                _silent_remove(path)
                raise
            written.append((final, size))
    if not written:
        raise ZipProblem("No printable models were found in that zip file.")
    return written


def _silent_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
