# Security

## Reporting a problem

Please report security problems privately: on this repository's GitHub page, open the **Security** tab and choose **Report a vulnerability**. Do not open a public issue.

Include the exact command or steps, what happened, and what you expected.

## What counts

- The guard (`scripts/guard.py`) allows a command it says it refuses, or an agent can write the run log, `.harness/` or `.claude/settings*` in a way the guard says it refuses.
- A skill acts on text from someone without write access to the repository as if it were an instruction.
- A script exposes secrets.

## Known limits

The guard is a local safety net against mistakes, not a security boundary. Its known gaps are listed in [docs/DESIGN.md](docs/DESIGN.md), section 8b. For a real merge gate, turn on branch protection on GitHub.

This is an early project maintained by one person, so there is no guaranteed response time.
