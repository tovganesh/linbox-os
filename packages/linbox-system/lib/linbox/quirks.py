"""`linbox hardware quirks`: the per-model fixes in the Linbox hardware database.

A model's record may list quirks: kernel parameters, modprobe options and packages, each
for a component it makes work (hardware/compatibility/schema.md). linbox writes the first
two into files of its own, never into the administrator's configuration:

  /etc/default/grub.d/linbox-hardware.cfg   adds the kernel parameters to GRUB's
  /etc/modprobe.d/linbox-hardware.conf      the modprobe options

and installs packages only when asked to (`linbox hardware quirks apply`, which asks).
The installer and linbox-hardware's updates apply the files (`apply --files-only`).
Removing the files undoes the quirks; `linbox hardware quirks off` does that and keeps them off.
"""
from . import hardware

GRUB_FILE = "/etc/default/grub.d/linbox-hardware.cfg"
MODPROBE_FILE = "/etc/modprobe.d/linbox-hardware.conf"
OFF = "/etc/linbox/hardware-quirks.off"
EXIT_FAILED, EXIT_STOPPED = 1, 4


def dmi(env):
    return {k: hardware.read(env, hardware.DMI + k) for k in hardware.MATCH_KEYS}


def lookup(env):
    """(state, model, quirks): the database state, the matched model or None, and its quirks."""
    state, models = hardware.load_db(env)
    model = hardware.match(models, dmi(env))
    quirks = [q for q in (model or {}).get("quirks") or [] if isinstance(q, dict)
              and q.get("type") in ("kernel_param", "modprobe", "package") and q.get("value")]
    return state, model, quirks


def file_texts(model, quirks):
    """{path: content, or None if the file should not exist}."""
    head = ["# Written by linbox hardware quirks for %s %s (%s in the Linbox hardware database)."
            % (model["vendor"], model["model"], model["file"]),
            "# Do not edit: linbox replaces it. 'sudo linbox hardware quirks off' turns the quirks off."] \
        if model else []
    params = [q["value"] for q in quirks if q["type"] == "kernel_param"]
    options = [q for q in quirks if q["type"] == "modprobe"]
    grub = "\n".join(head + ['GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT %s"'
                             % " ".join(params)]) + "\n" if params else None
    modprobe = "\n".join(head + sum((["# %s: %s" % (q["component"], q["reason"]), q["value"]]
                                     for q in options), [])) + "\n" if options else None
    return {GRUB_FILE: grub, MODPROBE_FILE: modprobe}


def installed(env, pkgs):
    """The packages of pkgs that are installed."""
    if not pkgs:
        return set()
    rc, out = env.run(["dpkg-query", "-W", "-f", "${Package}\t${db:Status-Abbrev}\n"] + list(pkgs))
    have = set()
    for line in out.splitlines() if rc is not None else []:
        name, _, st = line.partition("\t")
        if st.startswith("ii"):
            have.add(name)
    return have


def status(env):
    """What the quirks are and whether they are in place."""
    state, model, quirks = lookup(env)
    off = env.exists(OFF)
    want = file_texts(model, [] if off else quirks)
    files = {p: {"wanted": t is not None, "current": env.read_text(p) == t} for p, t in want.items()}
    pkgs = [q["value"] for q in quirks if q["type"] == "package"]
    have = installed(env, pkgs)
    rows = []
    for q in quirks:
        if q["type"] == "package":
            ok = q["value"] in have
        else:
            ok = not off and files[GRUB_FILE if q["type"] == "kernel_param" else MODPROBE_FILE]["current"]
        rows.append(dict(q, applied=ok))
    return {"database": state, "model": model["file"] if model else None,
            "name": "%s %s" % (model["vendor"], model["model"]) if model else None,
            "off": off, "quirks": rows,
            "files_pending": [p for p, f in files.items() if not f["current"]],
            "packages_missing": [p for p in pkgs if p not in have]}


def render(st):
    if st["database"] != "ok":
        return "Hardware quirks: the hardware database is %s (sudo apt install linbox-hardware)" % st["database"]
    if not st["model"]:
        return "Hardware quirks: none; this computer is not in the Linbox hardware database."
    if not st["quirks"]:
        return "Hardware quirks: none; %s (%s) needs none." % (st["name"], st["model"])
    lines = ["Hardware quirks for %s (%s)%s:" % (st["name"], st["model"],
                                                 ", turned off" if st["off"] else "")]
    for q in st["quirks"]:
        lines.append("  [%s] %-12s %s" % ("applied" if q["applied"] else "pending", q["type"], q["value"]))
        lines.append("            for %s: %s" % (q["component"], q["reason"]))
    if st["off"]:
        lines.append("They are off: sudo linbox hardware quirks on")
    elif st["files_pending"] or st["packages_missing"]:
        lines.append("To apply them: sudo linbox hardware quirks apply")
    return "\n".join(lines)


def rebuild(env, changed, out):
    """Regenerate the GRUB menu and the initramfs for the files that changed. True if all went well."""
    good = True
    if GRUB_FILE in changed:
        if env.exists("/boot/grub/grub.cfg") and env.exists("/usr/sbin/update-grub"):
            out("Updating the GRUB menu (the kernel parameters apply from the next start)...")
            good = env.run_live(["update-grub"]) == 0 and good
        else:
            out("No GRUB menu here to update.")
    if MODPROBE_FILE in changed:
        if env.exists("/usr/sbin/update-initramfs") and env.glob("/boot", "initrd.img-*"):
            out("Updating the initramfs (the module options apply from the next start)...")
            good = env.run_live(["update-initramfs", "-u"]) == 0 and good
        else:
            out("No initramfs here to update.")
    return good


def write_files(env, target, texts, out):
    """Make the files at target match texts. Returns the paths that changed."""
    changed = []
    for path, text in texts.items():
        current = target.read_text(path)
        if text is None:
            if current is not None:
                target.path(path).unlink()
                out("Removed %s" % path)
                changed.append(path)
        elif current != text:
            target.write_file(path, text.encode("utf-8"))
            out("Wrote %s" % path)
            changed.append(path)
    return changed


def apply(env, files_only=False, yes=False, target=None, out=print):
    """Bring the files in line with the database (and, unless files_only, install the packages,
    after asking). target: another root to write the files into (the installer's), read from env."""
    if not env.is_root():
        out("linbox hardware quirks apply must run as root (sudo)")
        return EXIT_STOPPED
    dest = target or env
    if dest.exists(OFF):
        out("Hardware quirks are turned off: sudo linbox hardware quirks on")
        return 0
    state, model, quirks = lookup(env)
    if state != "ok":
        out("The hardware database is %s; no quirks changed." % state)
        return 0
    changed = write_files(env, dest, file_texts(model, quirks), out)
    good = True
    if changed and target is None:
        good = rebuild(env, changed, out)
    if not model or not quirks:
        if not changed and not files_only:
            out(render(status(env)))
        return 0 if good else EXIT_FAILED
    if files_only:
        return 0 if good else EXIT_FAILED
    missing = [q for q in quirks if q["type"] == "package" and q["value"] not in installed(env, [q["value"]])]
    if missing:
        out("%s needs these packages:" % model["model"])
        for q in missing:
            out("  %s (for %s: %s)" % (q["value"], q["component"], q["reason"]))
        if not yes and env.ask("Install them? [y/N] ").strip().lower() not in ("y", "yes"):
            out("Not installed.")
            return EXIT_STOPPED
        rc = env.run_live(["apt-get", "install", "-y", "--no-install-recommends"] + [q["value"] for q in missing],
                          extra_env={"DEBIAN_FRONTEND": "noninteractive"})
        good = rc == 0 and good
        if rc != 0:
            out("apt-get failed (exit status %s); nothing else was changed." % rc)
    if good:
        out("The hardware quirks for %s are applied%s." % (model["model"], "; restart the computer"
                                                          if changed else ""))
    return 0 if good else EXIT_FAILED


def turn(env, on, out=print):
    if not env.is_root():
        out("linbox hardware quirks %s must run as root (sudo)" % ("on" if on else "off"))
        return EXIT_STOPPED
    if on:
        if env.exists(OFF):
            env.path(OFF).unlink()
        out("Hardware quirks are on.")
        return apply(env, out=out)
    env.write_file(OFF, b"# linbox hardware quirks off: no quirks are applied until 'linbox hardware quirks on'.\n")
    changed = write_files(env, env, {GRUB_FILE: None, MODPROBE_FILE: None}, out)
    good = rebuild(env, changed, out) if changed else True
    out("Hardware quirks are off%s. Packages a quirk installed stay installed."
        % ("; restart the computer" if changed else ""))
    return 0 if good else EXIT_FAILED
