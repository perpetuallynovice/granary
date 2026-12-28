# Design

How the app is meant to work, and why. Read the part you need before you change
something.

- `.specify/memory/constitution.md` outranks this file. It holds the rules that must never
  be broken: money, privacy, code style, tests.
- This file outranks a spec in `specs/`, and the code outranks nothing: when the code and
  this file differ, one of them is wrong, so find out which.
- `docs/PRIVACY.md` says who gets to see what.

## 1. What the app is for

A household keeps track of its money on its own computer. The app answers three questions
at a glance: how much do we have, where did the money go, and what needs my attention.
It works for one person, two, or more, with accounts at several banks and in several
currencies. It is calm: large charts, few columns, one thing at a time. It judges nobody,
works out no debt between people, and ranks nobody.

## 2. How the code is divided

| Folder | What it does |
| --- | --- |
| `finance/` | All logic: reading files, storing, counting, syncing. It never imports Dash |
| `app/` | What is on the screen. Callbacks stay thin and call `finance/` |
| `mcp_server/` | A small server the Claude app can start. It only passes requests on |
| `tools/` | For whoever builds the app: pictures, measurements, tests |
| `tests/` | Tests, on invented data only |
| `data/` | The database and the bank files. Git ignores it |

Each module begins with a text that says what it does and how it fits in. Start with
`finance/__init__.py`, `app/__init__.py` and `finance/schema.sql`.

- `app/theme.py` is the one place for colors, fonts and the look of charts and tables.
- `finance/app_name.py` is the one place for the app's name.
- `finance/web.py` is the only code that sends requests, apart from `geopy`, which looks up
  place names.
- `finance/credentials.py` is the only code that reads secrets.

## 3. How data is stored

### Layers

1. **`transactions`**: what the bank said, and what somebody typed by hand. Bank rows never
   change. A typed row can be corrected.
2. **`overrides`**: what somebody chose for one row, such as a category, a note or a place.
3. **`transaction_splits`**: the pieces of a receipt that was broken up.
4. **`v_effective_transactions`**: a view that puts all of it together. Every spending and
   income figure reads it. A broken-up receipt appears as its pieces, never also as a whole.

Why: a file can be loaded again, or a sync can repeat a row, and nothing anybody chose is
lost. Almost nothing worked out is stored. The view works it out on every read, so undoing a
choice restores every figure.

Two more views exist. `v_transactions_before_links` shows rows as if no refund were linked;
only shop memory and the code that makes the links read it. `v_refunds_when_they_arrived`
counts a linked refund on the day it came, and only Overview's switch uses it.

### Money

Whole cents plus a currency. Amounts are converted at the rate of the transaction's own day,
and the original stays. What cannot be divided evenly goes by the largest remainder method:
everyone gets the rounded-down share, then the cents left over are handed out one at a time,
in an order that never changes. A missing rate is shown as missing, never guessed.

### Changing the layout

A new database gets everything from `finance/schema.sql`. A change for databases already in
use is a numbered step in a folder `finance/migrations/`; `finance/migrations.py` explains
how. A step that has been released is never edited. A database made by an older, unpublished
version (below layout 31) is refused before anything in it changes.

## 4. How a row gets its category

The first of these that applies decides:

1. a choice by hand;
2. a confirmed transfer;
3. a rule;
4. shop memory: the category this shop always got by hand before;
5. a suggestion of Claude, when Claude knows the shop;
6. for a monthly charge, the category chosen on Settings;
7. nothing: `uncategorized`.

- **Rules** match whole words: `REWE` fits `REWE MARKT 123` and not `THE OLD BREWERY`. A
  rule can be limited to an account, a place, or money in or out. The more specific rule
  wins, then the longer text, then the older rule. A rule can send its rows to Review.
- **Shop memory** is a lookup and learns nothing. A shop with two different answers is left
  out. It never learns from its own answers or from Claude's.
- **Extra categories** help to find things. Every total uses the main category only, so money
  counts once.
- **The list of categories belongs to the household.** No code names a category or a group,
  apart from Transfer, Uncategorized and No group. Which categories count as refunds, and
  what a monthly charge gets, are settings.
- After every upload, sync and typed row, the app looks for transfers and monthly charges
  and runs shop memory. A job that fails undoes only its own work, and a warning names it.

## 5. Files from the bank

- The account decides which reader is used. A file whose columns do not fit is refused as a
  whole.
- **A row is recognised** by the bank's own number when the file has one, else by its date,
  amount and text plus a counter. So a file can be loaded twice, and two equal coffees on
  one day both count.
- Pending rows are left out and counted. A gap between a file and the last one gives a
  warning and stops nothing.
- **A new bank format** is built and tested on a real sample, never guessed
  (`finance/parsers/__init__.py`).

## 6. Bank sync

- A sync starts with the button, when the app opens, and once a day from a macOS job. Only
  one runs at a time. It never delays or stops the start of the app.
- **SimpleFIN** gives all linked accounts in one reply and allows 24 requests a day. Every
  request is counted before it is sent.
- **Enable Banking** reads a bank after somebody logged in on the bank's own page. The
  permission lasts 180 days at most, and the app warns 14 days before it ends. An automatic
  sync asks a bank at most once in 6 hours, because banks allow few visits without a person.
- **The sign check.** An account stores no synced row until at least three of them match rows
  from its file with the same sign, and more agree than disagree. Without it, one service
  that writes signs the other way round would turn all spending into income. Until then,
  balances may be saved, marked "sign not proven", and every total that uses one says so.
- **The same purchase by file and by sync** has another text and often another day. A new row
  with the same account, currency and amount, at most 5 days apart, is marked as a possible
  duplicate and left out until somebody decides. Rows that came the same way are never
  compared. Every decision can be undone.
- A sync stores nothing older than 5 days before the account's last row from a file.
- Each run is written down with a reason from a fixed list, never with a bank's own text or
  anything secret.
- After a sync the missing exchange rates are fetched once. If that fails, the sync counts.

## 7. Balances and investments

- Every sync saves each account's balance and holdings. They are only ever added.
- **Past balances are worked out on every read**: back from the nearest later known balance,
  or forward from the last one. A brokerage account has known values only, and between two of
  them the money moved plus an even share of the rest. Such days are called estimates.
- In an account with bank rows, cash typed by hand does not touch the balance: that money
  never went through the bank.
- **A brokerage account's rows** (`investment_activity`) are no spending and no income.
  Transfer matching reads its deposits and wires to find the other half of a bank transfer.
- Somebody can say what a deposit or a wire was: income, a gift, or sent to a person. The
  app never guesses it. What nobody has explained is counted and named on the page.
- A brokerage account can be divided into current use and short-term savings, by holding or by
  one percentage. That changes only "What the money is for". An account can also be marked as
  long-term.

## 8. Transfers, refunds, deleted rows

- **A transfer** between two own accounts is neither spending nor income. The app looks for
  opposite amounts within a few days. Between two currencies it only suggests: within 7
  days, from 100.00 on, at most 3% apart.
- **A refund is never income.** Money in is a refund on a credit card, and in a refund
  category on any account. Otherwise it is income, unless somebody says something else.
- **A refund can be linked to its purchase.** It then counts in the purchase's month,
  category and people, so the two cancel out. Before linking, a window shows every month that
  changes. The app suggests a purchase and never links by itself. A linked row cannot become
  a transfer, a sold item or a duplicate until it is unlinked.
- **Breaking up a receipt** works only when the pieces add up exactly. A refund of a whole
  receipt is shared by what is left of each piece.
- **Deleting marks a row and never erases it**, because the bank would send it again. A row
  that arrives later with the same account, currency and amount, at most 5 days apart, is
  left out too, and the app names it. The price: a real second purchase in those days is left
  out until somebody presses "Count this one".
- **Items** connect a purchase with its later sale across years. Each row stays on its own
  date. What a sale brings is shown apart from what somebody earned.

## 9. People

- People are rows in the database. Accounts, stays, flights and corrections point to a set of
  one or more people. Several people together are "Joint", never one more person.
- Somebody who moved out keeps everything, gets grey shades and goes to the end.
- **While there is one person, nothing compares people**: no chart, column or switch with
  names. Nothing stored changes, and all of it comes back with a second person.
- **Who paid** counts what each person paid, plus what they sent another person, minus what
  they received. A refund that arrived with somebody else counts as money the buyer sent.
- **Who carried what** shows from a chosen day on what each person paid, whose costs those
  were, and their income. It shows no difference and no debt: it should help people to talk
  and is no bill. A cost is for everybody unless somebody chose otherwise. Who "everybody" is
  goes by the order in which rows reached the app, so somebody who joins changes nothing that
  was there before.
- A typed estimate of spending outside the app counts there only, and the figure says so.

## 10. Places, flights and the Map

- A stay says who was where, from when to when. A row's place is the one chosen by hand, else
  the stay of the person who paid. It is worked out on every read.
- A flight's cost is what its linked rows cost. A flight of several people is shared equally,
  whoever paid.
- The app draws the Map itself, from a stored outline. Dragging and zooming ask nothing of
  Python and nothing of the internet. Bubbles show the average spending per week and the
  total. Upcoming flights are the only red thing. Words never overlap.

## 11. The pages

| Tab | Pages |
| --- | --- |
| Overview | One list of visuals, each with its own dates |
| Transactions | All, Review, Duplicates, Transfers, Items, Places & flights |
| Investments | One page. Savings projections is out of the menu until Goals replaces it |
| Data Management | Sync & upload, Categories & rules, Accounts, Connections |
| The gear | Settings: people, the starting day of Who carried what, categories for refunds and monthly charges, shortcuts |

- What is done every week stands on top; what is done twice a year is folded away.
- Something that needs a person shows as a yellow dot in the menu and one line with one button
  on its page. A job that stopped is never silent.
- A choice that moves many past figures shows them first and waits for Confirm. Almost all
  choices can be undone. Merging two categories cannot, so the app makes a backup before it.
- Charts show dollars. Lists show each row in its own currency.
- Dates, person and other choices live in the browser. Data never does.
- On a chart over time, dragging sideways zooms in, and "Show all" goes back.

**Which rows show what when they are opened** (`app/components/opened_row.py`): every row has
its text, note, group, account and date, and Delete as its last line; a row that is no
transfer also has its place, and with two or more people who paid it and who funded it; a cost
says whom it is for; money in says what it counts as, and whether it was a gift; an amount in
another currency shows the converted one; the lines for refund, item, breaking up and transfer
partner stand there only when they apply; and a marked row of a brokerage account can only be
read, with a link to the page where its mark is changed.

### Look

- Page `#eef0f1`, cards white, text `#17241e`, green `#1d7a50` for buttons, yellow only for what
  is waiting, red only for upcoming flights. All of it is in `app/theme.py`.
- Fraunces for headings, large totals and the tabs of the top bar, Figtree for everything
  else. Both are stored in the app, so no page fetches a font.
- Each person has a color family for all their accounts; joint money has its own. No category
  group uses a person's main color.
- No sideways scrolling at any width. No animation when the computer asks for none.

## 12. Visuals

A **visual** is any chart, drawing or table on a page. `docs/ADDING_A_VISUAL.md` adds one step
by step.

- One module per visual in `app/visuals/`: how it reads, how it draws, what it is. One
  catalog lists all of them, and each page has a list of those it shows.
- Hiding, moving or repeating one never breaks another. No visual knows its neighbors, or
  whether it is first.
- Drawing never opens the database.
- Every new visual works at half and at full width. Two such neighbors share a row in a wide
  window; one alone takes the whole row. So no order leaves a hole.
- The first visual shown gives the page its heading.
- **One selection per page.** Pointing at a part highlights it everywhere, a click keeps it,
  a double click opens its transactions. Those add up to the figure that was clicked. A
  visual never goes empty because of a selection.
- What was read is kept in memory until anything in the database changes, so a kept result
  can never be old.

## 13. Rules for new code

These four are for new code, and for code a feature has to change anyway. No other file is
rewritten for them, and they add no setting and no page.

1. **People come from the database.** No code, comment or test data names a real person or
   writes an id. `finance/people.py` reads them, `app/components/people_names.py` has the
   words around a name, `app/theme.py` the colors, and `can_compare_people` says whether
   there is anybody to compare. `tests/test_no_fixed_people.py` checks it.
2. **Any number of people.** Loop over them; never assume two.
3. **One catalog of visuals, and one list per page.**
4. **One named function per condition** for showing something, such as `can_show`. It says
   whether a thing can be shown, not whether somebody wants it.

## 14. How the work is run

**Building happens in the public repository.** The private one it was copied from is an
archive. So everything written here, in a spec or in a commit message can be read by anybody:

- No name, home town, account name or real amount, in files or commit messages.
- Before every push, the owner runs `tools/check_private_words.py`.
- Code from outside is not accepted for now. Reports, ideas and descriptions of a bank's file
  with invented rows are welcome (`CONTRIBUTING.md`).
- Claude never pushes, and never reads `data/` or the secrets folder.

### The loop

1. The owner types `/redesign-feature <id>`. Claude writes a spec, a plan and tasks in
   `specs/`, answers its own questions from this file, and lists each guess as "Assumed".
2. The owner approves the spec, and anything that changes a money rule, the constitution or
   real data.
3. Claude builds on a branch of its own, after a backup if data is touched.
4. The reviewer checks the changes, the look checker the pictures. The owner looks at the
   pages, runs the whole test suite and merges.

Every feature adds one line to `CHANGELOG.md`. A check that needs real data is a report that
the owner runs in Terminal, such as `python -m finance.balance_report`.

### Tests

| When | What runs |
| --- | --- |
| During a task | The named test files that fit the change, once. A failed test may be rerun alone, once |
| At the end of a phase | `ruff check`, and the test files of any money rule, layout step or view it touched |
| After a review | The test files that fit the fixes |
| Before a push | The owner runs `tools/run_tests.py full` |

Reviewers and other agents run no tests. A test that drives Chrome is only for what cannot be
tested without a browser, and is marked `slow`. One that fails when something takes too long
is marked `stopwatch`, and runs alone.

### When a build is stuck

Call the agent `problem-solver` when the same problem is there after two attempts, when a test
fails only sometimes, before a fix that changes a money rule, a shared part or what a test
checks, and after 15 minutes without a new finding. Tell it what should happen, what happens,
the exact error, how often, what was tried and which files. Make the check it names before
its fix. Call it at most twice for one problem; then write down what is known and ask the
owner. The feature's `summary.md` lists each call.

### Pictures

`tools/screenshots.py` takes them of invented data only, at 1440 and 900 pixels. The look is
measured first (colors, fonts, no sideways scrolling, nothing cut off), then compared with the
pictures from before.

## 15. The next features

| ID | Feature | What it is for |
| --- | --- | --- |
| F18 | Any bank | A file from any bank by matching its columns once, and more banks by sync |
| F19 | Widget Overview | Choose what Overview shows, and in which order |
| F20 | Installer and first-time setup | Start without Terminal |
| F21 | Friends test | Other households try it, and what they stumble over gets better |
| F22 | Goals | Save for something, and see how far it is. It replaces Savings projections |
| F23 | Launch | Only the announcement |

All six touch data or how somebody starts, so each needs an approved spec, and is built and
reviewed with Opus.

**Later, without a number**: other AI apps, rewards, debt, hiding pages, who owes whom,
private transactions, a page about how the app works, a gallery of visuals. Nothing is built
or prepared for these.

## 16. Decisions

Newest first. A decision that changes the constitution, or adds a source outside this
computer, gets a dated entry here with its reason.

### 2026-12-28: The app is called Granary (constitution 2.18.1)

The public app needed a name that belongs to no household: a granary is where a household
keeps what it has brought in. Only the name and the path of the secrets folder changed in the
constitution, and one long line was wrapped. No rule did.

### 2026-12-28: The app goes public (constitution 2.18.0)

- **The history stays behind.** The public repository starts with one commit, because the old
  one grew around a real household. What still applied was written into this file.
- **One starting layout.** The 31 steps that built the database are one file now. A database
  below 31 is refused, since only the archive's version can bring it up to date.
- **One raw read fewer.** The report about mistyped amounts is gone, and its exception with
  it. It was made for one past mistake.
- **Nothing personal goes into git.** The owner checks this before every push with
  `tools/check_private_words.py`, whose list of words stays in `data/`.
- **Breaking rules on purpose.** To see whether the tests notice, a money rule may be broken
  on a throwaway copy outside the project. This is the one exception to running tests once.
- **Publishing the code is not hosting.** Every household runs its own copy.
- The rest of the changes to the constitution replace names, pointers to documents that stayed
  behind, and the Python version, which was 3.14 already.
