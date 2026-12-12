# Using review-kit

The kit is ready to use in any repository made from this template. There is
nothing to configure.

---

## The mental model

The kit is two workflows:

1. **Review** (`/review <file>`): specialist reviewers read the file in
   parallel, each from one angle (Python correctness and quality, public-API
   consistency). Their findings are merged into one report under
   `.claude/review-reports/`, each with an ID such as `PY-3`.
2. **Apply** (`/review-apply`): the report's findings are grouped into small
   batches. After you approve the plan, each batch is applied, the tests and
   linter run, and the batch is committed only if both pass.

Reviewing is cheap and edits nothing. Applying is safe to leave running
because every commit has passed the tests, as long as the tests cover the
code being changed.

---

## A complete walkthrough

Suppose you want to improve `src/mylib/parser.py`.

### 1. Make sure the code has tests

`/review-apply` commits a change only if `pixi run test` passes. That only
protects code the tests exercise. If `parser.py` has no tests, write some
first.

### 2. Generate a review

```
/review src/mylib/parser.py
```

To review part of a file, add a scope in plain words:

```
/review src/mylib/parser.py the Parser class
/review src/mylib/parser.py lines 1-200
```

The reviewers run in parallel and the merged report is written to:

```
.claude/review-reports/src-mylib-parser-py-20260423-151200.md
```

You get back the report path and the number of findings by severity.

**You can stop here.** The report is useful on its own: read it, share it,
fix things by hand.

### 3. Read the report

```
# Review — src/mylib/parser.py

## Executive summary
...

## 🔴 Critical

### PY-1 [python] Off-by-one at interval end — src/mylib/parser.py:118
Problem: ...
Suggestion: ...

## 🟡 Medium

### API-1 [api] `path` vs `filename` across readers — src/mylib/parser.py:40
...

## 🟢 Nits
...
```

Each finding has an ID and a tag (`[python]` or `[api]`). You can use the
tags to filter what gets applied.

### 4. Apply the report

Start from a clean working tree (`git status` shows nothing), then:

```
/review-apply
```

With no report path, the newest report is used. What happens:

1. **Checks.** The tree must be clean; the tests and linter are run once to
   confirm a passing baseline. Failing tests stop the run. Failing lint is
   reported, and you can continue without the lint gate.
2. **Batch plan.** Findings are grouped into batches of at most 5, keeping
   findings on nearby lines of the same file together. Files that no test
   imports are flagged. **The plan waits for your approval**, and you can
   drop individual findings.
3. **For each batch:** the edits are made, the tests and linter run, and
   the batch is committed if both pass. On a failure, everything stops and
   you are told what failed.
4. **Progress file.** `<report>.apply-state.json` records which findings
   are done, skipped or failed, so a later run continues where this one
   stopped.

### 5. Review the commits

```bash
git log --oneline -20
```

There is one commit per batch, e.g.
`review-apply: python batch 3 — extract parse_header helpers`, and each
commit lists the IDs it applied. `git revert <sha>` undoes one batch.

---

## Flags for `/review-apply`

| Flag | Meaning | Example |
| ---- | ------- | ------- |
| *(first argument)* | Report to apply (default: newest) | `.claude/review-reports/src-mylib-parser-py-20260423-151200.md` |
| `--severity` | Severities to include (default `critical,medium`) | `--severity critical` |
| `--only-tags` | Only findings with these tags | `--only-tags python` |
| `--skip-tags` | Leave out findings with these tags | `--skip-tags api` |
| `--batch-size` | Max findings per batch (default 5) | `--batch-size 3` |
| `--skip-failed` | Also leave out findings that failed before | `--skip-failed` |
| `--dry-run` | Show the batch plan, make no edits | `--dry-run` |
| `--yes` | Don't wait for approval of the plan | `--yes` |
| `--no-tests` | **Escape hatch**: no test gate; asks for confirmation | `--no-tests` |

Severities can also be given as `🔴,🟡,🟢`.

---

## Common workflows

**Critical issues first, then the rest.**

```
/review src/mylib/parser.py
/review-apply --severity critical
# inspect the commits
/review-apply --severity medium --only-tags python
```

Each run uses the same report; findings already applied are skipped.

**Just the report.**

```
/review src/mylib/parser.py
```

and work from the file under `.claude/review-reports/`.

**A batch failed.**

The run stops and shows the first ~50 lines of the failure. Then either:

1. fix it by hand and commit, mark those findings `done` in the progress
   file, and run `/review-apply <report>` again; or
2. discard the batch with `git restore <files>` and run
   `/review-apply <report> --skip-failed` to continue past it.

**Re-review after applying fixes.** Run `/review <file>` again. It writes a
new report; old reports and progress files are kept.

---

## What each reviewer looks at

| Tag        | Reviewer file                       | Focus |
| ---------- | ----------------------------------- | ----- |
| `[python]` | `code-python-reviewer.md`           | Correctness, including coordinate conventions, numerical stability, float comparison, reproducible randomness, units and integer overflow; long functions, repeated patterns, input validation, type hints, docstrings, numpy/pandas use, error handling. |
| `[api]`    | `code-api-consistency-reviewer.md`  | Public surface only (signatures and docstrings): argument names, defaults, symmetry, return values, argument order. |

The reviewer files are plain markdown in `.claude/agents/`. Edit them to
change what they check; the next `/review` uses your changes.

---

## Troubleshooting

**"`/review-apply` refuses to run because the tree is dirty."**
Commit or stash your work. The kit will not mix its edits with yours.

**"`.claude/review-reports/` shows up in `git status`."**
Add `.claude/review-reports/` to `.gitignore` (this template already does).

**"Baseline tests fail before any edits."**
Your tests were already failing. Fix them first, then run again.

**"The batches are too big."**
Use a smaller `--batch-size`, or `--only-tags` / `--severity` to apply fewer
findings at a time.

**"I want to stop in the middle."**
Interrupt Claude Code as usual. The progress file is written after every
committed batch, so the next run resumes after the last commit; the batch
that was in progress is tried again.

**"I used `--no-tests` and now the tests fail."**
The commits made without tests have `[no-tests]` in their title. Find the
batch with `git log` and undo it with `git revert <sha>`.
