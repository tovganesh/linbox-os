"""`linbox hardware test`: a guided test of this computer for the Linbox hardware database.

It looks and asks; it changes nothing. For each component of the schema
(hardware/compatibility/schema.md) it shows what it found in /sys and /proc, says what to
try, and asks the tester for the result. Then it saves two files, readable only by the
tester and never replacing one: the model file for hardware/compatibility/models/, with a
test entry for each tested component, and the test report those entries point to.
"""
import json
import re
import time

from . import doctor, hardware, support, sysinfo

COMPONENTS = (
    "cpu", "gpu_integrated", "gpu_discrete",
    "wifi", "bluetooth", "ethernet",
    "webcam", "microphone", "speakers", "headphone_jack",
    "display_internal", "brightness", "display_external_hdmi", "display_external_usbc",
    "touchpad", "trackpoint", "keyboard_hotkeys", "keyboard_backlight",
    "suspend_resume", "hibernate",
    "battery", "charge_thresholds",
    "fingerprint", "card_reader", "usb_c_dock",
    "firmware_updates", "secure_boot", "tpm",
)
ANSWERS = {"w": "works", "a": "works-with-workaround", "p": "partial", "b": "broken",
           "n": "not-present", "s": None}
TESTED = ("works", "works-with-workaround", "partial", "broken")
EXIT_STOPPED = 4
REPORTS = "hardware/reports"
GPU_CLASSES = ("0300", "0302", "0380")
# USB vendors that make (almost) only fingerprint readers.
FINGERPRINT_VENDORS = {"27c6": "Goodix", "138a": "Validity/Synaptics", "10a5": "FPC", "1c7a": "LighTuning",
                       "298d": "Next Biometrics"}

# What to try, per component: the tester does it, and answers.
TRY = {
    "cpu": "Use the computer for a while; watch for freezes. Check that the fans calm down when idle.",
    "gpu_integrated": "Play a video and move windows around; look for tearing, flicker or glitches.",
    "gpu_discrete": "Run a program on the discrete GPU (in KDE: right-click it, 'Run using dedicated "
                    "graphics card').",
    "wifi": "Connect to a Wi-Fi network and open a few web pages.",
    "bluetooth": "Pair a Bluetooth device (headphones, a mouse) and use it.",
    "ethernet": "Plug in a network cable and check that the connection comes up.",
    "webcam": "Open a camera app (e.g. Kamoso) and check the picture.",
    "microphone": "Record your voice (System Settings > Sound shows the input level) and play it back.",
    "speakers": "Play a sound (System Settings > Sound > Test) and check the left and right speakers.",
    "headphone_jack": "Plug in wired headphones: sound should switch to them, and back when unplugged.",
    "display_internal": "Check the screen: full resolution, no flicker, the right scale.",
    "brightness": "Change the brightness with the keys and with the slider in the panel.",
    "display_external_hdmi": "Plug in a monitor over HDMI: it should light up, mirror or extend.",
    "display_external_usbc": "Plug in a monitor over USB-C (DisplayPort) and check it.",
    "touchpad": "Move, tap to click, scroll with two fingers, and use the buttons.",
    "trackpoint": "Use the pointing stick and its buttons, and middle-button scrolling.",
    "keyboard_hotkeys": "Try the Fn keys: volume, mute, microphone mute, brightness, airplane mode.",
    "keyboard_backlight": "Turn the keyboard backlight on, change its level, and turn it off.",
    "suspend_resume": "Close the lid for a minute, then open it: everything should come back, "
                      "including Wi-Fi and sound. Do it twice.",
    "hibernate": "Linbox OS does not set up hibernation; answer 'not present' unless you tested it.",
    "battery": "Unplug the charger: the panel should show the battery level and the time left.",
    "charge_thresholds": "In System Settings > Power Management, set a charge limit and check that "
                         "charging stops there.",
    "fingerprint": "Enrol a finger in System Settings > Users and unlock the screen with it.",
    "card_reader": "Insert an SD card: it should appear in Dolphin, readable and writable.",
    "usb_c_dock": "Connect a USB-C or Thunderbolt dock: charging, its screens, USB and network.",
    "firmware_updates": "Run: fwupdmgr get-devices (and fwupdmgr get-updates) and check that the "
                        "computer's firmware is listed.",
    "secure_boot": "Secure Boot should be on in the firmware settings, and Linbox OS should boot.",
    "tpm": "Check that a TPM is found (it is used for disk encryption keys, later).",
}


# --- what this computer has -------------------------------------------------

def read(env, p):
    return hardware.read(env, p)


def pci_device(d):
    return "%s %s" % (d["id"], d["driver"]) if d["driver"] else d["id"]


def usb_device(d):
    return "USB %s%s" % (d["id"], " " + ",".join(d["drivers"]) if d["drivers"] else "")


def describe(d):
    if "slot" in d:
        return "%s [%s]%s" % (d["name"] or "class " + d["class"], d["id"],
                              ", driver " + d["driver"] if d["driver"] else ", no driver")
    return "%s [USB %s]%s" % (d["name"] or "unnamed device", d["id"],
                              ", driver " + ", ".join(d["drivers"]) if d["drivers"] else ", no driver")


def gpus(info):
    """(integrated, discrete) PCI GPUs: Intel ones are integrated, NVIDIA ones discrete, and an AMD
    one is integrated unless there is an Intel GPU too."""
    found = [d for d in info["pci"] if d["class"] in GPU_CLASSES]
    has_intel = any(d["id"].startswith("8086:") for d in found)
    integrated, discrete = [], []
    for d in found:
        v = d["id"][:4]
        (discrete if v == "10de" or (v == "1002" and has_intel) else integrated).append(d)
    return integrated, discrete


def net_interfaces(env):
    """[(name, wireless, driver)] for network interfaces backed by a device."""
    out = []
    for d in env.glob("/sys/class/net", "*"):
        base = "/sys/class/net/" + d.name
        if not env.exists(base + "/device"):
            continue
        wireless = env.exists(base + "/wireless") or env.exists(base + "/phy80211")
        out.append((d.name, wireless, hardware.link_name(env, base + "/device/driver")))
    return out


def input_names(env):
    return re.findall(r'(?m)^N: Name="(.*)"$', env.read_text("/proc/bus/input/devices") or "")


def connectors(env, kinds):
    """DRM connectors of these kinds (eDP, HDMI-A, DP, ...), with their status."""
    out = []
    for d in env.glob("/sys/class/drm", "card*-*"):
        kind = d.name.split("-", 1)[1].rsplit("-", 1)[0]
        if kind in kinds:
            out.append("%s (%s)" % (d.name.split("-", 1)[1],
                                    read(env, "/sys/class/drm/%s/status" % d.name) or "unknown"))
    return out


def names_in(env, directory, pattern="*"):
    return [p.name for p in env.glob(directory, pattern)]


def detect(env, info):
    """{component: (found, device, facts)}: found is True, False (nothing seen) or None (cannot tell)."""
    integrated, discrete = gpus(info)
    nets = net_interfaces(env)
    inputs = input_names(env)
    usb = info["usb"]
    cards = env.read_text("/proc/asound/cards") or ""
    sound = re.findall(r"(?m)^\s*\d+\s+\[[^\]]*\]:\s*(.+)$", cards)
    r = {}

    def add(comp, found, device=None, facts=()):
        r[comp] = (found, device, list(facts))

    scaling = read(env, "/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver")
    ncpu = len(names_in(env, "/sys/devices/system/cpu", "cpu[0-9]*"))
    add("cpu", True, info["cpu"], [x for x in (info["cpu"], "%d logical CPUs" % ncpu if ncpu else None,
                                               "frequency driver " + scaling if scaling else
                                               "no CPU frequency driver") if x])
    for comp, devs in (("gpu_integrated", integrated), ("gpu_discrete", discrete)):
        add(comp, bool(devs), pci_device(devs[0]) if devs else None, [describe(d) for d in devs])
    wifi = [n for n in nets if n[1]]
    wifi_pci = [d for d in info["pci"] if d["class"] == "0280"]
    add("wifi", bool(wifi or wifi_pci), pci_device(wifi_pci[0]) if wifi_pci else None,
        [describe(d) for d in wifi_pci] + ["interface %s%s" % (n, ", driver " + drv if drv else "")
                                           for n, _, drv in wifi])
    hci = names_in(env, "/sys/class/bluetooth", "hci*")
    bt_usb = [d for d in usb if "btusb" in d["drivers"]]
    add("bluetooth", bool(hci or bt_usb), usb_device(bt_usb[0]) if bt_usb else None,
        ["adapter " + h for h in hci] + [describe(d) for d in bt_usb])
    eth = [n for n in nets if not n[1]]
    eth_pci = [d for d in info["pci"] if d["class"] == "0200"]
    add("ethernet", bool(eth or eth_pci), pci_device(eth_pci[0]) if eth_pci else None,
        [describe(d) for d in eth_pci] + ["interface %s%s" % (n, ", driver " + drv if drv else "")
                                          for n, _, drv in eth if not eth_pci])
    cams = [read(env, "/sys/class/video4linux/%s/name" % v) or v
            for v in names_in(env, "/sys/class/video4linux", "video*")]
    uvc = [d for d in usb if "uvcvideo" in d["drivers"]]
    ipu = [d for d in info["pci"] if "IPU" in (d["name"] or "") or (d["driver"] or "").startswith("intel-ipu")
           or (d["driver"] or "").startswith("intel_ipu")]
    facts = [describe(d) for d in uvc + ipu] + ["video device: " + c for c in sorted(set(cams))]
    if ipu and not uvc:
        facts.append("an Intel IPU (MIPI) camera: it needs the IPU6 driver stack, which Debian 13 lacks")
    add("webcam", True if (uvc or ipu or cams) else False,
        usb_device(uvc[0]) if uvc else pci_device(ipu[0]) if ipu else None, facts)
    snd = ["sound card: " + s.strip() for s in sound]
    for comp in ("microphone", "speakers", "headphone_jack"):
        add(comp, bool(sound) or None, None, snd or ["no sound card found"])
    edp = connectors(env, ("eDP", "LVDS", "DSI"))
    add("display_internal", bool(edp) or None, None, ["connector " + c for c in edp])
    bl = names_in(env, "/sys/class/backlight")
    add("brightness", bool(bl) or None, None, ["backlight " + b for b in bl] or ["no backlight device"])
    hdmi = connectors(env, ("HDMI-A", "HDMI-B"))
    add("display_external_hdmi", bool(hdmi) or None, None, ["connector " + c for c in hdmi])
    dp = connectors(env, ("DP",))
    add("display_external_usbc", bool(dp) or None, None, ["connector " + c for c in dp])
    tp = [n for n in inputs if "touchpad" in n.lower()]
    add("touchpad", bool(tp) or None, None, ["input: " + n for n in tp])
    stick = [n for n in inputs if "trackpoint" in n.lower() or "pointing stick" in n.lower()]
    add("trackpoint", bool(stick), None, ["input: " + n for n in stick])
    keys = [n for n in inputs if re.search(r"(?i)hotkey|wmi|video bus|extra buttons", n)]
    add("keyboard_hotkeys", True, None, ["input: " + n for n in keys])
    kbd = names_in(env, "/sys/class/leds", "*kbd_backlight*")
    add("keyboard_backlight", bool(kbd) or None, None, ["LED " + k for k in kbd])
    mem_sleep = read(env, "/sys/power/mem_sleep")
    add("suspend_resume", bool(mem_sleep) or None, None,
        ["sleep modes: %s (the one in brackets is used; 'deep' is S3, 's2idle' is modern standby)"
         % mem_sleep] if mem_sleep else ["/sys/power/mem_sleep not found"])
    disk = read(env, "/sys/power/disk")
    swaps = (env.read_text("/proc/swaps") or "").strip().splitlines()[1:]
    add("hibernate", None, None, ["hibernation modes: " + (disk or "none"),
                                  "%d swap area(s)" % len(swaps)])
    bats = info["batteries"]
    add("battery", bool(bats), None, ["battery %s%s" % (b["name"], ", holds %d%% of its design capacity"
                                                         % b["health"] if b.get("health") is not None else "")
                                      for b in bats])
    th = [b["name"] for b in bats if env.exists("/sys/class/power_supply/%s/charge_control_end_threshold"
                                                % b["name"])]
    add("charge_thresholds", bool(th) if bats else False, None,
        ["%s has charge_control_end_threshold" % n for n in th] or ["no charge threshold control found"])
    fp = [d for d in usb if d["id"][:4] in FINGERPRINT_VENDORS or "fingerprint" in (d["name"] or "").lower()]
    add("fingerprint", True if fp else None, usb_device(fp[0]) if fp else None, [describe(d) for d in fp])
    cr = [d for d in info["pci"] + usb if "card reader" in (d["name"] or "").lower()
          or (d.get("driver") or "").startswith(("rtsx", "sdhci")) or any(x.startswith("rtsx") for x in
                                                                          d.get("drivers", []))]
    add("card_reader", True if cr else None, (pci_device(cr[0]) if "slot" in cr[0] else usb_device(cr[0]))
        if cr else None, [describe(d) for d in cr])
    typec = names_in(env, "/sys/class/typec", "port*")
    tbt = [n for n in names_in(env, "/sys/bus/thunderbolt/devices") if "-" in n and ":" not in n]
    add("usb_c_dock", bool(typec or tbt) or None, None,
        ["%d USB-C port(s) known to the kernel" % len(typec)] * bool(typec)
        + ["Thunderbolt/USB4 controller"] * bool(tbt))
    efi = env.exists("/sys/firmware/efi")
    fwupd = env.exists("/usr/bin/fwupdmgr")
    add("firmware_updates", None, None, ["UEFI firmware" if efi else "legacy BIOS boot",
                                         "fwupd is installed" if fwupd else "fwupd is not installed"])
    sb = doctor.check_secure_boot(env)
    add("secure_boot", efi or None, None, ["Secure Boot: " + sb.summary])
    tpm = names_in(env, "/sys/class/tpm", "tpm*")
    ver = read(env, "/sys/class/tpm/tpm0/tpm_version_major") if tpm else None
    add("tpm", bool(tpm), None, ["TPM %s" % ver if ver else "TPM device " + t for t in tpm[:1]])
    return r


# --- the model file -------------------------------------------------------

def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "unknown"


def empty_component():
    return {"status": "untested", "device": None, "notes": None, "workaround": None, "tests": []}


def new_model(env, info, vendor, name):
    dmi = info["dmi"]
    mem = re.search(r"(?m)^MemTotal:\s+(\d+) kB", env.read_text("/proc/meminfo") or "")
    nvme = env.glob("/sys/class/nvme", "nvme*")
    return {"schema": 1, "vendor": vendor, "model": name,
            "dmi": {k: dmi.get(k) for k in hardware.MATCH_KEYS}, "role": "community",
            "specs": {"cpu": info["cpu"] or "unknown",
                      "ram": "%d GB" % round(int(mem.group(1)) / 1024 / 1024) if mem else "unknown",
                      "storage": "NVMe SSD" if nvme else "unknown"},
            "components": {c: empty_component() for c in COMPONENTS}, "known_limitations": [],
            "quirks": []}


def from_db(record):
    """A model file's content from its database record (the record's "file" removed)."""
    m = {k: v for k, v in json.loads(json.dumps(record)).items() if k != "file"}
    m.setdefault("quirks", [])
    comps = m.setdefault("components", {})
    for c in COMPONENTS:
        comps.setdefault(c, empty_component())
    return m


def q(v):
    """A YAML scalar: null, or a double-quoted string (JSON strings are valid YAML)."""
    return "null" if v is None else json.dumps(v, ensure_ascii=False)


def to_yaml(m):
    out = ["# Written by linbox hardware test. Schema: hardware/compatibility/schema.md",
           "schema: 1", "vendor: " + q(m["vendor"]), "model: " + q(m["model"]), "dmi:"]
    out += ["  %s: %s" % (k, q(m["dmi"].get(k))) for k in hardware.MATCH_KEYS]
    out += ["role: " + m["role"], "specs:" if m["specs"] else "specs: {}"]
    out += ["  %s: %s" % (k, q(v)) for k, v in m["specs"].items()]
    out.append("components:")
    for name in COMPONENTS:
        c = m["components"][name]
        out += ["  %s:" % name, "    status: " + c["status"]]
        out += ["    %s: %s" % (k, q(c[k])) for k in ("device", "notes", "workaround")]
        if not c["tests"]:
            out.append("    tests: []")
            continue
        out.append("    tests:")
        for t in c["tests"]:
            out.append("      - date: %s" % t["date"])  # unquoted: a YAML date
            out += ["        %s: %s" % (k, q(t[k])) for k in ("build", "kernel", "tester", "report")]
    lims = m["known_limitations"]
    out.append("known_limitations:" if lims else "known_limitations: []")
    out += ["  - " + q(x) for x in lims]
    out.append("quirks:" if m["quirks"] else "quirks: []")
    for x in m["quirks"]:
        out.append("  - component: " + q(x.get("component")))
        out += ["    %s: %s" % (k, q(x.get(k))) for k in ("type", "value", "reason")]
    return "\n".join(out) + "\n"


def build_id(env):
    b = sysinfo.build_info(env) or {}
    if b.get("build_id"):
        return str(b["build_id"])
    desc = " ".join(str(b[k]) for k in ("version", "stage") if b.get(k))
    return desc or "not a Linbox OS image"


# --- the conversation -------------------------------------------------------

class Stop(Exception):
    pass


def asker(env):
    def ask(prompt):
        a = env.ask_line(prompt)
        if a is None:
            raise Stop
        return a.strip()
    return ask


def ask_text(ask, prompt, default=None, required=False):
    while True:
        a = ask("%s%s: " % (prompt, " [%s]" % default if default else ""))
        if a:
            return a
        if default:
            return default
        if not required:
            return None


def choose_model(ask, out, info, models, matched):
    if matched:
        out("This computer is in the database: %s %s (%s)." % (matched["vendor"], matched["model"],
                                                                 matched["file"]))
        return matched
    loose = [m for m in models if not m["dmi"].get("product_name")]
    out("This computer (%s) is not in the database." % hardware.computer_name(info["dmi"]))
    if not loose:
        return None
    out("These models have no DMI identifiers yet. Is it one of them?")
    for i, m in enumerate(loose, 1):
        out("  %d. %s %s (%s)" % (i, m["vendor"], m["model"], m["file"]))
    while True:
        a = ask("Number, or Enter for a new model: ")
        if not a:
            return None
        if a.isdigit() and 1 <= int(a) <= len(loose):
            return loose[int(a) - 1]


def ask_component(ask, old):
    # Enter skips: nothing found can also mean a device without a driver, so it is never
    # taken to mean "not present".
    while True:
        a = (ask("  Result: [w]orks, [a] works with a workaround, [p]artial, [b]roken, [n]ot present, "
                 "[s]kip, [q]uit and save [s]: ") or "s").lower()[:1]
        if a == "q":
            return "quit", None, None
        if a in ANSWERS:
            break
    status = ANSWERS[a]
    if status is None:
        return None, None, None
    # Notes about what did not work are stale once it works.
    notes = None if status == "works" and old.get("status") in ("partial", "broken") else old.get("notes")
    workaround = old.get("workaround") if status == "works-with-workaround" else None
    if status == "works-with-workaround":
        workaround = ask_text(ask, "  Workaround (what makes it work)", workaround, required=True)
    if status in ("partial", "broken", "works-with-workaround"):
        notes = ask_text(ask, "  Notes (what does not work)" if status != "works-with-workaround" else
                         "  Notes (Enter for none)", notes, required=status == "partial")
    return status, notes, workaround


def run(env, output_dir=None, out=print):
    if not env.interactive():
        out("linbox hardware test asks questions: run it in a terminal.")
        return EXIT_STOPPED
    ask = asker(env)
    out("Linbox hardware test")
    out("It goes through %d components. For each one it shows what it found, says what to try, and"
        % len(COMPONENTS))
    out("asks you for the result. It changes nothing on this computer. Ctrl+C stops without saving;")
    out("'q' at a result stops and saves what you answered.")
    if not env.is_root():
        out("Run it with sudo to include the firmware errors from the kernel log.")
    out("")
    info = hardware.collect(env)
    state, models = hardware.load_db(env)
    if state != "ok":
        out("The hardware database is %s; starting a new model file." % state)
    record = choose_model(ask, out, info, models, hardware.match(models, info["dmi"]))
    try:
        if record:
            m = from_db(record)
            if not m["dmi"].get("product_name"):
                m["dmi"] = {k: info["dmi"].get(k) for k in hardware.MATCH_KEYS}
        else:
            vendor = ask_text(ask, "Vendor", info["dmi"].get("sys_vendor"), required=True)
            name = ask_text(ask, "Model", info["dmi"].get("product_name"), required=True)
            m = new_model(env, info, vendor, name)
        path = "models/%s/%s.yaml" % (slug(m["vendor"]), slug(m["model"])) if not record \
            else record["file"]
        out("Your name or GitHub handle goes in each test entry, and the model file is public.")
        tester = ask_text(ask, "Tester", required=True)
        found = detect(env, info)
        today = time.strftime("%Y-%m-%d", time.localtime(env.now()))
        report_path = "%s/%s-%s.txt" % (REPORTS, path[len("models/"):-len(".yaml")], today)
        test = {"date": today, "build": build_id(env), "kernel": env.kernel(), "tester": tester,
                "report": report_path}
        answers = []
        for n, comp in enumerate(COMPONENTS, 1):
            old = m["components"][comp]
            have, device, facts = found[comp]
            out("")
            out("[%d/%d] %s (now: %s)" % (n, len(COMPONENTS), comp, old["status"]))
            if have is False:
                facts = facts + ["nothing (no device, or one without a driver)"]
            for f in facts or ["nothing it can check"]:
                out("  Found: " + f)
            out("  Try:   " + TRY[comp])
            status, notes, workaround = ask_component(ask, old)
            if status == "quit":
                break
            if status is None:
                answers.append((comp, "skipped", facts, None, None))
                continue
            c = m["components"][comp]
            c.update(status=status, notes=notes, workaround=workaround)
            if device and status != "not-present":
                c["device"] = device
            if status in TESTED:
                c["tests"] = list(c["tests"]) + [dict(test)]
            answers.append((comp, status, facts, notes, workaround))
        out("")
        while True:
            lim = ask_text(ask, "A known limitation to add (one line; Enter when done)")
            if not lim:
                break
            m["known_limitations"].append(lim)
    except (Stop, KeyboardInterrupt, EOFError):
        out("")
        out("Stopped; nothing was saved.")
        return EXIT_STOPPED
    return save(env, info, state, models, m, path, report_path, answers, test, output_dir, out)


def report_text(env, info, state, models, m, path, answers, test):
    lines = ["Model file: hardware/compatibility/" + path,
             "Tester: %s, %s, build %s, kernel %s" % (test["tester"], test["date"], test["build"],
                                                     test["kernel"]), "", "Results:"]
    for comp, status, facts, notes, workaround in answers:
        lines.append("  %-22s %s" % (comp, status))
        lines += ["      found: " + f for f in facts]
        if workaround:
            lines.append("      workaround: " + workaround)
        if notes:
            lines.append("      notes: " + notes)
    untouched = [c for c in COMPONENTS if c not in {a[0] for a in answers}]
    if untouched:
        lines.append("  Not asked (stopped early): " + ", ".join(untouched))
    body = "\n".join(lines) + "\n\n" + hardware.render(info, state, models, hardware.match(models, info["dmi"]))
    text = support.header(env, "Linbox hardware test report") + "\n\n" + body + "\n"
    return support.redact(text, support.known_secrets(env))


def save(env, info, state, models, m, path, report_path, answers, test, output_dir, out):
    text = report_text(env, info, state, models, m, path, answers, test)
    base = slug(m["vendor"]) + "-" + slug(m["model"])
    rpath = support.save(env, text, "linbox-hardware-test-" + base, None, out, directory=output_dir)
    if not rpath:
        return 1
    ypath = support.save(env, to_yaml(m), "linbox-model-" + base, None, out, ext=".yaml",
                         directory=output_dir)
    if not ypath:
        return 1
    tested = sum(1 for a in answers if a[1] in TESTED)
    out("Saved %d result(s):" % tested)
    out("  the model file:  %s" % ypath)
    out("  the test report: %s (personal details replaced)" % rpath)
    out("For a pull request to the Linbox OS repository, copy them to:")
    out("  hardware/compatibility/%s" % path)
    out("  %s" % report_path)
    out("then check them with: packages/linbox-hardware/hardware-db validate hardware/compatibility")
    out("Read both first: the model file has your name in it, and nothing was sent.")
    return 0
