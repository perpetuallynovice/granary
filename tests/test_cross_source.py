"""End-to-end tests: a CSV and a bank sync of the same purchases count once.

Everything is invented: Capital One card files built by `conftest`, and a
stand-in sync (`sync_stand_in`) with no network. Each scenario is
one order in which a file and a sync can bring the same purchase.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import FIXED_UPLOAD_TIME, capital_one_card_file
from sync_stand_in import as_synced, synced_row

from finance import duplicates, queries, records, splits, uploads

SYNC_TIME = datetime.datetime(2026, 11, 2, 8, 0, 0)
MARCH_3 = datetime.date(2026, 3, 3)


@pytest.fixture
def card(make_account: Callable[[str], int]) -> int:
    """An invented Capital One card account (USD)."""
    return make_account("capital_one_card")


def load_csv(
    connection: sqlite3.Connection,
    account_id: int,
    rows: list[tuple[datetime.date, int, str]],
) -> uploads.LoadResult:
    """Helper: load `(date, cents, description)` purchases as a card CSV."""
    file_rows = []
    for row_date, cents, description in rows:
        amount = f"{abs(cents) // 100}.{abs(cents) % 100:02d}"
        if cents < 0:
            file_rows.append((row_date.isoformat(), description, amount, ""))
        else:
            file_rows.append((row_date.isoformat(), description, "", amount))
    return uploads.load_upload(
        connection,
        account_id,
        "card.csv",
        capital_one_card_file(file_rows),
        FIXED_UPLOAD_TIME,
    )


def load_sync(
    connection: sqlite3.Connection, account_id: int, rows: list
) -> uploads.LoadResult:
    """Helper: store a stand-in SimpleFIN sync."""
    return uploads.load_sync(connection, account_id, "simplefin", rows, SYNC_TIME)


def counted_total(connection: sqlite3.Connection) -> int:
    """Helper: the sum of every amount the view lists (what totals count)."""
    row = connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM v_effective_transactions"
    ).fetchone()
    return int(row[0])


def mark_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """Helper: every mark, oldest first."""
    return connection.execute(
        "SELECT * FROM possible_duplicates ORDER BY mark_id"
    ).fetchall()


def transaction_id_of(connection: sqlite3.Connection, description: str) -> int:
    """Helper: the id of the stored row with this exact description."""
    return connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = ?",
        (description,),
    ).fetchone()[0]


COFFEE = (MARCH_3, -450, "STARBUCKS #123 SEATTLE")


# --- The same purchase, then the same reply again ------------------------------


def test_the_same_purchase_by_csv_and_sync_counts_once(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the synced copy is stored, marked, and left out of the total."""
    load_csv(connection, card, [COFFEE])
    total_before = counted_total(connection)

    result = load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 5), -450, "Starbucks")],
    )

    assert result.rows_added == 1
    assert result.possible_duplicates == 1
    marks = mark_rows(connection)
    assert len(marks) == 1
    assert marks[0]["status"] == duplicates.WAITING
    assert marks[0]["transaction_id"] == transaction_id_of(connection, "Starbucks")
    assert marks[0]["matched_transaction_id"] == transaction_id_of(
        connection, COFFEE[2]
    )
    assert counted_total(connection) == total_before == -450
    stored = connection.execute(
        "SELECT possible_duplicates FROM uploads WHERE method = 'simplefin'"
    ).fetchone()
    assert stored[0] == 1


def test_the_same_reply_again_adds_no_rows_and_no_marks(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: a repeated sync changes nothing."""
    load_csv(connection, card, [COFFEE])
    reply = [synced_row("sf-1", datetime.date(2026, 3, 5), -450, "Starbucks")]
    load_sync(connection, card, reply)

    again = load_sync(connection, card, reply)

    assert again.rows_added == 0
    assert again.possible_duplicates == 0
    assert len(mark_rows(connection)) == 1
    assert counted_total(connection) == -450


# --- A purchase only the sync has ----------------------------------------------


def test_a_sync_only_purchase_is_added_and_counted(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: a new purchase is counted and goes through the follow-up steps."""
    from finance import rules

    rules.add_rule(connection, "BOOK NOOK", "shopping")
    load_csv(connection, card, [COFFEE])

    result = load_sync(
        connection,
        card,
        [synced_row("sf-2", datetime.date(2026, 3, 4), -1999, "Book Nook")],
    )

    assert (result.rows_added, result.possible_duplicates) == (1, 0)
    assert counted_total(connection) == -450 - 1999
    row_id = transaction_id_of(connection, "Book Nook")
    effective = queries.get_effective_row(connection, row_id, None).iloc[0]
    assert effective["category"] == "shopping"


# --- Sync first, CSV later -----------------------------------------------------


def test_a_csv_loaded_after_a_sync_marks_its_matching_rows(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the newer upload's row is the one marked, and counts are recorded."""
    load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 4), -450, "Starbucks")],
    )

    result = load_csv(connection, card, [COFFEE])

    assert result.rows_added == 1
    assert result.possible_duplicates == 1
    stored = connection.execute(
        "SELECT possible_duplicates FROM uploads WHERE method = 'csv'"
    ).fetchone()
    assert stored[0] == 1
    marks = mark_rows(connection)
    assert marks[0]["transaction_id"] == transaction_id_of(connection, COFFEE[2])
    assert counted_total(connection) == -450


# --- Thirty purchases at once ---------------------------------------------------


def thirty_purchases(spread_days: int) -> list[tuple[datetime.date, int, str]]:
    """Helper: 30 invented purchases with distinct amounts over some days."""
    purchases = []
    for index in range(30):
        day = MARCH_3 + datetime.timedelta(days=index % spread_days)
        purchases.append((day, -(1000 + index * 37), f"SHOP NUMBER {index} CITY"))
    return purchases


def test_thirty_purchases_by_csv_then_sync_count_once_each(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: every total equals the CSV alone, to the cent."""
    csv_rows = thirty_purchases(spread_days=6)
    load_csv(connection, card, csv_rows)
    csv_only_total = counted_total(connection)

    load_sync(connection, card, as_synced(csv_rows, "sf"))

    assert counted_total(connection) == csv_only_total
    assert len(mark_rows(connection)) == 30


def test_thirty_purchases_by_sync_then_csv_count_once_each(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the other way round, over a long stretch of days."""
    csv_rows = thirty_purchases(spread_days=40)
    load_sync(connection, card, as_synced(csv_rows, "sf"))
    sync_only_total = counted_total(connection)

    load_csv(connection, card, csv_rows)

    assert counted_total(connection) == sync_only_total
    assert len(mark_rows(connection)) == 30


def test_a_purchase_pending_in_the_csv_is_counted_when_the_sync_posts_it(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: a row the CSV never had is stored, not marked."""
    load_csv(connection, card, [(datetime.date(2026, 3, 1), -300, "EARLIER SHOP")])

    result = load_sync(
        connection,
        card,
        [synced_row("sf-9", datetime.date(2026, 2, 28), -777, "Late Poster")],
    )

    assert (result.rows_added, result.possible_duplicates) == (1, 0)
    assert counted_total(connection) == -300 - 777


# --- the sync start point ------------------------------------------------------


def test_rows_before_the_sync_start_point_are_not_stored(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: 6 days before the last CSV date is skipped; 5 days is kept."""
    load_csv(connection, card, [(datetime.date(2026, 3, 10), -100, "LAST CSV ROW")])

    result = load_sync(
        connection,
        card,
        [
            synced_row("sf-1", datetime.date(2026, 3, 4), -200, "Too Old"),
            synced_row("sf-2", datetime.date(2026, 3, 5), -300, "Just In Time"),
        ],
    )

    assert result.rows_added == 1
    assert result.before_start_skipped == 1
    descriptions = {
        row[0] for row in connection.execute("SELECT description FROM transactions")
    }
    assert "Just In Time" in descriptions
    assert "Too Old" not in descriptions


def test_an_account_with_no_csv_rows_stores_every_synced_row(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: no CSV means no start point."""
    result = load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2020, 1, 1), -200, "Ancient")],
    )

    assert (result.rows_added, result.before_start_skipped) == (1, 0)


def test_manual_rows_do_not_move_the_start_point(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: a manual row dated later changes nothing."""
    load_csv(connection, card, [(datetime.date(2026, 3, 10), -100, "LAST CSV ROW")])
    records.add_transaction(
        connection, card, datetime.date(2026, 3, 25), -50, "USD", "Cash thing"
    )

    result = load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 6), -200, "Within Range")],
    )

    assert (result.rows_added, result.before_start_skipped) == (1, 0)
    assert uploads.sync_start_point(connection, card) == datetime.date(2026, 3, 5)


def test_a_csv_upload_never_uses_a_start_point(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: an old CSV loads in full after a recent sync."""
    load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 20), -200, "Recent Sync Row")],
    )

    result = load_csv(connection, card, [(datetime.date(2026, 1, 1), -100, "OLD ROW")])

    assert (result.rows_added, result.before_start_skipped) == (1, 0)


# --- Failures, overrides, splits, status ----------------------------------------


def test_a_failure_while_marking_stores_nothing_from_that_sync(
    connection: sqlite3.Connection, card: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the marks and the rows are one transaction."""
    load_csv(connection, card, [COFFEE])
    rows_before = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]

    def fail(*arguments: object) -> None:
        raise sqlite3.OperationalError("simulated failure while marking")

    monkeypatch.setattr(duplicates, "insert_marks", fail)
    with pytest.raises(sqlite3.OperationalError):
        load_sync(
            connection,
            card,
            [synced_row("sf-1", datetime.date(2026, 3, 5), -450, "Starbucks")],
        )

    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == (
        rows_before
    )
    assert connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0] == 1
    assert mark_rows(connection) == []


def test_the_matched_rows_edits_are_untouched(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the older row keeps its category after the newer row is marked."""
    load_csv(connection, card, [COFFEE])
    csv_row = transaction_id_of(connection, COFFEE[2])
    records.set_override(connection, csv_row, category="Test")

    load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 5), -450, "Starbucks")],
    )

    effective = queries.get_effective_row(connection, csv_row, None).iloc[0]
    assert effective["category"] == "Test"


def test_a_split_csv_row_still_matches_by_its_raw_amount(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the view lists pieces, but matching compares the bank's amount."""
    load_csv(connection, card, [COFFEE])
    csv_row = transaction_id_of(connection, COFFEE[2])
    pieces = [splits.SplitPiece(-200), splits.SplitPiece(-250)]
    splits.split_transaction(connection, csv_row, pieces)

    result = load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 5), -450, "Starbucks")],
    )

    assert result.possible_duplicates == 1
    assert counted_total(connection) == -450


def test_a_marked_row_is_out_of_reads_but_still_moves_the_status_line(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the view hides it; the account's latest date still sees it."""
    load_csv(connection, card, [COFFEE])
    load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 6), -450, "Starbucks")],
    )

    marked = transaction_id_of(connection, "Starbucks")

    assert queries.get_effective_row(connection, marked, None).empty
    status = queries.get_account_status(connection, card)
    assert status.current_through == datetime.date(2026, 3, 6)


# --- real repeat purchases are never lost --------------------------------------


def test_two_identical_coffees_by_csv_and_sync_count_as_two(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: each synced coffee pairs with one CSV coffee, none is lost."""
    load_csv(connection, card, [COFFEE, COFFEE])
    synced = [
        synced_row("sf-1", datetime.date(2026, 3, 4), -450, "Starbucks"),
        synced_row("sf-2", datetime.date(2026, 3, 4), -450, "Starbucks"),
    ]

    load_sync(connection, card, synced)

    assert len(mark_rows(connection)) == 2
    assert counted_total(connection) == -900


def test_two_identical_coffees_from_one_csv_alone_both_count(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: rows that arrived the same way are never compared."""
    load_csv(connection, card, [COFFEE, COFFEE])

    assert mark_rows(connection) == []
    assert counted_total(connection) == -900


def test_identical_coffees_from_two_syncs_of_one_method_are_not_marked(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: same method means no comparison, even with different IDs."""
    load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 4), -450, "Starbucks")],
    )
    load_sync(
        connection,
        card,
        [synced_row("sf-2", datetime.date(2026, 3, 4), -450, "Starbucks")],
    )

    assert mark_rows(connection) == []
    assert counted_total(connection) == -900


def test_a_marked_row_is_never_the_partner_of_a_later_row(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: a duplicate of a duplicate is counted, not marked."""
    load_csv(connection, card, [COFFEE])
    load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 4), -450, "Starbucks")],
    )

    # A second CSV with a new identical row one day later. Its only possible
    # partners are the first CSV row (already taken) and the marked sync row
    # (never a partner), so it stays unmarked and counts.
    later = (datetime.date(2026, 3, 5), -450, "STARBUCKS #123 SEATTLE LATE")
    result = load_csv(connection, card, [later])

    assert result.possible_duplicates == 0
    assert len(mark_rows(connection)) == 1
    assert counted_total(connection) == -900


def test_a_synced_refund_is_counted_not_marked_against_a_purchase(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: +450 within 5 days of a -450 CSV purchase is a real refund."""
    load_csv(connection, card, [COFFEE])

    result = load_sync(
        connection,
        card,
        [synced_row("sf-1", datetime.date(2026, 3, 5), 450, "Starbucks refund")],
    )

    assert result.possible_duplicates == 0
    assert mark_rows(connection) == []
    assert counted_total(connection) == 0
