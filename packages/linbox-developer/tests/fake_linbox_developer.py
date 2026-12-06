"""A stand-in for linbox-developer in the Developer Setup tests.

$FAKE_DIR/scenario.json says what each command prints:
  "list", "status": the JSON for list/status --json; "show": {profile: JSON}
  "install", "install-dry", "uninstall", "uninstall-dry": a list of runs, used in turn
  (the last one repeats). A run is {"events": [...], "status": N}, plus optionally
  "status_after" (replaces "status" for later calls), "crash" (exit with this code and
  no "end" event) and "delay" (seconds between events).
Every call's arguments are appended to $FAKE_DIR/calls.jsonl.
"""
import json
import os
import sys
import time

d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "calls.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
path = os.path.join(d, "scenario.json")
with open(path, encoding="utf-8") as f:
    sc = json.load(f)
cmd = args[0]
if cmd in ("list", "status"):
    print(json.dumps(sc[cmd]))
    sys.exit(0)
if cmd == "show":
    print(json.dumps(sc["show"][args[1]]))
    sys.exit(0)
key = cmd + ("-dry" if "--dry-run" in args else "")
count = sc.setdefault("count", {}).get(key, 0)
sc["count"][key] = count + 1
run = sc[key][min(count, len(sc[key]) - 1)]
if "status_after" in run:
    sc["status"] = run["status_after"]
with open(path, "w", encoding="utf-8") as f:
    json.dump(sc, f)
for ev in run.get("events", []):
    print(json.dumps(ev), flush=True)
    time.sleep(run.get("delay", 0))
if "crash" in run:
    sys.exit(run["crash"])
print(json.dumps({"event": "end", "status": run["status"]}), flush=True)
sys.exit(run["status"])
