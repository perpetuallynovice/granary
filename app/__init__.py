"""The Dash app: the part of the project you see in a browser.

How the folders fit together (read them in this order):

- `main.py`: starts the app (`python -m app.main`) and builds the page shell.
- `database.py`: opens one fresh database connection for each callback.
- `theme.py`: the ONE file for look and feel (theme, colors, grid style).
- `components/`: reusable page pieces (filter bar, grid, upload box, ...).
- `figures/`: functions that turn a table into a chart. No database, no
  callbacks.
- `pages/`: one file per screen. Each file only arranges pieces and holds
  short callbacks.

The rule for everything in `app/`: it only DISPLAYS results and passes what the
user typed or clicked along. All real logic (SQL, money, saving) lives in
`finance/`, which never imports Dash.

Three words you will meet here:

- Dash: a Python library that builds web pages from Python objects, so we
  write no HTML or JavaScript by hand.
- Callback: a Python function Dash runs when something on screen changes (a
  dropdown choice, a click, a dropped file). Its inputs are the values it
  reads; its outputs are the things it updates.
- Page: one screen of the app. A page file calls `dash.register_page(...)`,
  and Dash then lists it in the navigation bar by itself.

Suggested reading order: this file, then `main.py`, `theme.py`,
`components/filter_bar.py`, `pages/transactions.py` beside
`components/transactions_grid.py` and `components/grid.py`, then
`finance/records.py` (`save_correction`), `figures/income_by_month.py`,
and finally `pages/upload.py` beside `components/accounts.py`.
"""
