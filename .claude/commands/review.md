---
description: Part 1 of the review kit. Fan-out review of one file by the specialist reviewers in .claude/agents/, merged into a single prioritized report with stable finding IDs in .claude/review-reports/.
argument-hint: <path/to/file> [scope, e.g. "lines 1-200" or "the Parser class"]
---

# /review

You are the orchestrator of the review kit's **Part 1**. You do NOT review the
target file yourself. Your job is to run the specialist reviewers, collect
their reports, and merge them into one prioritized report on disk.

## Step 1: Resolve the target

`$ARGUMENTS` holds the path of the file to review, optionally followed by a
scope (free text such as `lines 1-200` or `the Parser class`).

- If no path was given, stop and ask which file to review.
- Run `ls <path>` to verify the file exists. If it does not, stop and say so.
- Compute a **slug**: the path with `/` and `.` replaced by `-`
  (e.g. `src/foo/bar.py` → `src-foo-bar-py`).
- Compute a **timestamp** with `date +%Y%m%d-%H%M%S`.
- Report path: `.claude/review-reports/<slug>-<timestamp>.md`. Create the
  directory if needed. (It is git-ignored.)

## Step 2: Find the specialists

Spawn every reviewer that exists as `.claude/agents/code-*-reviewer.md`. Each
has a **tag** used in the report and by `/review-apply`, and an **ID prefix**:

| Agent file                         | Tag      | ID prefix |
| ---------------------------------- | -------- | --------- |
| `code-python-reviewer.md`          | `python` | `PY`      |
| `code-api-consistency-reviewer.md` | `api`    | `API`     |

For any other `code-<name>-reviewer.md`, use `<name>` as the tag and its
upper-cased first word as the ID prefix.

## Step 3: Spawn all specialists in parallel

In a **single message**, make one `Agent` call per specialist, with
`subagent_type` set to the agent's name and this prompt:

> Review `<path>`. Scope: <the scope from $ARGUMENTS, or "the whole file">.
> Return your report in the format your instructions specify.

Do not add other context. Do not read the target file yourself.

## Step 4: Merge into one report

When all specialists have returned:

1. **De-duplicate.** If two reviewers flagged the same problem at the same
   place, merge them into one finding carrying both tags.
2. **Assign IDs.** Number findings per prefix in the order they appear in
   the report (severity first): `PY-1`, `PY-2`, …, `API-1`, … A merged
   finding takes the ID of the reviewer listed first. IDs never change after
   the report is written: `/review-apply` uses them to track progress.
3. **Write the report** to the path from Step 1, in exactly this structure:

```
# Review — <path>

_Generated <timestamp> by /review. Scope: <scope>. Specialists: <list>._

## Executive summary
<3–5 bullets: overall health, biggest themes across reviewers>

## 🔴 Critical

### PY-1 [python] <short title> — <path>:<line>
Problem: <text>
Suggestion: <text>

## 🟡 Medium

### API-1 [api] <short title> — <path>:<line>
Problem: <text>
Suggestion: <text>

## 🟢 Nits
<every nit as a finding in the same format, so it keeps an ID>

## Cross-cutting themes
<patterns flagged by 2+ reviewers, or recurring within one>

## Canonical naming table
<from the api reviewer, verbatim. Omit this section if it did not run.>

---

_To apply findings in batches, run: `/review-apply <report path>`._
```

## Step 5: Report back

Tell the user:
- where the report was written,
- how many findings there are, by severity,
- that Part 2 is `/review-apply <report path>`.

## Rules

- Do **not** read the target file yourself and do **not** add findings of
  your own. You merge; the specialists review.
- **Do** keep every concrete `path:line` reference.
- If a severity has no findings, keep its heading with "(none)" so the
  structure is predictable.
- Every finding gets an ID and a `### <ID> [<tags>] <title> — <path>:<line>`
  heading, including nits: `/review-apply` parses these headings.
