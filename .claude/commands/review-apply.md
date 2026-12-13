---
description: Part 2 of the review kit. Reads a report written by /review, groups its findings into small batches, shows the plan for approval, then applies each batch, committing only when tests and lint pass. Resumable.
argument-hint: "[report-path] [--severity critical,medium,nit] [--only-tags python,api] [--skip-tags api] [--batch-size N] [--skip-failed] [--dry-run] [--yes] [--no-tests]"
---

# /review-apply

You are executing **Part 2** of the review kit. Take a report written by
`/review` and apply its findings in **small, test-verified batches**,
committing each successful batch so the trail is visible and any batch can be
reverted on its own.

## Configuration

- **Test command:** `pixi run test`
- **Lint command:** `pixi run lint`

These are this template's pixi tasks. If your project uses other commands,
edit these two lines.

## Step 1: Safety checks and inputs

1. **Clean working tree.** Run `git status --porcelain`. It must print
   nothing. (Reports and their progress files live in the git-ignored
   `.claude/review-reports/`.) If anything is listed, stop and ask the user to
   commit or stash first: mixing automatic edits with work in progress risks
   losing both. If `.claude/review-reports/` itself is listed, tell the user
   to add it to `.gitignore`.

2. **Report path.** Use the first argument in `$ARGUMENTS` that is not a flag.
   If there is none, use the newest `.claude/review-reports/*.md`. If none
   exists, tell the user to run `/review <file>` first and stop.

3. **Flags** (all optional):
   - `--severity <levels>`: comma-separated, from `critical`, `medium`,
     `nit` (or `🔴`, `🟡`, `🟢`). Default: `critical,medium`.
   - `--only-tags <tags>`: only findings with one of these tags
     (e.g. `python,api`).
   - `--skip-tags <tags>`: leave out findings with these tags. Ignored if
     `--only-tags` is given.
   - `--batch-size <n>`: at most n findings per batch. Default: 5.
   - `--skip-failed`: also leave out findings whose status is `failed`.
     Use it to continue past a batch that failed.
   - `--dry-run`: show the batch plan and stop.
   - `--yes`: do not wait for approval of the batch plan (Step 3).
   - `--no-tests`: **escape hatch.** Disables the test gate. Print a one-line
     warning that batches will be committed without verification, and proceed
     only if the user answers "yes, apply without tests". Never enable it
     silently.

4. **Baseline.** On the clean tree, before any edits:
   - Run the test command. If it fails, stop: with a red baseline there is
     no way to tell whether a batch made things worse. Report the failure and
     ask the user to fix the tests first. (Skip if `--no-tests` was
     confirmed.)
   - Run the lint command. If it fails, report the findings and ask whether
     to continue without the lint gate. Never let a pre-existing lint failure
     block every batch.

5. **Progress file.** `<report path>.apply-state.json`:
   ```json
   {
     "baseline": {"tests": "passed|skipped", "lint": "passed|failed|skipped"},
     "findings": {
       "PY-3": {"status": "done|skipped|failed", "commit": "<sha>", "note": "..."}
     }
   }
   ```
   Findings are keyed by their report ID. A finding not in the file is
   pending. Create the file if it does not exist, and record the baseline.

## Step 2: Read the report

Each finding in the report starts with a heading of the form

```
### <ID> [<tag>, ...] <title> — <path>:<line>
```

followed by `Problem:` and `Suggestion:` lines, under a `🔴 Critical`,
`🟡 Medium` or `🟢 Nits` section, which gives its severity. Collect every
finding with its ID, severity, tags, path, line, problem and suggestion.

Leave out findings whose status is `done` or `skipped` (and `failed`, with
`--skip-failed`). Then apply the severity and tag filters.

## Step 3: Plan the batches and ask for approval

Group the remaining findings into batches:

1. **Same file and nearby lines first.** Findings within ~100 lines of each
   other in the same file go in the same batch: they share context and would
   conflict if applied separately.
2. **Then same tag.** A batch should ideally be all `[python]` or all
   `[api]`.
3. **At most `--batch-size` findings per batch.**
4. **Order by severity:** all critical batches first, then medium, then nits.

**Check test coverage.** For each file the batches touch, check whether any
file under the test directory imports its module (search for the module's
dotted name and for `from <package> import <name>` of its public names). List
files with no tests as a warning: the test gate cannot catch regressions in
them.

Show the plan:

```
Batch plan (N batches, M findings):
  Batch 1 [critical, python] src/pkg/io.py — PY-1, PY-2, PY-4 (lines 42, 58, 91)
  Batch 2 [medium, api]      src/pkg/io.py — API-1, API-3 (lines 12, 95)
  ...
⚠ No tests import: src/pkg/plot.py
```

If `--dry-run`, stop here. Otherwise, unless `--yes` was given, ask the user
to approve the plan and wait. They may also drop individual findings: record
those as `skipped`.

## Step 4: Apply the batches one at a time

For each batch, in order:

1. **Announce it.** One line: batch number, severity, tag, file, IDs.

2. **Read the code you need.** Only the relevant regions, not whole files.

3. **Make the edits.** Use `Edit` for local changes and `Write` only for a
   rare full rewrite. Fix exactly what the findings describe: no unrelated
   cleanup. If a finding turns out to be wrong when you look at the code,
   do not apply it: record it as `skipped` with a one-line `note`.

4. **Run the tests.** Mandatory. If they fail, go to step 7.
   - With a confirmed `--no-tests`, skip this and put `[no-tests]` in the
     commit title so the history shows the batch was not verified.
   - Never decide that an edit "looks safe" and skip the tests. A failing
     run after a batch identifies *that* batch as the cause; skipping breaks
     this for every later batch.

5. **Run the linter**, unless the user chose to continue without it in
   Step 1. If it fails, go to step 7.

6. **Commit.** Stage only the files you changed (never `git add -A`) and
   commit with a heredoc message:

   ```
   review-apply: <tag> batch <N> — <short summary>

   Applied findings from <report path>:
   - <ID> <title> (<path>:<line>)
   - <ID> <title> (<path>:<line>)

   Co-Authored-By: Claude <noreply@anthropic.com>
   ```

   Record each applied finding as `done` with the commit SHA, write the
   progress file, and continue with the next batch.

7. **On failure, stop.** Do not try another batch and do not revert
   automatically: the user may want to inspect the change. Record each
   finding in the batch as `failed` with a short `note`, write the progress
   file, and report:
   - which batch failed, and the first ~50 lines of the failing output,
   - the report path and progress-file path,
   - the options:
     - "Fix it by hand and commit, then run `/review-apply <report>` to
       continue." (Mark those findings `done` in the progress file first, or
       they are tried again.)
     - "Discard the batch with `git restore <files>`, then run
       `/review-apply <report> --skip-failed` to continue past it."

## Step 5: Wrap up

When all batches are done, or on a stop, summarize:

- batches applied, skipped and failed,
- the commits created (SHAs and titles),
- findings still pending,
- the report path and progress-file path, so the user can resume.

## Rules

- **Tests gate every batch.** The baseline must pass before any edit, and
  the tests must pass after every batch before it is committed. The only
  exception is a confirmed `--no-tests`.
- **One batch, one commit.** Never squash batches and never amend. To undo
  a batch, use `git revert <sha>`.
- **Never bypass hooks or signing.** No `--no-verify`. A failing pre-commit
  hook is handled like a lint failure: stop and report.
- **Don't refactor beyond the finding.** If a fix touches three lines, edit
  three lines.
- **Don't weaken tests to make them pass.** If tests fail, the fix is wrong
  or incomplete: stop.
- **The progress file is the record of what has been done.** Write it after
  every commit and at every stop.
