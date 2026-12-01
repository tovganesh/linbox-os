"""Access to the running system, behind one small class so tests can replace it.

Everything here is read-only: reading files, running query commands, and (for the
network checks) resolving a name and fetching one public file over HTTPS.
"""
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


class Env:
    def __init__(self, root="/"):
        self.root = Path(root)

    def path(self, p):
        """A path inside the system root ("/etc/x" -> root/etc/x)."""
        return self.root / str(p).lstrip("/")

    def read_text(self, p):
        """File contents, or None if it is missing or unreadable."""
        try:
            return self.path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def read_bytes(self, p):
        try:
            return self.path(p).read_bytes()
        except OSError:
            return None

    def exists(self, p):
        return self.path(p).exists()

    def glob(self, directory, pattern):
        d = self.path(directory)
        return sorted(d.glob(pattern)) if d.is_dir() else []

    def mtime(self, p):
        try:
            return self.path(p).stat().st_mtime
        except OSError:
            return None

    def now(self):
        return time.time()

    def kernel(self):
        return os.uname().release

    def statvfs(self, p):
        return os.statvfs(self.path(p))

    def run(self, argv, timeout=30):
        """Run a query command. Returns (returncode, stdout); rc is None if it cannot run."""
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                               env={**os.environ, "LC_ALL": "C.UTF-8", "SYSTEMD_COLORS": "0"})
        except (OSError, subprocess.TimeoutExpired):
            return None, ""
        return r.returncode, r.stdout

    def resolve(self, host, timeout=5):
        """Addresses for host, or raise OSError."""
        old = socket.getdefaulttimeout()
        socket.setdefaulttimeout(timeout)
        try:
            return sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
        finally:
            socket.setdefaulttimeout(old)

    def fetch_status(self, url, timeout=10):
        """HTTP status of a GET to url; raise OSError on a network or TLS error."""
        req = urllib.request.Request(url, headers={"User-Agent": "linbox-doctor"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read(1)
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code
        except urllib.error.URLError as e:
            raise OSError(str(e.reason)) from e
