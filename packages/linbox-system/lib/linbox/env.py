"""Access to the running system, behind one small class so tests can replace it.

Reading files, running query commands, and (for the network checks) resolving a
name and fetching one public file over HTTPS are read-only. Only `linbox update`,
`linbox migrate` and `linbox recovery fix` use the rest: running commands with the
terminal attached, asking the user, and writing files. `linbox hardware test` asks the
user too, and like `linbox support` it only creates its own new files.
"""
import os
import pwd
import socket
import subprocess
import sys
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

    def size(self, p):
        """Size in bytes; None if it is missing."""
        try:
            return self.path(p).stat().st_size
        except OSError:
            return None

    def write_file(self, p, content, mode=0o644):
        """Create or replace a file, all or nothing."""
        dest = self.path(p)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".linbox-new")
        try:
            with open(tmp, "wb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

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

    def run_live(self, argv, extra_env=None, timeout=None, cwd=None):
        """Run a command with the terminal attached (its output is shown as it runs).
        Returns its exit status, or None if it cannot run or times out."""
        try:
            return subprocess.run(argv, env={**os.environ, **(extra_env or {})}, timeout=timeout,
                                  cwd=cwd).returncode
        except (OSError, subprocess.TimeoutExpired):
            return None

    def user(self):
        """The person running the command (under sudo, the one who ran sudo):
        {"name", "uid", "gid", "home", "gecos"}, or None if unknown."""
        try:
            sudo = os.environ.get("SUDO_USER") if os.geteuid() == 0 else None
            pw = pwd.getpwnam(sudo) if sudo else pwd.getpwuid(os.getuid())
        except KeyError:
            return None
        return {"name": pw.pw_name, "uid": pw.pw_uid, "gid": pw.pw_gid, "home": pw.pw_dir,
                "gecos": pw.pw_gecos}

    def nodename(self):
        return os.uname().nodename

    def create_new(self, p, content, owner=None):
        """Create a file readable only by owner (a user() dict); raise FileExistsError if it exists."""
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, content)
            if owner and os.geteuid() == 0 and owner["uid"] != 0:
                os.fchown(fd, owner["uid"], owner["gid"])
        finally:
            os.close(fd)

    def is_root(self):
        return os.geteuid() == 0

    def interactive(self):
        return sys.stdin.isatty()

    def ask(self, prompt):
        """The user's answer, or "" at end of input."""
        try:
            return input(prompt)
        except EOFError:
            return ""

    def ask_line(self, prompt):
        """The user's answer, or None at end of input."""
        try:
            return input(prompt)
        except EOFError:
            return None

    def home(self):
        return Path.home()

    def state_home(self):
        """$XDG_STATE_HOME, by default ~/.local/state."""
        xdg = os.environ.get("XDG_STATE_HOME", "")
        return Path(xdg) if os.path.isabs(xdg) else self.home() / ".local/state"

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
