"""Unit tests for doctor's checks of updates, restart, clock, disk health and battery."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from linbox import doctor  # noqa: E402
from test_linbox import healthy  # noqa: E402

VER = "6.12.0-test-amd64"  # healthy()'s running kernel
DAY = 86400
ON = "APT::Periodic=\nAPT::Periodic::Update-Package-Lists=1\nAPT::Periodic::Unattended-Upgrade=1\n"
U = "org.freedesktop.UDisks2."


def drive(model="Disk", removable=False, **interfaces):
    """One UDisks2 drive object, as busctl --json prints it."""
    obj = {U + "Drive": {"Model": model, "Removable": removable, "Serial": "SECRET123"}, **{
        U + {"ata": "Drive.Ata", "nvme": "NVMe.Controller"}[k]: v for k, v in interfaces.items()}}
    return {i: {k: {"type": "x", "data": v} for k, v in props.items()} for i, props in obj.items()}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = healthy(self.tmp.name)


class TestRestart(Base):
    def kernel(self, ver):
        self.env.write("/boot/vmlinuz-" + ver, "k")
        self.env.write("/usr/lib/modules/%s/modules.dep" % ver, "")

    def check(self):
        return doctor.check_restart(self.env)

    def test_versions_sort_by_number(self):
        vers = ["6.12.117+deb13-amd64", "6.12.9+deb13-amd64", "6.12.73+deb13.1-amd64", "6.12.73+deb13-amd64"]
        self.assertEqual(sorted(vers, key=doctor.version_key),
                         ["6.12.9+deb13-amd64", "6.12.73+deb13-amd64", "6.12.73+deb13.1-amd64", "6.12.117+deb13-amd64"])

    def test_newest_kernel_running(self):
        self.kernel(VER)
        self.kernel("6.11.9-test-amd64")
        self.assertEqual(self.check().status, "ok")

    def test_newer_kernel_waits(self):
        self.kernel(VER)
        self.kernel("6.12.10-test-amd64")
        r = self.check()
        self.assertEqual(r.status, "warn")
        self.assertIn("6.12.10-test-amd64", r.summary)

    def test_flag_names_the_packages(self):
        self.kernel(VER)
        self.env.write("/run/reboot-required", "")
        self.env.write("/run/reboot-required.pkgs", "libc6\ndbus\nlibc6\n")
        r = self.check()
        self.assertEqual((r.status, r.details), ("warn", ["Updated: dbus libc6"]))

    def test_no_kernel(self):
        self.assertEqual(self.check().status, "skip")


class TestSecurityUpdates(Base):
    STAMP = "/var/lib/apt/periodic/unattended-upgrades-stamp"

    def check(self, conf=ON):
        self.env.commands["apt-config"] = (0, conf)
        return doctor.check_security_updates(self.env)

    def test_on(self):
        self.assertIn("not run yet", self.check().summary)
        self.env.write(self.STAMP, "", mtime=self.env.clock - 2 * DAY)
        r = self.check()
        self.assertEqual((r.status, r.summary), ("ok", "automatic, last ran 2 days ago"))

    def test_old(self):
        self.env.write(self.STAMP, "", mtime=self.env.clock - 30 * DAY)
        self.assertEqual(self.check().status, "warn")

    def test_off(self):
        for conf in ("", ON.replace("Upgrade=1", "Upgrade=0"), ON + "APT::Periodic::Enable=0\n"):
            self.assertEqual(self.check(conf).status, "warn")

    def test_timer_off(self):
        self.env.commands["systemctl"] = (1, "")
        self.assertIn("timer", self.check().summary)


class TestClock(Base):
    def check(self, can="yes", on="yes", synced="yes"):
        self.env.commands["timedatectl"] = (0, "Timezone=Asia/Kolkata\nCanNTP=%s\nNTP=%s\nNTPSynchronized=%s\n"
                                            % (can, on, synced))
        return doctor.check_clock(self.env)

    def test_states(self):
        self.assertEqual(self.check().status, "ok")
        self.assertIn("not synchronized yet", self.check(synced="no").summary)
        self.assertIn("turned off", self.check(on="no", synced="no").summary)
        self.assertIn("no time service", self.check(can="no", on="no", synced="no").summary)

    def test_synchronized_by_something_else(self):  # a virtual machine's host, for example
        self.assertEqual(self.check(can="no", on="no").status, "ok")

    def test_no_timedatectl(self):
        self.assertEqual(doctor.check_clock(self.env).status, "skip")


class TestDiskHealth(Base):
    def check(self, *drives):
        objects = {"/org/freedesktop/UDisks2/drives/d%d" % i: d for i, d in enumerate(drives)}
        objects["/org/freedesktop/UDisks2/block_devices/sda"] = {U + "Block": {}}
        self.env.commands["busctl"] = (0, json.dumps({"type": "a{oa{sa{sv}}}", "data": [objects]}))
        return doctor.check_disk_health(self.env)

    def ata(self, **kw):
        return drive("SSD", ata={"SmartUpdated": 1, "SmartFailing": False, "SmartNumBadSectors": 0, **kw})

    def test_healthy(self):
        r = self.check(self.ata(), drive("NVMe", nvme={"SmartUpdated": 1, "SmartCriticalWarning": []}))
        self.assertEqual((r.status, r.details), ("ok", ["SSD: healthy", "NVMe: healthy"]))

    def test_failing(self):
        for d in (self.ata(SmartFailing=True),
                  drive("N", nvme={"SmartUpdated": 1, "SmartCriticalWarning": ["spare"]})):
            r = self.check(self.ata(), d)
            self.assertEqual(r.status, "fail")
            self.assertIn("Back up", r.hint)

    def test_warnings(self):
        for d in (self.ata(SmartNumBadSectors=3),
                  drive("N", nvme={"SmartUpdated": 1, "SmartCriticalWarning": ["temperature"]})):
            self.assertEqual(self.check(d).status, "warn")

    def test_unknown_bad_sector_count(self):
        self.assertEqual(self.check(self.ata(SmartNumBadSectors=-1)).status, "ok")

    def test_nothing_to_read(self):
        for d in (drive("QEMU"), self.ata(SmartUpdated=0, SmartFailing=True),
                  drive("USB", removable=True, ata={"SmartUpdated": 1})):
            self.assertEqual(self.check(d).status, "skip")
        for answer in ((1, ""), (0, "junk"), (0, "{}"), (None, "")):
            self.env.commands["busctl"] = answer
            self.assertEqual(doctor.check_disk_health(self.env).status, "skip")

    def test_no_serial_numbers(self):
        for d in (self.ata(SmartFailing=True), drive("", ata={"SmartUpdated": 1})):
            self.assertNotIn("SECRET", json.dumps(self.check(d).as_dict()))
        self.assertNotIn("drives/", json.dumps(self.check(drive("", ata={"SmartUpdated": 1})).as_dict()))


class TestBattery(Base):
    def battery(self, name="BAT0", **attrs):
        for k, v in {"type": "Battery", **attrs}.items():
            self.env.write("/sys/class/power_supply/%s/%s" % (name, k), "%s\n" % v)
        return doctor.check_battery(self.env)

    def test_levels(self):
        self.assertEqual(self.battery(energy_full=45000, energy_full_design=50000, cycle_count=212).status, "ok")
        r = self.battery(energy_full=20000, energy_full_design=50000)
        self.assertEqual((r.status, r.data["batteries"][0]["health_percent"]), ("warn", 40))
        self.assertIn("212 charge cycles", r.details[0])

    def test_charge_units_and_the_worst_of_two(self):
        self.battery(charge_full=4000, charge_full_design=4000)
        r = self.battery("BAT1", energy_full=10, energy_full_design=50)
        self.assertIn("20%", r.summary)
        self.assertEqual(len(r.details), 2)

    def test_not_a_laptop_battery(self):
        self.assertEqual(doctor.check_battery(self.env).status, "skip")
        self.assertEqual(self.battery("mouse", scope="Device", energy_full=1, energy_full_design=50).status, "skip")
        self.assertEqual(self.battery(energy_full_design=0, energy_full=5).status, "skip")


if __name__ == "__main__":
    unittest.main()
