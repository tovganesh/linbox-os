#!/usr/bin/env python3
"""Boot a Linbox OS live ISO in QEMU with UEFI Secure Boot and check the live session.

Checks (Milestones M1, M2):
  * firmware boots the ISO with Secure Boot enforced (kernel reports it)
  * the live system reaches a serial login and the live user can log in
  * the linbox-desktop meta-package is installed
  * the OS identifies as Linbox OS (linbox-base, decision D7)
  * `linbox version` and `linbox doctor` run, and doctor agrees with the system
    (failed units, memory, Secure Boot) and reaches the Linbox repository
  * zram swap is active as linbox-base configures it, and the fstrim timer is enabled
  * `apt update` against apt.linbox.in is clean
  * the installer is Linbox's Calamares config, with boot loader packages in the medium's pool
  * no Xorg server package is installed and no Xorg process runs
  * SDDM autologin starts a Plasma *Wayland* session (kwin_wayland running)

The Calamares install to disk is tested by install-test.py.

Usage: boot-test.py ISO OUTDIR [--ovmf-code F] [--ovmf-vars F]
Requires: qemu-system-x86_64 with KVM, OVMF Secure Boot firmware (Debian/Ubuntu "ovmf").
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vmlib import OVMF_CODE, OVMF_VARS, Monitor, Serial, find_first, start_qemu, stop_qemu  # noqa: E402

LIVE_USER, LIVE_PASS = "user", "live"  # live-config defaults


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("iso")
    ap.add_argument("outdir")
    ap.add_argument("--ovmf-code", default=find_first(OVMF_CODE))
    ap.add_argument("--ovmf-vars", default=find_first(OVMF_VARS))
    ap.add_argument("--memory", default="6144")
    ap.add_argument("--tcg", action="store_true",
                    help="software emulation (no KVM); much slower, timeouts scaled x4")
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)
    if not (args.ovmf_code and args.ovmf_vars):
        print("E: Secure Boot OVMF firmware not found", file=sys.stderr)
        return 2
    slow = 4 if args.tcg else 1
    qemu, serial_sock, mon_sock = start_qemu(
        args.outdir, ovmf_code=args.ovmf_code, ovmf_vars=args.ovmf_vars, memory=args.memory, tcg=args.tcg,
        drives=["-drive", f"file={args.iso},media=cdrom,readonly=on"])
    results = {"checks": {}, "info": {}}

    def check(name, ok, detail=""):
        results["checks"][name] = {"ok": bool(ok), "detail": detail}
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}".rstrip(), flush=True)

    try:
        ser = Serial(serial_sock, os.path.join(args.outdir, "serial.log"))
        mon = Monitor(mon_sock)

        # Press Enter at the boot menu until the kernel starts printing.
        for _ in range(24 * slow):
            time.sleep(5)
            if ser.wait_for(r"Linux version", 0.1):
                break
            mon.cmd("sendkey ret")
        check("kernel boots", ser.wait_for(r"Linux version", 120 * slow))

        sb = ser.wait_for(r"[Ss]ecure boot (enabled|disabled)", 120 * slow)
        check("secure boot enforced", sb and sb.group(1) == "enabled", sb.group(0) if sb else "no message")

        login = ser.wait_for(r"\S+ login: ", 900 * slow)
        check("serial login prompt", login)
        if not login:
            raise RuntimeError("no login prompt")
        ser.send(LIVE_USER + "\n")
        ser.wait_for(r"[Pp]assword:", 30)
        ser.send(LIVE_PASS + "\n")
        check("live user login", ser.wait_for(r"user@\S+:\S*\$ ", 60))
        ser.run("export TERM=dumb PAGER=cat SYSTEMD_PAGER=cat SYSTEMD_COLORS=0")
        # Keep further kernel messages off the console (they still reach dmesg).
        ser.run("sudo dmesg --console-level emerg")

        rc, out = ser.run("dpkg-query -W -f='${Package} ${Status}\\n' linbox-desktop")
        check("linbox-desktop installed", rc == 0 and "linbox-desktop install ok installed" in out, out)

        rc, out = ser.run("cat /usr/share/linbox/build-info.json")
        results["info"]["build_info"] = out
        try:
            build_id = json.loads(out).get("build_id")
        except ValueError:
            build_id = None

        # /etc/os-release must stay base-files' symlink: live-build replaces it with a copy
        # of Debian's file, which the 8000-linbox-os-release hook undoes.
        rc, out = ser.run(". /etc/os-release && echo \"$ID|$ID_LIKE|$VERSION_CODENAME|$(readlink /etc/os-release)|$PRETTY_NAME\"")
        check("os identity linbox", out.startswith("linbox|debian|trixie|../usr/lib/os-release|"), out)

        rc, out = ser.run("linbox version --json")
        try:
            ver = json.loads(out)
        except ValueError:
            ver = {}
        check("linbox version", rc == 0 and ver.get("id") == "linbox" and "linbox-base" in ver.get("packages", {})
              and (ver.get("build") or {}).get("build_id") == build_id,
              "build %s, channel %s" % ((ver.get("build") or {}).get("build_id"), ver.get("channel")))

        # linbox doctor must agree with what the system itself reports.
        rc, out = ser.run("linbox doctor --json", timeout=180)
        try:
            doc = {c["check"]: c for c in json.loads(out)["checks"]}
        except (ValueError, KeyError, TypeError):
            doc = {}
        results["info"]["doctor"] = {k: [v["status"], v["summary"]] for k, v in doc.items()}
        check("linbox doctor runs", rc in (0, 1) and len(doc) == 16, "rc=%s, %d checks" % (rc, len(doc)))
        if doc:
            check("doctor: no hardware quirks on a virtual machine",
                  doc.get("quirks", {}).get("status") == "skip", str(doc.get("quirks", {}).get("summary")))
            _, failed = ser.run("systemctl --failed --no-legend --plain | awk '{print $1}'")
            check("doctor: failed units accurate",
                  sorted(doc["failed-units"]["data"].get("failed", [])) == sorted(failed.split()),
                  "doctor %s, systemctl %s" % (doc["failed-units"]["data"].get("failed"), failed.split()))
            _, mem = ser.run("awk '/^MemTotal:/ {print $2 * 1024}' /proc/meminfo")
            check("doctor: memory accurate", str(doc["memory"]["data"].get("total")) == mem.strip(), mem.strip())
            check("doctor: zram reported", doc["memory"]["data"].get("zram") is True, doc["memory"]["summary"])
            check("doctor: secure boot enabled", doc["secure-boot"]["status"] == "ok",
                  doc["secure-boot"]["summary"])
            check("doctor: the live session has no startup or dependency problems",
                  doc["boot"]["status"] == "skip" and doc["dependencies"]["status"] == "ok"
                  and doc["restart"]["status"] == "ok",
                  "; ".join(doc[k]["summary"] for k in ("boot", "dependencies", "restart")))
            check("doctor: repository configured", doc["repository"]["status"] == "ok",
                  doc["repository"]["summary"])
            check("doctor: repository reachable", doc["network"]["status"] == "ok", doc["network"]["summary"])
            rc, out = ser.run("sudo apt-get update -q 2>&1 | grep -E 'linbox|^[WE]:' || true", timeout=300)
            check("apt update clean", "apt.linbox.in" in out and not re.search(r"^[WE]:", out, re.M), out[:300])
            # The in-image Linbox packages must be the published ones: nothing to downgrade.
            rc, out = ser.run("apt-get -s dist-upgrade 2>&1 | grep -E 'DOWNGRADED|^Inst linbox' || true")
            check("apt: no linbox downgrade", "DOWNGRADED" not in out, out[:300])

        # System defaults from linbox-base: zram swap (half the RAM, at most 8 GiB, zstd) and,
        # from Debian itself, the weekly fstrim timer.
        rc, out = ser.run("grep -c '^/dev/zram0 ' /proc/swaps; cat /sys/block/zram0/comp_algorithm"
                          " /sys/block/zram0/disksize; awk '/^MemTotal:/ {print $2}' /proc/meminfo")
        z = [ln.strip() for ln in out.splitlines()]
        try:
            want = min(int(z[3]) * 1024 // 2, 8 * 1024 ** 3)
            size_ok = abs(int(z[2]) - want) <= 2 * 1024 ** 2
        except (IndexError, ValueError):
            size_ok = False
        check("zram swap active", rc == 0 and size_ok and z[0] == "1" and "[zstd]" in z[1], out.replace("\n", " | "))
        rc, out = ser.run("systemctl is-enabled fstrim.timer")
        check("fstrim timer enabled", out.strip() == "enabled", out)

        # linbox-branding: Plasma's default wallpaper (DebianTheme), the login and GRUB
        # backgrounds resolve into the Linbox theme; /etc/issue is Linbox's.
        rc, out = ser.run("for f in /usr/share/wallpapers/DebianTheme /usr/share/images/desktop-base/login-background.svg "
                          "/usr/share/images/desktop-base/desktop-grub.png /etc/issue.net; do "
                          "t=$(readlink -e $f) && echo ${t#/usr/share/desktop-base/} || echo $f MISSING; done; cat /etc/issue.net")
        check("branding: linbox theme",
              [ln.strip() for ln in out.strip().splitlines()] == [
                  "linbox-theme/wallpaper", "linbox-theme/login/background.svg", "linbox-theme/grub/grub-4x3.png",
                  "/etc/issue.net.linbox", "Linbox OS"],
              out.replace("\n", " | "))

        rc, out = ser.run("cmp /etc/motd /usr/share/linbox-branding/motd && echo motd-linbox; test -x /usr/sbin/hwclock && echo hwclock")
        check("branding: Linbox login message; hwclock present",
              [ln.strip() for ln in out.strip().splitlines()] == ["motd-linbox", "hwclock"],
              out.replace("\n", " | "))
        # linbox-system: the boot unit and this login's user unit recorded their first run.
        rc, out = ser.run("systemctl show -p Result --value linbox-migrate.service; "
                          "systemctl --user show -p Result --value linbox-migrate-user.service; "
                          "test -e /var/lib/linbox/migrations/applied && echo system-state; "
                          "test -e ~/.local/state/linbox/migrations/applied && echo user-state")
        check("migrations ran at boot and at login",
              [ln.strip() for ln in out.strip().splitlines()] == ["success", "success", "system-state", "user-state"],
              out.replace("\n", " | "))

        # linbox-desktop-settings: SDDM's default theme (debian-theme) is Linbox's, and Plasma
        # reads the About logo and Konsole's default profile from the /etc/xdg defaults.
        rc, out = ser.run("readlink -e /usr/share/sddm/themes/debian-theme; "
                          "kreadconfig6 --file kcm-about-distrorc --group General --key LogoPath 2>/dev/null; "
                          "kreadconfig6 --file konsolerc --group 'Desktop Entry' --key DefaultProfile 2>/dev/null")
        check("desktop settings: sddm theme, about logo, konsole profile",
              [ln.strip() for ln in out.strip().splitlines()] == [
                  "/usr/share/sddm/themes/linbox", "linbox", "Linbox.profile"],
              out.replace("\n", " | "))

        # Installer: Linbox's Calamares settings, and the boot loader packages it installs
        # offline from the package pool on the live medium.
        rc, out = ser.run("grep -h '^branding:' /etc/calamares/settings.conf; "
                          "grep -h '^efiBootloaderId:' /etc/calamares/modules/bootloader.conf; "
                          "grep -h '^Name=' /usr/share/applications/linbox-install.desktop; "
                          "dpkg-query -W -f='${Status}' calamares-settings-debian 2>/dev/null | grep -c 'ok installed'")
        check("installer: linbox calamares settings",
              [ln.strip() for ln in out.strip().splitlines()] == ["branding: linbox", 'efiBootloaderId: "debian"', "Name=Install Linbox OS", "0"],
              out.replace("\n", " | "))
        rc, out = ser.run("m=/run/live/medium; grep -h '^Suite:' $m/dists/trixie/Release; for p in grub-efi-amd64 "
                          "grub-efi-amd64-signed shim-signed efibootmgr grub-pc cryptsetup-initramfs; do "
                          "[ -n \"$(find $m/pool -name \"${p}_*.deb\")\" ] && echo $p || echo $p MISSING; done")
        check("installer: boot loader pool on medium", out.startswith("Suite: trixie") and "MISSING" not in out,
              out.replace("\n", " | "))

        rc, out = ser.run("dpkg-query -W -f='${binary:Package} ${Status}\\n' 'xserver-xorg*' 'xorg' 2>/dev/null"
                          " | grep 'install ok installed' || true")
        check("no Xorg packages", out == "", out)

        # Wait for SDDM autologin into the Plasma Wayland session.
        session = ""
        for _ in range(36 * slow):
            rc, out = ser.run(
                "for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do "
                "loginctl show-session $s -p Name -p Type -p Service -p Class | paste -sd' '; done")
            # One line per session; property order is systemd's, not the -p order.
            if any("Name=user" in ln and "Service=sddm-autologin" in ln and "Type=wayland" in ln
                   for ln in out.splitlines()):
                session = out
                break
            time.sleep(5)
        check("plasma wayland session", session, session)

        rc, out = ser.run("pgrep -a kwin_wayland || true")
        check("kwin_wayland running", "kwin_wayland" in out, out[:200])
        rc, out = ser.run("pgrep -a -x Xorg || true")
        check("no Xorg process", out == "", out)
        rc, out = ser.run("pgrep -a Xwayland || true")
        results["info"]["xwayland"] = out
        rc, out = ser.run("sudo dmesg | grep -i 'secure boot' || true")
        results["info"]["dmesg_secureboot"] = out
        rc, out = ser.run("systemctl --failed --no-legend --plain || true")
        results["info"]["failed_units"] = out

        # Wake the display in case power management blanked it, then capture.
        mon.cmd("mouse_move 20 20")
        mon.cmd("sendkey shift")
        time.sleep(5)
        mon.cmd(f"screendump {os.path.join(args.outdir, 'screen.png')} -f png")
        time.sleep(2)
    except Exception as e:  # noqa: BLE001 - report and fail
        check("test harness", False, repr(e))
    finally:
        stop_qemu(qemu)

    ok = all(c["ok"] for c in results["checks"].values())
    results["result"] = "pass" if ok else "fail"
    with open(os.path.join(args.outdir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(json.dumps(results["info"], indent=2))
    print("RESULT:", results["result"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
