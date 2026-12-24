#!/usr/bin/env python3
"""Install Linbox OS from the live ISO with Calamares, then boot the installed system.

Everything runs in QEMU with UEFI Secure Boot enforced (Microsoft keys enrolled), on
a blank 32 GB disk. The installer is the real one: it is started from the live
session's "Install Linbox OS" entry (KRunner), with the shipped configuration, and
driven with the keyboard. Only these test-only changes are made:

  * before the installer starts, the live system's /etc/calamares gets two presets:
    "Erase disk" is pre-selected, and the user's full name and login name are fixed
    (the host name and password are typed on the Users page);
  * after the install, before the installer's own restart, a serial getty is enabled
    on the installed disk, so this test can log in on the serial console.

The VM's network cable is unplugged (QEMU set_link) from before the installer starts
until the installed system has booted: the install must work offline, with the boot
loader packages from the pool on the ISO.

Checks on the installed system (milestone M2 exit):
  * it boots from the disk with Secure Boot enforced, through \\EFI\\debian\\shimx64.efi,
    and the boot menu says "Linbox OS GNU/Linux"
  * the OS is Linbox OS; host name and user as entered; the user can use sudo
  * no live, installer or Xorg packages are installed
  * /etc/fstab: ext4 with noatime, no discard; swap is zram only
  * APT: deb822 Debian sources with non-free-firmware, the Linbox source; apt update
    is clean and a full upgrade (simulated) removes nothing and downgrades nothing
  * linbox doctor reports no failures, and no systemd unit has failed
  * SDDM shows the Linbox login theme; logging in there starts Plasma on Wayland
Screenshots of each installer page, the login screen and the desktop are saved.

Usage: install-test.py ISO OUTDIR [--tcg] [--keep-disk]
  --keep-disk keeps OUTDIR/disk.qcow2 and OUTDIR/OVMF_VARS.fd (its boot entry) for
  profiles-test.py, which runs on the installed system.
Requires: qemu-system-x86_64 with KVM, qemu-img, OVMF Secure Boot firmware.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vmlib import OVMF_CODE, OVMF_VARS, Monitor, Serial, find_first, start_qemu, stop_qemu  # noqa: E402

LIVE_USER, LIVE_PASS = "user", "live"  # live-config defaults
FULL_NAME, USER, HOST = "Linbox Test", "test", "linbox-test"
PASSWORD = "lbx7test2q"  # passes Calamares' dictionary check
CAL_LOG = "/root/.cache/calamares/session.log"

# Test-only presets for the live system's Calamares configuration. One shell line:
# Serial.run wraps the command in echo markers.
PRESETS = " && ".join([
    r"sudo sed -i 's/^initialPartitioningChoice: .*/initialPartitioningChoice: erase/' "
    r"/etc/calamares/modules/partition.conf",
    r"""printf 'presets:\n    fullName:\n        value: "%s"\n        editable: false\n"""
    r"""    loginName:\n        value: "%s"\n        editable: false\n' """ % (FULL_NAME, USER)
    + "| sudo tee -a /etc/calamares/modules/users.conf >/dev/null",
    r"grep -h -c -e '^initialPartitioningChoice: erase' -e '^presets:' "
    r"/etc/calamares/modules/partition.conf /etc/calamares/modules/users.conf",
])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("iso")
    ap.add_argument("outdir")
    ap.add_argument("--ovmf-code", default=find_first(OVMF_CODE))
    ap.add_argument("--ovmf-vars", default=find_first(OVMF_VARS))
    ap.add_argument("--memory", default="6144")
    ap.add_argument("--tcg", action="store_true",
                    help="software emulation (no KVM); much slower, timeouts scaled x4")
    ap.add_argument("--keep-disk", action="store_true", help="keep the installed disk (for profiles-test.py)")
    args = ap.parse_args()

    out = os.path.abspath(args.outdir)
    os.makedirs(out, exist_ok=True)
    if not (args.ovmf_code and args.ovmf_vars):
        print("E: Secure Boot OVMF firmware not found", file=sys.stderr)
        return 2
    for name in os.listdir(out):  # screenshots of an earlier run
        if name.endswith(".png"):
            os.unlink(os.path.join(out, name))
    disk = os.path.join(out, "disk.qcow2")
    if os.path.exists(disk):
        os.unlink(disk)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", disk, "32G"], check=True)
    slow = 4 if args.tcg else 1
    qemu, serial_sock, mon_sock = start_qemu(
        out, ovmf_code=args.ovmf_code, ovmf_vars=args.ovmf_vars, memory=args.memory, tcg=args.tcg,
        drives=["-drive", f"file={disk},if=virtio,format=qcow2",
                "-drive", f"file={args.iso},media=cdrom,readonly=on"])
    results = {"checks": {}, "info": {}}

    def check(name, ok, detail=""):
        results["checks"][name] = {"ok": bool(ok), "detail": detail}
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}".rstrip(), flush=True)
        return ok

    def lines(text):
        return [ln.strip() for ln in text.strip().splitlines()]

    try:
        ser = Serial(serial_sock, os.path.join(out, "serial.log"))
        mon = Monitor(mon_sock)
        shots = iter(range(1, 100))

        def shot(name):
            mon.screenshot(os.path.join(out, "%02d-%s.png" % (next(shots), name)))

        # --- Live system -------------------------------------------------------------
        # The blank disk does not boot, so the firmware boots the ISO: Enter at its menu.
        for _ in range(24 * slow):
            time.sleep(5)
            if ser.wait_for(r"Linux version", 0.1):
                break
            mon.cmd("sendkey ret")
        if not check("live system boots", ser.login(LIVE_USER, LIVE_PASS, 900 * slow)):
            raise RuntimeError("no live login")
        ser.run("sudo dmesg --console-level emerg")
        # Wait for the Plasma session (SDDM autologin), then close the Welcome Center.
        for _ in range(60 * slow):
            rc, o = ser.run("pgrep -x plasmashell >/dev/null && echo up")
            if o == "up":
                break
            time.sleep(5)
        time.sleep(15)
        ser.run("pkill -f plasma-welcome || true")
        mon.cmd("set_link net0 off")  # install offline
        time.sleep(5)
        rc, o = ser.run("cat /sys/class/net/e*/carrier")
        check("network unplugged for the install", o.strip() == "0", o)
        rc, o = ser.run(PRESETS)
        if not check("test presets written", rc == 0 and o.split() == ["1", "1"], o.replace("\n", " ")):
            raise RuntimeError("presets not written")

        # --- Calamares ---------------------------------------------------------------
        # Start it as a user would: the "Install Linbox OS" entry, found with KRunner.
        mon.keys("alt-spc")
        time.sleep(3)
        mon.type("Install Linbox")
        time.sleep(4)
        mon.keys("ret")
        started = False
        for _ in range(30 * slow):
            rc, o = ser.run("pgrep -x calamares >/dev/null && echo running")
            if o == "running":
                started = True
                break
            time.sleep(2)
        if not check("installer starts from its menu entry", started):
            raise RuntimeError("Calamares did not start")
        time.sleep(15 * slow)
        shot("welcome")
        # Welcome, Location and Keyboard keep their defaults; Partitions has "Erase disk".
        for page in ("location", "keyboard", "partitions", "users"):
            mon.keys("alt-n")
            time.sleep(5 * slow)
            shot(page)
        # Users: Tab reaches the host name, then the password and its repetition.
        mon.keys("tab", "ctrl-a")
        mon.type(HOST)
        mon.keys("tab")
        mon.type(PASSWORD)
        mon.keys("tab")
        mon.type(PASSWORD)
        time.sleep(2)
        shot("users-filled")
        mon.keys("alt-n")
        time.sleep(5 * slow)
        shot("summary")
        mon.keys("alt-i")  # "Install": the shipped settings ask no further question
        time.sleep(10)
        shot("installing")

        outcome = None
        for _ in range(90 * slow):  # 30 minutes with KVM
            time.sleep(20)
            mon.keys("shift")  # keep the live session from blanking and locking
            rc, o = ser.run(f"sudo grep -o -m1 -E 'completion: (succeeded|failed)' {CAL_LOG} || true")
            if o.startswith("completion:"):
                outcome = o.split()[-1]
                break
        rc, log = ser.run(f"sudo cat {CAL_LOG}", timeout=120)
        with open(os.path.join(out, "calamares-session.log"), "w", encoding="utf-8") as f:
            f.write(log + "\n")
        rc, o = ser.run(f"sudo grep -E 'Starting job' {CAL_LOG} | tail -1")
        if not check("installation succeeds", outcome == "succeeded", "%s; last: %s" % (outcome, o[-80:])):
            shot("install-failed")
            raise RuntimeError("installation did not succeed")
        check("installer set the hardware clock (hwclock job)",
              'Running QList("hwclock"' in log and "Hwclock returned error" not in log and "Setting hwclock failed" not in log,
              "; ".join(ln.split("]: ", 1)[-1] for ln in log.splitlines() if "wclock" in ln)[:300])
        time.sleep(3)
        shot("finished")

        # Test-only: a getty on the serial port of the installed system.
        rc, o = ser.run(
            "root=$(lsblk -lnpo PATH,FSTYPE /dev/vda | awk '$2 == \"ext4\" {print $1}') && "
            "sudo mount \"$root\" /mnt && "
            "sudo ln -sf /usr/lib/systemd/system/serial-getty@.service "
            "/mnt/etc/systemd/system/getty.target.wants/serial-getty@ttyS0.service && "
            "sudo umount /mnt && echo enabled")
        check("serial getty enabled on the target (test only)", o.endswith("enabled"), o)

        # --- Installed system ----------------------------------------------------------
        pos = ser.mark()
        mon.keys("alt-d")  # "Done" with "Restart now" ticked: the installer reboots
        host = ser.login(USER, PASSWORD, 600 * slow, pos)
        greeter_up = time.time()  # SDDM starts with the getty
        mon.cmd("set_link net0 on")  # the checks below use the network
        if not check("installed system boots to a login", host == HOST, f"host {host}"):
            raise RuntimeError("installed system: no login")
        time.sleep(10)
        shot("login-screen")
        ser.run(f"echo {PASSWORD} | sudo -S -v 2>/dev/null; sudo dmesg --console-level emerg")
        for _ in range(12):  # NetworkManager reconnects after the cable is back
            rc, o = ser.run("nm-online -q -t 5 && echo online")
            if o == "online":
                break

        rc, o = ser.run(". /etc/os-release && echo \"$ID|$PRETTY_NAME\"; findmnt -no SOURCE,FSTYPE /; "
                        "findmnt -no SOURCE /run/live/medium 2>/dev/null || echo not-live")
        check("installed: Linbox OS from the disk", lines(o) == ["linbox|Linbox OS 1 (trixie)", "/dev/vda2 ext4",
                                                                   "not-live"], o.replace("\n", " | "))
        rc, o = ser.run("sudo dmesg | grep -o 'Secure boot enabled'; "
                        "cur=$(sudo efibootmgr | sed -n 's/^BootCurrent: //p'); "
                        "sudo efibootmgr -v | grep \"^Boot$cur\" | grep -o 'File(.*)'; "
                        "sudo grep -m1 -o \"^menuentry '[^']*'\" /boot/grub/grub.cfg")
        check("installed: Secure Boot through \\EFI\\debian, menu says Linbox OS",
              lines(o) == ["Secure boot enabled", "File(\\EFI\\debian\\shimx64.efi)",
                           "menuentry 'Linbox OS GNU/Linux'"], o.replace("\n", " | "))
        rc, o = ser.run("id -nG | tr ' ' '\\n' | grep -x sudo; sudo -n true && echo sudo-ok")
        check("installed: user can use sudo", lines(o) == ["sudo", "sudo-ok"], o.replace("\n", " | "))
        rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev} ${Package}\\n' live-boot live-config calamares "
                        "linbox-installer-config 'xserver-xorg*' 2>/dev/null | grep '^ii' || true")
        check("installed: no live, installer or Xorg packages", o == "", o)
        rc, o = ser.run("awk '!/^#/ && $2 == \"/\" {print $3, $4}' /etc/fstab; grep -c discard /etc/fstab; "
                        "awk 'NR > 1 {print $1}' /proc/swaps")
        check("installed: ext4 with noatime, no discard, zram swap only",
              lines(o) == ["ext4 defaults,noatime", "0", "/dev/zram0"], o.replace("\n", " | "))
        rc, o = ser.run("ls -1 /etc/apt/sources.list 2>/dev/null; ls -1 /etc/apt/sources.list.d; "
                        "grep -c '^Components: main non-free-firmware$' /etc/apt/sources.list.d/debian.sources")
        check("installed: deb822 Debian sources with non-free-firmware and the Linbox source",
              lines(o) == ["debian.sources", "linbox.sources", "2"], o.replace("\n", " | "))
        rc, o = ser.run("sudo apt-get update -q 2>&1 | grep -E '^[WE]:|apt.linbox.in' || true", timeout=300)
        check("installed: apt update clean", "apt.linbox.in" in o and not re.search(r"^[WE]:", o, re.M), o[:300])
        rc, o = ser.run("sudo apt-get -s full-upgrade 2>&1 | grep -E '^Remv|DOWNGRADED|^E:' || true", timeout=300)
        check("installed: full upgrade removes and downgrades nothing", o == "", o[:300])
        rc, o = ser.run("linbox doctor --json", timeout=180)
        try:
            doc = {c["check"]: c["status"] for c in json.loads(o)["checks"]}
        except (ValueError, KeyError, TypeError):
            doc = {}
        results["info"]["doctor"] = doc
        check("installed: linbox doctor reports no failures", rc == 0 and doc and "fail" not in doc.values(),
              json.dumps(doc))
        check("installed: doctor sees a complete system that can start",
              # "restart" may turn to warn: unattended-upgrades can install a kernel during the test.
              all(doc.get(k) == "ok" for k in ("dependencies", "boot", "security-updates")),
              json.dumps({k: doc.get(k) for k in ("dependencies", "boot", "restart", "security-updates")}))
        rc, o = ser.run("timedatectl show -p CanNTP -p NTP; systemctl is-active systemd-timesyncd; "
                        "sudo grep -c 'recovery mode' /boot/grub/grub.cfg")
        check("installed: the clock is synchronized by timesyncd; no recovery mode entries in GRUB",
              sorted(lines(o)) == ["0", "CanNTP=yes", "NTP=yes", "active"], o.replace("\n", " | "))
        rc, o = ser.run("timedatectl show -p NTPSynchronized --value")
        results["info"]["clock synchronized"] = o  # needs NTP through the runner's network
        rc, o = ser.run("systemctl --failed --no-legend --plain")
        check("installed: no failed units", o == "", o)
        # linbox support, with sudo (the system's log too): the report is the user's own and
        # holds no host name, full name or machine ID. The user name "test" is a common word,
        # so only /home/test is replaced.
        rc, o = ser.run("cd ~ && sudo linbox support && f=$(ls ~/linbox-support-*.txt) && stat -c '%U %a' $f && "
                        f"grep -c -F -e '{HOST}' -e '{FULL_NAME}' -e /home/{USER} -e \"$(cat /etc/machine-id)\" $f; "
                        "grep -c -e '^== Errors in the log, this boot$' -e '^== linbox doctor' $f", timeout=180)
        check("installed: sudo linbox support saves a private report without personal details",
              lines(o)[-3:] == [f"{USER} 600", "0", "2"], o.replace("\n", " | ")[-400:])
        ser.run("rm -f ~/linbox-support-*.txt")
        # linbox hardware in QEMU: the machine is not in the database, its virtio devices have
        # drivers, and the report (with sudo, so firmware errors are read) leaves out the host.
        rc, o = ser.run("linbox hardware --json", timeout=120)
        try:
            hw = json.loads(o)
        except ValueError:
            hw = {}
        pci = hw.get("computer", {}).get("pci", [])
        results["info"]["hardware"] = {"dmi": hw.get("computer", {}).get("dmi"), "database": hw.get("database"),
                                       "no driver": [d["id"] for d in pci if not d["driver"]]}
        check("installed: linbox hardware reads the database, and the virtio devices have drivers",
              hw.get("computer", {}).get("dmi", {}).get("sys_vendor") == "QEMU"
              and (hw.get("database") or {}).get("state") == "ok" and hw["database"]["match"] is None
              and any(d["id"].startswith("1af4:") and d["driver"] for d in pci), o[-400:])
        rc, o = ser.run("cd ~ && sudo linbox hardware --report && f=$(ls ~/linbox-hardware-*.txt) && "
                        f"stat -c '%U %a' $f && grep -c -F -e '{HOST}' -e \"$(cat /etc/machine-id)\" $f; "
                        "grep -c -e '^  sys_vendor: \"QEMU\"$' -e '^Firmware that failed to load:$' $f; "
                        "grep -c 'not checked' $f", timeout=180)
        check("installed: sudo linbox hardware --report saves a private report, without the host name",
              lines(o)[-4:] == [f"{USER} 600", "0", "2", "0"], o.replace("\n", " | ")[-400:])
        ser.run("rm -f ~/linbox-hardware-*.txt")
        # QEMU is not in the database: the installer's quirks step wrote no files.
        rc, o = ser.run("linbox hardware quirks; ls /etc/default/grub.d/linbox-hardware.cfg "
                        "/etc/modprobe.d/linbox-hardware.conf 2>/dev/null | wc -l", timeout=60)
        check("installed: no hardware quirks for a model not in the database, and no quirk files",
              "Hardware quirks: none" in o and lines(o)[-1:] == ["0"], o.replace("\n", " | ")[-300:])
        rc, o = ser.run("cmp /etc/motd /usr/share/linbox-branding/motd && echo motd-linbox; test -x /usr/sbin/hwclock && echo hwclock")
        check("installed: Linbox login message, hwclock present", lines(o) == ["motd-linbox", "hwclock"],
              o.replace("\n", " | "))
        # linbox-system: the boot unit and this login's user unit recorded their first
        # (baseline) migration run; an update would not be blocked; security updates only.
        rc, o = ser.run("systemctl show -p Result --value linbox-migrate.service; "
                        "systemctl --user show -p Result --value linbox-migrate-user.service; "
                        "test -e /var/lib/linbox/migrations/applied && echo system-state; "
                        "test -e ~/.local/state/linbox/migrations/applied && echo user-state; "
                        "linbox update --check --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"blocked\"])'; "
                        "apt-config dump Unattended-Upgrade::Origins-Pattern | grep -c 'Pattern:: .*label=Debian-Security'")
        check("installed: migrations ran at boot and login; update not blocked; security updates only",
              lines(o) == ["success", "success", "system-state", "user-state", "False", "2"], o.replace("\n", " | "))
        rc, o = ser.run("readlink -e /usr/share/sddm/themes/debian-theme")
        check("installed: SDDM uses the Linbox theme", o == "/usr/share/sddm/themes/linbox", o)
        # The login screen fades its controls after a minute without input, and only
        # then shows its logo (Breeze's Main.qml).
        time.sleep(max(0, greeter_up + 90 - time.time()))
        shot("login-screen-idle")

        # Log in on the SDDM login screen: the password field has focus.
        mon.keys("shift")
        time.sleep(2)
        mon.type(PASSWORD + "\n")
        session = ""
        for _ in range(24 * slow):
            time.sleep(5)
            rc, o = ser.run("for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do "
                            "loginctl show-session $s -p Name -p Type -p Service | paste -sd' '; done")
            if any(f"Name={USER}" in ln and "Service=sddm" in ln and "Type=wayland" in ln for ln in o.splitlines()):
                session = o
                break
        check("installed: SDDM login starts a Wayland session", session, session.replace("\n", " | "))
        rc, o = ser.run("pgrep -x kwin_wayland >/dev/null && echo kwin; pgrep -x Xorg || true")
        check("installed: kwin_wayland running, no Xorg", o == "kwin", o)
        time.sleep(10)
        shot("desktop")
    except Exception as e:  # noqa: BLE001 - report and fail
        check("test harness", False, repr(e))
    finally:
        if args.keep_disk:  # shut down cleanly: profiles-test.py boots this disk
            try:
                ser.send(f"echo {PASSWORD} | sudo -S poweroff\n")
                qemu.wait(180)
            except (NameError, OSError, subprocess.TimeoutExpired):
                pass
        stop_qemu(qemu)
        if os.path.exists(disk) and not args.keep_disk:
            os.unlink(disk)

    ok = all(c["ok"] for c in results["checks"].values())
    results["result"] = "pass" if ok else "fail"
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("RESULT:", results["result"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
