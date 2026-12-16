"""`linbox recovery`: what is wrong and how to repair it, and three repairs.

`linbox recovery` is read-only: doctor's checks plus two more (unmet dependencies and
what the computer needs to start), with the repair for each problem.

`linbox recovery fix WHAT` (as root) shows what it will do and asks first:
  packages    finish interrupted installs (dpkg --configure -a), then apt-get -f install.
              Packages are never removed without the user typing "yes"; --yes does not
              approve removals.
  boot        rebuild every kernel's initramfs and the GRUB menu. It does not touch
              Secure Boot, the EFI partition or the disk's partitions.
  repository  put back linbox.sources and the archive keyring from the packages' own
              copies (no network needed). Replaced files are kept in BACKUPS.
"""
import shutil
import time

from . import doctor, sysinfo, update

FIXES = ("packages", "boot", "repository")
GUIDE = "https://github.com/tovganesh/linbox-os/blob/main/docs/recovery.md"
BACKUPS = "/var/lib/linbox/recovery"
GRUB_CFG = "/boot/grub/grub.cfg"
SHIM = "/boot/efi/EFI/debian/shimx64.efi"
EXIT_FAILED, EXIT_STOPPED = 1, 4


# --- checks ------------------------------------------------------------------

def check_dependencies(env):
    title = "Package dependencies"
    if not env.exists("/var/lib/dpkg/status"):
        return doctor.Result("dependencies", title, "skip", "no package database")
    plan, err = update.simulate(env, ["install", "-f"])
    hint = "sudo linbox recovery fix packages"
    if plan is None:
        return doctor.Result("dependencies", title, "fail", "apt cannot work out the dependencies",
                             details=(err or "").strip().splitlines()[-5:], hint=hint)
    if update.plan_size(plan):
        return doctor.Result("dependencies", title, "fail", "some packages have unmet dependencies",
                             data={"plan": plan}, hint=hint)
    return doctor.Result("dependencies", title, "ok", "complete")


def kernels(env):
    """Installed kernels as [(version, has modules, has an initramfs)]."""
    rows = []
    for f in env.glob("/boot", "vmlinuz-*"):
        ver = f.name[len("vmlinuz-"):]
        rows.append((ver, env.exists("/usr/lib/modules/" + ver), env.exists("/boot/initrd.img-" + ver)))
    return rows


def check_boot(env):
    title = "Starting up"
    found = kernels(env)
    data = {"kernels": [k[0] for k in found]}
    if not found and not env.exists("/boot/grub"):
        return doctor.Result("boot", title, "skip", "no kernel or GRUB here (a container?)", data=data)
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
        return doctor.Result("boot", title, "fail", "; ".join(problems), data=data, hint=hint)
    return doctor.Result("boot", title, "ok", "%d kernel(s), with initramfs and GRUB menu" % len(found), data=data)


def run_all(env, offline=False):
    return doctor.run_all(env, offline) + [check_dependencies(env), check_boot(env)]


REPAIR = {"packages": "packages", "dependencies": "packages", "boot": "boot", "repository": "repository"}


def repair_for(result):
    """The fix for a problem ("packages", ...), or None if there is no automatic one."""
    fix = REPAIR.get(result.check)
    if fix is None or result.status not in ("warn", "fail"):
        return None
    if result.check == "packages" and result.status == "warn":
        return None  # held packages: the user's choice
    if result.check == "boot" and "linbox recovery" not in (result.hint or ""):
        return None
    return fix


def report(results):
    return {"linbox_recovery": 1, "summary": doctor.summary(results), "guide": GUIDE,
            "checks": [{**r.as_dict(), "fix": repair_for(r)} for r in results]}


def render(results):
    lines = ["Linbox recovery (nothing is changed)", ""]
    problems = [r for r in results if r.status in ("warn", "fail")]
    if not problems:
        lines.append("No problems found.")
    for r in problems:
        lines.append("[%s] %-20s %s" % (doctor.LABEL[r.status], r.title, r.summary))
        lines += ["       %s" % d for d in r.details]
        fix = repair_for(r)
        if fix:
            lines.append("       -> Repair: sudo linbox recovery fix %s" % fix)
        elif r.hint:
            lines.append("       -> %s" % r.hint)
    lines += ["", "Repairs (each shows what it will do, and asks first):",
              "    sudo linbox recovery fix packages     finish interrupted installs",
              "    sudo linbox recovery fix boot         rebuild the startup image and boot menu",
              "    sudo linbox recovery fix repository   restore the Linbox repository settings and key",
              "", "If the desktop or the computer does not start:", "    " + GUIDE]
    return "\n".join(lines)


# --- repairs -----------------------------------------------------------------

def confirm(env, yes, out, removals=0):
    """Whether to go on. Removing packages always needs the user to type "yes"."""
    if removals and yes:
        out("\nStopped: this removes %d package(s), and --yes never approves removals.\n"
            "Run it again without --yes to review and confirm them." % removals)
        return False
    if yes:
        return True
    if not env.interactive():
        out("\nStopped: not running in a terminal. Use --yes to go on without asking.")
        return False
    if removals:
        ok = env.ask("\nThe packages marked REMOVE will be removed. Type 'yes' to continue: ").strip() == "yes"
    else:
        ok = env.ask("\nContinue? [y/N] ").strip().lower() in ("y", "yes")
    if not ok:
        out("Stopped.")
    return ok


def preflight(env, out):
    """A nearly full disk or a low battery stops a repair before it starts."""
    blocked = update.blocked([update.check_disk(env), update.check_power(env)])
    if blocked:
        out(update.render_checks(blocked))
        out("\nStopped before changing anything: fix the failed check(s) above.")
    return not blocked


def interrupted(env):
    """What an interrupted install left: (dpkg --audit's report, dpkg's journal exists)."""
    rc, audit = env.run(["dpkg", "--audit"])
    return audit.strip() if rc is not None else "", bool(env.glob("/var/lib/dpkg/updates", "[0-9]*"))


def fix_packages(env, yes, out):
    if not preflight(env, out):
        return EXIT_STOPPED
    audit, journal = interrupted(env)
    apt_opts, extra = [], dict(update.APT_ENV)
    if yes:
        apt_opts, extra["DEBIAN_FRONTEND"] = update.NONINTERACTIVE, "noninteractive"
    changed = False
    if audit or journal:
        out("Interrupted or half-installed packages:")
        out("\n".join("    " + ln for ln in audit.splitlines()) or "    dpkg was interrupted")
        out("\nThis finishes setting them up (dpkg --configure -a); it removes nothing.")
        if not confirm(env, yes, out):
            return EXIT_STOPPED
        # --force-conf* as in update.NONINTERACTIVE, in dpkg's own spelling.
        force = [o.split("=", 1)[1] for o in apt_opts if o.startswith("Dpkg::")]
        # A failure here is not final: apt below can install what was missing.
        env.run_live(["dpkg", *force, "--configure", "-a"], extra_env=extra)
        changed = True

    plan, err = update.simulate(env, ["install", "-f"])
    if plan is None:
        out("\napt cannot plan a repair:")
        out("\n".join("    " + ln for ln in (err or "").strip().splitlines()[-10:]))
        out("See %s" % GUIDE)
        return EXIT_FAILED
    if update.plan_size(plan):
        out("\nTo complete the dependencies, apt needs to:")
        out(update.render_plan(plan))
        if not confirm(env, yes, out, removals=len(plan["remove"])):
            return EXIT_FAILED if changed else EXIT_STOPPED
        argv = ["apt-get", "-q", "-y", *apt_opts]
        if not plan["remove"]:
            argv.append("--no-remove")
        rc = env.run_live(argv + ["-f", "install"], extra_env=extra)
        if rc != 0:
            out("\nThe repair failed (apt-get exit status %s). See %s" % (rc, GUIDE))
            return EXIT_FAILED
        changed = True

    audit, journal = interrupted(env)
    dependencies = check_dependencies(env)
    if audit or journal or dependencies.status == "fail":
        out("\nSome packages are still broken:")
        out("\n".join("    " + ln for ln in audit.splitlines()) or "    " + dependencies.summary)
        out("See %s" % GUIDE)
        return EXIT_FAILED
    out("\nDone: the packages are consistent." if changed
        else "Nothing to repair: the packages are consistent.")
    return 0


def fix_boot(env, yes, out):
    if env.exists("/usr/lib/live/boot"):
        out("Stopped: this is the live session, not an installed system.\n"
            "To repair the installed system from here, see %s" % GUIDE)
        return EXIT_STOPPED
    found = kernels(env)
    usable = [(ver, initrd) for ver, modules, initrd in found if modules]
    if not usable:
        out("Stopped: no installed kernel found in /boot. See %s" % GUIDE)
        return EXIT_STOPPED
    if not preflight(env, out):
        return EXIT_STOPPED
    commands = [["update-initramfs", "-u" if initrd else "-c", "-k", ver] for ver, initrd in usable]
    commands.append(["update-grub"])
    out("This rebuilds the startup image (initramfs) of each kernel, and the GRUB menu:")
    for argv in commands:
        out("    " + " ".join(argv))
    for ver, modules, _ in found:
        if not modules:
            out("Left alone: kernel %s, its modules are not installed." % ver)
    if not confirm(env, yes, out):
        return EXIT_STOPPED
    for argv in commands:
        rc = env.run_live(argv)
        if rc != 0:
            out("\nStopped: %s failed (exit status %s). See %s" % (argv[0], rc, GUIDE))
            return EXIT_FAILED
    result = check_boot(env)
    if result.status == "fail":
        out("\nNot everything is repaired: %s. See %s" % (result.summary, GUIDE))
        return EXIT_FAILED
    out("\nDone: rebuilt for %d kernel(s). Restart the computer to use them." % len(usable))
    return 0


def repository_plan(env):
    """([(path, new content, why)], error). New files come from the packages' own copies."""
    key, source = env.read_bytes(sysinfo.KEYRING_COPY), env.read_text(sysinfo.SOURCES_COPY)
    if not key or not source:
        return None, ("The packages' own copies of the settings are missing. Reinstall them, or see\n"
                      "%s\n    sudo apt install --reinstall linbox-keyring linbox-repository" % GUIDE)
    writes = []
    if env.read_bytes(sysinfo.KEYRING) != key:
        writes.append((sysinfo.KEYRING, key, "the archive key, as the linbox-keyring package ships it"))
    st = sysinfo.linbox_source(env)
    signed_by = (st or {}).get("signed-by", "")
    usable = (st and sysinfo.channel(env)[0] != "unknown" and signed_by and "\n" not in signed_by
              and (signed_by == sysinfo.KEYRING or (env.read_text(signed_by) or "").strip()))
    if not usable:
        # Keep the channel, if the file still names one (even if it was turned off).
        for old in sysinfo.parse_deb822(env.read_text(sysinfo.LINBOX_SOURCES)):
            suite = old.get("suites", "").strip()
            if sysinfo.LINBOX_HOST in old.get("uris", "") and suite in sysinfo.CHANNELS:
                source = "".join("Suites: %s\n" % suite if ln.lower().startswith("suites:") else ln
                                 for ln in source.splitlines(keepends=True))
        writes.append((sysinfo.LINBOX_SOURCES, source.encode(), "the repository, turned on, as the "
                       "linbox-repository package ships it (your channel is kept)"))
    return writes, None


def backup(env, paths):
    """Copy the files that exist to a new directory under BACKUPS; its path, or None."""
    paths = [p for p in paths if env.exists(p)]
    if not paths:
        return None
    directory = "%s/%s" % (BACKUPS, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(env.now())))
    for p in paths:
        dest = env.path(directory + p)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(env.path(p), dest)
    return directory


def fix_repository(env, yes, out):
    writes, err = repository_plan(env)
    if writes is None:
        out(err)
        return EXIT_FAILED
    if writes:
        out("This restores:")
        for path, _, why in writes:
            out("    %s\n        %s" % (path, why))
        out("The files as they are now are kept in %s." % BACKUPS)
        if not confirm(env, yes, out):
            return EXIT_STOPPED
        try:
            saved = backup(env, [w[0] for w in writes])
            for path, content, _ in writes:
                env.write_file(path, content)
        except OSError as e:
            out("\nStopped: %s" % e)
            return EXIT_FAILED
        if saved:
            out("Kept the replaced files in %s" % saved)
    result = doctor.check_repo(env)
    if result.status != "ok":
        out("\nThe repository is still not right: %s" % result.summary)
        return EXIT_FAILED
    out("\nChecking it (apt-get update, Linbox repository only)")
    rc = env.run_live(["apt-get", "-q", "--error-on=any", "-o", "Dir::Etc::sourcelist=" + sysinfo.LINBOX_SOURCES,
                       "-o", "Dir::Etc::sourceparts=-", "-o", "APT::Get::List-Cleanup=0", "update"],
                      extra_env=update.APT_ENV)
    if rc != 0:
        out("\nThe settings are in place, but the package index could not be downloaded.\n"
            "If the computer is offline, connect it and run: sudo apt update")
        return EXIT_FAILED
    out("\nDone: the Linbox repository works.")
    return 0


def fix(env, what, yes=False, out=print):
    if not env.is_root():
        out("This repair must run as root: sudo linbox recovery fix %s" % what)
        return EXIT_STOPPED
    return {"packages": fix_packages, "boot": fix_boot, "repository": fix_repository}[what](env, yes, out)
