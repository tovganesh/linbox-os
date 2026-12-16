#!/usr/bin/env python3
"""`linbox recovery` test: break an installed Linbox OS in each way it can repair, and
check that the repair works.

It boots a copy-on-write overlay of the disk that install-test.py --keep-disk left, in
QEMU/OVMF with Secure Boot enforced, so that disk does not change. With a test-only
sudoers entry on the serial console:

1. The fresh system: `linbox recovery` finds no failures and no repairs to make. An
   extra NVMe drive is healthy for `linbox doctor`, then reported when QEMU makes it
   warn that it is failing.
2. fix repository: linbox.sources is deleted and the archive keyring is overwritten.
   `linbox recovery` reports it, the fix restores both and keeps the overwritten file,
   and apt can download the Linbox index again.
3. fix packages: packages are unpacked but not configured, one of them without its
   dependencies. The fix completes them. Then a package with a dependency that does not
   exist is unpacked: the only repair is to remove it, and --yes must refuse.
4. fix boot, on the running system: the initramfs and grub.cfg are deleted. The fix puts
   them back, and the system restarts to a login.
5. fix boot, from the live USB (docs/recovery.md): the same files are deleted and the
   computer is switched off. The ISO is booted, the disk is mounted, and the fix runs in
   a chroot. Without the ISO, the system then boots to a login, with Secure Boot on.
6. Rescue mode, recorded and not checked: the state of the root account, and a screenshot
   of `systemctl rescue` (it cannot open a shell while the root account is locked).

Usage: recovery-test.py ISO DISK OVMF_VARS OUTDIR [--tcg]
  DISK and OVMF_VARS are install-test.py's OUTDIR/disk.qcow2 and OUTDIR/OVMF_VARS.fd.
Requires: qemu-system-x86_64 with KVM, qemu-img, OVMF Secure Boot firmware.
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vmlib import OVMF_CODE, OVMF_VARS, Monitor, Serial, find_first, start_qemu, stop_qemu  # noqa: E402

LIVE_USER, LIVE_PASS = "user", "live"  # live-config defaults
USER, PASSWORD = "test", "lbx7test2q"  # as install-test.py made them
SUDOERS = "/etc/sudoers.d/zz-recovery-test"
SOURCES = "/etc/apt/sources.list.d/linbox.sources"
KEYRING = "/usr/share/keyrings/linbox-archive-keyring.asc"
BREAK_BOOT = "sudo rm -f /boot/initrd.img-* /boot/grub/grub.cfg && sync && ls /boot"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("iso")
    ap.add_argument("disk")
    ap.add_argument("ovmf_vars")
    ap.add_argument("outdir")
    ap.add_argument("--ovmf-code", default=find_first(OVMF_CODE))
    ap.add_argument("--live-ovmf-vars", default=find_first(OVMF_VARS))
    ap.add_argument("--memory", default="4096")
    ap.add_argument("--tcg", action="store_true",
                    help="software emulation (no KVM); much slower, timeouts scaled x4")
    args = ap.parse_args()

    out = os.path.abspath(args.outdir)
    os.makedirs(out, exist_ok=True)
    if not args.ovmf_code or not args.live_ovmf_vars:
        print("E: Secure Boot OVMF firmware not found", file=sys.stderr)
        return 2
    slow = 4 if args.tcg else 1
    overlay = os.path.join(out, "disk.qcow2")
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                    "-b", os.path.abspath(args.disk), overlay], check=True)
    nvme = os.path.join(out, "nvme.img")
    with open(nvme, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    results = {"checks": {}, "info": {}}
    qemu = ser = None

    def check(name, ok, detail=""):
        results["checks"][name] = {"ok": bool(ok), "detail": detail}
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}".rstrip(), flush=True)
        return ok

    def need(name, ok, detail=""):
        if not check(name, ok, detail):
            raise RuntimeError(name)

    def boot(stage, live=False):
        """Start the VM: from the ISO if LIVE, else from the disk. Returns the monitor."""
        nonlocal qemu, ser
        vars_file = args.live_ovmf_vars if live else args.ovmf_vars
        drives = ["-drive", f"if=none,id=hd,file={overlay},format=qcow2",
                  "-device", f"virtio-blk-pci,drive=hd,bootindex={2 if live else 1}"]
        if stage == "installed":  # for doctor's disk health check
            drives += ["-drive", f"if=none,id=nv,file={nvme},format=raw",
                       "-device", "nvme,id=nvme0,serial=lbxserial1,drive=nv"]
        if live:
            drives += ["-drive", f"if=none,id=cd,media=cdrom,readonly=on,file={args.iso}",
                       "-device", "ide-cd,drive=cd,bootindex=1"]
        qemu, serial_sock, mon_sock = start_qemu(out, ovmf_code=args.ovmf_code, ovmf_vars=vars_file,
                                                 memory=args.memory, tcg=args.tcg, drives=drives)
        ser = Serial(serial_sock, os.path.join(out, f"serial-{stage}.log"))
        return Monitor(mon_sock)

    def power_off():
        nonlocal qemu
        ser.send("sudo systemctl poweroff\n")
        try:
            qemu.wait(180 * slow)
            clean = True
        except subprocess.TimeoutExpired:
            clean = False
        stop_qemu(qemu)
        qemu = None
        return clean

    def login():
        """Log in on the installed system and make sudo usable."""
        pos = ser.mark()
        host = ser.login(USER, PASSWORD, 600 * slow, pos)
        if host:
            ser.run(f"echo {PASSWORD} | sudo -S -v 2>/dev/null; sudo dmesg --console-level emerg")
        return host

    def online():
        for _ in range(24):
            rc, o = ser.run("nm-online -q -t 5 && echo online")
            if o == "online":
                return True
        return False

    def recovery():
        """`linbox recovery --json` as root: (exit status, {check: (status, fix)})."""
        rc, o = ser.run("sudo linbox recovery --offline --json 2>/dev/null")
        try:
            return rc, {c["check"]: (c["status"], c["fix"]) for c in json.loads(o)["checks"]}
        except (ValueError, KeyError):
            return rc, {}

    def fix(what):
        rc, o = ser.run(f"sudo linbox recovery fix {what} --yes", timeout=600 * slow)
        return rc, o[-1500:]

    try:
        # --- 1. The fresh system ----------------------------------------------------
        mon = boot("installed")
        need("installed system boots to a login", login())
        rc, o = ser.run(f"echo '{USER} ALL=(ALL) NOPASSWD: ALL' | sudo tee {SUDOERS} >/dev/null && "
                        f"sudo chmod 440 {SUDOERS} && sudo -n true && echo ok")
        need("test-only sudoers entry", o == "ok", o)
        need("network is up", online())
        # systemd may still be starting units; wait so that failed ones are final.
        ser.run("timeout 200 systemctl is-system-running --wait", timeout=300 * slow)
        rc, st = recovery()
        check("a fresh system needs no repair", rc == 0 and st and not any(f for _, f in st.values()), json.dumps(st))
        rc, o = ser.run("linbox recovery --offline")
        check("linbox recovery runs as a user and names the guide", rc == 0 and "docs/recovery.md" in o, o[-400:])

        # doctor's disk health check, with a real NVMe drive whose warning QEMU can set.
        def disk_health(warning):
            mon.cmd(f"qom-set /machine/peripheral/nvme0 smart_critical_warning {warning}")
            ser.run("for d in $(busctl --system --list tree org.freedesktop.UDisks2 | grep /drives/.*NVMe); do "
                    "sudo busctl --system call org.freedesktop.UDisks2 $d org.freedesktop.UDisks2.NVMe.Controller "
                    "SmartUpdate 'a{sv}' 0; done")
            rc, o = ser.run("linbox doctor --offline --json")
            try:
                found = {c["check"]: c for c in json.loads(o)["checks"]}["disk-health"]
            except (ValueError, KeyError):
                return "", o[-300:]
            return found["status"], json.dumps(found)
        st, o = disk_health(0)
        check("disk health: a healthy NVMe drive is ok, without its serial number",
              st == "ok" and "lbxserial" not in o, o)
        st, o = disk_health(4)  # bit 2: reliability degraded
        check("disk health: a failing NVMe drive is reported", st == "fail" and "Back up" in o, o)
        st, o = disk_health(0)
        check("disk health: ok again", st == "ok", o)

        # --- 2. Repository ----------------------------------------------------------
        ser.run(f"sudo rm {SOURCES}; echo junk | sudo tee {KEYRING} >/dev/null")
        rc, st = recovery()
        check("repository: the damage is reported", rc == 1 and st.get("repository") == ("fail", "repository"),
              json.dumps(st))
        rc, o = fix("repository")
        check("repository: fix repository works", rc == 0, o)
        rc, o = ser.run(f"grep -c ^junk$ /var/lib/linbox/recovery/*{KEYRING}; "
                        f"cmp {KEYRING} /usr/share/linbox-keyring/linbox-archive-keyring.asc && echo same; "
                        f"dpkg --verify linbox-keyring linbox-repository")
        check("repository: both files are as shipped, and the overwritten one is kept",
              o.splitlines() == ["1", "same"], o)
        rc, o = ser.run("sudo apt-get -q --error-on=any update 2>&1 | tail -n 5; apt-cache policy linbox-system", 300)
        check("repository: apt sees apt.linbox.in again", "https://apt.linbox.in" in o, o[-800:])

        # --- 3. Packages ------------------------------------------------------------
        # moreutils needs Perl modules that a fresh system does not have.
        rc, o = ser.run("cd /tmp && apt-get -q download hello moreutils 2>&1 | tail -n 3; "
                        "sudo dpkg --unpack /tmp/hello_*.deb /tmp/moreutils_*.deb 2>&1 | tail -n 3; cd", 300)
        results["info"]["unpack"] = o
        rc, st = recovery()
        check("packages: the damage is reported", rc == 1 and st.get("packages") == ("fail", "packages")
              and st.get("dependencies") == ("fail", "packages"), json.dumps(st))
        rc, o = fix("packages")
        check("packages: fix packages works", rc == 0, o)
        rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev}${Package} ' hello moreutils; hello -g works")
        check("packages: both packages are installed and work", o == "ii hello ii moreutils works", o)
        rc, o = ser.run(
            "mkdir -p /tmp/bad/DEBIAN && printf 'Package: lbx-bad\\nVersion: 1\\nArchitecture: all\\n"
            "Maintainer: test <os@linbox.in>\\nDepends: lbx-does-not-exist\\nDescription: test\\n' "
            "> /tmp/bad/DEBIAN/control && dpkg-deb --root-owner-group -b /tmp/bad /tmp/bad.deb >/dev/null 2>&1 && "
            "sudo dpkg --unpack /tmp/bad.deb >/dev/null 2>&1; "
            "dpkg-query -W -f='${db:Status-Abbrev}' lbx-bad")
        check("packages: a package that can only be removed is unpacked", o.startswith("iU"), o)
        rc, o = fix("packages")
        check("packages: --yes refuses to remove it", rc not in (0, None) and "--yes never approves removals" in o, o)
        rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev}' lbx-bad")
        check("packages: it is still there", o.startswith("iU"), o)
        # The same repair, with "yes" typed at the prompts (the first is y/N).
        pos = ser.mark()
        ser.send("sudo linbox recovery fix packages\n")
        if ser.wait_for(r"Continue\? \[y/N\] ", 60 * slow, pos):
            ser.send("y\n")
        if ser.wait_for(r"Type 'yes' to continue: ", 60 * slow, pos):
            ser.send("yes\n")
        check("packages: typing yes removes it", ser.wait_for(r"Done: the packages are consistent", 120 * slow, pos))
        rc, st = recovery()
        check("packages: no repair is left to do", rc == 0 and st and not any(f for _, f in st.values()), json.dumps(st))

        # --- 4. Startup, on the running system --------------------------------------
        rc, o = ser.run(BREAK_BOOT)
        check("boot: the initramfs and grub.cfg are gone", rc == 0 and "initrd" not in o, o)
        rc, st = recovery()
        check("boot: the damage is reported", rc == 1 and st.get("boot") == ("fail", "boot"), json.dumps(st))
        rc, o = fix("boot")
        check("boot: fix boot works", rc == 0, o)
        pos = ser.mark()
        ser.send("sudo systemctl reboot\n")
        need("boot: the repaired system restarts to a login", ser.login(USER, PASSWORD, 600 * slow, pos))
        ser.run("sudo dmesg --console-level emerg")

        # --- 5. Startup, from the live USB (the steps in docs/recovery.md) -----------
        rc, root = ser.run("findmnt -no SOURCE /")
        rc, efi = ser.run("findmnt -no SOURCE /boot/efi")
        ser.run(BREAK_BOOT)
        check("live: the broken system shuts down", power_off())
        mon = boot("live", live=True)
        for _ in range(24 * slow):  # the ISO's menu waits for Enter
            time.sleep(5)
            if ser.wait_for(r"Linux version", 0.1):
                break
            mon.keys("ret")
        need("live: the ISO boots to a login", ser.login(LIVE_USER, LIVE_PASS, 900 * slow))
        ser.run("sudo dmesg --console-level emerg")
        rc, o = ser.run("sudo linbox recovery fix boot --yes")
        check("live: fix boot refuses to change the live session", rc == 4 and "live session" in o, o)
        rc, o = ser.run(f"sudo mount {root} /mnt && sudo mount {efi} /mnt/boot/efi && "
                        "for d in dev proc sys; do sudo mount --rbind --make-rslave /$d /mnt/$d; done && echo mounted")
        need("live: the installed system is mounted", o == "mounted", o)
        rc, o = ser.run("sudo chroot /mnt linbox recovery fix boot --yes", timeout=600 * slow)
        check("live: fix boot works in the chroot", rc == 0, o[-1500:])
        check("live: the live session shuts down", power_off())

        mon = boot("repaired")
        need("live: the repaired system boots to a login", login())
        rc, o = ser.run("mokutil --sb-state")
        check("live: Secure Boot is on", "SecureBoot enabled" in o, o)
        ser.run("timeout 200 systemctl is-system-running --wait", timeout=300 * slow)
        rc, st = recovery()
        check("live: no repair is left to do", rc == 0 and st and not any(f for _, f in st.values()), json.dumps(st))

        # --- 6. Rescue mode ---------------------------------------------------------
        rc, o = ser.run("sudo passwd -S root")
        results["info"]["root account (passwd -S)"] = o
        ser.send("sudo systemctl rescue\n")
        time.sleep(30 * slow)
        mon.screenshot(os.path.join(out, "rescue-mode.png"))
    except Exception as e:  # noqa: BLE001 - report and fail
        check("test harness", False, repr(e))
    finally:
        if qemu:
            stop_qemu(qemu)
        for f in (overlay, nvme):
            if os.path.exists(f):
                os.unlink(f)

    ok = all(c["ok"] for c in results["checks"].values())
    results["result"] = "pass" if ok else "fail"
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("RESULT:", results["result"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
