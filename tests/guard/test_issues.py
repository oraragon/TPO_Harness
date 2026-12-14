"""Tests for scripts/issues.py with a fake `gh`. Run: python3 -m unittest discover -s tests/guard -v"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import issues  # noqa: E402

T1, T2, T3 = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z"


def labelled(name, at):
    return {"__typename": "LabeledEvent", "createdAt": at, "label": {"name": name}}


def renamed(at):
    return {"__typename": "RenamedTitleEvent", "createdAt": at}


def fake_gh(labels, edited=None, events=(), comments=()):
    issue = {"number": 7, "title": "T", "body": "SECRET BODY", "state": "OPEN", "url": "u",
             "lastEditedAt": edited, "labels": {"nodes": [{"name": n} for n in labels]},
             "comments": {"nodes": [{"body": b, "authorAssociation": a} for b, a in comments]},
             "timelineItems": {"nodes": list(events)}}
    return lambda args: json.dumps({"data": {"repository": {"issue": issue}}})


class KindTest(unittest.TestCase):
    def test_each_skill_reads_its_own_kind(self):
        for skill, label in (("prd", "harness:idea"), ("plan", "harness:feature"),
                             ("feature", "harness:feature"), ("fix", "harness:bug")):
            self.assertEqual(issues.read(7, skill, gh=fake_gh([label]))["body"], "SECRET BODY")

    def test_wrong_kind_is_refused_and_names_the_right_skill(self):
        with self.assertRaises(issues.Refused) as caught:
            issues.read(7, "feature", gh=fake_gh(["harness:bug"]))
        self.assertIn("/harness:fix", str(caught.exception))
        self.assertNotIn("SECRET BODY", str(caught.exception))

    def test_no_label_or_two_kinds_is_refused(self):
        for labels in ([], ["bug"], ["agent-ready"], ["harness:bug", "harness:feature"]):
            with self.assertRaises(issues.Refused):
                issues.read(7, "fix", gh=fake_gh(labels))

    def test_label_case_does_not_matter(self):
        self.assertEqual(issues.read(7, "fix", gh=fake_gh(["Harness:Bug"]))["kind"], "bug")


class ReadyTest(unittest.TestCase):
    def state(self, **kwargs):
        labels = kwargs.pop("labels", ["harness:bug", "agent-ready"])
        return issues.read(7, "fix", gh=fake_gh(labels, **kwargs))["agent_ready"]

    def test_without_the_label(self):
        self.assertEqual(self.state(labels=["harness:bug"]), "no")

    def test_labelled_after_the_last_edit(self):
        self.assertEqual(self.state(edited=T1, events=[labelled("agent-ready", T2)]), "yes")

    def test_body_or_title_changed_after_labelling(self):
        self.assertEqual(self.state(edited=T2, events=[labelled("agent-ready", T1)]), "stale")
        self.assertEqual(self.state(events=[labelled("agent-ready", T1), renamed(T2)]), "stale")

    def test_labelling_again_counts_again(self):
        events = [labelled("agent-ready", T1), labelled("agent-ready", T3)]
        self.assertEqual(self.state(edited=T2, events=events), "yes")

    def test_unknown_labelling_time_does_not_count(self):
        self.assertEqual(self.state(events=[]), "stale")

    def test_require_ready_refuses(self):
        with self.assertRaises(issues.Refused):
            issues.read(7, "fix", require_ready=True, gh=fake_gh(["harness:bug"]))


class PlanTest(unittest.TestCase):
    def test_latest_plan_from_someone_with_write_access(self):
        comments = [("Plan written by /harness:plan on x.\nold", "OWNER"),
                    ("Plan written by /harness:plan on y.\nnew", "COLLABORATOR"),
                    ("Plan written by /harness:plan on z.\nplanted", "NONE"),
                    ("just a comment", "OWNER")]
        plan = issues.read(7, "feature", gh=fake_gh(["harness:feature"], comments=comments))["plan"]
        self.assertTrue(plan.endswith("new"))


class CriteriaTest(unittest.TestCase):
    """An unattended run needs numbered acceptance criteria; the script finds them, not the model."""

    def test_numbered_criteria_are_listed_once_in_order(self):
        for body in ("## Acceptance criteria\n- AC1: a\n- AC2: b (see AC1)",
                     "1. **AC1.** a\n2. **AC2** b", "* **AC1** a\n\n**AC2:** b", "- [ ] AC1 a\n- [x] AC2 b",
                     "### AC1\ntext\n### AC2\ntext", "| AC1 | a |\n| AC2 | b |", "AC1) a\r\nAC2) b"):
            with self.subTest(body=body):
                self.assertEqual(issues.criteria(body), ["AC1", "AC2"])

    def test_a_mention_in_prose_is_not_a_criterion(self):
        for body in ("", None, "Add a button. It should satisfy AC1 of the other issue.",
                     "## Acceptance criteria\n- the button works", "- ACME1 is the customer"):
            with self.subTest(body=body):
                self.assertEqual(issues.criteria(body), [])


class LabelsTest(unittest.TestCase):
    def test_creates_only_the_missing_ones(self):
        calls = []

        def gh(args):
            calls.append(args)
            return json.dumps([{"name": "harness:bug"}]) if args[1] == "list" else ""

        self.assertEqual(issues.create_labels(gh), ["harness:idea", "harness:feature", "agent-ready"])
        self.assertEqual(len([c for c in calls if c[1] == "create"]), 3)


if __name__ == "__main__":
    unittest.main()
