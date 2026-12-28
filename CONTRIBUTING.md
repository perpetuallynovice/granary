# Contributing

This is a hobby project, looked after by one person in their free time. You are welcome to
use it, change it and share it under its license. Please do not count on quick answers.

**Code from outside is not accepted for now**, so please do not send any. That is no
judgement of your work: one person cannot check other people's code with the care that money
needs. Reports of problems, ideas and descriptions of a bank's file are very welcome.

## Never send real bank data

**No bank file, no screenshot of your own money, no database, no account number and no key**,
also not "with the names taken out". Everything written here is public and stays public.
Describe a problem in words, or show it with the invented household:

    .venv/bin/python tools/try_app.py

If you posted something real by mistake, delete it, and make a leaked key or token useless at
the service that gave it to you.

## Reporting a problem

Open an issue and say:

1. what you did, what you expected, and what happened instead;
2. the message the app or Terminal showed, after reading it for private words;
3. your macOS version, and what `.venv/bin/python --version` prints.

**A security problem** does not belong in a public issue. Use "Report a vulnerability" on the
repository's Security tab, if it is there. Otherwise open an issue that says only that you
found one, without details.

## Sharing an idea

Open an issue and say what you would like to see or do, and why. `docs/DESIGN.md` says how
things are meant to work, and what comes next. Some wishes are out of scope on purpose.

## Describing a bank's file

If your bank is missing, describe its file in an issue:

1. the bank, its country, and the kind of account;
2. the names of the columns, in order, and what stands between them (a comma, a semicolon);
3. two or three **invented** rows in the same layout, with money in and money out;
4. anything unusual, such as how dates and amounts are written, or how pending rows look.

Make the rows up from nothing. Do not change real ones until they look invented. A reader is
only finished once it was tried with a real file, so a description is a start, not a promise.

## Changing your own copy

Everybody may change their own copy, and share it, under the license (`LICENSE`).

- `docs/DESIGN.md` says how things work, and why. The rules for code, money and privacy are
  in `.specify/memory/constitution.md`. The code is written for somebody who is learning
  Python.
- `finance/parsers/__init__.py` says how to add a reader for a bank's file. Keep your real
  file in `data/bank-files/`, which git ignores.
- `docs/ADDING_A_VISUAL.md` shows how to add a chart.
- `.venv/bin/ruff check .` and `.venv/bin/python tools/run_tests.py quick` check your changes.
