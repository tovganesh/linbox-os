"""Unit tests for linbox support: what the report holds, and what it must never hold."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from linbox import support  # noqa: E402
from test_linbox import FakeEnv, healthy  # noqa: E402

ME = {"name": "ganeshv", "uid": 1000, "gid": 1000, "home": None, "gecos": "Asha Rao,,,"}
JOURNAL_0 = """2026-12-23T10:00:01+0000 zerobook-asha kernel: usb 3-2: SerialNumber: 7A3F00C1
2026-12-23T10:00:02+0000 zerobook-asha NetworkManager[812]: <error> wlp0s20f3 (Home Fibre 5G): 192.168.1.23 \
gw fe80::1c2b:3dff:fe4e:5f60 mac 3c:22:fb:12:34:56
2026-12-23T10:00:03+0000 zerobook-asha systemd[1]: Failed to mount /home/ganeshv/Shared (dev-disk-by\\x2duuid-\
0b3f1c2e-1a2b-4c3d-8e9f-001122334455.device).
2026-12-23T10:00:04+0000 zerobook-asha sddm[900]: mail asha.rao@example.org failed for ganeshv
"""


class SupportEnv(FakeEnv):
    """healthy()'s system, plus a user, a host name, saved Wi-Fi and scripted commands."""

    def __init__(self, root):
        super().__init__(root)
        self.root_user = False
        self.calls = []

    def user(self):
        return dict(ME, home=str(self.path("/home/ganeshv")))

    def nodename(self):
        return "zerobook-asha"

    def is_root(self):
        return self.root_user

    def run(self, argv, timeout=30):
        self.calls.append(argv)
        key = " ".join(argv)
        if argv[0] == "journalctl" and "-p" in argv:
            return (0, JOURNAL_0) if argv[2] == "0" else (1, "")
        if argv[0] == "journalctl":
            return 0, "2026-12-23T10:00:05+0000 zerobook-asha foo[1]: it broke\n"
        if key == "nmcli -t -f NAME,TYPE connection show":
            return 0, "Home Fibre 5G:802-11-wireless\nWired connection 1:802-3-ethernet\n"
        if argv[0] == "nmcli":
            return 0, "Home Fibre 5G\n"
        if argv[0] == "systemctl" and "--failed" in argv:
            return 0, "foo.service loaded failed failed Foo\n"
        if argv[0] == "lspci":
            return 0, "00:02.0 VGA compatible controller [0300]: Intel Corporation [8086:a7a0]\n"
        return super().run(argv, timeout)


def make(root):
    base = healthy(root)
    e = SupportEnv(root)
    e.commands = base.commands
    e.write("/etc/passwd", "root:x:0:0:root:/root:/bin/bash\nganeshv:x:1000:1000:Asha Rao,,,:/home/ganeshv:/bin/bash\n"
            "dev:x:1001:1001::/home/dev:/bin/bash\n")
    e.write("/etc/hostname", "zerobook-asha\n")
    e.write("/etc/machine-id", "4f1c2b3a4d5e6f708192a3b4c5d6e7f8\n")
    e.write("/sys/class/dmi/id/sys_vendor", "Infinix\n")
    e.write("/sys/class/dmi/id/product_name", "ZeroBook\n")
    e.write("/sys/class/dmi/id/product_serial", "SERIAL-DO-NOT-SHOW\n")
    e.write("/proc/cmdline", "BOOT_IMAGE=/boot/vmlinuz root=UUID=0b3f1c2e-1a2b-4c3d-8e9f-001122334455 ro quiet\n")
    e.write("/etc/apt/sources.list.d/extra.sources", "Types: deb\nURIs: https://me:hunter2@repo.example.com/\n"
            "Suites: stable\nComponents: main\n")
    e.write("/var/log/apt/history.log", "Start-Date: 2026-12-20\nRequested-By: ganeshv (1000)\n"
            "Upgrade: linbox-system:all (0.3.0, 0.4.0)\n")
    e.path("/home/ganeshv").mkdir(parents=True)
    return e


class TestRedact(unittest.TestCase):
    def test_patterns(self):
        s = {"ganeshv": "[user]", "/home/ganeshv": "/home/[user]"}
        cases = {
            "ip 10.0.0.7 and 127.0.0.1": "ip [ip] and 127.0.0.1",
            "v6 2001:db8::8a2e:370:7334 lo ::1": "v6 [ip] lo ::1",
            "at 13:42:32 std::vector 8086:a7a0": "at 13:42:32 std::vector 8086:a7a0",
            "ether 3C:22:FB:12:34:56": "ether [mac]",
            "PCI 0000:00:02.0": "PCI 0000:00:02.0",
            "https://bob:pw@host.example/x": "https://[login]@host.example/x",
            "to someone@mail.example.com.": "to [email].",
            "Serial Number: S4EVNX0R123": "Serial Number: [serial]",
            "/home/ganeshv/x ganeshv's": "/home/[user]/x [user]'s",
            "ganeshvx and xganeshv": "ganeshvx and xganeshv",
        }
        for raw, want in cases.items():
            self.assertEqual(support.redact(raw, s), want, raw)


class TestReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = make(self.tmp.name)
        self.msgs = []

    def write(self, **kw):
        rc = support.run(self.env, out=self.msgs.append, **kw)
        files = sorted(self.env.path("/home/ganeshv").glob("linbox-support-*.txt"))
        return rc, files

    def test_report_has_no_personal_details(self):
        rc, files = self.write()
        self.assertEqual(rc, 0, self.msgs)
        self.assertEqual(len(files), 1)
        text = files[0].read_text()
        for secret in ("ganeshv", "Asha", "zerobook-asha", "Home Fibre", "192.168.1.23", "fe80::1c2b",
                       "3c:22:fb", "7A3F00C1", "0b3f1c2e", "asha.rao@", "hunter2", "SERIAL-DO-NOT-SHOW",
                       "4f1c2b3a4d5e"):
            self.assertNotIn(secret, text)
        for kept in ("== Version", "== linbox doctor (offline)", "Infinix", "ZeroBook", "[8086:a7a0]",
                     "/home/[user]/Shared", "[network]", "[host]", "Requested-By: [user] (1000)",
                     "foo.service", "it broke", "(no log of this boot)", "repo.example.com",
                     "only what your user may read"):
            self.assertIn(kept, text)
        self.assertEqual(oct(files[0].stat().st_mode & 0o777), "0o600")
        self.assertIn("nothing was sent.", self.msgs)
        self.assertIn("For the system's log too, run: sudo linbox support", self.msgs)

    def test_no_network_requests(self):
        def refuse(*a, **k):
            raise AssertionError("network used")
        self.env.resolve = self.env.fetch_status = refuse
        self.assertEqual(self.write()[0], 0, self.msgs)
        self.assertFalse([c for c in self.env.calls if c[0] in ("curl", "wget", "ping", "apt-get")])

    def test_never_replaces_a_file(self):
        self.env.now = lambda: 1766484000.0
        self.write()
        rc, files = self.write()
        self.assertEqual(rc, 0)
        self.assertEqual(len(files), 2)
        self.assertTrue(any(f.name.endswith("-100000-2.txt") for f in files), files)
        target = self.env.path("/home/ganeshv/mine.txt")
        target.write_text("keep")
        self.assertEqual(support.run(self.env, output=str(target), out=self.msgs.append), 1)
        self.assertEqual(target.read_text(), "keep")
        self.assertIn("already exists", self.msgs[-1])

    def test_as_root_reads_wifi_profiles(self):
        self.env.root_user = True
        self.env.write("/etc/NetworkManager/system-connections/cafe.nmconnection",
                       "[connection]\nid=Cafe Guest\ntype=wifi\n[wifi]\nssid=CafeNet-24\n")
        rc, files = self.write()
        text = files[0].read_text()
        self.assertNotIn("CafeNet-24", text)
        self.assertNotIn("only what your user may read", text)
        self.assertNotIn("sudo linbox support", " ".join(self.msgs))
        self.assertEqual(support.known_secrets(self.env).get("Cafe Guest"), "[network]")

    def test_common_word_user_names_keep_paths(self):
        secrets = support.known_secrets(self.env)
        self.assertNotIn("dev", secrets)
        self.assertEqual(support.redact("/dev/sda /home/dev/x", secrets), "/dev/sda /home/[user]/x")


if __name__ == "__main__":
    unittest.main()
