"""The `finance` package: all of the app's logic. It never imports Dash.

The `app/` folder only displays what this package
returns. Keeping logic here means it can be tested without a web page.

The modules to know first:

- `schema.sql`: every table, rule and trigger of a new database.
- `migrations.py`: the layout's number, and the steps that change it later.
- `views.sql`: the effective-transactions view, recreated on every start.
- `db.py`: opening connections and running database transactions.
- `money.py`: helpers that keep every amount in whole cents.
- `records.py`: adding accounts and transactions, and correcting them.
- `splits.py`: breaking a receipt into pieces that add up exactly.
- `queries.py`: reading rows, totals, monthly figures, and the item summary.
- `projections.py`: the savings projection's math; it never touches the database.
- `items.py`: things bought and resold, such as a couch, and their links.
- `rules.py`, `transfers.py`, `fx.py`: category rules, transfers between own
  accounts, and exchange rates.
- `break_up.py`: the Break Up window's logic (typed lines, checks, helpers).
- `split_history.py`: every version of a split, kept forever.
- `linking.py`: plan, then apply, a link between a purchase and its sale.
- `search.py`: the link picker's search over items, rows, pieces, receipts.
- `manual_entries.py`: cash entries, and fixes to manual rows.
- `sample_data.py`: the invented two-year household for tests and screens.
- `dedup.py`: fingerprints that spot rows already loaded from an earlier file.
- `uploads.py`: loading one bank file into one account, all or nothing.
- `parsers/`: one module per bank export layout, plus shared helpers.

Four ways through the code, one subject each:

How a receipt is stored and broken up: `schema.sql`, `db.py`, `money.py`,
`splits.py`, then `tests/test_splits.py`.

How a bank file is loaded: `money.py` (`parse_cents`), `parsers/common.py`,
`parsers/schwab.py`, `dedup.py`, `uploads.py`, then `tests/test_uploads.py`.

How a total is worked out: `views.sql` (the refund/income rule), `queries.py`
(`Filters`, the shared `filtered` query, then `get_spending_by_category`),
`tests/test_sample_data.py`, then `items.py` and `get_item_summary`.

How a purchase and its sale are linked: `schema.sql` (links on pieces, the
history tables, the manual-row rules), `views.sql` (the two item-link joins),
`split_history.py`, `splits.split_transaction` (follow one save: end
the old version, move the links, insert the pieces, start the new version, check
the sum), `break_up.py`, `linking.py` with its decision
table, `search.py` (`date_forms`, then `search_link_candidates`),
`queries.get_item_summary`, then `manual_entries.py`.
"""
