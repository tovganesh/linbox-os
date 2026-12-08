"""Developer Setup: a Qt front end for `linbox-developer`. See linbox-developer-setup(1).

The app installs nothing itself. It runs the linbox-developer command for everything,
so the command line and the app share one engine and one record of what was done:

  list --json, status --json, show P --json    what the window shows
  install/uninstall ... --dry-run --events json
                                               the plan, shown before anything changes
                                               (quick: no network, no root)
  install/uninstall ... --yes --events json    the real run, read as it goes
                                               (the events are listed in linbox_developer.main)

Steps that need root go through pkexec, so Plasma's own password dialog asks for the
administrator password. A license is accepted only in its own dialog, by choosing
Accept; the app then passes --accept-license STEP. --yes never accepts one.
"""
import argparse
import html
import json
import os
import subprocess
import sys

from PySide6.QtCore import QObject, QProcess, Qt, Signal
from PySide6.QtGui import QFontDatabase, QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QSplitter, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

COMMAND = "/usr/bin/linbox-developer"
APP_ID = "in.linbox.DeveloperSetup"  # the .desktop file's name, and the Wayland app id
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_STOPPED = 0, 1, 2, 4
OPTION_LABELS = {"vscode": "Visual Studio Code"}


class CommandError(Exception):
    pass


def parse_events(text):
    """The JSON events in text; any other line (there should be none) becomes a log event."""
    events = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            ev = None
        events.append(ev if isinstance(ev, dict) and "event" in ev else {"event": "log", "text": line})
    return events


def reason(events):
    """Why a run stopped: its last error, else its last line of output."""
    errors = [e.get("text", "") for e in events if e.get("event") == "error"]
    logs = [e.get("text", "") for e in events if e.get("event") == "log" and e.get("text", "").strip()]
    return (errors or logs or ["linbox-developer stopped without saying why."])[-1]


def option_label(opt):
    return OPTION_LABELS.get(opt, opt)


def steps_tree(headers, width):
    tree = QTreeWidget()
    tree.setHeaderLabels(headers)
    tree.setColumnWidth(0, width)
    tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)  # keep both ends of long URLs
    return tree


def tree_item(text, state=""):
    """A row; its tooltip has the whole text, which may be elided in the view."""
    item = QTreeWidgetItem([text, state])
    item.setToolTip(0, text)
    return item


class Backend:
    """Runs linbox-developer. extra: options put before the command (tests: --profiles, --sudo)."""

    def __init__(self, command=COMMAND, extra=()):
        self.base = [command] + list(extra)

    def _run(self, args, timeout=60):
        try:
            return subprocess.run(self.base + list(args), capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise CommandError("Could not run %s: %s" % (self.base[0], e)) from None

    def query(self, *args):
        r = self._run(list(args) + ["--json"])
        if r.returncode != 0:
            raise CommandError((r.stderr or r.stdout).strip()
                               or "linbox-developer %s failed (status %d)" % (" ".join(args), r.returncode))
        try:
            return json.loads(r.stdout)
        except ValueError:
            raise CommandError("Unexpected output from linbox-developer %s." % " ".join(args)) from None

    def dry_run(self, *args):
        """(status, events) of a --dry-run: the plan; nothing is changed."""
        r = self._run(list(args) + ["--dry-run", "--events", "json"])
        events = parse_events(r.stdout) + [{"event": "log", "text": x} for x in r.stderr.splitlines()]
        status = next((e.get("status") for e in events if e.get("event") == "end"), None)
        return (r.returncode or EXIT_FAILED) if status is None else status, events

    def argv(self, *args):
        return self.base + list(args) + ["--events", "json"]


class Run(QObject):
    """One real run of linbox-developer --events json, read as it goes."""
    event = Signal(dict)
    finished = Signal(int)

    def __init__(self, argv, parent=None):
        super().__init__(parent)
        self.argv = list(argv)
        self.running = False
        self.status = None
        self._buf = b""
        self.proc = QProcess(self)
        self.proc.readyReadStandardOutput.connect(self._stdout)
        self.proc.readyReadStandardError.connect(self._stderr)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)

    def start(self):
        self.running, self.status, self._buf = True, None, b""
        self.proc.start(self.argv[0], self.argv[1:])

    def _stdout(self):
        self._buf += bytes(self.proc.readAllStandardOutput())
        *lines, self._buf = self._buf.split(b"\n")
        for line in lines:
            self._line(line)

    def _line(self, raw):
        for ev in parse_events(raw.decode("utf-8", "replace")):
            if ev["event"] == "end":
                self.status = ev.get("status")
            self.event.emit(ev)

    def _stderr(self):
        for line in bytes(self.proc.readAllStandardError()).decode("utf-8", "replace").splitlines():
            self.event.emit({"event": "log", "text": line})

    def _finished(self, code, exit_status):
        if not self.running:
            return
        self._stdout()
        if self._buf:
            self._line(self._buf)
            self._buf = b""
        self._stderr()
        self.running = False
        if self.status is None:  # it ended without its "end" event: it crashed or was killed
            self.event.emit({"event": "error", "text": "linbox-developer stopped unexpectedly (status %s)." % code})
            self.status = code if exit_status == QProcess.ExitStatus.NormalExit and code else EXIT_FAILED
        self.finished.emit(self.status)

    def _error(self, err):
        if err == QProcess.ProcessError.FailedToStart and self.running:
            self.running = False
            self.status = EXIT_FAILED
            self.event.emit({"event": "error", "text": "Could not start %s: %s" % (self.argv[0],
                                                                                 self.proc.errorString())})
            self.finished.emit(EXIT_FAILED)


class RunDialog(QDialog):
    """Progress of an install or uninstall: the current step, download progress, the full
    output behind Details, and at the end what happened. A failed run offers Retry, which
    runs the same command again: finished steps are skipped. It cannot be closed while the
    command runs (stopping apt half-way is worse than waiting)."""
    run_finished = Signal(int)

    def __init__(self, title, argv, done_text, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(620)
        self.done_text = done_text
        self.heading = QLabel("<b>%s</b>" % html.escape(title))
        self.step = QLabel()
        self.step.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details = QToolButton()
        self.details.setText("&Details")
        self.details.setCheckable(True)
        self.details.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.details.setArrowType(Qt.ArrowType.RightArrow)
        self.details.toggled.connect(self.show_details)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setMinimumHeight(220)
        self.log.hide()
        self.retry = QPushButton("&Retry")
        self.retry.clicked.connect(self.start)
        self.close_button = QPushButton("&Close")
        self.close_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addWidget(self.details)
        buttons.addStretch(1)
        buttons.addWidget(self.retry)
        buttons.addWidget(self.close_button)
        box = QVBoxLayout(self)
        for w in (self.heading, self.step, self.bar, self.result, self.log):
            box.addWidget(w)
        box.addLayout(buttons)
        self.run = Run(argv, self)
        self.run.event.connect(self.on_event)
        self.run.finished.connect(self.on_finished)
        self.status = None

    def show_details(self, on):
        self.log.setVisible(on)
        self.details.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.adjustSize()

    def start(self):
        self.status, self.failed, self.events, self.done_event = None, None, [], {}
        self.step.setText("Starting…")
        self.bar.setRange(0, 0)  # busy
        self.result.hide()
        self.retry.hide()
        self.close_button.setEnabled(False)
        self.log.appendPlainText("$ " + " ".join(self.run.argv))
        self.run.start()

    def running(self):
        return self.run.running

    def on_event(self, ev):
        self.events.append(ev)
        kind = ev.get("event")
        if kind in ("log", "error"):
            self.log.appendPlainText(ev.get("text", ""))
        elif kind == "step":
            self.step.setText("Step %s of %s: %s" % (ev.get("index"), ev.get("total"), ev.get("summary", "")))
            self.bar.setRange(0, 0)
        elif kind == "progress" and ev.get("total"):
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(ev.get("done", 0) * 1000 // ev["total"]))
        elif kind == "failed":
            self.failed = ev
        elif kind == "done":
            self.done_event = ev

    def on_finished(self, status):
        self.status = status
        self.bar.setRange(0, 1)
        self.bar.setValue(1 if status == EXIT_OK else 0)
        self.close_button.setEnabled(True)
        self.close_button.setDefault(True)
        if status == EXIT_OK:
            self.step.setText("Finished.")
            lines = [self.done_text] + ["Note: " + n for n in self.done_event.get("notes", [])]
            if self.done_event.get("new_commands"):
                lines.append("New commands are in ~/.local/bin. Open a new terminal (or log in again) to use them.")
            self.set_result("\n".join(lines))
        elif status == EXIT_FAILED:
            if self.failed:
                text = ("%s failed: %s\n\nThe steps before it are kept. Fix the problem and choose Retry: "
                        "finished steps are skipped." % (self.failed.get("summary") or self.failed.get("step"),
                                                         self.failed.get("error", "")))
            else:
                text = "It failed: %s\n\nChoose Retry to run it again." % reason(self.events)
            self.step.setText("Failed.")
            self.set_result(text)
            self.retry.show()
            self.details.setChecked(True)
        else:  # stopped before changing anything, or a usage error
            self.step.setText("Stopped.")
            self.set_result(reason(self.events))
        self.run_finished.emit(status)

    def set_result(self, text):
        self.result.setText(text)
        self.result.show()

    def reject(self):  # Esc
        if not self.running():
            super().reject()

    def closeEvent(self, ev):
        if self.running():
            ev.ignore()
        else:
            super().closeEvent(ev)


class PlanDialog(QDialog):
    """What an install or uninstall will do, with OK/Cancel."""

    def __init__(self, title, intro, rows, ok_text, footer="", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(620, 360)
        box = QVBoxLayout(self)
        label = QLabel(intro)
        label.setWordWrap(True)
        box.addWidget(label)
        tree = steps_tree(["Step", ""], 470)
        for text, state, children in rows:
            item = tree_item(text, state)
            for c in children:
                item.addChild(tree_item(c))
            tree.addTopLevelItem(item)
        tree.expandAll()
        box.addWidget(tree)
        if footer:
            f = QLabel(footer)
            f.setWordWrap(True)
            box.addWidget(f)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok_button = buttons.addButton(ok_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)


def uninstall_dialog(plan, parent=None):
    """The uninstall plan. If it would delete downloaded files, a ticked check box,
    delete_downloads, lets the user keep them (--keep-downloads)."""
    rows = [(s["summary"], "kept" if s["kept_for"] else "undo",
             ["Kept: %s uses it" % ", ".join(s["kept_for"])] if s["kept_for"] else ["Undo: " + s["undo"]])
            for s in plan["steps"]]
    d = PlanDialog("Uninstall", "Uninstalling undoes only what Developer Setup did. Packages the system "
                   "had before, and your own files, are kept.", rows, "&Uninstall", "", parent)
    d.delete_downloads = None
    downloads = plan.get("downloads") or {}
    if downloads.get("files"):
        d.delete_downloads = QCheckBox("Also delete the &downloaded files (%s). Installing again "
                                       "downloads them again." % human_size(downloads["size"]))
        d.delete_downloads.setChecked(True)
        d.layout().insertWidget(d.layout().count() - 1, d.delete_downloads)
    return d


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else ("%.1f %s" % (n, unit))
        n /= 1000.0


class LicenseDialog(QDialog):
    """A license to accept. Decline is the default button."""

    def __init__(self, lic, step_summary, parent=None):
        super().__init__(parent)
        self.setWindowTitle("License")
        self.setMinimumWidth(480)
        box = QVBoxLayout(self)
        text = QLabel("<p>To install <b>%s</b>, you must accept <b>%s</b>:</p>"
                      "<p><a href=\"%s\">%s</a></p><p>Read it there, then choose Accept or Decline.</p>"
                      % (html.escape(step_summary), html.escape(lic["name"]), html.escape(lic["url"]),
                         html.escape(lic["url"])))
        text.setWordWrap(True)
        text.setOpenExternalLinks(True)
        box.addWidget(text)
        buttons = QDialogButtonBox()
        self.accept_button = buttons.addButton("&Accept", QDialogButtonBox.ButtonRole.AcceptRole)
        self.decline_button = buttons.addButton("&Decline", QDialogButtonBox.ButtonRole.RejectRole)
        self.accept_button.setAutoDefault(False)
        self.decline_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.decline_button.setFocus()


class MainWindow(QMainWindow):
    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.setWindowTitle("Developer Setup")
        self.resize(980, 640)
        self.rows, self.state_of, self.failed, self.shown = [], {}, None, {}
        self.dialog = None
        self.option_boxes = {}

        self.list = QListWidget()
        self.list.setMinimumWidth(230)
        self.list.currentRowChanged.connect(lambda _: self.show_profile())
        self.title = QLabel()
        f = self.title.font()
        f.setPointSizeF(f.pointSizeF() * 1.4)
        f.setBold(True)
        self.title.setFont(f)
        self.description = QLabel()
        self.state = QLabel()
        self.failed_label = QLabel()
        self.failed_label.setStyleSheet("color: palette(highlight);")
        self.notes = QLabel()
        for w in (self.description, self.state, self.failed_label, self.notes):
            w.setWordWrap(True)
        self.steps = steps_tree(["Step", "Status"], 560)
        self.options = QVBoxLayout()
        self.install_button = QPushButton("&Install")
        self.install_button.clicked.connect(self.install)
        self.uninstall_button = QPushButton("&Uninstall")
        self.uninstall_button.clicked.connect(self.uninstall)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.uninstall_button)
        buttons.addWidget(self.install_button)

        right = QWidget()
        box = QVBoxLayout(right)
        for w in (self.title, self.description, self.state, self.failed_label, self.notes):
            box.addWidget(w)
        box.addWidget(QLabel("Each step, where it comes from, and how uninstalling undoes it:"))
        box.addWidget(self.steps, 1)
        box.addLayout(self.options)
        box.addLayout(buttons)
        split = QSplitter()
        split.addWidget(self.list)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)
        self.refresh()
        self.list.setFocus()  # keyboard: type a profile's first letter, then Alt+I

    # --- prompts; tests replace these ---------------------------------------------------
    def confirm(self, dialog):
        return dialog.exec() == QDialog.DialogCode.Accepted

    def confirm_install(self, plan):
        todo = [s for s in plan["steps"] if s["state"] == "install"]
        rows = [(s["summary"], "install" if s["state"] == "install" else "already installed",
                 ["From: " + s["source"]] if s["state"] == "install" else []) for s in plan["steps"]]
        root = any(s["kind"] in ("apt", "apt-repo") for s in todo)
        return self.confirm(PlanDialog(
            "Install", "Developer Setup will install these, in this order:", rows, "&Install",
            "Debian packages and repositories need the administrator password." if root else "", self))

    def accept_license(self, lic, step_summary):
        return self.confirm(LicenseDialog(lic, step_summary, self))

    def confirm_uninstall(self, plan):
        """None if cancelled, else the extra arguments for the uninstall command."""
        d = uninstall_dialog(plan, self)
        if not self.confirm(d):
            return None
        return [] if d.delete_downloads is None or d.delete_downloads.isChecked() else ["--keep-downloads"]

    def info(self, text):
        QMessageBox.information(self, "Developer Setup", text)

    def error(self, text):
        QMessageBox.warning(self, "Developer Setup", text)

    # --- the window ---------------------------------------------------------------------
    def refresh(self, keep=None):
        keep = keep or self.current()
        try:
            self.rows = self.backend.query("list")
            st = self.backend.query("status")
        except CommandError as e:
            self.error(str(e))
            return
        self.state_of = {r["id"]: r for r in st["profiles"]}
        self.failed = st.get("failed")
        self.shown = {}
        self.list.blockSignals(True)
        self.list.clear()
        select = 0
        for i, r in enumerate(self.rows):
            item = QListWidgetItem("%s\n%s" % (r["name"], self.state_text(r["id"])))
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.list.addItem(item)
            if r["id"] == keep:
                select = i
        self.list.blockSignals(False)
        if self.rows:
            self.list.setCurrentRow(select)
            self.show_profile()

    def current(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def name(self, pid):
        return next((r["name"] for r in self.rows if r["id"] == pid), pid)

    def state_text(self, pid):
        st = self.state_of.get(pid, {})
        state = st.get("state", "not installed")
        text = {"installed": "Installed", "incomplete": "Not finished", "not installed": "Not installed"}.get(
            state, state)
        if st.get("options"):
            text += " (with %s)" % ", ".join(option_label(o) for o in st["options"])
        return text

    def show_profile(self):
        pid = self.current()
        if pid is None:
            return
        if pid not in self.shown:
            try:
                self.shown[pid] = self.backend.query("show", pid)
            except CommandError as e:
                self.error(str(e))
                return
        p = self.shown[pid]
        self.title.setText(p["name"])
        self.description.setText(p["description"])
        state = self.state_text(pid)
        if p.get("requires"):
            state += ". Installs %s first." % ", ".join(self.name(q) for q in p["requires"])
        self.state.setText(state)
        f = self.failed if self.failed and self.failed.get("profile") == pid else None
        self.failed_label.setText("The last install stopped at %s: %s\nInstall continues from that step."
                                  % (f["step"], f["error"]) if f else "")
        self.failed_label.setVisible(bool(f))
        self.notes.setText("\n".join("Note: " + n for n in p.get("notes", [])))
        self.notes.setVisible(bool(p.get("notes")))
        while self.options.count():
            w = self.options.takeAt(0).widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.option_boxes = {}
        installed_opts = self.state_of.get(pid, {}).get("options", [])
        for opt in p.get("options", []):
            cb = QCheckBox("Also install %s" % option_label(opt))
            cb.setChecked(opt in installed_opts)
            cb.setToolTip("Unchecking an installed option does not remove it; uninstall the profile for that.")
            cb.toggled.connect(lambda _: self.update_profile())
            self.options.addWidget(cb)
            self.option_boxes[opt] = cb
        self.update_profile()

    def selected_options(self):
        return [o for o, cb in self.option_boxes.items() if cb.isChecked()]

    def update_profile(self):
        pid = self.current()
        p = self.shown.get(pid)
        if not p:
            return
        opts = set(self.selected_options())
        self.steps.clear()
        for s in p["steps"]:
            if s["done"]:
                status = "installed"
            elif s.get("optional") and s["optional"] not in opts:
                status = "not selected"
            else:
                status = "to install"
            item = tree_item(s["summary"], status)
            item.addChild(tree_item("From: " + s["source"]))
            if s.get("license"):
                item.addChild(tree_item("License: %s, %s" % (s["license"]["name"], s["license"]["url"])))
            item.addChild(tree_item("Undo: " + s["undo"]))
            self.steps.addTopLevelItem(item)
        self.steps.expandAll()
        st = self.state_of.get(pid, {})
        state = st.get("state", "not installed")
        new_opts = opts - set(st.get("options", []))
        if state == "installed" and not new_opts:
            self.install_button.setText("Installed")
            self.install_button.setEnabled(False)
        else:
            self.install_button.setText({"incomplete": "&Continue install"}.get(state, "&Install"))
            self.install_button.setEnabled(True)
        self.uninstall_button.setEnabled(state != "not installed")

    # --- install and uninstall ------------------------------------------------------------
    def install(self):
        pid = self.current()
        args = ["install", pid] + [x for o in self.selected_options() for x in ("--with", o)]
        status, events = self.backend.dry_run(*args)
        plan = next((e for e in events if e.get("event") == "plan"), None)
        if status != EXIT_OK or plan is None:
            self.error(reason(events))
            return
        if not any(s["state"] == "install" for s in plan["steps"]):
            self.info("Everything is installed already.")
            self.refresh(pid)
            return
        if not self.confirm_install(plan):
            return
        accept = []
        for lic in plan.get("licenses", []):
            summary = next((s["summary"] for s in plan["steps"] if s["id"] == lic["step"]), lic["step"])
            if not self.accept_license(lic, summary):
                self.info("Nothing was installed: %s was not accepted." % lic["name"])
                return
            accept += ["--accept-license", lic["step"]]
        self.start_run(pid, "Installing %s" % self.name(pid), args + ["--yes"] + accept,
                       "%s is installed." % self.name(pid))

    def uninstall(self):
        pid = self.current()
        status, events = self.backend.dry_run("uninstall", pid)
        plan = next((e for e in events if e.get("event") == "plan"), None)
        if status != EXIT_OK or plan is None:
            (self.info if status in (EXIT_OK, EXIT_STOPPED) else self.error)(reason(events))
            self.refresh(pid)
            return
        extra = self.confirm_uninstall(plan)
        if extra is None:
            return
        self.start_run(pid, "Uninstalling %s" % self.name(pid), ["uninstall", pid, "--yes"] + extra,
                       "%s is uninstalled." % self.name(pid))

    def start_run(self, pid, title, args, done_text):
        self.dialog = RunDialog(title, self.backend.argv(*args), done_text, self)
        self.dialog.run_finished.connect(lambda _: self.refresh(pid))
        self.dialog.open()
        self.dialog.start()

    def running(self):
        return bool(self.dialog and self.dialog.running())

    def closeEvent(self, ev):
        if self.running():
            ev.ignore()
            self.info("Wait for Developer Setup to finish: stopping it half-way could leave packages "
                      "half-installed.")
        else:
            super().closeEvent(ev)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="linbox-developer-setup",
                                 description="Developer Setup: install developer profiles on Linbox OS.")
    ap.add_argument("--version", action="store_true", help="show the version and exit")
    ap.add_argument("--command", default=COMMAND, help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--profiles", help=argparse.SUPPRESS)  # tests only
    ap.add_argument("--sudo", action="store_true", help=argparse.SUPPRESS)  # tests only
    args, qt_args = ap.parse_known_args(sys.argv[1:] if argv is None else argv)
    if args.version:
        from linbox_developer import __version__
        print("linbox-developer-setup %s" % __version__)
        return 0
    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("Developer Setup")
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(QIcon.fromTheme("applications-development"))
    if os.geteuid() == 0:
        QMessageBox.critical(None, "Developer Setup", "Run Developer Setup as your own user, not root: "
                             "tools are installed in your home, and it asks for the administrator "
                             "password when a step needs it.")
        return EXIT_STOPPED
    extra = (["--profiles", args.profiles] if args.profiles else []) + (["--sudo"] if args.sudo else [])
    window = MainWindow(Backend(args.command, extra))
    window.show()
    return app.exec()
