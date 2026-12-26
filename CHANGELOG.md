# Changelog

All notable changes to the harness plugin. The version is the one in `.claude-plugin/plugin.json`; each released version has a git tag with that number and no prefix (`0.3.1`), as the tags on GitHub already are.

## 0.5.0 (2026-12-19)

Fixes and features from the external audit of 0.3.1 (#26, #27, #28, #29, #30), the scaffold's server-side gate (#13) and CI for this repository (#31). Behaviour changes to know about when updating: run logs moved (old ones are not read, so run the gates again once); `guard.require_gates` in the config no longer does anything; `gh api graphql` is refused even for queries; `git` aliases and unknown git commands are refused; `.harness/` and `.claude/settings*` cannot be written by an agent. Add `guard.protected_paths` to your config (see the template).

- Security (#26, audit H-01, H-02): the run log moved to `.git/harness/<slug>.run.jsonl`, out of the folders an agent can write, and the guard denies writes to run logs and `.git/` (both modes) and to `.harness/` and `.claude/settings*` (unattended runs and worktrees; a person in the main checkout is asked). A gate counts only as its own simple Bash call, or the skills' wrapper; an echoed `exit N` is believed only for the wrapper. Gate records carry a hash of the files, replacing file times and the 1-second slack. A full log, an unreadable config or a config with no gates now deny. `guard.require_gates` in the config no longer switches the check off; use `HARNESS_REQUIRE_GATES=false` in your own session. Existing logs under `.claude/worktrees/` are not read: gates must be run again once.
- Security (#28, audit H-21, H-22): the guard no longer lets shell structure hide a denied command. `if`, `while`, `for`, `case`, `function`, `{ }` and `!` are delimiters, and a redirection in front of the command (`2>/dev/null git push --force`) does not become the command. Unattended runs are also refused control flow around commands.
- Added `guard.protected_paths` (#27): an unattended run that modifies or deletes a file the gates depend on (for `vite-ts-game`: `package.json`, the Vite, Vitest, TypeScript and ESLint configs), or deletes any test file, cannot push or open a PR; it ends `needs-human` with the new reason `protected-change`. `runlog.py verify` names the same facts in a result that reports success, and an interactive push prompt names them too. Adding a file never counts.
- Security (#29, audit H-03, H-04, H-05, H-07, H-10, H-23, H-24, H-25, H-28): batch of guard bypasses closed: git aliases and unknown git commands, `gh api` write forms and `graphql`, `gh label` and `gh alias`, `.env` globs, `--approve=` and grouped flags, `php -r`, dangerous `git -c` keys and `GIT_CONFIG_*` in interactive mode, `deny_paths` in inline code, credentials outside the repo and secret-looking variables, `git reset --hard` (asks), `symbolic-ref` and `rm -r ~/*`. `gh api graphql` is now refused even for queries.
- Unattended robustness (#30, audit H-06, H-08, H-12, H-13, H-15): the gate check follows the git checkout, so `cd ../.. && git push` and `git -C ../.. push` from a worktree need evidence, other repositories are refused and an unattended `git -C` stays in its worktree; block-style lists work for `protected_branches`, `deny_paths` and `protected_paths`, and a list key in another form denies and names its line; hooks have a 30-second timeout; `issues.py` cuts text over 60,000 characters (an unattended read refuses it), treats a plan comment edited after `agent-ready` as stale and reads the whole label history; new `scripts/state.py` keeps the clock and round counter of an unattended run and `result.py` takes `minutes` and `iterations` from it.
- Added to `scaffold.py` (#13): the check workflow `gates` on pull requests into `development`, rulesets for `main` and `development`, squash-only auto-merge with branch deletion, and `--factory-account` (write access, never a bypass actor). A private repository on GitHub's free plan cannot have rulesets: the scaffold reports it in `protection` and leaves auto-merge off.
- Protected changes (#34): a new file that matches `guard.protected_paths` now counts (a second `vitest.config.*`), as do CI workflows (`.github/workflows/**`, always) and a new test with the name of an existing one. Files git does not know yet were invisible to the check before; they count now.
- Weakened tests (#35): an unattended run that leaves an existing test file with fewer tests, or with more skipped ones (`.skip`, `xit`, `@pytest.mark.skip`, `t.Skip`, `#[ignore]`…), than at the base cannot push or open a PR (a rough count, not an analysis of assertions). Editing a test so that it checks something else is still for the reviewer.
- Security (PR review): a gate started with `run_in_background` no longer counts as passed (its exit code is unknown); a push or PR is refused while the checkout has uncommitted changes (the gates ran on files that are not published); a push of a branch other than the current one is refused unattended and flagged when interactive (the gate record is the current branch's).
- Added CI for this repository (#31): the `test` check runs the unit tests, the guard cases and the workflow scenarios on Python 3.9 and 3.13 for every pull request and push to `main`. Release tags have no `v` prefix, like the existing `0.3.1`.

## 0.4.0 (2026-12-18)

- `runlog.py verify <slug>` checks a result against the run log, and `issues.py stop <slug>` comments and labels `needs-human` when an unattended run stops (#22, from #8 and #9).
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
