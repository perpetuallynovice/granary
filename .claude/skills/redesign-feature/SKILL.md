---
name: redesign-feature
description: Run one feature from docs/DESIGN.md through Spec Kit up to the owner's approval, then give the goal text for building it.
argument-hint: "<feature ID, such as F18>"
disable-model-invocation: true
---

Feature ID given: `$ARGUMENTS`

## 1. Find the feature

Read `docs/DESIGN.md` (sections 13 to 15 and those the feature is about) and
`.specify/memory/constitution.md`. Look the ID up in the table in section 15. If the ID is
missing or unknown, list the IDs with their one-line descriptions and **stop**. Do nothing
else.

| ID | Touches data (back up first) | Spec approval | Build with | Reviewer |
| --- | --- | --- | --- | --- |
| F18, F19, F20, F21, F22 | yes | yes | Opus | Opus |
| F23 | no | yes | Opus | Opus |

## 2. Prepare

1. Check `git status`. If there are uncommitted changes, tell the owner and ask
   before going on.
2. Create the branch `NNN-short-name` from `main`, where NNN is the next number
   in `specs/`. Never merge and never push.
3. If the feature touches data, run `.venv/bin/python -m finance.backup`.

## 3. Spec Kit, in one go

Run `speckit-specify`, `speckit-clarify`, `speckit-plan`, `speckit-tasks`,
then `speckit-analyze`.

- In clarify, **answer the questions yourself** from `docs/DESIGN.md`. Every answer
  you had to guess goes in an **"Assumed"** list at the top of `spec.md`.
- For a new visual, the spec says what it can follow, what a click opens, and which widths
  it is made for: "half or full", or "full only" with the reason why it is unreadable at
  half width.
- What section 15 lists under "Later, without a number" is out of scope: never settle or
  build it.
- A check that needs real data is a **report command the owner runs in Terminal**. Write
  it, test it on invented data, and never run it on real data. The spec says so where it
  applies.
- The spec folder is public. It says "the owner" and holds no name, place or real amount.
- Fix what analyze finds before stopping.
- Keep steps only the owner can do out of the numbered tasks, so the goal can finish.

## 4. Stop for approval

Say where `spec.md` is, summarize the "Assumed" list, and **ask the owner to approve**. Do
not build. For a new page, show pictures or sketches with the spec.

## 5. The goal

After approval, print this filled in, for the owner to paste. Also say which model to
build with. Only the owner can set a goal.

```
/goal Every task in specs/NNN-name/tasks.md is checked off. The results of the
named test files that fit the change and the output of `ruff check` are shown
with no failures. The full suite is not run. The reviewer agent's report is
shown with no open findings. For features with pages: the
look-checker's report on <pages> is shown with no unexplained differences, or
three rounds are done and the remaining differences are listed. The
five-sentence summary is written in specs/NNN-name/summary.md and shown.
```

For a feature that touches money or stored data add: "`tests/test_sample_answers.py`
passes, so each month's totals for the sample household are unchanged, except where the
spec says they should change."

## While building

- Tests: `docs/DESIGN.md`, section 14, "Tests". Claude never runs `run_tests.py full`,
  `quick` or plain pytest over everything.
- Pictures: `.venv/bin/python tools/screenshots.py specs/NNN-name`.
  A "half or full" visual is pictured at both widths (`docs/ADDING_A_VISUAL.md`, step 5).
  Take the pictures from before the first change, too.
- Reviewer: write `git diff main` to a file in the scratchpad, then call the
  `reviewer` agent with the feature folder and that path (model Opus where the
  table says so).
- Look checker: call `look-checker` with the feature folder, the page names and the folder
  with the pictures from before.
- Add the feature's line to `CHANGELOG.md`.

## When stuck

Follow "When a build is stuck" in `docs/DESIGN.md`, section 14, without asking the owner
first. A failure that happens only sometimes counts as fixed when a test makes it happen
every time without the fix and never with it.
