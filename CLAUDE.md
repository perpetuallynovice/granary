# Granary

A private, local household finance dashboard (Python, SQLite, Dash) for one person or
several. The code is written for a reader who is learning Python and comes back to it
later to learn from it.

## Always follow

The project constitution is loaded below. It sets the coding style (written
for a novice reader), the money rules, privacy rules, and scope. Follow it in
every session, including ones that don't use Spec Kit.

@.specify/memory/constitution.md

## Where things are

- `docs/DESIGN.md`: how the app is meant to work and why, how the work is run, the next
  features, and dated decisions. Read the part you need before any feature. The
  constitution outranks it.
- `docs/PRIVACY.md`: who gets to see what.
- `docs/ADDING_A_VISUAL.md`: how to add a chart, step by step.
- `docs/SETUP.md`: installing the app, connecting banks, backups.
- `specs/`: one folder per feature (spec, plan, tasks), created by Spec Kit.

"The owner" is the person who runs this repository and talks to Claude.

## This repository is public

- Building happens in the public repository. Anybody can read every file and every commit
  message in it.
- Nothing personal about a household goes into a file or a commit message: no name, home
  town, account name or real amount. Examples and tests are invented.
- Before every push, the owner runs `python tools/check_private_words.py`. Its list of
  words is `data/private-words.txt`. Claude never opens that file, and never pushes.

## Workflow

Each feature follows `docs/DESIGN.md`, "How the work is run": the owner types
`/redesign-feature <id>`. Real bank exports live in `data/bank-files/`, which Claude does
not read. A check that needs real data is a report command that the owner runs in Terminal.

Every feature adds its own entry to `CHANGELOG.md` under Unreleased before it is
merged: one plain sentence for the people who use the app. "Added" starts with a
verb ("Switch the Map between cities and countries."), "Changed" says what is
different now, and "Fixed" says what went wrong and no longer does. Never write
"You can", a name, a bank, an amount, a file name or a code word. Put what people
care about most first, and one feature in one entry. Once the repository is public,
each new entry ends with a link to its commit or pull request, and each version
links to a comparison with the one before.

## Running tests

Claude never runs `run_tests.py full`, `quick` or plain pytest over everything.
Claude runs only named test files that fit the change, once. A failed test may
be rerun alone, once. Reviewers and other agents run no tests. The owner runs the
full suite in Terminal before every push. The constitution names the one exception.

Ask the owner before changing any decision in the constitution or `docs/DESIGN.md`.
