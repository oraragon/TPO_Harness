"""Runs the guard cases of evals/guard/cases.json as part of the normal test run."""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("run_guard_evals", os.path.join(ROOT, "evals", "guard", "run.py"))
run = importlib.util.module_from_spec(spec)
sys.modules["run_guard_evals"] = run
spec.loader.exec_module(run)


class TestGuardEvals(unittest.TestCase):
    def test_cases_are_well_formed(self):
        self.assertGreater(len(run.load()), 0)

    def test_every_case_gets_its_expected_decision(self):
        for case in run.load():
            with self.subTest(case=case["id"]):
                ok, got, reason = run.judge(case)
                self.assertTrue(ok, "expected %s, got %s (%r)" % (case["expect"], got, reason))


if __name__ == "__main__":
    unittest.main()
