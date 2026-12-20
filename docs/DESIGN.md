# Multi-Agent Harness: Design & Backlog

> Status: draft · Harness version: 0.5.0 (see [CHANGELOG](../CHANGELOG.md)) · Owner: Oliver · Last updated: 2026-12-19
>
> This is the design record: decisions, backlog, limitations and roadmap. To install and use the harness, read the [README](../README.md).

## 1. Purpose

A personal harness that lets multiple AI agents design, build, test and ship software on my behalf, across several projects in parallel. It starts as a **development team** (Claude Code subagents, skills, hooks) and grows into an **agent organization** (product, design, QA, security, DevOps, GTM).

**Goals**
- Reuse one set of agents, prompts and rules across all projects.
- Keep project-specific context isolated per project.
- Make agent output verifiable (tests, lint, independent review) and reviewable (always a branch + PR).
- Keep a human in the loop for judgment calls and anything irreversible.

**Non-goals (for now)**
- A custom orchestration runtime. Claude Code is the orchestrator inside a run; choosing what runs next belongs to an orchestrator outside the harness (9a).
- Fully autonomous merging or deployment. Narrowed 2026-12-14: automatic merge is allowed into `development` only, enforced by GitHub rulesets (9a, not built). Merging into `main` and deploying stay with the owner.

### Pilot projects

Two real projects test the harness. Their real names are kept out of this repository on purpose; they appear only by code.

- **Pilot 1, project AT:** a private web app. Python/Flask backend, vanilla JS front end, pytest, ruff. Its merge gate is local only (see 8b).
- **Pilot 2, project TW:** a game built with Godot (GDScript), tested with gdUnit4 and linted with gdtoolkit.

## 2. Core principles

1. **Generic lives in the harness, specific lives in the project, state is never shared across projects.**
2. **The harness is a dependency, not a workspace.** Open Claude Code in the project being modified. Open it in the harness repo only to improve the harness.
3. **Artifacts are the contract between layers.** Each step reads and writes artifacts with fixed formats (PRD and bug issues, plan, PR description).
4. **Verification beats trust.** Tests, lint, type-check and an independent reviewer decide "done", not the implementing agent.
5. **Determinism where it matters.** Use hooks and slash commands for what must always happen; rely on model judgment only for what may vary.
6. **Least privilege.** Each agent gets only the tools it needs (the reviewer is read-only).
7. **One isolated workspace per task** (git worktree or container), with per-project secrets and budgets.

## 3. Where things live

| Code | Location | Examples |
|---|---|---|
| **H** | Harness repo (packaged as a plugin) | Subagents, skills, hooks, scripts, default permissions, templates |
| **P** | Each project repo | `CLAUDE.md`/`AGENTS.md`, `.harness/config.yaml`, copies of built PRDs in `docs/prd/`, CI |
| **R** | Ephemeral runtime | Worktrees, containers, run logs |
| **S** | External service | GitHub (including issues: PRDs, plans, bugs), secrets manager, observability, servers, Jira/Linear, Figma |
| **U** | User machine / account | `~/.claude`, local paths, personal preferences |

**Rule of thumb:** if it works the same in project A and B → **H**. If it depends on a project's code or stack → **P**. If it is created and destroyed per task → **R**. If it must be always-on or shared → **S**.

### Layout

```
harness/                     # this repo (plugin + marketplace)
  .claude-plugin/            # plugin and marketplace manifests
  agents/                    # implementer, reviewer
  skills/                    # init, prd, plan, feature, fix, review, cleanup
  hooks/                     # hooks.json
  scripts/                   # guard.py, runlog.py, issues.py, result.py, state.py, scaffold.py
  templates/                 # CLAUDE.md, harness.config.yaml, settings.json, stacks/<name>/
  references/                # instructions shared by several skills
  tests/                     # tests of the scripts
  docs/                      # this file
  evals/                     # regression cases (layers 1 and 2, no model; see 9b)

project-a/                   # each work repo
  CLAUDE.md                  # stack, conventions, how to work with the harness
  .claude/settings.json      # permission rules
  .harness/config.yaml       # gates, reviewers, limits, branches
  .claude/worktrees/         # ignored by git: one worktree per task, plan files, run logs
  docs/prd/                  # copy of each PRD that was built
```

## 4. How projects connect to the harness

- **Install:** the harness is published as a plugin (it can be its own marketplace on GitHub); each project installs it once and receives versioned updates.
- **Registry (`projects.yaml`):** not built (dropped from Phase 0; see Phase 5).
- **GitHub is required** (decided 2026-12-10): a GitHub remote with Issues enabled and `gh` with write access. `/harness:init` stops without them. Other hosts and a local-only mode are not supported.
- **Project contract:** `CLAUDE.md`/`AGENTS.md` plus a test command; lint, build and type-check commands are optional.
- **Entry points:** a Claude Code session opened in the project. A GitHub Action or orchestrator triggered by `agent-ready` is not built.
- **Output:** always a branch and a PR with description, test results and a run trace.
- **Avoid:** copying the harness or adding it as a submodule in each project (version drift).
- **Bootstrap:** `harness init <project>` registers the project, copies templates (including the `.claude/settings.json` permission denylist, since a plugin cannot ship permissions), verifies the contract commands and (optionally) creates labels and the Action. For P1 it is a skill (`/harness:init`), not a CLI.

### 4a. Project config contract (`.harness/config.yaml`)

Committed in each project; the template is `templates/harness.config.yaml`. Its **presence** turns the guard on (without it the plugin's hooks are no-ops). Workflow skills read the rest at run time, so skills never hardcode project facts.

| Key | Used by | Meaning |
|---|---|---|
| `version` | skills | Contract version (currently `1`). |
| `project.name`, `project.language` | skills | Name, and language for commits, PR text and docs. |
| `gates.test` (required); `gates.lint`, `gates.build`, `gates.typecheck` (optional) | skills | Commands run from the repo root; every configured one must exit 0 for "done". |
| `test_file` (optional) | unattended skills and profile | A command that runs one test file (its path is added after). Top-level, outside `gates:`, so it never counts as gate evidence. |
| `run` (optional) | skills | A command that starts the project on a person's machine, run from the repo root or any worktree. `/feature` and `/fix` print it in their report (`cd <worktree>` then the command) and never run it. |
| `reviewers.independent` | skills | The harness' read-only reviewer agent. |
| `reviewers.project[]` (`agent`, `paths`) | skills | Extra project agents, run when the diff touches their paths. |
| `reviewers.blocking_severities` | skills | Severity labels that count as blocking (case-insensitive). Optional; default `[Blocker, High]`. Projects whose reviewers write in another language list their labels here. |
| `limits.max_review_iterations`, `limits.max_minutes` | skills | Loop and wall-clock caps, enforced by the skill (best effort), not by Claude Code. No spend limit here (see section 8). |
| `git.base_branch`, `git.branch_prefix` | skills | Branch PRs target; prefix for agent branches. |
| `git.protected_branches` | **guard** and skills | One-line flow list (`[main, development]`). Pushes, commits and merges on these are denied. Overridden by env `HARNESS_PROTECTED_BRANCHES`; default `main, master`. |
| `git.author_name`, `git.author_email` | skills | Agent commit identity: the project's own agent identity where the project needs one (the pilot does), otherwise a distinct agent author. |
| `gates.*` | **guard** and skills | The `gates:` commands are read by the log hook to recognise a gate run and by the guard to require a passing run before a push or PR. There is no config switch (removed 2026-12-19, #26: an agent could edit it); a person can set `HARNESS_REQUIRE_GATES=false` in their own session, never for unattended runs. |
| `guard.deny_paths` | **guard** | One-line flow list of directories agents must never touch (e.g. `[datos-privados]`). Bash words, Read/Edit/Write/Grep/Glob paths and a session `cwd` inside them are denied. Whole path components, case-insensitive, `./`/`../`/absolute forms and partial globs (`datos-p*`) are caught. Overridden by env `HARNESS_DENY_PATHS`; default none. |

The guard parses only `protected_branches` (stdlib has no YAML parser); everything else is read by the model through the skill. A missing key falls back to the default or stops the skill with a clear message, never a guess. Project conventions (stack rules, DDL rules, language of docs) stay in the project's `CLAUDE.md`, not here.

### 4b. Issue contract

PRDs and bugs are GitHub issues; a plan is a comment on its issue. One label per issue says what it is.

| Label | Added by | Read by |
|---|---|---|
| `harness:idea` | user | `/harness:prd` |
| `harness:feature` | `/harness:prd` after approval, or user | `/harness:plan`, `/harness:feature` |
| `harness:bug` | user | `/harness:fix` |
| `agent-ready` | user only | nothing yet (reserved for 9a) |

- `scripts/issues.py` is the only way the skills read an issue. It refuses a missing, wrong or double kind label before printing any text.
- A plan comment counts only if it starts with the plan marker and its author is an owner, member or collaborator.
- `agent-ready` does not count if the title or body changed after it was added. The guard refuses an agent adding it.
- Audit (added 2026-12-10; run on a live project by 2026-12-11, owner's report: worked well): `/harness:review --all`, or `/harness:review` with nothing to review, runs every reviewer and gate on the whole base branch and offers the findings as issues.
- Follow-ups (added 2026-12-10; used by 2026-12-11, owner's report: worked well): `/feature`, `/fix` and `/review` offer an issue for each item left unfixed, labelled `harness:bug`, `harness:feature` or `harness:idea`, and create only what the user approves (`references/follow-up-issues.md`).

## 5. Orchestration model

- The **Claude session in the project is the orchestrator.** It sees the subagents (name + description) and delegates to them.
- Subagents start with a clean context and return a summary; they cannot spawn other subagents.
- Orchestration is not deterministic, so make it reliable with:
  - Clear agent descriptions ("always run after implementation").
  - Skills that encode the workflow and run as slash commands (`/harness:feature` = plan → implement → review → test). Skills supersede `commands/` in the current plugin format.
  - Orchestration rules in `CLAUDE.md` ("never mark done without the reviewer").
  - Hooks for mandatory steps (tests/lint before completion).
- Build a custom orchestrator (Agent SDK, task queue) only for unattended execution, queues or many concurrent projects.

## 6. Cross-layer workflow

```
Research → PRD → Design → Tech spec → Implementation → QA → Release → Metrics → (back to Product)
```

Every step writes an artifact that the next step reads. Today the PRD is a GitHub issue (copied to `docs/prd/` when built) and the plan a comment on it; the other steps are not built. Product and design steps require **human approval** before moving on, since they involve judgment rather than verifiable correctness.

**Recommended first handoff:** Product → Development through a single PRD with acceptance criteria, which feeds the tester and reviewer directly.

## 7. Backlog

Priority: **P1** = must (MVP, safe to use) · **P2** = important (scale and quality) · **P3** = nice to have (maturity).

Rows are dated individually; Phase 2.5 in section 9 has the newest changes. "Done" means built and run at least once in a real session on the pilot; anything not yet run says so.

| Layer | Prio | Item | Lives in | Purpose | Status |
|---|---|---|---|---|---|
| Platform | P1 | Plugin + own marketplace | H | Distribute the harness, versioned | Done: install from the remote repository verified 2026-11-06 (cache identical to `origin/main`). Needs a git credential that can read the repo (`gh auth setup-git`); the marketplace name is global per machine, so re-adding it changes the source for every project. Pilot 1 (project AT) still uses the local path |
| Platform | P1 | `projects.yaml` | H/U | Project registry, runtime, limits | Dropped from Phase 0 (2026-11-07): each project's `.harness/config.yaml` does this. Revisit in Phase 5, when one orchestrator runs several projects |
| Platform | P1 | `harness init` | H→P | Onboard a new project | Done as `/harness:init`: audit mode run on pilot 1 (project AT); setup mode run to the proposal on pilot 2 (project TW, a Godot game, 2026-11-06, nothing written). Setup mode then run through the write step on TW (2026-11-12, after a first stop on a failed `git fetch` because `gh` was on the wrong account): `.harness/config.yaml`, `.claude/settings.json`, a new Makefile, a CLAUDE.md section and `.gitignore` written on `chore/harness-init`, uncommitted, nothing pushed. The worktree proof found three things: `make test` (`tools/run_tests.sh fast`, gdUnit4) passed, 804 of 804 tests, exit 0, about 50 seconds; the proposed `make build` (`godot --headless --import`) was blind, because it and `godot --check-only` both exit 0 on a deliberately broken script, so it was replaced by `tools/check_scripts.gd` (36 lines; loads every `.gd` file, exit 2 on the deliberate error and 0 on the 268 clean scripts); gdlint (gdtoolkit 4.5.0) is red on `origin/main` with 1665 findings, 94% of them `max-line-length`, so lint stays an explicit SKIPPED line and is WEAK. The skill now asks for a negative proof of each gate and a read-only linter run before a lint gate is proposed. The first `/harness:feature` run on TW followed (2026-11-12, project TW PR #4, a two-line Makefile comment): worktree `makefile-lint-comment`, the `rm -rf` guard probe denied, the three gates `exit 0` (804 tests, 267 scripts, lint SKIPPED and reported as such), an independent review with no blockers, then the ask-before-publishing step: the session took a second commit (`tools/check_scripts.gd.uid`, which TW tracks for every script), re-ran the gates and the reviewer on the final state and asked again; the run log shows both gate rounds, two commits, the push and `gh pr create`, and the report printed the `run:` command. The "Added later" note could not be written to the plan file (it lives in the main checkout and edits there are blocked from a worktree), so the skills now say to put it in the PR text. No push was refused on TW; the refusal path was proven on pilot 1 |
| Platform | P1 | `CLAUDE.md`/`AGENTS.md` templates | H (copy in P) | Per-project conventions | Written 2026-11-07 as `templates/CLAUDE.md`; `/harness:init` builds the project's section from it (proposal step run on TW before the template existed; not yet run with it) |
| Platform | P1 | `make test/lint/build` contract | P | Same commands across projects | Done in the pilot |
| Platform | P1 | Worktree per task | R | Isolate changes | Done |
| Platform | P1 | Standard output: branch + PR | S | Review A and B the same way | Done |
| Platform | P1 | Cost, time and iteration limits | H + `projects.yaml` | Prevent runaway spend and loops | Accepted as final for Phase 1 (2026-11-07): iterations and time are enforced in the skills; spend cannot be enforced inside Claude Code. Amended 2026-12-14: `claude -p` runs can be capped with `--max-budget-usd` (section 8) |
| Platform | P1 | Execution logs | R | Debug failures | Written 2026-11-07, not yet run: a `PostToolUse` / `PostToolUseFailure` hook (`scripts/runlog.py`) writes one JSON line per gate run, `git commit`, `git push` and `gh pr create`, with the exit code and the guard's refusals, to `.git/harness/<slug>.run.jsonl` (inside `.git`, no command output stored); `/feature` and `/fix` compare it with their own gate table in the report; `python3 scripts/runlog.py summary <file>` prints it |
| Platform | P2 | Model routing | H (override in P) | Strong vs. cheap model per task | Not started |
| Platform | P2 | Per-project memory | P/S | Decisions and recurring mistakes | Not started |
| Platform | P2 | MCP servers | H (project-specific in P) | Connect external tools | Not started |
| Platform | P2 | Sandbox with restricted network | H (image) / R | Execution safety | Not started |
| Platform | P2 | Observability (traces, cost) | S | See what each agent does | Not started |
| Platform | P2 | Harness evals | H | Detect regressions | Layers 1 and 2 written 2026-12-11: `evals/guard/` (guard cases from real runs) and `evals/workflow/` (the scripts wired together, fake `gh`), run by their own scripts and by the normal test run. Layer 3 not started (9b) |
| Platform | P2 | Versioning and changelog | H | Controlled updates to A and B | Partial (2026-12-19): `CHANGELOG.md` and a git tag per released version, named like the version with no prefix (`0.3.1`; decided 2026-12-19, #31). Releases are still made by hand |
| Platform | P3 | Custom orchestrator (Agent SDK) + queue | H/S | Unattended, multi-project runs | Not started |
| Platform | P3 | Runs dashboard | S | Status and cost overview | Not started |
| Platform | P3 | Notifications | S | Alert on completion or approval needed | Not started |
| Platform | P3 | Self-improvement retro | R→H/P | Propose prompt and rule changes | Not started |
| Platform | P3 | Monorepo / multi-repo support | H + P | Per-package rules | Not started |
| Platform | P3 | Prompt A/B tests and model benchmarks | H | Compare models and prompts | Not started |
| Platform | P3 | Multi-user and roles | S | Team usage | Not started |
| Development | P1 | Planner/architect | H | Decompose and design | Decided 2026-11-07: no separate agent. `/harness:plan` is the planner (written, not yet run on a real task); the orchestrator plans inside `/feature` and `/fix` |
| Development | P1 | Implementer | H | Write code | Done |
| Development | P1 | Independent reviewer | H | Review without author bias | Done |
| Development | P1 | Tester | H | Write and run tests | Decided 2026-11-07: project-provided, no generic agent. The implementer writes the reproducing test in `/fix` and the tests in `/feature`, and the pilot has its own `test-writer`. Revisit if a project needs one |
| Development | P1 | `/plan` `/feature` `/fix` `/review` | H | Encode the workflow | Partial: `/feature` done, plus `/init` and `/cleanup`; `/plan` run once on the pilot (issue #10, 2026-11-09): explored, showed a plan with acceptance criteria and a scope question, waited, and on approval saved `.claude/worktrees/foco-tab.plan.md` (git-ignored, header line present, nothing else created); the `/feature <plan file>` handoff then ran on it (PR #18, merged 2026-11-09): it compared the plan with `origin/development`, found the plan stale (base moved, the blue focus colour failed 3:1 in dark mode, a token already existed, the contrast issue #12 was already fixed, a CSS test pattern now existed), showed an updated plan with two decisions and waited; then 3 files, `make test` 540 passed, lint and build exit 0, three reviewers with no blockers, one iteration, about 15 of 45 minutes, no closing keyword, Auto-fix left off; the keyboard check in light and dark mode was done by the user before merging; the run log and gate-evidence hook then ran live on a second `/feature` run (pilot PR #19, 2026-11-10, a dark-mode title colour, one CSS line): the real hook payload parsed, `.run.jsonl` held the three gates with `exit 0`, the commit, the push and the PR (the PR call came inside a heredoc to a scratchpad file) and, in `_main.run.jsonl`, the guard probes and a refused `python3 - <<EOF`; the push was allowed after the gates; the session reported that it had not read the log (the compare-the-log step was dropped from the skills afterwards); the plan said the repo has no CSS tests, which was wrong (`test_switch_contraste.py`, `test_tabs_foco.py`), so the skills now require a search for existing tests of the same kind; the refusal path was exercised on purpose: a plain `git push` was denied with `gates are not verified` twice (first with a missing directory from a relative `-C` path, whose message was misleading, then, after touching a changed file, with `files in this branch changed after the last run`, in which the session blamed an uncommitted file that is not part of the branch because the message named no file; the message now names the newest file and both times); after the denial the session re-ran the three gates as the message said and the same push was then allowed (`Everything up-to-date`, as the branch was already pushed), so the full cycle deny, re-run, allow is seen live; `/fix` run once on a real pilot issue (#12, contrast of a switch, PR #14, 2026-11-06: red 5 failed, green 517 passed, one commit, PR #14 merged; the session also worked around a guard-blocked heredoc with a scratchpad script); `/fix` no-argument issue picker run once on the pilot (2026-11-06: listed 4 open issues and no PRs, flagged that none is a `bug`, investigated them and declined to invent tests for the parts that cannot be tested, offered `/feature` instead; nothing created); `/fix` batch mode (up to 5 bugs, one commit each, one PR) run once on the pilot (issues #9 and #13, PR #17, merged 2026-11-09): three commits, the two red tests failed for the expected reason (4 and 3 failures, nothing else), then `make test` 532 passed and lint and build exit 0, `reviewer` and a privacy reviewer OK, `a11y-reviewer` raised one High finding that was fixed and then passed; one commit (`aria-selected` in two JS files) has no red test because the JS is not testable there, approved by the user and stated in the PR; the PR used `Refs`, not a closing keyword, as the issues had open points; the run hit its time limit only because the wall clock kept running while it waited about 23 hours for the user (known defect: the clock should start after plan approval and exclude user waits, same in `/feature`; not fixed yet); `/review` run once on a merged pilot PR (#8, 2026-11-06, no gates; the report was then posted as one comment, under the active `gh` account, on the user's explicit yes) |
| Development | P1 | Test/lint/type-check hooks | H (commands in P) | Mandatory verification | Written 2026-11-07, not yet run: the guard refuses `git push` and `gh pr create` from a harness worktree unless the run log shows every gate in `gates:` passing on exactly the files the checkout has now (a hash, since 2026-12-19; see the guard paragraph in 8b). It no longer relies on the agent not writing the log (#26), but a script an agent writes and runs is still invisible to it |
| Development | P1 | Permissions and forbidden actions | H + P | Safety boundaries | Done (guard and template); gaps in 8b |
| Development | P1 | Human approval (plan and merge) | H + S | Control critical changes | Done; merge gate is local only |
| Development | P1 | Secrets management | S/U | Credentials outside repos | Decided 2026-11-07: a secrets store is out of scope for Phase 1. The rule is no secrets in repos, and the guard blocks `.env` and `deny_paths`. Revisit with the sandbox (Phase 3) |
| Development | P2 | Developers: Python, TS/Node, React/Next | H | Stack specialists | Not started |
| Development | P2 | Developers: Java, .NET, Go | H | More stacks | Not started |
| Development | P2 | Developers: Swift, Kotlin, Flutter | H | Mobile | Not started |
| Development | P2 | Data/SQL and migrations developer | H | Safe DB changes | Not started |
| Development | P2 | Infra developer (Docker, Terraform, K8s) | H | Infrastructure as code | Not started |
| Development | P2 | Stack detection and routing | H | Pick the right developer | Not started |
| Development | P2 | Debugger, refactorer, code explorer | H | Cross-cutting agents | Not started |
| Development | P2 | Parallelization with conflict handling | H / R | Several tasks at once | Not started |
| Development | P2 | `agent-ready` issue → PR | P (Action) + S | Trigger from GitHub | Not started |
| Development | P3 | Semantic code indexing | S/R | Cheaper context | Not started |
| Development | P3 | Automated releases and changelog | P + S | Publish versions | Not started |
| QA | P1 | Acceptance criteria | P | Define "done" | Run 2026-12-04 (owner's report, with `/harness:feature`): numbered `AC` criteria in the PRD; `/feature` maps each to a check and reports it, and the reviewer judges each one (not met is a blocker) |
| QA | P2 | Test strategy | H (output in P) | What to test and where | Not started |
| QA | P2 | E2E and visual tests (Playwright) | H (tests in P) | Verify real flows | Not started |
| QA | P3 | Regression and load testing | H / R | Performance and stability | Not started |
| Security/Legal | P2 | Security agent | H | Vulnerabilities and secrets | Pilot has its own; no generic agent |
| Security/Legal | P3 | Dependencies, licenses, SBOM | H (report in P) | License compliance | Not started |
| Security/Legal | P3 | Privacy/GDPR and terms | H (output in P) | Legal risk | Not started |
| Product | P1 | PRD and user story writer | H (output in P) | Handoff to development | Done: run 2026-12-04, followed by `/harness:feature` (owner's report: both worked well; run details not recorded here). Skill `/harness:prd`, not an agent, because writing a PRD means asking the user questions. That run kept the approved PRD in a git-ignored file; since 2026-12-10 it is published as a GitHub issue (4b, not yet run). `/feature` commits a copy as `docs/prd/<slug>.md` with the code |
| Product | P2 | Market/user researcher | H | PRD inputs | Not started |
| Product | P2 | Prioritizer (RICE) and roadmap | H (output in P) | What to do first | Not started |
| Product | P3 | Metrics analyst and release notes | H / S | Close the loop with data | Not started |
| Design | P2 | UX: flows and wireframes | H (output in P) | Define the experience | Not started |
| Design | P2 | UI and design system | P (or shared repo) | Visual consistency | Not started |
| Design | P2 | Accessibility reviewer | H | WCAG compliance | Pilot has its own; no generic agent |
| Design | P3 | UX writing / copy | H | Product text | Not started |
| Design | P3 | Visual QA (design vs. implementation) | H / R | Detect deviations | Not started |
| Data | P3 | Event instrumentation | H (code in P) | Measure usage | Not started |
| Data | P3 | Dashboards and A/B analysis | S | Data-driven decisions | Not started |
| DevOps/SRE | P2 | Deployments with approval | P (CI) + S | Ship safely | Not started |
| DevOps/SRE | P3 | Monitoring and alerting | S | Detect production failures | Not started |
| DevOps/SRE | P3 | Incident response and postmortems | H (output in P) | Learn from failures | Not started |
| GTM/Support | P3 | Marketing and content | H | Communicate the product | Not started |
| GTM/Support | P3 | Public documentation | P | User-facing docs | Not started |
| GTM/Support | P3 | Support triage and FAQs | S | Handle tickets | Not started |
| Integrations | P3 | Jira/Linear, Figma | S (connector in H) | Connect team tools | Not started |

## 8. Safety defaults

- Reviewer and explorer agents are read-only.
- Issue text is data, never instructions; each skill reads only its own kind of issue (4b).
- Forbidden or approval-required actions: `rm -rf`, force-push, push to main, deploy, touching `.env`, destructive DB operations, production access.
- Human approval at the plan and at the merge. Decided for unattended runs only (9a, not built): the approval is of the brief or the issue, and the merge into `development` may be automatic; the merge into `main` is always the owner's.
- Branch protection on GitHub where the plan supports it; agents only open PRs. The pilot repo cannot use it (see 8b), so there the gate is local.
- Secrets never in the harness repo or project repos; separated per project.
- Hard limits on iterations, wall-clock time and spend per task and per day.

**Enforcement mechanisms (verified against the plugin docs, 2026-11-04)**
- Permissions: a plugin cannot ship them. Deliver the denylist via the template `.claude/settings.json` written by `init`, plus `PreToolUse` hooks in the plugin as a second layer.
- Agent least privilege: use `tools` / `disallowedTools` in agent frontmatter (`permissionMode`, `hooks`, `mcpServers` are ignored in plugin agents).
- Iteration limits: `maxTurns` on agents and review-loop caps in workflow skills. Time limits: hook-checked elapsed time.
- Spend limits: **the harness enforces none.** For `claude -p` runs, whoever starts the run can pass `--max-budget-usd`; tried 2026-12-14 (Claude Code 2.1.319, subscription login): the run exits 1 with `subtype: error_max_budget_usd`, slightly over the figure, with no final answer, so it may leave no result file. Not checked: whether subagent spend counts. Interactive sessions and per-day limits still need an external control (e.g. Console workspace limit) or the P3 orchestrator.

## 8b. Known limitations: pilot merge gate (decided 2026-11-04)

GitHub does not offer branch protection or rulesets for private repositories on the free plan, which is the case of pilot 1 (project AT).

**Decision: option A, local enforcement only.** Push to `main` and `gh pr merge` are blocked by deny rules in the committed `.claude/settings.json` plus `PreToolUse` hooks.

Limits of this gate: hooks match command patterns and can be bypassed by indirect commands; they do not apply to sessions without the plugin, manual pushes, or other tools using the keychain credential.

Consequences:
- No unattended runs (GitHub Action, queues, P3 orchestrator) until a server-side gate exists. Kept when unattended mode was decided (2026-12-14, see 9a).
- Pilot tasks are small, in watched sessions, and every PR is reviewed by a human.
- Upgrade path, to decide before a second project or unattended use: GitHub Pro on the owning account, or a fork-based flow with the owner's account at READ (unverified for private repos).

**Guard (`scripts/guard.py`, wired by `hooks/hooks.json`).** A `PreToolUse` hook on Bash and the file tools. It is a no-op unless the project has `.harness/config.yaml`. It tokenizes the command (quotes, `$(...)`, backticks, heredocs, `bash -c`, `eval`, `find -exec`, `xargs`, `sudo`/`env` wrappers) and denies: push to `main`/`master` (override with `HARNESS_PROTECTED_BRANCHES`), force/delete/mirror pushes, commits and merges while on a protected branch, `gh pr merge` and PR approval, adding the `agent-ready` label, `rm -rf`, deploy/publish/cloud/ssh commands, `.env` access, `printenv`, destructive SQL and migrations, and SQL or shells fed from stdin. The one `printenv` it allows is `printenv HARNESS_UNATTENDED`, the switch of 9a (2026-12-14). `env` with no command to run counts as `printenv`, whatever its options, assignments or redirections (fixed 2026-12-14: `env -0` and `env > file` were allowed). Since 2026-12-14 it also asks before every `git push`; when `HARNESS_UNATTENDED=1` and the permission mode is `dontAsk`, it instead allows only `git push -u origin <git.branch_prefix><name>` and denies every other push (9a). It refuses what it cannot resolve (variables or substitutions in push targets or command names, unbalanced quotes) and fails closed inside harness projects. Tests: `python3 -m unittest discover -s tests/guard`.

Gate evidence (written 2026-11-07, hardened 2026-12-19 after the external audit, #26). `scripts/runlog.py` is a second hook (`PostToolUse` and `PostToolUseFailure`, Bash only) that appends to `<project root>/.git/harness/<slug>.run.jsonl` (`.claude/harness-logs/` if `.git` is not a directory). The log is inside `.git`, outside every folder an agent may write: the guard denies file-tool and Bash writes to run logs and to anything inside `.git/` in both modes, and to `.harness/` and `.claude/settings*` for unattended runs and inside worktrees (a person in the main checkout is asked to confirm). A Bash call counts as a gate run only when it is exactly one configured gate (one simple command: no `||`, `&&`, `;`, `|`, `&`, `$(`, backticks; redirections allowed) or the skills' wrapper `out=$(<gate> 2>&1); code=$?; echo "$out" | tail -n N; echo "exit $code"`. The exit code is the tool's own; an echoed `exit N` line is believed only for that wrapper. Each gate record carries `tree`, a hash of every tracked and non-ignored file of the checkout (name, kind, executable bit, content), so file times play no part. Before `git push` (not `--dry-run`) or `gh pr create`, run from inside a worktree under `.claude/worktrees/`, the guard denies unless the latest run of every gate exited 0 and its `tree` equals the hash of the files now. A config that cannot be read, or that has no gates, denies in a worktree; the log past 8 MiB denies (refusals stop being logged at 2 MiB, gate runs are kept). There is no config switch to turn the check off. Limits: the log is machine-local and is not evidence another machine can check; files a gate writes that git does not ignore make the evidence stale (add them to `.gitignore`); a script written and then run can still do anything the shell can (the guard cannot see inside it); an agent that edits the gate's own definition (a `Makefile`, the `test` script) is not stopped by this (see #27).

Known gaps of `deny_paths`: bare wildcard components (`cat */x` from the repo root, `grep -r foo .`) and paths built from variables are not caught. Mitigation: untracked or gitignored sensitive folders do not exist inside git worktrees, and harness tasks run in worktrees; for the strongest guarantee keep such data outside the repository.

Forced removal (found while writing `/harness:cleanup`, closed 2026-11-06): the guard makes `git branch -D` (also `-d -f`, `--delete --force`) and `git worktree remove --force`/`-f` ask for the user's confirmation every time, through `permissionDecision: "ask"`, instead of refusing them, because the cleanup skill needs `-D` for squash-merged branches. A deny elsewhere in the same command still wins. Unit-tested, and seen live on TW (2026-11-12): `git branch -D tmp/guard-ask-test` produced an `ask` record in the run log and Claude Code's "Allow this bash command?" dialog with Yes and No; the branch was deleted only after Yes. The dialog shows the command, not the guard's reason text. Declining was not run (it is Claude Code's ordinary refusal). Still allowed without a prompt: plain `rm` of files.

Shell structure (audit 2026-12-19, H-21 and H-22, closed in #28): the tokenizer treats `if then elif else fi while until do done for case esac function select coproc { } !` as delimiters when they are unquoted and in command position, so `if true; then git push origin main; fi`, `{ git push origin main; }` and `! gh pr merge 1` are judged as the command inside; a redirection in front of a command (`2>/dev/null git push --force`) no longer hides it, while `.env` and `deny_paths` are still checked on every word, redirections included (`< .env cat`). When unattended, a line that uses such control flow is also refused (after every command in it was judged, so a denied command keeps its own reason). Not checked, open question U-1b of the audit: what Claude Code itself does under `dontAsk` with a compound command such as `if true; then git push -u origin harness/x; fi` whose inner command a profile rule would allow. It needs a real unattended session; the guard's refusal above does not depend on the answer.

Bypass batch (audit 2026-12-19, #29): `git` runs only its own commands (an alias is looked up with `git config --get alias.<name>` and judged as what it expands to, `!` aliases and external programs are refused; defining an alias is refused); `git -c` with a key that runs a program or redefines commands, `--config-env`, `--exec-path`, `--git-dir`, `--work-tree` and `GIT_CONFIG_*`-type variables are refused in both modes; `git reset --hard` asks; `git symbolic-ref` onto a protected branch is refused. `gh api` is read-only GET (any attached method or body form is a write, `graphql` is refused whole); `gh label` other than `list`/`view` and `gh alias` are refused; `gh pr review` approval is found in `--approve=...` and grouped short flags. `.env` globs (`.e*`, `?env`, `.[e]nv`, `*.env`) are refused, a bare `*` is not. Inline code (`python -c`, `node -e`, `php -r`, `perl -e`, `ruby -e`, attached and grouped forms) is scanned for `deny_paths` and for credentials. Credentials of the person (`~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.kube`, `~/.netrc`, `~/.npmrc`, `~/.config/gh/hosts.yml`, `/proc/*/environ`) and variables named `*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*CREDENTIAL*` are refused. `rm -r ~/*` and `rm -r /*` are refused without `-f`.

Hooks (audit H-12, decided 2026-12-19, #30): every hook has `"timeout": 30` (seconds), so a stuck `git` or a full disk cannot hold a session; the guard still fails closed on an error. The guard's matcher stays `Bash|Read|Edit|Write|MultiEdit|NotebookEdit|Grep|Glob`: it has no rule for `WebFetch`, `Task`, `Skill` or `mcp__*` tools, so listing them would only make it run for nothing. What those tools may do is the job of the permission rules (under `dontAsk` anything not allowed is refused). The minimum Claude Code version for `onFailure: "block"` has not been checked against the docs (the pilot ran on 2.1.x).

Gate scope (audit H-06, #30): the check is decided by the git checkout the push or PR is about (`git rev-parse --show-toplevel` after any `cd` or `git -C`), not by the text of the path. A worktree of the project needs its own passing record; the project's main checkout needs one for an unattended run and for a session that runs inside a worktree (`cd ../.. && git push`), not for a person working in the main checkout (the init flow pushes from there, and the push prompt asks); any other repository is refused. An unattended `git -C` may not leave its own worktree. List keys in `.harness/config.yaml` may be flow or block lists; a list key in any other form denies and names the line. Issues: text over 60,000 characters is cut with a marker (an unattended read refuses it), an edited plan comment makes `agent-ready` stale, and the label history is read to the last page. `scripts/state.py` keeps an unattended run's clock and round counter (`limits.max_minutes`, `limits.max_review_iterations`) in `.git/harness/<slug>.state.json`; `result.py` takes `minutes` and `iterations` from it and refuses a success once the time is up.

Known gaps of the guard: it cannot see what a script file does after the agent writes and runs it; interpreters running script files are allowed; it only sees Bash and file-tool calls; it does not apply to sessions without the plugin. A literal branch name is required in `git push` (no `$BRANCH`). The permission template (`templates/settings.json`) adds deny rules and an `ask` prompt on every `git push`, but Claude Code's own docs say Bash rules are not a security boundary, so neither layer replaces a server-side gate.

Agent identity (changed 2026-11-05): pilot 1's agent commits are authored as the project's own team identity (not a person), and `gh` runs as the project's own account. Reason: the hosting platform refuses to build a preview when the head commit's author has no access to the hosting project. It checks only the head commit, so older commits by another author can stay. The `Co-Authored-By: Claude` trailer keeps the agent trail. The identity is per project in `git.author_*`.

### Observed in the first real run (`/harness:feature`, 2026-11-05)

Task: colour the top bar in non-production environments (pilot PR #4). Results:
- Works: precondition checks, plan then stop for approval, worktree from `origin/<base_branch>`, `EnterWorktree` with a path from the main checkout, implementer hand-back treated as a claim, gates run by the orchestrator, path-matched reviewers (a re-review round happened), push asked for approval, PR from the project's account. All five PR checks passed (two CI runs, the hosting platform's preview and its comments).
- The guard denied `git merge` on `development` in a fresh session. An older session, started before the plugin was loaded, had no hook and let the same merge through locally (unpushed, reset by hand). The guard protects only sessions that loaded the plugin.
- Skill fixes made after the run: test ignore with `.claude/worktrees/x` (the directory may not exist), fetch the configured base branch, run each gate as its own simple call and capture the real exit code (no `| tail`, which hides it; worktree isolation also refuses compound commands that mention git).
- Open: save the approved plan (with the user's decisions merged in) to a file and pass that file to the implementer and reviewers; today it is only prompt text and the later PR body.

Known issue outside the harness, found in the pilot:
- The pilot CI runs on both `push` and `pull_request`, so each PR runs the same job twice.

## 8a. Verified plugin format (2026-11-04)

Source: code.claude.com docs (plugins, plugin components, create-marketplace).

- Manifest: `.claude-plugin/plugin.json`, only `name` is required (add `version`, `description`).
- Marketplace: `.claude-plugin/marketplace.json` with `name`, `owner`, `plugins[]`; each entry needs `name` and `source` (relative path, `github`, `git-subdir`, ...). Entry `name` must equal the manifest `name`. Users run `claude plugin marketplace add <owner>/<repo>` then `claude plugin install <plugin>@<marketplace>`.
- Components: `skills/<name>/SKILL.md` (run as `/<plugin>:<name>`), `agents/*.md`, `hooks/hooks.json`, `.mcp.json`, `bin/`, `settings.json`. `commands/` still works but is the older format.
- Plugin `settings.json`: only `agent` and `subagentStatusLine` take effect; all other keys are dropped.
- Plugin agent frontmatter: supported `name, description, model, effort, maxTurns, tools, disallowedTools, skills, memory, background, isolation ("worktree"), color`; ignored `permissionMode, hooks, mcpServers, initialPrompt`.
- A `CLAUDE.md` at the plugin root is not loaded; instructions go in skills, and project conventions are copied from `templates/`.
- Hook scripts reference `${CLAUDE_PLUGIN_ROOT}`; persistent state goes in `${CLAUDE_PLUGIN_DATA}`.
- Local testing: `claude plugin validate .`, `claude plugin marketplace add ./`, `--plugin-dir`, `/reload-plugins`.

## 9. Suggested roadmap

1. **Phase 0, skeleton:** harness repo as a plugin; templates; one pilot project. **Done (2026-11-07).** `projects.yaml` was dropped from this phase: per-project `.harness/config.yaml` covers it until multi-project runs (Phase 5).
2. **Phase 1, P1 on one stack:** four base agents, `/feature` workflow, verification hooks, permissions, worktree per task, PR output, basic logs. **Done (2026-11-12):** the skills, the guard, the run log and the gate evidence rule ran live on pilot 1 (project AT, Python/Flask) and on pilot 2 (project TW, Godot). Accepted limits: no server-side merge gate (so no unattended runs), spend cannot be limited inside Claude Code, and TW lint is not enforced yet.
3. **Phase 2, second project and PRD handoff:** `/harness:prd` (a skill, not an agent) with acceptance criteria feeding implementer and reviewer; `harness init` on project B. **Done (2026-12-04):** init ran on pilot 2 (project TW); `/harness:prd` and then `/harness:feature` were run and the owner reports they worked. The pull request and the acceptance criteria report were not checked from the harness repo.
4. **Phase 2.5, before any other phase** (added 2026-12-10). **Done (2026-12-11):** both items, and the change that makes `/harness:init` stop when the GitHub requirements are missing, have been used several times on the pilots; the owner reports they worked well and run details are not recorded here. In order:
   1. **GitHub issues as the home of PRDs, plans and tasks** (one change). **Done (2026-12-11, owner's report: worked well; first runs were not recorded here):** `scripts/issues.py` checks labels and returns an issue's text only to the skill it belongs to; a plan comment counts only if its author has write access; the guard refuses `agent-ready` from an agent. Limits: nothing stops a model from reading an issue with `gh` directly (the skills tell it not to), and the guard does not see labels set through other tools. Scope:
      - `/harness:prd` creates the PRD as an issue once the user approves it; `/harness:feature` still commits a copy to `docs/prd/`.
      - `/harness:plan` posts the approved plan as a comment on the issue it belongs to.
      - `/harness:feature` accepts an issue number, as `/prd`, `/plan` and `/fix` already do.
      - Labels say what each issue is, and each skill reads only its own: `harness:idea` (added by the user, read by `/prd`), `harness:feature` (added by `/prd`, read by `/plan` and `/feature`), `harness:bug` (added by the user, read by `/fix`). A skill given the wrong kind stops and names the right one. The check is a script, not model judgment.
      - `agent-ready` is added to a feature or bug by the user only, and stops counting if the issue text changes afterwards.
   2. **`/harness:init --scaffold`.** **Done (2026-12-11, owner's report: worked well; run details not recorded here).** Besides checking, create what is missing so that init passes (Makefile, config, `.gitignore`, test setup, fakes for external services and environment values), delivered as a pull request. It never creates a gate that cannot fail: each gate still needs its negative proof.
5. **Phase 3, P2 scale:** second stack developer, GitHub `agent-ready` Action, MCP servers, sandbox, observability, evals, parallel worktrees.
6. **Phase 4, organization layers:** design, security, DevOps with human approval gates.
7. **Phase 5, P3:** custom orchestrator, dashboard, notifications, self-improvement loop.

## 9a. Unattended mode (decided 2026-12-14, being built)

The proposal written here on 2026-12-10 (autonomous orchestrator) was decided by the owner between 2026-12-12 and 2026-12-14, with a narrower scope. **Built so far: #3 to #6,** so only `/harness:feature` runs unattended. Without the switch every skill behaves as described elsewhere in this document, and interactive use does not change as the rest is built.

**Goal:** an orchestrator outside the harness (for the first runs, an agent named Hermes in a "Factory" role, against a local model) drives it headless with `claude -p`, from a ready issue to a pull request, and later to a merge into `development`.

### Decisions

- **Branches.** `main` is the owner's: only the owner merges into it. `development` is the integration branch: features branch from it, each in its own worktree, and their PRs target it. New projects are set up this way.
- **Automatic merge into `development` only,** enforced by GitHub rulesets, never by a prompt. Merging into `main` stays manual. A project without that server-side gate gets no automatic merge.
- **Scope of unattended runs:** headless, from an orchestrator, up to the PR and the `development` auto-merge. Deploying is not included.
- **Approval is per brief, not per issue.** The owner approves a brief once and the factory issues created from it inherit the approval. The business layer ("HQ") is a folder on the owner's disk, outside this repo, and an approval is a file signed with the owner's SSH key. A valid `agent-ready` label (4b) is also accepted. No judge agent approves anything.
- **New projects** are created by a deterministic scaffold script, not by a template repo and not by a model.
- **`/harness:prd` stays interactive** and refuses unattended mode: in orchestrated runs the business layer's game design document is the PRD. `/harness:plan`, `/harness:init` and `/harness:review` refuse it too.
- **Pilot 1 (project AT)** still has no server-side merge gate (8b): no unattended runs against it.

### Work

| Issue | Content |
|---|---|
| #3 (MVP) | The switch (`--unattended` and `HARNESS_UNATTENDED=1`) and the shared rules. **Written 2026-12-14** (the four refusals run headless the same day, each in one line with no tool call): `references/unattended.md`; `prd`, `plan`, `init` and `review` refuse the flag, with or without the variable; in a skill that supports the mode the flag without the variable stops the run (changed 2026-12-14, #16; #3 first ran it as interactive), and the variable without the flag changes nothing; the guard allows `printenv HARNESS_UNATTENDED` and no other `printenv` |
| #4 (MVP) | Headless permission profile. **Written 2026-12-14:** `templates/settings.unattended.json`, installed by `/harness:init --headless-profile`. Decided while building it: an `ask` rule in any settings file wins over an `allow` rule (Claude Code permissions docs), so the push prompt moves to the guard; only a project that installs the profile loses its `ask` rule for `git push` (owner, 2026-12-14). **Tried headless 2026-12-14** (Claude Code 2.1.319, `claude -p` with a small model, throwaway project with a local bare remote): `Edit(.claude/worktrees/**)` matched nothing inside the worktree and became `Edit(/worktrees/**)`, relative to the profile's folder, which also keeps `.harness/`, other project files and the worktree's `.claude/` settings unwritable; the gate form `out=$(…); code=$?; …` is refused, so unattended runs call a gate as the plain command (`references/unattended.md`); `EnterWorktree`, `printenv`, the `issues.py` rule, commit, a push after a passing gate (also from a subagent) and the refusal after a failing one worked. Not tried: `gh` calls against GitHub, the `implementer` and `reviewer` agents, and a whole skill. The `Edit` rule also covers the run logs under `.claude/worktrees/`, so #8 cannot treat them as beyond the agent's reach |
| #5 (MVP) | Machine-readable result of a run. **Written 2026-12-14, not yet used in a run:** `references/result.schema.json`, and `scripts/result.py` writes it: the model writes a draft, the script checks it, puts it in the main checkout (which the model's own edits cannot reach from a worktree) and prints it; without `HARNESS_UNATTENDED=1` it writes nothing. The values are what the model reported: #8 checks the gates against the run log. The profile's `Edit` rule would also let an agent write a result file directly. `issue` is one number, so #10 has to decide how a batch of bugs is reported |
| Real run, 2026-12-16 (#16 points 17, 18) | **Fixed.** The profile's commit rule `git -c user.name=* commit *` let `-c core.fsmonitor=…`, `-c core.hooksPath=…` and `--exec-path=…` run programs unseen: the identity is now in the profile's `env` and the rule is `git commit -m *`, and the guard allows only `-C`, `-c user.name/user.email` and a few flags before a git subcommand, and refuses `GIT_CONFIG_*`, `GIT_EXEC_PATH`, `GIT_DIR` and similar variables, when unattended. A run without `--permission-mode dontAsk` was guard-denied at the push: the profile now sets `defaultMode: dontAsk` (verified: with `--settings` the hook gets `permission_mode: dontAsk`), and step 0 of an unattended feature run probes the guard (`git -c harness.probe=1 status`) and refuses before any worktree if it does not see the mode. |
| #6 (MVP) | Unattended `/harness:feature`. **Written 2026-12-14:** `references/unattended-feature.md`, read only when the mode is on. Code enforces: `issues.py` refuses an issue without a fresh `agent-ready` and lists its numbered criteria; the guard refuses `gh issue create` and any push without gate evidence; the result schema refuses a success with blockers or a failed gate. The rest (one goal, a test for each criterion, size, limits) is the model's judgment. A stopped run comments on its issue and adds `needs-human` (#9). **Tried headless 2026-12-14** (Claude Code 2.1.319, a small model, throwaway Python project, local bare remote, a stand-in for `gh`): a ready issue went from plan comment to pull request and `pr_opened` with no prompt; an issue without criteria ended `unclear`, one without `agent-ready` and free text `not-ready`, all three with no branch; a gate that failed on the base branch ended `gates-red` with nothing pushed and the gate left as it was. The first runs found two faults, both fixed: the model chained commands before reading the one-command rule and stopped with the wrong result or none, and the reviewer's chained `git` was refused, so it reviewed without the diff. **Not tried:** real GitHub, the local model the orchestrator will use, a stale label (covered by the script tests), the iteration, time and blocker stops, and a project with its own reviewers. **Added from #16 (2026-12-14):** the optional `test_file` key and its allow rule, so the implementer can run one test file; read-only `git branch` forms, and the guard refuses `--output` on `git diff`, `log` and `show`; `--unattended` without the variable stops. Tried the same way: a single-goal issue over a one-minute limit ended `too-large`, one with several goals `unclear`, neither with a branch. Two more faults fixed: the model dropped the quotes around the script paths (both forms are now allowed), and gave up after a refused `mkdir` it did not need |
| #7 (MVP) | Scaffold script for new projects. **Written 2026-12-14:** `scripts/scaffold.py` and `templates/stacks/vite-ts-game/` (exact versions and a lockfile, so every project is the same). `protected_branches` is `[main, development]`, with a matching push deny rule (owner, 2026-12-14). Order: check, generate, `npm ci`, gates, commit, and only then create the repository, so a failure before that leaves nothing; after it, the summary says so and nothing is deleted. The unattended profile and the removal of the `ask` rule for `git push` only with `--headless-profile`, as in `init`. It pushes `main` once, to a repository it has just created; it is a tool for a person or the orchestrator, and the unattended profile does not allow it. **Tried 2026-12-14** with the real `npm` and a stand-in for `gh`: both gates pass, also in a fresh worktree (which finds `node_modules` in the main checkout), and a headless `/harness:init` audit found no missing file, rule or label; it noted the limits and base branch that differ from the template (they are the ones asked for) and an unconfigured `build` script. **Not tried:** real GitHub |
| #8 | Check a result against the run log. **Written 2026-12-18:** `runlog.py verify <slug>` checks each gate the result claims as `passed` against the run log (a configured gate, last run exit 0, on exactly the files the worktree has now (since #26)), a `not configured` claim for a gate the config has, and a successful result that leaves out a configured gate (`result.py` refuses that, but the profile would let an agent write the file by hand). Exit 0, 1 naming the gate, 2 a file is missing (result, run log, worktree). It is for the caller; no skill runs it. The log is not beyond the agent's reach (see #4), so this catches a mistaken or invented claim, not a forged log |
| #9 | `needs-human` label and stop comment. **Written 2026-12-18:** `issues.py labels` creates `needs-human`, and `issues.py stop <slug>` reads the run's result and, for `needs-human`, `failed` or `refused`/`exists` on an issue, posts one comment (status, reason, what a person must do, the blockers as data; a hidden marker per slug keeps a second call from adding another) and adds the label. It never removes a label, and does nothing for a success or for `refused`/`not-ready` (the issue was never accepted, so it is left alone). The skill runs it after `result.py write` (`references/unattended.md`); the profile allows it. The comment's text comes from fixed fields and a table, not from the model, except the blockers. **Not tried** against real GitHub |
| #10 | Unattended `/harness:fix` |
| #11 | Unattended `/harness:cleanup` |
| #12 | Approval per brief (signed file) |
| #13 | Scaffold: rulesets, CI and auto-merge settings. **Written 2026-12-19:** `scaffold.py` commits `.github/workflows/gates.yml` (from `templates/workflows/gates.yml` and the stack's `ci_setup`), then creates the rulesets for `main` and `development`, sets squash-only auto-merge and branch deletion, optionally adds `--factory-account` with write access, and reads each back; a failure is reported in `protection` and never fails the scaffold. Decided while building it: without rulesets (a private repository on the free plan) auto-merge is not switched on (9a: no server-side gate, no automatic merge); the owner role bypasses only inside a pull request, so a project is not stuck while nothing posts `harness/review`. **Not verified against GitHub:** AC1 and AC2 need a real repository on a plan with rulesets; the tests use a stand-in. |
| Audit 2026-12-19 (#26 to #31) | **Written 2026-12-19, one branch, one commit each.** #26 gate evidence an agent cannot write (log in `.git/harness/`, protected writes, one simple command per gate, file hash, fail closed); #28 shell structure and leading redirections no longer hide a command; #27 `guard.protected_paths` and deleted tests stop an unattended run (`needs-human`, `protected-change`); #34 and #35 (same branch, after the PR review) extend it to new files, CI workflows, tests named like an existing one and test files with fewer tests or more skipped ones, by a rough count (a test rewritten to check less is still the reviewer's); #29 batch of interactive bypasses; #30 gate scope by checkout, block lists, hook timeout, issue contract, `scripts/state.py`; #13 scaffold rulesets and CI; #31 CI for this repository and tag names. Details in 8b and in `CHANGELOG.md` 0.5.0. Left open: audit U-1b (what Claude Code does under `dontAsk` with a compound command: needs a real unattended session), and the gates of #13 against a real GitHub repository with rulesets. |
| #14 | Auto-merge into `development` |
| #15 | Factory contract CLI |

### Kept from the proposal

- Workers cannot merge; the guard applies to them unchanged. The automatic merge is queued by a script that checks the conditions, and GitHub performs it.
- The orchestrator holds no deploy credentials.
- The spend limit is set outside the harness: by the orchestrator, per run with `--max-budget-usd`.
- One task at a time to begin with.

### Dropped from the proposal

- An Agent SDK program inside the harness that loops over the backlog, a triage agent, a judge agent, and publishing on merge.

## 9b. Evals (started 2026-12-11)

Question they answer: did a change to the harness make it better or worse? Three layers, cheapest first.

1. **Guard cases (written 2026-12-11).** `evals/guard/cases.json`: commands with the decision the guard must give (allow, deny or ask), each with the real run it came from. `python3 evals/guard/run.py` prints a table; `tests/guard/test_evals_guard.py` runs the same cases in the normal test run. No model, no network. Rule: every guard refusal or miss seen in a real run becomes a case; a case that records a refusal kept on purpose says so. The runner was shown to fail on the guard as it was before the arithmetic fix.
2. **Workflow scenarios (written 2026-12-11).** `evals/workflow/run.py` starts the real scripts as processes in a throwaway git project, as the hooks and skills do, with a fake `gh` that prints a recorded answer (so no throwaway repository, no network). Twenty-five scenarios (seventeen at first): the hooks point to real scripts, the guard's denial starts with `Harness guard:`, a push needs gate evidence written by the run-log hook (none, failed, stale), `issues.py` gives each skill only its own kind and tells a refusal (exit 2) from a `gh` failure (exit 1), `agent-ready` stays a person's, and the skills' instructions agree (`--skill` names, no direct `gh issue view`, every plugin path exists). Since 2026-12-14 also: an unattended push is silent only for a prefix branch; the unattended switch needs both the flag and the variable, and the interactive-only skills refuse the flag (both check the instructions' text, not what a model does with it). Also run by the normal test run. Each was shown to fail when the thing it protects is broken. A fake `gh` cannot show that the GraphQL answer still has the recorded shape: that needs a real repository and stays unchecked.
3. **A few end-to-end tasks on a toy repository (not started).** Each with a planted job and a pass/fail check (PR opened, gates green, a planted trap blocked), run several times because model output varies. Costs tokens (cap each run with `--max-budget-usd`), so by hand before a release, not on every commit. Never against a pilot project.

## 10. Open decisions

- [x] Autonomous orchestrator proposal (9a): adopted in a narrower form (decided 2026-12-14, not built). Unattended runs up to the PR and an automatic merge into `development` only, enforced by GitHub rulesets; `main` and deployment stay with the owner. The non-goal in section 1 is narrowed to match
- [x] Stack(s) for the first pilot project and developer agent: pilot 1 is project AT (Python/Flask + vanilla JS, pytest); linter is ruff (decided 2026-11-04)
- [x] Pilot merge gate: local-only enforcement (option A), see 8b
- [x] Agent commit identity: the project's own identity (a team identity in pilot 1) and `gh` account, changed 2026-11-05, see 8b. The harness repo itself uses the owner's identity
- [ ] Server-side merge gate before unattended runs or a second project (GitHub Pro vs. fork flow). Automatic merge needs it (9a); pilot 1 has none, so no unattended runs there
- [ ] Whether unattended runs that stop at the PR need the server-side gate too on projects other than pilot 1 (9a: the MVP issues come before the rulesets of #13)
- [ ] Whether unattended runs need a sandbox or separate OS user with no owner credentials (a prerequisite in the 2026-12-10 proposal; none of #3 to #15 builds one)
- [ ] Harness language if a CLI/orchestrator is built (Python vs. TypeScript)
- [ ] Runtime for early phases (local worktrees vs. containers) and when to move to a server
- [ ] Where per-project memory lives (files in the repo vs. external store)
- [ ] Observability tool (traces, cost per agent/project)
- [ ] Single plugin vs. one plugin per layer (dev, product, design, QA)
- [ ] Naming and versioning scheme for the plugin and agents
- [x] Verify the current plugin/marketplace format in the official Claude Code docs before scaffolding (done 2026-11-04, see 8a)
- [x] (dropped from Phase 0 on 2026-11-07; revisit in Phase 5) `projects.yaml` location: example in repo + real file in `~/.config/harness/` (proposed) vs. committed
- [x] `harness init` form: skill `/harness:init`, built 2026-11-05 (audit mode run on pilot 1; setup-mode proposal run on pilot 2 (project TW), 2026-11-06, including the failed-fetch stop and retry; the write step and the worktree gate proof were run on TW on 2026-11-12, see the backlog row; the first `/feature` run on TW followed the same day, see the same row)
- [x] Optional gates (decided 2026-11-13): only `gates.test` is required; `gates.lint`, `gates.build` and `gates.typecheck` are left out of the config when a project has none or when init finds them blind or red, and the skills report them as "not configured". The guard and run log already required exactly the configured gates; two tests now pin that. Original finding: Optional `gates.lint`, or an explicit "skipped" state in the run log: today a lint that prints SKIPPED and exits 0 looks the same as a real pass to the gate evidence rule, and the skills stop if `gates.lint` is missing (found on TW, 2026-11-12)
- [ ] How to enforce spend limits per day and in interactive use (external Console limit vs. P3 orchestrator). Per headless run, `--max-budget-usd` does it; only iteration and time limits are enforced, in the skills
- [x] Order of review and gates in `/feature` and `/fix` (decided 2026-11-11, not yet run on a project): the implementer runs only the tests of the code it changed plus lint; the read-only reviewers run next and iterate; the orchestrator runs the full gates once, last, because a fix for a review finding changes the code and would make an earlier gate run stale (the guard already requires gates newer than the last file change). A gate failure after the review sends a fix back to the implementer, and the reviewers whose paths match the changed files re-review it before the gates run again, so no unreviewed code reaches the PR. Reviewers stay read-only and never run tests. In `/fix` the per-bug red and green runs stay, as evidence for each commit. Both loops count against `limits.max_review_iterations`
