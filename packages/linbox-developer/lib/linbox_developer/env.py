"""Access to the running system, behind one small class so tests can replace it."""
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = "linbox-developer"


class Env:
    def __init__(self, root="/"):
        self.root = Path(root)

    def path(self, p):
        """A system path inside the root ("/etc/x" -> root/etc/x)."""
        return self.root / str(p).lstrip("/")

    def now(self):
        return time.time()

    def run(self, argv, timeout=60, extra_env=None):
        """Run a command quietly. Returns (returncode, stdout); rc is None if it cannot run."""
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                               env={**os.environ, "LC_ALL": "C.UTF-8", **(extra_env or {})})
        except (OSError, subprocess.TimeoutExpired):
            return None, ""
        return r.returncode, r.stdout

    def run_live(self, argv, extra_env=None, cwd=None, stdin=None, on_line=None):
        """Run a command with the terminal attached. Returns its exit status, or None.

        With on_line, its output (stdout and stderr) is passed on line by line instead,
        and its stdin is /dev/null: the GUI runs the command without a terminal."""
        env = {**os.environ, **(extra_env or {})}
        try:
            if on_line is None:
                return subprocess.run(argv, env=env, cwd=cwd, stdin=stdin).returncode
            with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, errors="replace") as p:
                for line in p.stdout:
                    on_line(line.rstrip("\r\n"))
                return p.wait()
        except OSError:
            return None

    def uid(self):
        return os.getuid()

    def is_root(self):
        return os.geteuid() == 0

    def interactive(self):
        return sys.stdin.isatty()

    def ask(self, prompt):
        try:
            return input(prompt)
        except EOFError:
            return ""

    def home(self):
        return Path.home()

    def state_home(self):
        xdg = os.environ.get("XDG_STATE_HOME", "")
        return Path(xdg) if os.path.isabs(xdg) else self.home() / ".local/state"

    def cache_home(self):
        xdg = os.environ.get("XDG_CACHE_HOME", "")
        return Path(xdg) if os.path.isabs(xdg) else self.home() / ".cache"

    def arch(self):
        rc, out = self.run(["dpkg", "--print-architecture"])
        return out.strip() if rc == 0 else ""

    def download(self, url, dest, progress):
        """Fetch url to dest. progress(done, total) is called as it goes. Raises OSError."""
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as f:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    progress(done, total)
        except urllib.error.HTTPError as e:
            raise OSError("HTTP %d from %s" % (e.code, url)) from e
        except urllib.error.URLError as e:
            raise OSError("%s: %s" % (url, e.reason)) from e
