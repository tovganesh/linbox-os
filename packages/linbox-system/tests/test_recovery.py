"""Unit tests for `linbox recovery` and its repairs."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from linbox import doctor, main, recovery, sysinfo  # noqa: E402
from test_linbox import GIB, SOURCES, FakeStat, healthy  # noqa: E402
from test_update import UpdateEnv  # noqa: E402

VER = "6.12.0-test-amd64"
KEY = "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
INSTALL = "Inst newdep (1.0-1 Debian:13.8/stable [all])\n"
REMOVE = "Remv broken [1.0-1]\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = env = healthy(self.tmp.name)
        UpdateEnv(env)
        env.commands["apt-get"] = (0, "")
        env.write("/var/lib/dpkg/status", "Package: x\n")
        env.write("/boot/vmlinuz-" + VER, "k")
        env.write("/boot/initrd.img-" + VER, "i")
        env.write("/usr/lib/modules/%s/modules.dep" % VER, "")
        env.write(doctor.GRUB_CFG, "linux /boot/vmlinuz-%s root=UUID=1\n" % VER)
        env.write(doctor.SHIM, "s")
        env.write(sysinfo.KEYRING_COPY, KEY)
        env.write(sysinfo.SOURCES_COPY, SOURCES)
        self.lines = []

    def fix(self, what, **kw):
        return recovery.fix(self.env, what, out=self.lines.append, **kw)

    def text(self):
        return "\n".join(self.lines)

    def calls(self):
        return [argv for argv, _ in self.env.live]

    def status(self, check):
        return {r.check: r for r in doctor.run_all(self.env, offline=True)}[check]


class TestGuide(Base):
    def test_healthy(self):
        results = doctor.run_all(self.env, offline=True)
        self.assertEqual([r.check for r in results if r.status in ("warn", "fail")], [])
        self.assertIn("No problems found", recovery.render(results))
        self.assertEqual(self.calls(), [])

    def test_each_problem_names_its_repair(self):
        for check, broken, fix in (
                ("packages", lambda: self.env.commands.update(dpkg=(0, "foo is half-configured\n")), "packages"),
                ("dependencies", lambda: self.env.commands.update({"apt-get": (0, INSTALL)}), "packages"),
                ("boot", lambda: self.env.path("/boot/initrd.img-" + VER).unlink(), "boot"),
                ("repository", lambda: self.env.path(sysinfo.LINBOX_SOURCES).unlink(), "repository")):
            with self.subTest(check):
                broken()
                r = self.status(check)
                self.assertEqual(r.status, "fail")
                self.assertEqual(recovery.repair_for(r), fix)
                self.assertIn("fix " + fix, recovery.render([r]).split("Repairs (")[0])

    def test_held_packages_have_no_repair(self):
        self.env.commands["apt-mark"] = (0, "firefox-esr\n")
        self.assertIsNone(recovery.repair_for(self.status("packages")))

    def test_boot_problems(self):
        self.env.write(doctor.GRUB_CFG, "")
        self.assertIn("missing or empty", self.status("boot").summary)
        self.env.write(doctor.GRUB_CFG, "menuentry x\n")
        self.assertIn("not in the GRUB menu", self.status("boot").summary)

    def test_missing_shim_is_reported_to_root_without_a_repair(self):
        self.env.path(doctor.SHIM).unlink()
        r = self.status("boot")
        self.assertEqual(r.status, "fail")
        self.assertIsNone(recovery.repair_for(r))
        self.env.root_user = False  # cannot see into /boot/efi
        self.assertEqual(self.status("boot").status, "ok")

    def test_container_has_nothing_to_boot(self):
        self.env.path("/boot/vmlinuz-" + VER).unlink()
        self.env.path(doctor.GRUB_CFG).unlink()
        self.env.path("/boot/grub").rmdir()
        self.assertEqual(self.status("boot").status, "skip")

    def test_live_session_is_skipped(self):
        self.env.path("/usr/lib/live/boot").mkdir(parents=True)
        self.env.path(doctor.GRUB_CFG).unlink()
        self.assertEqual(self.status("boot").status, "skip")

    def test_changed_keyring(self):
        self.env.write(sysinfo.KEYRING, KEY + "more")
        self.assertEqual(doctor.check_repo(self.env).status, "fail")


class TestPackages(Base):
    def test_nothing_to_do(self):
        self.assertEqual(self.fix("packages", yes=True), 0)
        self.assertEqual(self.calls(), [])
        self.assertIn("Nothing to repair", self.text())

    def broken(self, plan=""):
        """dpkg --audit reports a package until dpkg --configure; apt plans PLAN until -f install."""
        def run(argv, timeout=30):
            done = [c[0] for c in self.calls()]
            if argv[0] == "dpkg":
                return 0, "" if "dpkg" in done else "foo: not configured\n"
            if argv[0] == "apt-get":
                return 0, "" if "apt-get" in done else plan
            return self.env.commands.get(argv[0], (None, ""))
        self.env.run = run

    def test_configure_only(self):
        self.broken()
        self.assertEqual(self.fix("packages", yes=True), 0)
        self.assertEqual(self.calls(), [["dpkg", "--force-confdef", "--force-confold", "--configure", "-a"]])

    def test_dependencies_install_without_removing(self):
        self.broken(INSTALL)
        self.env.answers = ["y", "y"]
        self.assertEqual(self.fix("packages"), 0)
        self.assertEqual(self.calls()[0], ["dpkg", "--configure", "-a"])
        self.assertIn("--no-remove", self.calls()[1])

    def test_yes_never_approves_removals(self):
        self.env.commands["apt-get"] = (0, REMOVE)
        self.assertEqual(self.fix("packages", yes=True), recovery.EXIT_STOPPED)
        self.assertEqual(self.calls(), [])

    def test_removals_need_a_typed_yes(self):
        for answer, ran in (("y", False), ("yes", True)):
            with self.subTest(answer):
                self.env.live.clear()
                self.broken(REMOVE)
                self.env.answers = ["y", answer]
                self.assertEqual(self.fix("packages"), 0 if ran else recovery.EXIT_FAILED)
                self.assertEqual(["apt-get" in c for c in self.calls()], [False, True] if ran else [False])

    def test_declined_or_no_terminal(self):
        self.broken()
        self.assertEqual(self.fix("packages"), recovery.EXIT_STOPPED)
        self.env.tty = False
        self.assertEqual(self.fix("packages"), recovery.EXIT_STOPPED)
        self.assertEqual(self.calls(), [])

    def test_interrupted_journal(self):
        self.env.write("/var/lib/dpkg/updates/0001", "x")
        self.assertEqual(self.fix("packages", yes=True), recovery.EXIT_FAILED)  # the fake dpkg leaves it there
        self.assertEqual(self.calls()[0][0], "dpkg")

    def test_full_disk_stops_it(self):
        self.broken()
        self.env.disks["/"] = FakeStat(GIB // 2, 100 * GIB)
        self.assertEqual(self.fix("packages", yes=True), recovery.EXIT_STOPPED)
        self.assertEqual(self.calls(), [])

    def test_apt_cannot_plan(self):
        self.env.commands["apt-get"] = (100, "E: broken sources\n")
        self.assertEqual(self.fix("packages", yes=True), recovery.EXIT_FAILED)
        self.assertIn("broken sources", self.text())


class TestBoot(Base):
    def test_rebuilds(self):
        self.assertEqual(self.fix("boot", yes=True), 0)
        self.assertEqual(self.calls(), [["update-initramfs", "-u", "-k", VER], ["update-grub"]])

    def test_missing_initramfs_is_created_and_checked(self):
        self.env.path("/boot/initrd.img-" + VER).unlink()
        self.assertEqual(self.fix("boot", yes=True), recovery.EXIT_FAILED)  # the fake command made none
        self.assertEqual(self.calls()[0], ["update-initramfs", "-c", "-k", VER])

    def test_kernel_without_modules_is_left_alone(self):
        self.env.write("/boot/vmlinuz-5.0-custom", "k")
        self.assertEqual(self.fix("boot", yes=True), 0)
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("Left alone: kernel 5.0-custom", self.text())

    def test_failure_stops(self):
        self.env.live_rc[VER] = 1
        self.assertEqual(self.fix("boot", yes=True), recovery.EXIT_FAILED)
        self.assertEqual(len(self.calls()), 1)

    def test_not_in_the_live_session(self):
        self.env.path("/usr/lib/live/boot").mkdir(parents=True)
        self.assertEqual(self.fix("boot", yes=True), recovery.EXIT_STOPPED)
        self.assertEqual(self.calls(), [])

    def test_asks(self):
        self.env.answers = ["n"]
        self.assertEqual(self.fix("boot"), recovery.EXIT_STOPPED)
        self.assertEqual(self.calls(), [])


class TestRepository(Base):
    def sources(self):
        return self.env.read_text(sysinfo.LINBOX_SOURCES)

    def test_healthy_only_checks(self):
        self.assertEqual(self.fix("repository", yes=True), 0)
        self.assertEqual([c[-1] for c in self.calls()], ["update"])
        self.assertFalse(self.env.exists(recovery.BACKUPS))

    def test_missing_files_come_back(self):
        self.env.path(sysinfo.LINBOX_SOURCES).unlink()
        self.env.path(sysinfo.KEYRING).unlink()
        self.assertEqual(self.fix("repository", yes=True), 0)
        self.assertEqual(self.sources(), SOURCES)
        self.assertEqual(self.env.read_text(sysinfo.KEYRING), KEY)
        self.assertEqual(self.env.path(sysinfo.KEYRING).stat().st_mode & 0o777, 0o644)
        self.assertFalse(self.env.exists(recovery.BACKUPS))  # there was nothing to keep

    def test_replaced_files_are_kept_and_so_is_the_channel(self):
        old = "Enabled: no\n" + SOURCES.split("\n", 1)[1].replace("trixie-testing", "trixie")
        self.env.write(sysinfo.LINBOX_SOURCES, old)
        self.env.write(sysinfo.KEYRING, "junk")
        self.assertEqual(self.fix("repository", yes=True), 0)
        self.assertEqual(sysinfo.channel(self.env), ("stable", "trixie"))
        [directory] = self.env.path(recovery.BACKUPS).iterdir()
        self.assertEqual((directory / sysinfo.LINBOX_SOURCES[1:]).read_text(), old)
        self.assertEqual((directory / sysinfo.KEYRING[1:]).read_text(), "junk")

    def test_a_working_edited_source_is_left_alone(self):
        edited = SOURCES + "Architectures: amd64\n"
        self.env.write(sysinfo.LINBOX_SOURCES, edited)
        self.assertEqual(self.fix("repository", yes=True), 0)
        self.assertEqual(self.sources(), edited)

    def test_declined(self):
        self.env.path(sysinfo.LINBOX_SOURCES).unlink()
        self.assertEqual(self.fix("repository"), recovery.EXIT_STOPPED)
        self.assertIsNone(self.sources())

    def test_no_packaged_copies(self):
        self.env.path(sysinfo.KEYRING_COPY).unlink()
        self.assertEqual(self.fix("repository", yes=True), recovery.EXIT_FAILED)
        self.assertIn("--reinstall", self.text())

    def test_download_failure_is_reported(self):
        self.env.live_rc["update"] = 100
        self.assertEqual(self.fix("repository", yes=True), recovery.EXIT_FAILED)
        self.assertIn("could not be downloaded", self.text())


class TestCommand(Base):
    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        original, main.Env = main.Env, lambda root: self.env
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = main.main(list(argv))
                except SystemExit as e:
                    rc = e.code
        finally:
            main.Env = original
        return rc, out.getvalue()

    def test_guide_and_json(self):
        self.assertEqual(self.cli("recovery", "--offline")[0], 0)
        self.env.path(sysinfo.KEYRING).unlink()
        rc, out = self.cli("recovery", "--offline", "--json")
        self.assertEqual(rc, 1)
        self.assertIn("repository", [c["fix"] for c in json.loads(out)["checks"]])

    def test_fix(self):
        self.assertEqual(self.cli("recovery", "fix", "boot", "--yes")[0], 0)
        self.assertEqual(self.cli("recovery", "fix")[0], main.EXIT_USAGE)
        self.assertEqual(self.cli("recovery", "fix", "everything")[0], main.EXIT_USAGE)

    def test_fix_needs_root(self):
        self.env.root_user = False
        for what in recovery.FIXES:
            rc, out = self.cli("recovery", "fix", what, "--yes")
            self.assertEqual(rc, recovery.EXIT_STOPPED)
            self.assertIn("as root", out)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
