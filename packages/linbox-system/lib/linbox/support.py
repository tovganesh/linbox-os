"""`linbox support`: a report to attach to a bug, saved only on this computer.

It collects the version, doctor's results (offline), hardware IDs, package state, the
end of the update history, failed services and the error-level log lines of this boot
and the previous one. Personal details are replaced (see redact()) before anything is
written. Nothing is sent: the command makes no network requests at all.
"""
import re
import time

from . import __version__, doctor, sysinfo, version

LOG_LINES = 200   # error lines per boot
UNIT_LINES = 20   # lines per failed service
HISTORY_LINES = 60
# Host names that say nothing about the owner and are too common to replace.
GENERIC_HOSTS = {"localhost", "linbox", "debian", "live", "localhost.localdomain"}
DMI = ("sys_vendor", "product_name", "product_version", "product_family", "board_vendor",
       "board_name", "bios_vendor", "bios_version", "bios_date")  # never product_serial or product_uuid

# Patterns for personal details that are not known in advance, in the order they are applied.
PATTERNS = [
    ("[login]", re.compile(r"(?<=://)[^/@\s]+(?=@)")),                     # user:password@ in URLs
    ("[email]", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("[uuid]", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("[mac]", re.compile(r"(?<![\w:])(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}(?![\w:])")),
    ("[ip]", re.compile(r"(?<![\w:.])(?=[0-9a-fA-F:]*::|(?:[0-9a-fA-F]{0,4}:){5})"
                        r"[0-9a-fA-F:]{2,39}(?:%\w+)?(?![\w:.])")),               # IPv6
    ("[ip]", re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)"
                        r"(?![\w.])")),                                         # IPv4
]
SERIAL = re.compile(r"(?i)(serial(?:[ _-]?(?:number|no))?|\bS/?N)(\s*[:=]\s*)([^\s,;]+)")
# User names that are also common words or system paths ("/dev"): only their home folder is replaced.
COMMON_WORDS = {"admin", "boot", "dev", "etc", "home", "lib", "linbox", "live", "media", "mnt", "opt",
                "proc", "root", "run", "srv", "sys", "test", "tmp", "user", "usr", "var"}
KEEP_IP = {"127.0.0.1", "0.0.0.0", "::1", "::"}


def known_secrets(env):
    """Values to replace wherever they appear: {value: placeholder}."""
    found = {}
    me = env.user()
    names = {me["name"]} if me and me["uid"] != 0 else set()
    real_names = set()
    for line in (env.read_text("/etc/passwd") or "").splitlines():
        f = line.split(":")
        if len(f) >= 7 and f[2].isdigit() and 1000 <= int(f[2]) < 60000:
            names.add(f[0])
            real_names.add(f[4].split(",")[0].strip())
    if me:
        real_names.add(me.get("gecos", "").split(",")[0].strip())
    for n in real_names:
        if len(n) >= 3:
            found[n] = "[name]"
    for n in names:
        found["/home/" + n] = "/home/[user]"
        if len(n) >= 2 and n.lower() not in COMMON_WORDS:
            found[n] = "[user]"
    hosts = {(env.read_text("/etc/hostname") or "").strip(), env.nodename()}
    for h in hosts:
        if h and h.lower() not in GENERIC_HOSTS:
            found[h] = "[host]"
            found[h.split(".")[0]] = "[host]"
    machine_id = (env.read_text("/etc/machine-id") or "").strip()
    if machine_id:
        found[machine_id] = "[machine-id]"
    for ssid in wifi_names(env):
        if len(ssid) >= 2:
            found.setdefault(ssid, "[network]")
    return found


def wifi_names(env):
    """Names of saved Wi-Fi networks and their connection profiles."""
    names = set()
    rc, out = env.run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    for line in out.splitlines() if rc == 0 else []:
        name, _, kind = line.rpartition(":")
        if kind == "802-11-wireless" and name:
            name = name.replace("\\:", ":")
            names.add(name)
            rc2, ssid = env.run(["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", name])
            if rc2 == 0 and ssid.strip():
                names.add(ssid.strip().replace("\\:", ":"))
    # Root can also read the profiles themselves.
    for f in env.glob("/etc/NetworkManager/system-connections", "*.nmconnection"):
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        names.update(m.strip() for m in re.findall(r"(?m)^ssid=(.+)$", text))
        names.update(m.strip() for m in re.findall(r"(?m)^id=(.+)$", text) if "\ntype=wifi" in text)
    return names


def redact(text, secrets):
    """text with the known secrets and the patterns replaced."""
    for value in sorted(secrets, key=len, reverse=True):
        before = "" if value.startswith("/") else r"(?<![\w-])"
        pattern = before + re.escape(value) + r"(?![\w-])"
        text = re.sub(pattern, lambda m, v=secrets[value]: v, text)
    text = SERIAL.sub(lambda m: m.group(1) + m.group(2) + "[serial]", text)
    for placeholder, pattern in PATTERNS:
        text = pattern.sub(lambda m: m.group(0) if m.group(0) in KEEP_IP else placeholder, text)
    return text


# --- sections ------------------------------------------------------------------

def command(env, argv, timeout=30):
    rc, out = env.run(argv, timeout=timeout)
    if rc is None:
        return "(%s is not available)" % argv[0]
    return out.rstrip("\n") or "(nothing)"


def tail(env, path, n):
    text = env.read_text(path)
    if text is None:
        return "(%s is missing or not readable%s)" % (path, "" if env.is_root() else "; run with sudo")
    return "\n".join(text.rstrip("\n").splitlines()[-n:]) or "(empty)"


def hardware(env):
    lines = []
    for k in DMI:
        v = (env.read_text("/sys/class/dmi/id/" + k) or "").strip()
        if v:
            lines.append("%-16s %s" % (k + ":", v))
    cpu = re.search(r"(?m)^model name\s*:\s*(.+)$", env.read_text("/proc/cpuinfo") or "")
    lines.append("%-16s %s" % ("cpu:", cpu.group(1).strip() if cpu else "unknown"))
    return "\n".join(lines)


def sources(env):
    """Each enabled APT source as its URI and suites."""
    out = []
    for f in env.glob("/etc/apt/sources.list.d", "*.sources") + [env.path("/etc/apt/sources.list")]:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if f.suffix == ".sources":
            for st in sysinfo.parse_deb822(text):
                if st.get("enabled", "yes").lower() != "no":
                    out.append("%s: %s %s" % (f.name, st.get("uris", "?"), st.get("suites", "?")))
        else:
            out += ["%s: %s" % (f.name, line.strip()) for line in text.splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
    return "\n".join(out) or "(none)"


def failed_units(env):
    rc, out = env.run(["systemctl", "--failed", "--no-legend", "--plain"])
    units = [line.split()[0] for line in out.splitlines() if line.split()] if rc == 0 else []
    if rc is None:
        return "(systemctl is not available)"
    if not units:
        return "(none)"
    parts = []
    for u in units:
        parts.append("--- %s\n%s" % (u, command(env, ["journalctl", "-u", u, "-b", "-n", str(UNIT_LINES),
                                                       "--no-pager", "-o", "short-iso", "-q"])))
    return "\n".join(parts)


def errors(env, boot):
    rc, out = env.run(["journalctl", "-b", boot, "-p", "err", "-n", str(LOG_LINES), "--no-pager",
                       "-o", "short-iso", "-q"], timeout=60)
    if rc is None:
        return "(journalctl is not available)"
    if rc != 0:
        return "(no log of this boot)" if boot == "-1" else "(could not read the log)"
    return out.rstrip("\n") or "(no errors)"


def collect(env):
    """The report's sections as (title, text), before redaction."""
    info = version.collect(env)
    results = doctor.run_all(env, offline=True)
    root = env.is_root()
    return [
        ("Version", version.render(info)),
        ("linbox doctor (offline)", doctor.render(results)),
        ("Hardware", hardware(env)),
        ("Kernel", "%s\n%s" % (env.kernel(), (env.read_text("/proc/cmdline") or "").strip())),
        ("PCI devices (lspci -nnk)", command(env, ["lspci", "-nnk"])),
        ("USB devices (lsusb)", command(env, ["lsusb"])),
        ("Disks (lsblk)", command(env, ["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS,MODEL,TRAN"])),
        ("Package sources", sources(env)),
        ("Held packages (apt-mark showhold)", command(env, ["apt-mark", "showhold"])),
        ("Package problems (dpkg --audit)", command(env, ["dpkg", "--audit"])),
        ("Update history (end of /var/log/apt/history.log)", tail(env, "/var/log/apt/history.log",
                                                                   HISTORY_LINES)),
        ("Automatic security updates (end of the log)",
         tail(env, "/var/log/unattended-upgrades/unattended-upgrades.log", 30)),
        ("Failed services", failed_units(env)),
        ("Errors in the log, this boot" + ("" if root else " (only what your user may read)"),
         errors(env, "0")),
        ("Errors in the log, previous boot" + ("" if root else " (only what your user may read)"),
         errors(env, "-1")),
    ]


def header(env, title):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(env.now()))
    return "\n".join([
        title,
        "Created %s by linbox %s%s." % (stamp, __version__, " as root" if env.is_root() else ""),
        "Personal details were replaced with [user], [name], [host], [network], [ip], [mac],",
        "[email], [uuid], [serial] and [machine-id]. Read the report before you share it:",
        "nothing was sent anywhere."])


def render(env, sections, secrets):
    body = ["", header(env, "Linbox support report")]
    for title, text in sections:
        body += ["", "== %s" % title, text]
    return redact("\n".join(body).lstrip("\n") + "\n", secrets)


def save(env, text, prefix, output=None, out=print, ext=".txt", directory=None):
    """Write text as ~/PREFIX-DATE-TIME.txt (or output, or in directory), readable only by the
    user, never replacing a file. Returns the path, or None (after saying why) if it was not saved."""
    user = env.user()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(env.now()))
    if output:
        candidates = [output]
    else:
        base = "%s/%s-%s" % (directory or (user["home"] if user else "."), prefix, stamp)
        candidates = [base + ext] + ["%s-%d%s" % (base, i, ext) for i in range(2, 100)]
    for path in candidates:
        try:
            env.create_new(path, text.encode("utf-8"), user)
            return path
        except FileExistsError:
            if output:
                out("linbox: %s already exists; choose another name" % path)
                return None
        except OSError as e:
            out("linbox: cannot write %s: %s" % (path, e.strerror or e))
            return None
    out("linbox: too many reports with the same time in their name")
    return None


def run(env, output=None, out=print):
    """Write the report. Returns 0, or 1 if it could not be saved."""
    report = render(env, collect(env), known_secrets(env))
    path = save(env, report, "linbox-support", output, out)
    if not path:
        return 1
    out("Saved the report: %s (%d lines)" % (path, report.count("\n")))
    out("Personal details were replaced. Read it before you attach it to a bug report:")
    out("nothing was sent.")
    if not env.is_root():
        out("For the system's log too, run: sudo linbox support")
    return 0
