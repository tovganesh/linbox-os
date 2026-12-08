"""Command-line entry point for `linbox-developer`. See linbox-developer(1).

Exit codes: 0 success; 1 a step failed (run the same command again to retry); 2 usage
error or a bad profile; 4 stopped before changing anything (the user said no, a license
was not accepted, run as root, wrong architecture, or another profile needs this one).

With --events json, install and uninstall write one JSON object per line instead of
text, for the Developer Setup app. Each has an "event" key:
  plan      action, profiles, steps (and licenses not accepted yet, for install; for
            uninstall, downloads: the files and size of the downloads it deletes)
  step      a step starts: id, summary, index, total
  progress  a download: step, done, total (bytes)
  log       text: a line of the text output, or of a command's (apt's) output
  failed    step, summary, error
  done      notes, new_commands
  error     text (a usage error; nothing was done)
  end       status: the exit code, always the last event
"""
import argparse
import json
import sys

from . import __version__
from .engine import EXIT_STOPPED, EXIT_USAGE, Engine
from .env import Env
from .profile import PROFILES_DIR, ProfileError, options


def parser():
    p = argparse.ArgumentParser(prog="linbox-developer",
                                description="Install developer profiles on Linbox OS. See linbox-developer(1).")
    p.add_argument("--version", action="version", version="linbox-developer %s" % __version__)
    p.add_argument("--profiles", default=PROFILES_DIR, help=argparse.SUPPRESS)  # tests only
    p.add_argument("--sudo", action="store_true", help=argparse.SUPPRESS)  # tests only: sudo -n, not pkexec
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    ls = sub.add_parser("list", help="list the profiles")
    ls.add_argument("--json", action="store_true", help="machine-readable output")
    sh = sub.add_parser("show", help="show every step of a profile: what, where from, how it is undone")
    sh.add_argument("profile")
    sh.add_argument("--json", action="store_true", help="machine-readable output")
    i = sub.add_parser("install", help="install a profile (and the profiles it requires)")
    i.add_argument("profile")
    i.add_argument("--with", dest="options", action="append", default=[], metavar="OPTION",
                   help="also install an optional part, e.g. --with vscode")
    i.add_argument("--dry-run", action="store_true", help="only show the plan")
    i.add_argument("--yes", action="store_true", help="do not ask; never accepts a license for you")
    i.add_argument("--accept-license", dest="accept", action="append", default=[], metavar="STEP",
                   help="accept the license of STEP, which the user has read (for Developer Setup)")
    u = sub.add_parser("uninstall", help="undo what installing a profile did")
    u.add_argument("profile")
    u.add_argument("--dry-run", action="store_true", help="only show what would be undone")
    u.add_argument("--yes", action="store_true", help="do not ask")
    u.add_argument("--keep-downloads", action="store_true",
                   help="keep the verified downloads in ~/.cache/linbox-developer")
    for x in (i, u):
        x.add_argument("--events", choices=["json"], help="write JSON events, one per line (for Developer Setup)")
    st = sub.add_parser("status", help="show which profiles are installed")
    st.add_argument("--json", action="store_true", help="machine-readable output")
    return p


def main(argv=None, env=None):
    p = parser()
    args = p.parse_args(argv)
    if not args.command:
        p.print_help()
        return EXIT_USAGE
    if getattr(args, "events", None):
        rc = run(args, env, events=True)
        emit({"event": "end", "status": rc})
        return rc
    return run(args, env)


def emit(ev):
    print(json.dumps(ev, sort_keys=True), flush=True)


def run(args, env=None, events=False):
    out = (lambda s: emit({"event": "log", "text": s})) if events else (lambda s: print(s, flush=True))
    err = (lambda s: emit({"event": "error", "text": s})) if events else (lambda s: print(s, file=sys.stderr))
    env = env or Env()
    try:
        engine = Engine(env, args.profiles, out=out, elevate="sudo" if args.sudo else "pkexec",
                        emit=emit if events else None)
        if args.command == "list":
            rows = engine.status()["profiles"]
            if args.json:
                print(json.dumps([dict(r, description=engine.profiles[r["id"]]["description"],
                                       options=options(engine.profiles[r["id"]])) for r in rows], indent=2))
            else:
                for r in rows:
                    print("%-10s %-15s %s" % (r["id"], r["state"], engine.profiles[r["id"]]["description"]))
            return 0
        if args.command == "show":
            print(json.dumps(engine.describe_json(args.profile), indent=2) if args.json
                  else engine.describe(args.profile))
            return 0
        if args.command == "status":
            st = engine.status()
            if args.json:
                print(json.dumps(st, indent=2))
            else:
                for r in st["profiles"]:
                    extra = " (with %s)" % ", ".join(r["options"]) if r["options"] else ""
                    print("%-10s %s%s" % (r["id"], r["state"], extra))
                if st["failed"]:
                    f = st["failed"]
                    print("Last install of %s failed at %s: %s" % (f["profile"], f["step"], f["error"]))
            return 0
        if env.is_root() and args.command in ("install", "uninstall"):
            err("Run linbox-developer as your own user, not root: tools are installed in your home, "
                "and it asks for the administrator password when a step needs it.")
            return EXIT_STOPPED
        if args.command == "install":
            return engine.install(args.profile, args.options, yes=args.yes, dry_run=args.dry_run,
                                  accept=args.accept)
        return engine.uninstall(args.profile, yes=args.yes, dry_run=args.dry_run,
                                keep_downloads=args.keep_downloads)
    except ProfileError as e:
        err("linbox-developer: %s" % e)
        return EXIT_USAGE
