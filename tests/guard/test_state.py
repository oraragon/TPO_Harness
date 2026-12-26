"""Tests for scripts/state.py (the clock and round counter of an unattended run) and what result.py takes from it."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import result  # noqa: E402
import state  # noqa: E402
from test_result import OPENED, RED  # noqa: E402
from test_runlog import CONFIG, Project  # noqa: E402

LIMITS = CONFIG.replace("max_minutes: 45", "max_minutes: 45\n  max_review_iterations: 2")


class TestState(unittest.TestCase):
    def setUp(self):
        self.p = Project(LIMITS)
        self.addCleanup(self.p.close)

    def run_cmd(self, command, now, slug="foo"):
        return state.run(command, slug, self.p.root, self.p.cfg, now=now)

    def test_a_run_within_its_limits(self):
        self.assertEqual(self.run_cmd("start", 1000.0)[0], 0)
        code, out = self.run_cmd("check", 1000.0 + 10 * 60)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual((data["minutes"], data["iterations"], data["stop"]), (10.0, 0, None))
        self.assertEqual((data["max_minutes"], data["max_iterations"]), (45.0, 2.0))

    def test_the_first_start_wins(self):
        self.run_cmd("start", 1000.0)
        self.run_cmd("start", 9000.0)
        self.assertEqual(json.loads(self.run_cmd("check", 1000.0 + 60)[1])["minutes"], 1.0)

    def test_the_time_limit_stops_the_run(self):
        self.run_cmd("start", 0.0)
        code, out = self.run_cmd("check", 45 * 60)
        self.assertEqual((code, json.loads(out)["stop"]), (3, "limit-minutes"))
        self.assertEqual(self.run_cmd("iteration", 46 * 60)[0], 3)

    def test_the_round_limit_stops_the_run_and_is_not_counted_past_it(self):
        self.run_cmd("start", 0.0)
        self.assertEqual(self.run_cmd("iteration", 60)[0], 0)
        self.assertEqual(self.run_cmd("iteration", 120)[0], 0)
        code, out = self.run_cmd("iteration", 180)
        self.assertEqual((code, json.loads(out)["stop"], json.loads(out)["iterations"]), (3, "limit-iterations", 2))
        # using the last allowed round is not a stop: a run that passes after it is a success
        self.assertEqual(self.run_cmd("check", 200)[0], 0)

    def test_no_clock_is_an_error_not_a_pass(self):
        for command in ("check", "iteration"):
            self.assertEqual(self.run_cmd(command, 5.0)[0], 2)
        self.assertEqual(self.run_cmd("frobnicate", 5.0)[0], 2)

    def test_the_state_is_outside_the_worktree_and_the_folders_an_agent_may_write(self):
        self.run_cmd("start", 1.0)
        path = state.state_file(self.p.root, "foo")
        self.assertEqual(path, os.path.join(self.p.root, ".git", "harness", "foo.state.json"))
        self.assertTrue(os.path.isfile(path))

    def test_command_line(self):
        script = os.path.join(ROOT, "scripts", "state.py")
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.p.root)
        def call(*args):
            return subprocess.run([sys.executable, script] + list(args), capture_output=True, text=True,
                                  cwd=self.p.wt, env=env)
        self.assertEqual(call("check", "foo").returncode, 2)
        done = call("start", "foo")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(json.loads(done.stdout)["iterations"], 0)
        self.assertEqual(call("iteration", "foo").returncode, 0)
        self.assertEqual(call("start", "../x").returncode, 2)
        self.assertEqual(call("check").returncode, 2)


class TestResultUsesTheState(unittest.TestCase):
    def setUp(self):
        self.p = Project(LIMITS)
        self.addCleanup(self.p.close)

    def write(self, data, started_minutes_ago=None, iterations=0):
        import time
        if started_minutes_ago is not None:
            os.makedirs(os.path.join(self.p.root, ".git", "harness"), exist_ok=True)
            with open(state.state_file(self.p.root, "12-score"), "w") as fh:
                json.dump({"started": time.time() - started_minutes_ago * 60, "iterations": iterations}, fh)
        draft = os.path.join(self.p.wt, "result.draft.json")
        with open(draft, "w") as fh:
            json.dump(data, fh)
        env = dict(os.environ, HARNESS_UNATTENDED="1")
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "result.py"), "write", draft],
                              capture_output=True, text=True, cwd=self.p.wt, env=env)

    def read(self):
        with open(os.path.join(self.p.root, ".claude", "worktrees", "12-score.result.json")) as fh:
            return json.load(fh)

    def test_minutes_and_iterations_come_from_the_clock_not_the_draft(self):
        data = dict(OPENED, minutes=1, iterations=0)
        done = self.write(data, started_minutes_ago=12, iterations=1)
        self.assertEqual(done.returncode, 0, done.stderr)
        got = self.read()
        self.assertEqual((got["minutes"], got["iterations"]), (12, 1))

    def test_a_run_past_a_limit_cannot_end_as_a_success(self):
        done = self.write(dict(OPENED), started_minutes_ago=50)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("limit-minutes", done.stderr)
        self.assertIn("needs-human", done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.p.root, ".claude", "worktrees", "12-score.result.json")))

    def test_the_last_allowed_round_is_still_a_success(self):
        done = self.write(dict(OPENED), started_minutes_ago=3, iterations=2)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_stop_past_a_limit_is_written(self):
        stopped = dict(RED, status="needs-human", reason="limit-minutes", gates={})
        done = self.write(stopped, started_minutes_ago=50)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.read()["minutes"], 50)

    def test_without_a_clock_the_draft_stands(self):
        done = self.write(dict(OPENED, minutes=7))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.read()["minutes"], 7)


if __name__ == "__main__":
    unittest.main()
