"""Unit tests for the linbox CLI. Run: python3 -m unittest discover -s tests (from the package dir)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))

from linbox import doctor, main, sysinfo, version  # noqa: E402
from linbox.env import Env  # noqa: E402

GIB = 1024 ** 3

OS_RELEASE = '''PRETTY_NAME="Linbox OS 1 (trixie)"
NAME="Linbox OS"
VERSION_ID="1"
VERSION_CODENAME=trixie
ID=linbox
ID_LIKE=debian
'''

SOURCES = """# comment
Types: deb
URIs: https://apt.linbox.in/
Suites: trixie-testing
Components: main
Signed-By: /usr/share/keyrings/linbox-archive-keyring.asc
"""


class FakeStat:
    def __init__(self, avail, total):
        self.f_frsize, self.f_bavail, self.f_blocks = 4096, avail // 4096, total // 4096


class FakeEnv(Env):
    """A system root in a temp dir, plus scripted commands, disk and network."""

    def __init__(self, root):
        super().__init__(root)
        self.commands = {}
        self.disks = {"/": FakeStat(50 * GIB, 100 * GIB)}
        self.dns = ["185.199.108.153"]
        self.http = 200
        self.clock = time.time()

    def write(self, p, text, mtime=None):
        f = self.path(p)
        f.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            f.write_bytes(text)
        else:
            f.write_text(text)
        if mtime is not None:
            os.utime(f, (mtime, mtime))

    def kernel(self):
        return "6.12.0-test-amd64"

    def now(self):
        return self.clock

    def statvfs(self, p):
        if p not in self.disks:
            raise OSError("no such mount")
        return self.disks[p]

    def run(self, argv, timeout=30):
        return self.commands.get(argv[0], (None, ""))

    def resolve(self, host, timeout=5):
        if isinstance(self.dns, Exception):
            raise self.dns
        return self.dns

    def fetch_status(self, url, timeout=10):
        if isinstance(self.http, Exception):
            raise self.http
        self.fetched = url
        return self.http


def healthy(root):
    e = FakeEnv(root)
    e.write("/usr/lib/os-release", OS_RELEASE)
    e.write("/etc/debian_version", "13.7\n")
    os.symlink("../usr/lib/os-release", e.path("/etc/os-release"))
    e.write(sysinfo.LINBOX_SOURCES, SOURCES)
    e.write("/usr/share/keyrings/linbox-archive-keyring.asc", "-----BEGIN PGP PUBLIC KEY BLOCK-----\n")
    e.write("/var/lib/apt/lists/apt.linbox.in_dists_trixie-testing_InRelease", "x", mtime=e.clock - 3600)
    e.write("/usr/share/linbox/build-info.json", json.dumps(
        {"version": "1.0", "stage": "dev", "build_id": "20261201.1", "git_commit": "abcdef1234567890",
         "debian_snapshot": "20261120T000000Z"}))
    e.write("/proc/self/mountinfo", "22 1 8:2 / / rw - ext4 /dev/sda2 rw\n")
    e.write("/proc/meminfo", "MemTotal:       8000000 kB\nMemAvailable:   5000000 kB\nSwapTotal:      4000000 kB\n")
    e.write("/proc/swaps", "Filename Type Size Used Priority\n/dev/zram0 partition 4000000 0 100\n")
    e.write("/proc/net/route", "Iface\tDestination\tGateway\tFlags\n eth0\t00000000\t0102A8C0\t0003\n")
    e.path("/run/systemd/system").mkdir(parents=True)
    e.path("/sys/firmware/efi").mkdir(parents=True)
    e.write(doctor.SECURE_BOOT_VAR, b"\x06\x00\x00\x00\x01")
    e.commands = {
        "dpkg-query": (0, "linbox-base\t0.1.0\tii \nlinbox-system\t0.1.0\tii \nlinbox-old\t0.0.1\trc \n"),
        "dpkg": (0, ""),
        "apt-mark": (0, ""),
        "systemctl": (0, ""),
    }
    return e


def complete(env):
    """healthy(), plus a kernel, GRUB, a drive and a battery, so that no check is skipped."""
    env.write("/boot/vmlinuz-" + env.kernel(), "k")
    env.write("/boot/initrd.img-" + env.kernel(), "i")
    env.write("/usr/lib/modules/%s/modules.dep" % env.kernel(), "")
    env.write(doctor.GRUB_CFG, "linux /boot/vmlinuz-%s\n" % env.kernel())
    env.write(doctor.SHIM, "s")
    env.write("/var/lib/dpkg/status", "Package: x\n")
    for k, v in (("type", "Battery"), ("energy_full", "45"), ("energy_full_design", "50")):
        env.write("/sys/class/power_supply/BAT0/" + k, v + "\n")
    drive = {"org.freedesktop.UDisks2.Drive.Ata": {"SmartUpdated": {"type": "t", "data": 1}}}
    env.commands.update({
        "apt-get": (0, ""), "apt-config": (0, "APT::Periodic::Unattended-Upgrade=1\n"),
        "timedatectl": (0, "CanNTP=yes\nNTP=yes\nNTPSynchronized=yes\n"),
        "busctl": (0, json.dumps({"data": [{"/org/freedesktop/UDisks2/drives/SSD": drive}]}))})
    return env


def statuses(env, offline=False):
    return {r.check: r.status for r in doctor.run_all(env, offline=offline)}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = healthy(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class TestParsing(unittest.TestCase):
    def test_os_release_quotes_and_comments(self):
        r = sysinfo.parse_os_release('# c\nNAME="Linbox OS"\nID=linbox\nX=\'a b\'\nbad line\n')
        self.assertEqual(r, {"NAME": "Linbox OS", "ID": "linbox", "X": "a b"})

    def test_deb822_stanzas_and_continuations(self):
        st = sysinfo.parse_deb822("A: 1\nB: x\n y\n\n# c\nA: 2\n")
        self.assertEqual(st, [{"a": "1", "b": "x\ny"}, {"a": "2"}])


class TestVersion(Base):
    def test_collect(self):
        info = version.collect(self.env)
        self.assertEqual(info["id"], "linbox")
        self.assertEqual((info["channel"], info["suite"]), ("testing", "trixie-testing"))
        self.assertEqual(info["debian_version"], "13.7")
        self.assertEqual(info["packages"], {"linbox-base": "0.1.0", "linbox-system": "0.1.0"})
        self.assertEqual(info["build"]["build_id"], "20261201.1")
        text = version.render(info)
        self.assertIn("Linbox OS 1 (trixie)", text)
        self.assertIn("commit abcdef123456", text)
        self.assertNotIn("Note:", text)

    def test_missing_pieces_are_reported_not_invented(self):
        self.env.path(sysinfo.LINBOX_SOURCES).unlink()
        self.env.path("/usr/share/linbox/build-info.json").unlink()
        self.env.commands["dpkg-query"] = (1, "")
        text = version.render(version.collect(self.env))
        self.assertIn("Channel:  none", text)
        self.assertIn("Image:    unknown", text)
        self.assertIn("no linbox-* packages", text)

    def test_stable_channel(self):
        self.env.write(sysinfo.LINBOX_SOURCES, SOURCES.replace("trixie-testing", "trixie"))
        self.assertEqual(sysinfo.channel(self.env), ("stable", "trixie"))


class TestDoctor(Base):
    def test_healthy_system_is_all_ok(self):
        s = statuses(complete(self.env))
        self.assertEqual(s.pop("quirks"), "skip")  # not in the hardware database
        self.assertEqual(set(s.values()), {"ok"})

    def test_offline_skips_network_only(self):
        s = statuses(complete(self.env), offline=True)
        self.assertEqual(s.pop("network"), "skip")
        self.assertEqual(s.pop("quirks"), "skip")
        self.assertEqual(set(s.values()), {"ok"})

    def test_network_fetches_the_configured_suite(self):
        r = doctor.check_network(self.env)
        self.assertEqual(self.env.fetched, "https://apt.linbox.in/dists/trixie-testing/InRelease")
        self.assertEqual(r.status, "ok")

    def test_missing_sources_fails(self):
        self.env.path(sysinfo.LINBOX_SOURCES).unlink()
        s = statuses(self.env)
        self.assertEqual(s["repository"], "fail")
        self.assertEqual(s["package-index"], "skip")

    def test_disabled_sources_warns(self):
        self.env.write(sysinfo.LINBOX_SOURCES, SOURCES + "Enabled: no\n")
        self.assertEqual(doctor.check_repo(self.env).status, "warn")

    def test_missing_keyring_fails(self):
        self.env.path("/usr/share/keyrings/linbox-archive-keyring.asc").unlink()
        r = doctor.check_repo(self.env)
        self.assertEqual(r.status, "fail")
        self.assertIn("linbox recovery fix repository", r.hint)

    def test_index_never_downloaded_and_stale(self):
        p = "/var/lib/apt/lists/apt.linbox.in_dists_trixie-testing_InRelease"
        self.env.write(p, "x", mtime=self.env.clock - 30 * 86400)
        self.assertEqual(doctor.check_index(self.env).status, "warn")
        self.env.path(p).unlink()
        self.assertIn("never", doctor.check_index(self.env).summary)

    def test_dpkg_audit_problem_fails(self):
        self.env.commands["dpkg"] = (0, "The following packages are only half configured:\n foo\n")
        self.assertEqual(doctor.check_packages(self.env).status, "fail")

    def test_held_packages_warn(self):
        self.env.commands["apt-mark"] = (0, "linux-image-amd64\n")
        r = doctor.check_packages(self.env)
        self.assertEqual(r.status, "warn")
        self.assertEqual(r.data["held"], ["linux-image-amd64"])

    def test_disk_thresholds_and_separate_mounts(self):
        self.env.write("/proc/self/mountinfo", "22 1 8:2 / / rw - ext4 /dev/sda2 rw\n"
                                               "23 22 8:1 / /boot rw - ext4 /dev/sda1 rw\n")
        self.env.disks["/boot"] = FakeStat(100 * 1024 ** 2, 500 * 1024 ** 2)
        r = doctor.check_disk(self.env)
        self.assertEqual(r.status, "warn")
        self.assertEqual(sorted(r.data), ["/", "/boot"])
        self.env.disks["/"] = FakeStat(GIB // 2, 100 * GIB)
        self.assertEqual(doctor.check_disk(self.env).status, "fail")

    def test_unmounted_paths_are_not_checked(self):
        self.env.disks["/home"] = FakeStat(1, 100 * GIB)  # would fail, but /home is not a mount
        self.assertEqual(doctor.check_disk(self.env).status, "ok")

    def test_memory(self):
        r = doctor.check_memory(self.env)
        self.assertTrue(r.data["zram"])
        self.env.write("/proc/meminfo", "MemTotal: 3000000 kB\nMemAvailable: 2000000 kB\nSwapTotal: 0 kB\n")
        r = doctor.check_memory(self.env)
        self.assertEqual(r.status, "warn")
        self.assertIn("swap none", r.summary)

    def test_failed_units_listed(self):
        self.env.commands["systemctl"] = (0, "foo.service loaded failed failed Foo\nbar.mount loaded failed failed B\n")
        r = doctor.check_units(self.env)
        self.assertEqual(r.status, "warn")
        self.assertEqual(r.details, ["foo.service", "bar.mount"])

    def test_units_skipped_without_systemd(self):
        os.rmdir(self.env.path("/run/systemd/system"))
        self.assertEqual(doctor.check_units(self.env).status, "skip")

    def test_network_problems_warn(self):
        self.env.dns = OSError("Name or service not known")
        self.assertEqual(doctor.check_network(self.env).status, "warn")
        self.env.dns = ["1.2.3.4"]
        self.env.http = OSError("certificate verify failed")
        self.assertIn("certificate", doctor.check_network(self.env).details[0])
        self.env.http = 404
        self.assertEqual(doctor.check_network(self.env).status, "warn")
        self.env.write("/proc/net/route", "Iface\tDestination\tGateway\tFlags\n")
        self.assertIn("offline", doctor.check_network(self.env).summary)

    def test_ipv6_only_default_route(self):
        self.env.write("/proc/net/route", "Iface\tDestination\tGateway\tFlags\n")
        self.env.write("/proc/net/ipv6_route", "0" * 32 + " 00 " + "0" * 32 + " 00 fe80" + "0" * 28
                       + " 00000400 00000001 00000000 00000003 wlan0\n")
        self.assertTrue(doctor.has_default_route(self.env))

    def test_secure_boot(self):
        self.env.write(doctor.SECURE_BOOT_VAR, b"\x06\x00\x00\x00\x00")
        self.assertEqual(doctor.check_secure_boot(self.env).status, "warn")
        os.remove(self.env.path(doctor.SECURE_BOOT_VAR))
        self.assertEqual(doctor.check_secure_boot(self.env).status, "skip")


class TestCli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = main.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_planned_commands_fail_loudly(self):
        for cmd in main.PLANNED:
            rc, out, err = self.run_cli(cmd)
            self.assertEqual(rc, main.EXIT_NOT_IMPLEMENTED)
            self.assertIn("not implemented", err)
            self.assertEqual(out, "")

    def test_no_command_is_usage_error(self):
        self.assertEqual(self.run_cli()[0], main.EXIT_USAGE)

    def test_doctor_json_on_empty_root_reports_failure(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out, _ = self.run_cli("--root", d, "doctor", "--json", "--offline")
        data = json.loads(out)
        self.assertEqual(rc, main.EXIT_DOCTOR_FAIL)
        self.assertEqual(data["summary"]["status"], "fail")
        self.assertEqual({c["check"] for c in data["checks"]},
                         {"repository", "package-index", "packages", "disk", "memory",
                          "failed-units", "network", "secure-boot", "dependencies", "security-updates",
                          "restart", "boot", "disk-health", "battery", "clock", "quirks"})

    def test_version_json(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out, _ = self.run_cli("--root", d, "version", "--json")
        self.assertEqual(rc, 0)
        self.assertIn("tool_version", json.loads(out))


if __name__ == "__main__":
    unittest.main()
