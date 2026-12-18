"""The permission templates: what an unattended run may do, and what it may not."""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_all(name):
    with open(os.path.join(ROOT, "templates", name), encoding="utf-8") as fh:
        return json.load(fh)


def load(name):
    return load_all(name)["permissions"]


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

    def test_no_rule_has_a_wildcard_before_the_git_subcommand(self):
        # `git -c core.fsmonitor=<cmd> commit` or `git --exec-path=... commit` would match such a rule
        for rule in self.profile["allow"]:
            if rule.startswith("Bash(git "):
                self.assertNotIn("*", rule.split(" ")[1], rule)
        for command in ("git -c user.name=x -c core.fsmonitor=/tmp/x commit -m m",
                        "git -c user.name=x -c core.hooksPath=/tmp/h commit -m m",
                        "git -c user.name=x --exec-path=/tmp/bin commit -m m",
                        'git -c user.name="A" -c user.email="a@b" commit -m m'):
            self.assertFalse(self.allowed(command), command)

    def test_the_commit_identity_comes_from_the_environment(self):
        env = load_all("settings.unattended.json")["env"]
        self.assertEqual(sorted(env), ["GIT_AUTHOR_EMAIL", "GIT_AUTHOR_NAME", "GIT_COMMITTER_EMAIL",
                                       "GIT_COMMITTER_NAME"])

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

    def test_every_command_of_a_feature_run_is_allowed(self):
        """A command the profile misses is a run that stops, so the run's commands are listed here."""
        self.allow = [r.replace("<plugin_root>", "/p").replace("<gates.test>", "make test")
                      .replace("<test_file>", "npm test --") for r in self.allow]
        for command in (
                "printenv HARNESS_UNATTENDED", "date +%s", "gh auth status", "git status --short",
                "git fetch origin development", "git check-ignore -q .claude/worktrees/x",
                'python3 "/p/scripts/issues.py" read 12 --skill feature --require-ready',
                "git branch --list harness/12-x", "git ls-remote --heads origin harness/12-x", "git worktree list",
                "gh issue comment 12 --body-file .claude/worktrees/12-x.plan.md",
                "git worktree add .claude/worktrees/12-x -b harness/12-x origin/development",
                "git branch --show-current", "git diff --name-only origin/development...HEAD", "make test",
                "git log --oneline -5", "git show HEAD --stat", "git rev-parse HEAD", "git add src/a.py",
                "git rm src/old.py", "git mv src/a.py src/b.py",
                "npm test -- src/score.test.ts", "git branch", "git branch -a", "git branch -r", "git branch -vv",
                'git commit -m "feat: x" -m "Refs #12"',
                "git push -u origin harness/12-x", "gh repo view --json defaultBranchRef",
                "gh pr create --base development --title t --body-file pr-body.draft.md", "rm pr-body.draft.md",
                'python3 "/p/scripts/result.py" write /r/.claude/worktrees/12-x/result.draft.json',
                'python3 "/p/scripts/issues.py" stop 12-x', "python3 /p/scripts/issues.py stop 12-x",
                # a small model drops the quotes
                "python3 /p/scripts/issues.py read 12 --skill feature --require-ready",
                "python3 /p/scripts/result.py write /r/.claude/worktrees/12-x/result.draft.json"):
            with self.subTest(command=command):
                self.assertTrue(self.allowed(command), command)
        for command in ("rm src/a.py", "rm pr-body.draft.md src/a.py", "gh issue create --title t --body b",
                        "gh issue edit 12 --add-label agent-ready", "npm install",
                        "git branch new-branch", "git branch -a new-branch", "npm test-all", "npm run build"):
            with self.subTest(refused=command):
                self.assertFalse(self.allowed(command), command)

    def test_the_run_can_read_the_plugins_own_rules(self):
        # the plugin is outside the project, where a read needs a rule
        self.assertIn("Read(/<plugin_root>/**)", self.profile["allow"])

    def test_no_rule_allows_an_interpreter_or_a_whole_tool(self):
        for rule in self.profile["allow"]:
            self.assertNotIn(rule, ("Bash", "Edit", "Write", "Bash(*)", "Bash(gh *)", "Bash(git *)"))
            self.assertFalse(rule.startswith("Bash(python3 *"), rule)


if __name__ == "__main__":
    unittest.main()
