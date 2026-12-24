"""Unit tests for linbox hardware test: detection, the conversation, and the files it saves."""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from linbox import hardware, hwtest, main  # noqa: E402
from test_hardware import component, db, make  # noqa: E402

VALIDATOR = Path(__file__).resolve().parents[2] / "linbox-hardware" / "hardware-db"


def validator():
    """The hardware database validator from the linbox-hardware source, or None (no PyYAML,
    or this package is built on its own)."""
    if importlib.util.find_spec("yaml") is None or not VALIDATOR.exists():
        return None
    loader = importlib.machinery.SourceFileLoader("hardware_db", str(VALIDATOR))
    spec = importlib.util.spec_from_loader("hardware_db", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def zerobook(**dmi):
    comps = {c: component() for c in hwtest.COMPONENTS}
    comps["webcam"] = component("broken", notes="IPU6, no driver", device="8086:a75d",
                                tests=[{"date": "2026-12-01", "build": "b1", "kernel": "6.12.0",
                                        "tester": "dev", "report": "hardware/reports/x.txt"}])
    return {"file": "models/infinix/zerobook-i9-13900h.yaml", "schema": 1, "vendor": "Infinix",
            "model": "ZeroBook", "role": "development",
            "dmi": dict({"sys_vendor": None, "product_name": None, "product_sku": None, "board_name": None}, **dmi),
            "specs": {"cpu": "Intel Core i9-13900H", "ram": "32 GB", "storage": "NVMe SSD"},
            "components": comps, "known_limitations": []}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        e = self.env = make(self.tmp.name)
        e.interactive = lambda: True
        e.create_new = self.create_new
        self.answers, self.prompts, self.msgs, self.files = [], [], [], {}
        e.ask_line = self.ask_line
        e.write("/sys/class/net/wlp0s20f3/wireless/.keep", "")
        e.link("/sys/class/net/wlp0s20f3/device/driver", "/sys/bus/pci/drivers/iwlwifi")
        e.write("/sys/class/backlight/intel_backlight/brightness", "100\n")
        e.write("/sys/class/drm/card1-eDP-1/status", "connected\n")
        e.write("/sys/class/drm/card1-HDMI-A-1/status", "disconnected\n")
        e.write("/sys/power/mem_sleep", "s2idle [deep]\n")
        e.write("/proc/bus/input/devices", 'I: Bus=0018\nN: Name="SYNA1234:00 06CB:CE26 Touchpad"\n\n'
                                           'N: Name="AT Translated Set 2 keyboard"\n')
        e.write("/proc/asound/cards", " 0 [PCH            ]: HDA-Intel - HDA Intel PCH\n")
        e.write("/proc/meminfo", "MemTotal:       32617052 kB\n")

    def create_new(self, p, content, owner=None):
        if p in self.files:
            raise FileExistsError(p)
        self.files[p] = content.decode("utf-8")

    def ask_line(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else None

    def run_test(self, answers):
        self.answers = list(answers)
        return hwtest.run(self.env, output_dir="/out", out=self.msgs.append)

    def saved(self, ext):
        [(path, text)] = [(p, t) for p, t in self.files.items() if p.endswith(ext)]
        return path, text


class TestDetect(Base):
    def test_found(self):
        f = hwtest.detect(self.env, hardware.collect(self.env))
        self.assertEqual(f["gpu_integrated"][:2], (True, "8086:a7a0 i915"))
        self.assertEqual(f["gpu_discrete"][0], False)
        self.assertEqual(f["wifi"][:2], (True, "8086:51f1 iwlwifi"))
        self.assertIn("interface wlp0s20f3, driver iwlwifi", f["wifi"][2])
        self.assertEqual(f["webcam"][:2], (True, "USB 0bda:5634 uvcvideo"))
        self.assertEqual(f["ethernet"][0], False)
        self.assertEqual(f["trackpoint"][0], False)
        self.assertEqual(f["touchpad"][0], True)
        self.assertEqual(f["brightness"][2], ["backlight intel_backlight"])
        self.assertEqual(f["display_internal"][2], ["connector eDP-1 (connected)"])
        self.assertEqual(f["display_external_hdmi"][2], ["connector HDMI-A-1 (disconnected)"])
        self.assertIn("s2idle [deep]", f["suspend_resume"][2][0])
        self.assertEqual(f["battery"][0], True)
        self.assertEqual(f["charge_thresholds"][0], False)
        self.assertEqual(f["speakers"][2], ["sound card: HDA-Intel - HDA Intel PCH"])
        self.assertEqual(set(f), set(hwtest.COMPONENTS))

    def test_ipu_camera(self):
        import shutil
        shutil.rmtree(self.env.path("/sys/bus/usb/devices/3-2"))
        self.env.pci("0000:00:05.0", "0x8086", "0xa75d", "0x048000", "intel-ipu6")
        f = hwtest.detect(self.env, hardware.collect(self.env))
        self.assertEqual(f["webcam"][:2], (True, "8086:a75d intel-ipu6"))
        self.assertTrue(any("IPU6 driver stack" in x for x in f["webcam"][2]))


class TestRun(Base):
    def test_needs_a_terminal(self):
        self.env.interactive = lambda: False
        self.assertEqual(self.run_test([]), hwtest.EXIT_STOPPED)
        self.assertEqual(self.files, {})

    def test_new_model(self):
        # Vendor and model (Enter: from DMI), the tester, the components in order (Enter
        # skips), then a limitation.
        answers = ["", "", "asha-tests",
                   "w", "w", "n",                                        # cpu, gpus
                   "a", "options iwlwifi power_save=0", "", "", "",      # wifi, bluetooth, ethernet
                   "b", "no picture", "", "", "",                        # webcam, sound
                   "w", "", "", "",                                      # displays, brightness
                   "", "", "", "",                                       # input
                   "p", "deep sleep loses Wi-Fi", "",                    # suspend, hibernate
                   "", "", "", "", "", "", "", "",                       # the rest
                   "No hibernation.", ""]
        self.assertEqual(self.run_test(answers), 0, "\n".join(self.msgs))
        ypath, y = self.saved(".yaml")
        rpath, r = self.saved(".txt")
        self.assertTrue(ypath.startswith("/out/linbox-model-infinix-zerobook-"))
        self.assertTrue(rpath.startswith("/out/linbox-hardware-test-infinix-zerobook-"))
        self.assertIn('  product_name: "ZeroBook"', y)
        self.assertIn("role: community", y)
        self.assertIn('  ram: "31 GB"', y)
        self.assertIn('  - "No hibernation."', y)
        self.assertIn("hardware/compatibility/models/infinix/zerobook.yaml", "\n".join(self.msgs))
        report = "hardware/reports/infinix/zerobook-"
        mod = validator()
        if mod is None:
            self.skipTest("no PyYAML or validator to check the model file")
        import yaml
        m = yaml.safe_load(y)
        self.assertEqual(mod.check_model("models/infinix/zerobook.yaml", m), [])
        c = m["components"]
        self.assertEqual(c["cpu"]["status"], "works")
        self.assertEqual(c["gpu_discrete"]["status"], "not-present")  # answered n
        self.assertEqual(c["wifi"]["status"], "works-with-workaround")
        self.assertEqual(c["wifi"]["workaround"], "options iwlwifi power_save=0")
        self.assertEqual(c["wifi"]["device"], "8086:51f1 iwlwifi")
        self.assertEqual(c["bluetooth"]["status"], "untested")        # Enter: skipped
        self.assertEqual(c["webcam"]["notes"], "no picture")
        self.assertEqual(c["suspend_resume"]["notes"], "deep sleep loses Wi-Fi")
        t = c["cpu"]["tests"][0]
        self.assertEqual(t["tester"], "asha-tests")
        self.assertEqual(t["kernel"], "6.12.0-test-amd64")
        self.assertEqual(t["build"], "not a Linbox OS image")
        self.assertTrue(t["report"].startswith(report))
        self.assertIn("  wifi                   works-with-workaround", r)
        self.assertIn("      workaround: options iwlwifi power_save=0", r)
        self.assertNotIn("asha-laptop", r)

    def test_known_model_without_dmi_keeps_its_history(self):
        db(self.env, zerobook())
        # Pick model 1, tester, webcam (7th) works now, quit at the 8th.
        answers = ["1", "dev2"] + ["s"] * 6 + ["w", "q", ""]
        self.assertEqual(self.run_test(answers), 0, "\n".join(self.msgs))
        _, y = self.saved(".yaml")
        _, r = self.saved(".txt")
        self.assertIn('  sys_vendor: "Infinix"', y)  # filled in from this computer
        self.assertIn("Not asked (stopped early): microphone", r)
        self.assertIn("hardware/compatibility/models/infinix/zerobook-i9-13900h.yaml", "\n".join(self.msgs))
        mod = validator()
        if mod is None:
            self.skipTest("no PyYAML or validator to check the model file")
        import yaml
        m = yaml.safe_load(y)
        self.assertEqual(mod.check_model("models/infinix/zerobook-i9-13900h.yaml", m), [])
        w = m["components"]["webcam"]
        self.assertEqual(w["status"], "works")
        self.assertIsNone(w["notes"])              # the broken notes are stale
        self.assertEqual(w["device"], "USB 0bda:5634 uvcvideo")
        self.assertEqual([t["tester"] for t in w["tests"]], ["dev", "dev2"])
        self.assertEqual(m["role"], "development")

    def test_matched_model(self):
        db(self.env, zerobook(sys_vendor="Infinix", product_name="ZeroBook"))
        self.assertEqual(self.run_test(["dev", "q", ""]), 0)
        self.assertIn("This computer is in the database: Infinix ZeroBook "
                      "(models/infinix/zerobook-i9-13900h.yaml).", self.msgs)

    def test_end_of_input_saves_nothing(self):
        self.assertEqual(self.run_test(["", "", "asha", "w"]), hwtest.EXIT_STOPPED)
        self.assertEqual(self.files, {})
        self.assertIn("Stopped; nothing was saved.", self.msgs)


class TestYaml(unittest.TestCase):
    def test_quoting(self):
        self.assertEqual(hwtest.q(None), "null")
        self.assertEqual(hwtest.q('say "no": yes'), '"say \\"no\\": yes"')
        self.assertEqual(hwtest.slug("Dell Inc. / Latitude 7490"), "dell-inc-latitude-7490")


class TestCli(unittest.TestCase):
    def test_usage(self):
        for argv in (["hardware", "test", "--json"], ["hardware", "test", "--report"]):
            with open(os.devnull, "w") as null:
                old, sys.stderr = sys.stderr, null
                try:
                    with self.assertRaises(SystemExit) as cm:
                        main.main(argv)
                finally:
                    sys.stderr = old
            self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
