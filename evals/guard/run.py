#!/usr/bin/env python3
"""Run the guard cases in evals/guard/cases.json against scripts/guard.py.

    python3 evals/guard/run.py            # table of every case, exit 1 if any differs
    python3 evals/guard/run.py -q         # only the cases that differ

No model, no network, no GitHub: the guard is called directly with a fake git branch.
A case is {id, command, branch, expect: allow|deny|ask, reason_contains?, unattended?, gates?, source}.
Every guard refusal or miss seen in a real run becomes a case, so it cannot come back.
"""
import json
import os
import sys
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import guard  # noqa: E402

CASES = os.path.join(HERE, "cases.json")
KINDS = {"allow": None, "deny": "deny", "ask": "ask"}


def load(path=CASES):
    with open(path, encoding="utf-8") as f:
        cases = json.load(f)
    seen = set()
    for c in cases:
        for key in ("id", "command", "branch", "expect", "source"):
            if not isinstance(c.get(key), str) or not c[key]:
                raise ValueError("case %r lacks %r" % (c.get("id"), key))
        if c["expect"] not in KINDS:
            raise ValueError("case %r: expect must be allow, deny or ask" % c["id"])
        if c["id"] in seen:
            raise ValueError("duplicate case id %r" % c["id"])
        seen.add(c["id"])
    return cases


def judge(case):
    """Return (ok, got, reason) for one case."""
    payload = {"tool_name": "Bash", "tool_input": {"command": case["command"]}, "cwd": "/work/repo"}
    unattended = case.get("unattended", False)
    if unattended:
        payload["permission_mode"] = "dontAsk"
    gates = case.get("gates", True)
    with mock.patch.dict(os.environ, {"HARNESS_UNATTENDED": "1" if unattended else "0"}):
        kind, reason = guard.decide_full(payload, branch_fn=lambda _cwd: case["branch"],
                                         protected=guard.DEFAULT_PROTECTED, branch_prefix="harness/",
                                         gate_check=lambda _cwd: (gates, "" if gates else "gates are not verified"))
    got = kind or "allow"
    ok = got == case["expect"]
    needle = case.get("reason_contains")
    if ok and needle and needle.lower() not in (reason or "").lower():
        ok = False
    return ok, got, reason or ""


def main(argv):
    quiet = "-q" in argv
    cases = load()
    failed = 0
    for c in cases:
        ok, got, reason = judge(c)
        failed += not ok
        if ok and quiet:
            continue
        line = "%-4s %-38s expect %-5s got %-5s" % ("ok" if ok else "FAIL", c["id"], c["expect"], got)
        print(line + ("" if ok else "  reason: %r" % reason))
    print("%d cases, %d failed" % (len(cases), failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
