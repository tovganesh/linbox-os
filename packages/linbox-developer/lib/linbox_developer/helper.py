"""The root side of Developer Setup: linbox-developer-helper, run through pkexec.

It does only four things, each for a step of a profile shipped in
/usr/share/linbox-developer/profiles (never one the caller supplies):

  apt-install PROFILE STEP    install the step's Debian packages
  apt-remove PROFILE STEP     remove the ones this step installed, if nothing else needs them
  repo-add PROFILE STEP       add the step's APT repository (key shipped in this package)
  repo-remove PROFILE STEP    remove it again

What it installed is recorded in /var/lib/linbox-developer/state.json, per user and
step ("1000:python-packages"), so a package one user's profile needs is never
removed by another user's uninstall, and a package that was there before is never
removed at all.

Exit codes: 0 done; 1 apt failed; 2 usage; 4 refused, nothing changed.
"""
import fcntl
import json
import os
import re
import sys

from .env import Env
from .profile import KEYS_DIR, PROFILES_DIR, ProfileError, find_step, load_one

STATE_DIR = "/var/lib/linbox-developer"
SOURCES = "/etc/apt/sources.list.d/linbox-developer-%s.sources"
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_REFUSED = 0, 1, 2, 4
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive"}
DPKG_OPTS = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
             "-o", "DPkg::Lock::Timeout=120"]
REMV = re.compile(r"^Remv (\S+)", re.M)


def caller_uid():
    """The user who asked: pkexec and sudo both say who it was."""
    for var in ("PKEXEC_UID", "SUDO_UID"):
        v = os.environ.get(var, "")
        if v.isdigit():
            return int(v)
    return os.getuid()


class Helper:
    def __init__(self, env=None, uid=None, out=print):
        self.env = env or Env()
        self.uid = caller_uid() if uid is None else uid
        self.out = out

    # --- state -------------------------------------------------------------------
    def state_path(self):
        return self.env.path(STATE_DIR) / "state.json"

    def load(self):
        try:
            data = json.loads(self.state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("packages", {})
        data.setdefault("repos", {})
        return data

    def save(self, data):
        p = self.state_path()
        tmp = p.with_name(p.name + ".new")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, p)

    def owner(self, step_id):
        return "%d:%s" % (self.uid, step_id)

    # --- apt ---------------------------------------------------------------------
    def installed(self, packages):
        rc, out = self.env.run(["dpkg-query", "-W", "-f", "${Package}\t${db:Status-Status}\n"] + packages)
        found = {}
        for line in out.splitlines():
            name, _, status = line.partition("\t")
            found[name] = status == "installed"
        return {p for p in packages if found.get(p)}

    def apt_install(self, step):
        data = self.load()
        pkgs = step["packages"]
        before = self.installed(pkgs)
        if step.get("debconf"):
            rc = self.env.run_live(["debconf-set-selections"], stdin=_text_stdin("\n".join(step["debconf"]) + "\n"))
            if rc != 0:
                self.out("E: debconf-set-selections failed")
                return EXIT_FAILED
        rc = self.env.run_live(["apt-get", "install", "-y", "-q", "--no-remove"] + DPKG_OPTS + pkgs, extra_env=APT_ENV)
        after = self.installed(pkgs)
        me = self.owner(step["id"])
        for p in pkgs:
            owners = data["packages"].get(p)
            if p in after and (p not in before or owners):
                # New now, or recorded earlier as installed by Developer Setup: one more owner.
                data["packages"][p] = sorted(set(owners or []) | {me})
        self.save(data)
        if rc != 0:
            self.out("E: apt-get install failed (status %s)" % rc)
            return EXIT_FAILED
        return EXIT_OK

    def apt_remove(self, step):
        data = self.load()
        me = self.owner(step["id"])
        candidates, kept = [], []
        for p in step["packages"]:
            owners = data["packages"].get(p)
            if not owners or me not in owners:
                continue
            if set(owners) - {me}:
                kept.append(p)
            else:
                candidates.append(p)
        if kept:
            self.out("Kept (another profile or user still uses them): %s" % " ".join(kept))
        installed = self.installed(candidates)
        to_remove = [p for p in candidates if p in installed]
        if to_remove:
            rc, sim = self.env.run(["apt-get", "-s", "remove"] + to_remove)
            if rc != 0:
                self.out("E: apt-get cannot plan removing %s" % " ".join(to_remove))
                return EXIT_FAILED
            extra = sorted(set(REMV.findall(sim)) - set(to_remove))
            if extra:
                self.out("Not removing %s: it would also remove %s. Nothing was changed."
                         % (" ".join(to_remove), " ".join(extra)))
                return EXIT_REFUSED
            rc = self.env.run_live(["apt-get", "remove", "-y", "-q"] + DPKG_OPTS + to_remove, extra_env=APT_ENV)
            if rc != 0:
                self.out("E: apt-get remove failed (status %s)" % rc)
                return EXIT_FAILED
        for p in step["packages"]:
            owners = set(data["packages"].get(p) or []) - {me}
            if owners:
                data["packages"][p] = sorted(owners)
            else:
                data["packages"].pop(p, None)
        self.save(data)
        return EXIT_OK

    # --- repositories --------------------------------------------------------------
    def sources_text(self, step):
        codename = self.debian_codename()
        lines = [
            "# Added by Linbox Developer Setup (linbox-developer uninstall removes it).",
            "Types: deb",
            "URIs: %s" % " ".join(step["uris"]),
            "Suites: %s" % " ".join(s.replace("{debian_codename}", codename) for s in step["suites"]),
            "Components: %s" % " ".join(step["components"]),
        ]
        if step.get("architectures"):
            lines.append("Architectures: %s" % " ".join(step["architectures"]))
        lines.append("Signed-By: %s/%s" % (KEYS_DIR, step["key"]))
        return "\n".join(lines) + "\n"

    def debian_codename(self):
        """Linbox's own ID is "linbox" (D7); vendor repositories know only Debian's codename (R8)."""
        for line in (self._read("/etc/os-release") or self._read("/usr/lib/os-release") or "").splitlines():
            if line.startswith("VERSION_CODENAME="):
                return line.split("=", 1)[1].strip().strip('"')
        return "trixie"

    def _read(self, p):
        try:
            return self.env.path(p).read_text(encoding="utf-8")
        except OSError:
            return None

    def configured_elsewhere(self, step):
        """True if another APT source already uses one of the step's URIs (e.g. the vendor's own
        file). Adding a second entry with a different Signed-By would break apt."""
        own = self.env.path(SOURCES % step["id"])
        files = [self.env.path("/etc/apt/sources.list")]
        d = self.env.path("/etc/apt/sources.list.d")
        if d.is_dir():
            files += sorted(d.iterdir())
        for f in files:
            if f == own or not f.is_file():
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                if any(re.search(r"(^|\s)%s/?(\s|$)" % re.escape(u.rstrip("/")), line) for u in step["uris"]):
                    return f
        return None

    def repo_add(self, step):
        data = self.load()
        me = self.owner(step["id"])
        path = self.env.path(SOURCES % step["id"])
        other = self.configured_elsewhere(step)
        if other and not path.exists():
            self.out("Using the repository already configured in %s." % other)
        else:
            path.write_text(self.sources_text(step), encoding="utf-8")
            data["repos"][step["id"]] = sorted(set(data["repos"].get(step["id"], [])) | {me})
            self.save(data)
        # Refresh only this source's index: other sources are left as they are.
        source = str(other) if other and not path.exists() else str(path)
        rc = self.env.run_live(["apt-get", "update", "-q", "-o", "Dir::Etc::sourcelist=" + source,
                                "-o", "Dir::Etc::sourceparts=-", "-o", "APT::Get::List-Cleanup=0",
                                "--error-on=any"])
        if rc != 0:
            self.out("E: could not read the repository index (status %s)" % rc)
            return EXIT_FAILED
        return EXIT_OK

    def repo_remove(self, step):
        data = self.load()
        me = self.owner(step["id"])
        recorded = set(data["repos"].get(step["id"], []))
        if me not in recorded:
            return EXIT_OK  # not added for this user (e.g. the vendor's own source was used)
        owners = recorded - {me}
        if owners:
            data["repos"][step["id"]] = sorted(owners)
            self.out("Kept the repository: another user still uses it.")
        else:
            data["repos"].pop(step["id"], None)
            self.env.path(SOURCES % step["id"]).unlink(missing_ok=True)
        self.save(data)
        return EXIT_OK

    # --- entry ---------------------------------------------------------------------
    def run(self, argv, profiles_dir=PROFILES_DIR):
        actions = {"apt-install": ("apt", self.apt_install), "apt-remove": ("apt", self.apt_remove),
                   "repo-add": ("apt-repo", self.repo_add), "repo-remove": ("apt-repo", self.repo_remove)}
        if len(argv) != 3 or argv[0] not in actions:
            self.out("usage: linbox-developer-helper {%s} PROFILE STEP" % ",".join(actions))
            return EXIT_USAGE
        kind, fn = actions[argv[0]]
        try:
            step = find_step(load_one(profiles_dir, argv[1]), argv[2])
        except ProfileError as e:
            self.out("E: %s" % e)
            return EXIT_USAGE
        if step["kind"] != kind:
            self.out("E: step %s is not an %s step" % (step["id"], kind))
            return EXIT_USAGE
        state_dir = self.env.path(STATE_DIR)
        state_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        with open(state_dir / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return fn(step)


def _text_stdin(text):
    """A readable file holding text, for a child's standard input."""
    r, w = os.pipe()
    os.write(w, text.encode())
    os.close(w)
    return os.fdopen(r, "rb")


def main(argv=None):
    if os.geteuid() != 0:
        print("linbox-developer-helper must run as root (through pkexec)", file=sys.stderr)
        return EXIT_REFUSED
    return Helper(out=lambda s: print(s, flush=True)).run(sys.argv[1:] if argv is None else argv)
