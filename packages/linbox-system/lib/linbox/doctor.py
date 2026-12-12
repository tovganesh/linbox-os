"""`linbox doctor`: read-only health checks.

Nothing here changes the system. Each check returns a Result with one of these statuses:
  ok    healthy
  warn  works, but worth attention (or could not be confirmed, e.g. offline)
  fail  broken; something needs fixing
  skip  not applicable here, or not run (e.g. --offline)
The only network traffic (unless --offline) is a DNS lookup of apt.linbox.in and one
HTTPS GET of the repository's InRelease file, the same request `apt update` makes.
"""
from . import sysinfo

ORDER = {"ok": 0, "skip": 0, "warn": 1, "fail": 2}
GIB = 1024 ** 3
MIB = 1024 ** 2
SECURE_BOOT_VAR = "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
INDEX_MAX_AGE_DAYS = 14

# Mount point -> (fail below, warn below) in bytes of space available to users.
DISK_LIMITS = {
    "/": (1 * GIB, 5 * GIB),
    "/var": (1 * GIB, 5 * GIB),
    "/home": (512 * MIB, 2 * GIB),
    "/boot": (64 * MIB, 160 * MIB),
    "/boot/efi": (4 * MIB, 16 * MIB),
}


class Result:
    def __init__(self, check, title, status, summary, details=None, hint=None, data=None):
        self.check, self.title, self.status, self.summary = check, title, status, summary
        self.details, self.hint, self.data = details or [], hint, data or {}

    def as_dict(self):
        return {"check": self.check, "title": self.title, "status": self.status,
                "summary": self.summary, "details": self.details, "hint": self.hint, "data": self.data}


def worst(statuses):
    return max(statuses, key=lambda s: ORDER[s], default="ok")


def human_bytes(n):
    if n >= GIB:
        return "%.1f GiB" % (n / GIB)
    return "%d MiB" % (n // MIB)


# --- checks ------------------------------------------------------------------

def check_repo(env):
    title = "Linbox repository"
    if not env.exists(sysinfo.LINBOX_SOURCES):
        return Result("repository", title, "fail", "not configured: %s is missing" % sysinfo.LINBOX_SOURCES,
                      hint="sudo linbox recovery fix repository")
    st = sysinfo.linbox_source(env)
    if not st:
        return Result("repository", title, "warn", "disabled or not pointing at %s" % sysinfo.LINBOX_HOST,
                      details=["Edited in %s" % sysinfo.LINBOX_SOURCES],
                      hint="Linbox updates are not received while it is disabled")
    chan, suite = sysinfo.channel(env)
    data = {"channel": chan, "suite": suite, "uris": st.get("uris"), "signed_by": st.get("signed-by")}
    key = st.get("signed-by", "")
    if not key or "\n" in key:
        return Result("repository", title, "fail", "no Signed-By keyring path in %s" % sysinfo.LINBOX_SOURCES,
                      data=data, hint="sudo linbox recovery fix repository")
    if not env.exists(key) or not (env.read_text(key) or "").strip():
        return Result("repository", title, "fail", "archive keyring %s is missing or empty" % key,
                      data=data, hint="sudo linbox recovery fix repository")
    pristine = env.read_bytes(sysinfo.KEYRING_COPY)
    if key == sysinfo.KEYRING and pristine and env.read_bytes(key) != pristine:
        return Result("repository", title, "fail", "archive keyring %s was changed" % key,
                      data=data, hint="sudo linbox recovery fix repository")
    if chan == "unknown":
        return Result("repository", title, "warn", "unknown suite %r" % suite, data=data,
                      hint="Valid suites: trixie (stable), trixie-testing (testing)")
    return Result("repository", title, "ok", "%s channel (%s), signed by %s" % (chan, suite, key), data=data)


def check_index(env):
    title = "Package index"
    chan, suite = sysinfo.channel(env)
    if not suite:
        return Result("package-index", title, "skip", "Linbox repository not configured")
    name = "%s_dists_%s_InRelease" % (sysinfo.LINBOX_HOST, suite)
    mtime = env.mtime("/var/lib/apt/lists/" + name)
    if mtime is None:
        return Result("package-index", title, "warn", "the Linbox index has never been downloaded",
                      hint="sudo apt update")
    age_days = max(0.0, (env.now() - mtime) / 86400)
    data = {"suite": suite, "age_days": round(age_days, 1)}
    if age_days > INDEX_MAX_AGE_DAYS:
        return Result("package-index", title, "warn", "last updated %d days ago" % age_days, data=data,
                      hint="sudo apt update")
    when = "less than a day ago" if age_days < 1 else "%d days ago" % age_days
    return Result("package-index", title, "ok", "last updated %s" % when, data=data)


def check_packages(env):
    title = "Package database"
    rc, audit = env.run(["dpkg", "--audit"])
    if rc is None:
        return Result("packages", title, "skip", "dpkg is not available")
    audit = audit.strip()
    rc2, held = env.run(["apt-mark", "showhold"])
    held = sorted(held.split()) if rc2 == 0 else []
    data = {"held": held, "audit_clean": not audit}
    if audit:
        return Result("packages", title, "fail", "dpkg reports broken or half-installed packages",
                      details=audit.splitlines()[:20], data=data, hint="sudo dpkg --configure -a")
    if held:
        return Result("packages", title, "warn", "%d held package(s): %s" % (len(held), " ".join(held)),
                      data=data, hint="Held packages are not upgraded; see: apt-mark showhold")
    return Result("packages", title, "ok", "consistent, no held packages", data=data)


def mount_points(env):
    pts = set()
    for line in (env.read_text("/proc/self/mountinfo") or "").splitlines():
        f = line.split()
        if len(f) > 4:
            pts.add(f[4].replace("\\040", " "))
    return pts


def check_disk(env):
    title = "Disk space"
    mounted = mount_points(env)
    statuses, details, data = [], [], {}
    for mp, (fail_below, warn_below) in DISK_LIMITS.items():
        if mp != "/" and mp not in mounted:
            continue
        try:
            st = env.statvfs(mp)
        except OSError:
            continue
        avail, total = st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize
        status = "fail" if avail < fail_below else "warn" if avail < warn_below else "ok"
        statuses.append(status)
        data[mp] = {"available": avail, "total": total, "status": status}
        details.append("%s: %s free of %s%s" % (mp, human_bytes(avail), human_bytes(total),
                                                 "" if status == "ok" else " (low)"))
    status = worst(statuses)
    low = [mp for mp, d in data.items() if d["status"] != "ok"]
    summary = "low on " + ", ".join(low) if low else "enough free space"
    hint = "Free space with: sudo apt clean; check large files with: du -xh / | sort -h | tail" if low else None
    return Result("disk", title, status, summary, details=details, hint=hint, data=data)


def check_memory(env):
    title = "Memory"
    info = {}
    for line in (env.read_text("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        parts = v.split()
        if parts and parts[0].isdigit():
            info[k] = int(parts[0]) * 1024
    if "MemTotal" not in info:
        return Result("memory", title, "skip", "/proc/meminfo is not readable")
    total, avail = info["MemTotal"], info.get("MemAvailable", 0)
    swap = info.get("SwapTotal", 0)
    zram = any(ln.startswith("/dev/zram") for ln in (env.read_text("/proc/swaps") or "").splitlines())
    data = {"total": total, "available": avail, "swap_total": swap, "zram": zram}
    summary = "%s RAM, %s available, swap %s%s" % (human_bytes(total), human_bytes(avail),
                                                   human_bytes(swap) if swap else "none",
                                                   " (zram)" if zram else "")
    if total < 4 * GIB:
        return Result("memory", title, "warn", summary, data=data,
                      details=["Less than 4 GiB of RAM: the Plasma desktop needs 4 GiB, 8 GiB is recommended"])
    if avail < total * 0.05:
        return Result("memory", title, "warn", summary, data=data,
                      details=["Less than 5% of memory is available right now"])
    return Result("memory", title, "ok", summary, data=data)


def check_units(env):
    title = "System services"
    if not env.exists("/run/systemd/system"):
        return Result("failed-units", title, "skip", "systemd is not running")
    rc, out = env.run(["systemctl", "--failed", "--no-legend", "--plain", "--no-pager"])
    if rc is None:
        return Result("failed-units", title, "skip", "systemctl is not available")
    units = [ln.split()[0] for ln in out.splitlines() if ln.strip()]
    if units:
        return Result("failed-units", title, "warn", "%d failed unit(s)" % len(units), details=units,
                      data={"failed": units}, hint="Inspect with: systemctl status <unit>")
    return Result("failed-units", title, "ok", "no failed units", data={"failed": []})


def has_default_route(env):
    for line in (env.read_text("/proc/net/route") or "").splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and f[1] == "00000000" and int(f[3], 16) & 0x1:  # RTF_UP
            return True
    for line in (env.read_text("/proc/net/ipv6_route") or "").splitlines():
        f = line.split()
        if len(f) > 9 and f[0] == "0" * 32 and f[1] == "00" and f[9] != "lo":
            return True
    return False


def check_network(env, offline=False):
    title = "Network"
    if offline:
        return Result("network", title, "skip", "not checked (--offline)")
    if not has_default_route(env):
        return Result("network", title, "warn", "no default route: the system looks offline",
                      hint="Connect to a network to receive updates")
    host = sysinfo.LINBOX_HOST
    try:
        addrs = env.resolve(host)
    except OSError as e:
        return Result("network", title, "warn", "cannot resolve %s" % host, details=[str(e)],
                      hint="Check DNS: resolvectl status")
    _, suite = sysinfo.channel(env)
    url = "https://%s/dists/%s/InRelease" % (host, suite or "trixie")
    data = {"addresses": addrs, "url": url}
    try:
        code = env.fetch_status(url)
    except OSError as e:
        return Result("network", title, "warn", "cannot reach %s" % host, details=[str(e)], data=data)
    data["http_status"] = code
    if code != 200:
        return Result("network", title, "warn", "%s answered HTTP %s" % (host, code), data=data)
    return Result("network", title, "ok", "%s reachable over HTTPS" % host, data=data)


def check_secure_boot(env):
    title = "Secure Boot"
    if not env.exists("/sys/firmware/efi"):
        return Result("secure-boot", title, "skip", "no UEFI firmware interface (legacy BIOS boot, or a container)")
    raw = env.read_bytes(SECURE_BOOT_VAR)
    if not raw:
        return Result("secure-boot", title, "skip", "state not readable")
    if raw[-1] == 1:
        return Result("secure-boot", title, "ok", "enabled", data={"enabled": True})
    return Result("secure-boot", title, "warn", "disabled", data={"enabled": False},
                  hint="Linbox OS boots with Secure Boot on; enable it in the firmware settings")


def run_all(env, offline=False):
    return [check_repo(env), check_index(env), check_packages(env), check_disk(env), check_memory(env),
            check_units(env), check_network(env, offline), check_secure_boot(env)]


def summary(results):
    counts = {s: sum(r.status == s for r in results) for s in ("ok", "warn", "fail", "skip")}
    return {**counts, "status": worst(r.status for r in results)}


LABEL = {"ok": " OK ", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}


def render(results):
    lines = ["Linbox doctor (read-only checks)", ""]
    for r in results:
        lines.append("[%s] %-18s %s" % (LABEL[r.status], r.title, r.summary))
        for d in r.details:
            lines.append("       %s" % d)
        if r.hint and r.status in ("warn", "fail"):
            lines.append("       -> %s" % r.hint)
    s = summary(results)
    lines += ["", "%d ok, %d warning(s), %d failure(s), %d skipped" % (s["ok"], s["warn"], s["fail"], s["skip"])]
    return "\n".join(lines)
