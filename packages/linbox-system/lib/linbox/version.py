"""`linbox version`: what is installed and where it came from."""
from . import __version__, sysinfo


def collect(env):
    osr = sysinfo.os_release(env)
    chan, suite = sysinfo.channel(env)
    debian = (env.read_text("/etc/debian_version") or "").strip() or None
    return {
        "name": osr.get("NAME"),
        "pretty_name": osr.get("PRETTY_NAME"),
        "id": osr.get("ID"),
        "version_id": osr.get("VERSION_ID"),
        "codename": osr.get("VERSION_CODENAME"),
        "debian_version": debian,
        "kernel": env.kernel(),
        "channel": chan,
        "suite": suite,
        "build": sysinfo.build_info(env),
        "packages": sysinfo.linbox_packages(env),
        "tool_version": __version__,
    }


def render(info):
    lines = [info["pretty_name"] or info["name"] or "unknown OS"]
    if info["id"] != "linbox":
        lines.append("  Note:     this system does not identify as Linbox OS (ID=%s)" % info["id"])
    if info["channel"]:
        lines.append("  Channel:  %s (%s)" % (info["channel"], info["suite"]))
    else:
        lines.append("  Channel:  none (Linbox repository not configured)")
    b = info["build"]
    if b:
        desc = " ".join(str(b[k]) for k in ("version", "stage") if b.get(k))
        extra = []
        if b.get("build_id"):
            extra.append("build " + str(b["build_id"]))
        if b.get("git_commit"):
            extra.append("commit " + str(b["git_commit"])[:12])
        lines.append("  Image:    %s%s" % (desc or "?", " (%s)" % ", ".join(extra) if extra else ""))
        if b.get("debian_snapshot"):
            lines.append("  Snapshot: Debian %s" % b["debian_snapshot"])
    else:
        lines.append("  Image:    unknown (no /usr/share/linbox/build-info.json)")
    lines.append("  Debian:   %s" % (info["debian_version"] or "unknown"))
    lines.append("  Kernel:   %s" % info["kernel"])
    if info["packages"]:
        pk = info["packages"]
        lines.append("  Packages: " + ", ".join("%s %s" % (k, pk[k]) for k in sorted(pk)))
    else:
        lines.append("  Packages: no linbox-* packages installed")
    return "\n".join(lines)
