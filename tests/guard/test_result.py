"""The result of an unattended run: its schema, and the script that writes it."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import result  # noqa: E402

SCRIPT = os.path.join(ROOT, "scripts", "result.py")
MARKER = "<!-- harness-result -->"

OPENED = {
    "skill": "feature", "issue": 12, "status": "pr_opened", "reason": None,
    "pr_url": "https://github.com/o/r/pull/3", "branch": "harness/12-score", "worktree": ".claude/worktrees/12-score",
    "gates": {"test": "passed", "lint": "not configured", "build": "passed", "typecheck": "not configured"},
    "iterations": 2, "minutes": 18.5, "acceptance": {"AC1": "met", "AC2": "manual check pending"},
    "blockers": [], "followups": [{"label": "harness:bug", "title": "t", "body": "b"}],
    "approval": {"via": "agent-ready"}, "run_log": ".claude/worktrees/12-score.run.jsonl",
}
REFUSED = {
    "skill": "feature", "issue": 12, "status": "refused", "reason": "not-ready", "pr_url": None, "branch": None,
    "worktree": None, "gates": {}, "iterations": 0, "minutes": 0, "acceptance": {}, "blockers": [],
    "followups": [], "approval": None, "run_log": None,
}
RED = dict(OPENED, status="failed", reason="gates-red", pr_url=None, gates={"test": "failed"},
           acceptance={}, blockers=["reviewer: the total is wrong"])


def changed(base, **fields):
    out = copy.deepcopy(base)
    out.update(fields)
    return out


def without(base, key):
    out = copy.deepcopy(base)
    del out[key]
    return out


class TestSchema(unittest.TestCase):
    def test_sample_results_validate(self):
        for name, sample in (("opened", OPENED), ("refused", REFUSED), ("red", RED),
                             ("batchless refusal", changed(REFUSED, issue=None)),
                             ("queued", changed(OPENED, status="auto_merge_queued")),
                             ("by brief", changed(OPENED, approval={"via": "brief", "brief": "hq/0042",
                                                                    "signer": "owner", "verified_at": "2026-12-14T10:00:00Z"}))):
            with self.subTest(name):
                self.assertEqual(result.check(sample), [])

    def test_wrong_results_do_not(self):
        cases = {
            "not an object": [],
            "a field is missing": without(OPENED, "run_log"),
            "an unknown field": changed(OPENED, note="x"),
            "unknown skill": changed(OPENED, skill="prd"),
            "unknown status": changed(OPENED, status="done"),
            "unknown reason": changed(REFUSED, reason="busy"),
            "success with a reason": changed(OPENED, reason="error"),
            "success without a PR": changed(OPENED, pr_url=None),
            "success with a failed gate": changed(OPENED, gates=dict(OPENED["gates"], build="failed")),
            "success without the test gate": changed(OPENED, gates=dict(OPENED["gates"], test="not configured")),
            "success that leaves a gate out": changed(OPENED, gates={"test": "passed"}),
            "success with blockers": changed(OPENED, blockers=["x"]),
            "failure without a reason": changed(RED, reason=None),
            "gate value": changed(RED, gates={"test": "skipped"}),
            "iterations as a boolean": changed(RED, iterations=True),
            "negative minutes": changed(RED, minutes=-1),
            "acceptance value": changed(RED, acceptance={"AC1": "yes"}),
            "follow-up label": changed(RED, followups=[{"label": "agent-ready", "title": "t", "body": "b"}]),
            "follow-up without a body": changed(RED, followups=[{"label": "harness:bug", "title": "t"}]),
            "approval without how": changed(RED, approval={}),
        }
        for name, sample in cases.items():
            with self.subTest(name):
                self.assertTrue(result.check(sample), name)

    def test_a_keyword_the_checker_does_not_know_is_an_error(self):
        with self.assertRaises(ValueError):
            result.validate({"a": 1}, {"type": "object", "maxProperties": 0})


class TestWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        os.makedirs(os.path.join(self.root, ".harness"))
        open(os.path.join(self.root, ".harness", "config.yaml"), "w").close()
        self.wt = os.path.join(self.root, ".claude", "worktrees", "12-score")
        os.makedirs(os.path.join(self.wt, ".harness"))
        open(os.path.join(self.wt, ".harness", "config.yaml"), "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data, cwd, variable="1", name="result.draft.json"):
        draft = os.path.join(cwd, name)
        os.makedirs(os.path.dirname(draft), exist_ok=True)
        with open(draft, "w") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "HARNESS_UNATTENDED")}
        if variable:
            env["HARNESS_UNATTENDED"] = variable
        done = subprocess.run([sys.executable, SCRIPT, "write", draft], cwd=cwd, env=env,
                              capture_output=True, text=True)
        return done, draft

    def target(self, slug):
        return os.path.join(self.root, ".claude", "worktrees", slug + ".result.json")

    def test_from_a_worktree_it_writes_to_the_main_checkout(self):
        done, draft = self.write(OPENED, self.wt)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(self.target("12-score")) as fh:
            self.assertEqual(json.load(fh), OPENED)
        self.assertFalse(os.path.exists(draft), "the draft must not stay behind in the worktree")
        self.assertFalse(os.path.exists(os.path.join(self.wt, ".claude")))

    def test_it_prints_the_result_between_the_markers(self):
        sample = changed(OPENED, followups=[{"label": "harness:bug", "title": "t", "body": "a %s b" % MARKER}])
        done, _ = self.write(sample, self.wt)
        parts = done.stdout.split(MARKER)
        self.assertEqual(len(parts), 3, "the marker must not appear inside the JSON: %r" % done.stdout)
        self.assertEqual(json.loads(parts[1]), sample)

    def test_a_refusal_without_a_branch_is_named_after_the_issue(self):
        done, _ = self.write(REFUSED, self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.isfile(self.target("issue-12")))
        done, _ = self.write(changed(REFUSED, issue=None), self.root)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.isfile(self.target("no-issue")))

    def test_an_interactive_run_writes_nothing(self):
        for variable in ("", "0"):
            with self.subTest(variable=variable):
                done, draft = self.write(OPENED, self.wt, variable)
                self.assertEqual(done.returncode, 2)
                self.assertFalse(os.path.exists(self.target("12-score")))
                self.assertTrue(os.path.exists(draft))

    def test_an_invalid_result_writes_nothing_and_says_why(self):
        for data in (changed(OPENED, status="done"), "{not json"):
            with self.subTest(data=str(data)[:20]):
                done, draft = self.write(data, self.wt)
                self.assertEqual(done.returncode, 2)
                self.assertTrue(done.stderr.strip())
                self.assertEqual(done.stdout, "")
                self.assertFalse(os.path.exists(self.target("12-score")))
                self.assertTrue(os.path.exists(draft))

    def test_it_only_takes_and_removes_a_draft_file(self):
        done, path = self.write(OPENED, self.wt, name="package.json")
        self.assertEqual(done.returncode, 2)
        self.assertTrue(os.path.exists(path))

    def test_a_worktree_name_cannot_leave_the_folder(self):
        done, _ = self.write(changed(OPENED, worktree="../../outside/.."), self.wt)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
