## TPO Harness

<!-- Copy this section into the project's CLAUDE.md and adjust it. Keep it short: project code and stack conventions belong in the rest of CLAUDE.md, not here. -->

This section applies only when the TPO Harness plugin is installed and `.harness/config.yaml` exists.

- Work goes through the harness skills: `/harness:prd` (an idea into a PRD issue), `/harness:plan` (plan only), `/harness:feature` (new work), `/harness:fix` (bugs, test first), `/harness:review` (review a pull request). `/harness:feature` and `/harness:fix` work in their own git worktree under `.claude/worktrees/` and end in a branch and a pull request.
- "Done" means the gates in `.harness/config.yaml` (`gates:`) exit 0 and the independent reviewer reports no blocking findings. The agent's own report is not evidence.
- PRDs, features and bugs are GitHub issues, labelled `harness:feature` or `harness:bug` (`harness:idea` for ideas). Each skill reads only its own kind. Only a person adds `agent-ready`.
- Agents open pull requests only. A person reviews and merges. Agents never merge, approve, force-push, push to a protected branch, deploy, touch `.env` or run destructive database commands.
- No secrets in the repository, in commits, in pull request text or in logs.
- Commits, pull requests and reports are written in the language set in `.harness/config.yaml`.
- If the harness guard denies a command, stop and say so. Do not rephrase the command to get around it.
