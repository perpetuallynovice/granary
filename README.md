<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="app/assets/brand/granary-logo-white.svg">
    <img src="app/assets/brand/granary-logo.svg" alt="Granary" width="360">
  </picture>
</h1>

A private dashboard for the money of one person or a household. It runs on your own Mac and
keeps your data there.

It shows where money goes and comes from by month, category, account, person and place, who
carried which costs, what you own, and trips on a map. It converts currencies at the rate of
each day, finds transfers between your own accounts, and looks for purchases that arrived
twice.

## Look before you install

- **It is a hobby project.** One person makes it for their own use, and it comes without any
  warranty. Check important figures against your bank.
- **It needs a Mac** and Python 3.14. The app itself is ordinary Python and may start
  elsewhere, but nobody has tried, and the daily sync is made for macOS only.
- **You install it in Terminal**, with about ten commands to copy. `docs/SETUP.md` explains
  each one.
- **It has no password** and is made for one computer. Do not put it on the internet.

## Which banks work

| | Files (CSV) from the bank | By themselves, through a service |
| --- | --- | --- |
| Capital One 360 checking, Capital One credit card | yes | SimpleFIN |
| Schwab checking | yes | SimpleFIN |
| Schwab brokerage | yes (history) | SimpleFIN (balance and holdings) |
| Sparkasse checking (Germany) | yes | Enable Banking |
| easybank credit card (Germany, easybank.de) | yes | no |

**With another bank** you can type entries by hand, but not load its files yet. Syncing alone
is not enough either: before the app stores a synced row, it compares a few with a file from
the same account, to be sure which sign means money out. `CONTRIBUTING.md` says how to
describe the file of another bank.

The services are optional. Through Enable Banking the app offers banks in Germany and Austria.
SimpleFIN costs a small fee; `docs/SETUP.md` says more.

## Who sees your data

Nobody sees your transactions until you connect something. For exchange rates and places on
the map, the app asks two public services, which get only dates, currency codes and place
names. **SimpleFIN and Enable Banking see the transactions and
balances of the accounts you connect there**, because they fetch them from the bank. If you
let Claude suggest categories, Anthropic receives the rows it is shown, with your notes.
The database on your Mac is not encrypted, so turn on FileVault.

[docs/PRIVACY.md](docs/PRIVACY.md) lists who gets what, and when.

## Start

[docs/SETUP.md](docs/SETUP.md) leads from an empty folder to the open app. After installing,
this shows the app with an invented household, without touching anything of yours:

    .venv/bin/python tools/try_app.py

## More

- [CHANGELOG.md](CHANGELOG.md): what is new
- [docs/DESIGN.md](docs/DESIGN.md): how it is meant to work, and what comes next
- [docs/ADDING_A_VISUAL.md](docs/ADDING_A_VISUAL.md): add a chart of your own
- [CONTRIBUTING.md](CONTRIBUTING.md): report a problem, share an idea, describe a bank's
  file. Code from outside is not accepted for now. **Never send real bank data.**

The code is written to be read by somebody who is learning Python. It is built with Claude
Code; `CLAUDE.md` and `.specify/memory/constitution.md` hold the rules Claude works under.

## License

Copyright (C) 2026 perpetuallynovice

GNU Affero General Public License, version 3: [LICENSE](LICENSE). Whoever changes the app and
lets others use it, also over a network, has to give them the changed code. Fonts, theme, map
and other parts of other people: [NOTICES.md](NOTICES.md).
