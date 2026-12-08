"""The user side of Developer Setup: plans, installs and uninstalls profiles.

It runs as the user. Steps that need root (apt, apt-repo) go through
linbox-developer-helper with pkexec; everything else is written in the user's home:

  ~/.local/share/linbox-developer/STEP   downloaded tools, one directory per step
  ~/.local/bin/NAME                      symlinks to their commands
  ~/.bashrc                              a marked block, for tools that need one
  ~/.local/share/applications/           menu entries (linbox-developer-STEP.desktop)
  ~/.cache/linbox-developer/SHA256       verified downloads, reused on a retry; uninstall
                                         deletes them unless asked to keep them
  ~/.local/state/linbox/developer/state.json   what was done, so uninstall undoes only that

A step that is done is skipped on the next run, so after a failure the same command
retries from the failed step. A step shared by several profiles (same id, same
definition) is installed once and undone when the last profile using it is uninstalled.
"""
import hashlib
import json
import os
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path

from .env import Env
from .profile import (PROFILES_DIR, ProfileError, archive_format, human_size, load_all, options,
                      order, source_text, undo_text)

HELPER = "/usr/libexec/linbox-developer/linbox-developer-helper"
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_STOPPED = 0, 1, 2, 4
MARK_BEGIN = "# >>> linbox-developer %s >>>"
MARK_END = "# <<< linbox-developer %s <<<"


class StepError(Exception):
    pass


class Engine:
    def __init__(self, env=None, profiles_dir=PROFILES_DIR, out=print, elevate="pkexec", emit=None):
        self.env = env or Env()
        self.out = out
        self.emit = emit  # --events json: a callable taking each event (a dict); see main.py
        self.elevate = elevate  # "pkexec", or "sudo" (tests: `sudo -n`)
        self.profiles = load_all(profiles_dir)
        self.made = set()  # directories in the home that this run created (see _mkdir)

    def event(self, name, **fields):
        if self.emit:
            self.emit(dict(fields, event=name))

    def run_live(self, argv, **kw):
        """Run a command; with --events its output goes out as log events."""
        if self.emit:
            kw["on_line"] = self.out
        return self.env.run_live(argv, **kw)

    # --- paths and state -------------------------------------------------------------
    def data_root(self):
        return self.env.home() / ".local/share/linbox-developer"

    def step_dir(self, step_id):
        return self.data_root() / step_id

    def bin_dir(self):
        return self.env.home() / ".local/bin"

    def desktop_path(self, step_id):
        return self.env.home() / (".local/share/applications/linbox-developer-%s.desktop" % step_id)

    def cache_dir(self):
        return self.env.cache_home() / "linbox-developer"

    def state_path(self):
        return self.env.state_home() / "linbox/developer/state.json"

    def load(self):
        try:
            data = json.loads(self.state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for k in ("profiles", "steps"):
            data.setdefault(k, {})
        data.setdefault("licenses", [])
        return data

    def save(self, data):
        if self.made:
            data["made_dirs"] = sorted(set(data.get("made_dirs", [])) | self.made)
            self.made = set()
        p = self.state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".new")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, p)

    def _mkdir(self, path):
        """mkdir -p, remembering the directories in the home it created: uninstall removes
        them again if they are empty."""
        home = self.env.home()
        missing, d = [], Path(path)
        while d != home and d.is_relative_to(home) and not d.exists():
            missing.append(d)
            d = d.parent
        Path(path).mkdir(parents=True, exist_ok=True)
        self.made |= {str(m) for m in missing}

    def _tidy(self, data):
        """Remove the directories Developer Setup created that are empty now, deepest first."""
        left = []
        for d in sorted(data.get("made_dirs", []), key=lambda x: len(Path(x).parts), reverse=True):
            p = Path(d)
            try:
                if p.is_dir() and not p.is_symlink():
                    p.rmdir()
            except OSError:
                left.append(d)  # not empty: something else is in it now
        if left:
            data["made_dirs"] = sorted(left)
        else:
            data.pop("made_dirs", None)

    def expand(self, text, step_id):
        return text.replace("{dir}", str(self.step_dir(step_id))).replace("{home}", str(self.env.home()))

    # --- planning -----------------------------------------------------------------------
    def profile(self, pid):
        if pid not in self.profiles:
            raise ProfileError("no profile named %r (see: linbox-developer list)" % pid)
        return self.profiles[pid]

    def plan(self, pid, opts=()):
        """[(profile id, step)] in install order: required profiles first."""
        self.profile(pid)
        unknown = sorted(set(opts) - {o for q in order(self.profiles, pid) for o in options(self.profiles[q])})
        if unknown:
            raise ProfileError("%s has no option %s" % (pid, ", ".join(unknown)))
        return [(q, s) for q in order(self.profiles, pid) for s in self.profiles[q]["step"]
                if not s.get("optional") or s["optional"] in opts]

    def is_done(self, data, step_id):
        return data["steps"].get(step_id, {}).get("done", False)

    def describe(self, pid):
        """The full text of `show`: every step, where it comes from, and how it is undone."""
        p = self.profile(pid)
        data = self.load()
        lines = ["%s (%s)" % (p["name"], pid), "  " + p["description"]]
        if p.get("requires"):
            lines.append("  Requires: %s (installed first)" % ", ".join(p["requires"]))
        if options(p):
            lines.append("  Options: %s (install with --with NAME)" % ", ".join(options(p)))
        for n in p.get("notes", []):
            lines.append("  Note: " + n)
        for s in p["step"]:
            flag = "done" if self.is_done(data, s["id"]) else "    "
            opt = "  [option: %s]" % s["optional"] if s.get("optional") else ""
            lines.append("")
            lines.append("  %s %s: %s%s" % (flag, s["id"], s["summary"], opt))
            lines.append("         from: " + source_text(s))
            if s.get("license"):
                lines.append("         license: %s, %s" % (s["license"]["name"], s["license"]["url"]))
            lines.append("         undo: " + undo_text(s))
        return "\n".join(lines)

    def describe_json(self, pid):
        p = self.profile(pid)
        data = self.load()
        return {"id": pid, "name": p["name"], "description": p["description"],
                "requires": p.get("requires", []), "options": options(p), "notes": p.get("notes", []),
                "steps": [{"id": s["id"], "kind": s["kind"], "summary": s["summary"],
                           "optional": s.get("optional"), "source": source_text(s), "undo": undo_text(s),
                           "license": s.get("license"), "done": self.is_done(data, s["id"])}
                          for s in p["step"]]}

    def status(self):
        data = self.load()
        rows = []
        for pid in sorted(self.profiles):
            st = data["profiles"].get(pid)
            rows.append({"id": pid, "name": self.profiles[pid]["name"],
                         "state": "not installed" if st is None else ("installed" if st.get("complete")
                                                                      else "incomplete"),
                         "options": (st or {}).get("options", [])})
        return {"profiles": rows, "failed": data.get("failed")}

    # --- install ----------------------------------------------------------------------------
    def install(self, pid, opts=(), yes=False, dry_run=False, accept=()):
        """accept: ids of steps whose license the user accepted elsewhere (the GUI's dialog)."""
        plan = self.plan(pid, opts)
        bad = sorted(set(accept) - {s["id"] for _, s in plan if s.get("license")})
        if bad:
            raise ProfileError("--accept-license: %s is not a step with a license in this plan" % ", ".join(bad))
        data = self.load()
        arch = self.env.arch()
        for q in order(self.profiles, pid):
            if arch not in self.profiles[q].get("arch", ["amd64"]):
                self.out("%s is only available for %s, not %s." % (q, ", ".join(self.profiles[q].get(
                    "arch", ["amd64"])), arch or "this system"))
                return EXIT_STOPPED
        pending = [(q, s) for q, s in plan if not self.is_done(data, s["id"])]
        self.out("Installing %s:" % ", ".join(order(self.profiles, pid)))
        shown = set()
        for q, s in plan:
            if s["id"] in shown:
                continue  # a step shared by two of these profiles
            shown.add(s["id"])
            self.out("  %-8s %s: %s" % ("done" if (q, s) not in pending else "install", s["id"], s["summary"]))
            if (q, s) in pending:
                self.out("           from: " + source_text(s))
        if not pending:
            self.out("Everything is installed already.")
        steps, seen = [], set()
        for q, s in plan:
            if s["id"] not in seen:
                seen.add(s["id"])
                steps.append({"profile": q, "id": s["id"], "kind": s["kind"], "summary": s["summary"],
                              "source": source_text(s), "license": s.get("license"),
                              "state": "install" if (q, s) in pending else "done"})
        self.event("plan", action="install", profiles=order(self.profiles, pid), steps=steps,
                   licenses=[dict(lic, step=sid) for sid, lic in self._pending_licenses(pending, data)])
        if dry_run:
            return EXIT_OK
        if pending and not self._confirm_install(pending, data, yes, accept):
            return EXIT_STOPPED
        for q in order(self.profiles, pid):
            st = data["profiles"].setdefault(q, {"options": [], "complete": False})
            st["options"] = sorted(set(st["options"]) | (set(opts) & set(options(self.profiles[q]))))
        self.save(data)
        todo = list(dict.fromkeys(s["id"] for _, s in pending))
        for q, s in plan:
            rec = data["steps"].get(s["id"])
            if not self.is_done(data, s["id"]):
                self.out("==> %s: %s" % (s["id"], s["summary"]))
                self.event("step", id=s["id"], summary=s["summary"], index=todo.index(s["id"]) + 1,
                           total=len(todo))
                try:
                    created = getattr(self, "_do_" + s["kind"].replace("-", "_"))(q, s)
                except StepError as e:
                    data["failed"] = {"profile": pid, "step": s["id"], "error": str(e)}
                    self.save(data)
                    self.event("failed", step=s["id"], summary=s["summary"], error=str(e))
                    self.out("E: %s failed: %s" % (s["id"], e))
                    self.out("Nothing after it was done. Fix the problem and run the same command again: "
                             "finished steps are skipped.")
                    return EXIT_FAILED
                rec = data["steps"].setdefault(s["id"], {"profiles": []})
                rec.update(done=True, created=created, kind=s["kind"])
            if q not in rec["profiles"]:
                rec["profiles"] = sorted(set(rec["profiles"]) | {q})
            self.save(data)
        for q in order(self.profiles, pid):
            data["profiles"][q]["complete"] = True
        data.pop("failed", None)
        self.save(data)
        self.out("Done.")
        notes = [n for q in order(self.profiles, pid) for n in self.profiles[q].get("notes", [])]
        for n in notes:
            self.out("Note: " + n)
        new_commands = any(s.get("links") or s.get("bashrc") for _, s in pending)
        if new_commands:
            self.out("New commands are in ~/.local/bin; open a new terminal (or log in again) to use them.")
        self.event("done", notes=notes, new_commands=new_commands)
        return EXIT_OK

    def _pending_licenses(self, pending, data):
        """[(step id, license)] not accepted yet, each license once."""
        out = []
        for _, s in pending:
            lic = s.get("license")
            if lic and lic["name"] not in data["licenses"] and lic not in [x for _, x in out]:
                out.append((s["id"], lic))
        return out

    def _confirm_install(self, pending, data, yes, accept=()):
        licenses = []
        for sid, lic in self._pending_licenses(pending, data):
            steps = {s["id"] for _, s in pending if s.get("license") == lic}
            if steps & set(accept):
                self.out("%s: accepted (--accept-license)." % lic["name"])
                data["licenses"].append(lic["name"])
            else:
                licenses.append(lic)
        if (licenses or not yes) and not self.env.interactive():
            self.out("Not installing: %s. Run it in a terminal." % (
                "a license must be accepted first" if licenses else "no terminal to ask in, and no --yes"))
            return False
        for lic in licenses:
            self.out("")
            self.out("%s must be accepted to install this:" % lic["name"])
            self.out("    %s" % lic["url"])
            if self.env.ask("Read it there. Type \"yes\" to accept it: ").strip().lower() != "yes":
                self.out("Not accepted; nothing was installed.")
                return False
            data["licenses"].append(lic["name"])
        if not yes and self.env.ask("Install? [y/N] ").strip().lower() not in ("y", "yes"):
            self.out("Nothing was installed.")
            return False
        return True

    # --- privileged steps ---------------------------------------------------------------------
    def privileged(self, argv):
        if self.env.is_root():
            cmd = [HELPER] + argv
        elif self.elevate == "sudo":
            cmd = ["sudo", "-n", HELPER] + argv
        else:
            cmd = ["pkexec", HELPER] + argv
        return self.run_live(cmd)

    def _do_apt(self, pid, s):
        rc = self.privileged(["apt-install", pid, s["id"]])
        if rc != 0:
            raise StepError("installing the packages failed (status %s)" % rc)
        return {}

    def _do_apt_repo(self, pid, s):
        rc = self.privileged(["repo-add", pid, s["id"]])
        if rc != 0:
            raise StepError("adding the repository failed (status %s)" % rc)
        return {}

    # --- user steps ---------------------------------------------------------------------------
    def _fetch(self, s):
        """A verified copy of the step's download, from the cache or the network."""
        cache = self.cache_dir()
        self._mkdir(cache)
        final = cache / s["sha256"]
        if final.exists() and sha256_file(final) == s["sha256"]:
            self.out("Using the verified download in %s" % final)
            return final
        part = cache / (s["sha256"] + ".part")
        self.out("Downloading %s (%s)" % (s["url"], human_size(s["size"])))
        shown = [0, -1]  # last 10% step printed, last percent sent as an event

        def progress(done, total):
            pct = done * 100 // (total or s["size"])
            if pct > shown[1]:
                shown[1] = pct
                self.event("progress", step=s["id"], done=done, total=total or s["size"])
            if pct >= shown[0] + 10:
                shown[0] = pct - pct % 10
                self.out("    %d%%" % shown[0])

        try:
            self.env.download(s["url"], part, progress)
        except OSError as e:
            part.unlink(missing_ok=True)
            raise StepError("download failed: %s" % e) from None
        size = part.stat().st_size
        if size != s["size"]:
            part.unlink(missing_ok=True)
            raise StepError("the download is %d bytes, expected %d; it was deleted" % (size, s["size"]))
        got = sha256_file(part)
        if got != s["sha256"]:
            part.unlink(missing_ok=True)
            raise StepError("the download's SHA-256 is %s, expected %s; it was deleted. The file on the "
                            "server may have changed: retry, and report it if it fails again" % (got, s["sha256"]))
        os.replace(part, final)
        return final

    def _do_download(self, pid, s):
        archive = self._fetch(s)
        target = self.step_dir(s["id"])
        root = self.data_root()
        self._mkdir(root)
        tmp = root / (s["id"] + ".new")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir()
        try:
            unpack(archive, archive_format(s["url"]), tmp, s.get("strip", 0), Path(s["url"]).name)
        except (OSError, tarfile.TarError, zipfile.BadZipFile, ValueError) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise StepError("unpacking failed: %s" % e) from None
        if target.exists():
            shutil.rmtree(target)  # left by an earlier failed run of this step
        os.replace(tmp, target)
        created = {"dir": str(target), "links": [], "bashrc": False, "desktop": None}
        for name, rel in sorted(s.get("links", {}).items()):
            dest = target / rel
            if not dest.exists():
                raise StepError("%s is not in the download" % rel)
            link = self.bin_dir() / name
            if link.is_symlink() and self._ours(link):
                link.unlink()
            elif link.exists() or link.is_symlink():
                raise StepError("%s exists and was not made by Linbox Developer Setup; move it away and "
                                "run again" % link)
            self._mkdir(link.parent)
            link.symlink_to(dest)
            created["links"].append(name)
        env = {k: self.expand(v, s["id"]) for k, v in s.get("env", {}).items()}
        if s.get("bashrc"):
            body = ["export %s=%s" % (k, shell_quote(v)) for k, v in sorted(env.items())]
            body.append(self.expand(s["bashrc"], s["id"]))
            self._bashrc_add(s["id"], body)
            created["bashrc"] = True
        run_env = dict(env, PATH="%s:%s" % (self.bin_dir(), os.environ.get("PATH", "/usr/bin:/bin")))
        for cmd in s.get("post", []):
            argv = [self.expand(a, s["id"]) for a in cmd]
            self.out("$ " + " ".join(argv))
            rc = self.run_live(argv, extra_env=run_env, cwd=str(target))
            if rc != 0:
                raise StepError("%s exited with status %s" % (" ".join(argv), rc))
        if s.get("desktop"):
            d = s["desktop"]
            path = self.desktop_path(s["id"])
            self._mkdir(path.parent)
            path.write_text("[Desktop Entry]\nType=Application\nName=%s\nComment=%s\nExec=%s\nIcon=%s\n"
                            "Categories=%s\nTerminal=false\n# Added by Linbox Developer Setup.\n"
                            % (d["name"], d["comment"], self.expand(d["exec"], s["id"]),
                               self.expand(d["icon"], s["id"]), d["categories"]), encoding="utf-8")
            created["desktop"] = str(path)
        return created

    def _ours(self, link):
        try:
            return Path(os.readlink(link)).is_relative_to(self.data_root())
        except OSError:
            return False

    def _bashrc_add(self, step_id, body):
        rc = self.env.home() / ".bashrc"
        text = rc.read_text(encoding="utf-8") if rc.exists() else ""
        text = strip_block(text, step_id)
        if text and not text.endswith("\n"):
            text += "\n"
        text += "\n".join([MARK_BEGIN % step_id,
                           "# Added by Linbox Developer Setup; `linbox-developer uninstall` removes this block."]
                          + body + [MARK_END % step_id]) + "\n"
        rc.write_text(text, encoding="utf-8")

    def _do_file(self, pid, s):
        path = self.env.home() / s["path"][2:]
        if path.exists() or path.is_symlink():
            self.out("Kept your %s as it is." % s["path"])
            if s.get("note_if_exists"):
                self.out("Note: " + s["note_if_exists"])
            return {"path": str(path), "sha256": None}
        self._mkdir(path.parent)
        path.write_text(s["content"], encoding="utf-8")
        return {"path": str(path), "sha256": hashlib.sha256(s["content"].encode()).hexdigest()}

    # --- uninstall ------------------------------------------------------------------------------
    def uninstall(self, pid, yes=False, dry_run=False, keep_downloads=False):
        self.profile(pid)
        data = self.load()
        if pid not in data["profiles"]:
            self.out("%s is not installed." % pid)
            return EXIT_OK
        users = [q for q in data["profiles"] if q != pid and pid in order(self.profiles, q)]
        if users:
            self.out("Not uninstalling %s: %s needs it. Uninstall %s first." % (pid, ", ".join(users), ", ".join(users)))
            return EXIT_STOPPED
        steps = [s for s in reversed(self.profiles[pid]["step"])
                 if pid in data["steps"].get(s["id"], {}).get("profiles", [])]
        self.out("Uninstalling %s:" % pid)
        rows = []
        for s in steps:
            others = sorted(set(data["steps"][s["id"]]["profiles"]) - {pid})
            self.out("  %s: %s" % (s["id"], ("kept, %s uses it" % ", ".join(others)) if others
                                   else undo_text(s)))
            rows.append({"id": s["id"], "summary": s["summary"], "undo": undo_text(s), "kept_for": others})
        todo = [r["id"] for r in rows if not r["kept_for"]]
        downloads = self._downloads(data, [s for s in steps if s["id"] in todo])
        size = sum(f.stat().st_size for files in downloads.values() for f in files)
        if downloads:
            self.out("  Downloaded files: %s in %s, %s" % (
                human_size(size), self.cache_dir(),
                "kept (--keep-downloads)" if keep_downloads else "deleted (--keep-downloads keeps them)"))
        self.event("plan", action="uninstall", profiles=[pid], steps=rows,
                   downloads={"files": sum(len(f) for f in downloads.values()), "size": size})
        if dry_run:
            return EXIT_OK
        if not yes:
            if not self.env.interactive():
                self.out("Not uninstalling: no terminal to ask in, and no --yes.")
                return EXIT_STOPPED
            if self.env.ask("Uninstall? [y/N] ").strip().lower() not in ("y", "yes"):
                self.out("Nothing was changed.")
                return EXIT_STOPPED
        for s in steps:
            rec = data["steps"][s["id"]]
            if set(rec["profiles"]) - {pid}:
                rec["profiles"] = sorted(set(rec["profiles"]) - {pid})
                self.save(data)
                continue
            self.out("==> undo %s" % s["id"])
            self.event("step", id=s["id"], summary=s["summary"], index=todo.index(s["id"]) + 1, total=len(todo))
            try:
                getattr(self, "_undo_" + s["kind"].replace("-", "_"))(pid, s, rec.get("created") or {})
            except StepError as e:
                self.save(data)
                self.event("failed", step=s["id"], summary=s["summary"], error=str(e))
                self.out("E: %s: %s" % (s["id"], e))
                self.out("The steps after it are still installed; run the same command again to retry.")
                return EXIT_FAILED
            del data["steps"][s["id"]]
            self.save(data)
            if not keep_downloads:
                for f in downloads.get(s["id"], []):
                    f.unlink(missing_ok=True)
        del data["profiles"][pid]
        self._tidy(data)
        self.save(data)
        self.out("Done.")
        self.event("done", notes=[], new_commands=False)
        return EXIT_OK

    def _downloads(self, data, steps):
        """{step id: [cached files]} of the download steps being undone: the verified download
        and any partial one. A file that a step staying installed also downloaded is left out."""
        going = {s["id"] for s in steps}
        staying = {self._step(sid).get("sha256") for sid in data["steps"] if sid not in going}
        found = {}
        for s in steps:
            if s["kind"] != "download" or s["sha256"] in staying:
                continue
            files = [f for f in (self.cache_dir() / s["sha256"], self.cache_dir() / (s["sha256"] + ".part"))
                     if f.is_file() and not f.is_symlink()]
            if files:
                found[s["id"]] = files
        return found

    def _step(self, step_id):
        """A step's definition, from whichever profile has it ({} if none does any more)."""
        return next((s for p in self.profiles.values() for s in p["step"] if s["id"] == step_id), {})

    def _undo_apt(self, pid, s, created):
        rc = self.privileged(["apt-remove", pid, s["id"]])
        if rc == EXIT_STOPPED:
            raise StepError("the helper refused to remove the packages; nothing was removed")
        if rc != 0:
            raise StepError("removing the packages failed (status %s)" % rc)

    def _undo_apt_repo(self, pid, s, created):
        rc = self.privileged(["repo-remove", pid, s["id"]])
        if rc != 0:
            raise StepError("removing the repository failed (status %s)" % rc)

    def _undo_download(self, pid, s, created):
        for name in created.get("links", []):
            link = self.bin_dir() / name
            if link.is_symlink() and self._ours(link):
                link.unlink()
        if created.get("bashrc"):
            rc = self.env.home() / ".bashrc"
            if rc.exists():
                rc.write_text(strip_block(rc.read_text(encoding="utf-8"), s["id"]), encoding="utf-8")
        if created.get("desktop"):
            Path(created["desktop"]).unlink(missing_ok=True)
        target = self.step_dir(s["id"])
        if target.is_relative_to(self.data_root()) and target.exists():
            shutil.rmtree(target)

    def _undo_file(self, pid, s, created):
        path = Path(created.get("path") or (self.env.home() / s["path"][2:]))
        if not created.get("sha256") or not path.is_file():
            return
        if sha256_file(path) == created["sha256"]:
            path.unlink()
        else:
            self.out("Kept %s: you changed it." % s["path"])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def shell_quote(v):
    return "'" + v.replace("'", "'\\''") + "'"


def strip_block(text, step_id):
    """text without the marked block for step_id."""
    out, skip = [], False
    for line in text.splitlines(keepends=True):
        if line.rstrip("\n") == MARK_BEGIN % step_id:
            skip = True
        elif skip and line.rstrip("\n") == MARK_END % step_id:
            skip = False
        elif not skip:
            out.append(line)
    return "".join(out)


def _stripped(name, strip):
    parts = [p for p in name.split("/") if p not in ("", ".")]
    return "/".join(parts[strip:])


def unpack(archive, fmt, dest, strip, filename):
    """Unpack into dest, dropping the first `strip` path components. Nothing may land outside
    dest: tar uses Python's "data" filter (no absolute paths, no links out, no device files)."""
    if fmt == "file":
        shutil.copyfile(archive, dest / filename)
        os.chmod(dest / filename, 0o755)
        return
    if fmt == "tar":
        with tarfile.open(archive) as tf:
            members = []
            for m in tf.getmembers():
                name = _stripped(m.name, strip)
                if not name:
                    continue
                m.name = name
                if m.islnk():
                    m.linkname = _stripped(m.linkname, strip)
                members.append(m)
            tf.extractall(dest, members=members, filter="data")
        return
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            name = _stripped(info.filename, strip)
            if not name:
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError("symbolic links in zip archives are not supported: %s" % info.filename)
            if ".." in name.split("/"):
                raise ValueError("unsafe path in archive: %s" % info.filename)
            target = dest / name
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.chmod(target, (mode & 0o755) or 0o644)
