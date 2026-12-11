"""PIN pairing, hashed device tokens, per-IP lockout, Host and CSRF checks."""
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from collections import defaultdict, deque

COOKIE = "void_remote"
MAX_FAILS = 5
MAX_FAILS_ALL = 20  # across every address, so changing IP does not buy more guesses
WINDOW_SECONDS = 300


def host_allowed(host_header):
    """Accept only IP literals and localhost (DNS-rebinding guard)."""
    if not host_header or len(host_header) > 100:
        return False
    host = host_header.strip()
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return False
        name = host[1:end]
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if name.lower() == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


class Pairing:
    def __init__(self, workspace, pin=None, clock=time.monotonic):
        self.path = os.path.join(workspace, "paired.json")
        self.pin = pin or "%06d" % secrets.randbelow(1000000)
        self._clock = clock
        self._fails = defaultdict(deque)
        self._lock = threading.Lock()
        self._hashes = self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return [t["hash"] for t in data.get("tokens", []) if isinstance(t.get("hash"), str)]
        except (OSError, ValueError, AttributeError, TypeError):
            return []

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"tokens": [{"hash": h} for h in self._hashes]}, handle)
        os.replace(tmp, self.path)

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def locked(self, ip):
        """Seconds to wait if this IP is locked out, else 0."""
        with self._lock:
            now = self._clock()
            fails = self._fails[ip]
            while fails and now - fails[0] > WINDOW_SECONDS:
                fails.popleft()
            if len(fails) >= MAX_FAILS:
                return int(WINDOW_SECONDS - (now - fails[0])) + 1
            recent = sorted(t for q in self._fails.values() for t in q if now - t <= WINDOW_SECONDS)
            if len(recent) >= MAX_FAILS_ALL:
                return int(WINDOW_SECONDS - (now - recent[-MAX_FAILS_ALL])) + 1
            return 0

    def try_pair(self, ip, pin):
        """Returns ('ok', token) | ('locked', seconds) | ('wrong', None)."""
        wait = self.locked(ip)
        if wait:
            return "locked", wait
        good = isinstance(pin, str) and hmac.compare_digest(pin.encode("utf-8"), self.pin.encode("utf-8"))
        if not good:
            with self._lock:
                self._fails[ip].append(self._clock())
            return "wrong", None
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._hashes.append(self._hash(token))
            self._hashes = self._hashes[-50:]
            self._save()
        return "ok", token

    def valid(self, token):
        if not token:
            return False
        digest = self._hash(token)
        with self._lock:
            ok = False
            for stored in self._hashes:
                if hmac.compare_digest(stored, digest):
                    ok = True
            return ok


def cookie_value(header, name=COOKIE):
    if not header:
        return None
    for piece in header.split(";"):
        key, _, value = piece.strip().partition("=")
        if key == name:
            return value
    return None
