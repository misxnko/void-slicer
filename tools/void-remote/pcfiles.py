"""Read-only browsing of a few chosen PC folders, with strict path checks."""
import os
import re
import stat
import time

from ziputil import UPLOAD_EXT

MAX_ENTRIES = 2000
_DEVICE = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|clock\$|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.I)
_BAD_CHARS = re.compile(r'[<>"|?*\x00-\x1f]')
_HIDDEN_FLAGS = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 2) | getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 4)


class PathRefused(Exception):
    pass


def clean_parts(rel):
    """Validate a client-supplied relative path and return its parts. Raises PathRefused."""
    if rel is None:
        rel = ""
    if not isinstance(rel, str) or len(rel) > 1024:
        raise PathRefused("That folder is not available.")
    if ":" in rel:
        raise PathRefused("That folder is not available.")  # drive letters and alternate data streams
    rel = rel.replace("\\", "/")
    if rel.startswith("/") or rel.startswith("//"):
        raise PathRefused("That folder is not available.")
    parts = []
    for part in rel.split("/"):
        if part == "":
            continue
        if part in (".", ".."):
            raise PathRefused("That folder is not available.")
        if _BAD_CHARS.search(part) or part != part.rstrip(" .") or _DEVICE.match(part):
            raise PathRefused("That folder is not available.")
        parts.append(part)
    return parts


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def inside(root_real, candidate_real):
    root_n, cand_n = _norm(root_real), _norm(candidate_real)
    if cand_n == root_n:
        return True
    return cand_n.startswith(root_n.rstrip("\\/") + os.sep)


def _is_hidden(entry_path, name, st):
    if name.startswith("."):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _HIDDEN_FLAGS)


class Browser:
    def __init__(self, roots, inbox=None):
        """roots: [(display_name, path)]. inbox: path that is one of the roots (deletable)."""
        self.roots = []
        for name, path in roots:
            try:
                real = os.path.realpath(path)
            except OSError:
                continue
            if os.path.isdir(real):
                self.roots.append({"name": name, "path": real})
        self.inbox_real = os.path.realpath(inbox) if inbox else None

    def root_list(self):
        return [{"id": i, "name": r["name"], "inbox": self.inbox_real is not None and _norm(r["path"]) == _norm(self.inbox_real)}
                for i, r in enumerate(self.roots)]

    def _root(self, root_id):
        if isinstance(root_id, bool) or not isinstance(root_id, (int, str)):
            raise PathRefused("That folder is not available.")
        try:
            index = int(root_id)
        except ValueError:
            raise PathRefused("That folder is not available.")
        if not 0 <= index < len(self.roots):
            raise PathRefused("That folder is not available.")
        return self.roots[index]["path"]

    def resolve(self, root_id, rel):
        """Real path inside the root. Follows links and junctions, then re-checks containment."""
        root = self._root(root_id)
        parts = clean_parts(rel)
        candidate = os.path.join(root, *parts) if parts else root
        try:
            real = os.path.realpath(candidate, strict=True)
        except (OSError, ValueError):
            raise PathRefused("That folder is not available.")
        if not inside(root, real):
            raise PathRefused("That folder is not available.")
        return real

    def resolve_file(self, root_id, rel):
        real = self.resolve(root_id, rel)
        if not os.path.isfile(real):
            raise PathRefused("That file is not available.")
        if os.path.splitext(real)[1].lower() not in UPLOAD_EXT:
            raise PathRefused("That file type is not supported.")
        return real

    def listing(self, root_id, rel):
        folder = self.resolve(root_id, rel)
        if not os.path.isdir(folder):
            raise PathRefused("That folder is not available.")
        root = self._root(root_id)
        parts = clean_parts(rel)
        folders, files = [], []
        truncated = False
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    if len(folders) + len(files) >= MAX_ENTRIES:
                        truncated = True
                        break
                    try:
                        st = entry.stat()
                        if _is_hidden(entry.path, entry.name, st):
                            continue
                        is_dir = entry.is_dir()
                        if entry.is_symlink() or os.path.isjunction(entry.path):
                            if not inside(root, os.path.realpath(entry.path)):
                                continue
                        if is_dir:
                            folders.append({"name": entry.name, "kind": "dir", "size": 0, "modified": int(st.st_mtime)})
                        elif entry.is_file() and os.path.splitext(entry.name)[1].lower() in UPLOAD_EXT:
                            files.append({"name": entry.name, "kind": "file", "size": st.st_size, "modified": int(st.st_mtime)})
                    except OSError:
                        continue
        except OSError:
            raise PathRefused("That folder could not be read.")
        key = lambda e: e["name"].casefold()
        return {"path": "/".join(parts), "entries": sorted(folders, key=key) + sorted(files, key=key), "truncated": truncated}

    def inbox_file(self, name):
        """Path of a file directly inside the inbox, for deletion. Raises PathRefused."""
        if self.inbox_real is None:
            raise PathRefused("There is no inbox.")
        parts = clean_parts(name)
        if len(parts) != 1:
            raise PathRefused("That file is not available.")
        path = os.path.join(self.inbox_real, parts[0])
        try:
            real = os.path.realpath(path, strict=True)
        except OSError:
            raise PathRefused("That file is not available.")
        if _norm(os.path.dirname(real)) != _norm(self.inbox_real) or not os.path.isfile(real) or os.path.islink(path):
            raise PathRefused("That file is not available.")
        return real
