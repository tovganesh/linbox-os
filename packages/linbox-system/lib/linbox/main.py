"""Command-line entry point for `linbox`.

Exit codes: 0 success; 1 `doctor` found a failure, or an update or migration failed;
2 usage error; 3 the command is planned but not implemented yet; 4 stopped before
changing anything (needs root, a pre-flight check failed, or the user said no).
"""
import argparse
import json
import sys

from . import __version__, doctor, hardware, hwtest, migrate, quirks, recovery, support, update, version
from .env import Env

# Commands from the architecture (docs/architecture.md section 5) that do not exist yet.
# They fail loudly instead of pretending to work.
PLANNED = {}
EXIT_FAILED, EXIT_USAGE, EXIT_NOT_IMPLEMENTED, EXIT_STOPPED = 1, 2, 3, 4
EXIT_DOCTOR_FAIL = EXIT_FAILED


def parser():
    p = argparse.ArgumentParser(prog="linbox", description="Linbox OS system tool. See linbox(1).")
    p.add_argument("--version", action="version", version="linbox %s" % __version__)
    p.add_argument("--root", default="/", help=argparse.SUPPRESS)  # tests only
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    v = sub.add_parser("version", help="show the Linbox OS version, channel and build")
    v.add_argument("--json", action="store_true", help="machine-readable output")
    d = sub.add_parser("doctor", help="check system health (read-only)")
    d.add_argument("--json", action="store_true", help="machine-readable output")
    d.add_argument("--offline", action="store_true", help="skip the network check")
    u = sub.add_parser("update", help="update the system safely (apt, with checks before and after)")
    u.add_argument("--check", action="store_true", help="only run the pre-flight checks and show what is pending")
    u.add_argument("--yes", action="store_true", help="do not ask; never approves removing packages")
    u.add_argument("--json", action="store_true", help="machine-readable output (with --check)")
    m = sub.add_parser("migrate", help="run pending configuration migrations")
    m.add_argument("--system", action="store_true", help="system migrations (as root) instead of your own")
    m.add_argument("--list", action="store_true", help="only show the migrations and their state")
    m.add_argument("--json", action="store_true", help="machine-readable output (with --list)")
    r = sub.add_parser("recovery", help="find problems (read-only) and repair them (recovery fix)")
    r.add_argument("--json", action="store_true", help="machine-readable output")
    r.add_argument("--offline", action="store_true", help="skip the network check")
    f = r.add_subparsers(dest="action", metavar="fix").add_parser("fix", help="repair one thing (as root; asks first)")
    f.add_argument("what", choices=recovery.FIXES)
    f.add_argument("--yes", action="store_true", help="do not ask; never approves removing packages")
    s = sub.add_parser("support", help="save a report to attach to a bug (personal details removed; sends nothing)")
    s.add_argument("--output", metavar="FILE", help="save it here instead (never replaces a file)")
    h = sub.add_parser("hardware", help="this computer's devices and its tested status (read-only)")
    h.add_argument("action", nargs="?", choices=["test", "quirks"],
                   help="test: a guided test that writes a model file for the hardware database; "
                        "quirks: this model's fixes from the database")
    h.add_argument("what", nargs="?", choices=["apply", "on", "off"],
                   help="with quirks: apply them (as root; asks before installing packages), "
                        "or turn them on or off")
    h.add_argument("--yes", action="store_true", help="with quirks apply: do not ask")
    h.add_argument("--files-only", action="store_true",
                   help="with quirks apply: only the kernel parameter and modprobe files, no packages")
    h.add_argument("--target", metavar="DIR", help=argparse.SUPPRESS)  # the installer's target system
    h.add_argument("--json", action="store_true", help="machine-readable output")
    h.add_argument("--report", action="store_true",
                   help="save a report for a bug or the hardware database (personal details removed)")
    h.add_argument("--output", metavar="FILE", help="with --report: save it here (never replaces a file)")
    for name, milestone in PLANNED.items():
        sub.add_parser(name, help="not implemented yet (planned for milestone %s)" % milestone)
    return p


def cmd_update(env, args, p):
    if args.json and not args.check:
        p.error("update --json needs --check")
    if args.check:
        results, plan, err, status = update.check(env)
        if args.json:
            print(json.dumps(update.report(results, plan, err), indent=2))
        else:
            print(update.render_check(results, plan, err))
        return status
    return update.run(env, yes=args.yes, out=lambda s: print(s, flush=True))


def cmd_migrate(env, args, p):
    scope = "system" if args.system else "user"
    if args.json and not args.list:
        p.error("migrate --json needs --list")
    if args.list:
        st = migrate.status(env, scope)
        if args.json:
            print(json.dumps(st, indent=2))
        else:
            print("%s migrations%s:" % (scope.capitalize(), " (first run: existing ones will be recorded, "
                                        "not run)" if st["first_run"] else ""))
            for row in st["migrations"]:
                print("    %-8s %s" % (row["state"], row["id"]))
            if not st["migrations"]:
                print("    none")
            for prob in st["problems"]:
                print("    ignored  %s" % prob)
        return 0
    if scope == "system" and not env.is_root():
        print("linbox migrate --system must run as root", file=sys.stderr)
        return EXIT_STOPPED
    ran, failed, skipped = migrate.run(env, scope, out=lambda s: print(s, flush=True))
    return EXIT_FAILED if failed else 0


def cmd_recovery(env, args, p):
    if args.action == "fix":
        if args.json or args.offline:
            p.error("recovery fix takes no --json or --offline")
        return recovery.fix(env, args.what, yes=args.yes, out=lambda s: print(s, flush=True))
    results = doctor.run_all(env, offline=args.offline)
    print(json.dumps(recovery.report(results), indent=2) if args.json else recovery.render(results))
    return EXIT_FAILED if any(r.status == "fail" for r in results) else 0


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if args.command is None:
        p.print_help(sys.stderr)
        return EXIT_USAGE
    if args.command in PLANNED:
        print("linbox %s: not implemented yet (planned for milestone %s)"
              % (args.command, PLANNED[args.command]), file=sys.stderr)
        return EXIT_NOT_IMPLEMENTED
    env = Env(args.root)
    if args.command == "version":
        info = version.collect(env)
        print(json.dumps(info, indent=2, sort_keys=True) if args.json else version.render(info))
        return 0
    if args.command == "update":
        return cmd_update(env, args, p)
    if args.command == "migrate":
        return cmd_migrate(env, args, p)
    if args.command == "recovery":
        return cmd_recovery(env, args, p)
    if args.command == "hardware":
        quirk_flags = args.yes or args.files_only or args.target
        if args.what and args.action != "quirks":
            p.error("apply, on and off go with: linbox hardware quirks")
        if quirk_flags and args.what != "apply":
            p.error("--yes, --files-only and --target go with: linbox hardware quirks apply")
        if args.action and (args.json or args.report or args.output):
            p.error("hardware %s takes no --json, --report or --output" % args.action)
        if args.action == "test":
            return hwtest.run(env)
        if args.action == "quirks":
            out = lambda s: print(s, flush=True)  # noqa: E731
            if args.what == "apply":
                return quirks.apply(env, files_only=args.files_only, yes=args.yes,
                                    target=Env(args.target) if args.target else None, out=out)
            if args.what:
                return quirks.turn(env, args.what == "on", out=out)
            print(quirks.render(quirks.status(env)))
            return 0
        if args.output and not args.report:
            p.error("hardware --output needs --report")
        if args.json and args.report:
            p.error("hardware takes --json or --report, not both")
        return hardware.run(env, json_out=args.json, save=args.report, output=args.output)
    if args.command == "support":
        return support.run(env, output=args.output)
    results = doctor.run_all(env, offline=args.offline)
    if args.json:
        print(json.dumps({"linbox_doctor": 1, "summary": doctor.summary(results),
                          "checks": [r.as_dict() for r in results]}, indent=2))
    else:
        print(doctor.render(results))
    return EXIT_FAILED if any(r.status == "fail" for r in results) else 0
