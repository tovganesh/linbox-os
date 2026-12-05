"""Shared helpers for the VM tests: QEMU with UEFI Secure Boot, its serial console
and its human monitor (keyboard input and screenshots)."""
import os
import re
import shutil
import socket
import subprocess
import threading
import time

KMSG = re.compile(r"^\s*\[\s*\d+\.\d+\] ")  # a kernel log line on the serial console
OVMF_CODE = ["/usr/share/OVMF/OVMF_CODE_4M.secboot.fd", "/usr/share/OVMF/OVMF_CODE.secboot.fd"]
OVMF_VARS = ["/usr/share/OVMF/OVMF_VARS_4M.ms.fd", "/usr/share/OVMF/OVMF_VARS.ms.fd"]  # Microsoft keys enrolled


def find_first(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    return None


class Serial:
    def __init__(self, path, logfile):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(100):
            try:
                self.sock.connect(path)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("cannot connect to serial socket")
        self.buf = ""
        self.lock = threading.Lock()
        self.log = open(logfile, "w", encoding="utf-8", errors="replace")
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                data = self.sock.recv(4096)
            except OSError:
                return
            if not data:
                return
            text = data.decode("utf-8", errors="replace")
            self.log.write(text)
            self.log.flush()
            with self.lock:
                self.buf += text

    def send(self, text):
        self.sock.sendall(text.encode())

    def wait_for(self, pattern, timeout, start=0, flags=0):
        rx = re.compile(pattern, flags)
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.lock:
                m = rx.search(self.buf, start)
            if m:
                return m
            time.sleep(0.5)
        return None

    def mark(self):
        with self.lock:
            return len(self.buf)

    def run(self, cmd, timeout=120):
        """Run a shell command on the logged-in serial console; return (rc, output)."""
        tag = f"T{int(time.time() * 1000)}"
        pos = self.mark()
        self.send(f"echo {tag}-BEGIN; {cmd}; echo {tag}-END rc=$?\n")
        m = self.wait_for(rf"{tag}-BEGIN\r?\n(.*?){tag}-END rc=(\d+)", timeout, pos, re.S)
        if not m:
            return None, ""
        # The kernel also logs to this console (console=ttyS0). Drop its lines, e.g.
        # "[   19.53] Lockdown: ...", so they are never mistaken for command output.
        lines = [ln for ln in m.group(1).replace("\r", "").split("\n") if not KMSG.match(ln)]
        return int(m.group(2)), "\n".join(lines).strip()

    def login(self, user, password, timeout, start=0):
        """Wait (from buffer position START) for a getty login prompt and log in.
        Returns the host name from the prompt, or None."""
        m = self.wait_for(r"(\S+) login: ", timeout, start)
        if not m:
            return None
        self.send(user + "\n")
        self.wait_for(r"[Pp]assword:", 30, m.end())
        pos = self.mark()
        self.send(password + "\n")
        if not self.wait_for(rf"{re.escape(user)}@\S+:\S*\$ ", 60, pos):
            return None
        self.run("export TERM=dumb PAGER=cat SYSTEMD_PAGER=cat SYSTEMD_COLORS=0")
        return m.group(1)


class Monitor:
    # sendkey names for the characters type() needs.
    KEYS = {" ": "spc", "-": "minus", ".": "dot", "/": "slash", "\n": "ret"}

    def __init__(self, path):
        self.path = path

    def cmd(self, line):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.path)
        s.recv(4096)
        s.sendall((line + "\n").encode())
        time.sleep(0.3)
        s.close()

    def keys(self, *names):
        for k in names:
            self.cmd("sendkey " + k)

    def type(self, text):
        for ch in text:
            self.cmd("sendkey " + (self.KEYS.get(ch) or ("shift-" + ch.lower() if ch.isupper() else ch)))

    def screenshot(self, path):
        self.cmd(f"screendump {path} -f png")
        time.sleep(1.5)


def start_qemu(outdir, *, ovmf_code, ovmf_vars, memory, tcg, drives):
    """Start QEMU with Secure Boot firmware; DRIVES are extra -drive/-device arguments.
    Returns (process, serial socket path, monitor socket path)."""
    vars_copy = os.path.join(outdir, "OVMF_VARS.fd")
    shutil.copyfile(ovmf_vars, vars_copy)
    serial_sock = os.path.join(outdir, "serial.sock")
    mon_sock = os.path.join(outdir, "monitor.sock")
    for p in (serial_sock, mon_sock):
        if os.path.exists(p):
            os.unlink(p)
    accel = ["-accel", "tcg,thread=multi", "-cpu", "max"] if tcg else ["-enable-kvm", "-cpu", "host"]
    qemu = subprocess.Popen([
        "qemu-system-x86_64", *accel, "-smp", "4", "-m", memory,
        "-machine", "q35,smm=on", "-global", "driver=cfi.pflash01,property=secure,value=on",
        "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={ovmf_code}",
        "-drive", f"if=pflash,format=raw,unit=1,file={vars_copy}",
        *drives,
        "-vga", "virtio", "-display", "none",
        "-serial", f"unix:{serial_sock},server,nowait",
        "-monitor", f"unix:{mon_sock},server,nowait",
        "-nic", "user,id=net0,model=virtio-net-pci",  # id: for set_link
    ])
    return qemu, serial_sock, mon_sock


def stop_qemu(qemu):
    qemu.terminate()
    try:
        qemu.wait(20)
    except subprocess.TimeoutExpired:
        qemu.kill()
