"""Runs the workflow scenarios of evals/workflow/run.py as part of the normal test run."""
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("run_workflow_evals", os.path.join(ROOT, "evals", "workflow", "run.py"))
run = importlib.util.module_from_spec(spec)
sys.modules["run_workflow_evals"] = run
spec.loader.exec_module(run)


class TestWorkflowEvals(unittest.TestCase):
    def test_every_scenario_passes(self):
        self.assertGreater(len(run.SCENARIOS), 0)
        for name, _doc, error, _secs in run.run_all():
            with self.subTest(scenario=name):
                self.assertIsNone(error)


if __name__ == "__main__":
    unittest.main()
