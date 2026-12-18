"""Tests for scripts/runlog.py and the guard's gate-evidence rule.

Run: python3 -m unittest discover -s tests/guard -v
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import guard  # noqa: E402
import runlog  # noqa: E402

CONFIG = """version: 1
project:
  name: demo
  language: en
gates:
  test: make test
  lint: make lint   # a comment
  build: "make build"
limits:
  max_minutes: 45
git:
  base_branch: main
  protected_branches: [main]
guard:
  deny_paths: []
"""
GATE_CALL = 'out=$(%s 2>&1); code=$?; echo "$out" | tail -n 15; echo "exit $code"'


def run(cwd, *args):
    subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


class Project:
    """A temp project with a config, a base commit, an origin/main ref and a worktree `foo`."""

    def __init__(self, config=CONFIG):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        run(self.root, "init", "-q", "-b", "main")
        os.makedirs(os.path.join(self.root, ".harness"))
        self.cfg = os.path.join(self.root, ".harness", "config.yaml")
        with open(self.cfg, "w") as fh:
            fh.write(config)
        with open(os.path.join(self.root, "a.txt"), "w") as fh:
            fh.write("a\n")
        run(self.root, "add", "-A")
        run(self.root, "commit", "-q", "-m", "base")
        run(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.wt = os.path.join(self.root, ".claude", "worktrees", "foo")
        run(self.root, "worktree", "add", "-q", self.wt, "-b", "feat/foo")
        with open(os.path.join(self.wt, "b.txt"), "w") as fh:
            fh.write("b\n")
        run(self.wt, "add", "b.txt")
        run(self.wt, "commit", "-q", "-m", "change")

    def close(self):
        self.tmp.cleanup()

    def gate(self, command, stdout, event="PostToolUse", error=None, cwd=None):
        payload = {"hook_event_name": event, "tool_name": "Bash", "cwd": cwd or self.wt,
                   "tool_input": {"command": command}}
        if event == "PostToolUse":
            payload["tool_response"] = {"stdout": stdout, "stderr": ""}
        else:
            payload["error"] = error
        runlog.handle(payload)

    def pass_all(self):
        for g in ("make test", "make lint", "make build"):
            self.gate(GATE_CALL % g, "ok\nexit 0\n")

    def records(self, slug="foo"):
        return runlog.read_log(self.root, slug)


class TestConfig(unittest.TestCase):
    def test_gates_and_values(self):
        p = Project()
        self.addCleanup(p.close)
        self.assertEqual(runlog.config_gates(p.cfg),
                         {"test": "make test", "lint": "make lint", "build": "make build"})
        self.assertEqual(runlog.config_value(p.cfg, "base_branch"), "main")
        self.assertTrue(runlog.require_gates(p.cfg))

    def test_require_gates_off(self):
        p = Project(CONFIG + "  require_gates: false\n")
        self.addCleanup(p.close)
        self.assertFalse(runlog.require_gates(p.cfg))

    def test_commented_gate_is_ignored(self):
        p = Project(CONFIG.replace("  build:", "  # build:"))
        self.addCleanup(p.close)
        self.assertNotIn("build", runlog.config_gates(p.cfg))


class TestClassify(unittest.TestCase):
    G = {"test": "make test", "lint": "make lint"}

    def kinds(self, command):
        return runlog.classify(command, self.G)

    def test_gate_call_forms(self):
        self.assertEqual(self.kinds(GATE_CALL % "make test"), [("gate", "test")])
        self.assertEqual(self.kinds("make lint"), [("gate", "lint")])
        self.assertEqual(self.kinds("cd backend && make test"), [("gate", "test")])

    def test_not_a_gate(self):
        for c in ('echo "make test"', "make test-all", "make testing", "grep 'make test' README.md",
                  "make build", "make test --dry-run"):
            self.assertEqual(self.kinds(c), [], c)

    def test_git_and_gh(self):
        self.assertEqual(self.kinds("git push -u origin feat/x"), [("push", None)])
        self.assertEqual(self.kinds("git -C /w commit -m x"), [("commit", None)])
        self.assertEqual(self.kinds("gh pr create --base development --title x"), [("pr_create", None)])
        self.assertEqual(self.kinds("gh -R a/b pr create --title x"), [("pr_create", None)])
        self.assertEqual(self.kinds("git status"), [])
        self.assertEqual(self.kinds("gh pr view 3"), [])

    def test_exit_code_sources(self):
        self.assertEqual(runlog.exit_code({"hook_event_name": "PostToolUse",
                                           "tool_response": {"stdout": "x\nexit 2\n"}}), (2, "echoed"))
        self.assertEqual(runlog.exit_code({"hook_event_name": "PostToolUse",
                                           "tool_response": {"stdout": "all fine\n"}}), (0, "tool"))
        self.assertEqual(runlog.exit_code({"hook_event_name": "PostToolUseFailure",
                                           "error": "Exit code 1\nboom"}), (1, "tool"))
        self.assertEqual(runlog.exit_code({"hook_event_name": "PostToolUseFailure",
                                           "error": "interrupted"}), (None, "tool"))


class TestHandle(unittest.TestCase):
    def setUp(self):
        self.p = Project()
        self.addCleanup(self.p.close)

    def test_gate_is_logged_in_the_worktree_log(self):
        self.p.gate(GATE_CALL % "make test", "1 passed\nexit 0\n")
        (rec,) = self.p.records()
        self.assertEqual((rec["kind"], rec["gate"], rec["exit"], rec["exit_source"]), ("gate", "test", 0, "echoed"))
        self.assertEqual(rec["branch"], "feat/foo")
        self.assertTrue(rec["head"])
        self.assertNotIn("stdout", rec)

    def test_failing_gate_records_the_code(self):
        self.p.gate(GATE_CALL % "make lint", "E1\nexit 1\n")
        self.p.gate("make build", None, event="PostToolUseFailure", error="Exit code 2\nbad")
        lint, build = self.p.records()
        self.assertEqual((lint["gate"], lint["exit"]), ("lint", 1))
        self.assertEqual((build["gate"], build["exit"]), ("build", 2))

    def test_other_commands_leave_no_record(self):
        self.p.gate("ls -la", "x")
        self.p.gate("git status", "x")
        self.assertEqual(self.p.records(), [])
        self.assertFalse(os.path.exists(runlog.log_file(self.p.root, "foo")))

    def test_main_checkout_uses_the_main_log(self):
        self.p.gate("git push -u origin feat/x", "ok", cwd=self.p.root)
        (rec,) = self.p.records("_main")
        self.assertEqual(rec["kind"], "push")

    def test_no_config_no_log(self):
        with tempfile.TemporaryDirectory() as d:
            runlog.handle({"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": d,
                           "tool_input": {"command": "make test"}, "tool_response": {"stdout": ""}})
            self.assertEqual(os.listdir(d), [])

    def test_secret_in_url_is_masked(self):
        self.p.gate("git push https://user:tok3n@example.com/r.git feat/x", "ok")
        (rec,) = self.p.records()
        self.assertNotIn("tok3n", rec["command"])

    def test_decision_is_logged(self):
        payload = {"tool_name": "Bash", "cwd": self.p.wt, "tool_input": {"command": "rm -rf /"}}
        runlog.log_decision(payload, "deny", "rm -rf is not allowed")
        (rec,) = self.p.records()
        self.assertEqual((rec["kind"], rec["tool"]), ("deny", "Bash"))

    def test_summary_lists_records(self):
        self.p.pass_all()
        text = runlog.summary(runlog.log_file(self.p.root, "foo"))
        self.assertEqual(len(text.splitlines()), 3)
        self.assertIn("exit 0", text)

    def test_cli_hook_never_fails(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "runlog.py")],
                           input="not json", capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self.p = Project()
        self.addCleanup(self.p.close)

    def status(self):
        return runlog.gates_status(self.p.wt, self.p.cfg)

    def test_no_record_is_refused(self):
        ok, why = self.status()
        self.assertFalse(ok)
        self.assertIn("no recorded run", why)

    def test_all_passing_is_accepted(self):
        self.p.pass_all()
        self.assertEqual(self.status(), (True, ""))

    def test_a_missing_gate_is_refused(self):
        self.p.gate(GATE_CALL % "make test", "exit 0\n")
        self.p.gate(GATE_CALL % "make lint", "exit 0\n")
        ok, why = self.status()
        self.assertFalse(ok)
        self.assertIn("make build", why)

    def test_a_failing_gate_is_refused_even_after_an_earlier_pass(self):
        self.p.pass_all()
        self.p.gate(GATE_CALL % "make test", "FAILED\nexit 1\n")
        ok, why = self.status()
        self.assertFalse(ok)
        self.assertIn("did not pass", why)

    def test_a_later_pass_replaces_an_earlier_failure(self):
        self.p.gate(GATE_CALL % "make test", "FAILED\nexit 1\n")
        self.p.pass_all()
        self.assertTrue(self.status()[0])

    def test_edit_after_the_gates_makes_them_stale(self):
        self.p.pass_all()
        path = os.path.join(self.p.wt, "b.txt")
        later = time.time() + 30
        os.utime(path, (later, later))
        ok, why = self.status()
        self.assertFalse(ok)
        self.assertIn("changed after", why)
        self.assertIn("b.txt", why)

    def test_unrelated_file_does_not_make_them_stale(self):
        self.p.pass_all()
        junk = os.path.join(self.p.wt, "untracked.log")
        with open(junk, "w") as fh:
            fh.write("x")
        later = time.time() + 30
        os.utime(junk, (later, later))
        self.assertTrue(self.status()[0])

    def test_missing_base_ref_is_refused(self):
        self.p.pass_all()
        run(self.p.root, "update-ref", "-d", "refs/remotes/origin/main")
        ok, why = self.status()
        self.assertFalse(ok)
        self.assertIn("origin/main", why)

    def test_switched_off_in_config(self):
        p = Project(CONFIG + "  require_gates: false\n")
        self.addCleanup(p.close)
        self.assertEqual(runlog.gates_status(p.wt, p.cfg), (True, ""))

    def test_a_missing_worktree_directory_is_named(self):
        ghost = os.path.join(self.p.wt, ".claude", "worktrees", "foo")
        ok, why = runlog.gates_status(ghost, self.p.cfg)
        self.assertFalse(ok)
        self.assertIn("does not exist", why)

    def test_main_checkout_is_not_checked(self):
        self.assertEqual(runlog.gates_status(self.p.root, self.p.cfg), (True, ""))

    def test_project_without_gates_is_not_checked(self):
        p = Project("version: 1\nproject:\n  language: en\ngit:\n  base_branch: main\n")
        self.addCleanup(p.close)
        self.assertEqual(runlog.gates_status(p.wt, p.cfg), (True, ""))


class TestVerify(unittest.TestCase):
    """`verify` trusts the run log, not the result."""

    def setUp(self):
        self.p = Project()
        self.addCleanup(self.p.close)
        self.gates = {"test": "passed", "lint": "passed", "build": "passed", "typecheck": "not configured"}

    def result(self, gates=None, status=None):
        folder = os.path.join(self.p.root, ".claude", "worktrees")
        data = {"gates": self.gates if gates is None else gates}
        if status:
            data["status"] = status
        with open(os.path.join(folder, "foo.result.json"), "w") as fh:
            json.dump(data, fh)

    def test_matching_claims_pass(self):
        self.p.pass_all()
        self.result()
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual(code, 0, lines)

    def test_a_gate_never_run_is_named(self):
        self.p.gate(GATE_CALL % "make test", "ok\nexit 0\n")
        self.result()
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual(code, 1)
        self.assertEqual([l.split(":")[0] for l in lines], ["gate build", "gate lint"])

    def test_a_failed_last_run_is_named(self):
        self.p.pass_all()
        self.p.gate(GATE_CALL % "make lint", "bad\nexit 3\n")
        self.result()
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("gate lint", lines[0])
        self.assertIn("exited 3", lines[0])

    def test_an_edit_after_the_run_is_named(self):
        self.p.pass_all()
        later = time.time() + 30
        os.utime(os.path.join(self.p.wt, "b.txt"), (later, later))
        self.result()
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 3)
        self.assertIn("b.txt changed after", lines[0])

    def test_a_gate_the_config_lacks_cannot_have_passed(self):
        self.p.pass_all()
        self.result(dict(self.gates, typecheck="passed"))
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual((code, len(lines)), (1, 1))
        self.assertIn("gate typecheck", lines[0])

    def test_not_configured_is_wrong_when_the_config_has_the_gate(self):
        self.p.pass_all()
        self.result(dict(self.gates, build="not configured"))
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual((code, len(lines)), (1, 1))
        self.assertIn("gate build", lines[0])

    def test_a_success_that_leaves_out_a_configured_gate_is_named(self):
        self.p.pass_all()
        gates = {k: v for k, v in self.gates.items() if k != "lint"}
        self.result(gates, status="pr_opened")
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual((code, len(lines)), (1, 1))
        self.assertIn("gate lint", lines[0])
        self.result({}, status="pr_opened")
        code, lines = runlog.verify(self.p.root, "foo")
        self.assertEqual((code, len(lines)), (1, 3))

    def test_a_stopped_run_may_leave_out_a_gate_it_did_not_run(self):
        self.p.pass_all()
        self.result({"test": "passed"}, status="needs-human")
        self.assertEqual(runlog.verify(self.p.root, "foo")[0], 0)

    def test_missing_files_exit_2(self):
        self.assertEqual(runlog.verify(self.p.root, "foo")[0], 2)  # no result
        self.result()
        self.assertEqual(runlog.verify(self.p.root, "foo")[0], 2)  # no run log
        self.p.pass_all()
        run(self.p.root, "worktree", "remove", "--force", self.p.wt)
        self.assertEqual(runlog.verify(self.p.root, "foo")[0], 2)  # no worktree

    def test_a_result_that_claims_no_pass_needs_no_log(self):
        self.result({})
        self.assertEqual(runlog.verify(self.p.root, "foo")[0], 0)

    def test_command_line_exit_codes(self):
        self.p.pass_all()
        self.result()
        cmd = [sys.executable, os.path.join(ROOT, "scripts", "runlog.py"), "verify", "foo"]
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        self.assertEqual(subprocess.run(cmd, cwd=self.p.root, env=env, capture_output=True).returncode, 0)
        self.p.gate(GATE_CALL % "make build", "x\nexit 1\n")
        done = subprocess.run(cmd, cwd=self.p.wt, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("gate build", done.stderr)
        bad = subprocess.run(cmd[:-1] + ["../x"], cwd=self.p.root, env=env, capture_output=True)
        self.assertEqual(bad.returncode, 2)


class TestOptionalGates(unittest.TestCase):
    """Only the gates listed in the config are required; the rest are not configured."""

    def project(self, gates):
        body = "".join("  %s: make %s\n" % (k, k) for k in gates)
        p = Project(CONFIG.split("gates:\n")[0] + "gates:\n" + body + "limits:" + CONFIG.split("limits:")[1])
        self.addCleanup(p.close)
        return p

    def test_test_only_config_is_enough(self):
        p = self.project(["test"])
        self.assertEqual(runlog.config_gates(p.cfg), {"test": "make test"})
        self.assertFalse(runlog.gates_status(p.wt, p.cfg)[0])
        p.gate(GATE_CALL % "make test", "exit 0\n")
        self.assertEqual(runlog.gates_status(p.wt, p.cfg), (True, ""))

    def test_typecheck_is_required_when_configured(self):
        p = self.project(["test", "typecheck"])
        p.gate(GATE_CALL % "make test", "exit 0\n")
        ok, why = runlog.gates_status(p.wt, p.cfg)
        self.assertFalse(ok)
        self.assertIn("make typecheck", why)
        p.gate(GATE_CALL % "make typecheck", "exit 0\n")
        self.assertEqual(runlog.gates_status(p.wt, p.cfg), (True, ""))


class TestOneTestFile(unittest.TestCase):
    """`test_file` runs part of the tests, so it is never evidence for a gate."""

    def test_it_is_not_a_gate(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.yaml")
            with open(cfg, "w") as fh:
                fh.write("gates:\n  test: npm test\ntest_file: npm test --\n")
            gates = runlog.config_gates(cfg)
            self.assertEqual(gates, {"test": "npm test"})
            self.assertEqual(runlog.classify("npm test -- src/a.test.ts", gates), [])


class TestGuardRule(unittest.TestCase):
    def setUp(self):
        self.p = Project()
        self.addCleanup(self.p.close)

    def decide(self, command, cwd=None):
        payload = {"tool_name": "Bash", "cwd": cwd or self.p.wt, "tool_input": {"command": command}}
        return guard.decide_full(payload, branch_fn=lambda c: "feat/foo", protected=("main",), deny_paths=())

    def test_push_and_pr_are_refused_without_evidence(self):
        for c in ("git push -u origin feat/foo", "git push", "gh pr create --base main --title t"):
            kind, why = self.decide(c)
            self.assertEqual(kind, "deny", c)
            self.assertIn("gates are not verified", why)

    def test_push_and_pr_pass_with_evidence(self):
        self.p.pass_all()
        for c in ("git push -u origin feat/foo", "gh pr create --base main --title t"):
            # nothing refused: a push still asks, as every push does
            self.assertEqual(self.decide(c)[0], "ask" if c.startswith("git push") else None, c)

    def test_dry_run_and_other_git_commands_are_not_checked(self):
        for c in ("git push --dry-run origin feat/foo", "git status", "git commit -m x", "gh pr view 3"):
            self.assertNotEqual(self.decide(c)[0], "deny", c)

    def test_main_checkout_is_not_checked(self):
        self.assertEqual(self.decide("git push -u origin feat/foo", cwd=self.p.root)[0], "ask")

    def test_git_dash_C_into_the_worktree_is_checked_from_the_main_checkout(self):
        cmd = "git -C %s push -u origin feat/foo" % self.p.wt
        kind, why = self.decide(cmd, cwd=self.p.root)
        self.assertEqual(kind, "deny")
        self.assertIn("gates are not verified", why)
        self.p.pass_all()
        self.assertEqual(self.decide(cmd, cwd=self.p.root)[0], "ask")

    def test_protected_push_is_still_denied_first(self):
        kind, why = self.decide("git push origin main")
        self.assertEqual(kind, "deny")
        self.assertIn("protected", why)

    def test_end_to_end_with_the_hook_process(self):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.p.wt)
        payload = json.dumps({"tool_name": "Bash", "cwd": self.p.wt,
                              "tool_input": {"command": "gh pr create --title t"}})
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "guard.py")], input=payload,
                           capture_output=True, text=True, env=env)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertTrue(out["permissionDecisionReason"].startswith("Harness guard: gates are not verified"))
        kinds = [x["kind"] for x in self.p.records()]
        self.assertEqual(kinds, ["deny"])


if __name__ == "__main__":
    unittest.main()
