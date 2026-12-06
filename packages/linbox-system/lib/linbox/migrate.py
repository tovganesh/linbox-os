"""`linbox migrate`: run the numbered configuration migrations that packages ship.

A migration is an executable file
    /usr/lib/linbox/migrations/<scope>/<package>/<NNNN>-<name>
where scope is "system" (runs as root after `linbox update` and at boot) or "user"
(runs as each user when they log in). Migrations run once each, in number order
within a package. One that fails is not recorded and is retried next time; the later
migrations of the same package wait for it. Other packages carry on.

State (the migrations that have run) is kept in
    system: /var/lib/linbox/migrations/applied
    user:   ~/.local/state/linbox/migrations/applied
The first run for a system or a user records every migration that exists as applied
without running it: a fresh install or a new user already has the current defaults.

Each run gets LINBOX_BACKUP_DIR, an empty directory under the state directory, for
copies of the files it changes (see /usr/lib/linbox/migrations/lib.sh). Empty
backup directories are removed afterwards.
"""
import fcntl
import os
import re
import time

MIGRATIONS = "/usr/lib/linbox/migrations"
SYSTEM_STATE = "/var/lib/linbox/migrations"
NAME = re.compile(r"^(\d{4})-[a-z0-9][a-z0-9._-]*$")
PACKAGE = re.compile(r"^[a-z0-9][a-z0-9.+-]+$")
TIMEOUT = 300


class Migration:
    def __init__(self, package, name, path):
        self.package, self.name, self.path = package, name, path
        self.id = "%s/%s" % (package, name)
        self.number = int(name[:4])


def discover(env, scope):
    """(migrations in run order, problems): problems are files that are not valid migrations."""
    found, problems = [], []
    for pkgdir in env.glob("%s/%s" % (MIGRATIONS, scope), "*"):
        if not pkgdir.is_dir() or not PACKAGE.match(pkgdir.name):
            problems.append("%s: not a package directory" % pkgdir.name)
            continue
        for f in sorted(pkgdir.iterdir()):
            if not NAME.match(f.name):
                problems.append("%s/%s: name is not NNNN-name" % (pkgdir.name, f.name))
            elif not (f.is_file() and os.access(f, os.X_OK)):
                problems.append("%s/%s: not an executable file" % (pkgdir.name, f.name))
            else:
                found.append(Migration(pkgdir.name, f.name, f))
    found.sort(key=lambda m: (m.package, m.number, m.name))
    return found, problems


def state_dir(env, scope):
    return env.path(SYSTEM_STATE) if scope == "system" else env.state_home() / "linbox" / "migrations"


def load_applied(statedir):
    """{id: time} of applied migrations, or None if this scope has never run."""
    try:
        text = (statedir / "applied").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    applied = {}
    for line in text.splitlines():
        mid, _, when = line.partition("\t")
        if mid.strip():
            applied[mid.strip()] = when.strip()
    return applied


def save_applied(statedir, applied):
    tmp = statedir / "applied.new"
    tmp.write_text("".join("%s\t%s\n" % (k, applied[k]) for k in sorted(applied)), encoding="utf-8")
    os.replace(tmp, statedir / "applied")


def stamp(env):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(env.now()))


def status(env, scope):
    """A read-only report: what exists, what has run, what is pending."""
    migrations, problems = discover(env, scope)
    applied = load_applied(state_dir(env, scope))
    rows = [{"id": m.id, "state": "applied" if applied is not None and m.id in applied else
             "pending" if applied is not None else "baseline"} for m in migrations]
    return {"scope": scope, "first_run": applied is None, "migrations": rows, "problems": problems}


def run(env, scope, out=print):
    """Run pending migrations. Returns (ran, failed, skipped) lists of ids."""
    statedir = state_dir(env, scope)
    statedir.mkdir(parents=True, exist_ok=True, mode=0o755 if scope == "system" else 0o700)
    with open(statedir / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        migrations, problems = discover(env, scope)
        for p in problems:
            out("linbox migrate: ignoring %s" % p)
        applied = load_applied(statedir)
        if applied is None:
            # First run: nothing to migrate from. Record what exists, run nothing.
            applied = {m.id: stamp(env) + " baseline" for m in migrations}
            save_applied(statedir, applied)
            return [], [], []
        ran, failed, skipped, blocked = [], [], [], set()
        for m in migrations:
            if m.id in applied:
                continue
            if m.package in blocked:
                skipped.append(m.id)
                continue
            backup = statedir / "backups" / m.package / ("%s-%d" % (m.name, int(env.now())))
            backup.mkdir(parents=True, exist_ok=True)
            out("linbox migrate: running %s" % m.id)
            rc = env.run_live([str(m.path)], timeout=TIMEOUT, cwd=str(env.home()),
                              extra_env={"LINBOX_MIGRATION": m.id, "LINBOX_BACKUP_DIR": str(backup),
                                         "HOME": str(env.home())})
            for d in (backup, backup.parent, backup.parent.parent):
                try:
                    d.rmdir()  # only if empty
                except OSError:
                    break
            if rc == 0:
                applied[m.id] = stamp(env)
                save_applied(statedir, applied)
                ran.append(m.id)
            else:
                out("linbox migrate: %s failed (%s); it will be retried next time"
                    % (m.id, "timed out or could not run" if rc is None else "exit status %d" % rc))
                failed.append(m.id)
                blocked.add(m.package)
        return ran, failed, skipped
