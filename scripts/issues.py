#!/usr/bin/env python3
"""Read GitHub issues for the harness skills (stdlib only, Python 3.9+).

Each skill may read only its own kind of issue, told apart by a label. The check
lives here, not in a prompt: an issue of the wrong kind is refused before any of
its text is printed.

  issues.py read <number> --skill prd|plan|feature|fix [--require-ready]
  issues.py list --skill prd|plan|feature|fix
  issues.py labels          create the harness labels that are missing

Exit codes: 0 ok, 2 the issue is refused, 1 `gh` failed.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Callable, List, Optional

READY = "agent-ready"
KIND_LABELS = {"idea": "harness:idea", "feature": "harness:feature", "bug": "harness:bug"}
SKILL_KIND = {"prd": "idea", "plan": "feature", "feature": "feature", "fix": "bug"}
KIND_SKILLS = {"idea": "/harness:prd", "feature": "/harness:plan or /harness:feature", "bug": "/harness:fix"}
LABELS = (
    ("harness:idea", "c5def5", "An idea to turn into a PRD with /harness:prd"),
    ("harness:feature", "0e8a16", "An approved feature, for /harness:plan and /harness:feature"),
    ("harness:bug", "d73a4a", "A bug, for /harness:fix"),
    (READY, "5319e7", "A person approved this for unattended work. Agents never add it"),
)
# A plan comment is read only from people with write access to the repository.
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
PLAN_MARKER = "Plan written by /harness:plan"

# A numbered acceptance criterion at the start of a line, after any list, checkbox, heading, table or bold marks.
CRITERION = re.compile(r"^[ \t]*(?:(?:[-*+]|\d+[.)]|#+|\|)[ \t]*)?(?:\[[ xX]\][ \t]*)?(?:\*\*|__)?AC(\d+)\b", re.M)

QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    issue(number: $number) {
      number title body state url lastEditedAt
      labels(first: 100) { nodes { name } }
      comments(last: 100) { nodes { body authorAssociation } }
      timelineItems(last: 100, itemTypes: [LABELED_EVENT, RENAMED_TITLE_EVENT]) {
        nodes {
          __typename
          ... on LabeledEvent { createdAt label { name } }
          ... on RenamedTitleEvent { createdAt }
        }
      }
    }
  }
}
"""


class Refused(Exception):
    """The issue exists but this skill must not use it."""


class GhError(Exception):
    """`gh` itself failed."""


def run_gh(args: List[str]) -> str:
    try:
        done = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhError("could not run gh: %s" % exc)
    if done.returncode != 0:
        raise GhError(done.stderr.strip() or "gh exited with %d" % done.returncode)
    return done.stdout


def fetch(number: int, gh: Callable[[List[str]], str] = run_gh) -> dict:
    out = gh(["api", "graphql", "-f", "query=" + QUERY, "-F", "owner={owner}",
              "-F", "repo={repo}", "-F", "number=%d" % number])
    issue = ((json.loads(out).get("data") or {}).get("repository") or {}).get("issue")
    if not issue:
        raise GhError("issue #%d was not found" % number)
    return issue


def label_names(issue: dict) -> set:
    return {node["name"].lower() for node in issue["labels"]["nodes"]}


def check_kind(issue: dict, skill: str) -> str:
    wanted = SKILL_KIND[skill]
    names = label_names(issue)
    kinds = [kind for kind, label in KIND_LABELS.items() if label in names]
    number = issue["number"]
    if len(kinds) > 1:
        raise Refused("issue #%d has more than one kind label (%s); a person must leave only one"
                      % (number, ", ".join(KIND_LABELS[k] for k in kinds)))
    if not kinds:
        raise Refused("issue #%d has no harness label; /harness:%s reads only issues labelled %s. "
                      "A person can add the label" % (number, skill, KIND_LABELS[wanted]))
    if kinds[0] != wanted:
        raise Refused("issue #%d is labelled %s: use %s, not /harness:%s"
                      % (number, KIND_LABELS[kinds[0]], KIND_SKILLS[kinds[0]], skill))
    return wanted


def ready_state(issue: dict) -> str:
    """'no' without the label, 'stale' if the text changed after it was added, else 'yes'."""
    if READY not in label_names(issue):
        return "no"
    labelled, renamed = [], []
    for event in issue["timelineItems"]["nodes"]:
        if event["__typename"] == "RenamedTitleEvent":
            renamed.append(event["createdAt"])
        elif event["label"]["name"].lower() == READY:
            labelled.append(event["createdAt"])
    if not labelled:
        return "stale"  # when it was added cannot be shown, so it does not count
    changes = renamed + ([issue["lastEditedAt"]] if issue.get("lastEditedAt") else [])
    # GitHub timestamps share one UTC format, so they compare as strings.
    return "stale" if any(change > max(labelled) for change in changes) else "yes"


def latest_plan(issue: dict) -> Optional[str]:
    plans = [c["body"] for c in issue["comments"]["nodes"]
             if c["authorAssociation"] in TRUSTED and c["body"].lstrip().startswith(PLAN_MARKER)]
    return plans[-1] if plans else None


def criteria(body: Optional[str]) -> list:
    """The numbered acceptance criteria of an issue, so that their absence is not left to judgment."""
    return ["AC%d" % n for n in sorted({int(n) for n in CRITERION.findall(body or "")})]


def read(number: int, skill: str, require_ready: bool = False,
         gh: Callable[[List[str]], str] = run_gh) -> dict:
    issue = fetch(number, gh)
    kind = check_kind(issue, skill)
    ready = ready_state(issue)
    if require_ready and ready != "yes":
        why = ("its text changed after %s was added; a person must remove and add the label again" % READY
               if ready == "stale" else "it is not labelled %s" % READY)
        raise Refused("issue #%d is not ready for unattended work: %s" % (number, why))
    return {"number": issue["number"], "url": issue["url"], "state": issue["state"], "kind": kind,
            "agent_ready": ready, "title": issue["title"], "body": issue["body"],
            "plan": latest_plan(issue), "criteria": criteria(issue["body"])}


def list_issues(skill: str, gh: Callable[[List[str]], str] = run_gh) -> list:
    return json.loads(gh(["issue", "list", "--state", "open", "--limit", "50",
                          "--label", KIND_LABELS[SKILL_KIND[skill]],
                          "--json", "number,title,labels,createdAt,assignees"]))


def create_labels(gh: Callable[[List[str]], str] = run_gh) -> list:
    existing = {l["name"].lower() for l in json.loads(gh(["label", "list", "--limit", "200", "--json", "name"]))}
    created = []
    for name, color, description in LABELS:
        if name not in existing:
            gh(["label", "create", name, "--color", color, "--description", description])
            created.append(name)
    return created


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="issues.py")
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("read")
    one.add_argument("number", type=lambda s: int(s.lstrip("#")))
    one.add_argument("--skill", required=True, choices=sorted(SKILL_KIND))
    one.add_argument("--require-ready", action="store_true")
    many = sub.add_parser("list")
    many.add_argument("--skill", required=True, choices=sorted(SKILL_KIND))
    sub.add_parser("labels")
    args = parser.parse_args(argv)
    try:
        if args.command == "read":
            result = read(args.number, args.skill, args.require_ready)
        elif args.command == "list":
            result = list_issues(args.skill)
        else:
            result = {"created": create_labels()}
    except Refused as exc:
        print("Refused: %s." % exc, file=sys.stderr)
        return 2
    except GhError as exc:
        print("gh failed: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
