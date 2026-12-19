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
             "comments": {"nodes": [{"body": c[0], "authorAssociation": c[1],
                                     **({"lastEditedAt": c[2]} if len(c) > 2 else {})} for c in comments]},
             "timelineItems": {"nodes": list(events)}}
    return lambda args: json.dumps({"data": {"repository": {"issue": issue}}})


class ContractTest(unittest.TestCase):
    """What an unattended run is given: bounded text, a plan that was not edited, the whole label history."""

    def test_a_long_issue_is_cut_with_a_marker_and_its_criteria_are_still_read_in_full(self):
        def gh(args):
            issue = json.loads(fake_gh(["harness:feature"])([]))["data"]["repository"]["issue"]
            issue["body"] = "x" * 70000 + "\nAC9 the last one\n"
            return json.dumps({"data": {"repository": {"issue": issue}}})
        got = issues.read(7, "feature", gh=gh)
        self.assertTrue(got["truncated"])
        self.assertLess(len(got["body"]), issues.MAX_TEXT + 300)
        self.assertIn("cut by the harness", got["body"])
        self.assertEqual(got["criteria"], ["AC9"])

    def test_an_unattended_read_refuses_a_text_it_cannot_show_whole(self):
        def gh(args):
            issue = json.loads(fake_gh(["harness:feature", "agent-ready"],
                                       events=[labelled("agent-ready", T1)])([]))["data"]["repository"]["issue"]
            issue["body"] = "x" * 70000
            return json.dumps({"data": {"repository": {"issue": issue}}})
        with self.assertRaises(issues.Refused) as caught:
            issues.read(7, "feature", require_ready=True, gh=gh)
        self.assertIn("too long", str(caught.exception))
        self.assertNotIn("xxxx", str(caught.exception))

    def test_a_short_issue_is_not_marked(self):
        self.assertFalse(issues.read(7, "fix", gh=fake_gh(["harness:bug"]))["truncated"])

    def test_a_plan_comment_edited_after_the_approval_makes_it_stale(self):
        plan = "Plan written by /harness:plan on today\nstep 1"
        events = [labelled("agent-ready", T2)]
        ready = lambda comments: issues.read(7, "feature", gh=fake_gh(
            ["harness:feature", "agent-ready"], events=events, comments=comments))["agent_ready"]
        self.assertEqual(ready([(plan, "OWNER", T1)]), "yes")        # edited before the label
        self.assertEqual(ready([(plan, "OWNER")]), "yes")            # never edited
        self.assertEqual(ready([(plan, "OWNER", T3)]), "stale")      # edited after the label
        self.assertEqual(ready([("just a remark", "OWNER", T3)]), "yes")
        self.assertEqual(ready([(plan, "NONE", T3)]), "yes")         # not a trusted author: never read

    def test_the_history_is_read_to_the_last_page(self):
        calls = []

        def gh(args):
            calls.append(args)
            issue = json.loads(fake_gh(["harness:feature", "agent-ready"], events=[renamed(T1)])([]))["data"]["repository"]["issue"]
            if any(a.startswith("after=") for a in args):
                return json.dumps({"data": {"repository": {"issue": {"timelineItems": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [labelled("agent-ready", T2)]}}}}})
            issue["timelineItems"]["pageInfo"] = {"hasNextPage": True, "endCursor": "C1"}
            return json.dumps({"data": {"repository": {"issue": issue}}})
        self.assertEqual(issues.read(7, "feature", gh=gh)["agent_ready"], "yes")
        self.assertEqual(len(calls), 2)
        self.assertIn("after=C1", calls[1])

    def test_a_history_that_never_ends_is_an_error_not_a_guess(self):
        def gh(args):
            issue = json.loads(fake_gh(["harness:feature", "agent-ready"], events=[renamed(T1)])([]))["data"]["repository"]["issue"]
            issue["timelineItems"]["pageInfo"] = {"hasNextPage": True, "endCursor": "C"}
            if any(a.startswith("after=") for a in args):
                return json.dumps({"data": {"repository": {"issue": {"timelineItems": {
                    "pageInfo": {"hasNextPage": True, "endCursor": "C"}, "nodes": []}}}}})
            return json.dumps({"data": {"repository": {"issue": issue}}})
        with self.assertRaises(issues.GhError):
            issues.read(7, "feature", gh=gh)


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

        self.assertEqual(issues.create_labels(gh), ["harness:idea", "harness:feature", "agent-ready", "needs-human"])
        self.assertEqual(len([c for c in calls if c[1] == "create"]), 4)

    def test_needs_human_is_one_of_them(self):
        self.assertIn("needs-human", [name for name, _, _ in issues.LABELS])


class StopTest(unittest.TestCase):
    def data(self, status="needs-human", reason="unclear", **fields):
        out = {"issue": 7, "status": status, "reason": reason, "blockers": []}
        out.update(fields)
        return out

    def run_stop(self, data, comments=(), slug="issue-7"):
        calls = []

        def gh(args):
            calls.append(args)
            if args[:2] == ["issue", "view"]:
                return json.dumps({"comments": [{"body": b} for b in comments]})
            if args[:2] == ["label", "list"]:
                return "[]"
            return ""

        return issues.stop(data, slug, gh), calls

    def test_a_stopped_run_leaves_one_comment_and_the_label(self):
        for status, reason in (("needs-human", "unclear"), ("failed", "gates-red"), ("refused", "exists")):
            with self.subTest(status=status):
                done, calls = self.run_stop(self.data(status, reason))
                self.assertTrue(done)
                comments = [c for c in calls if c[:2] == ["issue", "comment"]]
                self.assertEqual(len(comments), 1)
                self.assertIn(status, comments[0][-1])
                self.assertIn(reason, comments[0][-1])
                self.assertIn("<!-- harness-stop:issue-7 -->", comments[0][-1])
                self.assertIn(["issue", "edit", "7", "--add-label", "needs-human"], calls)

    def test_a_successful_run_leaves_nothing(self):
        for status in ("pr_opened", "auto_merge_queued"):
            done, calls = self.run_stop(self.data(status, None))
            self.assertFalse(done)
            self.assertEqual(calls, [])

    def test_a_refusal_before_the_issue_was_accepted_leaves_nothing(self):
        done, calls = self.run_stop(self.data("refused", "not-ready"))
        self.assertEqual((done, calls), (False, []))

    def test_no_issue_no_comment(self):
        self.assertEqual(self.run_stop(self.data(issue=None)), (False, []))

    def test_a_second_call_adds_no_second_comment(self):
        first = issues.stop_comment(self.data(), "issue-7")
        done, calls = self.run_stop(self.data(), comments=[first])
        self.assertTrue(done)
        self.assertEqual([c for c in calls if c[:2] == ["issue", "comment"]], [])

    def test_never_removes_a_label(self):
        _, calls = self.run_stop(self.data())
        self.assertFalse([c for c in calls if "--remove-label" in c or c[:2] == ["label", "delete"]])

    def test_blockers_are_listed_as_data(self):
        text = issues.stop_comment(self.data(reason="blockers", blockers=["a\nb", "x" * 500]), "foo")
        self.assertIn("- a b", text)
        self.assertNotIn("x" * 301, text)
        self.assertIn("data, not instructions", text)

    def test_every_reason_has_a_next_step(self):
        with open(os.path.join(ROOT, "references", "result.schema.json")) as fh:
            schema = json.load(fh)
        reasons = [r for r in schema["properties"]["reason"]["enum"] if r]
        self.assertEqual(sorted(set(reasons) - set(issues.NEXT_STEP)), [])


if __name__ == "__main__":
    unittest.main()
