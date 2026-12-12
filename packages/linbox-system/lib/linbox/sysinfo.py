"""Facts about the installed system shared by `linbox version` and `linbox doctor`."""
import json

LINBOX_SOURCES = "/etc/apt/sources.list.d/linbox.sources"
LINBOX_HOST = "apt.linbox.in"
KEYRING = "/usr/share/keyrings/linbox-archive-keyring.asc"
# The same two files again, as their packages ship them, to repair the ones in use.
KEYRING_COPY = "/usr/share/linbox-keyring/linbox-archive-keyring.asc"
SOURCES_COPY = "/usr/share/linbox-repository/linbox.sources"
CHANNELS = {"trixie": "stable", "trixie-testing": "testing"}


def parse_os_release(text):
    out = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def os_release(env):
    text = env.read_text("/etc/os-release")
    if text is None:
        text = env.read_text("/usr/lib/os-release")
    return parse_os_release(text)


def parse_deb822(text):
    """deb822 stanzas as dicts (keys lower-cased; continuation lines joined)."""
    stanzas, cur, key = [], {}, None
    for line in (text or "").splitlines():
        if line.startswith("#"):
            continue
        if not line.strip():
            if cur:
                stanzas.append(cur)
            cur, key = {}, None
        elif line[0] in " \t" and key:
            cur[key] += "\n" + line.strip()
        elif ":" in line:
            key, v = line.split(":", 1)
            key = key.strip().lower()
            cur[key] = v.strip()
    if cur:
        stanzas.append(cur)
    return stanzas


def linbox_source(env):
    """The enabled stanza of linbox.sources that points at the Linbox repository, or None."""
    for st in parse_deb822(env.read_text(LINBOX_SOURCES)):
        if LINBOX_HOST in st.get("uris", "") and st.get("enabled", "yes").lower() != "no":
            return st
    return None


def channel(env):
    """(channel name, suite) from linbox.sources, e.g. ("testing", "trixie-testing")."""
    st = linbox_source(env)
    if not st:
        return None, None
    suite = (st.get("suites") or "").split()[0] if st.get("suites") else None
    return CHANNELS.get(suite, "unknown"), suite


def build_info(env):
    text = env.read_text("/usr/share/linbox/build-info.json")
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def linbox_packages(env):
    """Installed linbox-* packages as {name: version}."""
    rc, out = env.run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\t${db:Status-Abbrev}\n", "linbox-*"])
    pkgs = {}
    if rc is None:
        return pkgs
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].startswith("ii"):
            pkgs[parts[0]] = parts[1]
    return pkgs
