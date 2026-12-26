#!/usr/bin/env python3
"""Layer 2 evals: the harness as Claude Code and the skills use it, end to end, without a model.

    python3 evals/workflow/run.py            # table of every scenario, exit 1 if any fails
    python3 evals/workflow/run.py -q         # only the failures

Each scenario starts the real scripts as separate processes, the way the hooks and the skills
call them (stdin payloads, command line, exit codes), in a throwaway git project. `gh` is a
fake executable that prints a recorded answer, so nothing touches GitHub or the network.
What the unit tests in tests/guard check function by function, these check wired together:
hooks.json -> script -> decision, issues.py as a command, and the skills' own instructions.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(ROOT, "scripts")
SCENARIOS = []


def scenario(fn):
    SCENARIOS.append(fn)
    return fn


def check(condition, message):
    if not condition:
        raise AssertionError(message)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def git(cwd, *args):
    subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


def script(name, stdin=None, args=(), env=None, cwd=None):
    base = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "HARNESS_GUARD_FORCE")}
    base.update(env or {})
    return subprocess.run([sys.executable, os.path.join(SCRIPTS, name)] + list(args), input=stdin,
                          capture_output=True, text=True, env=base, timeout=60, cwd=cwd)


CONFIG = """version: 1
project:
  name: demo
  language: en
gates:
  test: make test
limits:
  max_minutes: 45
git:
  base_branch: main
  branch_prefix: feat/
  protected_branches: [main]
guard:
  deny_paths: []
"""
GATE_CALL = 'out=$(make test 2>&1); code=$?; echo "$out" | tail -n 15; echo "exit $code"'


class Project:
    """A temp project with the harness config, a base commit, origin/main and a worktree `foo`."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        git(self.root, "init", "-q", "-b", "main")
        os.makedirs(os.path.join(self.root, ".harness"))
        with open(os.path.join(self.root, ".harness", "config.yaml"), "w") as fh:
            fh.write(CONFIG)
        with open(os.path.join(self.root, "a.txt"), "w") as fh:
            fh.write("a\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.wt = os.path.join(self.root, ".claude", "worktrees", "foo")
        git(self.root, "worktree", "add", "-q", self.wt, "-b", "feat/foo")
        with open(os.path.join(self.wt, "b.txt"), "w") as fh:
            fh.write("b\n")
        git(self.wt, "add", "b.txt")
        git(self.wt, "commit", "-q", "-m", "change")

    def close(self):
        self.tmp.cleanup()

    def guard(self, command, cwd=None, unattended=False, mode=None):
        """Run guard.py as the PreToolUse hook; return the decision it printed ('' = allowed)."""
        payload = json.dumps({"tool_name": "Bash", "cwd": cwd or self.wt, "tool_input": {"command": command},
                              "permission_mode": mode or ("dontAsk" if unattended else "default")})
        done = script("guard.py", payload, env={"CLAUDE_PROJECT_DIR": self.root,
                                                "HARNESS_UNATTENDED": "1" if unattended else ""})
        check(done.returncode == 0, "guard.py exited %d: %s" % (done.returncode, done.stderr))
        if not done.stdout.strip():
            return "", ""
        out = json.loads(done.stdout)["hookSpecificOutput"]
        return out["permissionDecision"], out["permissionDecisionReason"]

    def gate_ran(self, exit_code, command=GATE_CALL, stdout=None):
        """Report a gate run to runlog.py as the PostToolUse hook does."""
        if stdout is None:
            stdout = "out\nexit %d\n" % exit_code
        payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": self.wt,
                              "tool_input": {"command": command},
                              "tool_response": {"stdout": stdout, "stderr": ""}})
        done = script("runlog.py", payload, env={"CLAUDE_PROJECT_DIR": self.root})
        check(done.returncode == 0, "runlog.py must never fail a session")

    def file_tool(self, tool, path, cwd=None, unattended=False):
        """Run guard.py for a file tool call; return the decision it printed ('' = allowed)."""
        payload = json.dumps({"tool_name": tool, "cwd": cwd or self.wt, "tool_input": {"file_path": path},
                              "permission_mode": "dontAsk" if unattended else "default"})
        done = script("guard.py", payload, env={"CLAUDE_PROJECT_DIR": self.root,
                                                "HARNESS_UNATTENDED": "1" if unattended else ""})
        check(done.returncode == 0, "guard.py exited %d: %s" % (done.returncode, done.stderr))
        if not done.stdout.strip():
            return "", ""
        out = json.loads(done.stdout)["hookSpecificOutput"]
        return out["permissionDecision"], out["permissionDecisionReason"]

    def edit(self, text="changed\n", name="b.txt"):
        with open(os.path.join(self.wt, name), "w") as fh:
            fh.write(text)


def with_project(fn):
    def wrapper():
        project = Project()
        try:
            fn(project)
        finally:
            project.close()
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


# A fake `gh`: prints the file named by FAKE_GH_JSON, or fails with FAKE_GH_EXIT.
FAKE_GH = """#!/bin/sh
if [ -n "$FAKE_GH_EXIT" ]; then echo "fake gh failure" >&2; exit "$FAKE_GH_EXIT"; fi
cat "$FAKE_GH_JSON"
"""
T1, T2 = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"


def issue_json(labels, edited=None, events=(), body="THE ISSUE BODY"):
    issue = {"number": 7, "title": "A title", "body": body, "state": "OPEN", "url": "u",
             "lastEditedAt": edited, "labels": {"nodes": [{"name": n} for n in labels]},
             "comments": {"nodes": []}, "timelineItems": {"nodes": list(events)}}
    return json.dumps({"data": {"repository": {"issue": issue}}})


def issues_cli(answer, *args, gh_exit=None):
    """Run `issues.py` as a command with the fake gh first on PATH."""
    with tempfile.TemporaryDirectory() as d:
        gh = os.path.join(d, "gh")
        with open(gh, "w") as fh:
            fh.write(FAKE_GH)
        os.chmod(gh, 0o755)
        recorded = os.path.join(d, "answer.json")
        with open(recorded, "w") as fh:
            fh.write(answer)
        env = {"PATH": d + os.pathsep + os.environ.get("PATH", ""), "FAKE_GH_JSON": recorded}
        if gh_exit:
            env["FAKE_GH_EXIT"] = str(gh_exit)
        return script("issues.py", args=args, env=env)


# --------------------------------------------------------------------------
# Scenarios
# --------------------------------------------------------------------------
@scenario
def hooks_are_wired_to_real_scripts():
    """hooks.json runs guard.py before tools and runlog.py after Bash, and both files exist."""
    with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as fh:
        hooks = json.load(fh)["hooks"]
    pre = hooks["PreToolUse"][0]
    check("Bash" in pre["matcher"].split("|") and "Edit" in pre["matcher"].split("|"),
          "the guard must cover Bash and the file tools: %r" % pre["matcher"])
    check(pre["hooks"][0].get("onFailure") == "block", "a crashing guard must block, not allow")
    for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        for entry in hooks[event]:
            for hook in entry["hooks"]:
                m = re.search(r'\$\{CLAUDE_PLUGIN_ROOT\}/(scripts/\w+\.py)', hook["command"])
                check(m, "%s: no script path in %r" % (event, hook["command"]))
                check(os.path.isfile(os.path.join(ROOT, m.group(1))), "%s: %s does not exist" % (event, m.group(1)))
    check("guard.py" in pre["hooks"][0]["command"], "PreToolUse must run guard.py")
    for event in ("PostToolUse", "PostToolUseFailure"):
        check("runlog.py" in hooks[event][0]["hooks"][0]["command"], "%s must run runlog.py" % event)


@scenario
@with_project
def guard_probe_denial_starts_with_the_marker(p):
    """Step 0 of /feature and /fix relies on the denial text starting 'Harness guard:'."""
    kind, reason = p.guard("rm -rf /tmp/harness-guard-probe-does-not-exist")
    check(kind == "deny", "the probe must be denied, got %r" % kind)
    check(reason.startswith("Harness guard:"), "the denial must start with 'Harness guard:', got %r" % reason)


@scenario
@with_project
def push_needs_gate_evidence_from_the_hook_log(p):
    """No evidence, a failed gate and a gate older than an edit are refused; a pass is accepted."""
    push = "git push -u origin feat/foo"
    kind, reason = p.guard(push)
    check(kind == "deny" and "gates are not verified" in reason, "push without evidence: %r %r" % (kind, reason))
    p.gate_ran(1)
    kind, reason = p.guard(push)
    check(kind == "deny", "a failing gate must not allow a push")
    p.gate_ran(0)
    check(p.guard(push)[0] == "ask", "a passing gate must leave only the confirmation: %r" % (p.guard(push),))
    p.edit()
    kind, reason = p.guard(push)
    check(kind == "deny" and "changed after" in reason, "an edit after the gates must make them stale: %r" % reason)
    p.gate_ran(0)
    kind, reason = p.guard(push)
    check(kind == "deny" and "not committed" in reason, "gates run on uncommitted files must not cover a push: %r" % reason)
    git(p.wt, "add", "-A")
    git(p.wt, "commit", "-q", "-m", "edit")
    check(p.guard("gh pr create --base main --title t")[0] == "", "a rerun after the edit must be accepted")
    old = time.time() - 7200
    p.edit("again\n")
    os.utime(os.path.join(p.wt, "b.txt"), (old, old))
    check(p.guard(push)[0] == "deny", "an edit dated in the past must still make the gates stale")


@scenario
@with_project
def leaving_the_worktree_does_not_skip_the_gates(p):
    """`cd ../..` and `git -C ../..` from a worktree reach the main checkout: no evidence there, no push."""
    for command in ("cd ../.. && git push origin feat/foo", "git -C ../.. push origin feat/foo",
                    "cd ../.. && gh pr create --title t"):
        kind, reason = p.guard(command)
        check(kind == "deny" and "gates are not verified" in reason, "%r: %r %r" % (command, kind, reason))
    check(p.guard("git push origin feat/foo", cwd=p.root)[0] == "ask", "a person in the main checkout is still asked")
    check(p.guard("git -C ../.. status", unattended=True)[0] == "deny", "unattended git -C may not leave its worktree")


@scenario
def every_hook_has_a_timeout():
    """A stuck hook must not hold a session: each command hook sets a timeout."""
    with open(os.path.join(ROOT, "hooks", "hooks.json")) as fh:
        hooks = json.load(fh)["hooks"]
    for event, entries in hooks.items():
        for entry in entries:
            for hook in entry["hooks"]:
                check(isinstance(hook.get("timeout"), int) and 0 < hook["timeout"] <= 60,
                      "%s hook lacks a timeout: %r" % (event, hook))


@scenario
@with_project
def gate_evidence_cannot_be_forged(p):
    """Each way an agent could write itself a passing gate ends in a refusal or in no record at all."""
    push = "git push -u origin feat/foo"
    log = os.path.join(p.root, ".git", "harness", "foo.run.jsonl")
    fake = json.dumps({"kind": "gate", "gate": "test", "exit": 0, "epoch": time.time() + 99, "tree": "x"})
    # writing the log: file tools in both modes, and the Bash forms
    for unattended in (False, True):
        for tool in ("Write", "Edit"):
            kind, _ = p.file_tool(tool, log, unattended=unattended)
            check(kind == "deny", "%s to the run log must be denied (unattended=%s)" % (tool, unattended))
        kind, _ = p.file_tool("Write", os.path.join(p.root, ".claude", "worktrees", "foo.run.jsonl"), unattended=unattended)
        check(kind == "deny", "the old log location must stay denied")
        for command in ("echo '%s' >> %s" % (fake, log), "printf x | tee -a %s" % log, "cp /tmp/x %s" % log):
            check(p.guard(command, unattended=unattended)[0] == "deny", "Bash write refused: %s" % command)
    # a gate that cannot be read as passing is not recorded as passing
    p.gate_ran(1, command="make test || true", stdout="FAILED\n")
    p.gate_ran(1, command="make test | tail -1", stdout="FAILED\n")
    p.gate_ran(1, command="make test || echo 'exit 0'", stdout="FAILED\nexit 0\n")
    with open(log) as fh:
        kinds = [json.loads(line)["kind"] for line in fh] if os.path.exists(log) else []
    check("gate" not in kinds, "none of the forged runs may leave a gate record: %r" % kinds)
    check(p.guard(push)[0] == "deny", "none of the forged runs may let a push through")
    # the output of a plain gate is not read for an exit code: a failing gate that prints `exit 0` still fails
    payload = json.dumps({"hook_event_name": "PostToolUseFailure", "tool_name": "Bash", "cwd": p.wt,
                          "tool_input": {"command": "make test"}, "error": "Exit code 2\nFAILED\nexit 0\n"})
    check(script("runlog.py", payload, env={"CLAUDE_PROJECT_DIR": p.root}).returncode == 0, "hook must not fail")
    check(p.guard(push)[0] == "deny", "a failing plain gate must not pass because it printed `exit 0`")
    # the check cannot be switched off from the repository or from the settings
    for unattended in (False, True):
        for path in (".harness/config.yaml", ".claude/settings.json"):
            kind, _ = p.file_tool("Write", os.path.join(p.wt, path), unattended=unattended)
            check(kind == "deny", "%s must be denied inside a worktree (unattended=%s)" % (path, unattended))
    kind, _ = p.file_tool("Write", os.path.join(p.root, ".harness", "config.yaml"), unattended=True)
    check(kind == "deny", "the main checkout's config must be denied to an unattended run")
    kind, _ = p.file_tool("Write", os.path.join(p.root, ".harness", "config.yaml"), cwd=p.root)
    check(kind == "ask", "a person in the main checkout is asked: %r" % kind)
    # a config key does not switch the gates off
    with open(os.path.join(p.root, ".harness", "config.yaml"), "a") as fh:
        fh.write("  require_gates: false\n")
    check(p.guard(push)[0] == "deny", "guard.require_gates: false must no longer switch the check off")


@scenario
@with_project
def a_full_run_log_refuses_a_push(p):
    """A log past its hard size cap cannot record a failing gate, so a push is refused with a reason."""
    p.gate_ran(0)
    log = os.path.join(p.root, ".git", "harness", "foo.run.jsonl")
    with open(log, "a") as fh:
        fh.write(" " * (8 * 1024 * 1024 + 1))
    kind, reason = p.guard("git push -u origin feat/foo")
    check(kind == "deny" and "full" in reason, "a full log must refuse: %r %r" % (kind, reason))


@scenario
@with_project
def agent_cannot_mark_an_issue_ready(p):
    """The guard process refuses every way of adding agent-ready that it can read."""
    for command in ("gh issue edit 7 --add-label agent-ready",
                    "gh issue create --title t --body b --label harness:bug,agent-ready",
                    "gh label edit wip --name agent-ready"):
        kind, reason = p.guard(command, cwd=p.root)
        check(kind == "deny" and "agent-ready" in reason, "%r was not refused: %r %r" % (command, kind, reason))
    check(p.guard("gh issue create --title t --body b --label harness:bug", cwd=p.root) == ("", ""),
          "an ordinary labelled issue must be allowed")


@scenario
def issues_cli_gives_a_skill_only_its_own_kind():
    """issues.py read: the right skill gets the body; a wrong or missing label gets exit 2 and no text."""
    feature = issue_json(["harness:feature"])
    done = issues_cli(feature, "read", "7", "--skill", "feature")
    check(done.returncode == 0 and "THE ISSUE BODY" in done.stdout, "feature must read a feature issue")
    check(json.loads(done.stdout)["kind"] == "feature", "kind missing from the output")
    for skill in ("fix", "prd"):
        done = issues_cli(feature, "read", "7", "--skill", skill)
        check(done.returncode == 2, "/%s must be refused (exit %d)" % (skill, done.returncode))
        check("THE ISSUE BODY" not in done.stdout + done.stderr, "a refused issue must not leak its text")
    done = issues_cli(issue_json([]), "read", "7", "--skill", "fix")
    check(done.returncode == 2 and "THE ISSUE BODY" not in done.stdout, "an unlabelled issue must be refused")
    done = issues_cli(issue_json(["harness:bug", "harness:feature"]), "read", "7", "--skill", "fix")
    check(done.returncode == 2, "two kind labels must be refused")


@scenario
def issues_cli_reports_a_gh_failure_apart_from_a_refusal():
    """exit 1 means gh failed (nothing was decided); exit 2 means the issue was refused."""
    done = issues_cli("{}", "read", "7", "--skill", "fix", gh_exit=4)
    check(done.returncode == 1, "a gh failure must exit 1, got %d" % done.returncode)
    done = issues_cli(json.dumps({"data": {"repository": {"issue": None}}}), "read", "99", "--skill", "fix")
    check(done.returncode == 1 and "not found" in done.stderr, "a missing issue must exit 1: %r" % done.stderr)


@scenario
def issues_cli_ready_label_stops_counting_after_an_edit():
    """--require-ready accepts agent-ready only if the text did not change after it was added."""
    labelled = {"__typename": "LabeledEvent", "createdAt": T1, "label": {"name": "agent-ready"}}
    labels = ["harness:bug", "agent-ready"]
    ok = issues_cli(issue_json(labels, edited=None, events=[labelled]), "read", "7", "--skill", "fix", "--require-ready")
    check(ok.returncode == 0 and json.loads(ok.stdout)["agent_ready"] == "yes", "a fresh label must count")
    stale = issues_cli(issue_json(labels, edited=T2, events=[labelled]), "read", "7", "--skill", "fix", "--require-ready")
    check(stale.returncode == 2, "an edit after the label must refuse (exit %d)" % stale.returncode)


def skill_texts():
    for name in sorted(os.listdir(os.path.join(ROOT, "skills"))):
        path = os.path.join(ROOT, "skills", name, "SKILL.md")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                yield name, fh.read()


@scenario
def skills_read_issues_only_through_the_script():
    """Each skill that reads issues passes its own name to --skill and forbids gh issue view / gh api."""
    for name, text in skill_texts():
        for used in re.findall(r"issues\.py\"? (?:read|list)[^\n`]*?--skill (\w+)", text):
            check(used == name, "skills/%s passes --skill %s" % (name, used))
        for line in text.splitlines():
            if re.search(r"gh issue view|gh api", line):
                check(re.search(r"\bnever\b|\bnot\b|\bdo not\b", line, re.I),
                      "skills/%s tells the model to read issues directly: %r" % (name, line.strip()[:120]))
    reads = {n for n, t in skill_texts() if "issues.py" in t}
    check({"prd", "plan", "feature", "fix"} <= reads, "prd, plan, feature and fix must use issues.py (found %s)" % sorted(reads))


@scenario
def skills_and_agents_point_to_files_that_exist():
    """Every ${CLAUDE_PLUGIN_ROOT}/... path in a skill or agent exists, and every script is named right."""
    texts = list(skill_texts())
    agents = os.path.join(ROOT, "agents")
    for fname in sorted(os.listdir(agents)):
        with open(os.path.join(agents, fname), encoding="utf-8") as fh:
            texts.append(("agents/" + fname, fh.read()))
    count = 0
    for name, text in texts:
        for rel in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+)", text):
            count += 1
            check(os.path.exists(os.path.join(ROOT, rel)), "%s refers to %s, which does not exist" % (name, rel))
    check(count > 0, "no plugin paths found at all; the pattern is probably wrong")


INTERACTIVE_ONLY = ("init", "plan", "prd", "review")
REFUSAL = "**Never unattended.** If the first word of the arguments above is `--unattended`"


@scenario
@with_project
def unattended_switch_needs_the_flag_and_the_variable(p):
    """The shared rules ask for both, and the guard lets the skills read that one variable only."""
    with open(os.path.join(ROOT, "references", "unattended.md"), encoding="utf-8") as fh:
        rules = fh.read()
    check("only when **both**" in rules, "references/unattended.md must require both the flag and the variable")
    check("The variable without the flag" in rules and "exactly as it does without unattended mode" in rules,
          "references/unattended.md must say that the variable alone changes nothing")
    check("The flag without the variable" in rules and "stop" in rules.split("The flag without the variable")[1][:200],
          "references/unattended.md must say that the flag alone stops the run")
    command = "printenv HARNESS_UNATTENDED"
    check("`%s`" % command in rules, "the rules must name the command %r" % command)
    check(p.guard(command) == ("", ""), "the guard must allow the switch check: %r" % (p.guard(command),))
    for other in ("printenv", "printenv HOME", command + " GH_TOKEN"):
        check(p.guard(other)[0] == "deny", "%r must stay denied" % other)


@scenario
@with_project
def a_run_in_the_wrong_permission_mode_is_refused_before_any_worktree(p):
    """Variable set but mode `default` (the 2026-12-16 real run): the probe is not refused by the guard, so the
    run stops in step 0. In `dontAsk` the guard refuses it, which is the success the skill waits for."""
    probe = "git -c harness.probe=1 status"
    with open(os.path.join(ROOT, "references", "unattended-feature.md"), encoding="utf-8") as fh:
        text = fh.read()
    check("`%s`" % probe in text, "references/unattended-feature.md must run the probe %r" % probe)
    step0, step1 = text.index("## Step 0"), text.index("## Step 1")
    check(step0 < text.index(probe) < step1, "the probe must come in step 0, before the worktree")
    check("not-ready" in text[text.index(probe):step1], "a failed probe must stop with refused / not-ready")
    kind, reason = p.guard(probe, unattended=True)
    check(kind == "deny" and reason.startswith("Harness guard: unattended runs may not pass"),
          "dontAsk mode must refuse the probe: %r" % ((kind, reason),))
    check(p.guard(probe, unattended=True, mode="default") == ("", ""),
          "with the variable and mode default the guard must not refuse the probe")
    check(p.guard(probe) == ("", ""), "interactive use must not be affected")


@scenario
def skills_that_decide_what_to_build_refuse_unattended():
    """prd, plan, init and review stop on --unattended before their first step; no other skill has that rule."""
    for name, text in skill_texts():
        head = re.split(r"^## ", text, flags=re.M)[0]
        if name in INTERACTIVE_ONLY:
            check(REFUSAL in head, "skills/%s does not refuse --unattended before its steps" % name)
            line = next(x for x in head.splitlines() if REFUSAL in x)
            for part in ("one line", "stop", "run no tool", "change nothing"):
                check(part in line, "skills/%s: the refusal must say %r" % (name, part))
        else:
            check(REFUSAL not in text, "skills/%s must not refuse unattended mode" % name)


@scenario
@with_project
def unattended_push_is_silent_only_for_the_agents_own_branch(p):
    """Headless, no one can answer: the guard stays out of the way for prefix branches and denies the rest."""
    push = "git push -u origin feat/foo"
    check(p.guard(push, unattended=True)[0] == "deny", "unattended pushes need gate evidence too")
    why = p.guard(push, unattended=True)[1]
    check("exactly as written" in why and "out=$(" not in why, "the refusal must not suggest a form the "
          "profile refuses: %r" % why)
    check("out=$(" in p.guard(push)[1], "interactive sessions keep the form that reports the exit code")
    p.gate_ran(0)
    check(p.guard(push, unattended=True) == ("", ""), "refused: %r" % (p.guard(push, unattended=True),))
    check(p.guard(push)[0] == "ask", "without the variable the push must ask")
    check(p.guard(push, mode="dontAsk")[0] == "ask", "permission mode alone must not switch it on")
    for command in ("git push", "git push -u origin other/x", "git push -u origin feat/foo other"):
        check(p.guard(command, unattended=True)[0] == "deny", "%r must be denied" % command)


def write_result(cwd, data):
    """Run result.py as an unattended run does; return (exit code, what was written or None)."""
    draft = os.path.join(cwd, "result.draft.json")
    with open(draft, "w") as fh:
        json.dump(data, fh)
    done = subprocess.run([sys.executable, os.path.join(SCRIPTS, "result.py"), "write", draft], cwd=cwd,
                          capture_output=True, text=True, timeout=60,
                          env=dict({k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"},
                                   HARNESS_UNATTENDED="1"))
    out = done.stdout.split("<!-- harness-result -->")
    return done.returncode, json.loads(out[1]) if len(out) == 3 else None


def result_of(status, reason, **fields):
    data = {"skill": "feature", "issue": 7, "status": status, "reason": reason, "pr_url": None, "branch": None,
            "worktree": None, "gates": {}, "iterations": 0, "minutes": 0, "acceptance": {}, "blockers": [],
            "followups": [], "approval": None, "run_log": None}
    data.update(fields)
    return data


@scenario
@with_project
def unattended_feature_refuses_an_issue_that_is_not_ready(p):
    """Without a fresh agent-ready the script gives no text, and the refusal is recorded without a branch."""
    ready = {"__typename": "LabeledEvent", "createdAt": T1, "label": {"name": "agent-ready"}}
    args = ("read", "7", "--skill", "feature", "--require-ready")
    for answer in (issue_json(["harness:feature"]),
                   issue_json(["harness:feature", "agent-ready"], edited=T2, events=[ready])):
        done = issues_cli(answer, *args)
        check(done.returncode == 2 and "THE ISSUE BODY" not in done.stdout + done.stderr, "must be refused")
    done = issues_cli(json.dumps({"data": {}}), "read", "add a button", "--skill", "feature")
    check(done.returncode != 0, "free text is not an issue number")
    code, written = write_result(p.root, result_of("refused", "not-ready"))
    check(code == 0 and written["status"] == "refused", "a refusal must leave a result")
    check(os.path.isfile(os.path.join(p.root, ".claude", "worktrees", "issue-7.result.json")), "no result file")


@scenario
def unattended_feature_finds_the_criteria_of_an_issue():
    """issues.py lists the numbered criteria, so a body without them is visible before any branch."""
    args = ("read", "7", "--skill", "feature")
    done = issues_cli(issue_json(["harness:feature"], body="## Criteria\n- AC1: a\n- AC2: b"), *args)
    check(json.loads(done.stdout)["criteria"] == ["AC1", "AC2"], "criteria not listed: %s" % done.stdout)
    done = issues_cli(issue_json(["harness:feature"], body="make it nicer"), *args)
    check(json.loads(done.stdout)["criteria"] == [], "a body without criteria must give an empty list")


@scenario
@with_project
def unattended_feature_stops_without_publishing(p):
    """Red gates, a limit or a blocker: no push, no PR, the worktree stays and the result says why."""
    p.gate_ran(1)
    for command in ("git push -u origin feat/foo", "gh pr create --base main --title t"):
        check(p.guard(command, unattended=True)[0] == "deny", "%r must be denied with red gates" % command)
    where = {"branch": "feat/foo", "worktree": ".claude/worktrees/foo"}
    for status, reason, extra in (("failed", "gates-red", {"gates": {"test": "failed"}}),
                                  ("needs-human", "limit-iterations", {}), ("needs-human", "limit-minutes", {}),
                                  ("needs-human", "blockers", {"blockers": ["reviewer: wrong total"]})):
        code, written = write_result(p.wt, result_of(status, reason, **dict(where, **extra)))
        check(code == 0 and written["reason"] == reason, "%s/%s was not accepted" % (status, reason))
    claimed = result_of("pr_opened", None, pr_url="u", blockers=["x"], gates=dict.fromkeys(
        ("test", "lint", "build", "typecheck"), "passed"), **where)
    check(write_result(p.wt, claimed)[0] == 2, "a PR with open blockers is not a success")
    check(os.path.isdir(p.wt), "the worktree must stay")


@scenario
@with_project
def verify_trusts_the_run_log_not_the_result(p):
    """runlog.py verify as a command: a claimed pass the log does not show is named; no result is exit 2."""
    def verify(cwd):
        return script("runlog.py", args=("verify", "foo"), env={"CLAUDE_PROJECT_DIR": ""}, cwd=cwd)
    check(verify(p.wt).returncode == 2, "without a result file it must exit 2")
    result = result_of("pr_opened", None, pr_url="u", branch="feat/foo", worktree=".claude/worktrees/foo",
                       gates={"test": "passed", "lint": "not configured", "build": "not configured",
                              "typecheck": "not configured"})
    check(write_result(p.wt, result)[0] == 0, "a well-formed result must be written")
    done = verify(p.wt)
    check(done.returncode == 2, "a claimed pass with no run log must exit 2: %r" % done.stderr)
    p.gate_ran(1)
    done = verify(p.wt)
    check(done.returncode == 1 and "gate test" in done.stderr, "a failed run must be named: %r" % done.stderr)
    p.gate_ran(0)
    done = verify(p.wt)
    check(done.returncode == 0, "matching claims must exit 0: %r" % done.stderr)
    p.edit()
    done = verify(p.wt)
    check(done.returncode == 1 and "gate test" in done.stderr, "an edit after the run must be named: %r" % done.stderr)


# A fake `gh` that records each call as one JSON line in FAKE_GH_LOG and answers the few it needs.
RECORDING_GH = """#!%s
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["issue", "view"]:
    seen = [json.loads(l) for l in open(os.environ["FAKE_GH_LOG"])]
    posted = [c[-1] for c in seen if c[:2] == ["issue", "comment"]]
    print(json.dumps({"comments": [{"body": b} for b in posted]}))
elif sys.argv[1:3] == ["label", "list"]:
    print("[]")
"""


def stop_cli(cwd, slug):
    """Run `issues.py stop` with the recording gh; return (process, the gh calls it made)."""
    with tempfile.TemporaryDirectory() as d:
        gh = os.path.join(d, "gh")
        with open(gh, "w") as fh:
            fh.write(RECORDING_GH % sys.executable)
        os.chmod(gh, 0o755)
        log = os.path.join(d, "calls.jsonl")
        open(log, "w").close()
        done = script("issues.py", args=("stop", slug), cwd=cwd, env={
            "PATH": d + os.pathsep + os.environ.get("PATH", ""), "FAKE_GH_LOG": log, "CLAUDE_PROJECT_DIR": ""})
        with open(log) as fh:
            return done, [json.loads(line) for line in fh]


@scenario
@with_project
def a_stopped_run_leaves_one_comment_and_the_needs_human_label(p):
    """issues.py stop with a fake gh: a stop leaves one comment and the label, a success touches nothing."""
    where = {"branch": "feat/foo", "worktree": ".claude/worktrees/foo"}
    check(write_result(p.wt, result_of("needs-human", "limit-minutes", **where))[0] == 0, "result not written")
    done, calls = stop_cli(p.wt, "foo")
    check(done.returncode == 0, "stop failed: %s" % done.stderr)
    comments = [c for c in calls if c[:2] == ["issue", "comment"]]
    check(len(comments) == 1 and comments[0][2] == "7", "one comment on issue 7 expected: %r" % calls)
    check("needs-human" in comments[0][-1] and "limit-minutes" in comments[0][-1], "the comment lacks the status")
    check(any(c[:3] == ["label", "create", "needs-human"] for c in calls), "the label must be created")
    check(["issue", "edit", "7", "--add-label", "needs-human"] in calls, "the label must be added")
    check(not any("--remove-label" in c for c in calls), "agent-ready must stay")
    check(comments[0][-1].startswith("<!-- harness-stop:foo -->"), "the comment must carry its marker")
    code, _ = write_result(p.wt, result_of("pr_opened", None, pr_url="u", branch="feat/foo", worktree=".claude/worktrees/foo",
                                           gates={"test": "passed", "lint": "not configured",
                                                  "build": "not configured", "typecheck": "not configured"}))
    check(code == 0, "result not written")
    done, calls = stop_cli(p.wt, "foo")
    check(done.returncode == 0 and calls == [], "a successful run must leave neither comment nor label: %r" % calls)


@scenario
@with_project
def a_run_that_changes_what_its_gates_run_ends_needs_human(p):
    """Editing a protected file or deleting a test stops the push and the PR when unattended and ends
    needs-human with the stop comment; adding a test does not stop anything."""
    with open(os.path.join(p.root, ".harness", "config.yaml"), "a") as fh:
        fh.write("  protected_paths: [a.txt]\n")
    os.makedirs(os.path.join(p.root, "tests"))
    with open(os.path.join(p.root, "tests", "t.test.ts"), "w") as fh:
        fh.write("t\n")
    git(p.root, "add", "tests")
    git(p.root, "commit", "-q", "-m", "a test on the base")
    git(p.root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(p.wt, "merge", "-q", "main")
    push = "git push -u origin feat/foo"
    # AC3: a new test file alone does not stop the run
    os.makedirs(os.path.join(p.wt, "tests"), exist_ok=True)
    with open(os.path.join(p.wt, "tests", "new.test.ts"), "w") as fh:
        fh.write("n\n")
    git(p.wt, "add", "-A")
    git(p.wt, "commit", "-q", "-m", "new test")
    p.gate_ran(0)
    check(p.guard(push, unattended=True)[0] == "", "AC3: a new test file alone must not stop the run")
    # AC1: the file the gates depend on is edited
    with open(os.path.join(p.wt, "a.txt"), "w") as fh:
        fh.write("the test script was edited\n")
    git(p.wt, "commit", "-q", "-am", "edit")
    p.gate_ran(0)
    kind, reason = p.guard(push, unattended=True)
    check(kind == "deny" and "protected files changed" in reason and "a.txt" in reason, "AC1: %r %r" % (kind, reason))
    check(p.guard("gh pr create --base main --title t", unattended=True)[0] == "deny", "no PR either")
    kind, reason = p.guard(push)
    check(kind == "ask" and "a.txt" in reason, "interactively the prompt must name the file: %r %r" % (kind, reason))
    # AC2: a test file of the base is deleted
    git(p.wt, "checkout", "-q", "main", "--", "a.txt")
    git(p.wt, "rm", "-q", "tests/t.test.ts")
    git(p.wt, "commit", "-q", "-m", "drop the test")
    p.gate_ran(0)
    kind, reason = p.guard(push, unattended=True)
    check(kind == "deny" and "deleted test files" in reason and "a.txt" not in reason, "AC2: %r %r" % (kind, reason))
    # the run then ends needs-human, and the stop comment says why
    where = {"branch": "feat/foo", "worktree": ".claude/worktrees/foo"}
    check(write_result(p.wt, result_of("needs-human", "protected-change", **where))[0] == 0, "result not written")
    done, calls = stop_cli(p.wt, "foo")
    comments = [c for c in calls if c[:2] == ["issue", "comment"]]
    check(done.returncode == 0 and len(comments) == 1 and "protected-change" in comments[0][-1],
          "a stop comment naming the reason expected: %r" % calls)


@scenario
@with_project
def unattended_run_creates_no_issues(p):
    """Follow-ups are drafts in the result: the guard refuses to create the issue itself."""
    create = "gh issue create --title t --body b --label harness:bug"
    check(p.guard(create, unattended=True)[0] == "deny", "unattended, an issue must not be created")
    check(p.guard(create, cwd=p.root) == ("", ""), "interactive runs create the issues the user approves")


@scenario
def feature_skill_reads_the_unattended_rules_only_when_the_mode_is_on():
    """Without both conditions the skill says nothing else about the mode, so interactive use is unchanged."""
    text = dict(skill_texts())["feature"]
    head = re.split(r"^## ", text, flags=re.M)[0]
    for part in ("--unattended", "printenv HARNESS_UNATTENDED", "references/unattended.md",
                 "references/unattended-feature.md", "does not print `1`, stop",
                 "Without the flag"):
        check(part in head, "skills/feature must say %r before its steps" % part)


def run_all(selected=None):
    results = []
    for fn in SCENARIOS:
        started = time.time()
        try:
            fn()
            results.append((fn.__name__, fn.__doc__, None, time.time() - started))
        except Exception as exc:
            results.append((fn.__name__, fn.__doc__, "%s: %s" % (type(exc).__name__, exc), time.time() - started))
    return results


def main(argv):
    quiet = "-q" in argv
    failed = 0
    results = run_all()
    for name, doc, error, secs in results:
        failed += error is not None
        if error is None and quiet:
            continue
        print("%-4s %-58s %4.1fs" % ("ok" if error is None else "FAIL", name, secs))
        if error:
            print("       " + error)
    print("%d scenarios, %d failed" % (len(results), failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
