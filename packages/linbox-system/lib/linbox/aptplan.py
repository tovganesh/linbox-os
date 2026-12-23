"""What apt would do, from a simulated run (changes nothing)."""
import re

INST = re.compile(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+)")
REMV = re.compile(r"^Remv (\S+)(?: \[(\S+)\])?")


def parse_plan(text):
    plan = {"upgrade": [], "install": [], "remove": []}
    for line in text.splitlines():
        m = INST.match(line)
        if m:
            name, old, new = m.groups()
            if old:
                plan["upgrade"].append({"package": name, "from": old, "to": new})
            else:
                plan["install"].append({"package": name, "to": new})
            continue
        m = REMV.match(line)
        if m:
            plan["remove"].append({"package": m.group(1), "from": m.group(2)})
    return plan


def simulate(env, action=("full-upgrade",)):
    """What apt would do: (plan, None) or (None, apt's error output)."""
    rc, out = env.run(["apt-get", "-s", "-q", "-o", "APT::Get::Show-User-Simulation-Note=0",
                       *action], timeout=300)
    if rc != 0:
        return None, out
    return parse_plan(out), None


def plan_size(plan):
    return sum(len(v) for v in plan.values())
