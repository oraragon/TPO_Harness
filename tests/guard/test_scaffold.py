"""scripts/scaffold.py with a fake gh and npm, real git and a local bare remote: no network."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "scaffold.py")

FAKE_GH = """\
#!%(python)s
import json, os, sys
state = os.environ["FAKE_STATE"]
args = sys.argv[1:]
with open(os.path.join(state, "gh.log"), "a") as fh:
    fh.write(" ".join(args) + "\\n")
made = os.path.join(state, "made")
remote = os.environ.get("FAKE_REMOTE", os.path.join(state, "remote.git"))
if args[:2] == ["api", "user"]:
    print("someone")
elif args[:2] == ["repo", "view"]:
    if os.environ.get("FAKE_GH_DOWN"):
        sys.exit("error connecting to api.github.com")
    if not os.path.exists(made):
        sys.exit("GraphQL: Could not resolve to a Repository with the name '%%s'." %% args[2])
    print(json.dumps({"url": remote, "name": "x"}))
elif args[:2] == ["repo", "create"]:
    open(made, "w").close()
    print("https://github.com/" + args[2])
elif args[:2] == ["label", "list"]:
    print("[]")
elif args[:2] == ["label", "create"]:
    pass
else:
    sys.exit("fake gh: unexpected " + " ".join(args))
"""

FAKE_NPM = """\
#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_STATE/npm.log"
case "$*" in
  ci*) mkdir -p node_modules ;;
  test) exit "${FAKE_TEST_EXIT:-0}" ;;
esac
"""


def script(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o755)


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = os.path.realpath(temp.name)
        self.bin, self.state, self.work = (os.path.join(self.tmp, n) for n in ("bin", "state", "work"))
        for folder in (self.bin, self.state, self.work):
            os.mkdir(folder)
        script(os.path.join(self.bin, "gh"), textwrap.dedent(FAKE_GH % {"python": sys.executable}))
        for name in ("npm", "npx", "node"):
            script(os.path.join(self.bin, name), FAKE_NPM)
        with open(os.path.join(self.tmp, "gitconfig"), "w", encoding="utf-8") as fh:
            fh.write('[user]\n\tname = Some Person\n\temail = person@example.invalid\n')
        self.env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], HOME=self.tmp,
                        FAKE_STATE=self.state, GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", os.path.join(self.state, "remote.git")],
                       check=True, env=self.env)
        self.project = os.path.join(self.work, "lab-game-x")

    def scaffold(self, *args, name="lab-game-x", **env):
        done = subprocess.run([sys.executable, SCRIPT, "--stack", "vite-ts-game", "--name", name] + list(args),
                              cwd=self.work, env=dict(self.env, **env), capture_output=True, text=True, timeout=120)
        try:
            return done.returncode, json.loads(done.stdout)
        except ValueError:
            return done.returncode, done.stdout + done.stderr

    def git(self, *args, cwd=None):
        return subprocess.run(["git"] + list(args), cwd=cwd or self.project, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def refs(self):
        return self.git("for-each-ref", "--format=%(refname:short) %(objectname)",
                        cwd=os.path.join(self.state, "remote.git"))

    def calls(self, log="gh.log"):
        path = os.path.join(self.state, log)
        return read(path).splitlines() if os.path.exists(path) else []


class TestScaffold(Case):
    def test_a_new_project(self):
        code, out = self.scaffold()
        self.assertEqual(code, 0, out)
        self.assertTrue(out["ok"])
        self.assertEqual(out["path"], self.project)
        self.assertEqual(out["branches"], {"default": "main", "base": "development"})
        self.assertEqual(out["gates"], {"test": "passed", "typecheck": "passed"})
        self.assertEqual(out["repo_url"], os.path.join(self.state, "remote.git"))
        refs = dict(line.split() for line in self.refs().splitlines())
        self.assertEqual(sorted(refs), ["development", "main"])
        self.assertEqual(refs["main"], refs["development"])
        self.assertEqual(self.git("branch", "--show-current"), "development")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertIn("repo create someone/lab-game-x --private", self.calls())
        labels = [c.split()[2] for c in self.calls() if c.startswith("label create")]
        self.assertEqual(sorted(labels), ["agent-ready", "harness:bug", "harness:feature", "harness:idea", "needs-human"])
        self.assertEqual(self.calls("npm.log"), ["npm ci --no-audit --no-fund", "npm test", "npx tsc --noEmit"])

    def test_the_files(self):
        code, out = self.scaffold("--owner", "an-org")
        self.assertEqual(code, 0, out)
        tracked = self.git("ls-files").splitlines()
        for path in (".harness/config.yaml", ".claude/settings.json", "CLAUDE.md", ".gitignore", "package.json",
                     "package-lock.json", "src/data.ts", "src/main.ts", "tests/game.test.ts"):
            self.assertIn(path, tracked)
        self.assertFalse([p for p in tracked if p.startswith("node_modules")])
        for path in tracked:
            self.assertNotIn("{{", read(self.project, path), path)
        self.assertEqual(json.loads(read(self.project, "package.json"))["name"], "lab-game-x")
        config = read(self.project, ".harness", "config.yaml")
        for line in ("  base_branch: development", "  protected_branches: [main, development]", "  test: npm test",
                     "  typecheck: npx tsc --noEmit", "  max_review_iterations: 4", "  max_minutes: 30",
                     '  author_email: "person@example.invalid"'):
            self.assertIn(line + "\n", config)
        template = json.loads(read(ROOT, "templates", "settings.json"))
        template["permissions"]["deny"].append("Bash(git push * development)")
        self.assertEqual(json.loads(read(self.project, ".claude", "settings.json")), template)
        self.assertIn(".claude/worktrees/\n", read(self.project, ".gitignore"))
        claude = read(self.project, "CLAUDE.md")
        self.assertIn("## TPO Harness", claude)
        self.assertNotIn("<!--", claude)
        self.assertIn("repo create an-org/lab-game-x --private", self.calls())
        self.assertFalse(os.path.exists(os.path.join(self.project, ".claude", "settings.unattended.json")))

    def test_the_config_has_the_keys_of_the_contract(self):
        def keys(text):
            found, parent = set(), ""
            for line in text.splitlines():
                name = line.split(":")[0]
                if ":" not in line or line.lstrip().startswith(("#", "-")):
                    continue
                parent = name if not line.startswith(" ") else parent
                found.add(name if not line.startswith(" ") else "%s.%s" % (parent, name.strip()))
            return found

        self.scaffold()
        contract = keys(read(ROOT, "templates", "harness.config.yaml"))
        made = keys(read(self.project, ".harness", "config.yaml"))
        optional = {"gates.lint", "gates.build"}
        self.assertEqual(contract - optional - made, set())
        self.assertEqual(made - contract - {"gates.typecheck", "test_file", "run"}, set())

    def test_headless_profile(self):
        code, out = self.scaffold("--headless-profile")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["headless_profile"])
        self.assertNotIn("ask", json.loads(read(self.project, ".claude", "settings.json"))["permissions"])
        text = read(self.project, ".claude", "settings.unattended.json")
        self.assertNotIn("<", text)
        allow = json.loads(text)["permissions"]["allow"]
        for rule in ("Bash(git push -u origin harness/*)", "Bash(npm test)", "Bash(npx tsc --noEmit)",
                     "Bash(npm test -- *)", "Read(/%s/**)" % ROOT,
                     'Bash(python3 "%s/scripts/result.py" write *)' % ROOT):
            self.assertIn(rule, allow)
        self.assertIn("Bash(git commit -m *)", allow)
        env = json.loads(text)["env"]
        self.assertEqual(env["GIT_COMMITTER_EMAIL"], "person@example.invalid")
        self.assertEqual(env["GIT_AUTHOR_NAME"], env["GIT_COMMITTER_NAME"])
        self.assertNotIn(".claude/settings.unattended.json", self.git("ls-files"))
        settings = json.loads(read(self.project, ".claude", "settings.json"))["permissions"]
        self.assertEqual(json.loads(text)["permissions"]["deny"], settings["deny"])

    def guard(self, command):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": self.project,
                   "permission_mode": "default"}
        env = dict(self.env, CLAUDE_PROJECT_DIR=self.project)
        done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "guard.py")],
                              input=json.dumps(payload), env=env, capture_output=True, text=True, check=True)
        return json.loads(done.stdout or "{}").get("hookSpecificOutput", {}).get("permissionDecision", "allow")

    def test_the_guard_refuses_direct_work_on_development(self):
        self.scaffold()
        self.assertEqual(self.git("branch", "--show-current"), "development")
        for command in ("git commit -m x", "git merge main", "git push origin development",
                        "git push origin harness/x:development"):
            with self.subTest(command=command):
                self.assertEqual(self.guard(command), "deny")


class TestFailures(Case):
    def nothing_was_made(self, out):
        self.assertFalse(out["ok"])
        self.assertFalse(out["repo_created"])
        self.assertFalse(os.path.exists(self.project))
        self.assertEqual(self.refs(), "")
        self.assertFalse([c for c in self.calls() if c.startswith("repo create")])

    def test_twice_with_the_same_name(self):
        self.scaffold()
        refs, created = self.refs(), len(self.calls())
        head = self.git("rev-parse", "HEAD")
        code, out = self.scaffold()
        self.assertEqual((code, out["ok"], out["repo_created"]), (1, False, False), out)
        self.assertIn("already exists", out["error"])
        self.assertEqual(self.refs(), refs)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertFalse([c for c in self.calls()[created:] if " create" in c])

    def test_the_repository_exists_on_github(self):
        open(os.path.join(self.state, "made"), "w").close()
        code, out = self.scaffold()
        self.assertEqual(code, 1)
        self.assertIn("already exists", out["error"])
        self.nothing_was_made(out)

    def test_github_cannot_be_asked(self):
        code, out = self.scaffold(FAKE_GH_DOWN="1")
        self.assertEqual(code, 1)
        self.nothing_was_made(out)

    def test_a_red_gate_publishes_nothing(self):
        code, out = self.scaffold(FAKE_TEST_EXIT="1")
        self.assertEqual(code, 1)
        self.assertEqual(out["gates"], {"test": "failed"})
        self.nothing_was_made(out)

    def test_a_failure_after_the_repository_exists_is_reported(self):
        code, out = self.scaffold(FAKE_REMOTE=os.path.join(self.tmp, "nowhere.git"))
        self.assertEqual(code, 1)
        self.assertEqual((out["ok"], out["repo_created"]), (False, True), out)
        self.assertEqual(out["repo"], "someone/lab-game-x")
        self.assertTrue(os.path.isdir(self.project))

    def test_not_inside_another_repository(self):
        subprocess.run(["git", "init", "-q", self.work], check=True, env=self.env)
        code, out = self.scaffold()
        self.assertEqual(code, 1)
        self.nothing_was_made(out)

    def test_bad_name(self):
        for name in ("../x", "Has Space", "-x", "UPPER"):
            with self.subTest(name=name):
                code, _ = self.scaffold(name=name)
                self.assertEqual(code, 2)
        self.assertEqual(self.calls(), [])


class TestList(Case):
    def test_list_names_every_stack_and_changes_nothing(self):
        done = subprocess.run([sys.executable, SCRIPT, "--list"], cwd=self.work, env=self.env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        stacks = json.loads(done.stdout)
        self.assertEqual([s["stack"] for s in stacks], sorted(os.listdir(os.path.join(ROOT, "templates", "stacks"))))
        for stack in stacks:
            self.assertTrue(stack["description"], stack["stack"])
            self.assertIn("test", stack["gates"])
        self.assertEqual(os.listdir(self.work), [])
        self.assertEqual(self.calls(), [])

    def test_without_list_stack_and_name_are_required(self):
        done = subprocess.run([sys.executable, SCRIPT, "--name", "x"], cwd=self.work, env=self.env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
