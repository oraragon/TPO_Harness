---
description: Check that the current project is ready for the harness (git host, access, runtime, environment, gates, worktree readiness, sensitive folders, reviewers, identity) and propose the .harness/config.yaml and related files. With --scaffold, also create what is missing (Makefile, test setup, fakes for external services) and open a pull request. Read-only until the user approves. Only the user starts it.
disable-model-invocation: true
argument-hint: [--scaffold] [--headless-profile] [optional notes about the project]
---

# /harness:init

Arguments from the user: **$ARGUMENTS**

**Never unattended.** If the first word of the arguments above is `--unattended`, reply in one line that `/harness:init` is interactive only, because deciding what to build stays with a person, and stop: run no tool and change nothing.

If they include `--scaffold`, you are in **scaffold mode**: follow every step below, with the changes in "Scaffold mode". Anything else is notes about the project. Without `--scaffold`, never create tests, fakes or source files.

If they include `--headless-profile`, or the user asks in the notes for the unattended permission profile, also do "Headless profile" below. Otherwise never write that file and never remove a permission rule.

You prepare the project in the current directory to be worked on by the harness. You first inspect, then report, then propose, and only after approval you write files. You decide nothing the project must decide: ask.

## Rules

- Discovery is **read-only**. Run each command as its own simple Bash call (no chaining, no pipes that hide exit codes).
- Never list, open or glob a directory named in the project's `guard.deny_paths` (the guard blocks it); in audit mode report only that the entry is configured, and build any listing command so it excludes those names.
- Never read or print the contents of `.env*` files or anything that looks like a secret or personal data. Checking that a file or folder exists, and listing names, is allowed.
- Do not install anything, change global or user-level configuration, run deploy commands, or write to the network. `gh` is used only for read-only queries, except for creating the harness labels in step 9.
- Mark every finding **Verified** (you ran a command or read a file, and say which) or **Inferred** (you concluded it). Never present an inference as a fact.
- Never guess a value. If the project does not show it, put it in the list of questions for the user.
- Never overwrite an existing file. Show the diff and ask.
- Do not commit or push unless the user asks (scaffold mode has its own steps for this). If a tool call is denied, report the denial and do not work around it.

## 0. Mode

If `.harness/config.yaml` already exists, work in **audit mode**: compare it with the contract (the plugin's `templates/harness.config.yaml`), check that each value still holds, and report drift instead of creating files. Otherwise continue in **setup mode**.

Find the plugin's templates: they are in the plugin root, two levels above this skill's directory (`skills/init/` to the root, then `templates/`). If you cannot read them, say so and stop.

## 1. Repository basics

**Use the remote's state, not local branches.** Run `git fetch origin` first. Local branches such as `development` are often behind the remote. Every statement about what a branch contains or how far ahead or behind it is must come from `origin/<branch>`. Before you say a file is missing from a branch, check it with `git cat-file -e origin/<branch>:<path>` and quote the result. Never conclude from a local branch alone.

**If `git fetch origin` fails, stop.** Do not fall back to local branches and do not propose branching or creating a worktree from them. A "Repository not found" error on a private repo that `gh repo view` can read usually means git's credential helper (for example `osxkeychain`) holds a credential for another account. Report it as the first finding, say that every statement about `origin/*` is stale, and tell the user to fix the credentials (for example `gh auth setup-git`, which edits their global git config, so it is their decision) and retry. Continue the read-only audit if the user asks, but mark everything that depends on the remote as Inferred, and do not offer the write step or the worktree gate proof until a fetch has succeeded.

- Repository root, `git status --short` (it must be clean before anything is written), remotes, default branch (`git symbolic-ref --short refs/remotes/origin/HEAD`), local and remote branch names.
- Which branches look like long-lived or deployed lines (`main`, `master`, `development`, `staging`, `production`, `release/*`)?

## 2. Hosting, access and the merge gate

- The remote host, and `gh --version`, `gh auth status` (all accounts and which is active), `gh repo view --json nameWithOwner,isPrivate,viewerPermission,defaultBranchRef,hasIssuesEnabled`.
- **The harness depends on GitHub** (issues for PRDs and bugs, pull requests for every change). Each of these is **BLOCKING**: there is no remote on GitHub; `gh` is not installed or has no active account; `viewerPermission` is not `WRITE`, `MAINTAIN` or `ADMIN`; `hasIssuesEnabled` is false. If any applies, say that init does not pass, give the user the exact step that fixes it, and do not offer the write step. Still finish the read-only checks, so the user sees everything at once. Do not fix these yourself: creating a repository, logging in and changing repository settings are the user's actions.
- Server-side protection of the default branch: a read-only GET on `repos/<owner>/<repo>/branches/<default>/protection`. A 404 means none is set; a 403 usually means the plan does not offer it. Without server-side protection the merge gate is only local rules and hooks. Say that plainly and recommend no unattended runs.
- Whether the active `gh` account is the one that should open pull requests, and whether its permission is the least needed (write, not admin) or higher.

- Which harness labels exist (`gh label list --limit 200`): `harness:idea`, `harness:feature`, `harness:bug` and `agent-ready`. The skills read only issues that carry their own label.

## 3. Stack, runtime and environment

- Detect the stack from manifests and tool configs (`pyproject.toml`, `requirements*.txt`, `package.json`, `go.mod`, `Cargo.toml`, `pom.xml`, `Gemfile`, `Makefile`, linter and test configs).
- Required runtime version, from where the project states it (`.python-version`, `requires-python`, `runtime.txt`, `.nvmrc`, `engines`, CI `python-version` or `node-version`, `Dockerfile`), against the installed one (`python3 --version`, `node --version`, and so on, only for stacks you detected).
- Where dependencies live (a virtualenv, `node_modules`, a shared environment) and whether they look installed. **Untracked and ignored folders do not exist in git worktrees**, and every task runs in a worktree. If the environment lives inside the repo, gates will fail in a fresh worktree: recommend pointing the gate commands at a shared location (for example a `Makefile` that picks an interpreter outside the repo before falling back to a local one). Give install commands; do not run them.

## 4. Gates

- Find the real commands the project already uses: Makefile targets, package scripts, CI workflow steps, `tox`/`nox`. Propose `gates.test` (required) and, where the project has them, `gates.lint`, `gates.build` and `gates.typecheck`. Only `gates.test` is required by the skills; a gate that does not exist, or that fails the checks below, is left out of the config instead of being faked, and the report says it is not configured.
- A project with no build step should get a cheap check that the code compiles or imports. If a gate is missing, propose a minimal Makefile (show it, do not write it yet). Every target must fail with the tool's exit code: never write `A && B || C`, `|| true` or `|| echo ...` after a check, because they turn a failing check into a pass. Use an explicit `if`, and make sure that a skipped check says so in a clear line instead of passing silently. In the report, label any gate that can pass without running its tool (an optional linter that is not installed, a build that only imports) as WEAK, and say what it really proves, so the user does not read a green gate as more than it is. Also check that the tool each gate needs (the interpreter, `godot`, `node`, and so on) is on the PATH that a fresh worktree gets, and say how you checked.
- Note CI triggers. A workflow triggered on both `push` and `pull_request` runs the same job twice per pull request; mention it, it is the project's decision.
- Offer to **prove the gates work in a worktree** (in scaffold mode it is required, not offered): create a throwaway worktree from the default branch under `.claude/worktrees/init-check`, run each gate as its own call with `out=$(<gate> 2>&1); code=$?; echo "$out" | tail -n 15; echo "exit $code"`, report the results, and remove the worktree. Do it only with the user's approval. This is the most useful check in this skill.
- **Prove that each gate can fail** (with the same approval, in the same throwaway worktree, never in the main checkout). A gate that exits 0 on bad input checks nothing. For each gate, introduce one deliberate defect of the kind it is meant to catch (a failing test, a script with a syntax error, a lint violation), run the gate, and confirm that it exits non-zero and names the defect. Then remove the defect. If a gate exits 0 on the defect, it is blind: say so, propose a different command (a small script that loads every source file is enough for a build gate), and label it WEAK until it passes this check. Some tools exit 0 on errors (Godot's `--import` and `--check-only` both do on a script parse error).
- **Run a linter before proposing it as a gate**, read-only, on a clean checkout of the default branch, with a throwaway install that leaves the repository and the user's machine unchanged. Report the number of findings by rule. If it is red on the default branch, do not make it a gate: keep the explicit SKIPPED line, label the gate WEAK, and suggest a separate task to configure the linter to the project's real style and fix the rest. Never make a gate that fails from the first day.

## 5. Repository hygiene and reviewers

- `.gitignore` must contain `.claude/worktrees/`. Does `.claude/settings.json` exist, and which of the template's deny and ask rules (`templates/settings.json`) are missing? (In a project with `.claude/settings.unattended.json` or the headless profile's `.gitignore` line, the `Bash(git push *)` ask rule is meant to be absent: see "Headless profile".)
- `.claude/agents/`: read each agent's name and description and propose `reviewers.project` entries with path globs. The user confirms the paths; they are a judgement.
- `CLAUDE.md`, `CONTRIBUTING.md`, `CODEOWNERS`, a pull request template: what they say about tests, commit style and review. Do not copy their content into the config; the harness reads them at run time.

## 6. Sensitive data and deployment

- Candidates for `guard.deny_paths`: top-level folders and files that are untracked or ignored and look like data, backups, exports or secrets (names only; do not open them). Also tracked folders the project describes as personal or confidential. Propose, never decide.
- Names of `.env*` files that exist (not contents), and whether `.env` is ignored by git.
- What deploys from which branch (`vercel.json`, `.vercel`, `netlify.toml`, `fly.toml`, `Dockerfile`, deploy workflows) and any preview or branch deployments. Propose `git.protected_branches` as the default branch plus every branch that deploys. Warn if preview deployments or database branches may hold real data, and say you cannot verify that from the repo.

## 7. Identity, language and branches

- `git config user.name` and `user.email` (local and global). Propose `git.author_name` and `git.author_email`, and ask which identity the agent should use. Warn that deployment platforms may refuse builds when the commit author has no access to the project.
- The language of commits and docs: infer from `CLAUDE.md`, `README` and `git log -n 20 --format=%s`, then ask.
- `git.base_branch` (ask if there are two candidates) and `git.branch_prefix` (follow existing branch naming).
- Limits: propose `max_review_iterations: 3` and `max_minutes: 45`. Remind the user that the harness enforces no spend limit; only a `claude -p` run can be capped, with `--max-budget-usd`.
- `reviewers.blocking_severities`: ask which severity labels the project's reviewers use, in their language.

## 8. Report and proposal

Give a table with one row per check: status (OK, WARN, MISSING, ASK, BLOCKING), Verified or Inferred, the evidence, and the action. Put anything that blocks the next step first, in this order: the BLOCKING GitHub checks of step 2, a failed `git fetch` or other git credential problem, a dirty working tree, no server-side merge gate, then the rest. Then list the open questions for the user, each with your recommendation.

Then show the complete proposed files, ready to write: `.harness/config.yaml` filled from the template; the merge for `.claude/settings.json` (template rules plus, for each `deny_paths` entry, `Read(<path>/**)` and `Edit(<path>/**)` rules, and a `Bash(git push * <branch>)` deny for each protected branch beyond `main` and `master`); the `.gitignore` line; a short `CLAUDE.md` section built from `templates/CLAUDE.md` (in the harness plugin folder; translate it to the project language and adjust the skill names and gates to the project), which says it applies only when the harness plugin is installed; and the Makefile if one is needed. List the harness labels that are missing and would be created on GitHub. **Stop and wait for approval.** If any check is BLOCKING, do not ask for approval: end with what the user has to fix before running init again.

## 9. Write, only after approval

1. The working tree must be clean and you must not be on a protected branch. Create the branch `chore/harness-init` from `origin/<default branch>` (after the fetch), never from the branch you are currently on: `git switch -c chore/harness-init origin/<default branch>`. Then confirm with `git log --oneline origin/<default branch>..HEAD` that it is empty.
2. Write only the approved files. Merge into existing files; never remove existing entries.
3. If the user approved the labels, create the missing ones: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/issues.py" labels`. In audit mode too, offer this when labels are missing.
4. Show `git diff`. Do not commit unless the user asks; if they do, use the approved identity and the project's commit style, and never push. (Scaffold mode commits, and pushes only on the user's yes; see below.)

## 10. What the user still has to do

Tell the user, plainly: install the plugin for this project if it is not installed (see the harness README), start a **new session** afterwards (hooks load at session start, so the guard is not active in the current one), and make the first run a small task with `/harness:feature`, which probes the guard before doing any work. List every question that is still open.

## Scaffold mode (`--scaffold`)

The goal is a project where init passes **honestly**: every configured gate runs real code and can fail. A green gate that checks nothing is worse than a missing one, because the harness will report broken code as done.

### What you may create

Only what the discovery found missing:

- `Makefile` targets (or the stack's own equivalent) for the gates.
- A test setup in the stack's usual tool, with tests that exercise the project's real code. At least a smoke test that imports or loads every module or starts the application; where behaviour is obvious from the code, a few tests of it.
- **Fakes** for external services (databases, APIs, payment, email) and fake environment values, so tests run without credentials or network.
- `.harness/config.yaml`, `.claude/settings.json`, the `.gitignore` line, the `CLAUDE.md` section and the harness labels, as in plain init.
- If the repository has no code yet: ask which stack, then the smallest skeleton with one real function and its test.

### Limits

- Never create a gate that cannot fail: no `assert True`, no test that only checks a fake, no skipped or empty test, no `|| true`.
- Fakes live in test code only. Never change production code so that a test passes, and never let a fake be reachable outside tests. If the code cannot be tested without changing it, say what would have to change and leave it to the user.
- Fake values must be obviously fake (`fake-not-a-real-key`). Never write a `.env` file, never copy a real value from anywhere. Set test variables in the test setup, or list their names in `.env.example`.
- Never overwrite, delete or weaken an existing file or test.
- Dependencies: show the exact install commands and run them only after the user says yes, and only into the project or a virtual environment, never system-wide.
- Some things cannot be scaffolded: a GitHub remote, `gh` access, enabled Issues, server-side branch protection, a dirty working tree. Report them as in plain init; the BLOCKING ones stop scaffold mode too.

### Order

1. Discover (steps 1 to 7). In the proposal (step 8), add a table of everything you would create and why, naming each fake and what it stands in for. **Stop and wait for approval.**
2. Write on `chore/harness-init` (step 9), then commit with the approved identity. If the branch already exists, ask.
3. Prove the gates in a throwaway worktree of that commit: `git worktree add --detach .claude/worktrees/init-check chore/harness-init`. Run each gate, then **prove that each one can fail** as in step 4, putting the defect in the project's real code, not only in a test. A gate that stays green on the defect is removed from the config or fixed, never kept as it is. If you cannot make `gates.test` real, stop and say that init does not pass, and why. Remove the worktree afterwards.
4. Ask whether to publish. Only on a yes, push the branch and open a pull request against the default branch. Its body lists what was created, each fake and what it replaces, each gate with its passing run and its negative proof, and what the tests do **not** cover. Never merge it.

## Headless profile (`--headless-profile`)

The permissions of a run that another program starts with `claude -p`, where nobody can answer a prompt. Only on request. Include it in the proposal (step 8) and write it in step 9, after approval.

1. `.claude/settings.unattended.json`, from `templates/settings.unattended.json`. It must be in `.claude/` and keep `Edit(/worktrees/**)` as it is: that path is relative to the folder of the file.
   - `deny`: the same list as the project's `.claude/settings.json` will have after this run.
   - `<branch_prefix>`: the value of `git.branch_prefix`.
   - `<plugin_root>`: the absolute path of the plugin root (the folder that holds `templates/`). If that path contains a version number, put `*` in its place, so an update does not break the rule. `Read(/<plugin_root>/**)` must end up starting with `//`, which means an absolute path.
   - `Bash(<gates.test>)` and the other gate entries: each configured gate command exactly as in the config. Remove the entries of gates that are not configured.
   - `env`: replace `<git.author_name>` and `<git.author_email>` with the config's values. The run commits with `git commit -m`, so the identity must come from here; no rule may allow `git -c …`, or any option, before a git subcommand.
   - `<test_file>`: the config's `test_file`, the command that runs one test file (for example `npm test --` or `python3 -m unittest`). If the config has none, propose one for the stack, with the user's yes add it to the config, outside `gates:`, and prove it runs one file; if there is none that fits, remove the entry. The rule ends in `*`, so never propose `make`, `npm run` or a bare interpreter: the rest of the command line would be free.\n   - Add nothing broader: no rule for a whole tool, `git *`, `gh *` or an interpreter.
2. Remove `Bash(git push *)` from the `ask` list of the project's `.claude/settings.json`. This is the one case where you remove an existing entry: show the diff, say why, and wait for the user's yes. An `ask` rule wins over any `allow` rule, so with it an unattended run can never push. The harness guard still asks before every push in other sessions. Say plainly what is lost: in a session without the plugin, or with a version of it older than this one, nothing asks before a push. If the user says no, do not install the profile.
3. An `ask` rule for `git push` in `.claude/settings.local.json` or in the user's own settings blocks the run too. Report it; do not edit those files.
4. Add `.claude/settings.unattended.json` to `.gitignore`: it holds a path of this machine.
5. Tell the user how a run is started (see the harness README), that no skill runs unattended until it says so there, and that the profile has not been proven against their project until a run has used it.

## Always

- Never touch `.env*` contents, anything in the project's `deny_paths`, or run deploy or destructive commands.
- Report failures and skipped checks plainly; do not describe unverified work as done.
