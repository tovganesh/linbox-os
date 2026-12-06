"""Unit tests for `linbox update` and `linbox migrate`."""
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

from linbox import main, migrate, update  # noqa: E402
from linbox.env import Env  # noqa: E402
from test_linbox import GIB, FakeStat, healthy  # noqa: E402

PLAN = """NOTE: This is only a simulation!
Inst libc6 [2.41-12+deb13u4] (2.41-12+deb13u5 Debian:13.8/stable [amd64])
Inst linux-image-6.12.60-amd64 (6.12.60-1 Debian-Security:13/stable-security [amd64])
Remv oldpkg [1.0-1]
Conf libc6 (2.41-12+deb13u5 Debian:13.8/stable [amd64])
"""
UPGRADE_ONLY = "Inst base-files [13.8+deb13u7] (13.8+deb13u8 Debian:13.8/stable [amd64])\n"


class UpdateEnv:
    """Adds root, a terminal, answers and recorded apt runs to the doctor test env."""

    def __init__(self, env):
        self.env = env
        env.root_user = True
        env.tty = True
        env.answers = []
        env.live = []
        env.live_rc = {}

        def run_live(argv, extra_env=None, timeout=None, cwd=None):
            env.live.append((argv, extra_env or {}))
            return env.live_rc.get(argv[-1], 0)

        env.run_live = run_live
        env.is_root = lambda: env.root_user
        env.interactive = lambda: env.tty
        env.ask = lambda prompt: env.answers.pop(0) if env.answers else ""
        env.home = lambda: env.path("/home/u")
        env.state_home = lambda: env.path("/home/u/.local/state")


def battery(env, name, kind, **attrs):
    for k, v in dict(type=kind, **attrs).items():
        env.write("/sys/class/power_supply/%s/%s" % (name, k), "%s\n" % v)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = healthy(self.tmp.name)
        UpdateEnv(self.env)
        self.env.commands["apt-get"] = (0, UPGRADE_ONLY)
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_update(self, **kw):
        return update.run(self.env, out=self.lines.append, **kw)

    def text(self):
        return "\n".join(self.lines)

    def apt_calls(self):
        return [argv[-1] for argv, _ in self.env.live]


class TestPlan(unittest.TestCase):
    def test_parse(self):
        plan = update.parse_plan(PLAN)
        self.assertEqual(plan["upgrade"], [{"package": "libc6", "from": "2.41-12+deb13u4", "to": "2.41-12+deb13u5"}])
        self.assertEqual(plan["install"], [{"package": "linux-image-6.12.60-amd64", "to": "6.12.60-1"}])
        self.assertEqual(plan["remove"], [{"package": "oldpkg", "from": "1.0-1"}])
        self.assertIn("REMOVE: 1 package(s)", update.render_plan(plan))
        self.assertEqual(update.render_plan(update.parse_plan("")), "Everything is up to date.")


class TestPreflight(Base):
    def test_power(self):
        self.assertEqual(update.check_power(self.env).status, "skip")
        battery(self.env, "hidpp_battery_0", "Battery", scope="Device", capacity=5)
        self.assertEqual(update.check_power(self.env).status, "skip")  # a mouse does not count
        battery(self.env, "BAT0", "Battery", capacity=50)
        battery(self.env, "AC", "Mains", online=0)
        self.assertEqual(update.check_power(self.env).status, "warn")
        battery(self.env, "BAT0", "Battery", capacity=20)
        self.assertEqual(update.check_power(self.env).status, "fail")
        battery(self.env, "AC", "Mains", online=1)
        self.assertEqual(update.check_power(self.env).status, "ok")

    def test_only_system_mounts_block(self):
        self.env.write("/proc/self/mountinfo", "22 1 8:2 / / rw - ext4 /dev/sda2 rw\n"
                                               "23 22 8:3 / /home rw - ext4 /dev/sda3 rw\n")
        self.env.disks["/home"] = FakeStat(1024, 100 * GIB)
        self.assertEqual(update.check_disk(self.env).status, "warn")
        self.env.disks["/"] = FakeStat(1024, 100 * GIB)
        self.assertEqual(update.check_disk(self.env).status, "fail")

    def test_check_is_read_only_and_reports(self):
        results, plan, err, status = update.check(self.env)
        self.assertEqual(status, 0)
        self.assertEqual(self.env.live, [])
        data = update.report(results, plan, err)
        self.assertEqual([r["check"] for r in data["preflight"]], ["repository", "packages", "disk", "power"])
        self.assertEqual(data["plan"]["upgrade"][0]["package"], "base-files")
        self.env.commands["dpkg"] = (0, "The following packages are only half configured:\n foo\n")
        self.assertEqual(update.check(self.env)[3], update.EXIT_STOPPED)


class TestRun(Base):
    def test_needs_root(self):
        self.env.root_user = False
        self.assertEqual(self.run_update(yes=True), update.EXIT_STOPPED)
        self.assertEqual(self.env.live, [])

    def test_blocked_changes_nothing(self):
        self.env.commands["dpkg"] = (0, "The following packages are only half configured:\n foo\n")
        self.assertEqual(self.run_update(yes=True), update.EXIT_STOPPED)
        self.assertEqual(self.env.live, [])
        self.assertIn("Stopped before changing anything", self.text())

    def test_apt_update_failure_stops(self):
        self.env.live_rc["update"] = 100
        self.assertEqual(self.run_update(yes=True), update.EXIT_FAILED)
        self.assertEqual(self.apt_calls(), ["update"])
        self.assertIn("--error-on=any", self.env.live[0][0])

    def test_up_to_date(self):
        self.env.commands["apt-get"] = (0, "")
        self.assertEqual(self.run_update(yes=True), 0)
        self.assertEqual(self.apt_calls(), ["update"])
        self.assertIn("Everything is up to date.", self.text())
        self.assertTrue(self.env.path(migrate.SYSTEM_STATE + "/applied").exists())

    def test_yes_upgrades_without_removing_or_asking(self):
        self.assertEqual(self.run_update(yes=True), 0)
        self.assertEqual(self.apt_calls(), ["update", "full-upgrade"])
        argv, extra = self.env.live[1]
        self.assertIn("--no-remove", argv)
        self.assertIn("Dpkg::Options::=--force-confold", argv)
        self.assertEqual(extra.get("DEBIAN_FRONTEND"), "noninteractive")

    def test_yes_never_approves_removals(self):
        self.env.commands["apt-get"] = (0, PLAN)
        self.assertEqual(self.run_update(yes=True), update.EXIT_STOPPED)
        self.assertEqual(self.apt_calls(), ["update"])
        self.assertIn("--yes never approves removals", self.text())

    def test_removals_need_the_word_yes(self):
        self.env.commands["apt-get"] = (0, PLAN)
        self.env.answers = ["y"]
        self.assertEqual(self.run_update(), update.EXIT_STOPPED)
        self.assertEqual(self.apt_calls(), ["update"])
        self.env.live.clear()
        self.env.answers = ["yes"]
        self.assertEqual(self.run_update(), 0)
        argv, extra = self.env.live[1]
        self.assertEqual(argv[-1], "full-upgrade")
        self.assertNotIn("--no-remove", argv)
        self.assertNotIn("DEBIAN_FRONTEND", extra)  # dpkg may ask about configuration files
        self.assertIn("Restart the computer", self.text())

    def test_interactive_confirmation(self):
        self.env.answers = [""]
        self.assertEqual(self.run_update(), update.EXIT_STOPPED)
        self.env.live.clear()
        self.env.answers = ["y"]
        self.assertEqual(self.run_update(), 0)
        self.assertEqual(self.apt_calls(), ["update", "full-upgrade"])

    def test_no_terminal_without_yes_stops(self):
        self.env.tty = False
        self.assertEqual(self.run_update(), update.EXIT_STOPPED)
        self.assertEqual(self.apt_calls(), ["update"])

    def test_upgrade_failure(self):
        self.env.live_rc["full-upgrade"] = 100
        self.assertEqual(self.run_update(yes=True), update.EXIT_FAILED)
        self.assertIn("sudo dpkg --configure -a", self.text())


def script(env, scope, package, name, body="exit 0", mode=0o755):
    p = env.path("%s/%s/%s/%s" % (migrate.MIGRATIONS, scope, package, name))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("#!/bin/sh\nset -e\n%s\n" % body)
    p.chmod(mode)
    return p


class MigrateEnv(Env):
    def __init__(self, root):
        super().__init__(root)
        self.clock = 1765000000

    def now(self):
        return self.clock

    def home(self):
        return self.path("/home/u")

    def state_home(self):
        return self.path("/home/u/.local/state")


class TestMigrate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = MigrateEnv(self.tmp.name)
        self.env.home().mkdir(parents=True)
        self.log = self.env.path("/log")
        self.out = []

    def tearDown(self):
        self.tmp.cleanup()

    def mark(self, scope, package, name, extra=""):
        return script(self.env, scope, package, name, '%s\necho "%s/%s" >> "%s"' % (extra, package, name, self.log))

    def ran(self):
        return self.log.read_text().split() if self.log.exists() else []

    def applied(self, scope="user"):
        return migrate.load_applied(migrate.state_dir(self.env, scope))

    def test_discover_order_and_problems(self):
        self.mark("user", "linbox-b", "0002-two")
        self.mark("user", "linbox-b", "0010-ten")
        self.mark("user", "linbox-a", "0001-one")
        script(self.env, "user", "linbox-a", "README")
        script(self.env, "user", "linbox-a", "0003-not-executable", mode=0o644)
        found, problems = migrate.discover(self.env, "user")
        self.assertEqual([m.id for m in found], ["linbox-a/0001-one", "linbox-b/0002-two", "linbox-b/0010-ten"])
        self.assertEqual(len(problems), 2)

    def test_first_run_records_without_running(self):
        self.mark("user", "linbox-a", "0001-one")
        self.assertEqual(migrate.status(self.env, "user")["migrations"][0]["state"], "baseline")
        self.assertEqual(migrate.run(self.env, "user", out=self.out.append), ([], [], []))
        self.assertEqual(self.ran(), [])
        self.assertEqual(list(self.applied()), ["linbox-a/0001-one"])
        self.assertEqual(migrate.status(self.env, "user")["migrations"][0]["state"], "applied")

    def test_new_migrations_run_once_in_order(self):
        migrate.run(self.env, "user", out=self.out.append)  # first run, nothing exists yet
        self.mark("user", "linbox-a", "0002-two")
        self.mark("user", "linbox-a", "0001-one")
        ran, failed, skipped = migrate.run(self.env, "user", out=self.out.append)
        self.assertEqual(ran, ["linbox-a/0001-one", "linbox-a/0002-two"])
        self.assertEqual(self.ran(), ran)
        migrate.run(self.env, "user", out=self.out.append)
        self.assertEqual(self.ran(), ran)  # not run again

    def test_failure_is_retried_and_holds_back_its_package_only(self):
        migrate.run(self.env, "user", out=self.out.append)
        bad = script(self.env, "user", "linbox-a", "0001-bad", "exit 7")
        self.mark("user", "linbox-a", "0002-after")
        self.mark("user", "linbox-b", "0001-other")
        ran, failed, skipped = migrate.run(self.env, "user", out=self.out.append)
        self.assertEqual((ran, failed, skipped), (["linbox-b/0001-other"], ["linbox-a/0001-bad"], ["linbox-a/0002-after"]))
        self.assertIn("exit status 7", "\n".join(self.out))
        bad.write_text("#!/bin/sh\nexit 0\n")
        ran, failed, skipped = migrate.run(self.env, "user", out=self.out.append)
        self.assertEqual(ran, ["linbox-a/0001-bad", "linbox-a/0002-after"])

    def test_backups_kept_only_when_used(self):
        migrate.run(self.env, "user", out=self.out.append)
        conf = self.env.home() / "app.conf"
        conf.write_text("old\n")
        self.mark("user", "linbox-a", "0001-noop")
        self.mark("user", "linbox-a", "0002-edit", 'cp "$HOME/app.conf" "$LINBOX_BACKUP_DIR/"; echo new > "$HOME/app.conf"\n'
                  'test "$LINBOX_MIGRATION" = linbox-a/0002-edit')
        ran, failed, _ = migrate.run(self.env, "user", out=self.out.append)
        self.assertEqual(failed, [])
        backups = migrate.state_dir(self.env, "user") / "backups" / "linbox-a"
        self.assertEqual([p.name for p in backups.iterdir()], ["0002-edit-1765000000"])
        self.assertEqual((backups / "0002-edit-1765000000" / "app.conf").read_text(), "old\n")
        self.assertEqual(conf.read_text(), "new\n")

    def test_system_scope_state(self):
        self.mark("system", "linbox-a", "0001-one")
        migrate.run(self.env, "system", out=self.out.append)
        self.assertTrue(self.env.path("/var/lib/linbox/migrations/applied").exists())
        self.assertIsNone(self.applied("user"))


class TestCli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = main.main(list(argv))
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue(), err.getvalue()

    def test_update_json_needs_check(self):
        self.assertEqual(self.run_cli("update", "--json")[0], main.EXIT_USAGE)

    def test_migrate_list_json(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out, _ = self.run_cli("--root", d, "migrate", "--system", "--list", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["migrations"], [])

    def test_system_migrate_needs_root(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_cli("--root", d, "migrate", "--system")[0], main.EXIT_STOPPED)


if __name__ == "__main__":
    unittest.main()
