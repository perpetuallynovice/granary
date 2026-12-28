# Granary Constitution

Governance rules only. Design decisions and the next features live in
docs/DESIGN.md. This file records what MUST NOT be violated, including by
accident. It is loaded into every Claude Code session through CLAUDE.md.

## CODE STYLE (THE READER IS A NOVICE)

The code is written for a reader who is learning Python and comes back to it
later to understand it. So code must teach as well as work, and it must be
checked by something other than reading (see QUALITY).

- Follow PEP 8. Format with `ruff format`; lint with `ruff check`.
- Type hints on every function signature.
- Functions are small and single-purpose (aim for under ~30 lines). Avoid
  nesting deeper than 2-3 levels; use early returns.
- Descriptive names (`last_transaction_date`, not `ltd`). Named constants
  instead of magic numbers (`GAP_WARNING_DAYS = 3`).
- Plain, readable code over clever one-liners. If a comprehension needs a
  second look, write a loop.
- Every module starts with a docstring: what it does, how it fits the app, and
  any concept a beginner needs. Every function and class has a docstring
  (Google style): purpose, arguments, return value, anything surprising.
- Comment each logical block in plain English BEFORE it, saying what it is for
  and WHY, not just restating the code. Define jargon (callback, SQL view, WAL
  mode) in one sentence the first time it appears in a file.
- No noise comments (`i += 1  # add one`). A comment must add understanding.
- Prefer the standard library and well-known packages. A new dependency needs
  a stated reason.
- No bare `except:`. Catch specific errors and raise or show clear messages.

Example of the expected level:

```python
def split_evenly(total_cents: int, parts: int) -> list[int]:
    """Split an amount into `parts` pieces that add up EXACTLY to the total.

    Dividing 10000 cents (100.00) three ways gives 3333.33 each, which cannot
    be stored as whole cents. We use the "largest remainder" method: give
    everyone the rounded-down share, then hand the leftover cents out one at
    a time.

    Args:
        total_cents: The amount to split, in cents (an integer, never a float).
        parts: How many pieces to create. Must be at least 1.

    Returns:
        A list of `parts` integers whose sum equals `total_cents`.
    """
    base_share, leftover_cents = divmod(total_cents, parts)

    # Everyone gets the base share; the first `leftover_cents` get 1 extra cent.
    return [base_share + (1 if i < leftover_cents else 0) for i in range(parts)]
```

## MONEY AND DATA INTEGRITY

- Every amount is an integer in minor units (cents) plus a currency code.
  Floats MUST NOT be used for money anywhere, including intermediate math.
- Raw bank rows are immutable. Edits go in `overrides`; receipt pieces go in
  `transaction_splits`. A re-uploaded CSV or a repeated bank sync MUST NOT
  erase user edits.
- One real transaction is stored and counted once, however it arrives: by
  CSV, by a bank sync, or by both. A suspected duplicate is marked and left
  out of the view, never deleted, and the mark can be undone.
- A transaction the user deletes is marked in a table of its own and left out of
  the view, never erased, and the mark can be taken back. A row that arrives
  later and looks like it (same account, currency and amount, at most five days
  apart) is stored, left out, and named to the user, who can count it.
- Every spending and income figure (charts, totals, transaction grids, and
  the queries behind them) reads from the `v_effective_transactions` view, so
  a split receipt is never counted twice. Eight reads use the raw tables
  instead, because they are not spending or income: `investment_activity`
  (brokerage history, never part of the view); transfer matching, which reads
  brokerage cash movements (money moved into or out of a brokerage account)
  only to find the other half of a bank transfer, never to count them;
  and to count, never to add up, deposits and wires that have no known other
  half, so that a page can say what it does not include;
  marked brokerage deposits and wires, which are added to the rows of the view
  where totals are read;
  account-freshness reads (latest stored date and its upload, which must
  ignore manual rows), including a sync's start point; and the
  possible-duplicate check and its review list, which must see the rows the
  view leaves out and compare the bank's own amounts; the list of deleted
  transactions and the check of arriving rows against them, which must see rows
  the view leaves out; and a bank sync's sign
  check and one-month check, which compare a sync's amounts with the
  account's own CSV rows only to prove that the sync's signs and rows match
  the CSV, never to count them.
- `split_transaction()` runs inside a database transaction and rolls back
  unless the pieces sum EXACTLY to the parent amount. The UI check is a
  convenience, not the guarantee.
- Transfers between own accounts are excluded from spending and income,
  including transfers between a bank account and a brokerage or retirement
  account. Only the bank half of such a pair is affected. A brokerage row
  enters income only when the user has marked it as income or a gift, and
  money sent between people only when the user has marked it as sent; never
  while it is, or may be, half of a transfer. It never enters spending, and a
  mark never changes an investment figure or a balance. Refunds are never
  counted as income.
- A typed estimate of spending counts only in "Who carried what", and every
  figure that holds one says so with its amount.
- Convert currency at the transaction's own date, keep the original amount and
  currency, and allocate converted totals with the largest remainder method.
- All SQL is parameterized (`WHERE id = ?`). SQL is never built with f-strings.
- Account balances fetched by a bank sync are kept in their own table, never
  in the view, and never count as spending or income.
- Every source uses one sign rule: money out of an account is negative,
  including credit card purchases, and a card balance owed is negative. A
  sync whose sign cannot be shown to match that account's CSV is refused.
  One exception, for balances and holdings only: while an account's sign check
  is still waiting for enough matching rows, they may be saved, marked "sign
  not proven". An account whose signs were found to be wrong saves nothing. A
  brokerage account has no rows to compare, so its balance counts as proven
  when it is zero or more. An unproven balance is never shown as a normal
  figure: every chart or total that uses it carries a mark saying so. A balance
  saved while the check was waiting counts as proven once a later sync of the
  same service, since the account was last linked, has passed the check with a
  balance of the same sign, and the account has not been refused since.
- Never invent a bank format. Each CSV parser and each bank-API reader is
  built and tested against a real sample (a file, or a saved response kept in
  `data/`).

## ARCHITECTURE

- All logic lives in `finance/`, which MUST NOT import Dash. `app/` only
  displays results and passes user input along; callbacks stay thin and call
  `finance/queries.py`, with no SQL inside callbacks.
- `dcc.Store` holds filter settings only (dates, person, currency, refund
  choice, the selected part of a chart), never data.
- One new SQLite connection per callback, WAL mode on.
- People are rows in the database (`people`), read through
  `finance/people.py`. Accounts, stays, flights and corrections point to a set
  of one or more people. No code writes a person's name, id or color, or
  assumes how many there are. No SQL file contains them either.
- Stack: Python 3.14+, SQLite, pandas, Dash, dash-ag-grid,
  dash-bootstrap-components, dash-bootstrap-templates, Plotly, geopy. A
  dependency outside this list requires amending this file first.
  - `dash-bootstrap-templates`: Plotly figure templates (and component
    styling) that match the chosen Bootstrap theme. Used in `app/` only.
  - `geopy`: one-time geocoding of place names for the map (Nominatim). Only
    the place name is sent; never amounts, descriptions, or other financial
    data. Coordinates are stored so each place is looked up once.
  - `mcp`: the Model Context Protocol library for the local MCP server that
    lets the Claude app suggest categories (see PRIVACY).
  - `PyJWT` and `cryptography`: sign Enable Banking requests with the
    application's private key (the standard library cannot do this kind of
    signing). Used in `finance/` only.
  - `playwright`: a development tool only. `tools/screenshots.py` uses it to
    drive the Chrome already on this computer and picture the app's pages, on an
    invented database with other addresses blocked. The app never imports it.
  - `pytest-xdist` (and `execnet`, which it needs): a development tool only. It
    runs the tests side by side for `tools/run_tests.py`. The app never imports
    it.
- Bank sync code lives in `finance/` like all other logic, including the
  automatic runner, which opens its own database connection and writes each
  sync in one transaction, like an upload. `app/` only offers the Sync
  button, the sync status, and the screens for linking accounts and giving
  consent.
- The MCP server lives in its own top-level folder (`mcp_server/`), outside
  `finance/` and `app/`. Like `app/`, it only passes requests to `finance/`
  functions: no SQL and no money logic inside it.

## PRIVACY

- The app runs locally. It MUST NOT be exposed to the public internet. Remote
  access, if ever needed, goes through Tailscale. A bank's login page returns
  to this computer (`localhost`), or its code is pasted in by hand; it never
  opens the app to the internet.
- `data/`, `*.db`, `.env`, and every bank CSV are git-ignored and never
  committed.
- Real transaction data MUST NOT appear in logs, test fixtures, or commits.
  Tests use invented data only. Real bank-API responses saved to build a
  reader stay in `data/`.
- Nothing personal about a household goes into git: no name, home town,
  account name or real amount, in files or commit messages. Before every push
  the owner runs tools/check_private_words.py, which looks for the words of a
  private list that stays in data/.
- Backups use SQLite's backup API, never a plain file copy.
- **Outside sources.** The app may fetch information from any outside source
  as long as every safety measure below holds. A new source needs no
  amendment, only a dated note in docs/DESIGN.md and a line in docs/PRIVACY.md
  saying what it is for, what the app sends it, and what comes back.
  - Only when a person presses a button or uploads a file, never at start-up
    or on a timer. The exceptions are bank syncing and the exchange-rate
    update that rides along with it (below).
  - Only through `finance/web.py` (plus `geopy` for place names), over HTTPS
    with certificate checks on.
  - Send the least the source needs. A public-information source (exchange
    rates, prices, place names, and the like) is sent only what it looks up
    (dates, currency codes, a ticker symbol, a place name): never an amount,
    share count, account name or number, description, person, or activity
    date.
  - A bank-data source is sent only its own credentials, the account IDs it
    issued, and date ranges. It must be a secure, established service built
    for bank data (SimpleFIN Bridge and Enable Banking qualify), and bank
    passwords are typed only on the bank's or that service's own site, never
    into this app. Two additions, only where the service needs them:
    - To start and finish a bank login that a person began with a button: the
      bank's name and country, the return address, a random check code, what
      is asked for (balances and transactions only, for a private person,
      until which date), and the one-time code the bank sends back. That
      one-time code is never logged, stored or shown.
    - To read a long reply: the page marker the service itself sent.
  - Every reply is checked before anything is stored, like a CSV: a reply of
    the wrong shape is refused, never guessed at.
  - Each source's request limits are respected.
  - In use: Frankfurter (exchange rates), Nominatim through `geopy` (place
    names), SimpleFIN Bridge and Enable Banking (bank accounts), and Schwab's
    Trader API if SimpleFIN's brokerage data falls short.
- **Automatic bank syncing.** A bank sync may also run at start-up and on a
  timer, with every outside-source measure above plus these. The timer may
  be a macOS scheduled job (launchd) that runs while the app is closed; it
  runs the same `finance/` code and touches nothing but the database and
  the secrets folder.
  - It never blocks or breaks start-up: the app opens and works even when
    the sync fails or there is no internet.
  - It runs no more often than each service allows (SimpleFIN asks for 24
    requests a day at most; a bank may limit unattended fetches to a few a
    day). Too many requests can get access cut off.
  - Only one sync runs at a time, so a timer and a button press never load
    the same rows together.
  - It never asks for a bank login. When a consent or token has run out, it
    stops for that account and the app says what to renew.
  - Each run is recorded in the database (when, which accounts, rows added,
    success or the reason it stopped), never with secrets or transaction
    text. A failure never goes to a log file with real data in it.
  - Automatic syncing can be turned off per account.
  - After a sync, automatic or not, the app may fetch the exchange rates for
    any dates it still lacks, from the exchange-rate source already in use.
    It follows every outside-source measure above (only dates and currency
    codes are sent), and it fetches at most once per sync. If it fails, the
    sync still counts and the missing rates are shown as missing, never
    guessed.
- **Secrets** (access addresses, passwords, private keys, tokens) live in
  one folder outside the project, `~/.granary/secrets/`, readable
  only by the user account that runs the app. They MUST NOT appear in git, the database,
  backups, logs, error messages, test fixtures, or anything the MCP server
  can reach. Only `finance/credentials.py` reads them and only
  `finance/web.py` sends them. An error names the service and its HTTP code,
  never an address or token. A secret that may have leaked is revoked at the
  service and replaced.
- The MCP server follows its own rule, and only while the user is using it
  from the Claude app (it never starts on its own or on a timer, and makes no
  internet connections itself). Whatever it shows Claude is sent to
  Anthropic, so it may show only these fields: description, amount,
  currency, country, notes, place name, and date. It shows them for rows
  waiting for review, and, as context for accuracy, for already-categorized
  rows from the same merchant, day, or place, plus the category list. It
  MUST NOT show account names or numbers, people (names or ids),
  balances, or anything from investments. Its only write is a category
  suggestion, which never goes into `overrides` and never outranks a choice
  made by hand.

## QUALITY

- Money logic (splits, FX, dedup, transfer matching, net and spend
  calculations) MUST have pytest tests, including awkward cases: odd cents,
  foreign currency, undo, duplicate rows.
- Work in small steps, and do not move on while tests fail.
- **Running tests.** Claude never runs `run_tests.py full`, `quick` or plain
  pytest over everything. Claude runs only named test files that fit the
  change, once. A failed test may be rerun alone, once. Reviewers and other
  agents run no tests. The owner runs the full suite in Terminal before every
  push. One exception: when a money rule is broken on purpose to see whether
  the tests notice, each break is made on a throwaway copy outside the project,
  one at a time, and runs only the test files named for it.
- New tests that drive Chrome are only for what cannot be tested without a
  browser, and few of them.
- Pin dependencies in `requirements.txt` and use a virtual environment.
- After each feature, and before it is called done, a separate agent that did
  not write the code reviews the changes against the spec and this file, with
  extra care on money logic. Fix what it finds, or tell the owner why not.
- After each feature, give the owner a summary of about five plain sentences:
  what changed, what could go wrong, and what to click to check it. Then name
  the file to read first when they want to learn how it works.
- When an automatic job (bank sync, shop memory, monthly-charge detection, and
  the like) has stopped, failed, or is waiting for approval, the app shows a
  visible warning saying so. It never stops silently.
- Ask before changing any decision recorded in this file or docs/DESIGN.md.

## SCOPE

- Out of scope until proposed and approved: public hosting, user accounts or
  sign-in beyond the person selector, mobile apps, tax reporting. Publishing
  the source code is not hosting: every household runs its own copy.
- Bank syncing through bank-data services is in scope. CSV upload stays
  available for every account as the fallback.
- Do not add abstraction, schema, or configuration in anticipation of them.
  Only these four habits are allowed, for new code: people read from the
  database through one shared place; loops over the list of people; one
  catalog of visuals, with one list per page of the visuals it shows; and one
  named function per condition for showing something (`docs/DESIGN.md`).

## Governance

Amending this file requires a version bump here and a dated note in
docs/DESIGN.md giving the reasoning. Complexity that violates a rule above is
rejected, not justified.

**Version**: 2.18.1 | **Ratified**: 2026-10-30 | **Last Amended**: 2026-12-28
