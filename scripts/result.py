#!/usr/bin/env python3
"""Write the result of an unattended run (stdlib only, Python 3.9+).

    python3 result.py write <file>.draft.json

The skill writes the draft; this checks it against references/result.schema.json, puts it in
`<main checkout>/.claude/worktrees/<slug>.result.json` (also from inside a worktree, where the
model's own edits cannot reach), removes the draft and prints it between the markers the run
must end with. Only an unattended run has a result: without HARNESS_UNATTENDED=1 nothing is
written.

Exit 0 written; 2 refused (not unattended, or the draft is wrong: the message says what);
1 it could not be written.
"""
from __future__ import annotations

import json
import os
import re
import sys
from typing import List, Optional

import guard
import runlog
import state

SCHEMA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "result.schema.json")
MARKER = "<!-- harness-result -->"
DRAFT_SUFFIX = ".draft.json"
KEYWORDS = {"$schema", "title", "description", "type", "enum", "const", "properties", "required",
            "additionalProperties", "items", "pattern", "minimum", "minLength", "maxItems", "allOf",
            "if", "then", "else"}
TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "null": type(None)}


def validate(value, schema: dict, where: str = "result") -> List[str]:
    """What is wrong with `value`, for the JSON Schema keywords the result schema uses."""
    unknown = set(schema) - KEYWORDS
    if unknown:
        # an ignored keyword would be a rule that is written down and never enforced
        raise ValueError("unsupported schema keyword: %s" % ", ".join(sorted(unknown)))
    errors: List[str] = []
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(isinstance(value, TYPES[n]) and not (isinstance(value, bool)) for n in names):
            return ["%s must be %s" % (where, " or ".join(names))]
    if "enum" in schema and value not in schema["enum"]:
        errors.append("%s must be one of %s" % (where, json.dumps(schema["enum"])))
    if "const" in schema and value != schema["const"]:
        errors.append("%s must be %s" % (where, json.dumps(schema["const"])))
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append("%s must not be empty" % where)
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append("%s does not match %s" % (where, schema["pattern"]))
    if isinstance(value, (int, float)) and "minimum" in schema and value < schema["minimum"]:
        errors.append("%s must be at least %s" % (where, schema["minimum"]))
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append("%s must have at most %d items" % (where, schema["maxItems"]))
        for i, item in enumerate(value):
            errors += validate(item, schema.get("items", {}), "%s[%d]" % (where, i))
    if isinstance(value, dict):
        props = schema.get("properties", {})
        errors += ["%s.%s is missing" % (where, k) for k in schema.get("required", []) if k not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                errors += validate(item, props[key], "%s.%s" % (where, key))
            elif extra is False:
                errors.append("%s.%s is not a field of the result" % (where, key))
            elif isinstance(extra, dict):
                errors += validate(item, extra, "%s.%s" % (where, key))
    for part in schema.get("allOf", []):
        errors += validate(value, part, where)
    if "if" in schema:
        branch = "else" if validate(value, schema["if"], where) else "then"
        errors += validate(value, schema.get(branch, {}), where)
    return errors


def check(value) -> List[str]:
    with open(SCHEMA, encoding="utf-8") as fh:
        return validate(value, json.load(fh))


def slug_of(data: dict) -> str:
    if data["worktree"]:
        return data["worktree"].rsplit("/", 1)[1]
    return "issue-%d" % data["issue"] if data["issue"] else "no-issue"


def refuse(message: str, code: int = 2) -> int:
    print(message, file=sys.stderr)
    return code


def write(draft: str) -> int:
    if os.environ.get("HARNESS_UNATTENDED") != "1":
        return refuse("only an unattended run writes a result (HARNESS_UNATTENDED is not 1); nothing written")
    if not draft.endswith(DRAFT_SUFFIX):
        return refuse("the draft's name must end in %s, because it is removed once written" % DRAFT_SUFFIX)
    try:
        with open(draft, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return refuse("could not read the draft as JSON: %s" % exc)
    errors = check(data)
    if errors:
        return refuse("nothing written; fix the draft and run this again:\n" + "\n".join(errors))
    cwd = os.getcwd()
    root, _, _ = runlog.locate(cwd, guard.find_config({"cwd": cwd}))
    if not root:
        return refuse("no harness project here (.harness/config.yaml not found)", 1)
    # The clock and the round counter belong to state.py, not to the draft: a run that started its clock
    # reports the minutes and iterations that script counted, and cannot report success past a limit.
    current = state.status(root, slug_of(data), os.path.join(root, ".harness", "config.yaml"))
    if current:
        if data["status"] in runlog.SUCCESS and current["stop"]:
            return refuse("state.py says this run is past its limit (%s: %s of %s minutes, %s of %s rounds), so it "
                          "cannot end as %s: write needs-human with reason %s" % (
                              current["stop"], current["minutes"], current["max_minutes"], current["iterations"],
                              current["max_iterations"], data["status"], current["stop"]))
        data["minutes"] = int(round(current["minutes"]))
        data["iterations"] = current["iterations"]
    folder = os.path.join(root, ".claude", "worktrees")
    target = os.path.join(folder, slug_of(data) + ".result.json")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(target + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(target + ".tmp", target)  # a caller never reads half a file
        os.remove(draft)
    except OSError as exc:
        return refuse("could not write the result: %s" % exc, 1)
    # "<" is escaped so that no text inside the result can pass for a marker.
    print("Written to %s. End your last message with exactly these lines:" % target, file=sys.stderr)
    print("%s\n%s\n%s" % (MARKER, json.dumps(data, indent=2).replace("<", "\\u003c"), MARKER))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "write":
        return refuse("usage: result.py write <file>%s" % DRAFT_SUFFIX)
    return write(args[1])


if __name__ == "__main__":
    sys.exit(main())
