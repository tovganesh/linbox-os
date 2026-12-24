#!/usr/bin/env python3
"""Upgrade test: an older Linbox OS, installed from its own ISO, updated with
`linbox update` to the packages under test.

It boots a copy-on-write overlay of the disk that the older version's
install-test.py --keep-disk left, in QEMU/OVMF with Secure Boot enforced, so that disk
does not change. The packages under test are served to the VM as a second APT
repository, from this machine; Debian's packages and the published Linbox ones come
from their real repositories, as on a user's computer. Test-only changes: a sudoers
entry, that extra APT source (removed again before the restart), and apt's own timers
stopped, so that they do not hold apt's lock.

1. Before: a file in the home directory, and a local change in two of Linbox's
   configuration files.
2. `sudo linbox update --yes` succeeds. It never removes packages, so an update that
   needs a removal fails here.
3. Every package that a fresh install of the version under test has is installed, in
   that version, and a second update has nothing left to do.
4. The upgraded system restarts to a login, with Secure Boot on. `linbox doctor` reports
   no failures, `linbox recovery` has nothing to repair, no unit has failed, no migration
   is pending, and the file and the local changes are still there.
5. Logging in on the login screen starts Plasma on Wayland.

Usage: upgrade-test.py DISK OVMF_VARS DEBS OUTDIR [--tcg]
  DISK and OVMF_VARS are install-test.py's OUTDIR/disk.qcow2 and OUTDIR/OVMF_VARS.fd.
  DEBS is the directory of .debs under test (build-iso's out/debs).
Requires: qemu-system-x86_64 with KVM, qemu-img, OVMF Secure Boot firmware, dpkg-dev.
"""
import argparse
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vmlib import OVMF_CODE, Monitor, Serial, find_first, start_qemu, stop_qemu  # noqa: E402

USER, PASSWORD = "test", "lbx7test2q"  # as install-test.py made them
SUDOERS = "/etc/sudoers.d/zz-upgrade-test"
SOURCE = "/etc/apt/sources.list.d/upgrade-test.sources"
LIVE_ONLY = {"linbox-installer-config"}  # the installer removes it from the target
# Linbox configuration files, with the comment that stands for a user's change.
CONFFILES = {"/etc/xdg/konsolerc": "# my change", "/etc/apt/apt.conf.d/51linbox-unattended-upgrades": "// my change"}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def make_repo(debs, repo):
    """Copy the .debs of DEBS to REPO and index them. Returns {package: version}."""
    shutil.rmtree(repo, ignore_errors=True)
    os.makedirs(repo)
    versions = {}
    for name in sorted(os.listdir(debs)):
        if name.endswith(".deb"):
            path = os.path.join(repo, name)
            shutil.copyfile(os.path.join(debs, name), path)
            o = subprocess.run(["dpkg-deb", "-W", path], capture_output=True, text=True, check=True).stdout
            package, version = o.split()
            versions[package] = version
    with open(os.path.join(repo, "Packages"), "w", encoding="utf-8") as f:
        subprocess.run(["dpkg-scanpackages", "--multiversion", "."], cwd=repo, stdout=f, check=True)
    return versions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("disk")
    ap.add_argument("ovmf_vars")
    ap.add_argument("debs")
    ap.add_argument("outdir")
    ap.add_argument("--ovmf-code", default=find_first(OVMF_CODE))
    ap.add_argument("--memory", default="4096")
    ap.add_argument("--tcg", action="store_true",
                    help="software emulation (no KVM); much slower, timeouts scaled x4")
    args = ap.parse_args()

    out = os.path.abspath(args.outdir)
    os.makedirs(out, exist_ok=True)
    if not args.ovmf_code:
        print("E: Secure Boot OVMF firmware not found", file=sys.stderr)
        return 2
    repo = os.path.join(out, "repo")
    under_test = make_repo(args.debs, repo)
    if not under_test:
        print(f"E: no .deb in {args.debs}", file=sys.stderr)
        return 2
    # Only on this machine's loopback: QEMU's user network reaches it as 10.0.2.2.
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=repo))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    slow = 4 if args.tcg else 1
    overlay = os.path.join(out, "disk.qcow2")
    if os.path.exists(overlay):
        os.unlink(overlay)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                    "-b", os.path.abspath(args.disk), overlay], check=True)
    results = {"checks": {}, "info": {"packages under test": under_test}}

    def check(name, ok, detail=""):
        results["checks"][name] = {"ok": bool(ok), "detail": detail}
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}".rstrip(), flush=True)
        return ok

    def need(name, ok, detail=""):
        if not check(name, ok, detail):
            raise RuntimeError(name)

    qemu, serial_sock, mon_sock = start_qemu(
        out, ovmf_code=args.ovmf_code, ovmf_vars=args.ovmf_vars, memory=args.memory, tcg=args.tcg,
        drives=["-drive", f"file={overlay},if=virtio,format=qcow2"])

    try:
        ser = Serial(serial_sock, os.path.join(out, "serial.log"))
        mon = Monitor(mon_sock)

        def loads(text):
            try:
                return json.loads(text)
            except ValueError:
                return {}

        def linbox_packages():
            rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\\n' 'linbox-*'")
            return {ln.split()[1]: ln.split()[2] for ln in o.splitlines() if ln.startswith("ii ")}

        def online():
            for _ in range(24):
                rc, o = ser.run("nm-online -q -t 5 && echo online")
                if o == "online":
                    return True
            return False

        # --- 1. The older system -----------------------------------------------------
        need("the older system boots to a login", ser.login(USER, PASSWORD, 600 * slow))
        ser.run(f"echo {PASSWORD} | sudo -S -v 2>/dev/null; sudo dmesg --console-level emerg")
        rc, o = ser.run(f"echo '{USER} ALL=(ALL) NOPASSWD: ALL' | sudo tee {SUDOERS} >/dev/null && "
                        f"sudo chmod 440 {SUDOERS} && sudo -n true && echo ok")
        need("test-only sudoers entry", o == "ok", o)
        need("network is up", online())
        ser.run("sudo systemctl stop apt-daily.timer apt-daily-upgrade.timer; "
                "while systemctl is-active -q apt-daily.service apt-daily-upgrade.service; do sleep 2; done",
                timeout=900 * slow)
        before = linbox_packages()
        results["info"]["before"] = before
        rc, o = ser.run("uname -r")
        results["info"]["kernel before"] = o
        print("Upgrading from: " + ", ".join(f"{p} {v}" for p, v in sorted(before.items())), flush=True)
        change = " && ".join(f"echo '{text}' | sudo tee -a {path} >/dev/null" for path, text in CONFFILES.items())
        rc, o = ser.run(f"echo 'my file' > ~/my-file && {change} && echo ok")
        need("a file in the home directory, and local changes in Linbox configuration files", o == "ok", o)
        port = server.server_address[1]
        rc, o = ser.run(f"printf 'Types: deb\\nURIs: http://10.0.2.2:{port}/\\nSuites: ./\\nTrusted: yes\\n' | "
                        f"sudo tee {SOURCE} >/dev/null && echo ok")
        need("test-only APT source with the packages under test", o == "ok", o)

        # --- 2. The update -----------------------------------------------------------
        rc, _ = ser.run("sudo linbox update --yes > /tmp/update.log 2>&1", timeout=2400 * slow)
        _, log = ser.run("cat /tmp/update.log", timeout=300)
        with open(os.path.join(out, "linbox-update.log"), "w", encoding="utf-8") as f:
            f.write(log + "\n")
        need("linbox update succeeds", rc == 0, f"rc={rc}; " + log[-1500:] if rc != 0 else "")

        # --- 3. The packages ---------------------------------------------------------
        after = linbox_packages()
        results["info"]["after"] = after
        changed = [f"{p} {before.get(p, '(new)')} -> {v}" for p, v in sorted(after.items()) if before.get(p) != v]
        results["info"]["changed"] = changed
        print("Linbox packages changed: " + ("; ".join(changed) or "none, only Debian's could be"), flush=True)
        wrong = [f"{p}: {after.get(p, 'not installed')}, not {v}" for p, v in sorted(under_test.items())
                 if p not in LIVE_ONLY and after.get(p) != v]
        check("every Linbox package of a fresh install is there, in the version under test", not wrong, "; ".join(wrong))
        check("no Linbox package is gone", set(before) <= set(after), " ".join(sorted(set(before) - set(after))))
        rc, o = ser.run("linbox update --check --json", timeout=300)
        report = loads(o)
        plan = report.get("plan") or {}
        check("a second update has nothing to do",
              rc == 0 and plan and not any(plan.get(k) for k in ("upgrade", "install", "remove")), o[-600:])
        # The same versions may be published already; make sure that ours were on offer.
        rc, o = ser.run("apt-cache policy linbox-system")
        check("apt used the test source with the packages under test", "http://10.0.2.2:" in o, o[-400:])
        rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev} ${Package}\\n' 'xserver-xorg*' 2>/dev/null "
                        "| grep '^ii' || true")
        check("no Xorg server was installed", o == "", o)
        rc, o = ser.run(f"sudo rm {SOURCE} && sudo apt-get -q --error-on=any update >/dev/null 2>&1 && echo ok",
                        timeout=300)
        check("apt update is clean without the test source", o == "ok", o)

        # --- 4. The upgraded system, restarted ---------------------------------------
        pos = ser.mark()
        ser.send("sudo systemctl reboot\n")
        need("the upgraded system restarts to a login", ser.login(USER, PASSWORD, 600 * slow, pos))
        ser.run("sudo dmesg --console-level emerg")
        check("network is up after the restart", online())
        ser.run("timeout 200 systemctl is-system-running --wait", timeout=300 * slow)
        rc, o = ser.run("uname -r")
        results["info"]["kernel after"] = o
        rc, o = ser.run("sudo dmesg | grep -o 'Secure boot enabled'; . /etc/os-release && echo $ID")
        check("Secure Boot is on, and the system is Linbox OS", o.split("\n") == ["Secure boot enabled", "linbox"], o)
        rc, o = ser.run("linbox doctor --json", timeout=180)
        doc = {c["check"]: [c["status"], c["summary"]] for c in loads(o).get("checks", [])}
        results["info"]["doctor"] = doc
        check("linbox doctor reports no failures", rc == 0 and doc and all(s != "fail" for s, _ in doc.values()),
              json.dumps({k: v for k, v in doc.items() if v[0] in ("warn", "fail")}))
        check("doctor sees a complete system, with no restart pending",
              all(doc.get(k, [""])[0] == "ok" for k in ("packages", "dependencies", "boot", "restart")),
              json.dumps({k: doc.get(k) for k in ("packages", "dependencies", "boot", "restart")}))
        rc, o = ser.run("sudo linbox recovery --offline --json 2>/dev/null")
        fixes = {c["check"]: c["fix"] for c in loads(o).get("checks", [])}
        check("linbox recovery has nothing to repair", rc == 0 and fixes and not any(fixes.values()), json.dumps(fixes))
        rc, o = ser.run("systemctl --failed --no-legend --plain; systemctl --user --failed --no-legend --plain")
        check("no failed units", rc == 0 and o == "", o)
        states = []
        for scope in ("--system", ""):
            rc, o = ser.run(f"linbox migrate {scope} --list --json")
            states.append(loads(o))
        check("no migration is pending",
              all(s.get("migrations") is not None and not s.get("first_run") and not s.get("problems")
                  and all(m["state"] == "applied" for m in s["migrations"]) for s in states), json.dumps(states))
        rc, o = ser.run("cat ~/my-file; " + "; ".join(
            f"tail -n 1 {path}" for path in CONFFILES))
        check("the user's file and local configuration changes are kept",
              o.split("\n") == ["my file", *CONFFILES.values()], o.replace("\n", " | "))
        rc, o = ser.run("dpkg --verify $(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\\n' 'linbox-*' "
                        "| sed -n 's/^ii *//p') | awk '{print $NF}' | sort")
        check("no other file of a Linbox package differs from the package", o.split() == sorted(CONFFILES), o)

        # --- 5. The desktop ----------------------------------------------------------
        time.sleep(10)
        mon.keys("shift")
        time.sleep(2)
        mon.screenshot(os.path.join(out, "login-screen.png"))
        mon.type(PASSWORD + "\n")
        session = ""
        for _ in range(24 * slow):
            time.sleep(5)
            rc, o = ser.run("for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do "
                            "loginctl show-session $s -p Name -p Type -p Service | paste -sd' '; done")
            if any(f"Name={USER}" in ln and "Service=sddm" in ln and "Type=wayland" in ln for ln in o.splitlines()):
                session = o
                break
        check("logging in on the login screen starts a Wayland session", session, o.replace("\n", " | "))
        time.sleep(20 * slow)
        rc, o = ser.run("pgrep -x kwin_wayland >/dev/null && echo kwin; pgrep -x plasmashell >/dev/null && echo plasma; "
                        "pgrep -x Xorg || true")
        check("Plasma runs on Wayland, no Xorg", o.split() == ["kwin", "plasma"], o)
        mon.screenshot(os.path.join(out, "desktop.png"))
    except Exception as e:  # noqa: BLE001 - report and fail
        check("test harness", False, repr(e))
    finally:
        stop_qemu(qemu)
        server.shutdown()
        os.unlink(overlay)
        shutil.rmtree(repo, ignore_errors=True)

    ok = all(c["ok"] for c in results["checks"].values())
    results["result"] = "pass" if ok else "fail"
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("RESULT:", results["result"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
