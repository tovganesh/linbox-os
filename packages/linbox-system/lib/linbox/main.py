"""Command-line entry point for `linbox`.

Exit codes: 0 success; 1 `doctor` found a failure; 2 usage error;
3 the command is planned but not implemented yet.
"""
import argparse
import json
import sys

from . import __version__, doctor, version
from .env import Env

# Commands from the architecture (docs/architecture.md section 5) that do not exist yet.
# They fail loudly instead of pretending to work.
PLANNED = {
    "update": "M3",
    "recovery": "M3",
    "support": "M3",
    "hardware": "M4",
}
EXIT_DOCTOR_FAIL, EXIT_USAGE, EXIT_NOT_IMPLEMENTED = 1, 2, 3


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
    for name, milestone in PLANNED.items():
        sub.add_parser(name, help="not implemented yet (planned for milestone %s)" % milestone)
    return p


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
    results = doctor.run_all(env, offline=args.offline)
    if args.json:
        print(json.dumps({"linbox_doctor": 1, "summary": doctor.summary(results),
                          "checks": [r.as_dict() for r in results]}, indent=2))
    else:
        print(doctor.render(results))
    return EXIT_DOCTOR_FAIL if any(r.status == "fail" for r in results) else 0
