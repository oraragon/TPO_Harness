# Follow-up issues for what was not fixed

Used by `/harness:feature`, `/harness:fix` and `/harness:review`. Whatever a run found and did not fix would be lost with the session, so offer to turn it into issues. **Offer; never create one without the user's yes.**

## What counts

- Reviewer findings still open at the end, of any severity, from the independent and the project reviewers.
- Problems you noticed that were outside the task.
- Acceptance criteria that are `not met`, and bugs of a batch that were dropped or could not be fixed.
- A gate failure or blocking finding that stopped the run.

Leave out what was fixed during the run, findings you judged false (say which and why), and manual checks still pending (they belong in the pull request).

If there is nothing, say so and ask nothing.

## 1. Draft

One draft per item. Merge two findings only when they are the same defect (same cause and the same fix at the same place, such as one reported by two reviewers); findings that merely share a theme, a file or a severity stay separate, because each issue must be small enough for one `/harness:fix` or `/harness:feature` run. A merged draft lists every finding it covers. Each draft has exactly one of these labels:

| Label | For | Picked up by |
|---|---|---|
| `harness:bug` | Something that behaves wrongly today, including security and accessibility defects | `/harness:fix` |
| `harness:feature` | A concrete improvement or missing piece: new behaviour, missing tests, refactoring | `/harness:feature` |
| `harness:idea` | Something that needs a product decision before anyone can build it | `/harness:prd` |

Never add `agent-ready`: only a person may.

Write in `project.language`. The body must stand alone, because whoever picks it up has none of this session: what is wrong, `file:line`, severity and which reviewer or check reported it, whether this change introduced it or it already existed (or that you do not know), a suggested fix, and the pull request, or the branch and commit, where it was found. Say so if you could not confirm it. Mask personal data and secrets.

## 2. Check for duplicates

For each draft: `gh issue list --state open --search "<key words>" --json number,title`. If an open issue already covers it, drop the draft and give the user its number.

## 3. Ask

Show a table: number, title, label, severity and, for a merged draft, the findings it covers. Every finding of the run must appear in exactly one place: in the table, among those you judged false (with why), or among those you already fixed. Never leave a finding out because it is Medium or Low, or because there are many. Show the full body of any draft the user asks about. Say how many issues would be created and under which `gh` account (the active one). If the repository is public (`gh repo view --json isPrivate`) and a draft describes a security weakness, say that the issue would be visible to everyone.

Ask which to create: all, some, or none. **Stop and wait.** The user may change labels or text.

## 4. Create

Only the approved ones, at most 30 per run; if more are approved, create the first 30 in the table's order and list the rest so the user can ask for them in a second round. Write each body to a file in the session's scratchpad directory, never inside the project, then `gh issue create --title "<title>" --label <label> --body-file <file>`. If a label does not exist, tell the user, and with their yes run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/issues.py" labels`.

Report the numbers and URLs. Never close, edit, reopen, comment on or relabel existing issues.
