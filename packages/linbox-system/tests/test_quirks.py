"""Unit tests for linbox hardware quirks: what is written, when, and how it is undone."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from linbox import doctor, quirks  # noqa: E402
from test_hardware import component, db, make  # noqa: E402
from test_hwtest import validator, zerobook  # noqa: E402

PARAM = {"component": "brightness", "type": "kernel_param", "value": "acpi_backlight=native",
         "reason": "the brightness keys do nothing without it"}
OPTION = {"component": "wifi", "type": "modprobe", "value": "options iwlwifi power_save=0",
          "reason": "Wi-Fi drops after a few minutes with power saving"}
PACKAGE = {"component": "webcam", "type": "package", "value": "firmware-misc-nonfree",
           "reason": "the camera needs its firmware"}
TEST = [{"date": "2026-12-24", "build": "b2", "kernel": "6.12.0", "tester": "dev",
         "report": "hardware/reports/infinix/zerobook-i9-13900h-2026-12-24.txt"}]


def with_quirks(*qs):
    m = zerobook(sys_vendor="Infinix", product_name="ZeroBook")
    m["components"]["brightness"] = component("works-with-workaround", workaround="acpi_backlight=native",
                                              tests=TEST)
    m["components"]["wifi"] = component("works-with-workaround", workaround="power_save=0", tests=TEST)
    m["components"]["webcam"] = component("partial", notes="no picture without firmware", tests=TEST)
    m["quirks"] = list(qs)
    return m


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        e = self.env = make(self.tmp.name)
        e.root_user = True
        self.live, self.msgs, self.answers, self.packages = [], [], [], set()
        e.run_live = lambda argv, extra_env=None, timeout=None, cwd=None: self.live.append(argv) or 0
        e.ask = lambda prompt: self.answers.pop(0) if self.answers else ""
        e.run = self.run_cmd
        e.write("/boot/grub/grub.cfg", "")
        e.write("/usr/sbin/update-grub", "")
        e.write("/usr/sbin/update-initramfs", "")
        e.write("/boot/initrd.img-6.12.0-test-amd64", "")

    def run_cmd(self, argv, timeout=30):
        if argv[0] == "dpkg-query":
            return 0, "".join("%s\tii \n" % p for p in argv[4:] if p in self.packages)
        return None, ""

    def apply(self, **kw):
        return quirks.apply(self.env, out=self.msgs.append, **kw)


class TestFiles(Base):
    def test_files_and_rebuild(self):
        db(self.env, with_quirks(PARAM, OPTION))
        self.assertEqual(self.apply(files_only=True), 0)
        grub = self.env.read_text(quirks.GRUB_FILE)
        self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT acpi_backlight=native"', grub)
        self.assertIn("Infinix ZeroBook (models/infinix/zerobook-i9-13900h.yaml", grub)
        mp = self.env.read_text(quirks.MODPROBE_FILE)
        self.assertIn("options iwlwifi power_save=0\n", mp)
        self.assertIn("# wifi: Wi-Fi drops", mp)
        self.assertEqual(self.live, [["update-grub"], ["update-initramfs", "-u"]])
        # A second run changes nothing and rebuilds nothing.
        self.live, self.msgs = [], []
        self.assertEqual(self.apply(files_only=True), 0)
        self.assertEqual(self.live, [])
        self.assertEqual(self.msgs, [])

    def test_quirk_removed_from_the_database(self):
        db(self.env, with_quirks(PARAM, OPTION))
        self.apply(files_only=True)
        db(self.env, with_quirks(OPTION))
        self.live = []
        self.apply(files_only=True)
        self.assertIsNone(self.env.read_text(quirks.GRUB_FILE))
        self.assertEqual(self.live, [["update-grub"]])

    def test_no_match_writes_nothing(self):
        db(self.env, with_quirks(PARAM))
        self.env.write("/sys/class/dmi/id/product_name", "OtherBook\n")
        self.assertEqual(self.apply(files_only=True), 0)
        self.assertFalse(self.env.exists(quirks.GRUB_FILE))
        self.assertEqual(self.live, [])

    def test_needs_root(self):
        self.env.root_user = False
        self.assertEqual(self.apply(), quirks.EXIT_STOPPED)

    def test_target_is_written_but_not_rebuilt(self):
        db(self.env, with_quirks(PARAM))
        target_dir = tempfile.TemporaryDirectory()
        self.addCleanup(target_dir.cleanup)
        target = make(target_dir.name)
        self.assertEqual(self.apply(files_only=True, target=target), 0)
        self.assertIn("acpi_backlight=native", target.read_text(quirks.GRUB_FILE))
        self.assertFalse(self.env.exists(quirks.GRUB_FILE))
        self.assertEqual(self.live, [])

    def test_off_and_on(self):
        db(self.env, with_quirks(PARAM))
        self.apply(files_only=True)
        self.assertEqual(quirks.turn(self.env, False, out=self.msgs.append), 0)
        self.assertFalse(self.env.exists(quirks.GRUB_FILE))
        self.live = []
        self.apply(files_only=True)  # an update while they are off
        self.assertFalse(self.env.exists(quirks.GRUB_FILE))
        self.assertIn("turned off", quirks.render(quirks.status(self.env)))
        self.assertEqual(quirks.turn(self.env, True, out=self.msgs.append), 0)
        self.assertTrue(self.env.exists(quirks.GRUB_FILE))


class TestPackages(Base):
    def test_asks_before_installing(self):
        db(self.env, with_quirks(PACKAGE))
        self.assertEqual(self.apply(files_only=True), 0)  # the installer and updates: never packages
        self.assertEqual(self.live, [])
        self.answers = ["n"]
        self.assertEqual(self.apply(), quirks.EXIT_STOPPED)
        self.assertEqual(self.live, [])
        self.answers = ["y"]
        self.assertEqual(self.apply(), 0)
        self.assertEqual(self.live, [["apt-get", "install", "-y", "--no-install-recommends",
                                      "firmware-misc-nonfree"]])

    def test_installed_is_applied(self):
        db(self.env, with_quirks(PACKAGE))
        self.packages = {"firmware-misc-nonfree"}
        st = quirks.status(self.env)
        self.assertEqual(st["packages_missing"], [])
        self.assertTrue(st["quirks"][0]["applied"])
        self.assertEqual(self.apply(), 0)
        self.assertEqual(self.live, [])


class TestReport(Base):
    def test_render_and_doctor(self):
        r = doctor.check_quirks(self.env)
        self.assertEqual(r.status, "skip")
        db(self.env, with_quirks(PARAM, PACKAGE))
        t = quirks.render(quirks.status(self.env))
        self.assertIn("[pending] kernel_param acpi_backlight=native", t)
        self.assertIn("for brightness: the brightness keys do nothing without it", t)
        self.assertIn("sudo linbox hardware quirks apply", t)
        r = doctor.check_quirks(self.env)
        self.assertEqual((r.status, r.summary), ("warn", "2 of 2 not applied for Infinix ZeroBook"))
        self.answers = ["y"]
        self.apply()
        self.packages = {"firmware-misc-nonfree"}
        self.assertEqual(doctor.check_quirks(self.env).status, "ok")

    def test_none(self):
        db(self.env, with_quirks())
        self.assertIn("needs none", quirks.render(quirks.status(self.env)))


class TestValidator(unittest.TestCase):
    def setUp(self):
        self.mod = validator()
        if self.mod is None:
            self.skipTest("no PyYAML or validator")

    def errors(self, *qs):
        m = {k: v for k, v in with_quirks(*qs).items() if k != "file"}
        for c in m["components"].values():
            for t in c["tests"]:
                t["date"] = __import__("datetime").date(2026, 12, 24)
        return self.mod.check_model("models/infinix/zerobook-i9-13900h.yaml", m)

    def test_good(self):
        self.assertEqual(self.errors(PARAM, OPTION, PACKAGE), [])

    def test_bad(self):
        cases = [
            (dict(PARAM, value="init=/bin/sh"), "not allowed"),
            (dict(PARAM, value="mitigations=off"), "not allowed"),
            (dict(PARAM, value='quiet" splash'), "not a valid kernel_param"),
            (dict(OPTION, value="install iwlwifi /bin/true"), "not a valid modprobe"),
            (dict(PACKAGE, value="Bad_Name"), "not a valid package"),
            (dict(PARAM, component="cpu"), "cpu has status untested"),
            (dict(PARAM, component="wlan"), "is not a component"),
            (dict(PARAM, type="backports_kernel"), "not supported yet"),
            (dict(PARAM, reason=""), "reason must say why"),
            ({"component": "wifi", "type": "modprobe"}, "must have exactly"),
        ]
        for q, msg in cases:
            errs = self.errors(q)
            self.assertTrue(any(msg in e for e in errs), (q, errs))
        self.assertTrue(any("the same quirk twice" in e for e in self.errors(PARAM, PARAM)))


if __name__ == "__main__":
    unittest.main()
