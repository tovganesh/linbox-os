"""Unit tests for linbox hardware: reading /sys, matching the database, and the report."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from linbox import hardware, main  # noqa: E402
from test_linbox import FakeEnv  # noqa: E402

KERNEL_LOG = """iwlwifi 0000:00:14.3: Direct firmware load for iwlwifi-so-a0-gf-a0-89.ucode failed with error -2
iwlwifi 0000:00:14.3: Direct firmware load for iwlwifi-so-a0-gf-a0-89.ucode failed with error -2
i915 0000:00:02.0: firmware: failed to load i915/adlp_dmc.bin (-2)
"""
LSPCI = '''0000:00:02.0 "VGA compatible controller [0300]" "Intel Corporation [8086]" "Raptor Lake-P [Iris Xe Graphics] [a7a0]" -r04 "Infinix [1234]" "Device [0001]"
0000:00:14.3 "Network controller [0280]" "Intel Corporation [8086]" "Raptor Lake PCH CNVi WiFi [51f1]" -r01 "" ""
'''


def component(status="untested", **kw):
    return dict({"status": status, "device": None, "notes": None, "workaround": None, "tests": []}, **kw)


def model(file="models/infinix/zerobook.yaml", **dmi):
    return {"file": file, "vendor": "Infinix", "model": "ZeroBook",
            "dmi": dict({"sys_vendor": None, "product_name": None, "product_sku": None, "board_name": None}, **dmi),
            "components": {"wifi": component("works"), "webcam": component("broken", notes="IPU6, no driver"),
                           "brightness": component("works-with-workaround", workaround="acpi_backlight=native"),
                           "cpu": component()},
            "known_limitations": ["The webcam does not work."]}


class HwEnv(FakeEnv):
    def __init__(self, root):
        super().__init__(root)
        self.root_user = False
        self.calls = []

    def is_root(self):
        return self.root_user

    def user(self):
        return {"name": "asha", "uid": 1000, "gid": 1000, "home": str(self.path("/home/asha")), "gecos": ""}

    def nodename(self):
        return "asha-laptop"

    def run(self, argv, timeout=30):
        self.calls.append(argv)
        if argv[0] == "journalctl":
            return (0, KERNEL_LOG) if self.root_user else (0, "")
        if argv[0] == "lspci":
            return 0, LSPCI
        return None, ""

    def link(self, path, target):
        p = self.path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.path(target).mkdir(parents=True, exist_ok=True)
        os.symlink(self.path(target), p)

    def pci(self, slot, vendor, device, cls, driver=None):
        base = "/sys/bus/pci/devices/" + slot
        for k, v in (("vendor", vendor), ("device", device), ("class", cls)):
            self.write("%s/%s" % (base, k), v + "\n")
        if driver:
            self.link(base + "/driver", "/sys/bus/pci/drivers/" + driver)


def make(root):
    e = HwEnv(root)
    for k, v in (("sys_vendor", "Infinix"), ("product_name", "ZeroBook"), ("product_sku", "ZB-13"),
                 ("board_name", "ZB13"), ("bios_version", "1.02"), ("bios_date", "03/01/2025"),
                 ("product_serial", "SERIAL-NEVER"), ("product_uuid", "0b3f1c2e-1a2b-4c3d-8e9f-001122334455")):
        e.write(hardware.DMI + k, v + "\n")
    e.write("/proc/cpuinfo", "processor\t: 0\nmodel name\t: 13th Gen Intel(R) Core(TM) i9-13900H\n")
    e.pci("0000:00:00.0", "0x8086", "0xa706", "0x060000")             # host bridge, no driver: fine
    e.pci("0000:00:02.0", "0x8086", "0xa7a0", "0x030000", "i915")
    e.pci("0000:00:14.3", "0x8086", "0x51f1", "0x028000", "iwlwifi")
    e.pci("0000:00:05.0", "0x8086", "0xa75d", "0x048000")             # IPU6: no driver
    usb = "/sys/bus/usb/devices/"
    for k, v in (("idVendor", "1d6b"), ("idProduct", "0002")):
        e.write(usb + "usb1/" + k, v)
    for k, v in (("idVendor", "0bda"), ("idProduct", "5634"), ("manufacturer", "Realtek"),
                 ("product", "Integrated Camera"), ("serial", "USBSERIAL99")):
        e.write(usb + "3-2/" + k, v + "\n")
    e.link(usb + "3-2:1.0/driver", "/sys/bus/usb/drivers/uvcvideo")
    e.link(usb + "3-2:1.1/driver", "/sys/bus/usb/drivers/uvcvideo")
    bat = "/sys/class/power_supply/BAT0/"
    for k, v in (("type", "Battery"), ("manufacturer", "SMP"), ("model_name", "L21M3P73"),
                 ("technology", "Li-poly"), ("cycle_count", "120"), ("energy_full", "44000000"),
                 ("energy_full_design", "50000000"), ("serial_number", "BATSERIAL7")):
        e.write(bat + k, v + "\n")
    e.write("/sys/class/power_supply/AC/type", "Mains\n")
    e.write("/etc/hostname", "asha-laptop\n")
    e.path("/home/asha").mkdir(parents=True)
    return e


def db(env, *models):
    env.write(hardware.DB, json.dumps({"linbox_hardware_db": 1, "models": list(models)}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = make(self.tmp.name)
        self.msgs = []

    def text(self):
        self.assertEqual(hardware.run(self.env, out=self.msgs.append), 0)
        return "\n".join(self.msgs)


class TestCollect(Base):
    def test_devices(self):
        info = hardware.collect(self.env)
        self.assertEqual(info["dmi"]["product_name"], "ZeroBook")
        self.assertNotIn("product_serial", info["dmi"])
        self.assertEqual(info["cpu"], "13th Gen Intel(R) Core(TM) i9-13900H")
        pci = {d["slot"]: d for d in info["pci"]}
        self.assertEqual(pci["0000:00:02.0"], {"slot": "0000:00:02.0", "id": "8086:a7a0", "class": "0300",
                                               "name": "Intel Corporation Raptor Lake-P [Iris Xe Graphics]",
                                               "driver": "i915"})
        self.assertIsNone(pci["0000:00:05.0"]["driver"])
        self.assertEqual(info["usb"], [{"port": "3-2", "id": "0bda:5634", "name": "Realtek Integrated Camera",
                                        "drivers": ["uvcvideo"]}])
        self.assertEqual(info["batteries"], [{"name": "BAT0", "manufacturer": "SMP", "model": "L21M3P73",
                                              "technology": "Li-poly", "cycle_count": "120", "health": 88}])
        self.assertNotIn("SERIAL", json.dumps(info))

    def test_firmware_errors_need_the_kernel_log(self):
        self.assertIsNone(hardware.firmware_errors(self.env))
        self.env.root_user = True
        self.assertEqual(hardware.firmware_errors(self.env),
                         ["iwlwifi-so-a0-gf-a0-89.ucode", "i915/adlp_dmc.bin"])

    def test_no_network(self):
        def refuse(*a, **k):
            raise AssertionError("network used")
        self.env.resolve = self.env.fetch_status = refuse
        hardware.run(self.env, out=self.msgs.append)
        self.assertEqual({c[0] for c in self.env.calls}, {"lspci", "journalctl"})


class TestMatch(unittest.TestCase):
    DMI = {"sys_vendor": "Infinix", "product_name": "ZeroBook", "product_sku": "ZB-13", "board_name": "ZB13"}

    def test_rules(self):
        unknown = model()                                    # DMI not captured yet: never matches
        broad = model("models/infinix/broad.yaml", sys_vendor="INFINIX ", product_name="zerobook")
        exact = model("models/infinix/exact.yaml", sys_vendor="Infinix", product_name="ZeroBook",
                      product_sku="ZB-13")
        other = model("models/infinix/other.yaml", sys_vendor="Infinix", product_name="ZeroBook",
                      product_sku="ZB-14")
        no_vendor = dict(model("models/x/y.yaml"), dmi={"sys_vendor": None, "product_name": "ZeroBook",
                                                        "product_sku": None, "board_name": None})
        self.assertIsNone(hardware.match([unknown, no_vendor], self.DMI))
        self.assertEqual(hardware.match([unknown, broad], self.DMI)["file"], "models/infinix/broad.yaml")
        self.assertEqual(hardware.match([broad, other, exact], self.DMI)["file"], "models/infinix/exact.yaml")
        self.assertIsNone(hardware.match([other], self.DMI))


class TestRender(Base):
    def test_unknown_model_still_lists_devices(self):
        db(self.env, model())
        t = self.text()
        self.assertIn("Computer:  Infinix ZeroBook (product sku ZB-13, board name ZB13, BIOS 1.02 03/01/2025)", t)
        self.assertIn("not in the Linbox hardware database yet (1 model(s))", t)
        self.assertIn("linbox hardware --report", t)
        self.assertIn("0000:00:02.0 [8086:a7a0] Intel Corporation Raptor Lake-P [Iris Xe Graphics], driver i915", t)
        self.assertIn("[0bda:5634] Realtek Integrated Camera, driver uvcvideo", t)
        nodriver = t.split("Without a driver:\n")[1].split("Firmware")[0]
        self.assertIn("0000:00:05.0 [8086:a75d] class 0480", nodriver)
        self.assertNotIn("00:00.0", nodriver)
        self.assertIn("not checked: the kernel log is not readable (run with sudo)", t)
        self.assertIn("Battery:   BAT0 SMP L21M3P73 Li-poly, holds 88% of its design capacity, 120 charge cycles", t)

    def test_known_model(self):
        db(self.env, model(sys_vendor="Infinix", product_name="ZeroBook"))
        t = self.text()
        self.assertIn("Database:  Infinix ZeroBook (models/infinix/zerobook.yaml)", t)
        self.assertIn("works:                 wifi", t)
        self.assertIn("broken:                webcam", t)
        self.assertIn("untested:              cpu", t)
        self.assertIn("Workaround, brightness: acpi_backlight=native", t)
        self.assertIn("Broken, webcam: IPU6, no driver", t)
        self.assertIn("  - The webcam does not work.", t)

    def test_database_missing_or_invalid(self):
        self.assertIn("Database:  not installed (sudo apt install linbox-hardware)", self.text())
        self.env.write(hardware.DB, "{not json")
        self.msgs = []
        self.assertIn("cannot be read; reinstall linbox-hardware", self.text())

    def test_json(self):
        db(self.env, model(sys_vendor="Infinix", product_name="ZeroBook"))
        hardware.run(self.env, json_out=True, out=self.msgs.append)
        doc = json.loads(self.msgs[0])
        self.assertEqual(doc["database"], {"state": "ok", "models": 1, "match": "models/infinix/zerobook.yaml"})
        self.assertEqual(doc["components"]["webcam"], "broken")
        self.assertEqual(doc["computer"]["firmware_errors"], None)


class TestReport(Base):
    def test_report(self):
        self.env.root_user = True
        db(self.env, model())
        self.assertEqual(hardware.run(self.env, save=True, out=self.msgs.append), 0, self.msgs)
        files = list(self.env.path("/home/asha").glob("linbox-hardware-*.txt"))
        self.assertEqual(len(files), 1)
        t = files[0].read_text()
        self.assertTrue(t.startswith("Linbox hardware report\n"))
        self.assertIn('dmi:\n  sys_vendor: "Infinix"\n  product_name: "ZeroBook"\n  product_sku: "ZB-13"\n'
                      '  board_name: "ZB13"', t)
        self.assertIn("i915/adlp_dmc.bin", t)
        for secret in ("SERIAL", "asha-laptop", "0b3f1c2e"):
            self.assertNotIn(secret, t)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        self.assertNotIn("sudo", " ".join(self.msgs))

    def test_report_never_replaces_a_file(self):
        target = self.env.path("/home/asha/mine.txt")
        target.write_text("keep")
        self.assertEqual(hardware.run(self.env, save=True, output=str(target), out=self.msgs.append), 1)
        self.assertEqual(target.read_text(), "keep")


class TestCli(unittest.TestCase):
    def test_option_errors(self):
        for argv in (["hardware", "--output", "x"], ["hardware", "--json", "--report"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    main.main(argv)
            self.assertEqual(cm.exception.code, main.EXIT_USAGE)


if __name__ == "__main__":
    unittest.main()
