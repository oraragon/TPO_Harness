# Changelog

All notable changes to the harness plugin. The version is the one in `.claude-plugin/plugin.json`; each released version has a git tag `vX.Y.Z`.

## Unreleased

- `scripts/scaffold.py --list` prints the available stacks, each with a description from its `stack.json` (#21).
- The `vite-ts-game` stack starts empty: a title, an empty state and one test, without the demo game (#20).

## 0.3.1 (2026-12-16)

- Fixed: the unattended commit rule let git options such as `-c core.fsmonitor=…`, `-c core.hooksPath=…` and `--exec-path=…` run programs. The identity now lives in the profile's `env`, the rule is `git commit -m *`, and the guard refuses those options and variables such as `GIT_CONFIG_*`, `GIT_EXEC_PATH` and `GIT_DIR` when unattended (#19).
- Fixed: an unattended run fails early, before any worktree, when it is not in `dontAsk` mode; the headless profile sets `defaultMode: dontAsk` (#19).

## 0.3.0 (2026-12-14)

- Added `scripts/scaffold.py`, which creates a new project from `templates/stacks/` (#18).
- Scaffolded projects get a protected `development` branch (#18).

## 0.2.0 (2026-12-14)

- `/harness:feature` can run unattended, started by another program (#17).
- Added the unattended switch and the shared rules, the headless permission profile and the result file of an unattended run (`scripts/result.py`) (#17).
- Fixed: `env` with no command is denied (#17).

## 0.1.0 (2026-12-11)

- First public release: workflow skills from PRD to pull request, implementer and independent reviewer agents, safety hooks (`scripts/guard.py`), run log and gate evidence.
