#!/usr/bin/env python3
"""Check the Calamares configuration shipped by linbox-installer-config.

Usage: check-calamares-config.py ROOT CALAMARES_MODULES

ROOT is the unpacked linbox-installer-config package. CALAMARES_MODULES is a file
listing the module names the calamares package provides (one per line).
Prints one line per check and exits 1 on the first failure.
"""
import os
import sys

import yaml

root, modules_file = sys.argv[1], sys.argv[2]
etc = os.path.join(root, "etc/calamares")
calamares_modules = set(open(modules_file).read().split())


def fail(msg):
    print("[FAIL] " + msg, file=sys.stderr)
    sys.exit(1)


def ok(msg):
    print("    " + msg)


def load(rel):
    path = os.path.join(etc, rel)
    if not os.path.isfile(path):
        fail("missing /etc/calamares/" + rel)
    try:
        with open(path) as f:
            return yaml.safe_load(f)
    except yaml.YAMLError as e:
        fail("/etc/calamares/%s is not valid YAML: %s" % (rel, e))


# Every config file parses.
confs = ["settings.conf", "branding/linbox/branding.desc"] + [
    "modules/" + n for n in sorted(os.listdir(os.path.join(etc, "modules")))]
for rel in confs:
    load(rel)
ok("%d configuration files are valid YAML" % len(confs))

# Every step in the sequence is a module Calamares has, or an instance we define.
settings = load("settings.conf")
instances = {}
for inst in settings.get("instances") or []:
    if inst["module"] not in calamares_modules:
        fail("instance %s uses unknown module %s" % (inst["id"], inst["module"]))
    if not os.path.isfile(os.path.join(etc, "modules", inst["config"])):
        fail("instance %s: missing modules/%s" % (inst["id"], inst["config"]))
    instances["%s@%s" % (inst["module"], inst["id"])] = inst
steps = [s for phase in settings["sequence"] for steps in phase.values() for s in steps]
for step in steps:
    if "@" in step:
        if step not in instances:
            fail("sequence step %s has no instance" % step)
    elif step not in calamares_modules:
        fail("sequence step %s is not a Calamares module" % step)
ok("all %d sequence steps exist (%d Linbox helper steps)" % (len(steps), len(instances)))

# Helper steps run helpers this package ships, as programs.
for key, inst in instances.items():
    conf = load("modules/" + inst["config"])
    if not conf.get("dontChroot"):
        fail(key + ": helpers run from the live system (dontChroot: true)")
    for cmd in conf["script"]:
        prog = cmd.split()[0]
        path = os.path.join(root, prog.lstrip("/"))
        if not prog.startswith("/usr/lib/linbox/installer/") or not os.access(path, os.X_OK):
            fail("%s runs %s, which is not an executable helper in the package" % (key, prog))
        if "${ROOT}" not in cmd:
            fail(key + ": helper is not given the target root")
ok("helper steps run executable helpers from /usr/lib/linbox/installer with ${ROOT}")

# Secure Boot: Debian's signed GRUB only works from /EFI/debian.
boot = load("modules/bootloader.conf")
if boot.get("efiBootloaderId") != "debian" or boot.get("efiBootLoader") != "grub":
    fail("bootloader.conf must use grub with efiBootloaderId: debian, has %r" % boot)
if load("modules/grubcfg.conf").get("keep_distributor") is not True:
    fail("grubcfg.conf must keep GRUB_DISTRIBUTOR (keep_distributor: true)")
ok("GRUB goes to /EFI/debian and GRUB_DISTRIBUTOR is left alone")

part = load("modules/partition.conf")
want = {"userSwapChoices": ["none", "file"], "initialSwapChoice": "none",
        "defaultFileSystemType": "ext4", "availableFileSystemTypes": ["ext4"]}
for k, v in want.items():
    if part.get(k) != v:
        fail("partition.conf %s is %r, expected %r" % (k, part.get(k), v))
ok("partitioning: ext4, swap none (default) or a swap file")

# Calamares 3.3 reads mount options from mount.conf (the mount module passes them to
# fstab); a mountOptions key in fstab.conf is ignored.
if "mountOptions" in load("modules/fstab.conf"):
    fail("fstab.conf has mountOptions, which Calamares 3.3 ignores: set them in mount.conf")
opts = {o.get("filesystem"): o for o in load("modules/mount.conf").get("mountOptions", [])}
if opts.get("default", {}).get("options") != ["defaults", "noatime"]:
    fail("mount.conf default mount options are %r, expected defaults,noatime" % opts.get("default"))
if any("discard" in o.get(k, []) for o in opts.values() for k in ("options", "ssdOptions", "hddOptions")):
    fail("mount.conf adds discard: Debian's fstrim.timer trims instead")
ok("mount options: defaults,noatime from mount.conf, no discard")

removed = load("modules/packages.conf")["operations"][0]["remove"]
for pkg in ("live-boot", "live-config", "calamares", "linbox-installer-config"):
    if pkg not in removed:
        fail("packages.conf does not remove %s from the installed system" % pkg)
ok("the installed system loses the live and installer packages")

brand = load("branding/linbox/branding.desc")
if settings.get("branding") != "linbox" or brand.get("componentName") != "linbox":
    fail("branding is not linbox")
if "uploadServer" in brand:
    fail("branding.desc must not upload installer logs (no telemetry without consent)")
for key in ("productLogo", "productIcon", "productWelcome"):
    if not os.path.isfile(os.path.join(etc, "branding/linbox", brand["images"][key])):
        fail("branding image %s missing" % key)
if not os.path.isfile(os.path.join(etc, "branding/linbox", brand["slideshow"])):
    fail("slideshow missing")
if brand["strings"]["productName"] != "Linbox OS":
    fail("productName is %r" % brand["strings"]["productName"])
ok("branding: Linbox OS, images and slideshow present, no log upload")
