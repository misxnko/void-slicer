"""Streaming multipart/form-data reader: file parts go straight to disk, never fully in RAM."""
import os
import re

from ziputil import UPLOAD_EXT, unique_path

CHUNK = 256 * 1024


class UploadError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def boundary_of(content_type):
    match = re.search(r'boundary=(?:"([^"]{1,200})"|([^;\s]{1,200}))', content_type or "", re.I)
    if not match:
        raise UploadError("The upload was not formatted correctly.")
    return (match.group(1) or match.group(2)).encode("ascii", "ignore")


def _parse_disposition(header_block):
    name = filename = None
    for line in header_block.split("\r\n"):
        if line.lower().startswith("content-disposition:"):
            m = re.search(r'\bname="((?:[^"\\]|\\.)*)"', line)
            f = re.search(r'filename="((?:[^"\\]|\\.)*)"', line)
            name = m.group(1) if m else None
            if f is not None:
                filename = f.group(1)
    return name, filename


def read_multipart(rfile, length, content_type, dest_dir, max_file_total, allowed_ext=UPLOAD_EXT, max_field=1 << 20):
    """Returns (fields, files) with files = [(original_name, saved_path, saved_name, size)].

    Raises UploadError with an HTTP status. `length` is the declared Content-Length.
    """
    boundary = boundary_of(content_type)
    delim = b"\r\n--" + boundary
    first = b"--" + boundary
    buf = bytearray()
    remaining = length
    fields, files = {}, []
    file_total = 0

    def fill():
        nonlocal remaining
        if remaining <= 0:
            return False
        data = rfile.read(min(CHUNK, remaining))
        if not data:
            remaining = 0
            return False
        remaining -= len(data)
        buf.extend(data)
        return True

    # preamble: find the first boundary line
    while first not in buf:
        if len(buf) > 8192 or not fill():
            if first in buf:
                break
            raise UploadError("The upload was not formatted correctly.")
    del buf[:buf.index(first) + len(first)]
    buf.extend(b"")
    while True:
        # after a boundary: "--" ends, CRLF continues
        while len(buf) < 2:
            if not fill():
                raise UploadError("The upload ended early.")
        if buf[:2] == b"--":
            break
        if buf[:2] != b"\r\n":
            raise UploadError("The upload was not formatted correctly.")
        del buf[:2]
        while b"\r\n\r\n" not in buf:
            if len(buf) > 16384 or not fill():
                if b"\r\n\r\n" in buf:
                    break
                raise UploadError("The upload was not formatted correctly.")
        end = buf.index(b"\r\n\r\n")
        head = bytes(buf[:end]).decode("utf-8", "replace")
        del buf[:end + 4]
        name, filename = _parse_disposition(head)
        if name is None:
            raise UploadError("The upload was not formatted correctly.")
        out = None
        path = saved = None
        size = 0
        if filename is not None:
            if filename == "":
                filename = None  # empty file input; ignore its content
        is_file = filename is not None
        if is_file:
            ext = os.path.splitext(filename)[1].lower()
            if ext not in allowed_ext:
                raise UploadError("%s is not a supported file type." % (os.path.basename(filename)[:60] or "That file"))
            path, saved = unique_path(dest_dir, filename)
            out = open(path, "wb")
        else:
            field_buf = bytearray()
        try:
            while True:
                idx = buf.find(delim)
                if idx >= 0:
                    chunk = bytes(buf[:idx])
                    del buf[:idx + len(delim)]
                    done = True
                else:
                    keep = len(delim) - 1
                    if len(buf) > keep:
                        chunk = bytes(buf[:len(buf) - keep])
                        del buf[:len(buf) - keep]
                    else:
                        chunk = b""
                    done = False
                if chunk:
                    if is_file:
                        size += len(chunk)
                        file_total += len(chunk)
                        if file_total > max_file_total:
                            raise UploadError("The files are larger than the 512 MB limit.", 413)
                        out.write(chunk)
                    elif filename is None and name is not None and out is None:
                        field_buf.extend(chunk)
                        if len(field_buf) > max_field:
                            raise UploadError("A form field was too large.", 413)
                if done:
                    break
                if not fill():
                    raise UploadError("The upload ended early.")
        except BaseException:
            if out is not None:
                out.close()
                out = None
                try:
                    os.remove(path)
                except OSError:
                    pass
            raise
        if out is not None:
            out.close()
            files.append((filename, path, saved, size))
        else:
            fields[name] = bytes(field_buf).decode("utf-8", "replace")
    # drain any epilogue so the connection stays usable
    while remaining > 0:
        data = rfile.read(min(CHUNK, remaining))
        if not data:
            break
        remaining -= len(data)
    return fields, files
