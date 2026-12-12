"""`linbox update`: apt update and full-upgrade, with checks before and after.

1. Pre-flight checks. A failure stops the update before anything changes:
   the Linbox repository is broken, dpkg reports broken packages, /, /var or /boot
   is nearly full, or the computer runs on a battery below BATTERY_MIN percent.
2. `apt-get update`; any download error stops the update.
3. A simulated `apt-get full-upgrade` gives the plan, which is shown.
   Packages are never removed without the user typing "yes": `--yes` alone does
   not approve removals (apt runs with --no-remove).
4. `apt-get full-upgrade`. With --yes, dpkg keeps locally changed configuration
   files (the new version is saved next to them as .dpkg-dist).
5. The dpkg database is checked, system migrations run, and a restart is suggested
   when a new kernel was installed.
Nothing is cleaned up automatically (no autoremove, no apt clean).
"""
import re

from . import doctor, migrate

BATTERY_MIN = 30
BLOCKING_MOUNTS = ("/", "/var", "/boot", "/boot/efi")
APT_ENV = {"LC_ALL": "C.UTF-8"}
NONINTERACTIVE = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
INST = re.compile(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+)")
REMV = re.compile(r"^Remv (\S+)(?: \[(\S+)\])?")
EXIT_FAILED, EXIT_STOPPED = 1, 4


def check_power(env):
    title = "Power"
    ac, batteries = False, []
    for d in env.glob("/sys/class/power_supply", "*"):
        def attr(name, d=d):
            try:
                return (d / name).read_text().strip()
            except OSError:
                return ""
        kind = attr("type")
        if kind in ("Mains", "USB", "USB_PD") and attr("online") == "1":
            ac = True
        elif kind == "Battery" and attr("scope") != "Device" and attr("capacity").isdigit():
            batteries.append(int(attr("capacity")))
    if not batteries:
        return doctor.Result("power", title, "skip", "no battery")
    level = min(batteries)
    data = {"on_ac": ac, "battery_percent": level}
    if ac:
        return doctor.Result("power", title, "ok", "on AC power (battery %d%%)" % level, data=data)
    if level < BATTERY_MIN:
        return doctor.Result("power", title, "fail", "on battery at %d%%" % level, data=data,
                             hint="Plug in the power cable: an update must not be cut off half-way")
    return doctor.Result("power", title, "warn", "on battery at %d%%" % level, data=data,
                         hint="Keep the power cable at hand")


def check_disk(env):
    """doctor's disk check, but only the mounts an update writes to can stop it."""
    r = doctor.check_disk(env)
    blocking = [mp for mp, d in r.data.items() if d["status"] == "fail" and mp in BLOCKING_MOUNTS]
    if r.status == "fail" and not blocking:
        r.status = "warn"
    return r


def preflight(env):
    return [doctor.check_repo(env), doctor.check_packages(env), check_disk(env), check_power(env)]


def parse_plan(text):
    plan = {"upgrade": [], "install": [], "remove": []}
    for line in text.splitlines():
        m = INST.match(line)
        if m:
            name, old, new = m.groups()
            if old:
                plan["upgrade"].append({"package": name, "from": old, "to": new})
            else:
                plan["install"].append({"package": name, "to": new})
            continue
        m = REMV.match(line)
        if m:
            plan["remove"].append({"package": m.group(1), "from": m.group(2)})
    return plan


def simulate(env, action=("full-upgrade",)):
    """What apt would do: (plan, None) or (None, apt's error output)."""
    rc, out = env.run(["apt-get", "-s", "-q", "-o", "APT::Get::Show-User-Simulation-Note=0",
                       *action], timeout=300)
    if rc != 0:
        return None, out
    return parse_plan(out), None


def plan_size(plan):
    return sum(len(v) for v in plan.values())


def render_plan(plan):
    lines = []
    for key, title in (("upgrade", "Upgrade"), ("install", "Install (new dependencies)"),
                       ("remove", "REMOVE")):
        if plan[key]:
            lines.append("%s: %d package(s)" % (title, len(plan[key])))
            for p in plan[key]:
                ver = ("%s -> %s" % (p["from"], p["to"])) if key == "upgrade" else p.get("to") or p.get("from") or ""
                lines.append("    %-36s %s" % (p["package"], ver))
    return "\n".join(lines) if lines else "Everything is up to date."


def render_checks(results):
    lines = []
    for r in results:
        lines.append("[%s] %-18s %s" % (doctor.LABEL[r.status], r.title, r.summary))
        if r.hint and r.status in ("warn", "fail"):
            lines.append("       -> %s" % r.hint)
    return "\n".join(lines)


def blocked(results):
    return [r for r in results if r.status == "fail"]


def needs_restart(env, plan):
    if env.exists("/run/reboot-required"):
        return True
    return any(p["package"].startswith("linux-image-") for p in plan["upgrade"] + plan["install"])


def check(env):
    """--check: read-only. Returns (results, plan, apt error, exit status)."""
    results = preflight(env)
    plan, err = simulate(env)
    return results, plan, err, EXIT_STOPPED if blocked(results) else 0


def report(results, plan, err):
    return {"linbox_update": 1, "preflight": [r.as_dict() for r in results],
            "blocked": bool(blocked(results)), "plan": plan, "plan_error": err}


def render_check(results, plan, err):
    lines = ["Linbox update: pre-flight checks (nothing is changed)", "", render_checks(results), ""]
    if plan is None:
        lines.append("apt cannot plan an upgrade:")
        lines += ["    " + ln for ln in (err or "").strip().splitlines()[-10:]]
    else:
        lines.append("Pending, from the package index as last downloaded:")
        lines.append(render_plan(plan))
    lines += ["", "An update would be blocked by the failed check(s) above." if blocked(results)
              else "Ready: run sudo linbox update"]
    return "\n".join(lines)


def run(env, yes=False, out=print):
    """Update the system. Returns the exit status."""
    if not env.is_root():
        out("linbox update must run as root: sudo linbox update")
        return EXIT_STOPPED
    results = preflight(env)
    out("Pre-flight checks")
    out(render_checks(results))
    if blocked(results):
        out("\nStopped before changing anything: fix the failed check(s) above.")
        return EXIT_STOPPED

    out("\nDownloading the package index (apt-get update)")
    rc = env.run_live(["apt-get", "-q", "--error-on=any", "update"], extra_env=APT_ENV)
    if rc != 0:
        out("\nStopped: apt-get update failed. No package was changed. See: linbox doctor")
        return EXIT_FAILED

    plan, err = simulate(env)
    if plan is None:
        out("\nStopped: apt cannot plan the upgrade. No package was changed.")
        out("\n".join("    " + ln for ln in err.strip().splitlines()[-10:]))
        return EXIT_FAILED
    out("")
    out(render_plan(plan))
    if plan_size(plan):
        removals = plan["remove"]
        if removals and yes:
            out("\nStopped: this update removes %d package(s), and --yes never approves removals.\n"
                "Run sudo linbox update without --yes to review and confirm them." % len(removals))
            return EXIT_STOPPED
        if not yes:
            if not env.interactive():
                out("\nStopped: not running in a terminal. Use --yes to upgrade without asking.")
                return EXIT_STOPPED
            if removals:
                answer = env.ask("\nThe packages marked REMOVE will be removed. Type 'yes' to continue: ")
                ok = answer.strip() == "yes"
            else:
                answer = env.ask("\nContinue? [y/N] ")
                ok = answer.strip().lower() in ("y", "yes")
            if not ok:
                out("Stopped. No package was changed.")
                return EXIT_STOPPED
        argv = ["apt-get", "-q", "-y"]
        extra = dict(APT_ENV)
        if yes:
            argv += NONINTERACTIVE
            extra["DEBIAN_FRONTEND"] = "noninteractive"
        if not removals:
            argv.append("--no-remove")
        out("\nUpgrading (apt-get full-upgrade)")
        rc = env.run_live(argv + ["full-upgrade"], extra_env=extra)
        if rc != 0:
            out("\nThe upgrade failed (apt-get exit status %s). Next steps:\n"
                "    sudo dpkg --configure -a\n    sudo linbox update\n    linbox doctor" % rc)
            return EXIT_FAILED

    status = EXIT_FAILED if blocked([doctor.check_packages(env)]) else 0
    if status:
        out("\ndpkg reports broken packages after the upgrade: run sudo dpkg --configure -a")
    out("\nRunning system migrations")
    ran, failed, skipped = migrate.run(env, "system", out=out)
    out("    %d run, %d failed, %d waiting" % (len(ran), len(failed), len(skipped)))
    if failed:
        status = EXIT_FAILED
    if plan_size(plan) and needs_restart(env, plan):
        out("\nRestart the computer to use the new kernel and libraries.")
    out("\nDone." if status == 0 else "\nFinished with problems; see above and run: linbox doctor")
    return status
