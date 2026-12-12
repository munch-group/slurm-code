# review-kit

A Claude Code workflow for reviewing a file and then applying the review's
findings in small, test-verified batches. It ships configured for this
template: it needs no setup after forking.

## Which doc do you want?

- **[USAGE.md](USAGE.md)**: day-to-day use. Walkthrough, flags, common
  workflows, troubleshooting.
- **[TEMPLATE_AUTHORS.md](TEMPLATE_AUTHORS.md)**: how the kit is put
  together, and how to adapt it (other test commands, more reviewers).

## The two commands

| Command                         | What it does |
| ------------------------------- | ------------ |
| `/review <file> [scope]`        | Runs the specialist reviewers in parallel and writes one report, with an ID for every finding, to `.claude/review-reports/`. Edits nothing. |
| `/review-apply [report] [flags]`| Groups the report's findings into small batches, shows the plan for approval, then applies each batch and commits it only if tests and lint pass. |

## How the two parts fit together

**Part 1 (`/review`)** runs two specialist reviewers on the file:

- `python`: correctness (including scientific-computing pitfalls such as
  coordinate conventions, numerical stability and reproducibility), code
  structure, type hints, docstrings, numpy/pandas use, error handling;
- `api`: consistency of the public API (argument names, defaults, symmetry,
  return values).

The orchestrator merges their findings into one report with 🔴 / 🟡 / 🟢
severities and IDs like `PY-3` or `API-1`.

**Part 2 (`/review-apply`)** reads that report, plans batches, and for each
batch makes the edits, runs `pixi run test` and `pixi run lint`, and commits
only if both pass. It stops at the first failure. A progress file next to
the report lets you resume.

**The tests are the safety net.** Part 2 can only catch regressions in code
that the tests exercise. It warns about files no test imports, but it cannot
make up for missing tests: write tests for code before letting the kit
change it.

## Layout

```
.claude/
├── agents/
│   ├── code-python-reviewer.md
│   └── code-api-consistency-reviewer.md
└── commands/
    ├── review.md         (Part 1: fan-out review)
    └── review-apply.md   (Part 2: batched apply, gated by tests)
review-kit/
├── README.md             (this file)
├── USAGE.md
└── TEMPLATE_AUTHORS.md
```

Reports and progress files go to `.claude/review-reports/`, which is
git-ignored.

## Severity rubric

- 🔴 **Critical**: incorrect results, data corruption, crashes on valid
  input, API inconsistencies that will trip users.
- 🟡 **Medium**: long functions, missing docstrings on public API,
  inefficient patterns, inconsistent defaults or naming.
- 🟢 **Nit**: style, minor naming, small simplifications.

## Design notes

- Reviewers use `model: sonnet` and only the `Glob`, `Grep` and `Read`
  tools. They cannot edit; edits happen only in Part 2.
- The orchestrator does not read the reviewed file itself, which keeps its
  context free for the reviewers' reports.
- Every finding has an ID that never changes, so Part 2 can track exactly
  what has been applied.
- One batch per commit: `git log` shows the trail, and `git revert` undoes
  any single batch.
