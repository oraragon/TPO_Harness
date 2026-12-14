"""The permission templates: what an unattended run may do, and what it may not."""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load(name):
    with open(os.path.join(ROOT, "templates", name), encoding="utf-8") as fh:
        return json.load(fh)["permissions"]


def matches(rule, command):
    """Claude Code's Bash rule: `*` is any text; a single trailing ` *` also matches the bare command."""
    pattern = rule[len("Bash("):-1]
    if pattern.endswith(" *") and pattern.count("*") == 1:
        return command == pattern[:-2] or command.startswith(pattern[:-1])
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), command) is not None


class TestUnattendedProfile(unittest.TestCase):
    def setUp(self):
        self.interactive = load("settings.json")
        self.profile = load("settings.unattended.json")
        self.allow = [r.replace("<branch_prefix>", "harness/") for r in self.profile["allow"]]

    def allowed(self, command):
        return any(matches(r, command) for r in self.allow if r.startswith("Bash("))

    def test_same_deny_list_and_no_ask(self):
        self.assertEqual(self.profile["deny"], self.interactive["deny"])
        self.assertNotIn("ask", self.profile)

    def test_the_interactive_template_still_asks_before_a_push(self):
        self.assertIn("Bash(git push *)", self.interactive["ask"])

    def test_what_a_run_needs_is_allowed(self):
        for rule in ("Bash(git push -u origin <branch_prefix>*)", "Bash(gh pr create *)",
                     "Bash(gh issue comment *)", "Bash(printenv HARNESS_UNATTENDED)", "Bash(<gates.test>)",
                     "EnterWorktree", "Edit(/worktrees/**)",
                     'Bash(python3 "<plugin_root>/scripts/result.py" write *)'):
            self.assertIn(rule, self.profile["allow"])
        self.assertTrue(self.allowed("git push -u origin harness/12-x"))

    def test_push_outside_the_prefix_is_not_allowed(self):
        for command in ("git push", "git push origin harness/x", "git push -u origin feat/x",
                        "git push -u origin main", "git push -u upstream harness/x",
                        "git -C . push -u origin harness/x"):
            with self.subTest(command=command):
                self.assertFalse(self.allowed(command))

    def test_no_rule_allows_an_interpreter_or_a_whole_tool(self):
        for rule in self.profile["allow"]:
            self.assertNotIn(rule, ("Bash", "Edit", "Write", "Bash(*)", "Bash(gh *)", "Bash(git *)"))
            self.assertFalse(rule.startswith("Bash(python3 *"), rule)


if __name__ == "__main__":
    unittest.main()
