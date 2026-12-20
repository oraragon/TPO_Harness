# TPO Harness

A Claude Code plugin that lets AI agents take work from an idea to a pull request, with checks they cannot skip. You install it in a project, talk to Claude there, and review and merge what it produces.

- **You decide** what gets built, approve every plan, and merge every pull request.
- **Agents do** the writing, testing and reviewing, each task in its own git worktree.
- **"Done" is proven**, not claimed: your project's tests must pass and an independent read-only reviewer must find no blockers.

> **Status:** v0.5.0, in pilot use on two private projects. Expect changes. See the [changelog](CHANGELOG.md).

An **unattended mode**, for runs started by another program, is being built: so far only `/harness:feature` supports it ([design](docs/DESIGN.md#9a-unattended-mode-decided-2026-12-14-being-built)). It does not change interactive use: when you run the skills yourself, you still approve every plan and merge every pull request.

## Contents

- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [Skills](#skills)
- [A new project](#a-new-project)
- [Issues and labels](#issues-and-labels)
- [Unattended runs](#unattended-runs)
- [Project configuration](#project-configuration)
- [Safety](#safety)
- [Working on the harness](#working-on-the-harness)

## Requirements

| You need | Why |
|---|---|
| Claude Code | The harness is a plugin for it. Developed and tried with 2.1.346. The guard hook uses `"onFailure": "block"` and a 30-second `timeout`; the oldest version that supports both has not been determined, so use a current release and check with `claude plugin validate .` if hooks seem not to run |
| A project on GitHub with **Issues enabled** | PRDs and bugs are issues; every change is a pull request |
| `gh` installed, logged in, with **write** access to the repository | The skills read issues and open pull requests with it |
| `git` and Python 3.9+ | Worktrees, and the harness scripts (no packages to install) |
| A test command in the project | The one required gate. `/harness:init --scaffold` can create it |

## Install

You do not need to clone this repository: Claude Code downloads the plugin itself.

Run both commands **from the project that will use the harness**:

```
claude plugin marketplace add oraragon/TPO_Harness --scope local
claude plugin install harness@tpo-harness --scope local
```

Then **start a new session**: hooks load only when a session starts. Check that `/harness:init` appears in the slash-command list, and run it.

The first command tells Claude Code where to find the plugin (a "marketplace", here named `tpo-harness`). The second installs it.

### Choose a scope

The scope decides where the harness is turned on. The commands above use `local`.

| Scope | Turned on for | Saved in | Choose it when |
|---|---|---|---|
| `local` | You, in this project | `.claude/settings.local.json` (not committed) | You are trying it out |
| `project` | Everyone who works on this project | `.claude/settings.json` (committed) | Your team uses it |
| `user` | You, in every project on this machine | `~/.claude/settings.json` | You use it in most of your projects |

To use another scope, replace `local` in both commands.

- In a project without `.harness/config.yaml`, the guard and the run log do nothing, so `user` scope does not restrict your other projects. The `/harness:…` commands still appear in them.
- With `project` scope, commit `.claude/settings.json`. **Each teammate still has to install the plugin once**, with `claude plugin install harness@tpo-harness --scope project`. Until then they have no guard.

### Other ways to install

**One command** (Claude Code 2.1.292 or later). It registers the marketplace for your whole machine, whatever the scope:

```
claude plugin install harness --marketplace oraragon/TPO_Harness --scope local
```

**From inside a session.** It asks you which scope to use:

```
/plugin marketplace add oraragon/TPO_Harness
/plugin install harness@tpo-harness
```

**VS Code.** Type `/plugins`, add `oraragon/TPO_Harness` on the **Marketplaces** tab, then install `harness` on the **Plugins** tab.

**From a local clone**, if you want to change the harness. Give the clone's path in place of `oraragon/TPO_Harness`:

```
claude plugin marketplace add /path/to/TPO_Harness --scope local
claude plugin install harness@tpo-harness --scope local
```

The project then runs whatever is checked out in that folder, including uncommitted changes.

The name `tpo-harness` is registered once per machine. Adding it from a second source (GitHub and a local clone, say) repoints every project that already uses it.

### Update

You do not get new versions automatically. To update, run this in the project, with the scope you installed with:

```
claude plugin marketplace update tpo-harness
claude plugin update harness@tpo-harness --scope local
```

Then start a new session, and run `/harness:init` again: an update does not change the files it wrote in your project, and it reports what has drifted.

To update automatically, type `/plugin`, open the **Marketplaces** tab, select `tpo-harness` and turn auto-update on.

### Uninstall

```
claude plugin uninstall harness@tpo-harness --scope local
```

The files `/harness:init` wrote stay in your project; delete them if you no longer want them.

### Phone and cloud sessions

- **From your phone:** type `/remote-control` in a session on your computer, then open it in the Claude app. The session still runs on your computer, so the harness is there.
- **Cloud sessions** (claude.ai/code) are **not supported**. Plugins installed on your computer are not available in them, and Claude Code's documentation says they block the `gh issue` and `gh pr` commands the harness relies on.

## Quick start

In a session opened in your project:

```
/harness:init                       # once: checks the project and writes its config
                                    # commit and merge those files before going on
/harness:prd let users export their data as CSV
                                    # answer the questions, approve; creates issue #12
/harness:feature 12                 # approve the plan; opens a pull request
                                    # you review and merge it on GitHub
/harness:cleanup                    # removes the finished worktree
```

For a bug: open an issue, label it `harness:bug`, and run `/harness:fix 15`.

## Skills

Only you can start a skill, and no skill ever merges. In the parameters, `<…>` is required and `[…]` is optional.

`/harness:prd`, `/harness:plan`, `/harness:init` and `/harness:review` are interactive only: given `--unattended` as the first word, they say so and stop.

| Skill | Parameters | Result |
|---|---|---|
| [`/harness:init`](#harnessinit) | `[--scaffold] [--headless-profile] [notes]` | Project configured |
| [`/harness:prd`](#harnessprd) | `<idea \| idea issue number>` | A PRD, as a GitHub issue |
| [`/harness:plan`](#harnessplan) | `<feature issue number \| task>` | A plan, as an issue comment or a file |
| [`/harness:feature`](#harnessfeature) | `<feature issue number \| task \| plan file>` | A pull request |
| [`/harness:fix`](#harnessfix) | `[bug issue numbers \| description]` | A pull request |
| [`/harness:review`](#harnessreview) | `[PR number or URL] [--gates] [--all]` | A review report, and issues if you want them |
| [`/harness:cleanup`](#harnesscleanup) | `[worktree names]` | Finished worktrees removed |

```
init (once) → prd → plan (optional) → feature → you merge → cleanup
                              bugs:   fix     → you merge → cleanup
```

### `/harness:init`

Checks that a project is ready and proposes its configuration. It reads only, until you approve.

| Parameter | Meaning |
|---|---|
| none | Check, report and propose the config files. On an already configured project, report what has drifted |
| `--scaffold` | Also create what is missing (Makefile, test setup, fakes for external services), prove each gate can fail, and open a pull request |
| `--headless-profile` | Also install the permissions for [unattended runs](#unattended-runs) |
| free text | Notes about the project |

It stops if there is no GitHub remote, no active `gh` account, no write access, or Issues are disabled. It also offers to create the [labels](#issues-and-labels).

`--scaffold` never creates a check that always passes, never changes production code and never writes a `.env` file.

```
/harness:init
/harness:init --scaffold this is a Flask API with no tests yet
```

### `/harness:prd`

Turns an idea into a one-page PRD with numbered acceptance criteria (`AC1`, `AC2`, …). It asks you one question at a time, and creates an issue labelled `harness:feature` once you approve.

| Parameter | Meaning |
|---|---|
| free text | The idea or problem |
| issue number | An issue labelled `harness:idea` |

```
/harness:prd let users export their data as CSV
/harness:prd 8
```

### `/harness:plan`

Writes an implementation plan without touching code. Optional: `/harness:feature` plans by itself. Use it when you want to discuss the approach first.

| Parameter | Meaning |
|---|---|
| issue number | An issue labelled `harness:feature`. The approved plan is posted on it as a comment |
| free text | A task with no issue. The plan is saved to `.claude/worktrees/<name>.plan.md` |
| file path | An older `.prd.md` file, written before PRDs became issues |

```
/harness:plan 12
/harness:plan move the settings page to tabs
```

### `/harness:feature`

Builds a feature: plan, your approval, implementation with tests, independent review, the project's gates, pull request. It asks again before pushing.

| Parameter | Meaning |
|---|---|
| issue number | An issue labelled `harness:feature`. Uses its plan comment if there is one |
| free text | A task with no issue |
| file path | A `.plan.md` file from `/harness:plan` (or an older `.prd.md` file) |

With `--unattended <issue number>` it runs without asking anything: see [unattended runs](#unattended-runs).

When the issue has acceptance criteria, the pull request reports each one as met, not met or waiting for a manual check, and the PRD is saved to `docs/prd/`.

```
/harness:feature 12
/harness:feature add a dark mode toggle
```

### `/harness:fix`

Fixes bugs test first: a test must fail because of the bug, then pass after the fix. Up to 5 bugs per run, one commit each, one pull request.

| Parameter | Meaning |
|---|---|
| issue numbers | Issues labelled `harness:bug` |
| free text | One bug, described |
| none | Lists the open `harness:bug` issues and asks which to fix |

```
/harness:fix 15 18
/harness:fix the total is wrong when the cart is empty
/harness:fix
```

### `/harness:review`

Reviews code with the independent reviewer and the project's own reviewers. It changes nothing, and posts to GitHub only if you ask.

| Parameter | Meaning |
|---|---|
| PR number or URL | Review that pull request |
| none | Review the current branch. If there is nothing to review (you are on the base branch), audit the whole project |
| `--all` | Audit the whole project |
| `--gates` | Also run the project's gates (an audit always does) |

An **audit** runs every reviewer you have, plus all gates, on the whole codebase, then offers an issue for each finding. It uses more time and tokens than reviewing one change.

```
/harness:review 21 --gates
/harness:review --all
```

### `/harness:cleanup`

Lists finished worktrees and their local branches, asks, and removes only what you approve. It never touches remote branches.

```
/harness:cleanup
/harness:cleanup 12-csv-export
```

## A new project

For a new game, a script creates the whole project, ready for the harness, without a model. Run it from a clone of this repository, in the folder that should hold the project:

```
python3 <harness>/scripts/scaffold.py --stack vite-ts-game --name lab-game-x [--owner <account>] [--factory-account <login>]
```

- **What you get:** a private GitHub repository with the harness labels, `main` and `development`, and a local checkout on `development` with the config, the permissions and passing gates. Pull requests target `development`, which like `main` takes no direct commit or push from an agent; `main` stays the default branch.
- **Stack:** `vite-ts-game` (Vite, TypeScript and Vitest, a 390x844 portrait screen, empty: no demo or buttons, the first issue builds the base screen). It is the only one, and needs Node 20.19 or 22.12 or later.
- **Choosing a stack:** `scaffold.py --list` prints every stack as JSON (name, `description` from its `stack.json`, gates) and changes nothing. A new stack is a folder in `templates/stacks/` with a `stack.json` that has a `description`.
- **Server-side gate (#13):** once the repository exists the script also commits `.github/workflows/gates.yml` (the check `gates`: the config's gates, on pull requests into `development`), creates a ruleset on `main` (pull request with one approval, no force push, no delete: only the owner merges) and one on `development` (pull request, checks `gates` and `harness/review`, linear history, no direct or force push, no delete), and turns on "Allow auto-merge" with squash only and branch deletion after merge. The owner's role may bypass either ruleset only inside a pull request; the factory account is never a bypass actor. It reads everything back. The `harness/review` check is not posted by anything yet, so until it is, only the owner can merge into `development` (by bypass). **A private repository on GitHub's free plan cannot have rulesets:** the scaffold still succeeds, `protection` in its summary says what was not applied and why, `auto_merge_ready` is `false` and auto-merge stays off.
- **Options:** `--factory-account <login>` (that account gets write access, as the identity of unattended runs; accepting its invitation is up to it), `--dir` (where to create it), `--author-name` and `--author-email` (default: your git identity), and `--headless-profile`, which also writes the [unattended](#unattended-runs) profile and leaves out the `ask` rule for `git push`.
- **Output:** one JSON summary. It exits 1 on any failure and says whether a repository was left behind (`repo_created`). Nothing is created on GitHub until the gates pass, and it never touches a repository or folder that exists.
- That protection is the guard's and the permission rules': GitHub does not enforce it, and it has been tried with the real `npm` and a stand-in for GitHub.

## Issues and labels

At the end of `/harness:feature`, `/harness:fix` and `/harness:review`, whatever was found and not fixed (open review findings, unrelated problems, unmet acceptance criteria) is offered as new issues, each with the right label. Nothing is created without your yes.


A label says what each issue is, and each skill reads only its own. A script (`scripts/issues.py`) does the check and refuses the wrong kind, naming the right skill.

| Label | Who adds it | Read by |
|---|---|---|
| `harness:idea` | you | `/harness:prd` |
| `harness:feature` | `/harness:prd` after your approval, or you | `/harness:plan`, `/harness:feature` |
| `harness:bug` | you | `/harness:fix` |
| `agent-ready` | **only you** | Nothing yet; reserved for unattended runs |
| `needs-human` | an unattended run that stopped | You: the run's comment says why and what to do. The run never removes `agent-ready` |

- An issue needs exactly one of the three `harness:` labels.
- The guard refuses to let an agent add `agent-ready`. The label stops counting if the issue's title or text changes after you add it.
- Plan comments are read only from people with write access.
- `/harness:init` creates the labels.

## Unattended runs

**Early:** only `/harness:feature` runs unattended, and it has been tried only on a throwaway project with a stand-in for GitHub.

From a feature issue that is labelled `agent-ready` and has numbered acceptance criteria (`AC1`, …) it posts its plan on the issue, builds, reviews, runs the gates and opens a pull request, without asking anything. It stops, publishes nothing and says why when the issue is not ready or not clear, when the work does not fit the limits, or when gates or reviewers still object. It creates no issues and never merges. When it stops on an issue it leaves one comment there (status, reason, what to do) and the `needs-human` label.

The permissions for it: `/harness:init --headless-profile` writes `.claude/settings.unattended.json` ([template](templates/settings.unattended.json)), and a run is started like this:

```
HARNESS_UNATTENDED=1 claude -p "/harness:feature --unattended 12" \
  --permission-mode dontAsk --settings .claude/settings.unattended.json \
  --max-budget-usd 5
```

- `--max-budget-usd` (the amount is an example) caps what one run may spend. A run cut off by it, or by a usage limit, ends with `is_error` in `claude`'s own output and may write no result file: treat a missing result as a failed run.
- The profile sets `"defaultMode": "dontAsk"`, so `--settings` alone puts the run in that mode (checked in a real run: the hook receives `permission_mode: dontAsk`). Keep the flag anyway. Before it creates a worktree the run proves the guard sees unattended mode, and stops with `refused` / `not-ready` if it does not.
- Without `HARNESS_UNATTENDED=1`, `--unattended` stops with a message and does nothing.
- The clock and the round count are kept by `scripts/state.py`, not by the model: `limits.max_minutes` and `limits.max_review_iterations` stop the run as `needs-human` (`limit-minutes`, `limit-iterations`) when it says so, and the result's `minutes` and `iterations` come from it. A run that changed a protected file or deleted a test ends `needs-human` with the reason `protected-change`. Shell control flow (`if`, `for`, `{ }`, `!`) is refused.
- The commit identity comes from the profile's `env`, so the commit rule is `git commit -m *` with nothing before `commit`. In an unattended run the guard also refuses git options that can run a program (`-c` with keys other than `user.name`/`user.email`, `--exec-path`, `--git-dir`, `--work-tree`, `--config-env`) and the `GIT_CONFIG_*` and `GIT_EXEC_PATH` variables.
- Nobody can answer a prompt, so whatever the profile and the project's settings do not allow is refused.
- A `--settings` file is added to the project's settings, and an `ask` rule wins over an `allow` rule. `init` therefore removes `Bash(git push *)` from the `ask` list of a project that gets the profile, and the guard asks before each push instead. In a session without the plugin, such a project no longer asks.
- With `HARNESS_UNATTENDED=1` and `--permission-mode dontAsk` the guard does not ask: it allows `git push -u origin <branch_prefix>…` and refuses every other push. Gate evidence, protected branches and the rest still apply.
- Every run will end with a result a program can read: `.claude/worktrees/<slug>.result.json`, also printed between `<!-- harness-result -->` markers ([schema](references/result.schema.json)). Interactive runs write none.
- A caller does not have to trust the result's `gates`: `python3 scripts/runlog.py verify <slug>`, run from the project, checks every gate claimed as `passed` against the run log, and that a successful result names every configured gate (exit 0 the claims match, 1 one does not and is named, 2 a file is missing).
- The profile is per machine (it holds the plugin's path) and is not committed. It has been tried on a throwaway project, not on a real one.

## Project configuration

`/harness:init` writes these into your project; commit them.

| File | Purpose |
|---|---|
| `.harness/config.yaml` | Gates, reviewers, limits, branches. **Its presence turns the harness on** ([template](templates/harness.config.yaml)) |
| `.claude/settings.json` | Permission rules, which a plugin cannot ship ([template](templates/settings.json)) |
| `CLAUDE.md` section | Tells Claude how to work with the harness ([template](templates/CLAUDE.md)) |
| `.gitignore` line | `.claude/worktrees/` |

The settings you are most likely to change:

| Key | Meaning |
|---|---|
| `gates.test` | Required. Must exit 0 |
| `gates.lint`, `gates.build`, `gates.typecheck` | Optional. Leave out what you do not have; it is reported as "not configured" |
| `run` | Optional. A command to try the result; printed in reports, never run |
| `test_file` | Optional. Runs one test file (its path is added after), for unattended runs; never counts as a gate |
| `reviewers.project` | Your own reviewer agents, run when matching files change |
| `limits.max_review_iterations`, `limits.max_minutes` | When a skill gives up |
| `git.protected_branches` | Branches agents can never commit or push to |
| `guard.deny_paths` | Folders agents can never read or write |
| `guard.protected_paths` | Files the gates depend on (`package.json`, the test runner's config…). An unattended run that adds, modifies or deletes one, adds a test with the name of an existing one, deletes any test file, or leaves a test file with fewer tests or more skipped ones than at the base, cannot push or open a PR and ends `needs-human`; an interactive push says so when you confirm |

Lists in this file may be written on one line (`[a, b]`) or as `- a` lines; a list key in any other form makes the guard refuse and name the line. There is no key to switch the gate check off (an agent could edit it); a person can set `HARNESS_REQUIRE_GATES=false` in their own Claude Code session, which never applies to unattended runs.

## Safety

A guard hook (`scripts/guard.py`) checks every command and file access in configured projects. It refuses, among other things:

- merging or approving pull requests;
- force pushes, and commits, merges or pushes on protected branches;
- `rm -rf`, deploy and publish commands, destructive database commands;
- reading `.env` files or anything in `deny_paths`, or printing environment variables with `printenv` (except `HARNESS_UNATTENDED`) or with an `env` that runs no command;
- pushing or opening a pull request before every gate has passed on exactly the files that are there now (judged by the git checkout, so `cd ../..` does not skip it);
- writing the harness's own files: run logs and `.git/`, always; `.harness/` and `.claude/settings*`, for unattended runs and inside worktrees (in the main checkout you are asked);
- shell structure that hides a command (`if …; then git push origin main; fi`, `{ …; }`, `! …`, a redirection in front), git aliases, `gh api` writes and `graphql`, `gh label` and `gh alias`, secrets such as `~/.ssh` and `$…_TOKEN`;
- in an unattended run, a push or pull request from a branch that changed a file the gates depend on (`guard.protected_paths`, and always `.github/workflows/`; also when the file is new) or deleted a test, added a test named like an existing one, or left a test file with fewer tests or more skipped ones.

It also asks you to confirm every `git push` and `git reset --hard`.

**Know its limits.** It is a local safety net against mistakes, not a security boundary: it cannot see what a script does once run, and it does not apply to sessions without the plugin. For a real merge gate, turn on branch protection on GitHub. The harness also does not limit spending: set that limit in your Anthropic account, and for unattended runs with `--max-budget-usd`. To report a way around the guard, see [SECURITY.md](SECURITY.md).

Each run keeps a log of its gate runs, commits, pushes and refusals in `.git/harness/<name>.run.jsonl`, inside `.git` so it is never committed. Only the plugin's hook writes it, and the guard refuses an agent that tries (it also refuses writes to `.git/`, `.harness/` and `.claude/settings*`; in the main checkout a person is asked to confirm). A gate counts when it is its own Bash call and the files are exactly as they were when it ran.

## Working on the harness

Open this repository only to change the harness itself.

| Path | Content |
|---|---|
| `skills/` | The seven skills |
| `agents/` | `implementer` and `reviewer` |
| `hooks/` | Wires the guard and the run log |
| `scripts/` | `guard.py`, `runlog.py`, `issues.py`, `result.py`, `state.py`, `scaffold.py` |
| `templates/` | Files copied into projects |
| `references/` | Instructions shared by several skills |
| `tests/` | Tests of the scripts and of the permission templates |
| [`evals/`](evals/README.md) | Regression cases without a model: guard cases from real runs, and the scripts wired together |
| [`docs/DESIGN.md`](docs/DESIGN.md) | Design decisions, backlog, known limitations, roadmap |

```
python3 -m unittest discover -s tests/guard   # tests, including the guard cases of evals/
python3 evals/guard/run.py                    # the guard cases alone, as a table
python3 evals/workflow/run.py                 # the workflow scenarios alone, as a table
claude plugin validate .
```

A pull request runs the first three on GitHub (the `test` check, `.github/workflows/test.yml`, on Python 3.9 and 3.13). `claude plugin validate .` is not run there: do it by hand before a release.

To release a change, raise `version` in `.claude-plugin/plugin.json` and `CHANGELOG.md`, and tag the merge commit with that number and no prefix (`git tag 0.5.0`, as `0.3.1` is). Users who installed from GitHub do not receive new commits while the version stays the same.

## Roadmap

| Phase | Content | State |
|---|---|---|
| 0 | Plugin, templates, first pilot | Done |
| 1 | `/feature`, safety hooks, worktrees, pull requests | Done |
| 2 | Second project, PRD with acceptance criteria | Done |
| 2.5 | GitHub issues and labels, `init --scaffold` | Done |
| 3 | More stacks, GitHub Action trigger, sandbox, evals | Evals: layers 1 and 2 written (no model); layer 3 not started |
| 4 | Design, security and DevOps agents | Not started |
| 5 | Unattended runs driven by an outside orchestrator, auto-merge into `development` only ([design](docs/DESIGN.md#9a-unattended-mode-decided-2026-12-14-being-built)) | Being built |

## License

Released under the [MIT License](LICENSE).
