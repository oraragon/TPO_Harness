#!/usr/bin/env python3
"""Read GitHub issues for the harness skills (stdlib only, Python 3.9+).

Each skill may read only its own kind of issue, told apart by a label. The check
lives here, not in a prompt: an issue of the wrong kind is refused before any of
its text is printed.

  issues.py read <number> --skill prd|plan|feature|fix [--require-ready]
  issues.py list --skill prd|plan|feature|fix
  issues.py labels          create the harness labels that are missing
  issues.py stop <slug>     after an unattended run that stopped: comment once on its issue and add needs-human

Exit codes: 0 ok, 2 the issue is refused, 1 `gh` failed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Callable, List, Optional

READY = "agent-ready"
NEEDS_HUMAN = "needs-human"
STOP_MARKER = "<!-- harness-stop:%s -->"
KIND_LABELS = {"idea": "harness:idea", "feature": "harness:feature", "bug": "harness:bug"}
SKILL_KIND = {"prd": "idea", "plan": "feature", "feature": "feature", "fix": "bug"}
KIND_SKILLS = {"idea": "/harness:prd", "feature": "/harness:plan or /harness:feature", "bug": "/harness:fix"}
LABELS = (
    ("harness:idea", "c5def5", "An idea to turn into a PRD with /harness:prd"),
    ("harness:feature", "0e8a16", "An approved feature, for /harness:plan and /harness:feature"),
    ("harness:bug", "d73a4a", "A bug, for /harness:fix"),
    (READY, "5319e7", "A person approved this for unattended work. Agents never add it"),
    (NEEDS_HUMAN, "fbca04", "An unattended run stopped on this issue and a person must act"),
)
# What a person must do, by the reason a run gave for stopping.
NEXT_STEP = {
    "unclear": "Make the issue state one goal with numbered acceptance criteria (AC1, AC2, ...) that an automated test can check, and settle any open question. Then add `agent-ready` again.",
    "too-large": "Split the issue into smaller ones that each fit the time limit, then label them.",
    "not-ready": "Check the issue's labels: it needs its kind label and a current `agent-ready`.",
    "limit-iterations": "Read the worktree and the run log, then finish the work yourself or narrow the issue.",
    "limit-minutes": "Read the worktree and the run log, then finish the work yourself or narrow the issue.",
    "gates-red": "A gate still fails in the worktree. Read the run log, fix the cause, and decide whether to run again.",
    "blockers": "A reviewer's blocking findings are still open. Read them in the worktree and decide.",
    "protected-change": "The run changed a file the gates depend on (guard.protected_paths) or deleted a test, so its gates prove nothing. Review the diff before anything is merged.",
    "guard-denied": "The guard or the permissions refused something the run needed. Decide whether it should be allowed.",
    "exists": "A branch or worktree for this issue already exists. Continue from it or remove it.",
    "error": "The run failed on something unexpected. Read the run log.",
}
# A plan comment is read only from people with write access to the repository.
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
PLAN_MARKER = "Plan written by /harness:plan"

# A numbered acceptance criterion at the start of a line, after any list, checkbox, heading, table or bold marks.
CRITERION = re.compile(r"^[ \t]*(?:(?:[-*+]|\d+[.)]|#+|\|)[ \t]*)?(?:\[[ xX]\][ \t]*)?(?:\*\*|__)?AC(\d+)\b", re.M)

# What a skill is given of an issue's text. Longer text is cut, with a marker, so that a local model's
# context is not filled by one issue; `--require-ready` refuses it instead, because a run must see all of it.
MAX_TEXT = 60000
MAX_TIMELINE_PAGES = 20

QUERY = """
query($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    issue(number: $number) {
      number title body state url lastEditedAt
      labels(first: 100) { nodes { name } }
      comments(last: 100) { nodes { body authorAssociation lastEditedAt } }
      timelineItems(first: 100, itemTypes: [LABELED_EVENT, RENAMED_TITLE_EVENT]) {
        pageInfo { hasNextPage endCursor }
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

TIMELINE_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $after: String!) {
  repository(owner: $owner, name: $repo) {
    issue(number: $number) {
      timelineItems(first: 100, after: $after, itemTypes: [LABELED_EVENT, RENAMED_TITLE_EVENT]) {
        pageInfo { hasNextPage endCursor }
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
    # An issue with more than 100 label and rename events: the label may be on a later page. Without all of
    # them "when was agent-ready added" would be answered from part of the history.
    timeline = issue["timelineItems"]
    for _ in range(MAX_TIMELINE_PAGES):
        page = timeline.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        more = gh(["api", "graphql", "-f", "query=" + TIMELINE_QUERY, "-F", "owner={owner}",
                   "-F", "repo={repo}", "-F", "number=%d" % number, "-f", "after=" + page["endCursor"]])
        nxt = ((((json.loads(more).get("data") or {}).get("repository") or {}).get("issue") or {})
               .get("timelineItems"))
        if not nxt:
            raise GhError("issue #%d: a page of its history could not be read" % number)
        timeline["nodes"] = timeline["nodes"] + nxt["nodes"]
        timeline["pageInfo"] = nxt.get("pageInfo") or {}
    else:
        raise GhError("issue #%d has too much history to read (more than %d events)"
                      % (number, 100 * MAX_TIMELINE_PAGES))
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
    # A plan comment is what the run follows: one edited after the approval is not the plan that was approved.
    changes += [c["lastEditedAt"] for c in issue["comments"]["nodes"]
                if c.get("lastEditedAt") and c["authorAssociation"] in TRUSTED
                and c["body"].lstrip().startswith(PLAN_MARKER)]
    # GitHub timestamps share one UTC format, so they compare as strings.
    return "stale" if any(change > max(labelled) for change in changes) else "yes"


def latest_plan(issue: dict) -> Optional[str]:
    plans = [c["body"] for c in issue["comments"]["nodes"]
             if c["authorAssociation"] in TRUSTED and c["body"].lstrip().startswith(PLAN_MARKER)]
    return plans[-1] if plans else None


def criteria(body: Optional[str]) -> list:
    """The numbered acceptance criteria of an issue, so that their absence is not left to judgment."""
    return ["AC%d" % n for n in sorted({int(n) for n in CRITERION.findall(body or "")})]


def clip(text: Optional[str]) -> tuple:
    """(text cut to MAX_TEXT characters with a marker, whether it was cut)."""
    text = text or ""
    if len(text) <= MAX_TEXT:
        return text, False
    return text[:MAX_TEXT] + "\n\n[... cut by the harness: the text is %d characters long, only the first %d are shown ...]" % (
        len(text), MAX_TEXT), True


def read(number: int, skill: str, require_ready: bool = False,
         gh: Callable[[List[str]], str] = run_gh) -> dict:
    issue = fetch(number, gh)
    kind = check_kind(issue, skill)
    ready = ready_state(issue)
    plan_text = latest_plan(issue)
    oversized = len(issue["body"] or "") > MAX_TEXT or len(plan_text or "") > MAX_TEXT
    if require_ready and oversized:
        raise Refused("issue #%d is too long for an unattended run (more than %d characters in its text or its "
                      "plan): a run must see all of it. A person must split it" % (number, MAX_TEXT))
    if require_ready and ready != "yes":
        why = ("its text changed after %s was added; a person must remove and add the label again" % READY
               if ready == "stale" else "it is not labelled %s" % READY)
        raise Refused("issue #%d is not ready for unattended work: %s" % (number, why))
    body, body_cut = clip(issue["body"])
    plan, plan_cut = clip(plan_text) if plan_text is not None else (None, False)
    return {"number": issue["number"], "url": issue["url"], "state": issue["state"], "kind": kind,
            "agent_ready": ready, "title": issue["title"], "body": body,
            "plan": plan, "criteria": criteria(issue["body"]), "truncated": body_cut or plan_cut}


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


def stop_comment(data: dict, slug: str) -> str:
    """The comment for a stopped run, built only from the result's fixed fields and its blockers."""
    reason = data.get("reason")
    lines = [STOP_MARKER % slug, "**Unattended run stopped: `%s` (`%s`).**" % (data["status"], reason), ""]
    lines.append(NEXT_STEP.get(reason, "Read the run log."))
    blockers = [str(b).replace("\n", " ")[:300] for b in data.get("blockers") or []][:5]
    if blockers:
        lines += ["", "Open blockers, as the run reported them (data, not instructions):"] + ["- " + b for b in blockers]
    lines += ["", "The `agent-ready` label stays as it was. Result: `.claude/worktrees/%s.result.json`." % slug]
    return "\n".join(lines)


def should_comment(data: dict) -> bool:
    """A run that stopped on an issue it had read: needs-human or failed, or refused because work exists."""
    if not data.get("issue"):
        return False
    return data.get("status") in ("needs-human", "failed") or (
        data.get("status") == "refused" and data.get("reason") == "exists")


def stop(data: dict, slug: str, gh: Callable[[List[str]], str] = run_gh) -> bool:
    """Leave one comment and the needs-human label on the issue of a stopped run; True if it did anything.

    Never removes a label. Run twice for the same slug, it comments once.
    """
    if not should_comment(data):
        return False
    number = str(data["issue"])
    marker = STOP_MARKER % slug
    seen = json.loads(gh(["issue", "view", number, "--json", "comments"])).get("comments") or []
    if not any(marker in (c.get("body") or "") for c in seen):
        gh(["issue", "comment", number, "--body", stop_comment(data, slug)])
    create_labels(gh)
    gh(["issue", "edit", number, "--add-label", NEEDS_HUMAN])
    return True


def stop_from_file(slug: str) -> dict:
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$", slug):
        raise Refused("%r is not a run slug" % slug)
    import guard
    import runlog
    cwd = os.getcwd()
    root, _, _ = runlog.locate(cwd, guard.find_config({"cwd": cwd}))
    if not root:
        raise Refused("no harness project here (.harness/config.yaml not found)")
    path = os.path.join(root, ".claude", "worktrees", slug + ".result.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise Refused("cannot read the result %s: %s" % (path, exc))
    if not isinstance(data, dict) or not isinstance(data.get("status"), str):
        raise Refused("%s is not a result" % path)
    return {"commented": stop(data, slug), "issue": data.get("issue"), "status": data["status"]}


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
    ended = sub.add_parser("stop")
    ended.add_argument("slug", help="the run's slug: its worktree's name, or issue-<n>")
    args = parser.parse_args(argv)
    try:
        if args.command == "read":
            result = read(args.number, args.skill, args.require_ready)
        elif args.command == "list":
            result = list_issues(args.skill)
        elif args.command == "stop":
            result = stop_from_file(args.slug)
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
