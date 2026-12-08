#!/usr/bin/env python3
"""Milestone M3 exit test: each developer profile installs and uninstalls cleanly on an
installed Linbox OS, and a failed step is reported and can be retried.

It boots the disk that install-test.py --keep-disk left (a fresh install), in QEMU/OVMF
with Secure Boot enforced, with the network connected: the profiles download from their
real sources (Debian, Microsoft, GitHub, Google), about 4 GB in all.

1. The command, on the serial console. The test user gets a test-only sudoers entry, and
   linbox-developer runs with --sudo (sudo -n instead of pkexec, which needs a polkit
   agent). One profile at a time, each starting from the same system:
     * web, with Visual Studio Code: node and npm in a new shell; code; telemetry off
     * python: uv and uvx; the Python headers
     * flutter, which installs android first: java 21, the Android Studio launcher and
       menu entry, flutter and dart
   After each install no Xorg server is installed. Uninstalling android while flutter
   needs it is refused. After each uninstall the system is as before: the same installed
   and manually installed packages, the same files under /etc/apt, the same files in the
   home directory (except caches and state) and the same .bashrc and .profile. Files the
   tools themselves made when they ran (Flutter's and Dart's settings, for example) are
   reported, not failed.
2. Developer Setup, in the real Plasma session. The test logs in on the SDDM login
   screen (the sudoers entry is gone by then) and drives the app with the keyboard:
   KRunner, "w" selects Web, Alt+I, Enter on the plan. github.com is blocked in
   /etc/hosts, so after the Debian packages (Plasma's polkit dialog: the password is
   typed) the fnm download fails. Then github.com is unblocked, Alt+R retries, and the
   install continues from that step without asking for the password again. Uninstall
   (Alt+U, Enter, the password) puts the system back.
Screenshots of each stage are saved for a person to look at; results.json has the
checks, and the leftovers and cache sizes under "info".

Usage: profiles-test.py DISK OVMF_VARS OUTDIR [--tcg]
  DISK and OVMF_VARS are install-test.py's OUTDIR/disk.qcow2 and OUTDIR/OVMF_VARS.fd.
  The disk is changed: run install-test.py again for another run.
Requires: qemu-system-x86_64 with KVM, OVMF Secure Boot firmware.
"""
import argparse
import base64
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vmlib import OVMF_CODE, Monitor, Serial, find_first, start_qemu, stop_qemu  # noqa: E402

USER, PASSWORD = "test", "lbx7test2q"  # as install-test.py made them
SUDOERS = "/etc/sudoers.d/zz-profiles-test"

# What a profile may change, one "kind item [hash]" per line, sorted. "full" lists every
# file in the home directory except caches and state (the serial session makes no other
# changes there); otherwise only what Linbox Developer Setup writes (a Plasma session
# keeps changing the rest).
SNAPSHOT = r"""
{
dpkg-query -W -f='${db:Status-Abbrev} ${binary:Package}\n' | awk '$1 == "ii" {print "package", $2}'
apt-mark showmanual | sed 's/^/manual /'
find /etc/apt -type f -readable -exec sha256sum {} + | awk '{print "apt", $2, $1}'
cd "$HOME" || exit 1
if [ "${1:-}" = full ]; then
	find . -xdev \( -path ./.cache -o -path ./.local/state \) -prune -o -print | sed 's/^/home /'
else
	find .local/bin .local/share/linbox-developer .local/share/applications .config/Code \
		-maxdepth 1 2>/dev/null | sed 's/^/home /'
fi
sha256sum .bashrc .profile | awk '{print "dotfile", $2, $1}'
} | LC_ALL=C sort
"""
# Made by running the tools (not by Linbox): reported, not failed.
TOOL_MADE = ("./.dart-tool", "./.dartServer", "./.flutter", "./.pub-cache", "./.config/flutter",
             "./.config/Code", "./.vscode", "./.npm", "./.java", "./.android", "./.gradle",
             "./.config/Google", "./.local/share/Google")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("disk")
    ap.add_argument("ovmf_vars")
    ap.add_argument("outdir")
    ap.add_argument("--ovmf-code", default=find_first(OVMF_CODE))
    ap.add_argument("--memory", default="8192")
    ap.add_argument("--tcg", action="store_true",
                    help="software emulation (no KVM); much slower, timeouts scaled x4")
    args = ap.parse_args()

    out = os.path.abspath(args.outdir)
    os.makedirs(out, exist_ok=True)
    for name in os.listdir(out):  # screenshots of an earlier run
        if name.endswith(".png"):
            os.unlink(os.path.join(out, name))
    if not args.ovmf_code:
        print("E: Secure Boot OVMF firmware not found", file=sys.stderr)
        return 2
    slow = 4 if args.tcg else 1
    qemu, serial_sock, mon_sock = start_qemu(
        out, ovmf_code=args.ovmf_code, ovmf_vars=args.ovmf_vars, memory=args.memory, tcg=args.tcg,
        drives=["-drive", f"file={args.disk},if=virtio,format=qcow2"])
    results = {"checks": {}, "info": {}}

    def check(name, ok, detail=""):
        results["checks"][name] = {"ok": bool(ok), "detail": detail}
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}".rstrip(), flush=True)
        return ok

    try:
        ser = Serial(serial_sock, os.path.join(out, "serial.log"))
        mon = Monitor(mon_sock)
        shots = iter(range(1, 100))

        def shot(name):
            mon.screenshot(os.path.join(out, "%02d-%s.png" % (next(shots), name)))

        def save(name, cmd):
            rc, o = ser.run(cmd, timeout=600)
            with open(os.path.join(out, name), "w", encoding="utf-8") as f:
                f.write(o + "\n")

        def dev(cmd, log, timeout=600):
            """Run linbox-developer (test-only --sudo); the full output goes to LOG on the VM."""
            rc, o = ser.run(f"linbox-developer --sudo {cmd} >/tmp/{log}.log 2>&1; r=$?; "
                            f"tail -n 25 /tmp/{log}.log; (exit $r)", timeout=timeout * slow)
            return rc, o

        def status():
            rc, o = ser.run("linbox-developer status --json")
            try:
                st = json.loads(o)
            except ValueError:
                return {}, None
            return {p["id"]: p["state"] for p in st["profiles"]}, st.get("failed")

        def snapshot(name, mode=""):
            rc, o = ser.run(f"sh /tmp/snapshot.sh {mode} > /tmp/{name}.snap; wc -l < /tmp/{name}.snap")
            return rc == 0 and o.isdigit() and int(o) > 100

        def compare(base, name, mode=""):
            """What differs from the snapshot BASE: (problems, made by the tools)."""
            snapshot(name, mode)
            rc, o = ser.run(f"diff --unchanged-line-format= --old-line-format='-%L' "
                            f"--new-line-format='+%L' /tmp/{base}.snap /tmp/{name}.snap", timeout=300)
            problems, tools = [], []
            for ln in o.splitlines():
                if not ln or ln[0] not in "+-":
                    continue
                kind, _, item = ln[1:].partition(" ")
                if kind == "home" and ln[0] == "+" and item.startswith(TOOL_MADE):
                    tools.append(item)
                else:
                    problems.append(ln)
            return problems, tools

        def no_xorg():
            rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev} ${Package}\\n' 'xserver-xorg*' "
                            "2>/dev/null | grep '^ii' || true")
            return o == "", o

        # --- Installed system, serial console --------------------------------------------
        host = ser.login(USER, PASSWORD, 600 * slow)
        if not check("installed system boots to a login", host is not None, f"host {host}"):
            raise RuntimeError("no login")
        ser.run(f"echo {PASSWORD} | sudo -S -v 2>/dev/null; sudo dmesg --console-level emerg")
        rc, o = ser.run(f"echo '{USER} ALL=(ALL) NOPASSWD: ALL' | sudo tee {SUDOERS} >/dev/null && "
                        f"sudo chmod 440 {SUDOERS} && sudo -n true && echo ok")
        check("test-only sudoers entry for the command part", o == "ok", o)
        for _ in range(24):
            rc, o = ser.run("nm-online -q -t 5 && echo online")
            if o == "online":
                break
        check("network is up", o == "online", o)
        script = base64.b64encode(SNAPSHOT.encode()).decode()
        ser.run(f"echo {script} | base64 -d > /tmp/snapshot.sh")
        if not check("snapshot of the fresh system", snapshot("base", "full")):
            raise RuntimeError("no snapshot")
        rc, o = ser.run("linbox-developer --version; linbox-developer list --json | "
                        "python3 -c 'import json,sys; print(*sorted(p[\"id\"] for p in json.load(sys.stdin)))'")
        results["info"]["version"] = o.splitlines()[0] if o else ""
        check("the four profiles are on the installed system", o.endswith("android flutter python web"), o)

        def clean_uninstall(profile, base="base", mode="full"):
            problems, tools = compare(base, f"after-{profile}", mode)
            results["info"][f"left by the tools: {profile}"] = tools
            return check(f"{profile}: uninstall puts the system back", not problems,
                         "; ".join(problems[:40]))

        # web, with Visual Studio Code
        rc, o = dev("install web --with vscode --yes --accept-license vscode", "web", 1200)
        check("web: installs with VS Code", rc == 0, o[-600:])
        rc, o = ser.run("bash -ic 'node --version; npm --version' 2>/dev/null; code --version 2>/dev/null | head -1; "
                        "grep -c '\"telemetry.telemetryLevel\": \"off\"' ~/.config/Code/User/settings.json")
        ln = o.splitlines()
        check("web: node and npm in a new shell, code runs, its telemetry off",
              len(ln) == 4 and re.match(r"v\d+\.\d+\.\d+$", ln[0]) and re.match(r"\d+\.\d+", ln[1])
              and re.match(r"\d+\.\d+\.\d+$", ln[2]) and ln[3] == "1", o.replace("\n", " | "))
        check("web: no Xorg server installed", *no_xorg())
        rc, o = dev("uninstall web --yes", "web-uninstall")
        if check("web: uninstalls", rc == 0, o[-600:]):
            clean_uninstall("web")

        # python
        rc, o = dev("install python --yes", "python", 1200)
        check("python: installs", rc == 0, o[-600:])
        rc, o = ser.run("~/.local/bin/uv --version; ~/.local/bin/uvx --version; "
                        "python3-config --includes >/dev/null && echo headers")
        check("python: uv, uvx and the Python headers",
              re.match(r"uv 0\.13\.13\b.*\nuvx 0\.13\.13\b.*\nheaders$", o), o.replace("\n", " | "))
        check("python: no Xorg server installed", *no_xorg())
        rc, o = dev("uninstall python --yes", "python-uninstall")
        if check("python: uninstalls", rc == 0, o[-600:]):
            clean_uninstall("python")

        # flutter, and android before it
        rc, o = dev("install flutter --yes --accept-license android-studio", "flutter", 2400)
        check("flutter: installs, with android first", rc == 0, o[-600:])
        st, _ = status()
        check("flutter: both profiles are installed", st.get("flutter") == st.get("android") == "installed",
              json.dumps(st))
        rc, o = ser.run("java -version 2>&1 | head -1; test -x \"$(readlink -f ~/.local/bin/studio)\" && echo studio; "
                        "sed -n 's/^Exec=\\(\\S*\\).*/\\1/p' ~/.local/share/applications/linbox-developer-android-studio.desktop "
                        "| xargs test -x && echo menu-entry")
        check("android: java 21, the Android Studio launcher and its menu entry",
              re.match(r'\S+ version "21[."].*\nstudio\nmenu-entry$', o), o.replace("\n", " | "))
        rc, o = ser.run("~/.local/bin/flutter --version 2>&1; ~/.local/bin/dart --version 2>&1", timeout=600 * slow)
        check("flutter: flutter and dart run",
              re.search(r"^Flutter 3\.50\.2 ", o, re.M) and re.search(r"^Dart SDK version: 3\.14\.2 ", o, re.M),
              o.replace("\n", " | ")[:600])
        check("flutter: no Xorg server installed", *no_xorg())
        rc, o = dev("uninstall android --yes", "android-refused")
        check("android: uninstall refused while flutter needs it", rc not in (0, None) and "flutter" in o,
              o[-300:])
        rc, o = dev("uninstall flutter --yes", "flutter-uninstall")
        check("flutter: uninstalls", rc == 0, o[-600:])
        rc, o = dev("uninstall android --yes", "android-uninstall")
        if check("android: uninstalls after flutter", rc == 0, o[-600:]):
            clean_uninstall("flutter and android")
        rc, o = ser.run("du -sh ~/.cache/linbox-developer 2>/dev/null || echo none")
        results["info"]["download cache after the command part"] = o

        # --- Developer Setup in Plasma -------------------------------------------------------
        # The command part left fnm in the download cache, and a cached download is reused
        # without the network: empty the cache, so blocking github.com makes it fail.
        rc, o = ser.run("rm -rf ~/.cache/linbox-developer && echo emptied")
        check("download cache emptied for the failure test", o == "emptied", o)
        rc, o = ser.run(f"sudo rm {SUDOERS} && echo 127.0.0.1 github.com | sudo tee -a /etc/hosts >/dev/null "
                        f"&& sudo -k && ! sudo -n true 2>/dev/null && echo blocked")
        check("sudoers entry removed; github.com blocked", o == "blocked", o)
        rc, o = ser.run("kwriteconfig6 --file kscreenlockerrc --group Daemon --key Autolock false && echo ok")
        mon.keys("shift")
        time.sleep(2)
        mon.type(PASSWORD + "\n")
        session = ""
        for _ in range(24 * slow):
            time.sleep(5)
            rc, o = ser.run("loginctl list-sessions --no-legend | awk '{print $1}' | while read s; do "
                            "loginctl show-session $s -p Name -p Type -p Service | paste -sd' '; done")
            if any(f"Name={USER}" in ln and "Service=sddm" in ln and "Type=wayland" in ln for ln in o.splitlines()):
                session = o
                break
        if not check("Plasma session (Wayland) after the SDDM login", session, session.replace("\n", " | ")):
            raise RuntimeError("no Plasma session")
        time.sleep(20)
        ser.run("pkill -f plasma-welcome || true")
        time.sleep(3)
        snapshot("gui-base")

        def wait_command(timeout):
            """Wait until the app's linbox-developer command has finished; then its status."""
            end = time.time() + timeout * slow
            while time.time() < end:
                mon.keys("shift")  # keep the screen awake
                rc, o = ser.run("pgrep -f 'linbox-developer (install|uninstall) ' >/dev/null && echo running")
                if o != "running":
                    break
                time.sleep(5)
            return status()

        def password_dialog(name):
            """Plasma's polkit dialog for pkexec: type the password there. (Whether it was
            accepted shows in what the command did: pkexec becomes the helper either way.)"""
            for _ in range(60 * slow):
                rc, o = ser.run("pgrep -x pkexec >/dev/null && echo asking")
                if o == "asking":
                    break
                time.sleep(2)
            rc, agent = ser.run("pgrep -f polkit-kde-authentication-agent >/dev/null && echo agent")
            if not check(f"{name}: pkexec asks, through Plasma's polkit agent", o == "asking" and agent == "agent",
                         f"{o} {agent}"):
                return
            time.sleep(4)
            shot(f"{name}-password")
            mon.type(PASSWORD + "\n")
            time.sleep(5)

        mon.keys("alt-spc")
        time.sleep(3)
        mon.type("Developer Setup")
        time.sleep(4)
        mon.keys("ret")
        started = False
        for _ in range(30 * slow):
            rc, o = ser.run("pgrep -f bin/linbox-developer-setup >/dev/null && echo running")
            if o == "running":
                started = True
                break
            time.sleep(2)
        if not check("Developer Setup starts from its menu entry", started):
            raise RuntimeError("Developer Setup did not start")
        time.sleep(8)
        shot("app")
        mon.type("w")  # the list has focus: W selects Web
        time.sleep(2)
        mon.keys("alt-i")
        time.sleep(6)
        shot("plan")
        mon.keys("ret")  # Install
        password_dialog("install")
        st, failed = wait_command(900)
        rc, o = ser.run("dpkg-query -W -f='${db:Status-Abbrev}' build-essential 2>/dev/null")
        check("app: the password is accepted and the Debian packages are installed", o.startswith("ii"), o)
        time.sleep(3)
        shot("failed")
        check("app: with github.com blocked, the install stops at the fnm download",
              st.get("web") == "incomplete" and failed and failed.get("step") == "fnm",
              "%s %s" % (st.get("web"), json.dumps(failed)))
        rc, o = ser.run(f"echo {PASSWORD} | sudo -S sed -i '/ github.com$/d' /etc/hosts && echo unblocked")
        check("github.com unblocked", o.endswith("unblocked"), o)
        mon.keys("alt-r")  # Retry
        time.sleep(5)
        rc, o = ser.run("pgrep -x pkexec >/dev/null && echo asking || echo no")
        check("app: Retry does not ask for the password again (the packages are installed)", o == "no", o)
        st, failed = wait_command(900)
        time.sleep(3)
        shot("retried")
        check("app: Retry continues from the failed step and finishes", st.get("web") == "installed" and not failed,
              "%s %s" % (st.get("web"), json.dumps(failed)))
        rc, o = ser.run("bash -ic 'node --version' 2>/dev/null")
        check("app: node works in a new shell", re.match(r"v\d+\.\d+\.\d+$", o), o)
        mon.keys("alt-c")  # Close
        time.sleep(3)
        mon.keys("alt-u")
        time.sleep(6)
        shot("uninstall-plan")
        mon.keys("ret")  # Uninstall
        password_dialog("uninstall")
        st, failed = wait_command(600)
        time.sleep(3)
        shot("uninstalled")
        check("app: uninstalls web", st.get("web") == "not installed", json.dumps(st))
        problems, tools = compare("gui-base", "gui-after")
        check("app: uninstall puts the system back", not problems, "; ".join(problems[:40]))
        rc, o = ser.run("du -sh ~/.cache/linbox-developer 2>/dev/null || echo none")
        results["info"]["download cache at the end"] = o
        for log in ("web", "python", "flutter", "web-uninstall", "python-uninstall", "flutter-uninstall",
                    "android-uninstall"):
            save(f"{log}.log", f"cat /tmp/{log}.log")
    except Exception as e:  # noqa: BLE001 - report and fail
        check("test harness", False, repr(e))
    finally:
        stop_qemu(qemu)

    ok = all(c["ok"] for c in results["checks"].values())
    results["result"] = "pass" if ok else "fail"
    with open(os.path.join(out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("RESULT:", results["result"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
