---
description: Remove finished harness worktrees and their local branches (and the saved plan files) once the work is merged. Lists what is safe to remove, asks, then removes only what the user approves. Never forces, never touches remote branches. Only the user starts it.
disable-model-invocation: true
argument-hint: [optional worktree names to consider]
---

# /harness:cleanup

Limit to these worktrees if given: **$ARGUMENTS** (otherwise consider all of them).

Worktrees made by `/harness:feature` and `/harness:init` stay in place on purpose, so work can be reviewed or continued. This skill removes the ones that are finished. You inspect first, show a table, and delete only what the user approves.

## Rules

- Run each command as its own simple Bash call. Never chain them.
- Only consider worktrees under `.claude/worktrees/` of the main checkout. Never the main checkout itself, never a worktree elsewhere.
- **Never** use `git worktree remove --force`, `git branch -D` (except the one case in step 4), `rm -rf`, wildcards or a recursive delete. Delete a plan file with a plain `rm` on its exact path.
- Never delete a remote branch, and never run anything that changes the remote. That stays with the user.
- If a tool call is denied, stop that item and report it. Never work around a denial.

## 0. Preconditions

1. Run this from the **main checkout**, in a session that did not enter a worktree. `git worktree list` prints the main checkout first; your current directory must be that path. If you are inside a worktree, stop and tell the user to start a new session in the main checkout.
2. Read `.harness/config.yaml` for `git.base_branch`, `git.branch_prefix` and `project.language`. If the file is missing, stop.
3. `git fetch origin <git.base_branch>`. Check that `gh auth status` shows an active account; if not, continue without pull request information and say so.

## 1. Inventory

Run `git worktree list --porcelain` and keep the entries under `.claude/worktrees/`. For each, collect, with a separate call per fact:

- path and branch (note a detached HEAD, a locked entry, or a missing directory);
- uncommitted changes: `git -C <path> status --short`;
- commits not on the remote: `git log origin/<branch>..<branch> --oneline` if `origin/<branch>` exists, otherwise `git log origin/<git.base_branch>..<branch> --oneline`;
- whether the branch tip is merged: `git merge-base --is-ancestor <branch> origin/<git.base_branch>` (exit 0 means merged, exit 1 means not merged and is an answer, not an error; run it as `<command>; echo "exit $?"` so it is not shown as a failure);
- the pull request, read-only: `gh pr list --head <branch> --state all --json number,state,mergedAt,headRefOid,url`.

Also list plan files `.claude/worktrees/*.plan.md` and run logs `.git/harness/*.run.jsonl` (names only) that have no worktree with the same slug. A run log is the plugin's record of a session's gates, commits, pushes and refusals; `.git/harness/_main.run.jsonl` belongs to no worktree and is never removed by this skill.

## 2. Classify

- **REMOVABLE**: no uncommitted changes, no unpushed commits, and either the tip is merged into `origin/<git.base_branch>` or the pull request is MERGED.
- **CLOSED, NOT MERGED**: the pull request was closed unmerged. The work may be abandoned or may be wanted. Never remove these unless the user names them.
- **KEEP**: an open pull request; uncommitted changes; unpushed commits; no pull request and not merged (unfinished work).
- **ODD**: detached HEAD, locked, prunable or missing directory. Report them and do not act, except that a missing directory can be cleared with `git worktree prune` after the user agrees.

## 3. Ask

Show a table: worktree, branch, class, the evidence (pull request number and state, merged yes or no, uncommitted yes or no, unpushed count) and the proposed action. Say what will be removed: the worktree directory, the local branch, the plan file and the run log. If the user wants to keep a run log to debug a failure, they say so and it stays. **Stop and wait.** Remove only what the user approves.

## 4. Remove

For each approved item, in this order, one call each:

1. `git worktree remove <path>` with no `--force`. If git refuses, report why and leave the item.
2. `git branch -d <branch>`. If git says the branch is not fully merged but the pull request is MERGED (a squash or rebase merge), you may use `git branch -D <branch>` **only** when `git rev-parse <branch>` equals the pull request's `headRefOid` and the user approved that item. The harness guard then asks the user to confirm the command once more; that prompt is expected. If it is declined, leave the branch and report it. Otherwise leave the branch and report it.
3. Delete `.claude/worktrees/<slug>.plan.md` and `.git/harness/<slug>.run.jsonl` with `rm` on those exact paths, if they exist and the user did not ask to keep the log. The guard asks you to confirm each log deletion; that is intended, the log is evidence. Approved orphan plan files and run logs are deleted the same way.

When all are done, run `git worktree prune`.

## 5. Report

Write in `project.language` from `.harness/config.yaml` (read it in step 0), narration between tool calls included, and say each thing once: give one summary, not two.

Tell the user what was removed and what was kept and why. For each removed branch that still exists on the remote (`git ls-remote --heads origin <branch>`), list it and say it has to be deleted by the user in the GitHub UI, or with the repository setting that deletes head branches after a merge. Preview deployments and preview databases may be tied to those remote branches; you cannot verify that from here, so say so. Never describe something as removed unless the command succeeded.
