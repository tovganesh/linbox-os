"""`linbox doctor`: read-only health checks.

Nothing here changes the system. Each check returns a Result with one of these statuses:
  ok    healthy
  warn  works, but worth attention (or could not be confirmed, e.g. offline)
  fail  broken; something needs fixing
  skip  not applicable here, or not run (e.g. --offline)
It needs no root, though root also sees the EFI boot loader and the GRUB menu (check_boot).
The only network traffic (unless --offline) is a DNS lookup of apt.linbox.in and one
HTTPS GET of the repository's InRelease file, the same request `apt update` makes.
"""
import json
import re

from . import aptplan, sysinfo

ORDER = {"ok": 0, "skip": 0, "warn": 1, "fail": 2}
GIB = 1024 ** 3
MIB = 1024 ** 2
SECURE_BOOT_VAR = "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
INDEX_MAX_AGE_DAYS = 14
BATTERY_WORN = 60  # percent of the design capacity
GUIDE = "https://github.com/tovganesh/linbox-os/blob/main/docs/recovery.md"
GRUB_CFG = "/boot/grub/grub.cfg"
SHIM = "/boot/efi/EFI/debian/shimx64.efi"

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


def check_quirks(env):
    from . import quirks  # here, not at the top: quirks -> hardware -> support -> doctor
    title = "Hardware quirks"
    st = quirks.status(env)
    if st["database"] != "ok" or not st["model"] or not st["quirks"]:
        return Result("quirks", title, "skip", "none for this computer")
    data = {"model": st["model"], "off": st["off"]}
    if st["off"]:
        return Result("quirks", title, "ok", "turned off (sudo linbox hardware quirks on)", data=data)
    pending = [q for q in st["quirks"] if not q["applied"]]
    if not pending:
        return Result("quirks", title, "ok", "%d applied for %s" % (len(st["quirks"]), st["name"]), data=data)
    return Result("quirks", title, "warn", "%d of %d not applied for %s" % (len(pending), len(st["quirks"]),
                                                                            st["name"]),
                  details=["%s %s (for %s)" % (q["type"], q["value"], q["component"]) for q in pending],
                  data=data, hint="sudo linbox hardware quirks apply")


def check_dependencies(env):
    title = "Package dependencies"
    if not env.exists("/var/lib/dpkg/status"):
        return Result("dependencies", title, "skip", "no package database")
    plan, err = aptplan.simulate(env, ["install", "-f"])
    hint = "sudo linbox recovery fix packages"
    if plan is None:
        return Result("dependencies", title, "fail", "apt cannot work out the dependencies",
                             details=(err or "").strip().splitlines()[-5:], hint=hint)
    if aptplan.plan_size(plan):
        return Result("dependencies", title, "fail", "some packages have unmet dependencies",
                             data={"plan": plan}, hint=hint)
    return Result("dependencies", title, "ok", "complete")


def kernels(env):
    """Installed kernels as [(version, has modules, has an initramfs)]."""
    rows = []
    for f in env.glob("/boot", "vmlinuz-*"):
        ver = f.name[len("vmlinuz-"):]
        rows.append((ver, env.exists("/usr/lib/modules/" + ver), env.exists("/boot/initrd.img-" + ver)))
    return rows


def check_boot(env):
    title = "Starting up"
    if env.exists("/usr/lib/live/boot"):
        return Result("boot", title, "skip", "this is the live session")
    found = kernels(env)
    data = {"kernels": [k[0] for k in found]}
    if not found and not env.exists("/boot/grub"):
        return Result("boot", title, "skip", "no kernel or GRUB here (a container?)", data=data)
    problems, hint = [], "sudo linbox recovery fix boot"
    if not found:
        problems.append("no kernel in /boot")
        hint = "Install one: sudo apt install linux-image-amd64; see " + GUIDE
    problems += ["kernel %s has no initramfs" % ver for ver, modules, initrd in found if modules and not initrd]
    if not env.size(GRUB_CFG):
        problems.append("%s is missing or empty" % GRUB_CFG)
    else:
        menu = env.read_text(GRUB_CFG)  # only root can read it
        if menu is not None:
            problems += ["kernel %s is not in the GRUB menu" % ver
                         for ver, modules, _ in found if modules and "vmlinuz-" + ver not in menu]
    if not problems and env.exists("/sys/firmware/efi") and env.is_root() and not env.exists(SHIM):
        # fix boot leaves the boot loader alone, so this one has no automatic repair.
        problems.append("%s is missing, or the EFI partition is not mounted" % SHIM)
        hint = "See " + GUIDE
    if problems:
        return Result("boot", title, "fail", "; ".join(problems), data=data, hint=hint)
    return Result("boot", title, "ok", "%d kernel(s), with initramfs and GRUB menu" % len(found), data=data)


def version_key(ver):
    """Sorts 6.12.9 before 6.12.117."""
    return [(1, int(p)) if p.isdigit() else (0, p) for p in re.findall(r"\d+|\D+", ver)]


def check_restart(env):
    title = "Restart"
    installed = [ver for ver, modules, _ in kernels(env) if modules]
    running = env.kernel()
    newest = max(installed, key=version_key, default=None)
    pending = env.exists("/run/reboot-required")
    data = {"running_kernel": running, "newest_kernel": newest, "reboot_required": pending}
    hint = "Restart the computer when convenient"
    if newest and version_key(newest) > version_key(running):
        return Result("restart", title, "warn", "needed to use kernel %s (running %s)" % (newest, running),
                      data=data, hint=hint)
    if pending:
        pkgs = sorted(set((env.read_text("/run/reboot-required.pkgs") or "").split()))
        return Result("restart", title, "warn", "needed to finish an update", data=data, hint=hint,
                      details=["Updated: " + " ".join(pkgs)] if pkgs else None)
    if not newest:
        return Result("restart", title, "skip", "no kernel installed here", data=data)
    return Result("restart", title, "ok", "not needed, running the newest kernel", data=data)


def check_security_updates(env):
    """Debian's unattended-upgrades: turned on, and really running."""
    title = "Security updates"
    rc, out = env.run(["apt-config", "dump", "--format", "%f=%v%n", "APT::Periodic"])
    if rc != 0:
        return Result("security-updates", title, "skip", "apt-config is not available")
    conf = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    on = (conf.get("APT::Periodic::Enable", "1") != "0"
          and conf.get("APT::Periodic::Unattended-Upgrade", "0") not in ("", "0"))
    data = {"automatic": on}
    if not on:
        return Result("security-updates", title, "warn", "not installed automatically", data=data,
                      hint="Turn them on: sudo dpkg-reconfigure unattended-upgrades")
    if env.exists("/run/systemd/system"):
        rc, _ = env.run(["systemctl", "is-enabled", "--quiet", "apt-daily-upgrade.timer"])
        if rc not in (0, None):
            return Result("security-updates", title, "warn", "their timer is turned off", data=data,
                          hint="sudo systemctl enable --now apt-daily.timer apt-daily-upgrade.timer")
    mtime = env.mtime("/var/lib/apt/periodic/unattended-upgrades-stamp")
    if mtime is None:
        return Result("security-updates", title, "ok", "automatic, have not run yet", data=data)
    days = max(0.0, (env.now() - mtime) / 86400)
    data["age_days"] = round(days, 1)
    if days > INDEX_MAX_AGE_DAYS:
        return Result("security-updates", title, "warn", "automatic, but last ran %d days ago" % days, data=data,
                      hint="They run daily while the computer is on and online. To update now: sudo linbox update")
    return Result("security-updates", title, "ok", "automatic, last ran %s" % (
        "less than a day ago" if days < 1 else "%d days ago" % days), data=data)


def check_clock(env):
    title = "Clock"
    if not env.exists("/run/systemd/system"):
        return Result("clock", title, "skip", "systemd is not running")
    rc, out = env.run(["timedatectl", "show"])
    if rc != 0:
        return Result("clock", title, "skip", "timedatectl is not available")
    props = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    data = {"can_sync": props.get("CanNTP") == "yes", "sync_on": props.get("NTP") == "yes",
            "synchronized": props.get("NTPSynchronized") == "yes"}
    if data["synchronized"]:
        return Result("clock", title, "ok", "synchronized over the network", data=data)
    if not data["can_sync"]:
        return Result("clock", title, "warn", "nothing keeps it right: no time service is installed", data=data,
                      hint="sudo apt install systemd-timesyncd")
    if not data["sync_on"]:
        return Result("clock", title, "warn", "synchronization is turned off", data=data,
                      hint="sudo timedatectl set-ntp true")
    return Result("clock", title, "warn", "not synchronized yet", data=data,
                  hint="Normal for a minute after starting, or while offline. Otherwise: timedatectl timesync-status")


# NVMe critical warnings (UDisks2's names) that mean the drive itself is failing.
NVME_FAILING = {"spare": "almost no spare blocks left", "degraded": "degraded by errors",
                "readonly": "read-only, it no longer accepts writes", "volatile_mem": "memory backup failed"}


def check_disk_health(env):
    """What the drives say about themselves, from udisks2 (which reads SMART; no root needed).
    Serial numbers are not reported."""
    title = "Disk health"
    rc, out = env.run(["busctl", "--system", "--json=short", "call", "org.freedesktop.UDisks2",
                       "/org/freedesktop/UDisks2", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"])
    try:
        objects = json.loads(out)["data"][0] if rc == 0 else None
    except (ValueError, KeyError, IndexError, TypeError):
        objects = None
    if objects is None:
        return Result("disk-health", title, "skip", "udisks2 is not available")
    statuses, details, drives = [], [], []
    for _, interfaces in sorted(objects.items()):
        def prop(interface, name, default=None, interfaces=interfaces):
            return interfaces.get("org.freedesktop.UDisks2." + interface, {}).get(name, {}).get("data", default)
        ata, nvme = prop("Drive.Ata", "SmartUpdated", 0), prop("NVMe.Controller", "SmartUpdated", 0)
        if not (ata or nvme) or prop("Drive", "Removable", False):
            continue  # no SMART data (USB sticks, virtual disks), or not read yet
        failing, notes = False, []
        if ata:
            failing = bool(prop("Drive.Ata", "SmartFailing", False))
            bad = prop("Drive.Ata", "SmartNumBadSectors", 0)
            if failing:
                notes.append("the drive predicts its own failure")
            if bad > 0:
                notes.append("%d bad sector(s)" % bad)
        if nvme:
            for warning in prop("NVMe.Controller", "SmartCriticalWarning", []):
                failing = failing or warning in NVME_FAILING
                notes.append(NVME_FAILING.get(warning, "too hot or too cold" if warning == "temperature" else warning))
        status = "fail" if failing else "warn" if notes else "ok"
        model = prop("Drive", "Model") or "A drive"  # not its path: that has the serial number
        statuses.append(status)
        drives.append({"model": model, "status": status, "problems": notes})
        details.append("%s: %s" % (model, ", ".join(notes) or "healthy"))
    if not drives:
        return Result("disk-health", title, "skip", "no drive reports its health here")
    status = worst(statuses)
    summary = {"ok": "%d drive(s) healthy" % len(drives), "warn": "a drive reports problems",
               "fail": "a drive is failing"}[status]
    hint = {"ok": None, "warn": "Keep a current backup, and see: System Settings or Info Center, SMART Status",
            "fail": "Back up your files now, then replace the drive"}[status]
    return Result("disk-health", title, status, summary, details=details, hint=hint, data={"drives": drives})


def check_battery(env):
    title = "Battery"
    details, levels, data = [], [], []
    for d in env.glob("/sys/class/power_supply", "*"):
        def attr(name, d=d):
            try:
                return (d / name).read_text().strip()
            except OSError:
                return ""
        if attr("type") != "Battery" or attr("scope") == "Device":  # Device: a mouse, for example
            continue
        for kind in ("energy", "charge"):
            full, design = attr(kind + "_full"), attr(kind + "_full_design")
            if full.isdigit() and design.isdigit() and int(design) > 0:
                level = min(100, round(100 * int(full) / int(design)))
                cycles = int(attr("cycle_count")) if attr("cycle_count").isdigit() else 0
                levels.append(level)
                data.append({"name": d.name, "health_percent": level, "cycles": cycles or None})
                details.append("%s holds %d%% of its original charge%s" % (
                    d.name, level, ", %d charge cycles" % cycles if cycles else ""))
                break
    if not levels:
        return Result("battery", title, "skip", "no battery, or it does not report its health")
    if min(levels) < BATTERY_WORN:
        return Result("battery", title, "warn", "worn: holds %d%% of its original charge" % min(levels),
                      details=details, data={"batteries": data}, hint="Expect a short battery life; consider a new battery")
    return Result("battery", title, "ok", "holds %d%% of its original charge" % min(levels),
                  details=details if len(details) > 1 else None, data={"batteries": data})


def run_all(env, offline=False):
    return [check_repo(env), check_index(env), check_packages(env), check_dependencies(env),
            check_security_updates(env), check_restart(env), check_boot(env), check_secure_boot(env),
            check_quirks(env), check_units(env), check_disk(env), check_disk_health(env), check_memory(env), check_battery(env),
            check_clock(env), check_network(env, offline)]


def summary(results):
    counts = {s: sum(r.status == s for r in results) for s in ("ok", "warn", "fail", "skip")}
    return {**counts, "status": worst(r.status for r in results)}


LABEL = {"ok": " OK ", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}


def render(results):
    lines = ["Linbox doctor (read-only checks)", ""]
    for r in results:
        lines.append("[%s] %-20s %s" % (LABEL[r.status], r.title, r.summary))
        for d in r.details:
            lines.append("       %s" % d)
        if r.hint and r.status in ("warn", "fail"):
            lines.append("       -> %s" % r.hint)
    s = summary(results)
    lines += ["", "%d ok, %d warning(s), %d failure(s), %d skipped" % (s["ok"], s["warn"], s["fail"], s["skip"])]
    return "\n".join(lines)
