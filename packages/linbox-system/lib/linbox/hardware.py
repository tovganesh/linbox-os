"""`linbox hardware`: what this computer is, and what the Linbox hardware database knows about it.

Read-only, and no network. It reads DMI, PCI and USB devices from /sys, device names from
lspci, the kernel log for firmware that failed to load (that needs root, or a user who may
read the system's log), and battery data. The database is the JSON snapshot shipped by
linbox-hardware (built from hardware/compatibility in the Linbox OS repository).
"""
import json
import re
import shlex

from . import support

DB = "/usr/share/linbox-hardware/db.json"
DMI = "/sys/class/dmi/id/"
# Read for matching and for the report; never product_serial, product_uuid or board_serial.
DMI_KEYS = ("sys_vendor", "product_name", "product_sku", "product_version", "product_family",
            "board_vendor", "board_name", "bios_vendor", "bios_version", "bios_date")
MATCH_KEYS = ("sys_vendor", "product_name", "product_sku", "board_name")
STATUS_ORDER = ("works", "works-with-workaround", "partial", "broken", "not-present", "untested")
FIRMWARE = (re.compile(r"Direct firmware load for (\S+) failed"),
            re.compile(r"firmware: failed to load (\S+)"))
USB_ROOT_HUB = "1d6b"  # Linux Foundation: the kernel's own root hubs
PCI_BRIDGE = "06"      # class 06xx: bridges, which often have no driver of their own


def read(env, path):
    v = (env.read_text(path) or "").strip()
    return v or None


def link_name(env, path):
    """The name a sysfs symlink (e.g. .../driver) points to, or None."""
    p = env.path(path)
    try:
        return p.resolve(strict=True).name if p.is_symlink() else None
    except OSError:
        return None


def pci_names(env):
    """{slot: name} from lspci, e.g. {"0000:00:02.0": "Intel Corporation Iris Xe Graphics"}."""
    rc, out = env.run(["lspci", "-D", "-mm", "-nn"])
    names = {}
    for line in out.splitlines() if rc == 0 else []:
        try:
            f = shlex.split(line)
        except ValueError:
            continue
        if len(f) >= 4:
            strip = lambda s: re.sub(r"\s*\[[0-9a-f]{4}\]$", "", s)  # noqa: E731
            names[f[0]] = ("%s %s" % (strip(f[2]), strip(f[3]))).strip()
    return names


def pci_devices(env):
    names = pci_names(env)
    devs = []
    for d in env.glob("/sys/bus/pci/devices", "*"):
        base = "/sys/bus/pci/devices/" + d.name
        vendor, device, cls = (read(env, base + "/" + k) for k in ("vendor", "device", "class"))
        if not vendor or not device:
            continue
        devs.append({"slot": d.name, "id": "%s:%s" % (vendor[2:], device[2:]),
                     "class": (cls or "0x000000")[2:6], "name": names.get(d.name),
                     "driver": link_name(env, base + "/driver")})
    return devs


def usb_devices(env):
    devs = []
    for d in env.glob("/sys/bus/usb/devices", "*"):
        if ":" in d.name:
            continue  # an interface, not a device
        base = "/sys/bus/usb/devices/" + d.name
        vendor, product = read(env, base + "/idVendor"), read(env, base + "/idProduct")
        if not vendor or not product or vendor == USB_ROOT_HUB:
            continue
        drivers = sorted({n for n in (link_name(env, "/sys/bus/usb/devices/%s/driver" % i.name)
                                      for i in env.glob("/sys/bus/usb/devices", d.name + ":*")) if n})
        name = " ".join(v for v in (read(env, base + "/manufacturer"), read(env, base + "/product")) if v)
        devs.append({"port": d.name, "id": "%s:%s" % (vendor, product), "name": name or None,
                     "drivers": drivers})
    return devs


def firmware_errors(env):
    """Firmware files the kernel could not load in this boot; None if its log is not readable."""
    rc, out = env.run(["journalctl", "-k", "-b", "0", "-q", "-o", "cat", "--no-pager"], timeout=60)
    if rc != 0 or not out.strip():
        return None
    found = []
    for pattern in FIRMWARE:
        for m in pattern.finditer(out):
            if m.group(1) not in found:
                found.append(m.group(1))
    return found


def batteries(env):
    out = []
    for d in env.glob("/sys/class/power_supply", "*"):
        base = "/sys/class/power_supply/" + d.name + "/"
        if read(env, base + "type") != "Battery":
            continue
        b = {"name": d.name}
        for k, src in (("manufacturer", "manufacturer"), ("model", "model_name"),
                       ("technology", "technology"), ("cycle_count", "cycle_count")):
            b[k] = read(env, base + src)  # never serial_number
        for kind in ("energy", "charge"):
            full, design = read(env, base + kind + "_full"), read(env, base + kind + "_full_design")
            if full and design and full.isdigit() and design.isdigit() and int(design) > 0:
                b["health"] = round(100 * int(full) / int(design))
                break
        out.append(b)
    return out


def cpu(env):
    m = re.search(r"(?m)^model name\s*:\s*(.+)$", env.read_text("/proc/cpuinfo") or "")
    return m.group(1).strip() if m else None


def collect(env):
    return {"dmi": {k: read(env, DMI + k) for k in DMI_KEYS}, "cpu": cpu(env),
            "pci": pci_devices(env), "usb": usb_devices(env),
            "firmware_errors": firmware_errors(env), "batteries": batteries(env)}


def load_db(env):
    """(state, models): state is "ok", "missing" or "invalid"."""
    text = env.read_text(DB)
    if text is None:
        return "missing", []
    try:
        data = json.loads(text)
        models = data["models"]
        if data.get("linbox_hardware_db") != 1 or not isinstance(models, list):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return "invalid", []
    return "ok", [m for m in models if isinstance(m, dict) and isinstance(m.get("dmi"), dict)]


def match(models, dmi):
    """The model record whose DMI identifiers all equal this computer's, the most specific
    one if several do; None if none does. A record needs sys_vendor and product_name."""
    def same(a, b):
        return (a or "").strip().casefold() == (b or "").strip().casefold()
    best, best_n = None, 0
    for m in models:
        keys = {k: v for k, v in m["dmi"].items() if k in MATCH_KEYS and v}
        if "sys_vendor" not in keys or "product_name" not in keys:
            continue
        if all(same(v, dmi.get(k)) for k, v in keys.items()) and len(keys) > best_n:
            best, best_n = m, len(keys)
    return best


# --- output ------------------------------------------------------------------

def computer_name(dmi):
    name = " ".join(v for v in (dmi.get("sys_vendor"), dmi.get("product_name")) if v) or "unknown computer"
    extra = ["%s %s" % (k.replace("_", " "), dmi[k]) for k in ("product_sku", "board_name") if dmi.get(k)]
    bios = " ".join(v for v in (dmi.get("bios_version"), dmi.get("bios_date")) if v)
    if bios:
        extra.append("BIOS " + bios)
    return name + (" (%s)" % ", ".join(extra) if extra else "")


def render(info, state, models, model):
    lines = ["Linbox hardware (read-only)", "", "Computer:  " + computer_name(info["dmi"])]
    if info["cpu"]:
        lines.append("CPU:       " + info["cpu"])
    if state == "missing":
        lines.append("Database:  not installed (sudo apt install linbox-hardware)")
    elif state == "invalid":
        lines.append("Database:  %s cannot be read; reinstall linbox-hardware" % DB)
    elif not model:
        lines += ["Database:  this model is not in the Linbox hardware database yet (%d model(s))"
                  % len(models),
                  "           To add it, attach the file from: linbox hardware --report"]
    else:
        lines.append("Database:  %s %s (%s)" % (model.get("vendor"), model.get("model"), model.get("file")))
        lines += [""] + render_components(model)
    lines += ["", "PCI devices:"]
    for d in info["pci"]:
        lines.append("  %s [%s] %s%s" % (d["slot"], d["id"], d["name"] or "class " + d["class"],
                                          ", driver " + d["driver"] if d["driver"] else ""))
    lines.append("USB devices:")
    for d in info["usb"]:
        lines.append("  [%s] %s%s" % (d["id"], d["name"] or "unnamed device",
                                       ", driver " + ", ".join(d["drivers"]) if d["drivers"] else ""))
    if not info["usb"]:
        lines.append("  (none)")
    nodriver = [d for d in info["pci"] if not d["driver"] and not d["class"].startswith(PCI_BRIDGE)]
    lines.append("Without a driver:")
    lines += ["  %s [%s] %s" % (d["slot"], d["id"], d["name"] or "class " + d["class"]) for d in nodriver] \
        or ["  (none)"]
    fw = info["firmware_errors"]
    lines.append("Firmware that failed to load:")
    if fw is None:
        lines.append("  not checked: the kernel log is not readable (run with sudo)")
    else:
        lines += ["  " + f for f in fw] or ["  (none)"]
    for b in info["batteries"]:
        desc = " ".join(v for v in (b["manufacturer"], b["model"], b["technology"]) if v and v != "Unknown")
        facts = []
        if b.get("health") is not None:
            facts.append("holds %d%% of its design capacity" % b["health"])
        if (b["cycle_count"] or "").isdigit() and b["cycle_count"] != "0":  # -1: not reported
            facts.append("%s charge cycles" % b["cycle_count"])
        lines.append("Battery:   %s%s%s" % (b["name"], " " + desc if desc else "",
                                            ", " + ", ".join(facts) if facts else ""))
    return "\n".join(lines)


def render_components(model):
    comps = model.get("components") or {}
    lines = ["Components (tested status from the database):"]
    for status in STATUS_ORDER:
        ids = sorted(k for k, c in comps.items() if c.get("status") == status)
        if ids:
            lines.append("  %-22s %s" % (status + ":", ", ".join(ids)))
    for k in sorted(comps):
        c = comps[k]
        if c.get("workaround"):
            lines.append("  Workaround, %s: %s" % (k, c["workaround"]))
        if c.get("status") in ("partial", "broken") and c.get("notes"):
            lines.append("  %s, %s: %s" % (c["status"].capitalize(), k, c["notes"]))
    limits = model.get("known_limitations") or []
    if limits:
        lines.append("Known limitations:")
        lines += ["  - " + x for x in limits]
    return lines


def dmi_snippet(dmi):
    """The model file's dmi block for this computer, for a hardware database pull request."""
    out = ["dmi:"]
    for k in MATCH_KEYS:
        out.append("  %s: %s" % (k, json.dumps(dmi.get(k)) if dmi.get(k) else "null"))
    return "\n".join(out)


def report(env, info, state, models, model):
    body = [render(info, state, models, model), "",
            "For the hardware database (hardware/compatibility/models/<vendor>/<model>.yaml):",
            dmi_snippet(info["dmi"])]
    text = support.header(env, "Linbox hardware report") + "\n\n" + "\n".join(body) + "\n"
    return support.redact(text, support.known_secrets(env))


def as_json(info, state, models, model):
    return {"linbox_hardware": 1, "computer": info,
            "database": {"state": state, "models": len(models),
                         "match": model.get("file") if model else None},
            "components": {k: c.get("status") for k, c in (model or {}).get("components", {}).items()},
            "known_limitations": (model or {}).get("known_limitations", [])}


def run(env, json_out=False, save=False, output=None, out=print):
    info = collect(env)
    state, models = load_db(env)
    model = match(models, info["dmi"])
    if json_out:
        out(json.dumps(as_json(info, state, models, model), indent=2))
        return 0
    if not save:
        out(render(info, state, models, model))
        return 0
    text = report(env, info, state, models, model)
    path = support.save(env, text, "linbox-hardware", output, out)
    if not path:
        return 1
    out("Saved the hardware report: %s" % path)
    out("Personal details were replaced. Read it before you attach it to a bug or a hardware")
    out("database pull request: nothing was sent.")
    if info["firmware_errors"] is None:
        out("For the firmware errors in the kernel log too, run: sudo linbox hardware --report")
    return 0
