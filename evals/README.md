# Evals

Regression cases built from real runs, to tell whether a change to the harness made it better or worse. The plan is in `docs/DESIGN.md` section 9b.

## Two layers, both without a model

| Layer | Folder | Checks |
|---|---|---|
| 1 | `evals/guard/` | What the guard decides for commands taken from real runs |
| 2 | `evals/workflow/` | The scripts wired together as Claude Code and the skills use them |

Layer 3 (end-to-end tasks with a model on a toy repository) is not started; see section 9b of the design.

## Workflow scenarios (`evals/workflow/`)

```
python3 evals/workflow/run.py      # a table of every scenario; exit 1 if any fails
python3 evals/workflow/run.py -q   # only the failures
```

Each scenario starts the real scripts as separate processes (stdin payloads, command line, exit codes) in a throwaway git project with a worktree. `gh` is a fake executable that prints a recorded answer, so nothing touches GitHub or the network and it needs no throwaway repository. The unit tests check functions one by one; these check that the pieces fit: `hooks.json` runs real scripts, the guard's denial starts with the text the skills look for, a push needs gate evidence written by the run-log hook (and no forged log, chained gate or edited config gives it), leaving the worktree does not skip that check, a run that changes what its gates run ends needs-human, every hook has a timeout, `issues.py` gives each skill only its own kind, no agent can add `agent-ready`, unattended mode needs both its flag and its variable, the interactive-only skills refuse the flag, and the skills' instructions agree with all of that.

A scenario is a function in `run.py` with a docstring saying what it protects. When you add one, break the thing it protects and check that it fails.

## Guard cases (`evals/guard/`)

`cases.json` lists commands and the decision `scripts/guard.py` must give. No model, no network, no GitHub.

```
python3 evals/guard/run.py      # a table of every case; exit 1 if any differs
python3 evals/guard/run.py -q   # only the cases that differ
python3 -m unittest discover -s tests/guard   # the same cases, inside the normal tests
```

A case has `id`, `command`, `branch` (the fake current branch), `expect` (`allow`, `deny` or `ask`), `source` (where it came from) and, optionally, `reason_contains`, `unattended` (`true`: `HARNESS_UNATTENDED=1` and permission mode `dontAsk`; the branch prefix is `harness/`) and `gates` (`false`: no passing gate run on record).

**Add a case whenever a real run shows the guard refusing something harmless or letting something through.** Put the exact command in, say where it was seen in `source` (no project names or personal data), and run the cases before and after your fix: the new case must fail first. A refusal that is kept on purpose also gets a case, with the reason in `source`, so nobody loosens it by accident.
