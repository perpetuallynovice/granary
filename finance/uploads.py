"""Loading one bank CSV file, or one bank sync, into one account, all or nothing.

This is the module the upload page calls. It ties the other pieces together:
the account says which layout its files use, a parser in `finance/parsers/`
reads the file, `dedup.py` gives every row an identity, and this module stores
the rows that are new. A *bank sync* (`load_sync`) hands over rows
already read by a bank-data service; it is checked by `sync_rows.py` and then
stored by the SAME step as a file, so the two can never drift apart.

There are two kinds of file (see `ExportFormat.kind`). A *bank* file holds
spending and income, stored in `transactions`. An *investment* file holds
brokerage history (buys, dividends, splits), stored in the separate
`investment_activity` table, which no spending or income figure ever reads.
Both kinds go through the same steps below; only the table differs.

Concepts used here:

- *All or nothing*: a file either loads completely or not at all. If row 57
  of 100 is unreadable, rows 1-56 must not be stored either, or the account
  would be left half-loaded with no easy way to tell which half.
- To get that, the work happens in two phases. First every row of the file
  is read and checked, writing nothing. Only when the whole file is known to
  be good do we open one database transaction (see `db.write_transaction`)
  and write the upload record and its rows together. If anything fails
  inside that transaction, the database rolls back every change it made.
- *Pending* rows (Schwab checking rows not yet `Posted`, easybank
  `vorgemerkt` rows, Sparkasse `Umsatz vorgemerkt` rows) are left out and
  only counted: the bank can still change their amount or description,
  which would make them look like new rows next time. Brokerage rows have
  no pending state, so all of them are kept.
- Each stored row has an identity, `(fingerprint, occurrence)`, explained in
  `dedup.py`. A row whose identity the account already has is a duplicate
  from an overlapping file and is skipped, never stored twice.
- Every batch records its *method*: how its rows arrived (`csv`, or a sync
  service). The same purchase can arrive twice, once by CSV and once by sync,
  with different text and a date a day or two apart. After the new rows are
  worked out, and before anything is written, each new bank row is compared
  with the account's rows from ANOTHER method (`duplicates.pair_new_rows`). A
  new row that looks like one of them is marked as a *possible duplicate* in
  the same transaction and is left out of every figure until the user decides. Rows
  from the same method are never compared.
- A new bank row can also look like a transaction the user DELETED. It is stored and
  left out as a copy of that one, whichever way it arrived (`deleted_copies.py`).
- A sync also has a *sync start point*: synced rows dated more than
  `SYNC_OVERLAP_DAYS` before the account's last CSV-loaded date are ignored
  (the CSV already covers them) and only counted. A CSV file never has one.
- A *gap warning* is a friendly note, not a refusal: if a new file starts
  more than `GAP_WARNING_DAYS` after the account's data ended, some days
  may never have been downloaded. The file is still loaded. Files of a brokerage
  account have a stricter rule: every day that is in no file counts, because a
  deposit on it would be unknown (see `schwab_files.py`).
"""

import dataclasses
import datetime
import sqlite3
from dataclasses import dataclass

from finance import (
    category_jobs,
    db,
    dedup,
    deleted_copies,
    duplicates,
    follow_up,
    parsers,
    queries,
    schwab_files,
    sync_rows,
)
from finance.parsers.common import (
    BANK_KIND,
    INVESTMENT_KIND,
    ExportFormat,
    ParsedActivityRow,
    ParsedBankRow,
    UploadError,
    decode_csv_bytes,
    parse_text,
)

# A new file starting more than this many days after the account's latest
# stored row gets a gap warning. The slack covers weekends
# and posting delays, when a bank often records nothing for a few days.
GAP_WARNING_DAYS = 3

# A synced row dated more than this many days before the account's last
# CSV-loaded date is ignored (the "sync start point"): the CSV
# already covers those days. It is the same number as the duplicate window, so
# the two can never drift apart.
SYNC_OVERLAP_DAYS = duplicates.DUPLICATE_WINDOW_DAYS

# The fixed SQL for each read and write below. Values are always passed
# separately with `?` placeholders, never pasted into the SQL text.
_ACCOUNT_SQL = "SELECT currency, export_format FROM accounts WHERE account_id = ?"

# The identities an account already has. Each table gets its own fixed
# SQL string: a table name can never be a `?` value, and building SQL from a
# variable would break the "no SQL from text" rule.
_EXISTING_BANK_IDENTITIES_SQL = (
    "SELECT fingerprint, occurrence FROM transactions"
    " WHERE account_id = ? AND source = 'bank'"
)
_EXISTING_ACTIVITY_IDENTITIES_SQL = (
    "SELECT fingerprint, occurrence FROM investment_activity WHERE account_id = ?"
)

# The id of the row an identity points at, used to attach a mark to a row that
# was just stored.
_ROW_ID_BY_IDENTITY_SQL = (
    "SELECT transaction_id FROM transactions"
    " WHERE account_id = ? AND fingerprint = ? AND occurrence = ?"
)

# The latest date among the account's CSV-loaded bank rows. Manual rows have no
# upload, and rows from a sync are not CSV, so neither moves it. Marked rows
# DO count: the bank did report that date. A raw read of the same kind as the
# account-freshness read in the constitution (2.1.2); no figure comes from it.
_LATEST_CSV_DATE_SQL = (
    "SELECT MAX(t.txn_date) AS latest_date FROM transactions AS t"
    " JOIN uploads AS u ON u.upload_id = t.upload_id"
    " WHERE t.account_id = ? AND t.source = 'bank' AND u.method = 'csv'"
)

_INSERT_UPLOAD_SQL = (
    "INSERT INTO uploads (account_id, uploaded_at, file_name, first_date,"
    " last_date, rows_added, duplicates_skipped, pending_skipped, method,"
    " possible_duplicates, runs_through)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

# `ON CONFLICT ... DO NOTHING` tells SQLite: if a row with this account,
# fingerprint, and occurrence is already stored, quietly skip this one
# instead of raising an error. See `_insert_bank_rows` for why it is here.
_INSERT_BANK_ROW_SQL = (
    "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
    " currency, description, source, fingerprint, occurrence, bank_category)"
    " VALUES (?, ?, ?, ?, ?, ?, 'bank', ?, ?, ?)"
    " ON CONFLICT (account_id, fingerprint, occurrence) DO NOTHING"
)

# The same safety net for brokerage rows, which go to their own table.
_INSERT_ACTIVITY_ROW_SQL = (
    "INSERT INTO investment_activity (account_id, upload_id, activity_date,"
    " as_of_date, action, symbol, description, quantity_ten_thousandths,"
    " price_ten_thousandths, fees_cents, amount_cents, currency, fingerprint,"
    " occurrence)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT (account_id, fingerprint, occurrence) DO NOTHING"
)


@dataclass(frozen=True)
class LoadResult:
    """What happened when one file was loaded.

    Attributes:
        upload_id: The new row in the `uploads` table.
        rows_added: Rows stored for the first time.
        duplicates_skipped: Rows the account already had (from an earlier,
            overlapping file).
        pending_skipped: Rows left out because the bank had not posted them.
        first_date: The earliest posted row date in the file, or None for a
            sync that stored nothing.
        last_date: The latest posted row date in the file, or None likewise.
        gap_warning: A note when this file seems to skip some days, or None.
        transfers_found: How many transfers between our own accounts were
            paired automatically after this file was stored.
        transfer_choices: How many possible transfers now wait for the user's
            choice on the Transfers page.
        job_results: What the two category jobs did after these rows were
            stored, or None when they did not run.
        method: How the rows arrived: `csv` or a sync service (see
            `sync_rows.UPLOAD_METHODS`).
        possible_duplicates: How many new rows were left out as possible
            duplicates of a row that arrived another way (see
            `finance/duplicates.py`).
        before_start_skipped: How many synced rows were dated before the
            sync start point and so were not stored (a sync only).
        left_out_as_deleted: How many new rows were left out because they look like a
            transaction the user deleted (see `finance/deleted_copies.py`).
    """

    upload_id: int
    rows_added: int
    duplicates_skipped: int
    pending_skipped: int
    first_date: datetime.date | None
    last_date: datetime.date | None
    gap_warning: str | None
    transfers_found: int = 0
    transfer_choices: int = 0
    job_results: category_jobs.JobResults | None = None
    method: str = sync_rows.METHOD_CSV
    possible_duplicates: int = 0
    before_start_skipped: int = 0
    left_out_as_deleted: int = 0


@dataclass(frozen=True)
class _Account:
    """The two facts about an account that loading needs.

    Attributes:
        currency: The account's currency; every row is stored in it.
        export_format: The CSV layout the account's files use.
    """

    currency: str
    export_format: ExportFormat


@dataclass(frozen=True)
class _IdentifiedRow:
    """A parsed row plus the identity that decides if it is new.

    Attributes:
        row: The parsed row: a bank row or a brokerage activity row.
        row_date: The row's own date (`txn_date` or `activity_date`), kept
            here so the summary can read it whichever kind of row it is.
        fingerprint: The row's SHA-256 fingerprint (see `dedup.py`).
        occurrence: 1 for the first row with this fingerprint in the file,
            2 for the next identical one, and so on. `_split_by_stored` counts
            again when some of them are stored under their booking day.
        booking_identity: The `(fingerprint, occurrence)` the row would have
            if it were dated by its booking day, or None when that is no
            different (see `dedup.booking_day_fingerprint`).
    """

    row: ParsedBankRow | ParsedActivityRow
    row_date: datetime.date
    fingerprint: str
    occurrence: int
    booking_identity: tuple[str, int] | None = None


@dataclass(frozen=True)
class _UploadSummary:
    """The dates and counts stored on an upload record.

    Attributes:
        first_date: The earliest posted row date in the file, or None when
            there are no rows (an empty sync).
        last_date: The latest posted row date in the file, or None likewise.
        rows_added: Rows stored for the first time.
        duplicates_skipped: Rows the account already had.
        pending_skipped: Pending rows left out.
        possible_duplicates: New rows left out as possible duplicates.
        runs_through: The last day a Schwab investment file covers; None for
            every other file and for a sync.
        left_out_as_deleted: New rows left out as copies of deleted ones. It is
            reported, not stored: the marks themselves say which rows they are.
    """

    first_date: datetime.date | None
    last_date: datetime.date | None
    rows_added: int
    duplicates_skipped: int
    pending_skipped: int
    possible_duplicates: int = 0
    runs_through: datetime.date | None = None
    left_out_as_deleted: int = 0


def _load_account(connection: sqlite3.Connection, account_id: int) -> _Account:
    """Look up the account and the CSV layout its files use.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account the file is for.

    Returns:
        The account's currency and export format.

    Raises:
        UploadError: If the account does not exist, has no export format
            (a manual-only account), or has a format key the app no longer
            knows.
    """
    account_row = connection.execute(_ACCOUNT_SQL, (account_id,)).fetchone()
    if account_row is None:
        raise UploadError(f"there is no account with id {account_id}")
    if account_row["export_format"] is None:
        raise UploadError("this account has no file format, so it cannot take uploads")

    # `get_format` raises a plain ValueError; turn it into an UploadError so
    # the caller only has one kind of "this upload was refused" error.
    try:
        export_format = parsers.get_format(account_row["export_format"])
    except ValueError as error:
        raise UploadError(str(error)) from error
    return _Account(currency=account_row["currency"], export_format=export_format)


def _drop_pending(
    parsed_rows: list[ParsedBankRow | ParsedActivityRow],
    export_format: ExportFormat,
) -> tuple[list[ParsedBankRow | ParsedActivityRow], int]:
    """Separate posted rows from pending ones, which are not stored.

    Args:
        parsed_rows: Every row of the file.
        export_format: The file's layout; only bank rows can be pending.

    Returns:
        The posted rows (in file order) and how many pending rows were left
        out.
    """
    # Brokerage rows have no "posted" flag: everything in the file is final.
    if export_format.kind != BANK_KIND:
        return parsed_rows, 0

    posted_rows = []
    pending_count = 0
    for row in parsed_rows:
        if row.is_posted:
            posted_rows.append(row)
        else:
            pending_count += 1
    return posted_rows, pending_count


def _refuse_if_nothing_posted(
    posted_rows: list[ParsedBankRow | ParsedActivityRow], pending_skipped: int
) -> None:
    """Refuse a file that has no rows to store.

    The two messages differ on purpose: "no transactions found" means the
    file had no data rows at all (probably the wrong file), while the
    pending message means the file is fine but the bank has not posted
    anything in it yet (try again in a day or two).

    Args:
        posted_rows: The rows that would be stored.
        pending_skipped: How many pending rows were left out.

    Raises:
        UploadError: If `posted_rows` is empty.
    """
    if posted_rows:
        return
    if pending_skipped == 0:
        raise UploadError("no transactions found")
    raise UploadError(
        f"no posted transactions found ({pending_skipped} pending left out)"
    )


def _fingerprint_and_date(
    row: ParsedBankRow | ParsedActivityRow,
) -> tuple[str, datetime.date]:
    """Return a row's fingerprint and its date, whichever kind of row it is.

    `isinstance` asks "is this object of that class?", which tells the two
    row shapes apart: each kind has its own fingerprint and date field.

    Args:
        row: A parsed bank row or brokerage activity row.

    Returns:
        `(fingerprint, row date)`.
    """
    if isinstance(row, ParsedActivityRow):
        return dedup.activity_fingerprint(row), row.activity_date
    return dedup.bank_fingerprint(row), row.txn_date


def _booking_identities(
    posted_rows: list[ParsedBankRow | ParsedActivityRow],
) -> list[tuple[str, int] | None]:
    """Work out the identity each row has when dated by its booking day.

    Args:
        posted_rows: The rows to store, in file order.

    Returns:
        One `(fingerprint, occurrence)` per row, or None for a row that has no
        such second identity. Occurrences are numbered among these alone.
    """
    fingerprints = []
    for row in posted_rows:
        is_bank_row = isinstance(row, ParsedBankRow)
        fingerprints.append(dedup.booking_day_fingerprint(row) if is_bank_row else None)

    # "" stands in for None only while counting; its numbers are never used.
    occurrences = dedup.number_occurrences([text or "" for text in fingerprints])
    identities = []
    for fingerprint, occurrence in zip(fingerprints, occurrences, strict=True):
        identities.append(None if fingerprint is None else (fingerprint, occurrence))
    return identities


def _identify_rows(
    posted_rows: list[ParsedBankRow | ParsedActivityRow],
) -> list[_IdentifiedRow]:
    """Give every row its `(fingerprint, occurrence)` identity.

    Occurrences are numbered in file order, so the same file always gives
    the same identities, whichever order the bank lists its rows in.

    Args:
        posted_rows: The rows to store, in file order.

    Returns:
        One `_IdentifiedRow` per input row, in the same order.
    """
    fingerprints = []
    row_dates = []
    for row in posted_rows:
        fingerprint, row_date = _fingerprint_and_date(row)
        fingerprints.append(fingerprint)
        row_dates.append(row_date)
    occurrences = dedup.number_occurrences(fingerprints)

    identified_rows = []
    for row, row_date, fingerprint, occurrence, booking_identity in zip(
        posted_rows,
        row_dates,
        fingerprints,
        occurrences,
        _booking_identities(posted_rows),
        strict=True,
    ):
        identified_rows.append(
            _IdentifiedRow(row, row_date, fingerprint, occurrence, booking_identity)
        )
    return identified_rows


def _insert_upload(
    connection: sqlite3.Connection,
    account_id: int,
    file_name: str,
    uploaded_at: str,
    method: str,
    summary: _UploadSummary,
) -> int:
    """Store the record of this upload, with its final counts.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account the file was loaded into.
        file_name: The file's name, as the user uploaded it, or a label such
            as "SimpleFIN sync".
        uploaded_at: The upload time as ISO text.
        method: How the rows arrived (see `sync_rows.UPLOAD_METHODS`).
        summary: The final dates and counts to store.

    Returns:
        The new `upload_id`.
    """
    cursor = connection.execute(
        _INSERT_UPLOAD_SQL,
        (
            account_id,
            uploaded_at,
            file_name,
            _optional_iso(summary.first_date),
            _optional_iso(summary.last_date),
            summary.rows_added,
            summary.duplicates_skipped,
            summary.pending_skipped,
            method,
            summary.possible_duplicates,
            _optional_iso(summary.runs_through),
        ),
    )
    return int(cursor.lastrowid)


def _insert_bank_rows(
    connection: sqlite3.Connection,
    account_id: int,
    upload_id: int,
    currency: str,
    new_rows: list[_IdentifiedRow],
) -> None:
    """Store new bank rows in `transactions`, pointing at their upload.

    The `ON CONFLICT ... DO NOTHING` in the SQL is a safety net, not the
    duplicate check itself: the caller has already left out rows the account
    has, which is how the counts are known. If a duplicate ever slipped
    through anyway, the database skips it rather than storing it twice.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account the rows belong to.
        upload_id: The upload they came from.
        currency: The account's currency.
        new_rows: The rows to store.
    """
    for identified in new_rows:
        connection.execute(
            _INSERT_BANK_ROW_SQL,
            (
                account_id,
                upload_id,
                identified.row.txn_date.isoformat(),
                identified.row.amount_cents,
                currency,
                identified.row.description,
                identified.fingerprint,
                identified.occurrence,
                # The database refuses an empty text, so "the bank gave none"
                # is stored as NULL.
                identified.row.bank_category or None,
            ),
        )


def _optional_iso(value: datetime.date | None) -> str | None:
    """Write a date as ISO text, keeping "no date" as None (stored as NULL).

    Args:
        value: A date, or None.

    Returns:
        The ISO text, or None.
    """
    if value is None:
        return None
    return value.isoformat()


def _insert_activity_rows(
    connection: sqlite3.Connection,
    account_id: int,
    upload_id: int,
    currency: str,
    new_rows: list[_IdentifiedRow],
) -> None:
    """Store new brokerage rows in `investment_activity`, never `transactions`.

    Empty number cells were parsed as None and are stored as NULL, so "no
    amount" (a stock split) stays different from an amount of 0.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account the rows belong to.
        upload_id: The upload they came from.
        currency: The account's currency.
        new_rows: The rows to store; each `row` is a `ParsedActivityRow`.
    """
    for identified in new_rows:
        activity = identified.row
        connection.execute(
            _INSERT_ACTIVITY_ROW_SQL,
            (
                account_id,
                upload_id,
                activity.activity_date.isoformat(),
                _optional_iso(activity.as_of_date),
                activity.action,
                activity.symbol,
                activity.description,
                activity.quantity_ten_thousandths,
                activity.price_ten_thousandths,
                activity.fees_cents,
                activity.amount_cents,
                currency,
                identified.fingerprint,
                identified.occurrence,
            ),
        )


def _find_existing_identities(
    connection: sqlite3.Connection, account_id: int, kind: str
) -> set[tuple[str, int]]:
    """Read every `(fingerprint, occurrence)` the account already has.

    For a bank account only bank rows are read (manual rows have no
    identity); for a brokerage account, its `investment_activity` rows.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account being loaded.
        kind: The format's kind, `BANK_KIND` or `INVESTMENT_KIND`.

    Returns:
        A set of `(fingerprint, occurrence)` pairs. A set answers "is this
        pair in here?" instantly, however many rows the account has.
    """
    # Pick one of two fixed SQL strings; the SQL text is never built.
    if kind == BANK_KIND:
        identities_sql = _EXISTING_BANK_IDENTITIES_SQL
    else:
        identities_sql = _EXISTING_ACTIVITY_IDENTITIES_SQL

    existing = set()
    for stored in connection.execute(identities_sql, (account_id,)):
        existing.add((stored["fingerprint"], stored["occurrence"]))
    return existing


def _split_by_stored(
    identified_rows: list[_IdentifiedRow], existing: set[tuple[str, int]]
) -> tuple[list[_IdentifiedRow], set[tuple[str, int]]]:
    """Tell the rows the account does not have yet from those it has.

    A row stored earlier under its booking day is the same row, so it is not
    new either. Such rows are set aside BEFORE equal rows are counted: two equal
    purchases of one minute can be booked on different days, and the stored one
    must not use up the other's number.

    Args:
        identified_rows: Every posted row of the file.
        existing: The identities already stored for the account.

    Returns:
        The new rows, in file order, and the identities of the stored rows that
        arrived again.
    """
    not_found_yet = []
    arrived_again = set()
    for row in identified_rows:
        if row.booking_identity in existing:
            arrived_again.add(row.booking_identity)
        else:
            not_found_yet.append(row)
    occurrences = dedup.number_occurrences([row.fingerprint for row in not_found_yet])

    new_rows = []
    for row, occurrence in zip(not_found_yet, occurrences, strict=True):
        if (row.fingerprint, occurrence) in existing:
            arrived_again.add((row.fingerprint, occurrence))
        else:
            new_rows.append(dataclasses.replace(row, occurrence=occurrence))
    return new_rows, arrived_again


def _summarize(
    identified_rows: list[_IdentifiedRow],
    new_rows: list[_IdentifiedRow],
    pending_skipped: int,
    matches: deleted_copies.ArrivalMatches,
) -> _UploadSummary:
    """Work out the dates and counts for the upload record.

    The first and last dates cover every posted row in the file, duplicates
    included, because they describe the file, not what was new in it. A sync
    can have no rows at all (a quiet day); its dates are then None.

    Args:
        identified_rows: Every posted row of the file.
        new_rows: The rows the account does not have yet.
        pending_skipped: How many pending rows were left out.
        matches: Which new rows are left out, as possible duplicates or as copies
            of deleted rows.

    Returns:
        The summary to store and report.
    """
    row_dates = []
    for identified in identified_rows:
        row_dates.append(identified.row_date)
    return _UploadSummary(
        first_date=min(row_dates, default=None),
        last_date=max(row_dates, default=None),
        rows_added=len(new_rows),
        duplicates_skipped=len(identified_rows) - len(new_rows),
        pending_skipped=pending_skipped,
        possible_duplicates=len(matches.duplicates),
        left_out_as_deleted=len(matches.copies),
    )


def _first_bank_day(identified_rows: list[_IdentifiedRow]) -> datetime.date | None:
    """Find the first day a file covers, by the bank's own days.

    A file holds what was BOOKED in a range of days. A purchase made long before
    it was booked would make the file look as if it started earlier, and a gap
    would go unnoticed.

    Args:
        identified_rows: Every posted row of the file.

    Returns:
        The earliest booking day, using a row's own date when the bank gives no
        other, or None without rows.
    """
    bank_days = []
    for identified in identified_rows:
        booked_on = getattr(identified.row, "booked_on", None)
        bank_days.append(booked_on or identified.row_date)
    return min(bank_days, default=None)


def _gap_warning(
    previous_latest: datetime.date | None, file_first_date: datetime.date | None
) -> str | None:
    """Return a warning if the file starts well after the account's data ends.

    Args:
        previous_latest: The account's latest row date BEFORE this load, or
            None for an account with no uploaded rows.
        file_first_date: The earliest posted row date in the new file, or
            None when it has no rows (an empty sync).

    Returns:
        The warning text, or None when there is no gap to worry about (an
        empty account, an empty sync, an older file, or a gap of
        `GAP_WARNING_DAYS` or less).
    """
    if previous_latest is None or file_first_date is None:
        return None
    days_between = (file_first_date - previous_latest).days
    if days_between <= GAP_WARNING_DAYS:
        return None
    return (
        f"Gap: this account's data ended on {previous_latest.isoformat()} and"
        f" this file starts on {file_first_date.isoformat()}."
        " Some days may be missing."
    )


def _is_investment_file(account: _Account, method: str) -> bool:
    """Say whether a batch is a CSV file of a brokerage account, not a sync."""
    is_file = method == sync_rows.METHOD_CSV
    return is_file and account.export_format.kind == INVESTMENT_KIND


def _gap_before_load(
    connection: sqlite3.Connection,
    account_id: int,
    account: _Account,
    method: str,
    file_first_date: datetime.date | None,
) -> str | None:
    """Work out the gap warning, from what is stored BEFORE the new rows are.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account the rows are for.
        account: Its currency and format.
        method: How the rows arrived.
        file_first_date: The first day of the new batch, or None without rows.

    Returns:
        The warning text, or None when there is no gap.
    """
    if _is_investment_file(account, method) and file_first_date is not None:
        known = schwab_files.known_days(schwab_files.list_files(connection, account_id))
        gap = schwab_files.gap_before(known, file_first_date)
        if gap is None:
            return None
        return schwab_files.gap_words(gap, datetime.date.today())

    # The account-status query ignores manual rows, so the Upload page's status
    # line and this warning can never disagree.
    status = queries.get_account_status(connection, account_id)
    return _gap_warning(status.current_through, file_first_date)


def _find_matches(
    connection: sqlite3.Connection,
    account_id: int,
    account: _Account,
    method: str,
    new_rows: list[_IdentifiedRow],
    arrived_again: set[tuple[str, int]],
) -> deleted_copies.ArrivalMatches:
    """Match the new bank rows with rows the account has, or had before a deletion.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account being loaded.
        account: The account's currency and format.
        method: How the new rows arrived.
        new_rows: The bank rows about to be stored.
        arrived_again: The identities of the stored rows this batch also holds.

    Returns:
        Two maps from a new row's index in `new_rows` to the id of the stored row it
        looks like: rows that count, and rows the user deleted.
    """
    # Describe each new row for matching: its position, date, amount and
    # currency (every row is stored in the account's currency).
    matchable_rows = []
    for position, identified in enumerate(new_rows):
        matchable_rows.append(
            duplicates.NewRow(
                position,
                identified.row_date,
                identified.row.amount_cents,
                account.currency,
                identified.row.booked_on,
            )
        )
    return deleted_copies.find_matches(
        connection, account_id, method, matchable_rows, arrived_again
    )


def _with_stored_ids(
    connection: sqlite3.Connection,
    account_id: int,
    new_rows: list[_IdentifiedRow],
    pairs: dict[int, int],
) -> list[tuple[int, int]]:
    """Give the new rows that were matched their database ids, once they are stored.

    A new row has no database id until it is inserted, so each paired row is
    looked up by its identity `(account, fingerprint, occurrence)`, which is
    unique.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account being loaded.
        new_rows: The bank rows that were just stored.
        pairs: New row index -> id of the stored row it matched.

    Returns:
        `(new transaction id, matched transaction id)` pairs.
    """
    marks = []
    for position, matched_id in pairs.items():
        identified = new_rows[position]
        stored = connection.execute(
            _ROW_ID_BY_IDENTITY_SQL,
            (account_id, identified.fingerprint, identified.occurrence),
        ).fetchone()
        marks.append((stored["transaction_id"], matched_id))
    return marks


def _mark_matches(
    connection: sqlite3.Connection,
    account_id: int,
    new_rows: list[_IdentifiedRow],
    matches: deleted_copies.ArrivalMatches,
    found_at: str,
) -> None:
    """Leave out the new rows that look like another one, each kind in its table.

    Args:
        connection: An open connection, inside `write_transaction`.
        account_id: The account being loaded.
        new_rows: The bank rows that were just stored.
        matches: From `_find_matches`.
        found_at: When they were found (the upload time as ISO text).
    """
    marks = _with_stored_ids(connection, account_id, new_rows, matches.duplicates)
    duplicates.insert_marks(connection, marks, found_at)
    copies = _with_stored_ids(connection, account_id, new_rows, matches.copies)
    deleted_copies.mark_copies(connection, copies, found_at)


def _store_rows(
    connection: sqlite3.Connection,
    account_id: int,
    account: _Account,
    file_name: str,
    uploaded_at: str,
    identified_rows: list[_IdentifiedRow],
    pending_skipped: int,
    method: str,
    before_start: list[_IdentifiedRow],
) -> tuple[int, _UploadSummary]:
    """Write the upload record and the new rows as one database transaction.

    If anything fails inside the `with` block, `write_transaction` rolls
    back, so neither the upload record nor any row is left behind.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account the file is for.
        account: The account's currency and format.
        file_name: The file's name, as the user uploaded it.
        uploaded_at: The upload time as ISO text.
        identified_rows: Every posted row of the file, with its identity.
        pending_skipped: How many pending rows were left out.
        method: How the rows arrived (see `sync_rows.UPLOAD_METHODS`).
        before_start: Synced rows that are not stored because they lie before the
            sync start point. The bank did send them, so a deleted row among them
            is known to be a purchase of its own.

    Returns:
        The new `upload_id` and the summary that was stored with it.
    """
    with db.write_transaction(connection):
        # Read what is stored inside the transaction: `BEGIN IMMEDIATE` holds
        # the write lock, so nothing can add rows between this check and
        # our inserts.
        kind = account.export_format.kind
        existing = _find_existing_identities(connection, account_id, kind)
        new_rows, arrived_again = _split_by_stored(identified_rows, existing)

        # Possible duplicates are found BEFORE anything is written, so the
        # upload record can carry the final count and is never updated
        # afterwards. Only bank rows are compared; brokerage rows never are.
        matches = deleted_copies.ArrivalMatches({}, {})
        if kind == BANK_KIND:
            _, also_sent = _split_by_stored(before_start, existing)
            arrived_again |= also_sent
            matches = _find_matches(
                connection, account_id, account, method, new_rows, arrived_again
            )

        summary = _summarize(identified_rows, new_rows, pending_skipped, matches)
        if _is_investment_file(account, method) and summary.last_date is not None:
            loaded_on = datetime.datetime.fromisoformat(uploaded_at).date()
            through = schwab_files.usual_day(summary.last_date, loaded_on)
            summary = dataclasses.replace(summary, runs_through=through)
        upload_id = _insert_upload(
            connection, account_id, file_name, uploaded_at, method, summary
        )

        # Each kind of row has its own table and its own insert helper.
        if kind == BANK_KIND:
            _insert_bank_rows(
                connection, account_id, upload_id, account.currency, new_rows
            )
            _mark_matches(connection, account_id, new_rows, matches, uploaded_at)
        else:
            _insert_activity_rows(
                connection, account_id, upload_id, account.currency, new_rows
            )
    return upload_id, summary


def load_upload(
    connection: sqlite3.Connection,
    account_id: int,
    file_name: str,
    file_bytes: bytes,
    uploaded_at: datetime.datetime | None = None,
) -> LoadResult:
    """Load one CSV file into one account, all or nothing.

    Rows the account already has (from an earlier, overlapping file) are
    skipped. Pending rows (Schwab, easybank and Sparkasse have them) are
    counted but not stored. Loading the same file
    again adds nothing but still records the upload. A bank file's rows go
    to `transactions`; a brokerage file's rows go to `investment_activity`.
    If the file starts well after the account's data ended, the result
    carries a gap warning, but the file is still loaded. After the rows are
    stored, transfers between our own accounts are looked for
    (`transfers.detect_transfers`); the result says how many were paired. Last,
    the category jobs run (`category_jobs.run_jobs`): they find monthly charges and
    fill in the categories of known shops.

    A new bank row that looks like a row the account already has from a bank
    sync (same currency and signed amount, at most 5 days apart by its own date
    or its booking day) is stored but
    marked as a possible duplicate and left out of every figure; the result
    counts these in `possible_duplicates`. A CSV file has no sync start point.
    One that looks like a transaction the user deleted is left out in the same way,
    and counted in `left_out_as_deleted`.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account the file is for; it must have an export
            format.
        file_name: The file's name, as the user uploaded it.
        file_bytes: The file exactly as uploaded.
        uploaded_at: When the upload happened. Defaults to now; tests pass
            a fixed time so results are predictable.

    Returns:
        What was stored and skipped.

    Raises:
        UploadError: If the account cannot take uploads or anything in the
            file is wrong. Nothing is stored in that case.
    """
    # Phase 1: read and check the whole file. Nothing is written here, so a
    # refusal at any point leaves the database untouched.
    account = _load_account(connection, account_id)
    # Every row is parsed before any is stored, so the first bank row that is
    # wrong refuses the whole file.
    parsed_rows = parse_text(decode_csv_bytes(file_bytes), account.export_format)
    posted_rows, pending_skipped = _drop_pending(parsed_rows, account.export_format)
    _refuse_if_nothing_posted(posted_rows, pending_skipped)
    identified_rows = _identify_rows(posted_rows)

    return _store_and_follow_up(
        connection,
        account_id,
        account,
        file_name,
        sync_rows.METHOD_CSV,
        identified_rows,
        pending_skipped,
        uploaded_at,
    )


def _store_and_follow_up(
    connection: sqlite3.Connection,
    account_id: int,
    account: _Account,
    file_name: str,
    method: str,
    identified_rows: list[_IdentifiedRow],
    pending_skipped: int,
    uploaded_at: datetime.datetime | None,
    before_start: list[_IdentifiedRow] | None = None,
) -> LoadResult:
    """Store checked rows, then run the follow-up steps (files and syncs).

    This is the part a CSV file and a bank sync share, so the two
    can never drift apart: one all-or-nothing write, the gap warning, and the
    follow-up steps.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account the rows are for.
        account: The account's currency and format.
        file_name: The file's name, or a label such as "SimpleFIN sync".
        method: How the rows arrived (see `sync_rows.UPLOAD_METHODS`).
        identified_rows: Every posted row, with its identity.
        pending_skipped: How many pending rows were left out.
        uploaded_at: When the upload happened, or None for now.
        before_start: Synced rows left out for being before the sync start point
            (None for a file).

    Returns:
        What was stored and skipped.
    """
    # Look for a gap BEFORE storing anything, so that it is measured from the
    # data that was there, not from rows in this batch.
    gap_warning = _gap_before_load(
        connection, account_id, account, method, _first_bank_day(identified_rows)
    )

    # Phase 2: write everything in one database transaction.
    if uploaded_at is None:
        uploaded_at = datetime.datetime.now()
    upload_id, summary = _store_rows(
        connection,
        account_id,
        account,
        file_name,
        db.timestamp(uploaded_at),
        identified_rows,
        pending_skipped,
        method,
        before_start or [],
    )

    # Phase 3: the follow-up steps (transfers, then the category jobs), now
    # that the new rows are stored. They run here, not in the
    # page, so they follow every successful upload whoever calls this
    # function. A refused file raised before this point, so they never run
    # for it.
    follow_up_result = follow_up.run_follow_up_steps(connection, now=uploaded_at)
    return LoadResult(
        upload_id=upload_id,
        rows_added=summary.rows_added,
        duplicates_skipped=summary.duplicates_skipped,
        pending_skipped=summary.pending_skipped,
        first_date=summary.first_date,
        last_date=summary.last_date,
        gap_warning=gap_warning,
        transfers_found=follow_up_result.transfers_found,
        transfer_choices=follow_up_result.transfer_choices,
        job_results=follow_up_result.job_results,
        method=method,
        possible_duplicates=summary.possible_duplicates,
        before_start_skipped=len(before_start or []),
        left_out_as_deleted=summary.left_out_as_deleted,
    )


def sync_start_point(
    connection: sqlite3.Connection, account_id: int
) -> datetime.date | None:
    """Work out the date before which synced rows are ignored.

    The CSV files already cover the days up to their last date, so a sync only
    needs to start a little before it (the overlap catches a purchase that was
    still pending when the CSV was downloaded). Nothing is stored: the date is
    worked out from the account's rows each time.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account being synced.

    Returns:
        The latest CSV-loaded bank date minus `SYNC_OVERLAP_DAYS`, or None
        when the account has no CSV-loaded rows (then every synced row is
        stored).
    """
    row = connection.execute(_LATEST_CSV_DATE_SQL, (account_id,)).fetchone()
    if row["latest_date"] is None:
        return None
    latest_csv_date = datetime.date.fromisoformat(row["latest_date"])
    return latest_csv_date - datetime.timedelta(days=SYNC_OVERLAP_DAYS)


def _drop_before_start(
    posted_rows: list[ParsedBankRow],
    start_point: datetime.date | None,
    booked_days: dict[str, datetime.date],
) -> tuple[list[ParsedBankRow], list[ParsedBankRow]]:
    """Leave out synced rows from before the sync start point.

    A row counts by the day its bank booked it, when the reader knows that day.
    A card purchase made before the start but booked after it may be in no CSV
    yet, so dropping it would lose it. If a CSV does have it, the duplicate
    check leaves one of the two out.

    Args:
        posted_rows: The synced rows that are posted.
        start_point: The date from `sync_start_point`, or None for no limit.
        booked_days: Service ID -> booking day, for the rows that have one.

    Returns:
        The rows to keep and the rows left out, both in order.
    """
    if start_point is None:
        return posted_rows, []

    kept_rows = []
    skipped_rows = []
    for row in posted_rows:
        if booked_days.get(row.bank_reference, row.txn_date) < start_point:
            skipped_rows.append(row)
        else:
            kept_rows.append(row)
    return kept_rows, skipped_rows


def record_balance_only_sync(
    connection: sqlite3.Connection,
    account_id: int,
    method: str,
    synced_at: datetime.datetime,
) -> LoadResult:
    """Record a sync of a brokerage account, which brings no rows.

    A brokerage sync saves the balance and holdings in tables of their own
    (`finance/sync/snapshots.py`). Every finished sync still points at an upload
    record, so this writes one with no rows and no dates. Nothing goes into
    `investment_activity`, and the account's "current through" date, which is
    read from its stored rows, does not move. No follow-up step runs, because
    nothing was added that could change a transfer or a category.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The brokerage account.
        method: The sync's method; one of `sync_rows.SYNC_METHODS`.
        synced_at: When the sync happened.

    Returns:
        A result with every count at 0.
    """
    nothing = _UploadSummary(None, None, 0, 0, 0)
    file_name = f"{sync_rows.METHOD_LABELS[method]} sync"
    with db.write_transaction(connection):
        upload_id = _insert_upload(
            connection, account_id, file_name, db.timestamp(synced_at), method, nothing
        )
    return LoadResult(
        upload_id=upload_id,
        rows_added=0,
        duplicates_skipped=0,
        pending_skipped=0,
        first_date=None,
        last_date=None,
        gap_warning=None,
        method=method,
    )


def load_sync(
    connection: sqlite3.Connection,
    account_id: int,
    method: str,
    rows: list[sync_rows.SyncedRow],
    synced_at: datetime.datetime | None = None,
) -> LoadResult:
    """Store one bank sync for one account, through the same step as a file.

    The whole reply is checked first (`sync_rows.to_parsed_rows`); one bad row
    refuses all of it and nothing is stored. Pending rows are left out and
    counted. Rows the account already has (the same service ID) are skipped, so
    storing the same reply twice adds nothing. A sync with no rows to store is
    NOT refused: a quiet day is normal, and it still records one upload with no
    dates.

    Synced rows from before the sync start point (`sync_start_point`) are not
    stored, only counted in `before_start_skipped`. A row counts by the day its
    bank booked it when the reader knows that day (`booked_on`), else by its
    date. A stored row that looks like
    a row the account already has from another method (a CSV file, say) is
    marked as a possible duplicate and left out of every figure; the result
    counts these in `possible_duplicates`, and in `left_out_as_deleted` those that
    look like a transaction the user deleted.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account the sync is for; it must be a bank account
            with an export format (brokerage history is loaded from CSV only).
        method: The sync's method; one of `sync_rows.SYNC_METHODS`.
        rows: Every row of the reply, as a bank-data reader hands it over.
        synced_at: When the sync happened. Defaults to now; tests pass a fixed
            time.

    Returns:
        What was stored and skipped, with `method` set.

    Raises:
        UploadError: If the account cannot take a sync or the reply is wrong.
            Nothing is stored in that case.
    """
    # Phase 1: check everything, writing nothing.
    account = _load_account(connection, account_id)
    if account.export_format.kind != BANK_KIND:
        raise UploadError("brokerage history is loaded from CSV only")
    parsed_rows = sync_rows.to_parsed_rows(method, rows, account.currency)
    posted_rows, pending_skipped = _drop_pending(parsed_rows, account.export_format)
    booked_days = {row.transaction_id: row.booked_on for row in rows if row.booked_on}
    posted_rows, rows_before_start = _drop_before_start(
        posted_rows, sync_start_point(connection, account_id), booked_days
    )
    identified_rows = _identify_rows(posted_rows)

    file_name = f"{sync_rows.METHOD_LABELS[method]} sync"
    return _store_and_follow_up(
        connection,
        account_id,
        account,
        file_name,
        method,
        identified_rows,
        pending_skipped,
        synced_at,
        _identify_rows(rows_before_start),
    )
