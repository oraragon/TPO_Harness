# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

TPO Harness is in pilot use. The repo holds the plugin (skills in `skills/`, agents in `agents/`, hooks in `hooks/`), six stdlib-only Python scripts (`scripts/guard.py`, the `PreToolUse` safety guard; `scripts/runlog.py`, the run log and gate evidence; `scripts/issues.py`, which lets each skill read only its own GitHub issues; `scripts/result.py`, which writes the result of an unattended run; `scripts/state.py`, the clock and round counter of an unattended run; and `scripts/scaffold.py`, which creates a new project from `templates/stacks/`), templates, the docs (`README.md`, `CHANGELOG.md`, `docs/DESIGN.md`), the MIT `LICENSE` and `.gitignore`. The tests are those of the scripts and permission templates plus the cases in `evals/` (guard cases and workflow scenarios): `python3 -m unittest discover -s tests/guard`. A pull request runs them on GitHub (`.github/workflows/test.yml`, the check `test`, Python 3.9 and 3.13); `claude plugin validate .` is a manual release step. There is no build system or linter. The default branch is `main`.

`docs/DESIGN.md` is the source of truth for scope, backlog (P1/P2/P3), safety defaults, roadmap and open decisions. Read it before proposing structure, and update it when decisions are made (it has an "Open decisions" checklist).

## What this repo is

A reusable multi-agent harness, packaged as a Claude Code plugin, that other project repos install. It is a dependency, not a workspace: day-to-day work happens with Claude Code opened in the *target project*, and this repo is opened only to improve the harness itself.

## Design rules to respect

- **Placement:** generic things (subagents, skills, hooks, templates) live in this repo. Anything tied to a project's code or stack lives in that project's repo. Never share state across projects.
- **Permissions are not shipped by the plugin.** A plugin's `settings.json` only honours `agent` and `subagentStatusLine`. Default permissions live as a template (`templates/settings.json`) that `/harness:init` copies into each project's `.claude/settings.json`, backed by `PreToolUse` hooks in the plugin.
- **Layout:** see `docs/DESIGN.md` section 3. `evals/` holds regression cases that need no model (see `evals/README.md`): guard cases from real runs and workflow scenarios; the end-to-end layer with a model does not exist yet.
- **GitHub is a requirement** of target projects (remote, Issues, `gh`). Skills read issues only through `scripts/issues.py` (DESIGN.md 4b).
- **Keep docs in step:** a change to a skill's behaviour or parameters also updates the skill table in `README.md`.
- **Workflows are skills, not `commands/`.** Skills supersede commands in the current plugin format; they run as `/harness:<name>`.
- **Agent frontmatter:** plugin agents ignore `permissionMode`, `hooks` and `mcpServers`. Enforce least privilege with `tools` / `disallowedTools`, and cap loops with `maxTurns`.
- **Orchestration:** the Claude session in the project is the orchestrator. Subagents start with clean context, return a summary, and cannot spawn other subagents. Use hooks and skills for what must always happen; use model judgment only for what may vary.
- **Verification over trust:** "done" is decided by tests, lint, type-check and an independent read-only reviewer, not by the implementing agent.
- **Least privilege:** each agent gets only the tools it needs.
- **Safety defaults:** agents open PRs only. The one decided exception (2026-12-14, not built; DESIGN.md 9a) is automatic merge into `development`, enforced by GitHub rulesets, never by a prompt. Merging into `main` is the owner's. Forbidden or approval-required: `rm -rf`, force-push, push to main, deploy, touching `.env`, destructive DB operations, production access. No secrets in any repo.
- **Do not** add the harness as a submodule or copy it into projects (version drift). Distribute via the plugin/marketplace.
- **Non-goals for now:** a custom orchestration runtime and fully autonomous merge/deploy. Unattended runs and auto-merge into `development` only are in scope (DESIGN.md 9a); merge into `main` and deploy are not.
- **Unattended mode must not change interactive use:** skills behave as today unless it is switched on.

## Plugin format

The plugin/marketplace format was verified against the official docs on 2026-11-04; the findings are in `docs/DESIGN.md` section 8a. Re-check the docs (code.claude.com/docs/en/plugins) if scaffolding later or if something fails validation; do not assume manifest fields from memory. Validate with `claude plugin validate .` and test locally with `claude plugin marketplace add ./`.

Pilot 1 (project AT) has a local merge gate only (deny rules plus hooks) (DESIGN.md 8b). Do not describe it as protected, and do not enable unattended runs against it.

The harness enforces no spend limit; do not claim it does. It enforces only iterations (`maxTurns`, loop caps) and time. The one spend cap is Claude Code's `--max-budget-usd`, which whoever starts a `claude -p` run passes; interactive sessions have none.
