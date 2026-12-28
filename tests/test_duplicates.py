"""Tests for possible-duplicate marks: the view, pairing, and review actions.

All data is invented.
"""

import dataclasses
import datetime
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import (
    capital_one_card_file,
    insert_cross_source_pair,
    raw_insert_piece,
)
from sync_stand_in import synced_row

from finance import (
    category_jobs,
    duplicates,
    follow_up,
    items,
    queries,
    records,
    rules,
    splits,
    transfers,
    uploads,
)

VIEW_SQL_PATH = Path(__file__).parent.parent / "finance" / "views.sql"


def mark(
    connection: sqlite3.Connection,
    marked_id: int,
    matched_id: int,
    status: str = duplicates.WAITING,
) -> None:
    """Helper: insert one mark with raw SQL (no `load_sync` needed)."""
    connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at)"
        " VALUES (?, ?, '2026-10-30T09:00:00', ?, '2026-10-30T09:00:00')",
        (marked_id, matched_id, status),
    )


def ids_in_view(connection: sqlite3.Connection) -> set[int]:
    """Helper: every transaction id the view lists."""
    rows = connection.execute(
        "SELECT DISTINCT transaction_id FROM v_effective_transactions"
    ).fetchall()
    return {row[0] for row in rows}


# --- the view leaves marked rows out -------------------------------------------


@pytest.mark.parametrize("status", duplicates.HIDING_STATUSES)
def test_a_waiting_or_confirmed_mark_hides_the_marked_row(
    connection: sqlite3.Connection, account_id: int, status: str
) -> None:
    """Check: the marked row leaves the view; the matched row stays."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    mark(connection, synced_row, csv_row, status)

    assert ids_in_view(connection) == {csv_row}


def test_a_kept_both_mark_hides_nothing(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: after "keep both" both rows count."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    mark(connection, synced_row, csv_row, duplicates.KEPT_BOTH)

    assert ids_in_view(connection) == {csv_row, synced_row}


def test_a_marked_receipt_shows_no_pieces_either(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: half 2 of the view (the pieces) obeys the mark too."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )
    raw_insert_piece(connection, synced_row, 1, -200)
    raw_insert_piece(connection, synced_row, 2, -250)
    mark(connection, synced_row, csv_row)

    assert ids_in_view(connection) == {csv_row}


def test_the_view_text_uses_the_hiding_statuses_only() -> None:
    """Check: views.sql names each hiding status and never `kept_both`."""
    view_text = VIEW_SQL_PATH.read_text(encoding="utf-8")
    assert "possible_duplicates" in view_text
    for status in duplicates.HIDING_STATUSES:
        assert f"'{status}'" in view_text
    assert "kept_both" not in view_text


# --- pairing new rows with partners (pure) -------------------------------------

DAY = datetime.date(2026, 3, 3)


def new_row(position: int, days_after: int = 0, cents: int = -450, currency="USD"):
    """Helper: a new row `days_after` days after 3 March."""
    return duplicates.NewRow(
        position, DAY + datetime.timedelta(days=days_after), cents, currency
    )


def partner(
    transaction_id: int, days_after: int = 0, cents: int = -450, currency="USD"
):
    """Helper: a partner row `days_after` days after 3 March."""
    return duplicates.Partner(
        transaction_id, DAY + datetime.timedelta(days=days_after), cents, currency
    )


def test_the_booking_day_counts_as_a_second_date() -> None:
    """Check: a copy stored under the booking day is found 8 days later.

    Without the booking day the same row finds nothing.
    """
    stored = [partner(1, days_after=8)]
    booked = duplicates.NewRow(0, DAY, -450, "USD", DAY + datetime.timedelta(days=8))
    assert duplicates.pair_new_rows([booked], stored) == {0: 1}
    assert duplicates.pair_new_rows([new_row(0)], stored) == {}

    other_amount = [partner(1, days_after=8, cents=-451)]
    assert duplicates.pair_new_rows([booked], other_amount) == {}


def booked_row(position: int, bought: int, booked: int) -> duplicates.NewRow:
    """Helper: a new row bought and booked so many days after 3 March."""
    booked_on = DAY + datetime.timedelta(days=booked)
    return dataclasses.replace(new_row(position, bought), booked_on=booked_on)


def test_equal_amounts_each_find_their_own_copy() -> None:
    """Check: a booking day never takes a copy that another row needs."""
    # Both copies are dated rightly; the late one comes first in the sync.
    rows = [booked_row(0, 0, 8), booked_row(1, 8, 8)]
    stored = [partner(1, days_after=8), partner(2, days_after=0)]
    assert duplicates.pair_new_rows(rows, stored) == {0: 2, 1: 1}

    # Both copies are dated by their booking; row 1 has to move along.
    rows = [booked_row(0, 8, 16), booked_row(1, 0, 8)]
    stored = [partner(1, days_after=8), partner(2, days_after=16)]
    assert duplicates.pair_new_rows(rows, stored) == {0: 2, 1: 1}

    # A third equal purchase has no copy, so it stays and counts.
    rows.append(booked_row(2, 8, 8))
    assert len(duplicates.pair_new_rows(rows, stored)) == 2


def test_one_match_two_days_apart() -> None:
    """Check: a new row pairs with a partner two days away."""
    assert duplicates.pair_new_rows([new_row(0, 2)], [partner(10)]) == {0: 10}


def test_exactly_five_days_apart_matches_and_six_never_does() -> None:
    """Check: the window is 5 days inclusive."""
    assert duplicates.pair_new_rows([new_row(0, 5)], [partner(10)]) == {0: 10}
    assert duplicates.pair_new_rows([new_row(0, 6)], [partner(10)]) == {}


def test_a_different_currency_never_pairs() -> None:
    """Check: same number, other currency, is not the same purchase."""
    assert duplicates.pair_new_rows([new_row(0)], [partner(10, currency="EUR")]) == {}


def test_empty_lists_give_nothing() -> None:
    """Check: no new rows or no partners pairs nothing."""
    assert duplicates.pair_new_rows([], [partner(10)]) == {}
    assert duplicates.pair_new_rows([new_row(0)], []) == {}
    assert duplicates.pair_new_rows([], []) == {}


def test_two_new_coffees_pair_one_to_one_with_two_partner_coffees() -> None:
    """Check: identical purchases pair one to one, never many to one."""
    pairs = duplicates.pair_new_rows(
        [new_row(0, 1), new_row(1, 1)], [partner(10), partner(11)]
    )

    assert sorted(pairs.values()) == [10, 11]
    assert sorted(pairs) == [0, 1]


def test_a_partner_is_used_once_and_the_farther_new_row_stays_unpaired() -> None:
    """Check: partner on 3 March, new rows on 3 and 6 March: only the near one pairs."""
    pairs = duplicates.pair_new_rows([new_row(0, 0), new_row(1, 3)], [partner(10)])

    assert pairs == {0: 10}


def test_a_tie_in_days_goes_to_the_partner_stored_earlier() -> None:
    """Check: equal distance is settled by the lower transaction id."""
    pairs = duplicates.pair_new_rows(
        [new_row(0, 0)], [partner(12, days_after=-1), partner(11, days_after=1)]
    )

    assert pairs == {0: 11}


def test_the_closest_of_three_candidates_wins_and_others_stay_free() -> None:
    """Check: the nearest partner is taken; a second new row can use another."""
    partners = [partner(10, 0), partner(11, 2), partner(12, 4)]

    one_row = duplicates.pair_new_rows([new_row(0, 0)], partners)
    two_rows = duplicates.pair_new_rows([new_row(0, 0), new_row(1, 0)], partners)

    assert one_row == {0: 10}
    assert two_rows == {0: 10, 1: 11}


def test_a_refund_never_pairs_with_a_purchase() -> None:
    """Check: +450 and -450 are different amounts, not the same purchase."""
    assert duplicates.pair_new_rows([new_row(0, 0, cents=450)], [partner(10)]) == {}


# --- reading partners and writing marks ----------------------------------------


def add_row(
    connection: sqlite3.Connection,
    account: int,
    method: str,
    row_date: str,
    cents: int = -450,
    tag: str = "x",
) -> int:
    """Helper: one bank row under a fresh upload of the given method."""
    upload = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
        " duplicates_skipped, method)"
        " VALUES (?, '2026-10-30T09:00:00', 'f', 1, 0, ?)",
        (account, method),
    ).lastrowid
    return connection.execute(
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source, fingerprint, occurrence)"
        " VALUES (?, ?, ?, ?, 'USD', 'T', 'bank', ?, 1)",
        (account, upload, row_date, cents, f"{method}-{row_date}-{cents}-{tag}"),
    ).lastrowid


def partner_ids(connection: sqlite3.Connection, account: int, method: str) -> set[int]:
    """Helper: partners for a batch of `method` covering 10-12 March."""
    found = duplicates.read_partners(
        connection,
        account,
        method,
        datetime.date(2026, 3, 10),
        datetime.date(2026, 3, 12),
    )
    return {one.transaction_id for one in found}


def test_read_partners_only_returns_other_method_bank_rows_in_the_window(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the partner read filters by method, window, manual rows and marks."""
    inside = add_row(connection, account_id, "csv", "2026-03-08", tag="in")
    edge_after = add_row(connection, account_id, "csv", "2026-03-17", tag="edge")
    too_early = add_row(connection, account_id, "csv", "2026-03-04", tag="early")
    too_late = add_row(connection, account_id, "csv", "2026-03-18", tag="late")
    same_method = add_row(connection, account_id, "simplefin", "2026-03-11")
    manual = records.add_transaction(
        connection, account_id, datetime.date(2026, 3, 11), -450, "USD", "Manual"
    )

    found = partner_ids(connection, account_id, "simplefin")

    assert found == {inside, edge_after}
    assert {too_early, too_late, same_method, manual}.isdisjoint(found)


def test_read_partners_leaves_out_marked_rows_and_live_partners(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: marked rows, and partners of waiting/confirmed marks, are not offered."""
    csv_row = add_row(connection, account_id, "csv", "2026-03-11", tag="a")
    synced_row = add_row(connection, account_id, "simplefin", "2026-03-11", tag="a")
    mark(connection, synced_row, csv_row)
    marked_csv = add_row(connection, account_id, "csv", "2026-03-11", tag="b")
    other_sync = add_row(connection, account_id, "simplefin", "2026-03-11", tag="b")
    mark(connection, marked_csv, other_sync, duplicates.CONFIRMED)

    assert partner_ids(connection, account_id, "enable_banking") == set()


def test_read_partners_offers_the_partner_of_a_kept_both_mark_again(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: "keep both" frees the older row to be matched later."""
    csv_row = add_row(connection, account_id, "csv", "2026-03-11")
    synced_row = add_row(connection, account_id, "simplefin", "2026-03-11")
    mark(connection, synced_row, csv_row, duplicates.KEPT_BOTH)

    found = partner_ids(connection, account_id, "enable_banking")

    # The kept row itself is never offered; its old partner is.
    assert found == {csv_row}


def test_insert_marks_writes_waiting_rows(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: each pair becomes one waiting mark, found and changed together."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -450, "2026-10-01", "2026-10-02"
    )

    duplicates.insert_marks(connection, [(synced_row, csv_row)], "2026-11-02T08:00:00")

    row = connection.execute("SELECT * FROM possible_duplicates").fetchone()
    assert row["transaction_id"] == synced_row
    assert row["matched_transaction_id"] == csv_row
    assert row["status"] == duplicates.WAITING
    assert row["found_at"] == row["status_changed_at"] == "2026-11-02T08:00:00"


# --- the review list and the two actions ---------------------------------------


def make_marks(
    connection: sqlite3.Connection, account: int, count: int
) -> list[tuple[int, int]]:
    """Helper: `count` waiting marks, each between its own CSV and synced row."""
    pairs = []
    for index in range(count):
        csv_row, synced_row = insert_cross_source_pair(
            connection, account, -1000 - index, "2026-10-01", "2026-10-03"
        )
        mark(connection, synced_row, csv_row)
        pairs.append((csv_row, synced_row))
    return pairs


def view_total(connection: sqlite3.Connection) -> int:
    """Helper: the sum of every amount the view lists."""
    row = connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM v_effective_transactions"
    ).fetchone()
    return int(row[0])


def test_list_marks_has_its_columns(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: both sides, the day gap, the account and the method labels."""
    (csv_row, synced_row), *_ = make_marks(connection, account_id, 1)

    frame = duplicates.list_marks(connection)

    assert list(frame.columns) == duplicates.MARK_COLUMNS
    row = frame.iloc[0]
    assert row["new_transaction_id"] == synced_row
    assert row["kept_transaction_id"] == csv_row
    assert row["days_apart"] == 2
    assert row["new_method_label"] == "SimpleFIN"
    assert row["kept_method_label"] == "CSV"
    assert row["status"] == duplicates.WAITING


def test_list_marks_filters_by_status_and_is_empty_with_all_columns(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: each status lists its own marks; none gives an empty frame."""
    empty = duplicates.list_marks(connection)
    assert empty.empty
    assert list(empty.columns) == duplicates.MARK_COLUMNS

    (csv_row, synced_row), *_ = make_marks(connection, account_id, 1)
    assert len(duplicates.list_marks(connection, duplicates.WAITING)) == 1
    assert duplicates.list_marks(connection, duplicates.CONFIRMED).empty
    assert duplicates.count_waiting(connection) == 1


def test_list_marks_shows_the_newest_first(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the most recently found mark is on top."""
    make_marks(connection, account_id, 2)
    connection.execute(
        "UPDATE possible_duplicates SET found_at = '2026-11-05T09:00:00'"
        " WHERE mark_id = 1"
    )

    frame = duplicates.list_marks(connection)

    assert list(frame["mark_id"]) == [1, 2]


def test_confirm_marks_changes_only_waiting_marks_and_not_the_totals(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: 20 waiting marks confirm at once; totals do not move."""
    make_marks(connection, account_id, 20)
    total_before = view_total(connection)
    ids = [int(one) for one in duplicates.list_marks(connection)["mark_id"]]

    changed = duplicates.confirm_marks(
        connection, ids, datetime.datetime(2026, 11, 3, 10, 0, 0)
    )
    changed_again = duplicates.confirm_marks(connection, ids)

    assert changed == 20
    assert changed_again == 0
    assert len(duplicates.list_marks(connection, duplicates.CONFIRMED)) == 20
    assert view_total(connection) == total_before
    row = connection.execute(
        "SELECT status_changed_at FROM possible_duplicates WHERE mark_id = 1"
    ).fetchone()
    assert row[0] == "2026-11-03T10:00:00"


def test_keep_both_returns_the_row_to_the_view_and_runs_the_follow_up(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: waiting becomes kept_both and the row counts again."""
    (csv_row, synced_row), *_ = make_marks(connection, account_id, 1)
    assert synced_row not in ids_in_view(connection)

    result = duplicates.keep_both(connection, 1, datetime.datetime(2026, 11, 3))

    assert synced_row in ids_in_view(connection)
    status = connection.execute(
        "SELECT status, status_changed_at FROM possible_duplicates"
    ).fetchone()
    assert status["status"] == duplicates.KEPT_BOTH
    assert status["status_changed_at"] == "2026-11-03T00:00:00"
    assert isinstance(result, follow_up.FollowUpResult)


def test_a_returning_row_the_jobs_never_saw_gives_a_warning(
    connection: sqlite3.Connection, account_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row counts again although the jobs were not reached, so the pages say so."""
    make_marks(connection, account_id, 1)
    category_jobs.run_jobs(connection)
    assert category_jobs.warnings(connection) == []

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("stop")

    monkeypatch.setattr(follow_up, "run_follow_up_steps", fail)
    with pytest.raises(RuntimeError):
        duplicates.keep_both(connection, 1)
    assert len(category_jobs.warnings(connection)) == 2


def test_keep_both_runs_the_rules_on_the_returning_row(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the row that comes back is categorized like a new row."""
    rules.add_rule(connection, "TEST SHOP", "food", None)
    (csv_row, synced_row), *_ = make_marks(connection, account_id, 1)

    duplicates.keep_both(connection, 1)

    row = connection.execute(
        "SELECT category FROM v_effective_transactions WHERE transaction_id = ?",
        (synced_row,),
    ).fetchone()
    assert row is not None
    assert row["category"] != "uncategorized"


def test_keep_both_refuses_an_unknown_or_already_kept_mark(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a plain ValueError for a missing mark or a second keep."""
    make_marks(connection, account_id, 1)
    with pytest.raises(ValueError):
        duplicates.keep_both(connection, 99)

    duplicates.keep_both(connection, 1)

    with pytest.raises(ValueError):
        duplicates.keep_both(connection, 1)


def test_a_kept_pair_is_not_marked_again_by_the_same_sync_or_a_new_csv(
    connection: sqlite3.Connection, make_account
) -> None:
    """Check: after keep both the same purchase is never marked again."""
    card = make_account("capital_one_card")
    stand_in = synced_row("sf-1", datetime.date(2026, 3, 5), -450, "Starbucks")
    uploads.load_upload(
        connection,
        card,
        "card.csv",
        capital_one_card_file([("2026-03-03", "STARBUCKS #123 SEATTLE", "4.50", "")]),
        datetime.datetime(2026, 10, 30, 9, 0, 0),
    )
    uploads.load_sync(connection, card, "simplefin", [stand_in])
    duplicates.keep_both(connection, 1)

    again = uploads.load_sync(connection, card, "simplefin", [stand_in])
    other = uploads.load_sync(
        connection,
        card,
        "enable_banking",
        [synced_row("eb-1", datetime.date(2026, 3, 5), -450, "Starbucks")],
    )

    assert again.possible_duplicates == 0
    # The CSV row is free again (its old pair was dissolved), so a sync from a
    # third source may pair with it; that is a NEW purchase copy, not a repeat.
    assert other.possible_duplicates == 1
    assert (
        connection.execute(
            "SELECT status FROM possible_duplicates WHERE mark_id = 1"
        ).fetchone()[0]
        == duplicates.KEPT_BOTH
    )


def test_the_freed_partner_can_be_paired_with_a_later_new_row(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: keep both frees the older row for a later match."""
    make_marks(connection, account_id, 1)
    duplicates.keep_both(connection, 1)

    found = duplicates.read_partners(
        connection,
        account_id,
        "enable_banking",
        datetime.date(2026, 10, 1),
        datetime.date(2026, 10, 3),
    )

    assert [one.transaction_id for one in found] == [1]


# --- confirm, keep both and undo against the monthly figures --------------------


def monthly_figures(connection: sqlite3.Connection) -> list[dict]:
    """Helper: spending, income and savings for each month of 2026."""
    frame = queries.get_monthly_figures(connection, queries.Filters.for_year(2026))
    return frame.to_dict(orient="records")


def status_of(connection: sqlite3.Connection, mark_id: int = 1) -> str:
    """Helper: one mark's state."""
    row = connection.execute(
        "SELECT status FROM possible_duplicates WHERE mark_id = ?", (mark_id,)
    ).fetchone()
    return row[0]


def test_confirming_changes_no_monthly_total(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: confirming changes no monthly total."""
    make_marks(connection, account_id, 2)
    before = monthly_figures(connection)

    duplicates.confirm_marks(connection, [1, 2])

    assert monthly_figures(connection) == before


def test_keep_both_makes_both_rows_count(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the month's spending grows by exactly the returned row."""
    make_marks(connection, account_id, 1)
    before = monthly_figures(connection)

    duplicates.keep_both(connection, 1)

    after = monthly_figures(connection)
    spent_before = sum(line["spent_cents"] for line in before)
    spent_after = sum(line["spent_cents"] for line in after)
    assert (spent_before, spent_after) == (1000, 2000)


@pytest.mark.parametrize("choice", ["confirm", "keep"])
def test_keep_both_refuses_a_mark_that_is_no_longer_waiting(
    connection: sqlite3.Connection, account_id: int, choice: str
) -> None:
    """Check: a stale card changes nothing."""
    make_marks(connection, account_id, 1)
    if choice == "confirm":
        duplicates.confirm_marks(connection, [1])
    else:
        duplicates.keep_both(connection, 1)
    status = status_of(connection)

    with pytest.raises(ValueError):
        duplicates.keep_both(connection, 1)

    assert status_of(connection) == status


def test_undo_after_confirm_makes_the_mark_wait_again(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: nothing to run and no total moves."""
    make_marks(connection, account_id, 1)
    category_jobs.run_jobs(connection)
    before = monthly_figures(connection)
    duplicates.confirm_marks(connection, [1])

    result = duplicates.undo_choice(connection, 1, datetime.datetime(2026, 11, 4))

    assert result is None
    assert status_of(connection) == duplicates.WAITING
    assert monthly_figures(connection) == before
    assert category_jobs.warnings(connection) == []


def test_undo_after_keep_both_leaves_every_month_as_it_was(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: with an amount that has odd cents."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, -1037, "2026-10-01", "2026-10-03"
    )
    mark(connection, synced_row, csv_row)
    category_jobs.run_jobs(connection)
    before = monthly_figures(connection)
    duplicates.keep_both(connection, 1)
    assert monthly_figures(connection) != before

    result = duplicates.undo_choice(connection, 1)

    assert isinstance(result, follow_up.FollowUpResult)
    assert status_of(connection) == duplicates.WAITING
    assert monthly_figures(connection) == before
    assert synced_row not in ids_in_view(connection)
    assert category_jobs.warnings(connection) == []


def test_undo_hides_a_split_returning_row_and_keeps_its_pieces(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the pieces leave the figures with their row and are not deleted."""
    (_, synced_row), *_ = make_marks(connection, account_id, 1)
    before = monthly_figures(connection)
    duplicates.keep_both(connection, 1)
    pieces = [splits.SplitPiece(-600, "groceries"), splits.SplitPiece(-400, "gifts")]
    splits.split_transaction(connection, synced_row, pieces)

    duplicates.undo_choice(connection, 1)

    assert monthly_figures(connection) == before
    count = connection.execute("SELECT COUNT(*) FROM transaction_splits").fetchone()
    assert count[0] == 2


def make_transfer(connection: sqlite3.Connection, row_id: int, other_id: int) -> None:
    """Helper: a confirmed transfer on the returned row."""
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id, status,"
        " made_by, created_at) VALUES (?, ?, 'confirmed', 'user', '2026-11-01')",
        (row_id, other_id),
    )


def make_item_link(connection: sqlite3.Connection, row_id: int, other_id: int) -> None:
    """Helper: the returned row linked to an item."""
    item_id = items.add_item(connection, "Sample Couch")
    items.link_transaction(connection, row_id, item_id, "purchase")


def make_flight_link(
    connection: sqlite3.Connection, row_id: int, other_id: int
) -> None:
    """Helper: the returned row linked to a flight (raw SQL, no airports needed)."""
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id) VALUES (1, ?)",
        (row_id,),
    )


@pytest.mark.parametrize(
    ("use", "words"),
    [
        (make_transfer, "transfer"),
        (make_item_link, "item"),
        (make_flight_link, "flight"),
    ],
)
def test_undo_is_refused_when_the_returned_row_is_used_elsewhere(
    connection: sqlite3.Connection,
    account_id: int,
    make_account: Callable[[str], int],
    use: Callable,
    words: str,
) -> None:
    """Check: the message says why and nothing changes."""
    (_, synced_row), *_ = make_marks(connection, account_id, 1)
    duplicates.keep_both(connection, 1)
    # Money coming in to another account, the other half a transfer needs.
    other_id = records.add_transaction(
        connection,
        make_account("capital_one_360_checking"),
        datetime.date(2026, 10, 3),
        1000,
        "USD",
        "Sample deposit",
    )
    # The row may have been paired or linked by the follow-up already.
    connection.execute("DELETE FROM transfer_pairs")
    use(connection, synced_row, other_id)

    with pytest.raises(ValueError, match=words):
        duplicates.undo_choice(connection, 1)

    assert status_of(connection) == duplicates.KEPT_BOTH
    assert synced_row in ids_in_view(connection)


def test_undo_is_refused_when_the_partner_was_matched_again(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: each row stays in at most one live pair."""
    (csv_row, _), *_ = make_marks(connection, account_id, 1)
    duplicates.keep_both(connection, 1)
    _, later_row = insert_cross_source_pair(
        connection, account_id, -1000, "2026-09-01", "2026-10-04"
    )
    mark(connection, later_row, csv_row)

    with pytest.raises(ValueError, match="matched"):
        duplicates.undo_choice(connection, 1)

    assert status_of(connection) == duplicates.KEPT_BOTH


@pytest.mark.parametrize("mark_id", [1, 99])
def test_undo_refuses_a_waiting_or_unknown_mark(
    connection: sqlite3.Connection, account_id: int, mark_id: int
) -> None:
    """Check: there is nothing to take back."""
    make_marks(connection, account_id, 1)

    with pytest.raises(ValueError):
        duplicates.undo_choice(connection, mark_id)

    assert status_of(connection) == duplicates.WAITING


def make_auto_transfer(
    connection: sqlite3.Connection,
    account_id: int,
    make_account: Callable[[str], int],
) -> int:
    """Helper: two equal transfers; "keep both" will pair the second one.

    The first (CSV) row is already paired with its deposit, so the returned row
    and the second deposit are a clear match.
    """
    make_marks(connection, account_id, 1)
    savings = make_account("capital_one_360_checking")
    for day, text in ((1, "First deposit"), (3, "Second deposit")):
        records.add_transaction(
            connection, savings, datetime.date(2026, 10, day), 1000, "USD", text
        )
        transfers.detect_transfers(connection)
    category_jobs.run_jobs(connection)
    return int(
        connection.execute(
            "SELECT transaction_id FROM possible_duplicates WHERE mark_id = 1"
        ).fetchone()[0]
    )


def pair_count(connection: sqlite3.Connection) -> int:
    """Helper: how many transfer pairs are stored."""
    return connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0]


def test_undo_takes_back_the_transfer_that_keep_both_itself_made(
    connection: sqlite3.Connection,
    account_id: int,
    make_account: Callable[[str], int],
) -> None:
    """Check: choose then undo leaves every month as before, and can be redone."""
    make_auto_transfer(connection, account_id, make_account)
    before = monthly_figures(connection)
    assert duplicates.keep_both(connection, 1).transfers_found == 1

    duplicates.undo_choice(connection, 1)

    assert status_of(connection) == duplicates.WAITING
    assert pair_count(connection) == 1
    assert monthly_figures(connection) == before
    assert duplicates.keep_both(connection, 1).transfers_found == 1


def test_undo_keeps_a_transfer_found_at_another_time_and_refuses(
    connection: sqlite3.Connection,
    account_id: int,
    make_account: Callable[[str], int],
) -> None:
    """Check: a later pairing is not this choice's, so nothing is removed."""
    make_auto_transfer(connection, account_id, make_account)
    duplicates.keep_both(connection, 1, datetime.datetime(2026, 11, 3, 9, 0, 0))
    # A stored pair cannot be edited, so the choice's time is moved instead:
    # the pair now looks as if it was found at another moment.
    connection.execute(
        "UPDATE possible_duplicates SET status_changed_at = '2026-11-02T09:00:00'"
    )
    assert pair_count(connection) == 2

    with pytest.raises(ValueError, match="transfer"):
        duplicates.undo_choice(connection, 1)

    assert pair_count(connection) == 2
    assert status_of(connection) == duplicates.KEPT_BOTH


def test_a_refused_undo_puts_its_own_transfer_back(
    connection: sqlite3.Connection,
    account_id: int,
    make_account: Callable[[str], int],
) -> None:
    """Check: the choice's pair survives when something else refuses the undo."""
    make_auto_transfer(connection, account_id, make_account)
    duplicates.keep_both(connection, 1)
    csv_row = connection.execute(
        "SELECT matched_transaction_id FROM possible_duplicates WHERE mark_id = 1"
    ).fetchone()[0]
    _, later_row = insert_cross_source_pair(
        connection, account_id, -1000, "2026-09-01", "2026-10-04"
    )
    mark(connection, later_row, csv_row)

    with pytest.raises(ValueError, match="matched"):
        duplicates.undo_choice(connection, 1)

    assert pair_count(connection) == 2
