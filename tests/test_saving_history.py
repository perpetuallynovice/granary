"""Tests for the Savings page's database reads (invented data only).

Every expected figure is worked out by hand in whole cents. `TODAY` is fixed, so
"the current month" means the same thing whenever the tests run.
"""

import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import (
    FIXED_UPLOAD_TIME,
    schwab_brokerage_file,
    schwab_checking_file,
    store_rates,
)
from household import THREE_IDS, add_set, start_people

from finance import fx, items, projections, queries, records, splits, uploads
from finance.queries import Filters

TODAY = datetime.date(2026, 6, 15)
JAN = datetime.date(2026, 1, 10)
FEB = datetime.date(2026, 2, 10)
MAR = datetime.date(2026, 3, 10)
JUNE = datetime.date(2026, 6, 2)


def add(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    category: str | None = None,
    currency: str = "USD",
) -> int:
    """Helper: add one manual transaction, optionally categorized."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "TEST ROW"
    )
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    return transaction_id


def history(
    connection: sqlite3.Connection, person: str = "everyone", currency: str = "USD"
):
    """Helper: read the saving history as of the fixed `TODAY`."""
    return queries.get_saving_history(connection, person, currency, TODAY)


# ---------- which months count ----------


def test_rows_in_the_current_month_are_left_out(connection, make_typed_account) -> None:
    """Check: June is still in progress on 15 June, so its money isn't counted.

    The span ends in May, the month before today's. April and May have no rows,
    but they sit inside the span, so they count as zero-saving months.
    """
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, MAR, 100000, "salary")
    add(connection, checking, JUNE, -99999, "groceries")

    frame = history(connection)

    assert list(frame["month"]) == ["2026-03", "2026-04", "2026-05"]
    assert list(frame["saved_cents"]) == [100000, 0, 0]


def test_months_after_the_latest_row_are_not_zeros(
    connection, make_typed_account
) -> None:
    """Check: uploads stopped in February, so March to May aren't zero months."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary")
    add(connection, checking, FEB, 100000, "salary")

    frame = history(connection)

    assert list(frame["month"]) == ["2026-01", "2026-02"]


def test_an_empty_month_inside_the_span_is_listed_with_zeros(
    connection, make_typed_account
) -> None:
    """Check: February has no rows but sits inside the span, so it counts as 0."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary")
    add(connection, checking, MAR, 100000, "salary")

    frame = history(connection)

    assert list(frame["month"]) == ["2026-01", "2026-02", "2026-03"]
    assert list(frame["saved_cents"]) == [100000, 0, 100000]


def test_a_three_month_span_gives_three_rows(connection, make_typed_account) -> None:
    """Check: the `all_time` trap, not about 120,000 rows."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary")
    add(connection, checking, MAR, -100, "groceries")

    assert len(history(connection)) == 3


def test_transfers_do_not_move_either_end_of_the_span(
    connection, make_typed_account
) -> None:
    """Check: a transfer before and after the real rows widens nothing."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, datetime.date(2025, 6, 1), -5000, "transfer")
    add(connection, checking, FEB, 100000, "salary")
    add(connection, checking, datetime.date(2026, 5, 1), -5000, "transfer")

    frame = history(connection)

    assert list(frame["month"]) == ["2026-02"]
    assert int(frame["saved_cents"].sum()) == 100000


def test_a_history_of_only_transfers_is_empty(connection, make_typed_account) -> None:
    """Check: transfers alone are not spending or income, so no history exists."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, FEB, -5000, "transfer")

    assert history(connection).empty


def test_a_row_with_no_category_counts(connection, make_typed_account) -> None:
    """Check: an uncategorized row moves the span and total."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary")
    add(connection, checking, MAR, -2500)

    frame = history(connection)

    assert list(frame["month"]) == ["2026-01", "2026-02", "2026-03"]
    assert int(frame["spent_cents"].sum()) == 2500


def test_the_person_filter_narrows_the_span(connection, make_typed_account) -> None:
    """Check: each person's span and figures follow that person's rows only."""
    kira = make_typed_account("K checking", "p1", "checking")
    lennox = make_typed_account("L checking", "p2", "checking")
    add(connection, kira, JAN, 100000, "salary")
    add(connection, lennox, FEB, 70000, "salary")
    add(connection, lennox, MAR, 70000, "salary")

    assert list(history(connection, "p1")["month"]) == ["2026-01"]
    assert list(history(connection, "p2")["month"]) == ["2026-02", "2026-03"]
    assert len(history(connection)) == 3
    assert int(history(connection, "p2")["saved_cents"].sum()) == 140000


def test_a_person_with_no_rows_has_no_history(connection, make_typed_account) -> None:
    """Check: p2 has no rows, even though p1 does."""
    kira = make_typed_account("K checking", "p1", "checking")
    add(connection, kira, JAN, 100000, "salary")

    assert history(connection, "p2").empty


COLUMNS = ["month", "currency", "spent_cents", "earned_cents", "saved_cents"]


def test_history_only_in_the_current_month_is_empty(
    connection, make_typed_account
) -> None:
    """Check: no complete month yet gives an empty table, and no error.

    Without an early return the range would run backwards, and `Filters` refuses
    a backwards range.
    """
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JUNE, 100000, "salary")

    frame = history(connection)

    assert frame.empty
    assert list(frame.columns) == [*COLUMNS, "rows_left_out"]


def test_no_rows_at_all_gives_an_empty_table_with_every_column(connection) -> None:
    """Check: an empty database gives an empty table, and no error."""
    frame = history(connection)

    assert frame.empty
    assert list(frame.columns) == [*COLUMNS, "rows_left_out"]


def test_today_defaults_to_the_real_date(connection, make_typed_account) -> None:
    """Check: with no `today`, old rows still count (they are long complete)."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, datetime.date(2020, 1, 10), 100000, "salary")

    frame = queries.get_saving_history(connection, "everyone", "USD")

    assert list(frame["month"]) == ["2020-01"]


# ---------- the money rules ----------


def test_a_split_receipt_counts_once(connection, make_typed_account) -> None:
    """Check: pieces of 100.00 and 20.00 add to 120.00, not 240.00."""
    card = make_typed_account("Card", "p1", "credit_card")
    receipt = add(connection, card, JAN, -12000)
    pieces = [
        splits.SplitPiece(-10000, "groceries"),
        splits.SplitPiece(-2000, "household"),
    ]
    splits.split_transaction(connection, receipt, pieces)

    frame = history(connection)

    assert int(frame["spent_cents"].sum()) == 12000
    assert int(frame["saved_cents"].sum()) == -12000


def test_a_refund_lowers_spending_and_is_not_income(
    connection, make_typed_account
) -> None:
    """Check: 40.00 spent then 15.00 refunded is 25.00 spent and no income."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -4000, "clothing")
    add(connection, card, JAN, 1500, "clothing")

    frame = history(connection)

    assert int(frame["spent_cents"].sum()) == 2500
    assert int(frame["earned_cents"].sum()) == 0
    assert int(frame["saved_cents"].sum()) == -2500


def test_foreign_rows_convert_at_their_own_date(connection, make_typed_account) -> None:
    """Check: each NZD row uses its own day's rate, not one shared rate.

    100.00 NZD at 2.00 NZD and 1.00 USD per euro is 50.00 USD. A month later,
    at 1.60 NZD per euro, it is 62.50 USD.
    """
    savings = make_typed_account("NZ savings", "p1", "savings", currency="NZD")
    store_rates(
        connection,
        {
            ("2026-01-10", "NZD"): 2_000_000,
            ("2026-01-10", "USD"): 1_000_000,
            ("2026-02-10", "NZD"): 1_600_000,
            ("2026-02-10", "USD"): 1_000_000,
        },
    )
    add(connection, savings, JAN, 10000, "salary", currency="NZD")
    add(connection, savings, FEB, 10000, "salary", currency="NZD")

    frame = history(connection)

    assert list(frame["earned_cents"]) == [5000, 6250]
    assert int(frame["rows_left_out"].sum()) == 0


def test_a_row_with_no_rate_is_reported_as_left_out(
    connection, make_typed_account
) -> None:
    """Check: the row adds nothing to the money and is counted instead."""
    checking = make_typed_account("Checking", "p1", "checking")
    savings = make_typed_account("NZ savings", "p1", "savings", currency="NZD")
    add(connection, checking, JAN, 100000, "salary")
    add(connection, savings, FEB, 10000, "salary", currency="NZD")

    frame = history(connection)

    assert list(frame["month"]) == ["2026-01", "2026-02"]
    assert list(frame["rows_left_out"]) == [0, 1]
    assert int(frame["saved_cents"].sum()) == 100000


def test_the_figures_equal_get_monthly_figures(connection, make_typed_account) -> None:
    """Check: the same range gives exactly the Dashboard's table."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary")
    add(connection, checking, FEB, -3333, "groceries")
    add(connection, checking, MAR, 7, "salary")

    frame = history(connection)
    filters = Filters(JAN.replace(day=1), datetime.date(2026, 3, 31))
    expected = queries.get_monthly_figures(connection, filters)

    assert frame.to_dict("records") == expected.to_dict("records")


@pytest.mark.parametrize("person", ["", None])
def test_an_empty_person_is_refused(connection, person: object) -> None:
    """Check: the same person rule as `Filters`, with a clear error."""
    with pytest.raises(ValueError):
        history(connection, person)


# ---------- converting an estimate at the latest stored rate ----------


def test_matching_currencies_return_the_same_amount(connection) -> None:
    """Check: no rate is needed, or even looked for."""
    assert fx.convert_at_latest_rate(connection, 12345, "USD", "USD") == 12345


def test_the_newest_stored_rate_is_used(connection) -> None:
    """Check: 100.00 NZD at 1.60 NZD and 1.00 USD per euro is 62.50 USD."""
    store_rates(
        connection,
        {
            ("2020-01-02", "NZD"): 2_000_000,
            ("2026-05-01", "NZD"): 1_600_000,
            ("2020-01-02", "USD"): 1_000_000,
        },
    )

    assert fx.convert_at_latest_rate(connection, 10000, "NZD", "USD") == 6250


def test_an_old_rate_still_counts(connection) -> None:
    """Check: no `FX_MAX_RATE_GAP_DAYS` limit applies to an estimate."""
    store_rates(
        connection,
        {("2001-01-02", "NZD"): 2_000_000, ("2001-01-02", "USD"): 1_000_000},
    )

    assert fx.convert_at_latest_rate(connection, 10000, "NZD", "USD") == 5000


def test_the_euro_works_on_either_side(connection) -> None:
    """Check: the euro has no stored rows, because it is the base of every rate."""
    store_rates(connection, {("2026-05-01", "USD"): 1_250_000})

    assert fx.convert_at_latest_rate(connection, 10000, "EUR", "USD") == 12500
    assert fx.convert_at_latest_rate(connection, 10000, "USD", "EUR") == 8000


@pytest.mark.parametrize(
    "rates",
    [
        {},
        {("2026-05-01", "NZD"): 2_000_000},
        {("2026-05-01", "USD"): 1_000_000},
    ],
    ids=["neither", "only from", "only to"],
)
def test_a_missing_rate_on_either_side_gives_none(connection, rates: dict) -> None:
    """Check: no usable rate means no converted amount, never a guess."""
    store_rates(connection, rates)

    assert fx.convert_at_latest_rate(connection, 10000, "NZD", "USD") is None


# ---------- held items ----------


def estimates(connection, person: str = "everyone", currency: str = "USD"):
    """Helper: read the held items as plain row dicts."""
    frame = queries.get_held_item_estimates(connection, person, currency)
    return frame.to_dict("records")


def test_sold_items_are_never_listed(connection) -> None:
    """Check: a sold item's proceeds are already in history."""
    van = items.add_item(
        connection,
        "Van",
        estimated_resale_cents=300000,
        estimated_resale_currency="USD",
    )
    items.set_item_status(connection, van, items.SOLD)
    items.add_item(connection, "Bike")

    assert [row["name"] for row in estimates(connection)] == ["Bike"]


def test_held_items_are_ordered_by_name(connection) -> None:
    """Check: the order doesn't depend on which item was added first."""
    items.add_item(connection, "Van")
    items.add_item(connection, "Bike")
    items.add_item(connection, "couch")

    assert [row["name"] for row in estimates(connection)] == ["Bike", "couch", "Van"]


def test_the_three_notes(connection) -> None:
    """Check: an estimate, no estimate, and an estimate that can't be converted."""
    items.add_item(
        connection,
        "Van",
        estimated_resale_cents=300000,
        estimated_resale_currency="USD",
    )
    items.add_item(connection, "Bike")
    items.add_item(
        connection,
        "Couch",
        estimated_resale_cents=5000,
        estimated_resale_currency="NZD",
    )

    rows = {row["name"]: row for row in estimates(connection)}

    assert rows["Van"]["estimate_note"] == projections.ESTIMATED
    assert rows["Van"]["estimate_cents"] == 300000
    assert rows["Bike"]["estimate_note"] == projections.NO_ESTIMATE
    assert pd.isna(rows["Bike"]["estimate_cents"])
    assert rows["Couch"]["estimate_note"] == projections.NO_RATE
    assert pd.isna(rows["Couch"]["estimate_cents"])


def test_a_foreign_estimate_is_converted(connection) -> None:
    """Check: 100.00 NZD at 2.00 NZD and 1.00 USD per euro is 50.00 USD."""
    store_rates(
        connection,
        {("2026-05-01", "NZD"): 2_000_000, ("2026-05-01", "USD"): 1_000_000},
    )
    items.add_item(
        connection,
        "Couch",
        estimated_resale_cents=10000,
        estimated_resale_currency="NZD",
    )

    row = estimates(connection)[0]

    assert row["estimate_cents"] == 5000
    assert row["estimate_note"] == projections.ESTIMATED
    assert row["currency"] == "USD"


def test_an_item_of_the_other_person_is_hidden(connection, make_typed_account) -> None:
    """Check: the item summary's person rule applies here too."""
    checking = make_typed_account("K checking", "p1", "checking")
    van = items.add_item(connection, "Van")
    purchase = add(connection, checking, JAN, -500000, "vehicles")
    items.link_transaction(connection, purchase, van, items.PURCHASE)

    assert [row["name"] for row in estimates(connection, "p1")] == ["Van"]
    assert [row["name"] for row in estimates(connection)] == ["Van"]
    assert estimates(connection, "p2") == []


def test_an_item_with_no_linked_rows_is_listed_for_everyone(connection) -> None:
    """Check: with no rows it belongs to nobody in particular, so nobody loses it."""
    items.add_item(connection, "Bike")

    for person in ("everyone", "p1", "p2"):
        assert [row["name"] for row in estimates(connection, person)] == ["Bike"]


def test_no_held_items_gives_an_empty_table_with_every_column(connection) -> None:
    """Check: nothing to list, and no error."""
    frame = queries.get_held_item_estimates(connection, "everyone", "USD")

    assert frame.empty
    assert list(frame.columns) == [
        "item_id",
        "name",
        "currency",
        "estimate_cents",
        "estimate_note",
    ]


# ---------- nothing here writes ----------


def test_the_read_functions_change_nothing(connection, make_typed_account) -> None:
    """Check: `total_changes` counts every row any statement has changed."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary")
    store_rates(connection, {("2026-05-01", "NZD"): 2_000_000})
    items.add_item(
        connection, "Van", estimated_resale_cents=5000, estimated_resale_currency="NZD"
    )
    before = connection.total_changes

    queries.get_saving_history(connection, "everyone", "USD", TODAY)
    queries.get_held_item_estimates(connection, "everyone", "USD")
    fx.convert_at_latest_rate(connection, 10000, "NZD", "USD")
    queries.get_accounts_behind(connection, "everyone", "2026-01")

    assert connection.total_changes == before


# ---------- accounts whose data is out of date ----------


def uploaded_account(
    connection: sqlite3.Connection, name: str, owner: str, last_date: str
) -> int:
    """Helper: an invented checking account with one uploaded row on a date.

    Args:
        connection: The test's connection.
        name: The account's name.
        owner: `p1`, `p2`, or `p1+p2`.
        last_date: The row's date, as MM/DD/YYYY.

    Returns:
        The new account's id.
    """
    account = records.add_account(
        connection, name, "Test Bank", owner, "USD", export_format="schwab_checking"
    )
    uploads.load_upload(
        connection,
        account,
        f"{name}.csv",
        schwab_checking_file([(last_date, "Posted", "Test Shop", "$5.00", "")]),
        uploaded_at=FIXED_UPLOAD_TIME,
    )
    return account


def behind(connection, person: str = "everyone", last_month: str | None = "2026-06"):
    """Helper: the out-of-date account names, in the query's order."""
    frame = queries.get_accounts_behind(connection, person, last_month)
    return list(frame["name"])


def test_an_account_stopping_before_the_last_month_is_listed(connection) -> None:
    """Check: its data stops in May, and June is the last month used."""
    uploaded_account(connection, "Late card", "p1", "05/31/2026")

    frame = queries.get_accounts_behind(connection, "everyone", "2026-06")

    assert list(frame.columns) == ["name", "current_through"]
    assert frame.to_dict("records") == [
        {"name": "Late card", "current_through": "2026-05-31"}
    ]


def test_an_account_reaching_the_last_month_is_not_listed(connection) -> None:
    """Check: any date inside the last month, or after it, counts as up to date."""
    uploaded_account(connection, "Partway", "p1", "06/01/2026")
    uploaded_account(connection, "Newer", "p1", "08/15/2026")

    assert behind(connection) == []


def test_a_brokerage_account_is_never_listed(connection) -> None:
    """Check: its rows aren't in the baseline, so being behind can't mislead it."""
    account = records.add_account(
        connection, "Broker", "Schwab", "p1", "USD", export_format="schwab_brokerage"
    )
    file = schwab_brokerage_file(
        [["01/05/2020", "Buy", "TEST", "Invented", "", "", "", "-$5.00"]]
    )
    uploads.load_upload(
        connection, account, "broker.csv", file, uploaded_at=FIXED_UPLOAD_TIME
    )

    assert behind(connection) == []


def test_an_account_with_no_uploaded_rows_is_not_listed(
    connection, make_account
) -> None:
    """Check: no uploads means no date to be behind, including a cash account."""
    make_account("schwab_checking")
    manual = records.add_account(connection, "Cash", "None", "p1", "USD")
    records.add_transaction(connection, manual, JAN, -500, "USD", "TEST ROW")

    assert behind(connection) == []


def test_the_person_filter_picks_whose_accounts_are_checked(connection) -> None:
    """Check: everyone sees all; p1 or p2 sees their own plus the shared ones."""
    uploaded_account(connection, "K card", "p1", "03/15/2026")
    uploaded_account(connection, "L card", "p2", "03/15/2026")
    uploaded_account(connection, "Shared card", "p1+p2", "03/15/2026")

    assert sorted(behind(connection)) == ["K card", "L card", "Shared card"]
    assert sorted(behind(connection, "p1")) == ["K card", "Shared card"]
    assert sorted(behind(connection, "p2")) == ["L card", "Shared card"]


def test_no_last_month_gives_an_empty_table_with_every_column(connection) -> None:
    """Check: with no history there is nothing to be behind."""
    uploaded_account(connection, "Late card", "p1", "03/15/2026")

    frame = queries.get_accounts_behind(connection, "everyone", None)

    assert frame.empty
    assert list(frame.columns) == ["name", "current_through"]


def test_accounts_behind_among_three_people(connection) -> None:
    """Check: a pair's account counts for both of them, and not for the third."""
    start_people(connection, THREE_IDS)
    add_set(connection, "p1", "p2")
    uploaded_account(connection, "Pair card", "p1+p2", "05/31/2026")
    uploaded_account(connection, "Everybody's card", "p1+p2+p3", "05/31/2026")
    for person in ("p1", "p2"):
        assert sorted(behind(connection, person)) == ["Everybody's card", "Pair card"]
    assert behind(connection, "p3") == ["Everybody's card"]
