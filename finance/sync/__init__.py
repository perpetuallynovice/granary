"""Bank syncing: fetching new transactions from a bank-data service.

A *sync* asks a bank-data service (SimpleFIN Bridge for Capital One and
Schwab accounts; Enable Banking for the European ones) for the newest rows of each
linked account and stores them. The rows go through `uploads.load_sync`, the
same step a CSV file goes through, so a synced purchase is checked, counted
once, left out as a possible duplicate when a CSV already has it, and never
changes an edit the user made.

The parts of this package, in the order to read them:

* `reasons`: the fixed list of words that say why an account was skipped or
  stopped. Nothing a service says is ever copied into a record.
* `records`: the run records, the one-sync-at-a-time lock and the request
  counts, all stored in the database.
* `links`: which app account syncs from which service.
* `snapshots`: saves each account's balance and holdings at every sync.
* `providers`: what a service's reader must look like, and the client that
  counts every request it sends.
* `runner`: `run_sync`, the loop over the linked accounts. Start here.
* `status`: turns the records into the lines the Sync & upload page shows.
* `background`: runs a sync on a separate thread, so opening the app never
  waits for one.
* `daily_job`: installs the macOS scheduled job that syncs while the app is
  closed.
* `__main__`: the command line (`python -m finance.sync`) the daily job runs.

A sync starts in one of three ways: the Sync button on the Sync & upload page, opening
the app (in the background), or the daily job. They all call
`runner.run_sync`, and the database lock makes sure only one runs at a time.

There are two services. For SimpleFIN, `simplefin.py` sends the request and
`simplefin_reply.py` and `simplefin_balances.py` read the answer. For Enable Banking,
`enable_banking.py` and `enable_banking_reply.py` do. Tests use invented replies and a
fake service kept in `tests/`.
"""
