"""Developer profiles: TOML files, one per profile, checked strictly when they load.

A profile is a list of steps. Each step says what it installs, where from, and how
it is undone (see `undo_text`). The format is documented in linbox-developer(1).

Step kinds:
  apt       Debian packages, installed through the root helper (the only privileged kind)
  apt-repo  a vendor APT repository with a key shipped in this package, also root
  download  a fixed file with its SHA-256, unpacked as the user into their home
  file      a user config file, written only if it does not exist yet
"""
import re
import tomllib
from pathlib import Path

PROFILES_DIR = "/usr/share/linbox-developer/profiles"
KEYS_DIR = "/usr/share/linbox-developer/keys"

ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
FINGERPRINT = re.compile(r"^[0-9A-F]{40}$")
DEBCONF = re.compile(r"^[a-z0-9][a-z0-9+.-]+ [a-z0-9][a-z0-9+./_-]+ (boolean|string|select) \S+$")
# Paths a step may write in the user's home ("~/..."; no ".." anywhere, checked separately).
HOME_PATH = re.compile(r"^~/[A-Za-z0-9._/-]+$")
FORMATS = {".tar.gz": "tar", ".tgz": "tar", ".tar.xz": "tar", ".zip": "zip"}

COMMON = {"id", "kind", "summary", "optional", "license"}
KINDS = {
    "apt": ({"packages"}, {"debconf"}),
    "apt-repo": ({"uris", "suites", "components", "key", "fingerprints"}, {"architectures"}),
    "download": ({"url", "sha256", "size", "version"}, {"strip", "links", "env", "bashrc", "post", "desktop"}),
    "file": ({"path", "content"}, {"note_if_exists"}),
}
PROFILE_KEYS = ({"id", "name", "description", "step"}, {"requires", "arch", "notes"})
DESKTOP_KEYS = {"name", "comment", "exec", "icon", "categories"}


class ProfileError(Exception):
    pass


def _str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def _check_keys(what, table, required, optional):
    if not isinstance(table, dict):
        raise ProfileError("%s: not a table" % what)
    missing = sorted(required - table.keys())
    unknown = sorted(table.keys() - required - optional)
    if missing:
        raise ProfileError("%s: missing %s" % (what, ", ".join(missing)))
    if unknown:
        raise ProfileError("%s: unknown key %s" % (what, ", ".join(unknown)))


def archive_format(url):
    for ext, fmt in FORMATS.items():
        if url.endswith(ext):
            return fmt
    return "file"


def _check_step(pid, s):
    what = "%s: step %s" % (pid, s.get("id", "?"))
    kind = s.get("kind")
    if kind not in KINDS:
        raise ProfileError("%s: unknown kind %r" % (what, kind))
    req, opt = KINDS[kind]
    _check_keys(what, s, req | {"id", "kind", "summary"}, opt | (COMMON - {"id", "kind", "summary"}))
    if not ID.match(s["id"]):
        raise ProfileError("%s: bad id" % what)
    if not isinstance(s["summary"], str) or not s["summary"]:
        raise ProfileError("%s: empty summary" % what)
    opt_name = s.get("optional")
    if opt_name is not None and not (isinstance(opt_name, str) and ID.match(opt_name)):
        raise ProfileError("%s: optional must name an option, like \"vscode\"" % what)
    if "license" in s:
        _check_keys(what + " license", s["license"], {"name", "url"}, set())
        if not s["license"]["url"].startswith("https://"):
            raise ProfileError("%s: the license URL must be https" % what)
    if kind == "apt":
        if not _str_list(s["packages"]) or not all(PACKAGE.match(p) for p in s["packages"]):
            raise ProfileError("%s: bad package list" % what)
        if not all(DEBCONF.match(d) for d in s.get("debconf", [])) or not isinstance(s.get("debconf", []), list):
            raise ProfileError("%s: bad debconf line" % what)
    elif kind == "apt-repo":
        for k in ("uris", "suites", "components", "fingerprints"):
            if not _str_list(s[k]):
                raise ProfileError("%s: %s must be a list of strings" % (what, k))
        if not all(u.startswith("https://") for u in s["uris"]):
            raise ProfileError("%s: repository URIs must be https" % what)
        if not all(FINGERPRINT.match(f) for f in s["fingerprints"]):
            raise ProfileError("%s: fingerprints are 40 upper-case hex digits" % what)
        if not re.match(r"^[a-z0-9][a-z0-9._-]*\.(asc|gpg)$", s["key"]):
            raise ProfileError("%s: bad key file name" % what)
        if not _str_list(s.get("architectures", ["x"])):
            raise ProfileError("%s: bad architectures" % what)
    elif kind == "download":
        if not s["url"].startswith("https://"):
            raise ProfileError("%s: downloads must be https" % what)
        if not SHA256.match(s["sha256"]):
            raise ProfileError("%s: sha256 must be 64 lower-case hex digits" % what)
        if not isinstance(s["size"], int) or s["size"] <= 0:
            raise ProfileError("%s: size must be the download size in bytes" % what)
        if not isinstance(s.get("strip", 0), int) or s.get("strip", 0) < 0:
            raise ProfileError("%s: bad strip" % what)
        links = s.get("links", {})
        if not isinstance(links, dict) or not all(
                re.match(r"^[A-Za-z0-9._+-]+$", k) and isinstance(v, str) and _relative(v)
                for k, v in links.items()):
            raise ProfileError("%s: links map a command name to a path inside the download" % what)
        env = s.get("env", {})
        if not isinstance(env, dict) or not all(re.match(r"^[A-Z_][A-Z0-9_]*$", k) and isinstance(v, str)
                                                for k, v in env.items()):
            raise ProfileError("%s: bad env" % what)
        if not isinstance(s.get("bashrc", ""), str):
            raise ProfileError("%s: bashrc must be a string" % what)
        post = s.get("post", [])
        if not isinstance(post, list) or not all(_str_list(c) for c in post):
            raise ProfileError("%s: post is a list of commands (lists of strings)" % what)
        if "desktop" in s:
            _check_keys(what + " desktop", s["desktop"], DESKTOP_KEYS, set())
            if not all(isinstance(v, str) and "\n" not in v for v in s["desktop"].values()):
                raise ProfileError("%s: bad desktop entry" % what)
    elif kind == "file":
        if not HOME_PATH.match(s["path"]) or not _relative(s["path"][2:]):
            raise ProfileError("%s: path must be under ~/" % what)
        if not isinstance(s["content"], str) or not isinstance(s.get("note_if_exists", ""), str):
            raise ProfileError("%s: content must be a string" % what)


def _relative(p):
    return bool(p) and not p.startswith("/") and ".." not in p.split("/")


def check_profile(pid, data):
    """Validate one parsed profile; returns it. Raises ProfileError."""
    _check_keys(pid, data, *PROFILE_KEYS)
    if data["id"] != pid:
        raise ProfileError("%s: id %r does not match the file name" % (pid, data["id"]))
    for k in ("name", "description"):
        if not isinstance(data[k], str) or not data[k]:
            raise ProfileError("%s: empty %s" % (pid, k))
    if not _str_list(data.get("requires", [])) or not _str_list(data.get("arch", ["amd64"])):
        raise ProfileError("%s: requires and arch are lists of strings" % pid)
    if not _str_list(data.get("notes", [])) and data.get("notes", []) != []:
        raise ProfileError("%s: notes is a list of strings" % pid)
    steps = data["step"]
    if not isinstance(steps, list) or not steps:
        raise ProfileError("%s: no steps" % pid)
    seen = set()
    for s in steps:
        _check_step(pid, s)
        if s["id"] in seen:
            raise ProfileError("%s: step %s twice" % (pid, s["id"]))
        seen.add(s["id"])
    return data


def load_one(directory, pid):
    if not ID.match(pid):
        raise ProfileError("bad profile name %r" % pid)
    path = Path(directory) / ("%s.toml" % pid)
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ProfileError("no profile named %r" % pid) from None
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ProfileError("%s: %s" % (path, e)) from None
    return check_profile(pid, data)


def load_all(directory=PROFILES_DIR):
    """All profiles, by id, checked together: requirements exist and are not circular,
    and a step id used by several profiles (a shared step) is defined the same way in each."""
    profiles = {}
    for path in sorted(Path(directory).glob("*.toml")):
        profiles[path.stem] = load_one(directory, path.stem)
    steps = {}
    for pid, p in profiles.items():
        for r in p.get("requires", []):
            if r not in profiles:
                raise ProfileError("%s: requires unknown profile %r" % (pid, r))
        for s in p["step"]:
            if s["id"] in steps and steps[s["id"]][1] != s:
                raise ProfileError("step %s is defined differently in %s and %s" % (s["id"], steps[s["id"]][0], pid))
            steps.setdefault(s["id"], (pid, s))
    for pid in profiles:
        order(profiles, pid)  # raises on a cycle
    return profiles


def order(profiles, pid, _stack=()):
    """pid's required profiles first (depth first), then pid itself; each once."""
    if pid in _stack:
        raise ProfileError("profiles require each other: %s" % " -> ".join(_stack + (pid,)))
    out = []
    for r in profiles[pid].get("requires", []):
        for x in order(profiles, r, _stack + (pid,)):
            if x not in out:
                out.append(x)
    out.append(pid)
    return out


def find_step(profile, step_id):
    for s in profile["step"]:
        if s["id"] == step_id:
            return s
    raise ProfileError("%s has no step %r" % (profile["id"], step_id))


def options(profile):
    return sorted({s["optional"] for s in profile["step"] if s.get("optional")})


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else ("%.1f %s" % (n, unit))
        n /= 1000.0


def source_text(s):
    """Where a step's software comes from."""
    k = s["kind"]
    if k == "apt":
        return "apt: " + " ".join(s["packages"])
    if k == "apt-repo":
        return "APT repository %s (%s), key %s" % (" ".join(s["uris"]), " ".join(s["suites"]),
                                                  ", ".join(s["fingerprints"]))
    if k == "download":
        return "%s (%s, SHA-256 %s)" % (s["url"], human_size(s["size"]), s["sha256"])
    return "writes %s if it does not exist" % s["path"]


def undo_text(s):
    """How `uninstall` undoes a step."""
    k = s["kind"]
    if k == "apt":
        return ("removes the packages this step installed and the packages they brought in, unless another "
                "profile, user or installed package still needs them; packages you already had are kept")
    if k == "apt-repo":
        return "removes /etc/apt/sources.list.d/linbox-developer-%s.sources" % s["id"]
    if k == "download":
        parts = ["deletes ~/.local/share/linbox-developer/%s" % s["id"]]
        if s.get("links"):
            parts.append("its commands in ~/.local/bin")
        if s.get("bashrc"):
            parts.append("its block in ~/.bashrc")
        if s.get("desktop"):
            parts.append("its menu entry")
        return ", ".join(parts)
    return "deletes %s if it was written by this step and is unchanged" % s["path"]
