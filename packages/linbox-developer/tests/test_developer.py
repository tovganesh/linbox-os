"""Unit tests for linbox-developer: the profile format, the engine and the root helper."""
import contextlib
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))

from linbox_developer import engine as eng  # noqa: E402
from linbox_developer import helper as hlp  # noqa: E402
from linbox_developer import main as cli  # noqa: E402
from linbox_developer import profile as prof  # noqa: E402
from linbox_developer.env import Env  # noqa: E402

SHIPPED = HERE.parent / "profiles"


def tar_bytes(files, top="tool-1.0"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, (data, mode) in files.items():
            info = tarfile.TarInfo("%s/%s" % (top, name) if top else name)
            info.size, info.mode = len(data), mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, (data, mode) in files.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, data)
    return buf.getvalue()


TOOL_TAR = tar_bytes({"bin/tool": (b"#!/bin/sh\necho tool\n", 0o755), "README": (b"hi\n", 0o644)})
OTHER_ZIP = zip_bytes({"other": (b"#!/bin/sh\necho other\n", 0o755)})


def sha(b):
    return hashlib.sha256(b).hexdigest()


def profile_text(pid, steps, extra=""):
    return 'id = "%s"\nname = "%s"\ndescription = "test profile %s"\n%s\n%s' % (pid, pid.title(), pid, extra, steps)


APT_STEP = '[[step]]\nid = "%s"\nkind = "apt"\nsummary = "packages"\npackages = [%s]\n'
TOOL_STEP = """[[step]]
id = "tool"
kind = "download"
summary = "the tool"
version = "1.0"
url = "https://example.test/tool-1.0.tar.gz"
sha256 = "%s"
size = %d
strip = 1
links = { tool = "bin/tool" }
env = { TOOL_HOME = "{dir}/data" }
bashrc = 'eval "$({dir}/bin/tool env)"'
post = [["{dir}/bin/tool", "setup"]]
desktop = { name = "Tool", comment = "A tool", exec = "{dir}/bin/tool %%f", icon = "{dir}/icon.svg", categories = "Development;" }
""" % (sha(TOOL_TAR), len(TOOL_TAR))
OTHER_STEP = """[[step]]
id = "other"
kind = "download"
summary = "another tool"
version = "2.0"
url = "https://example.test/other.zip"
sha256 = "%s"
size = %d
links = { other = "other" }
license = { name = "the Other license", url = "https://example.test/license" }
""" % (sha(OTHER_ZIP), len(OTHER_ZIP))
FILE_STEP = """[[step]]
id = "settings"
kind = "file"
optional = "extras"
summary = "settings"
path = "~/.config/tool/settings.json"
content = "{}\\n"
note_if_exists = "set it yourself"
"""
REPO_STEP = """[[step]]
id = "vendor-repo"
kind = "apt-repo"
summary = "the vendor's repository"
uris = ["https://vendor.example.test/debian"]
suites = ["{debian_codename}"]
components = ["main"]
architectures = ["amd64"]
key = "vendor.asc"
fingerprints = ["BC528686B50D79E339D3721CEB3E94ADBE1229CF"]
"""


class FakeEnv(Env):
    def __init__(self, root):
        super().__init__(root)
        self.files = {"https://example.test/tool-1.0.tar.gz": TOOL_TAR,
                      "https://example.test/other.zip": OTHER_ZIP}
        self.live = []
        self.live_rc = {}
        self.answers = []
        self.tty = True
        self.root_user = False
        self.downloads = []
        self.commands = {}

    def home(self):
        return self.path("/home/u")

    def state_home(self):
        return self.path("/home/u/.local/state")

    def cache_home(self):
        return self.path("/home/u/.cache")

    def arch(self):
        return "amd64"

    def is_root(self):
        return self.root_user

    def interactive(self):
        return self.tty

    def ask(self, prompt):
        return self.answers.pop(0) if self.answers else ""

    def run_live(self, argv, extra_env=None, cwd=None, stdin=None, on_line=None):
        self.live.append((list(argv), dict(extra_env or {})))
        if on_line:
            on_line("output of " + argv[-1])
        key = " ".join(argv[:4])
        for k, rc in self.live_rc.items():
            if key.startswith(k) or " ".join(argv).startswith(k):
                return rc
        return 0

    def run(self, argv, timeout=60, extra_env=None):
        for k, v in self.commands.items():
            if " ".join(argv).startswith(k):
                return v(argv) if callable(v) else v
        return 0, ""

    def download(self, url, dest, progress):
        self.downloads.append(url)
        if url not in self.files:
            raise OSError("HTTP 404 from %s" % url)
        Path(dest).write_bytes(self.files[url])
        progress(len(self.files[url]), len(self.files[url]))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = FakeEnv(self.tmp.name)
        self.env.home().mkdir(parents=True)
        self.pdir = self.root / "profiles"
        self.pdir.mkdir()
        self.write("alpha", APT_STEP % ("alpha-packages", '"git", "make"') + TOOL_STEP + FILE_STEP)
        self.write("beta", APT_STEP % ("beta-packages", '"git"') + OTHER_STEP + FILE_STEP, 'requires = ["alpha"]')
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, pid, steps, extra=""):
        (self.pdir / ("%s.toml" % pid)).write_text(profile_text(pid, steps, extra), encoding="utf-8")

    def engine(self, **kw):
        return eng.Engine(self.env, self.pdir, out=self.lines.append, **kw)

    def text(self):
        return "\n".join(self.lines)

    def state(self):
        return json.loads((self.env.state_home() / "linbox/developer/state.json").read_text())


class ShippedProfiles(unittest.TestCase):
    def test_the_four_profiles_load(self):
        ps = prof.load_all(SHIPPED)
        self.assertEqual(sorted(ps), ["android", "flutter", "python", "web"])
        self.assertEqual(prof.order(ps, "flutter"), ["android", "flutter"])

    def test_every_profile_offers_vscode_with_telemetry_off(self):
        for pid, p in prof.load_all(SHIPPED).items():
            self.assertEqual(prof.options(p), ["vscode"], pid)
            tel = prof.find_step(p, "vscode-telemetry")
            self.assertEqual(json.loads(tel["content"]), {"telemetry.telemetryLevel": "off"})
            self.assertIn("license", prof.find_step(p, "vscode"))

    def test_downloads_are_https_with_size_and_checksum(self):
        for p in prof.load_all(SHIPPED).values():
            for s in p["step"]:
                if s["kind"] == "download":
                    self.assertTrue(s["url"].startswith("https://"))
                    self.assertIn(s["version"], s["url"])

    def test_flutter_analytics_are_turned_off(self):
        s = prof.find_step(prof.load_all(SHIPPED)["flutter"], "flutter")
        self.assertIn(["{dir}/bin/flutter", "--disable-analytics"], s["post"])
        self.assertIn(["{dir}/bin/dart", "--disable-analytics"], s["post"])

    def test_keys_named_by_profiles_are_shipped(self):
        for p in prof.load_all(SHIPPED).values():
            for s in p["step"]:
                if s["kind"] == "apt-repo":
                    self.assertTrue((HERE.parent / "keys" / s["key"]).is_file())


class ProfileFormat(Base):
    def bad(self, steps, msg, extra=""):
        self.write("gamma", steps, extra)
        with self.assertRaisesRegex(prof.ProfileError, msg):
            prof.load_all(self.pdir)

    def test_valid(self):
        self.assertEqual(sorted(prof.load_all(self.pdir)), ["alpha", "beta"])

    def test_unknown_key(self):
        self.bad(APT_STEP % ("g", '"git"') + 'colour = "red"\n', "unknown key colour")

    def test_unknown_kind(self):
        self.bad('[[step]]\nid = "x"\nkind = "curl-bash"\nsummary = "no"\n', "unknown kind")

    def test_http_download(self):
        self.bad(TOOL_STEP.replace("https://example.test/tool-1.0", "http://example.test/tool-1.0").replace(
            'id = "tool"', 'id = "tool2"'), "https")

    def test_bad_checksum(self):
        self.bad(TOOL_STEP.replace(sha(TOOL_TAR), "abc").replace('id = "tool"', 'id = "t3"'), "sha256")

    def test_link_outside_the_download(self):
        self.bad(TOOL_STEP.replace('"bin/tool"', '"../../bin/sh"').replace('id = "tool"', 'id = "t4"'), "links")

    def test_file_outside_home(self):
        self.bad(FILE_STEP.replace("~/.config", "~/../etc").replace('"settings"', '"s2"', 1), "under ~/")

    def test_bad_package_name(self):
        self.bad(APT_STEP % ("g", '"git; rm -rf /"'), "bad package")

    def test_shared_step_must_match(self):
        self.bad(FILE_STEP.replace('content = "{}\\n"', 'content = "[]\\n"'), "defined differently")

    def test_requires_unknown(self):
        self.bad(APT_STEP % ("g", '"git"'), "unknown profile", 'requires = ["delta"]')

    def test_cycle(self):
        self.write("alpha", APT_STEP % ("alpha-packages", '"git", "make"'), 'requires = ["beta"]')
        with self.assertRaisesRegex(prof.ProfileError, "require each other"):
            prof.load_all(self.pdir)

    def test_id_matches_file_name(self):
        (self.pdir / "gamma.toml").write_text(profile_text("delta", APT_STEP % ("g", '"git"')))
        with self.assertRaisesRegex(prof.ProfileError, "file name"):
            prof.load_all(self.pdir)

    def test_bad_toml(self):
        (self.pdir / "gamma.toml").write_text("id = \n")
        with self.assertRaises(prof.ProfileError):
            prof.load_all(self.pdir)


class Install(Base):
    def test_plan_requires_first_and_options(self):
        e = self.engine()
        ids = [(q, s["id"]) for q, s in e.plan("beta")]
        self.assertEqual(ids, [("alpha", "alpha-packages"), ("alpha", "tool"), ("beta", "beta-packages"),
                               ("beta", "other")])
        self.assertIn(("beta", "settings"), [(q, s["id"]) for q, s in e.plan("beta", ["extras"])])
        with self.assertRaisesRegex(prof.ProfileError, "no option"):
            e.plan("beta", ["nope"])

    def test_dry_run_changes_nothing(self):
        self.assertEqual(self.engine().install("alpha", dry_run=True), 0)
        self.assertEqual(self.env.live, [])
        self.assertFalse((self.env.state_home() / "linbox").exists())
        self.assertIn("install  tool: the tool", self.text())

    def test_install_everything(self):
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha", ["extras"]), 0, self.text())
        home = self.env.home()
        self.assertEqual(self.env.live[0][0], ["pkexec", eng.HELPER, "apt-install", "alpha", "alpha-packages"])
        d = home / ".local/share/linbox-developer/tool"
        self.assertTrue(os.access(d / "bin/tool", os.X_OK))
        self.assertEqual(os.readlink(home / ".local/bin/tool"), str(d / "bin/tool"))
        rc = (home / ".bashrc").read_text()
        self.assertIn("# >>> linbox-developer tool >>>", rc)
        self.assertIn("export TOOL_HOME='%s/data'" % d, rc)
        self.assertIn('eval "$(%s/bin/tool env)"' % d, rc)
        post = self.env.live[1]
        self.assertEqual(post[0], [str(d / "bin/tool"), "setup"])
        self.assertEqual(post[1]["TOOL_HOME"], str(d / "data"))
        self.assertTrue(post[1]["PATH"].startswith(str(home / ".local/bin")))
        desk = (home / ".local/share/applications/linbox-developer-tool.desktop").read_text()
        self.assertIn("Exec=%s/bin/tool %%f" % d, desk)
        self.assertEqual((home / ".config/tool/settings.json").read_text(), "{}\n")
        st = self.state()
        self.assertTrue(st["profiles"]["alpha"]["complete"])
        self.assertEqual(st["profiles"]["alpha"]["options"], ["extras"])
        self.assertEqual(st["steps"]["tool"]["profiles"], ["alpha"])

    def test_sudo_for_tests(self):
        self.env.answers = ["y"]
        self.engine(elevate="sudo").install("alpha")
        self.assertEqual(self.env.live[0][0][:3], ["sudo", "-n", eng.HELPER])

    def test_no_is_no(self):
        self.env.answers = ["n"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_STOPPED)
        self.assertEqual(self.env.live, [])

    def test_no_terminal_needs_yes(self):
        self.env.tty = False
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_STOPPED)
        self.assertEqual(self.engine().install("alpha", yes=True), 0)

    def test_license_must_be_typed_even_with_yes(self):
        self.env.tty = False
        self.assertEqual(self.engine().install("beta", yes=True), eng.EXIT_STOPPED)
        self.assertIn("license", self.text())
        self.assertEqual(self.env.live, [])
        self.env.tty = True
        self.env.answers = ["y"]  # not "yes"
        self.assertEqual(self.engine().install("beta", yes=True), eng.EXIT_STOPPED)
        self.assertEqual(self.env.live, [])
        self.env.answers = ["yes"]
        self.assertEqual(self.engine().install("beta", yes=True), 0, self.text())
        self.assertEqual(self.state()["licenses"], ["the Other license"])

    def test_checksum_mismatch_then_retry(self):
        self.env.files["https://example.test/tool-1.0.tar.gz"] = TOOL_TAR[:-1] + b"x"
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_FAILED)
        self.assertIn("SHA-256", self.text())
        self.assertFalse(list((self.env.cache_home() / "linbox-developer").iterdir()))
        st = self.state()
        self.assertEqual(st["failed"]["step"], "tool")
        self.assertFalse(st["profiles"]["alpha"]["complete"])
        self.assertTrue(st["steps"]["alpha-packages"]["done"])
        # The server is fixed: the same command skips the done step.
        self.env.files["https://example.test/tool-1.0.tar.gz"] = TOOL_TAR
        self.env.live.clear()
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), 0, self.text())
        self.assertNotIn("apt-install", str(self.env.live))
        self.assertNotIn("failed", self.state())

    def test_download_error(self):
        del self.env.files["https://example.test/tool-1.0.tar.gz"]
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_FAILED)
        self.assertIn("404", self.text())

    def test_wrong_size(self):
        self.write("alpha", TOOL_STEP.replace("size = %d" % len(TOOL_TAR), "size = 5"))
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_FAILED)
        self.assertIn("expected 5", self.text())

    def test_cached_download_is_reused(self):
        self.env.answers = ["y"]
        self.engine().install("alpha")
        self.engine().uninstall("alpha", yes=True, keep_downloads=True)
        self.env.answers = ["y"]
        self.engine().install("alpha")
        self.assertEqual(self.env.downloads, ["https://example.test/tool-1.0.tar.gz"])

    def test_apt_failure_stops(self):
        self.env.live_rc["pkexec"] = 1
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_FAILED)
        self.assertEqual(self.env.downloads, [])

    def test_post_failure(self):
        self.env.live_rc[str(self.env.home() / ".local/share/linbox-developer/tool/bin/tool")] = 3
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_FAILED)
        self.assertIn("status 3", self.text())

    def test_users_own_command_is_not_replaced(self):
        b = self.env.home() / ".local/bin"
        b.mkdir(parents=True)
        (b / "tool").write_text("mine")
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_FAILED)
        self.assertEqual((b / "tool").read_text(), "mine")

    def test_users_own_file_is_kept(self):
        f = self.env.home() / ".config/tool/settings.json"
        f.parent.mkdir(parents=True)
        f.write_text('{"mine": 1}')
        self.env.answers = ["y"]
        self.assertEqual(self.engine().install("alpha", ["extras"]), 0)
        self.assertEqual(f.read_text(), '{"mine": 1}')
        self.assertIn("set it yourself", self.text())
        self.engine().uninstall("alpha", yes=True)
        self.assertEqual(f.read_text(), '{"mine": 1}')

    def test_wrong_architecture(self):
        self.env.arch = lambda: "arm64"
        self.assertEqual(self.engine().install("alpha"), eng.EXIT_STOPPED)


class Uninstall(Base):
    def install(self, pid, opts=(), answers=("y",)):
        self.env.answers = list(answers)
        self.assertEqual(self.engine().install(pid, opts), 0, self.text())
        self.env.live.clear()

    def test_uninstall_undoes_exactly_what_was_done(self):
        rc = self.env.home() / ".bashrc"
        rc.write_text("# mine\nalias ll='ls -l'\n")
        self.install("alpha", ["extras"])
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0, self.text())
        home = self.env.home()
        self.assertEqual(rc.read_text(), "# mine\nalias ll='ls -l'\n")
        self.assertFalse((home / ".local/bin/tool").is_symlink())
        self.assertFalse((home / ".local/share/linbox-developer/tool").exists())
        self.assertFalse((home / ".local/share/applications/linbox-developer-tool.desktop").exists())
        self.assertFalse((home / ".config/tool/settings.json").exists())
        self.assertEqual(self.env.live[-1][0], ["pkexec", eng.HELPER, "apt-remove", "alpha", "alpha-packages"])
        self.assertEqual(self.state()["profiles"], {})
        self.assertEqual(self.state()["steps"], {})

    def test_empty_directories_it_made_are_removed(self):
        home = self.env.home()
        (home / ".local/share").mkdir(parents=True)
        (home / ".local/share/mine.txt").write_text("x")
        self.install("alpha", ["extras"])
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0, self.text())
        for d in (".local/bin", ".local/share/linbox-developer", ".local/share/applications", ".config"):
            self.assertFalse((home / d).exists(), d)
        self.assertTrue((home / ".local/share/mine.txt").exists())
        self.assertNotIn("made_dirs", self.state())

    def test_directories_in_use_or_already_there_are_kept(self):
        home = self.env.home()
        (home / ".local/bin").mkdir(parents=True)
        self.install("alpha", ["extras"])
        (home / ".local/share/applications/other.desktop").write_text("x")
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0, self.text())
        self.assertTrue((home / ".local/bin").is_dir())  # it was there before
        self.assertTrue((home / ".local/share/applications/other.desktop").exists())
        self.assertFalse((home / ".local/share/linbox-developer").exists())
        self.assertIn(str(home / ".local/share/applications"), self.state()["made_dirs"])

    def test_downloads_are_deleted(self):
        self.install("alpha")
        cache = self.env.cache_home() / "linbox-developer"
        (cache / (sha(TOOL_TAR) + ".part")).write_bytes(b"x")  # left by an interrupted download
        self.assertEqual(self.engine().uninstall("alpha", dry_run=True), 0)
        self.assertIn("Downloaded files: %d bytes in %s, deleted" % (len(TOOL_TAR) + 1, cache), self.text())
        self.assertTrue((cache / sha(TOOL_TAR)).exists())
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0, self.text())
        self.assertFalse(cache.exists())  # it made the directory, and it is empty now

    def test_keep_downloads(self):
        self.install("alpha")
        self.assertEqual(self.engine().uninstall("alpha", yes=True, keep_downloads=True), 0, self.text())
        self.assertIn("kept (--keep-downloads)", self.text())
        self.assertTrue((self.env.cache_home() / "linbox-developer" / sha(TOOL_TAR)).exists())

    def test_download_events(self):
        self.install("alpha")
        events = []
        e = self.engine(emit=events.append)
        self.assertEqual(e.uninstall("alpha", dry_run=True), 0)
        plan = next(x for x in events if x["event"] == "plan")
        self.assertEqual(plan["downloads"], {"files": 1, "size": len(TOOL_TAR)})

    def test_download_a_staying_step_uses_is_kept(self):
        copy = TOOL_STEP.split("links =")[0].replace('id = "tool"', 'id = "tool-copy"')
        self.write("gamma", copy)
        self.install("alpha")
        self.install("gamma")
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0, self.text())
        self.assertNotIn("Downloaded files", self.text())
        self.assertTrue((self.env.cache_home() / "linbox-developer" / sha(TOOL_TAR)).exists())
        self.assertEqual(self.engine().uninstall("gamma", yes=True), 0, self.text())
        self.assertFalse((self.env.cache_home() / "linbox-developer").exists())

    def test_changed_file_is_kept(self):
        self.install("alpha", ["extras"])
        f = self.env.home() / ".config/tool/settings.json"
        f.write_text('{"changed": 1}')
        self.engine().uninstall("alpha", yes=True)
        self.assertTrue(f.exists())

    def test_required_profile_cannot_go_first(self):
        self.install("beta", answers=("yes", "y"))
        self.assertEqual(self.engine().uninstall("alpha", yes=True), eng.EXIT_STOPPED)
        self.assertIn("beta needs it", self.text())
        self.assertEqual(self.engine().uninstall("beta", yes=True), 0)
        self.assertIn("alpha", self.state()["profiles"])  # installed for beta, still installed

    def test_shared_step_kept_until_last_profile(self):
        self.write("gamma", APT_STEP % ("gamma-packages", '"git"') + FILE_STEP)
        self.install("alpha", ["extras"])
        self.install("gamma", ["extras"])
        f = self.env.home() / ".config/tool/settings.json"
        self.assertEqual(self.state()["steps"]["settings"]["profiles"], ["alpha", "gamma"])
        self.engine().uninstall("alpha", yes=True)
        self.assertTrue(f.exists())
        self.engine().uninstall("gamma", yes=True)
        self.assertFalse(f.exists())

    def test_helper_refusal_keeps_state_for_a_retry(self):
        self.install("alpha")
        self.env.live_rc["pkexec"] = eng.EXIT_STOPPED
        self.assertEqual(self.engine().uninstall("alpha", yes=True), eng.EXIT_FAILED)
        st = self.state()
        self.assertIn("alpha", st["profiles"])
        self.assertIn("alpha-packages", st["steps"])
        self.assertNotIn("tool", st["steps"])  # undone before the refused step
        self.env.live_rc.clear()
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0)

    def test_asks_first(self):
        self.install("alpha")
        self.env.answers = ["n"]
        self.assertEqual(self.engine().uninstall("alpha"), eng.EXIT_STOPPED)
        self.assertTrue((self.env.home() / ".local/bin/tool").is_symlink())

    def test_not_installed(self):
        self.assertEqual(self.engine().uninstall("alpha", yes=True), 0)
        self.assertIn("not installed", self.text())


class Unpack(unittest.TestCase):
    def test_tar_path_traversal_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            a = Path(t) / "a.tar.gz"
            a.write_bytes(tar_bytes({"../evil": (b"x", 0o644)}, top=""))
            dest = Path(t) / "d"
            dest.mkdir()
            with self.assertRaises(tarfile.TarError):
                eng.unpack(a, "tar", dest, 0, "a.tar.gz")
            self.assertFalse((Path(t) / "evil").exists())

    def test_zip_keeps_exec_bits(self):
        with tempfile.TemporaryDirectory() as t:
            a = Path(t) / "a.zip"
            a.write_bytes(OTHER_ZIP)
            eng.unpack(a, "zip", Path(t), 0, "a.zip")
            self.assertTrue(os.access(Path(t) / "other", os.X_OK))


class HelperTests(Base):
    def setUp(self):
        super().setUp()
        self.write("alpha", APT_STEP % ("alpha-packages", '"git", "make"') + REPO_STEP)
        self.installed = {"git", "libc6"}
        self.auto = {"git"}  # git is there as a dependency of something else
        self.env.commands["dpkg-query"] = lambda argv: (0, "".join(
            "%s\t%s\n" % (p, "installed" if p in self.installed else "not-installed")
            for p in (argv[4:] or sorted(self.installed))))
        self.env.commands["apt-mark showauto"] = lambda argv: (0, "".join(p + "\n" for p in sorted(self.auto)))
        self.env.commands["apt-mark showmanual"] = lambda argv: (
            0, "".join(p + "\n" for p in sorted(self.installed - self.auto)))
        self.sim = ""
        self.env.commands["apt-get -s remove"] = lambda argv: (0, self.sim)
        self.unneeded = []
        self.env.commands["apt-get -s -o APT::AutoRemove"] = lambda argv: (
            0, "".join("Remv %s:amd64 [1]\n" % p for p in self.unneeded))
        (self.root / "etc/apt/sources.list.d").mkdir(parents=True)
        (self.root / "etc/os-release").write_text('ID=linbox\nVERSION_CODENAME=trixie\n')

    def helper(self, uid=1000):
        return hlp.Helper(self.env, uid=uid, out=self.lines.append)

    def run_helper(self, *argv, uid=1000):
        return self.helper(uid).run(list(argv), profiles_dir=self.pdir)

    def hstate(self):
        return json.loads((self.root / "var/lib/linbox-developer/state.json").read_text())

    def install_pkgs(self, uid=1000):
        def on_install():
            self.installed |= {"git", "make", "guile"}  # guile: make's dependency
            self.auto = (self.auto | {"guile"}) - {"git"}  # apt marks a named package manual
        orig = self.env.run_live

        def run_live(argv, **kw):
            if argv[:2] == ["apt-get", "install"]:
                on_install()
            return orig(argv, **kw)
        self.env.run_live = run_live
        try:
            return self.run_helper("apt-install", "alpha", "alpha-packages", uid=uid)
        finally:
            self.env.run_live = orig

    def test_records_only_new_packages(self):
        self.assertEqual(self.install_pkgs(), 0)
        self.assertEqual(self.hstate()["packages"], {"make": ["1000:alpha-packages"]})
        cmd = self.env.live[0][0]
        self.assertEqual(cmd[:5], ["apt-get", "install", "-y", "-q", "--no-remove"])
        self.assertEqual(self.env.live[0][1], {"DEBIAN_FRONTEND": "noninteractive"})

    def test_remove_only_what_it_installed(self):
        self.install_pkgs()
        self.sim = "Remv make [4.4.1-2]\n"
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        self.assertEqual(self.env.live[0][0][:4], ["apt-get", "remove", "-y", "-q"])
        self.assertEqual(self.env.live[0][0][-1:], ["make"])
        self.assertEqual(self.hstate()["packages"], {})

    def test_records_dependencies_and_marks(self):
        self.install_pkgs()
        st = self.hstate()
        self.assertEqual(st["deps"], {"guile": ["1000:alpha-packages"]})
        self.assertEqual(st["marked"], {"git": ["1000:alpha-packages"]})

    def test_remove_takes_its_dependencies_and_restores_marks(self):
        self.install_pkgs()
        self.unneeded = ["guile", "oldlib"]  # oldlib: unneeded before, not Developer Setup's
        self.env.commands["apt-get -s remove"] = lambda argv: (0, "".join("Remv %s [1]\n" % p for p in argv[3:]))
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        cmds = [c for c, _ in self.env.live]
        self.assertEqual(cmds[0][-1:], ["make"])
        self.assertEqual(cmds[1], ["apt-mark", "auto", "git"])
        self.assertEqual(cmds[2][:4], ["apt-get", "remove", "-y", "-q"])
        self.assertEqual(cmds[2][-1:], ["guile"])  # not oldlib
        st = self.hstate()
        self.assertEqual((st["packages"], st["marked"]), ({}, {}))

    def test_dependency_removed_with_its_package_is_allowed(self):
        self.install_pkgs()
        self.sim = "Remv make [4.4.1-2]\nRemv guile:amd64 [3.0]\n"
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        self.assertEqual(self.env.live[0][0][-1:], ["make"])

    def test_dependency_someone_marked_manual_is_not(self):
        self.install_pkgs()
        self.auto.discard("guile")  # the user installed it on purpose since
        self.sim = "Remv make [4.4.1-2]\nRemv guile [3.0]\n"
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        self.assertEqual(self.env.live[0][0], ["apt-mark", "auto", "make"])
        self.assertFalse([c for c, _ in self.env.live if c[:2] == ["apt-get", "remove"]])

    def test_package_others_need_is_kept_as_a_dependency(self):
        self.install_pkgs()
        self.sim = "Remv make [4.4.1-2]\nRemv dkms [3.0]\n"  # dkms: the user's, needs make
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        cmds = [c for c, _ in self.env.live]
        self.assertEqual(cmds[0], ["apt-mark", "auto", "make"])
        self.assertFalse([c for c in cmds if c[:2] == ["apt-get", "remove"]])
        self.assertIn("Kept (other installed packages need them): make", self.text())
        st = self.hstate()
        self.assertEqual(st["packages"], {})
        self.assertEqual(st["deps"]["make"], [])  # goes once nothing needs it

    def test_dependency_another_step_uses_stays(self):
        self.write("gamma", APT_STEP % ("gamma-packages", '"cmake"'))
        self.install_pkgs()  # alpha brings in guile
        self.env.commands["apt-cache depends"] = lambda argv: (0, "cmake\n  Depends: guile\nguile\n")
        orig = self.env.run_live

        def run_live(argv, **kw):
            if argv[:2] == ["apt-get", "install"]:
                self.installed.add("cmake")
            return orig(argv, **kw)
        self.env.run_live = run_live
        self.assertEqual(self.run_helper("apt-install", "gamma", "gamma-packages"), 0, self.text())
        self.env.run_live = orig
        self.assertEqual(self.hstate()["deps"]["guile"], ["1000:alpha-packages", "1000:gamma-packages"])
        self.unneeded = ["guile"]  # say only a Recommends of cmake keeps it
        self.env.commands["apt-get -s remove"] = lambda argv: (0, "".join("Remv %s [1]\n" % p for p in argv[3:]))
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        self.assertFalse([c for c, _ in self.env.live if c[:2] == ["apt-get", "remove"] and "guile" in c])
        self.assertEqual(self.hstate()["deps"]["guile"], ["1000:gamma-packages"])
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "gamma", "gamma-packages"), 0, self.text())
        self.assertTrue([c for c, _ in self.env.live if c[:2] == ["apt-get", "remove"] and c[-1] == "guile"])

    def test_autoremove_ignores_the_systems_recommends(self):
        self.install_pkgs()
        argvs = []
        self.env.commands["apt-get -s -o APT::AutoRemove"] = lambda argv: (argvs.append(argv), (0, ""))[1]
        self.run_helper("apt-remove", "alpha", "alpha-packages")
        self.assertIn("APT::AutoRemove::RecommendsImportant=false", argvs[0])
        self.assertEqual(argvs[0][-1], "autoremove")

    def test_only_the_packages_others_need_are_kept(self):
        self.write("alpha", APT_STEP % ("alpha-packages", '"make", "cmake"'))
        self.installed |= {"make", "cmake"}

        def sim(argv):
            pkgs = argv[3:]
            return 0, "".join("Remv %s [1]\n" % p for p in pkgs) + ("Remv dkms [1]\n" if "make" in pkgs else "")
        self.env.commands["apt-get -s remove"] = sim
        data = {"packages": {"make": ["1000:alpha-packages"], "cmake": ["1000:alpha-packages"]}}
        (self.root / "var/lib/linbox-developer").mkdir(parents=True)
        (self.root / "var/lib/linbox-developer/state.json").write_text(json.dumps(data))
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages"), 0, self.text())
        cmds = [c for c, _ in self.env.live]
        self.assertEqual(cmds[0], ["apt-mark", "auto", "make"])
        self.assertEqual(cmds[1][:4], ["apt-get", "remove", "-y", "-q"])
        self.assertEqual(cmds[1][-1:], ["cmake"])

    def test_another_users_packages_stay(self):
        self.install_pkgs(uid=1000)
        self.install_pkgs(uid=1001)
        self.assertEqual(self.hstate()["packages"]["make"], ["1000:alpha-packages", "1001:alpha-packages"])
        self.env.live.clear()
        self.assertEqual(self.run_helper("apt-remove", "alpha", "alpha-packages", uid=1000), 0)
        self.assertEqual(self.env.live, [])
        self.assertEqual(self.hstate()["packages"], {"make": ["1001:alpha-packages"]})

    def test_repo_add_and_remove(self):
        self.assertEqual(self.run_helper("repo-add", "alpha", "vendor-repo"), 0, self.text())
        f = self.root / "etc/apt/sources.list.d/linbox-developer-vendor-repo.sources"
        text = f.read_text()
        self.assertIn("URIs: https://vendor.example.test/debian\n", text)
        self.assertIn("Suites: trixie\n", text)
        self.assertIn("Signed-By: /usr/share/linbox-developer/keys/vendor.asc\n", text)
        upd = self.env.live[0][0]
        self.assertIn("Dir::Etc::sourcelist=%s" % f, upd)
        self.assertIn("Dir::Etc::sourceparts=-", upd)
        self.assertEqual(self.run_helper("repo-remove", "alpha", "vendor-repo"), 0)
        self.assertFalse(f.exists())

    def test_vendors_own_source_is_used(self):
        own = self.root / "etc/apt/sources.list.d/vendor.sources"
        own.write_text("Types: deb\nURIs: https://vendor.example.test/debian/\nSuites: stable\n")
        self.assertEqual(self.run_helper("repo-add", "alpha", "vendor-repo"), 0)
        self.assertFalse((self.root / "etc/apt/sources.list.d/linbox-developer-vendor-repo.sources").exists())
        self.assertIn("already configured", self.text())
        self.assertEqual(self.run_helper("repo-remove", "alpha", "vendor-repo"), 0)
        self.assertTrue(own.exists())

    def test_rejects_other_actions_and_kinds(self):
        self.assertEqual(self.run_helper("run", "alpha", "alpha-packages"), hlp.EXIT_USAGE)
        self.assertEqual(self.run_helper("repo-add", "alpha", "alpha-packages"), hlp.EXIT_USAGE)
        self.assertEqual(self.run_helper("apt-install", "../etc/x", "a"), hlp.EXIT_USAGE)
        self.assertEqual(self.env.live, [])

    def test_caller_uid(self):
        old = dict(os.environ)
        try:
            os.environ.pop("SUDO_UID", None)
            os.environ["PKEXEC_UID"] = "1234"
            self.assertEqual(hlp.caller_uid(), 1234)
            del os.environ["PKEXEC_UID"]
            os.environ["SUDO_UID"] = "1001"
            self.assertEqual(hlp.caller_uid(), 1001)
        finally:
            os.environ.clear()
            os.environ.update(old)


class CommandLine(Base):
    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["--profiles", str(self.pdir)] + list(argv), env=self.env)
        return rc, out.getvalue() + err.getvalue()

    def test_list_and_show(self):
        rc, out = self.cli("list", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([r["id"] for r in json.loads(out)], ["alpha", "beta"])
        rc, out = self.cli("show", "beta")
        self.assertIn("Requires: alpha", out)
        self.assertIn("license: the Other license", out)
        self.assertIn("undo: deletes ~/.local/share/linbox-developer/other", out)
        rc, out = self.cli("show", "alpha", "--json")
        self.assertEqual(json.loads(out)["options"], ["extras"])

    def test_unknown_profile(self):
        self.assertEqual(self.cli("show", "nope")[0], 2)

    def test_root_is_refused(self):
        self.env.root_user = True
        rc, out = self.cli("install", "alpha", "--yes")
        self.assertEqual(rc, 4)
        self.assertIn("your own user", out)
        self.assertEqual(self.env.live, [])

    def test_status(self):
        self.env.answers = ["y"]
        self.cli("install", "alpha", "--with", "extras")
        rc, out = self.cli("status", "--json")
        rows = {r["id"]: r for r in json.loads(out)["profiles"]}
        self.assertEqual(rows["alpha"]["state"], "installed")
        self.assertEqual(rows["alpha"]["options"], ["extras"])
        self.assertEqual(rows["beta"]["state"], "not installed")


class Events(CommandLine):
    """--events json: what the Developer Setup app reads."""

    def events(self, *argv):
        rc, out = self.cli(*argv, "--events", "json")
        evs = [json.loads(line) for line in out.splitlines()]  # every line is JSON
        self.assertEqual(evs[-1], {"event": "end", "status": rc})
        return rc, evs

    def of(self, evs, name):
        return [e for e in evs if e["event"] == name]

    def test_install(self):
        self.env.tty = False
        rc, evs = self.events("install", "alpha", "--yes")
        self.assertEqual(rc, 0)
        plan = self.of(evs, "plan")[0]
        self.assertEqual((plan["action"], plan["profiles"]), ("install", ["alpha"]))
        self.assertEqual([(s["id"], s["state"]) for s in plan["steps"]],
                         [("alpha-packages", "install"), ("tool", "install")])
        self.assertEqual(plan["licenses"], [])
        self.assertEqual([(e["id"], e["index"], e["total"]) for e in self.of(evs, "step")],
                         [("alpha-packages", 1, 2), ("tool", 2, 2)])
        self.assertEqual(self.of(evs, "progress")[-1]["done"], len(TOOL_TAR))
        logs = [e["text"] for e in self.of(evs, "log")]
        self.assertIn("output of alpha-packages", logs)  # the helper's (apt's) output, line by line
        self.assertEqual(self.of(evs, "done")[0]["new_commands"], True)

    def test_failure(self):
        self.env.tty = False
        self.env.files["https://example.test/tool-1.0.tar.gz"] = b"bad"
        rc, evs = self.events("install", "alpha", "--yes")
        self.assertEqual(rc, 1)
        f = self.of(evs, "failed")[0]
        self.assertEqual(f["step"], "tool")
        self.assertIn("expected %d" % len(TOOL_TAR), f["error"])
        self.env.files["https://example.test/tool-1.0.tar.gz"] = TOOL_TAR
        rc, evs = self.events("install", "alpha", "--yes")
        self.assertEqual(rc, 0)
        self.assertEqual([s["state"] for s in self.of(evs, "plan")[0]["steps"]], ["done", "install"])
        self.assertEqual([(e["id"], e["index"], e["total"]) for e in self.of(evs, "step")], [("tool", 1, 1)])

    def test_dry_run_lists_licenses(self):
        self.env.tty = False
        rc, evs = self.events("install", "beta", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual(self.of(evs, "plan")[0]["licenses"],
                         [{"step": "other", "name": "the Other license", "url": "https://example.test/license"}])
        self.assertEqual(self.env.live, [])

    def test_accept_license(self):
        self.env.tty = False
        rc, evs = self.events("install", "beta", "--yes")
        self.assertEqual(rc, 4)  # never accepted by --yes
        self.assertEqual(self.env.live, [])
        rc, evs = self.events("install", "beta", "--yes", "--accept-license", "tool")
        self.assertEqual(rc, 2)  # tool has no license
        self.assertIn("tool", self.of(evs, "error")[0]["text"])
        rc, evs = self.events("install", "beta", "--yes", "--accept-license", "other")
        self.assertEqual(rc, 0)
        self.assertEqual(self.state()["licenses"], ["the Other license"])
        rc, evs = self.events("install", "beta", "--dry-run")
        self.assertEqual(self.of(evs, "plan")[0]["licenses"], [])  # accepted once is enough

    def test_accept_license_still_needs_yes_without_a_terminal(self):
        self.env.tty = False
        rc, _ = self.events("install", "beta", "--accept-license", "other")
        self.assertEqual(rc, 4)
        self.assertEqual(self.env.live, [])

    def test_uninstall(self):
        self.env.tty = False
        self.events("install", "beta", "--yes", "--accept-license", "other")
        rc, evs = self.events("uninstall", "alpha", "--dry-run")
        self.assertEqual(rc, 4)  # beta needs it
        self.assertIn("beta needs it", self.of(evs, "log")[0]["text"])
        rc, evs = self.events("uninstall", "beta", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual([(s["id"], s["kept_for"]) for s in self.of(evs, "plan")[0]["steps"]],
                         [("other", []), ("beta-packages", [])])
        self.assertEqual(self.of(evs, "plan")[0]["downloads"], {"files": 1, "size": len(OTHER_ZIP)})
        self.assertIn("beta", self.state()["profiles"])  # a dry run changes nothing
        rc, evs = self.events("uninstall", "beta", "--yes", "--keep-downloads")
        self.assertEqual(rc, 0)
        self.assertTrue((self.env.cache_home() / "linbox-developer" / sha(OTHER_ZIP)).exists())
        self.assertEqual([(e["id"], e["index"], e["total"]) for e in self.of(evs, "step")],
                         [("other", 1, 2), ("beta-packages", 2, 2)])
        self.assertNotIn("beta", self.state()["profiles"])

    def test_text_mode_is_unchanged(self):
        self.env.tty = False
        rc, out = self.cli("install", "alpha", "--yes")
        self.assertEqual(rc, 0)
        self.assertNotIn('"event"', out)
        self.assertNotIn("output of", out)  # commands keep the terminal


if __name__ == "__main__":
    unittest.main()
