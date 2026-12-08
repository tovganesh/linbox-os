"""Tests for the Developer Setup app, offscreen, against a fake linbox-developer.

They need PySide6 (python3-pyside6.qtwidgets). Without it they are skipped, unless
LINBOX_REQUIRE_GUI_TESTS is set (the package build sets it).
"""
import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QApplication
    from linbox_developer_setup import app as gui
except ImportError:
    if os.environ.get("LINBOX_REQUIRE_GUI_TESTS"):
        raise
    gui = None

FAKE = str(HERE / "fake_linbox_developer.py")
VSCODE_LICENSE = {"name": "the VS Code license", "url": "https://example.test/vscode-license"}


def step(sid, summary, kind="apt", optional=None, license=None, done=False):
    return {"id": sid, "kind": kind, "summary": summary, "optional": optional, "source": "Debian: " + sid,
            "undo": "removes " + sid, "license": license, "done": done}


SHOW = {
    "web": {"id": "web", "name": "Web development", "description": "Node.js", "requires": [],
            "options": ["vscode"], "notes": ["Use fnm."],
            "steps": [step("web-packages", "git and build tools"),
                      step("fnm", "fnm and Node.js LTS", kind="download"),
                      step("vscode", "Visual Studio Code", optional="vscode", license=VSCODE_LICENSE)]},
    "android": {"id": "android", "name": "Android development", "description": "Android Studio",
                "requires": [], "options": [], "notes": [], "steps": [step("android-packages", "a JDK")]},
}


def status(**states):
    rows = [{"id": pid, "name": SHOW[pid]["name"], "state": states.get(pid, "not installed"), "options": []}
            for pid in sorted(SHOW)]
    return {"profiles": rows, "failed": None}


def plan_event(action, steps, licenses=()):
    return {"event": "plan", "action": action, "profiles": ["web"], "steps": steps, "licenses": list(licenses)}


WEB_PLAN = plan_event("install", [
    {"profile": "web", "id": "web-packages", "kind": "apt", "summary": "git and build tools",
     "source": "Debian", "license": None, "state": "install"},
    {"profile": "web", "id": "fnm", "kind": "download", "summary": "fnm and Node.js LTS",
     "source": "https://example.test/fnm.zip", "license": None, "state": "install"},
    {"profile": "web", "id": "vscode", "kind": "apt", "summary": "Visual Studio Code",
     "source": "Microsoft", "license": VSCODE_LICENSE, "state": "install"}],
    [dict(VSCODE_LICENSE, step="vscode")])
INSTALL_OK = {"status": 0, "status_after": status(web="installed"), "events": [
    {"event": "step", "id": "web-packages", "summary": "git and build tools", "index": 1, "total": 3},
    {"event": "log", "text": "Setting up git ..."},
    {"event": "step", "id": "fnm", "summary": "fnm and Node.js LTS", "index": 2, "total": 3},
    {"event": "progress", "step": "fnm", "done": 50, "total": 100},
    {"event": "progress", "step": "fnm", "done": 100, "total": 100},
    {"event": "done", "notes": ["Use fnm."], "new_commands": True}]}
INSTALL_FAILED = {"status": 1, "status_after": dict(status(web="incomplete"), failed={
    "profile": "web", "step": "fnm", "error": "the download is 3 bytes, expected 100"}), "events": [
    {"event": "step", "id": "fnm", "summary": "fnm and Node.js LTS", "index": 1, "total": 2},
    {"event": "failed", "step": "fnm", "summary": "fnm and Node.js LTS",
     "error": "the download is 3 bytes, expected 100; it was deleted"},
    {"event": "log", "text": "E: fnm failed"}]}


def wait_for(cond, timeout=15):
    deadline = time.monotonic() + timeout
    while not cond():
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.01)


@unittest.skipIf(gui is None, "PySide6 is not installed")
class SetupApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["FAKE_DIR"] = self.tmp.name
        self.scenario({})
        self.messages, self.prompts = [], []
        self.answers = {"confirm_install": True, "accept_license": True, "confirm_uninstall": []}

    def tearDown(self):
        for w in QApplication.topLevelWidgets():
            w.close()
            w.deleteLater()
        QApplication.processEvents()
        self.tmp.cleanup()

    def scenario(self, extra):
        sc = {"list": [{"id": pid, "name": SHOW[pid]["name"], "description": SHOW[pid]["description"],
                        "state": "not installed", "options": SHOW[pid]["options"]} for pid in sorted(SHOW)],
              "status": status(), "show": copy.deepcopy(SHOW),
              "install-dry": [{"status": 0, "events": [WEB_PLAN]}], "install": [INSTALL_OK],
              "uninstall-dry": [{"status": 0, "events": [plan_event("uninstall", [
                  {"id": "fnm", "summary": "fnm and Node.js LTS", "undo": "deletes it", "kept_for": []}])]}],
              "uninstall": [{"status": 0, "status_after": status(), "events": [
                  {"event": "step", "id": "fnm", "summary": "fnm", "index": 1, "total": 1},
                  {"event": "done", "notes": [], "new_commands": False}]}]}
        sc.update(extra)
        (self.dir / "scenario.json").write_text(json.dumps(sc), encoding="utf-8")

    def calls(self, cmd=None):
        p = self.dir / "calls.jsonl"
        rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        return [r for r in rows if cmd is None or r[0] == cmd]

    def window(self, select="web"):
        w = gui.MainWindow(gui.Backend(sys.executable, [FAKE]))
        w.info = lambda text: self.messages.append(("info", text))
        w.error = lambda text: self.messages.append(("error", text))

        def prompt(name):
            def answer(*args):
                self.prompts.append((name, args))
                return self.answers[name]
            return answer
        for name in self.answers:
            setattr(w, name, prompt(name))
        ids = [w.list.item(i).data(gui.Qt.ItemDataRole.UserRole) for i in range(w.list.count())]
        w.list.setCurrentRow(ids.index(select))
        w.show()
        return w

    def finish(self, w):
        wait_for(lambda: w.dialog is not None and w.dialog.status is not None)
        return w.dialog

    def test_shows_profiles_and_every_step(self):
        w = self.window()
        self.assertEqual(w.list.count(), 2)
        self.assertEqual(w.list.currentItem().text(), "Web development\nNot installed")
        self.assertEqual(w.title.text(), "Web development")
        self.assertEqual(w.notes.text(), "Note: Use fnm.")
        self.assertEqual(w.steps.topLevelItemCount(), 3)
        vscode = w.steps.topLevelItem(2)
        self.assertEqual(vscode.text(1), "not selected")
        self.assertEqual([vscode.child(i).text(0) for i in range(vscode.childCount())],
                         ["From: Debian: vscode", "License: the VS Code license, https://example.test/vscode-license",
                          "Undo: removes vscode"])
        w.option_boxes["vscode"].setChecked(True)
        self.assertEqual(w.steps.topLevelItem(2).text(1), "to install")
        self.assertTrue(w.install_button.isEnabled())
        self.assertFalse(w.uninstall_button.isEnabled())

    def test_install_with_a_license(self):
        w = self.window()
        w.option_boxes["vscode"].setChecked(True)
        w.install_button.click()
        d = self.finish(w)
        self.assertEqual(self.calls("install"), [
            ["install", "web", "--with", "vscode", "--dry-run", "--events", "json"],
            ["install", "web", "--with", "vscode", "--yes", "--accept-license", "vscode", "--events", "json"]])
        self.assertEqual([p[0] for p in self.prompts], ["confirm_install", "accept_license"])
        self.assertEqual(self.prompts[1][1], (dict(VSCODE_LICENSE, step="vscode"), "Visual Studio Code"))
        self.assertEqual(d.status, 0)
        self.assertIn("Web development is installed.", d.result.text())
        self.assertIn("Note: Use fnm.", d.result.text())
        self.assertIn("open a new terminal", d.result.text().lower())
        self.assertIn("Setting up git ...", d.log.toPlainText())
        self.assertEqual((d.bar.value(), d.bar.maximum()), (1, 1))
        self.assertTrue(d.retry.isHidden())
        wait_for(lambda: w.list.currentItem().text() == "Web development\nInstalled")
        self.assertFalse(w.install_button.isEnabled())
        self.assertTrue(w.uninstall_button.isEnabled())

    def test_declined_license_installs_nothing(self):
        self.answers["accept_license"] = False
        w = self.window()
        w.option_boxes["vscode"].setChecked(True)
        w.install_button.click()
        self.assertIsNone(w.dialog)
        self.assertEqual(len(self.calls("install")), 1)  # only the dry run
        self.assertEqual(self.messages, [("info", "Nothing was installed: the VS Code license was not accepted.")])

    def test_cancel_installs_nothing(self):
        self.answers["confirm_install"] = False
        w = self.window()
        w.install_button.click()
        self.assertIsNone(w.dialog)
        self.assertEqual(len(self.calls("install")), 1)

    def test_failure_then_retry(self):
        no_license = plan_event("install", WEB_PLAN["steps"][:2])
        self.scenario({"install": [INSTALL_FAILED, INSTALL_OK], "install-dry": [{"status": 0, "events": [no_license]}]})
        w = self.window()
        w.install_button.click()
        d = self.finish(w)
        self.assertEqual(d.status, 1)
        self.assertIn("fnm and Node.js LTS failed: the download is 3 bytes", d.result.text())
        self.assertIn("choose Retry", d.result.text())
        self.assertFalse(d.retry.isHidden())
        self.assertFalse(d.log.isHidden())  # the details open by themselves
        wait_for(lambda: "Not finished" in w.list.currentItem().text())
        self.assertIn("The last install stopped at fnm", w.failed_label.text())
        self.assertEqual(w.install_button.text(), "&Continue install")
        d.retry.click()
        wait_for(lambda: d.status == 0)
        real = [c for c in self.calls("install") if "--dry-run" not in c]
        self.assertEqual(real, [["install", "web", "--yes", "--events", "json"]] * 2)
        self.assertTrue(d.retry.isHidden())

    def test_dry_run_error_is_shown(self):
        self.scenario({"install-dry": [{"status": 4, "events": [
            {"event": "log", "text": "web is only available for amd64, not arm64."}]}]})
        w = self.window()
        w.install_button.click()
        self.assertIsNone(w.dialog)
        self.assertEqual(self.messages, [("error", "web is only available for amd64, not arm64.")])

    def test_uninstall(self):
        self.scenario({"status": status(web="installed")})
        w = self.window()
        w.uninstall_button.click()
        d = self.finish(w)
        self.assertEqual(self.calls("uninstall"), [["uninstall", "web", "--dry-run", "--events", "json"],
                                                   ["uninstall", "web", "--yes", "--events", "json"]])
        self.assertEqual(self.prompts[0][1][0]["steps"][0]["undo"], "deletes it")
        self.assertIn("Web development is uninstalled.", d.result.text())
        wait_for(lambda: w.list.currentItem().text() == "Web development\nNot installed")

    def test_uninstall_keeping_the_downloads(self):
        self.scenario({"status": status(web="installed")})
        self.answers["confirm_uninstall"] = ["--keep-downloads"]
        w = self.window()
        w.uninstall_button.click()
        self.finish(w)
        self.assertEqual(self.calls("uninstall")[1], ["uninstall", "web", "--yes", "--keep-downloads",
                                                      "--events", "json"])

    def test_uninstall_cancelled(self):
        self.scenario({"status": status(web="installed")})
        self.answers["confirm_uninstall"] = None
        w = self.window()
        w.uninstall_button.click()
        self.assertIsNone(w.dialog)
        self.assertEqual(len(self.calls("uninstall")), 1)

    def test_uninstall_dialog_offers_to_delete_downloads(self):
        steps = [{"id": "fnm", "summary": "fnm", "undo": "deletes it", "kept_for": []}]
        d = gui.uninstall_dialog({"steps": steps, "downloads": {"files": 0, "size": 0}})
        self.assertIsNone(d.delete_downloads)
        d = gui.uninstall_dialog({"steps": steps, "downloads": {"files": 2, "size": 3_000_000_000}})
        self.assertTrue(d.delete_downloads.isChecked())
        self.assertIn("(3.0 GB)", d.delete_downloads.text())
        w = self.window()
        for checked, extra in ((True, []), (False, ["--keep-downloads"])):
            w.confirm = lambda dialog, c=checked: (dialog.delete_downloads.setChecked(c), True)[1]
            self.assertEqual(gui.MainWindow.confirm_uninstall(w, {"steps": steps, "downloads": {
                "files": 1, "size": 5}}), extra)

    def test_uninstall_refused_while_required(self):
        self.scenario({"status": status(android="installed"), "uninstall-dry": [{"status": 4, "events": [
            {"event": "log", "text": "Uninstalling android:"},
            {"event": "log", "text": "Not uninstalling android: flutter needs it. Uninstall flutter first."}]}]})
        w = self.window("android")
        w.uninstall_button.click()
        self.assertIsNone(w.dialog)
        self.assertEqual(self.messages,
                         [("info", "Not uninstalling android: flutter needs it. Uninstall flutter first.")])
        self.assertEqual(len(self.calls("uninstall")), 1)

    def test_cannot_close_while_running(self):
        slow = dict(INSTALL_OK, delay=0.3)
        self.scenario({"install": [slow]})
        w = self.window()
        w.install_button.click()
        wait_for(lambda: w.dialog.step.text().startswith("Step 1 of 3"))
        self.assertFalse(w.dialog.close_button.isEnabled())
        w.dialog.reject()  # Esc
        w.dialog.close()
        self.assertTrue(w.dialog.isVisible())
        w.close()
        self.assertTrue(w.isVisible())
        self.assertIn("Wait for Developer Setup to finish", self.messages[-1][1])
        d = self.finish(w)
        self.assertEqual(d.status, 0)
        d.close_button.click()
        self.assertFalse(d.isVisible())

    def test_crash_without_end_event(self):
        self.scenario({"install": [{"crash": 3, "status": 0, "events": [
            {"event": "step", "id": "fnm", "summary": "fnm", "index": 1, "total": 1}]}]})
        w = self.window()
        w.install_button.click()
        d = self.finish(w)
        self.assertEqual(d.status, 3)
        self.assertIn("stopped unexpectedly", d.log.toPlainText())

    def test_command_that_cannot_start(self):
        w = self.window()
        d = gui.RunDialog("x", ["/nonexistent/linbox-developer"], "done", w)
        d.start()
        wait_for(lambda: d.status is not None)
        self.assertEqual(d.status, 1)
        self.assertIn("Could not start", d.log.toPlainText())

    def test_license_dialog_defaults_to_decline(self):
        d = gui.LicenseDialog(VSCODE_LICENSE, "Visual Studio Code")
        self.assertTrue(d.decline_button.isDefault())
        self.assertFalse(d.accept_button.isDefault() or d.accept_button.autoDefault())
        self.assertIn("https://example.test/vscode-license", d.findChild(gui.QLabel).text())

    def test_keyboard(self):
        # The VM test drives the app with keys only: the list has focus, the buttons have
        # Alt shortcuts, and Enter accepts a plan.
        w = self.window()
        self.assertIs(w.focusWidget(), w.list)
        self.assertEqual((w.install_button.text(), w.uninstall_button.text()), ("&Install", "&Uninstall"))
        d = gui.PlanDialog("Install", "intro", [("a step", "install", [])], "&Install", "", w)
        self.assertTrue(d.ok_button.isDefault())
        r = gui.RunDialog("x", ["/bin/true"], "done", w)
        self.assertEqual((r.retry.text(), r.close_button.text(), r.details.text()), ("&Retry", "&Close", "&Details"))


@unittest.skipIf(gui is None, "PySide6 is not installed")
class Helpers(unittest.TestCase):
    def test_parse_events(self):
        self.assertEqual(gui.parse_events('{"event": "log", "text": "a"}\nnot json\n[1]\n\n'),
                         [{"event": "log", "text": "a"}, {"event": "log", "text": "not json"},
                          {"event": "log", "text": "[1]"}])

    def test_reason(self):
        self.assertEqual(gui.reason([{"event": "log", "text": "a"}, {"event": "error", "text": "b"},
                                     {"event": "log", "text": "c"}]), "b")
        self.assertEqual(gui.reason([{"event": "log", "text": "a"}, {"event": "log", "text": " "}]), "a")


if __name__ == "__main__":
    unittest.main()
