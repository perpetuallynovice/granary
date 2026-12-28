"""Tests for `Filters` and the row queries (invented data only)."""

import dataclasses
import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import store_rates
from test_map_queries import (
    add_row as add_map_row,
)
from test_map_queries import (
    add_stay,
    build_world,
    day,
    link_to_flight,
    omit_row,
    set_mode,
)

from finance import flights, items, map_corrections, queries, records, splits
from finance.queries import Filters

START = datetime.date(2025, 1, 1)
END = datetime.date(2025, 12, 31)


def test_start_after_end_is_refused() -> None:
    """Check: a start date after the end date raises ValueError."""
    with pytest.raises(ValueError, match="start_date.*end_date"):
        Filters(END, START)


def test_start_equal_to_end_is_accepted() -> None:
    """Check: a one-day range is fine."""
    assert Filters(START, START).start_date == START


@pytest.mark.parametrize("bad_person", ["", None, 7, ["p1"]])
def test_a_person_that_cannot_be_an_id_is_refused(bad_person: object) -> None:
    """Check: a person filter is text with something in it.

    Whether that person exists is checked where the id comes in from outside.
    """
    with pytest.raises(ValueError, match="person"):
        Filters(START, END, person=bad_person)


@pytest.mark.parametrize(
    "bad_start", [datetime.datetime(2025, 1, 1, 9, 0), "2025-01-01"]
)
def test_dates_must_be_plain_dates(bad_start: object) -> None:
    """Check: a datetime or text start raises TypeError."""
    with pytest.raises(TypeError):
        Filters(bad_start, END)  # type: ignore[arg-type]


def test_for_year() -> None:
    """Check: for_year covers January 1 to December 31 and keeps the person."""
    whole_year = Filters.for_year(2025)
    assert whole_year.start_date == START
    assert whole_year.end_date == END
    assert whole_year.person == "everyone"
    assert Filters.for_year(2025, person="p2").person == "p2"


def test_filters_are_frozen() -> None:
    """Check: a Filters cannot be changed after it is made."""
    filters = Filters.for_year(2025)
    with pytest.raises(dataclasses.FrozenInstanceError):
        filters.person = "p1"  # type: ignore[misc]


# --- Row queries ------------------------------------------------------------

DAY_BEFORE = datetime.date(2024, 12, 31)
FIRST_DAY = datetime.date(2025, 1, 1)
LAST_DAY = datetime.date(2025, 12, 31)
MID_YEAR = datetime.date(2025, 6, 15)


@pytest.fixture
def p1_account(connection: sqlite3.Connection) -> int:
    """An invented USD account owned by p1."""
    return records.add_account(connection, "K Test", "Test Bank", "p1", "USD")


@pytest.fixture
def p2_account(connection: sqlite3.Connection) -> int:
    """An invented USD account owned by p2."""
    return records.add_account(connection, "L Test", "Test Bank", "p2", "USD")


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    description: str = "TEST SHOP",
) -> int:
    """Helper: add one manual USD transaction and return its id."""
    return records.add_transaction(
        connection, account_id, when, cents, "USD", description
    )


def test_both_ends_of_the_range_are_included(connection, p1_account) -> None:
    """Check: rows on the first and last day count; outside rows do not."""
    add_row(connection, p1_account, DAY_BEFORE, -100)
    first = add_row(connection, p1_account, FIRST_DAY, -200)
    last = add_row(connection, p1_account, LAST_DAY, -300)
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    assert list(frame["transaction_id"]) == [first, last]


def test_person_filter(connection, p1_account, p2_account) -> None:
    """Check: p1 sees p1's rows, everyone sees both."""
    p1_row = add_row(connection, p1_account, MID_YEAR, -100)
    p2_row = add_row(connection, p2_account, MID_YEAR, -200)
    only_p1 = queries.get_transactions(connection, Filters.for_year(2025, "p1"))
    everyone = queries.get_transactions(connection, Filters.for_year(2025))
    assert list(only_p1["transaction_id"]) == [p1_row]
    assert list(everyone["transaction_id"]) == [p1_row, p2_row]


def test_paid_by_override_moves_the_row(connection, p1_account, p2_account) -> None:
    """Check: an override paid_by of p2 moves a p1 row to p2's results."""
    row = add_row(connection, p1_account, MID_YEAR, -100)
    records.set_override(connection, row, paid_by="p2")
    assert queries.get_transactions(connection, Filters.for_year(2025, "p1")).empty
    moved = queries.get_transactions(connection, Filters.for_year(2025, "p2"))
    assert list(moved["transaction_id"]) == [row]


def split_receipt(connection, account_id: int) -> int:
    """Helper: add a -120.00 receipt on the first day and split it in three."""
    receipt = add_row(connection, account_id, FIRST_DAY, -12000, "SPLIT SHOP")
    pieces = [
        splits.SplitPiece(-5000, "groceries"),
        splits.SplitPiece(-4000, "household"),
        splits.SplitPiece(-3000, "gifts"),
    ]
    splits.split_transaction(connection, receipt, pieces)
    return receipt


def test_split_pieces_replace_the_parent(connection, p1_account) -> None:
    """Check: three pieces are listed, never the whole parent."""
    receipt = split_receipt(connection, p1_account)
    # The range starts exactly on the receipt's date: all pieces still count.
    frame = queries.get_transactions(connection, Filters(FIRST_DAY, MID_YEAR))
    assert list(frame["transaction_id"]) == [receipt] * 3
    assert list(frame["piece_number"]) == [1, 2, 3]
    assert frame["split_id"].notna().all()
    assert list(frame["original_amount_cents"]) == [-12000] * 3
    assert list(frame["piece_count"]) == [3] * 3
    assert frame["amount_cents"].sum() == -12000


def test_unsplit_row_marks(connection, p1_account) -> None:
    """Check: an unsplit row shows its own amount and no piece count."""
    add_row(connection, p1_account, MID_YEAR, -777)
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    assert frame["original_amount_cents"][0] == frame["amount_cents"][0] == -777
    assert frame["piece_count"].isna().all()
    assert pd.isna(frame["split_id"][0])


def test_rows_carry_source_item_name_and_split_history(connection, p1_account) -> None:
    """Check: the grid columns for manual edits, the link cell, and split marks."""
    linked = add_row(connection, p1_account, MID_YEAR, -500, "TEST VAN SHOP")
    item_id = items.add_item(connection, "Van")
    items.link_transaction(connection, linked, item_id, "purchase")
    receipt = split_receipt(connection, p1_account)
    frame = queries.get_transactions(connection, Filters.for_year(2025))

    whole = frame[frame["transaction_id"] == linked].iloc[0]
    assert (whole["source"], whole["item_name"]) == ("manual", "Van")
    assert whole["has_split_history"] == 0
    pieces = frame[frame["transaction_id"] == receipt]
    assert len(pieces) == 3
    assert set(pieces["has_split_history"]) == {1}
    assert pieces["item_name"].isna().all()


def test_get_split_original(connection, p1_account) -> None:
    """Check: the whole receipt is shown whatever the filters; unsplit is empty."""
    receipt = split_receipt(connection, p1_account)
    unsplit = add_row(connection, p1_account, MID_YEAR, -50)
    original = queries.get_split_original(connection, receipt)
    assert len(original) == 3
    assert set(original["txn_date"]) == {FIRST_DAY.isoformat()}
    assert set(original["description"]) == {"SPLIT SHOP"}
    assert set(original["original_amount_cents"]) == {-12000}
    empty = queries.get_split_original(connection, unsplit)
    assert empty.empty
    assert list(empty.columns) == queries.TRANSACTION_COLUMNS


def test_undo_split_restores_the_original_row(connection, p1_account) -> None:
    """Check: after undo the bank row is listed again, as the bank gave it."""
    receipt = split_receipt(connection, p1_account)
    splits.undo_split(connection, receipt)
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    assert len(frame) == 1
    assert frame["amount_cents"][0] == -12000
    assert pd.isna(frame["split_id"][0])


def test_empty_range_has_every_column(connection, p1_account) -> None:
    """Check: no rows still gives exactly the documented columns."""
    frame = queries.get_transactions(connection, Filters.for_year(2030))
    assert frame.empty
    assert list(frame.columns) == queries.TRANSACTION_COLUMNS


def test_search(connection, p1_account) -> None:
    """Check: search ignores capitals and covers description, category, notes."""
    by_description = add_row(connection, p1_account, MID_YEAR, -1, "WOOLWORTHS 1234")
    by_category = add_row(connection, p1_account, MID_YEAR, -2, "SHOP TWO")
    records.set_override(connection, by_category, category="groceries")
    by_notes = add_row(connection, p1_account, MID_YEAR, -3, "SHOP THREE")
    records.set_override(connection, by_notes, notes="birthday present")
    year = Filters.for_year(2025)

    def found(text: str) -> list[int]:
        filters = dataclasses.replace(year, search=text)
        return list(queries.get_transactions(connection, filters)["transaction_id"])

    assert found("woolworths") == [by_description]
    assert found("GROCER") == [by_category]
    assert found("birth") == [by_notes]


def test_percent_in_search_is_plain_text(connection, p1_account) -> None:
    """Check: a search for % matches only rows that really contain %."""
    add_row(connection, p1_account, MID_YEAR, -1, "PLAIN SHOP")
    sale = add_row(connection, p1_account, MID_YEAR, -2, "SAVE 50% TODAY")
    filters = dataclasses.replace(Filters.for_year(2025), search="%")
    frame = queries.get_transactions(connection, filters)
    assert list(frame["transaction_id"]) == [sale]


def test_account_and_category_filters(connection, p1_account, p2_account) -> None:
    """Check: account_id and category narrow the rows."""
    p1_row = add_row(connection, p1_account, MID_YEAR, -1)
    p2_row = add_row(connection, p2_account, MID_YEAR, -2)
    records.set_override(connection, p2_row, category="fun")
    year = Filters.for_year(2025)
    by_account = dataclasses.replace(year, account_id=p1_account)
    by_category = dataclasses.replace(year, category="fun")
    assert list(queries.get_transactions(connection, by_account)["transaction_id"]) == [
        p1_row
    ]
    assert list(
        queries.get_transactions(connection, by_category)["transaction_id"]
    ) == [p2_row]


def test_rows_are_ordered_and_typed(connection, p1_account) -> None:
    """Check: ordered by date, transaction, piece; money int64, gaps Int64."""
    late = add_row(connection, p1_account, LAST_DAY, -1)
    early = add_row(connection, p1_account, FIRST_DAY, -2)
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    assert list(frame["transaction_id"]) == [early, late]
    assert str(frame["amount_cents"].dtype) == "int64"
    for column in ("split_id", "piece_number", "item_id", "piece_count"):
        assert str(frame[column].dtype) == "Int64"


def test_list_years(connection, p1_account) -> None:
    """Check: years with data, newest first; empty database gives []."""
    assert queries.list_years(connection) == []
    add_row(connection, p1_account, DAY_BEFORE, -1)
    add_row(connection, p1_account, FIRST_DAY, -1)
    assert queries.list_years(connection) == [2025, 2024]


def test_old_effective_transactions_still_works(connection, p1_account) -> None:
    """Check: the oldest function keeps returning its list of dicts."""
    add_row(connection, p1_account, MID_YEAR, -1)
    rows = queries.get_effective_transactions(connection)
    assert rows[0]["amount_cents"] == -1


# --- Where a category came from ---------------------------------------------

STEP_5_COLUMNS = [
    "category_source",
    "rule_id",
    "rule_pattern",
    "transfer_pair_id",
    "transfer_made_by",
    "transfer_partner_id",
    "partner_txn_date",
    "partner_account_name",
]


def test_frames_have_the_source_columns(connection, p1_account) -> None:
    """Check: every row frame carries the newer columns, in order."""
    row = add_row(connection, p1_account, MID_YEAR, -100)
    receipt = split_receipt(connection, p1_account)
    frames = [
        queries.get_transactions(connection, Filters.for_year(2025)),
        queries.get_effective_row(connection, row, None),
        queries.get_split_original(connection, receipt),
        queries.get_transactions(connection, Filters.for_year(2030)),
    ]
    for frame in frames:
        assert list(frame.columns) == queries.TRANSACTION_COLUMNS
        for column in STEP_5_COLUMNS:
            assert column in frame.columns
        for column in ("rule_id", "transfer_pair_id", "transfer_partner_id"):
            assert str(frame[column].dtype) == "Int64"


def test_plain_and_hand_rows_say_where_the_category_came_from(
    connection, p1_account
) -> None:
    """Check: an uncategorized row is 'none'; an override category is 'hand'."""
    plain = add_row(connection, p1_account, MID_YEAR, -100)
    by_hand = add_row(connection, p1_account, MID_YEAR, -200)
    records.set_override(connection, by_hand, category="fun")
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    rows = frame.set_index("transaction_id")
    assert rows.loc[plain, "category_source"] == "none"
    assert pd.isna(rows.loc[plain, "rule_id"])
    assert pd.isna(rows.loc[plain, "transfer_pair_id"])
    assert rows.loc[by_hand, "category_source"] == "hand"


# --- Reporting currency -------------------------------------------------------


@pytest.mark.parametrize("bad_currency", ["usd", "US", "USDX", ""])
def test_currency_must_be_three_capitals(bad_currency: str) -> None:
    """Check: only three capital letters are a currency."""
    with pytest.raises(ValueError, match="currency"):
        Filters(START, END, currency=bad_currency)


def test_currency_defaults_to_usd() -> None:
    """Check: the default reporting currency is USD."""
    assert Filters(START, END).currency == "USD"
    assert Filters.for_year(2025).currency == "USD"


def test_transactions_carry_the_converted_amount(connection) -> None:
    """Check: rows in other currencies get a converted amount, or none."""
    nzd = records.add_account(connection, "NZ", "Test Bank", "p2", "NZD")
    when = datetime.date(2025, 6, 10)
    converted = records.add_transaction(connection, nzd, when, -10000, "NZD", "SHOP")
    lonely = records.add_transaction(
        connection, nzd, datetime.date(2025, 9, 1), -500, "NZD", "SHOP 2"
    )
    store_rates(
        connection, {("2025-06-10", "USD"): 1_080_000, ("2025-06-10", "NZD"): 1_800_000}
    )

    frame = queries.get_transactions(connection, Filters.for_year(2025))
    rows = frame.set_index("transaction_id")
    assert rows.loc[converted, "reporting_amount_cents"] == -6000
    assert rows.loc[converted, "reporting_currency"] == "USD"
    assert pd.isna(rows.loc[lonely, "reporting_amount_cents"])
    assert str(frame["reporting_amount_cents"].dtype) == "Int64"

    in_nzd = queries.get_effective_row(connection, converted, None, "NZD")
    assert in_nzd["reporting_amount_cents"].iloc[0] == -10000
    assert in_nzd["reporting_currency"].iloc[0] == "NZD"


def test_list_reporting_currencies(connection) -> None:
    """Check: account currencies plus USD, sorted, no duplicates."""
    assert queries.list_reporting_currencies(connection) == ["USD"]
    records.add_account(connection, "NZ", "Test Bank", "p2", "NZD")
    records.add_account(connection, "NZ 2", "Test Bank", "p2", "NZD")
    records.add_account(connection, "AU", "Test Bank", "p2", "AUD")
    assert queries.list_reporting_currencies(connection) == ["AUD", "NZD", "USD"]


# --- Who funded a row, and the other side of a transfer -----------------------


def pair_rows(connection, out_row: int, in_row: int) -> None:
    """Helper: confirm a transfer pair by raw SQL."""
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_row, in_row),
    )


def test_new_columns_are_in_the_view_but_partner_owner_is_not_listed(
    connection, p1_account
) -> None:
    """Check: funded_by is a row column; partner_owner stays out of the list."""
    assert "funded_by" in queries.TRANSACTION_COLUMNS
    assert "partner_owner" not in queries.TRANSACTION_COLUMNS
    row = add_row(connection, p1_account, MID_YEAR, -100)
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    assert list(frame.columns) == queries.TRANSACTION_COLUMNS
    assert pd.isna(frame.set_index("transaction_id").loc[row, "funded_by"])


def view_row(connection, transaction_id: int, split_id: int | None = None):
    """Helper: read one row of the view, every column."""
    return connection.execute(
        "SELECT * FROM v_effective_transactions"
        " WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    ).fetchone()


def test_partner_owner_is_the_paired_accounts_owner(
    connection, p1_account, p2_account
) -> None:
    """Check: partner_owner is set on a whole paired row, NULL when unpaired."""
    out_row = add_row(connection, p1_account, MID_YEAR, -5000, "SEND")
    in_row = add_row(connection, p2_account, MID_YEAR, 5000, "RECEIVE")
    unpaired = add_row(connection, p1_account, MID_YEAR, -700, "LONE")
    pair_rows(connection, out_row, in_row)

    assert view_row(connection, out_row)["partner_owner"] == "p2"
    assert view_row(connection, in_row)["partner_owner"] == "p1"
    assert view_row(connection, unpaired)["partner_owner"] is None


def test_partner_owner_is_null_on_a_piece(connection, p1_account) -> None:
    """Check: a piece of a split receipt has no partner_owner."""
    receipt = split_receipt(connection, p1_account)
    piece_rows = connection.execute(
        "SELECT * FROM v_effective_transactions WHERE transaction_id = ?", (receipt,)
    ).fetchall()
    assert len(piece_rows) == 3
    assert all(row["partner_owner"] is None for row in piece_rows)


def test_funded_by_on_a_piece_comes_from_its_parent(connection, p1_account) -> None:
    """Check: funded_by is read from the receipt's override for every piece."""
    receipt = split_receipt(connection, p1_account)
    connection.execute(
        "INSERT INTO overrides (transaction_id, funded_by) VALUES (?, 'p2')",
        (receipt,),
    )
    whole = add_row(connection, p1_account, MID_YEAR, -300, "WHOLE")
    connection.execute(
        "INSERT INTO overrides (transaction_id, funded_by) VALUES (?, 'p2')", (whole,)
    )

    piece_rows = connection.execute(
        "SELECT funded_by FROM v_effective_transactions WHERE transaction_id = ?",
        (receipt,),
    ).fetchall()
    assert [row["funded_by"] for row in piece_rows] == ["p2", "p2", "p2"]
    assert view_row(connection, whole)["funded_by"] == "p2"


# --- The Show choice (All, Money out, Money in) ------------------------------


def test_show_defaults_to_all() -> None:
    """Check: a Filters made without `show` lists everything."""
    assert Filters(START, END).show == queries.SHOW_ALL


def test_show_values_and_order() -> None:
    """Check: the three Show values are the address words, in menu order."""
    assert queries.SHOW_ALL == "all"
    assert queries.SHOW_MONEY_OUT == "money-out"
    assert queries.SHOW_MONEY_IN == "money-in"
    assert queries.SHOW_CHOICES == ("all", "money-out", "money-in")
    for choice in queries.SHOW_CHOICES:
        assert Filters(START, END, show=choice).show == choice


@pytest.mark.parametrize("bad_show", ["income", "MONEY-IN", ""])
def test_unknown_show_names_the_allowed_values(bad_show: str) -> None:
    """Check: anything but the three Show values is refused, naming them."""
    with pytest.raises(ValueError, match="all, money-out, money-in"):
        Filters(START, END, show=bad_show)


def _add_show_rows(connection: sqlite3.Connection, make_typed_account) -> dict:
    """Helper: add invented rows covering every kind of Show case.

    Returns:
        A dict from a short name to the new transaction id.
    """
    when = datetime.date(2025, 6, 10)
    checking = make_typed_account("Checking", "p1", "checking")
    card = make_typed_account("Card", "p1", "credit_card")
    made = {
        "salary": records.add_transaction(
            connection, checking, when, 500000, "USD", "SALARY"
        ),
        "refund": records.add_transaction(
            connection, card, when, 4000, "USD", "SHOE REFUND"
        ),
        "plain_deposit": records.add_transaction(
            connection, checking, when, 1500, "USD", "MYSTERY DEPOSIT"
        ),
        "transfer_in": records.add_transaction(
            connection, checking, when, 20000, "USD", "FROM SAVINGS"
        ),
        "transfer_out": records.add_transaction(
            connection, checking, when, -20000, "USD", "TO SAVINGS"
        ),
        "grocery": records.add_transaction(
            connection, card, when, -7000, "USD", "GROCERY"
        ),
        "zero": records.add_transaction(connection, card, when, 0, "USD", "ZERO ROW"),
    }
    records.set_override(connection, made["salary"], category="salary")
    records.set_override(connection, made["transfer_in"], category="transfer")
    records.set_override(connection, made["transfer_out"], category="transfer")
    records.set_override(connection, made["grocery"], category="groceries")
    return made


def _listed_ids(connection: sqlite3.Connection, filters: Filters) -> set[int]:
    """Helper: the transaction ids that `get_transactions` lists."""
    frame = queries.get_transactions(connection, filters)
    return set(int(value) for value in frame["transaction_id"])


def test_show_all_changes_nothing(connection, make_typed_account) -> None:
    """Check: Show = All returns exactly the same frame as no Show at all."""
    _add_show_rows(connection, make_typed_account)
    default_frame = queries.get_transactions(connection, Filters.for_year(2025))
    all_frame = queries.get_transactions(
        connection, dataclasses.replace(Filters.for_year(2025), show=queries.SHOW_ALL)
    )
    pd.testing.assert_frame_equal(default_frame, all_frame)
    assert len(default_frame) == 7


def test_show_money_in_lists_deposits_and_refunds_only(
    connection, make_typed_account
) -> None:
    """Check: Money in keeps salary, refund, and uncategorized deposit only."""
    made = _add_show_rows(connection, make_typed_account)
    filters = dataclasses.replace(Filters.for_year(2025), show=queries.SHOW_MONEY_IN)
    assert _listed_ids(connection, filters) == {
        made["salary"],
        made["refund"],
        made["plain_deposit"],
    }


def test_show_money_out_lists_purchases_only(connection, make_typed_account) -> None:
    """Check: Money out keeps the purchase, not transfers or money in."""
    made = _add_show_rows(connection, make_typed_account)
    filters = dataclasses.replace(Filters.for_year(2025), show=queries.SHOW_MONEY_OUT)
    assert _listed_ids(connection, filters) == {made["grocery"]}


def test_show_combines_with_person_and_search(connection, make_typed_account) -> None:
    """Check: Money in plus a person and search text match all of them."""
    made = _add_show_rows(connection, make_typed_account)
    lennox = make_typed_account("L Checking", "p2", "checking")
    her_deposit = records.add_transaction(
        connection, lennox, datetime.date(2025, 6, 11), 9900, "USD", "SAMPLE PAYCHECK"
    )
    base = Filters.for_year(2025, "p2")
    money_in = dataclasses.replace(base, show=queries.SHOW_MONEY_IN)
    assert _listed_ids(connection, money_in) == {her_deposit}

    searched = dataclasses.replace(
        Filters.for_year(2025), show=queries.SHOW_MONEY_IN, search="refund"
    )
    assert _listed_ids(connection, searched) == {made["refund"]}


def test_show_money_out_on_the_sample_loses_nothing(sample_connection) -> None:
    """Check: Money out, Money in, transfers and 0.00 rows add up to All (2026)."""
    year = Filters.for_year(2026)
    everything = queries.get_transactions(sample_connection, year)
    money_out = queries.get_transactions(
        sample_connection, dataclasses.replace(year, show=queries.SHOW_MONEY_OUT)
    )
    money_in = queries.get_transactions(
        sample_connection, dataclasses.replace(year, show=queries.SHOW_MONEY_IN)
    )
    assert (money_out["amount_cents"] < 0).all()
    assert (money_out["category"] != "transfer").all()
    assert not money_out.empty

    # The rows in neither list must be exactly the transfers and 0.00 rows.
    # (Counts are compared because each frame numbers its own rows.)
    left_over = len(everything) - len(money_out) - len(money_in)
    transfers_and_zeros = everything[
        (everything["category"] == "transfer") | (everything["amount_cents"] == 0)
    ]
    assert left_over == len(transfers_and_zeros)


# --- Chart targets ----------------------------------------------------------

VALID_TARGETS = [
    queries.ChartTarget(queries.TARGET_SPENDING),
    queries.ChartTarget(queries.TARGET_SPENDING, category="rent"),
    queries.ChartTarget(queries.TARGET_SPENDING, month="2026-03"),
    queries.ChartTarget(queries.TARGET_SPENDING, category="rent", month="2026-03"),
    queries.ChartTarget(queries.TARGET_SPENDING, person="p2"),
    queries.ChartTarget(queries.TARGET_INCOME),
    queries.ChartTarget(queries.TARGET_INCOME, month="2026-04"),
    queries.ChartTarget(
        queries.TARGET_INCOME, month="2026-04", person="p1+p2", source="Resale proceeds"
    ),
    # The People chart's points.
    queries.ChartTarget(queries.TARGET_SPENDING, month="2026-03", counted_person="p1"),
    queries.ChartTarget(queries.TARGET_SPENDING, counted_person="p2"),
]

# The Map's bubbles (a place and a level, in either view).
PLACE_TARGETS = [
    queries.ChartTarget(queries.TARGET_SPENDING, place_id=2, level="city"),
    queries.ChartTarget(queries.TARGET_NET, place_id=4, level="country"),
]


def test_target_constants() -> None:
    """Check: the target words and persons are the plain text the address uses."""
    assert queries.TARGET_SPENDING == "spending"
    assert queries.TARGET_INCOME == "income"
    assert queries.TARGET_NET == "net"
    assert queries.TARGET_KINDS == ("spending", "income", "net")
    assert queries.TARGET_LEVELS == ("city", "country")


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        ({"kind": "savings"}, "kind"),
        ({"kind": "spending", "month": "2026-4"}, "month"),
        ({"kind": "spending", "month": "2026-13"}, "month"),
        ({"kind": "spending", "month": "2026-00"}, "month"),
        ({"kind": "income", "person": ""}, "person"),
        ({"kind": "income", "person": 7}, "person"),
        ({"kind": "spending", "source": "salary"}, "source"),
        ({"kind": "income", "category": "salary"}, "category"),
        # People points (counted_person) and Map bubbles (place_id and level).
        ({"kind": "net"}, "place"),
        ({"kind": "net", "category": "rent"}, "category"),
        ({"kind": "income", "counted_person": "p1"}, "counted_person"),
        ({"kind": "spending", "counted_person": ""}, "counted_person"),
        ({"kind": "spending", "counted_person": ["p1"]}, "counted_person"),
        (
            {"kind": "spending", "counted_person": "p1", "person": "p1"},
            "counted_person",
        ),
        ({"kind": "spending", "place_id": 2}, "place_id"),
        ({"kind": "spending", "level": "city"}, "level"),
        ({"kind": "spending", "place_id": 2, "level": "region"}, "level"),
        ({"kind": "spending", "place_id": 0, "level": "city"}, "place_id"),
        ({"kind": "spending", "place_id": True, "level": "city"}, "place_id"),
        ({"kind": "spending", "place_id": "2", "level": "city"}, "place_id"),
        (
            {"kind": "spending", "place_id": 2, "level": "city", "month": "2025-01"},
            "place",
        ),
        ({"kind": "income", "place_id": 2, "level": "city"}, "place"),
    ],
)
def test_bad_target_names_the_field(arguments: dict, field: str) -> None:
    """Check: each nonsense target raises ValueError that names the field."""
    with pytest.raises(ValueError, match=field):
        queries.ChartTarget(**arguments)


def test_as_point_holds_only_the_set_fields() -> None:
    """Check: unset fields are absent from the dict a chart stores."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="rent")
    assert target.as_point() == {"kind": "spending", "category": "rent"}


def test_place_target_point_keeps_the_place_id_as_a_number() -> None:
    """Check: a bubble's point holds `place_id` as an int, in the written order."""
    target = queries.ChartTarget(queries.TARGET_NET, place_id=2, level="city")
    point = target.as_point()
    assert point == {"kind": "net", "place_id": 2, "level": "city"}
    assert type(point["place_id"]) is int
    person_point = queries.ChartTarget(
        queries.TARGET_SPENDING, month="2026-03", counted_person="p1"
    ).as_point()
    assert list(person_point) == ["kind", "month", "counted_person"]


@pytest.mark.parametrize("target", VALID_TARGETS + PLACE_TARGETS)
def test_point_round_trip(target: queries.ChartTarget) -> None:
    """Check: reading back what `as_point` wrote gives the same target."""
    assert queries.ChartTarget.from_point(target.as_point()) == target


@pytest.mark.parametrize(
    "junk",
    [None, 3, "spending", {"kind": "x"}, {"kind": "spending", "colour": "red"}]
    + [{"kind": "spending", "category": 5}, {"kind": "income", "month": "2026-13"}]
    # A place id must be a number; a person must be text.
    + [{"kind": "net", "place_id": "2", "level": "city"}]
    + [{"kind": "spending", "counted_person": 1}],
)
def test_from_point_refuses_junk(junk: object) -> None:
    """Check: anything that is not a valid target gives None, never an error."""
    assert queries.ChartTarget.from_point(junk) is None


def test_target_defaults_to_none() -> None:
    """Check: a Filters without a target behaves as before."""
    assert Filters(START, END).target is None


@pytest.mark.parametrize(
    ("kind", "good_show", "bad_shows"),
    [
        (
            queries.TARGET_SPENDING,
            queries.SHOW_ALL,
            [queries.SHOW_MONEY_OUT, queries.SHOW_MONEY_IN],
        ),
        (
            queries.TARGET_INCOME,
            queries.SHOW_MONEY_IN,
            [queries.SHOW_ALL, queries.SHOW_MONEY_OUT],
        ),
    ],
)
def test_target_needs_its_own_show(
    kind: str, good_show: str, bad_shows: list[str]
) -> None:
    """Check: a spending target needs Show All; an income target, Money in."""
    target = queries.ChartTarget(kind)
    assert Filters(START, END, show=good_show, target=target).target == target
    for bad_show in bad_shows:
        with pytest.raises(ValueError, match="target needs show"):
            Filters(START, END, show=bad_show, target=target)


def test_net_target_needs_show_all() -> None:
    """Check: a net-view bubble lists spending and income, so only Show All fits."""
    target = queries.ChartTarget(queries.TARGET_NET, place_id=2, level="city")
    assert Filters(START, END, show=queries.SHOW_ALL, target=target).target == target
    for bad_show in (queries.SHOW_MONEY_IN, queries.SHOW_MONEY_OUT):
        with pytest.raises(ValueError, match="target needs show"):
            Filters(START, END, show=bad_show, target=target)


def _add_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    category: str | None,
    currency: str = "USD",
) -> int:
    """Helper: add one invented manual row with a category."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "TARGET ROW"
    )
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    return transaction_id


@pytest.fixture
def target_rows(connection, make_typed_account) -> dict[str, int]:
    """Build invented rows that exercise every narrowing rule; return their ids."""
    checking = make_typed_account("Checking", "p1", "checking")
    lennox = make_typed_account("L checking", "p2", "checking")
    joint = make_typed_account("Joint", "p1+p2", "checking")
    card = make_typed_account("Card", "p1", "credit_card")
    store_rates(connection, {("2025-01-20", "USD"): 1_100_000})

    jan, feb = datetime.date(2025, 1, 10), datetime.date(2025, 2, 10)
    ids: dict[str, int] = {}
    ids["rent_jan"] = _add_row(connection, checking, jan, -100000, "rent")
    ids["rent_feb"] = _add_row(connection, checking, feb, -100000, "rent")
    ids["l_rent"] = _add_row(connection, lennox, jan, -30000, "rent")
    ids["groceries"] = _add_row(connection, card, jan, -5000, "groceries")
    ids["refund"] = _add_row(connection, card, jan, 1000, "groceries")
    ids["salary_jan"] = _add_row(connection, checking, jan, 300000, "salary")
    ids["salary_feb"] = _add_row(connection, checking, feb, 300000, "salary")
    ids["l_salary"] = _add_row(connection, lennox, jan, 200000, "salary")
    ids["joint_salary"] = _add_row(connection, joint, jan, 50000, "salary")
    ids["transfer_out"] = _add_row(connection, checking, jan, -50000, "transfer")
    ids["transfer_in"] = _add_row(connection, card, jan, 50000, "transfer")
    ids["sale"] = _add_row(connection, checking, jan, 70000, "salary")
    bike = items.add_item(connection, "Bike")
    items.link_transaction(connection, ids["sale"], bike, items.SALE)
    receipt = _add_row(connection, card, feb, -12000, None)
    splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-10000, "groceries"), splits.SplitPiece(-2000, "household")],
    )
    ids["receipt"] = receipt
    ids["euro"] = _add_row(
        connection, card, datetime.date(2025, 1, 20), -20000, "groceries", "EUR"
    )
    return ids


def _listed(
    connection: sqlite3.Connection, target: queries.ChartTarget, **settings: object
) -> pd.DataFrame:
    """Helper: list the rows a target narrows to (Show is set to fit the kind)."""
    show = (
        queries.SHOW_MONEY_IN
        if target.kind == queries.TARGET_INCOME
        else queries.SHOW_ALL
    )
    filters = Filters(START, END, show=show, target=target, **settings)
    return queries.get_transactions(connection, filters)


def test_category_target_lists_only_that_categorys_spending(
    connection, target_rows
) -> None:
    """Check: rent rows only (money out and refunds); no income, no transfers."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="groceries")
    frame = _listed(connection, target)
    assert set(frame["category"]) == {"groceries"}
    # Purchase, refund, the receipt's groceries piece and the euro purchase.
    assert len(frame) == 4
    assert (frame["category"] != "transfer").all()


def test_month_target_lists_only_that_months_spending(connection, target_rows) -> None:
    """Check: February spending is the second rent and the receipt's pieces."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, month="2025-02")
    frame = _listed(connection, target)
    assert set(frame["txn_date"].astype(str).str[:7]) == {"2025-02"}
    assert sorted(frame["amount_cents"]) == [-100000, -10000, -2000]


def test_income_month_target_lists_money_in_without_transfers(
    connection, target_rows
) -> None:
    """Check: January money in has salaries and the sale, never the transfer."""
    target = queries.ChartTarget(queries.TARGET_INCOME, month="2025-01")
    frame = _listed(connection, target)
    assert (frame["amount_cents"] > 0).all()
    assert "transfer" not in set(frame["category"])
    assert sorted(frame["amount_cents"]) == sorted([300000, 200000, 50000, 70000, 1000])


def test_month_at_the_edge_of_a_custom_range(connection, target_rows) -> None:
    """Check: only rows inside both the month and the dates are listed."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, month="2025-01")
    filters = Filters(
        datetime.date(2025, 1, 15),
        END,
        target=target,
    )
    frame = queries.get_transactions(connection, filters)
    # Only the euro purchase (20 Jan) is in January on or after the 15th.
    assert list(frame["amount_cents"]) == [-20000]


def test_joint_person_target_lists_only_joint_rows(connection, target_rows) -> None:
    """Check: p1+p2 narrows to p1+p2 rows although the filter bar says everyone."""
    target = queries.ChartTarget(queries.TARGET_INCOME, person="p1+p2")
    frame = _listed(connection, target)
    assert list(frame["amount_cents"]) == [50000]


def test_person_filter_and_category_target_both_apply(connection, target_rows) -> None:
    """Check: person p2 plus a rent target keeps only p2's rent."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="rent")
    frame = _listed(connection, target, person="p2")
    assert list(frame["amount_cents"]) == [-30000]


def test_resale_source_target_lists_only_the_item_sale(connection, target_rows) -> None:
    """Check: Resale proceeds is the sale whatever its category (here salary)."""
    target = queries.ChartTarget(
        queries.TARGET_INCOME, source=queries.RESALE_PROCEEDS_SOURCE
    )
    frame = _listed(connection, target)
    assert list(frame["amount_cents"]) == [70000]


def test_salary_source_target_leaves_out_the_item_sale(connection, target_rows) -> None:
    """Check: the sale row carries category salary but is not a salary piece."""
    target = queries.ChartTarget(queries.TARGET_INCOME, source="salary")
    frame = _listed(connection, target)
    assert 70000 not in set(frame["amount_cents"])
    assert 300000 in set(frame["amount_cents"])


def test_split_piece_target_lists_the_piece_with_the_charts_amount(
    connection, target_rows
) -> None:
    """Check: the household piece alone, converted like the category chart."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="household")
    frame = _listed(connection, target)
    assert list(frame["amount_cents"]) == [-2000]
    chart = queries.get_spending_by_category(connection, Filters(START, END))
    household = chart[chart["category"] == "household"]["spent_cents"].iloc[0]
    assert -int(frame["reporting_amount_cents"].iloc[0]) == int(household)


def test_foreign_row_keeps_its_own_amount_and_chart_conversion(
    connection, target_rows
) -> None:
    """Check: a EUR row lists in EUR with the converted amount the chart uses."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, month="2025-01")
    frame = _listed(connection, target)
    euro = frame[frame["currency"] == "EUR"].iloc[0]
    assert euro["amount_cents"] == -20000
    assert euro["reporting_amount_cents"] == -22000


def test_search_narrows_a_target_further(connection, target_rows) -> None:
    """Check: the search text and the target both apply."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="rent")
    nothing = _listed(connection, target, search="no such words")
    assert nothing.empty
    everything = _listed(connection, target, search="target row")
    assert len(everything) == 3


@pytest.mark.parametrize("target", VALID_TARGETS + PLACE_TARGETS)
def test_no_target_ever_lists_a_transfer(
    connection, target_rows, target: queries.ChartTarget
) -> None:
    """Check: a transfer is never listed under any target."""
    frame = _listed(connection, target)
    assert "transfer" not in set(frame["category"])


# --- A clicked Map bubble: the rows the bubble counts (drill-down) -------------
#
# A place target lists exactly the rows one bubble adds up, in one view and at
# one level. It uses the Map's own rule (`_place_treatment`, `_counts_in_bubble`,
# `_map_group_id`), so these tests build a small invented world with one row for
# each way the Map can treat a row, and check which of them are listed.

MARCH_RANGE = (day(3, 1), day(3, 31))
SPEND_VIEW = queries.TARGET_SPENDING
NET_VIEW = queries.TARGET_NET


def place_target(
    kind: str, place_id: int, level: str = queries.LEVEL_CITY
) -> queries.ChartTarget:
    """Helper: the target a click on a bubble makes."""
    return queries.ChartTarget(kind, place_id=place_id, level=level)


def place_rows(
    connection: sqlite3.Connection,
    kind: str,
    place_id: int,
    level: str = queries.LEVEL_CITY,
    **settings: object,
) -> pd.DataFrame:
    """Helper: the rows a bubble's click lists, for March (Show All)."""
    filters = Filters(
        *MARCH_RANGE, target=place_target(kind, place_id, level), **settings
    )
    return queries.get_transactions(connection, filters)


def row_keys(frame: pd.DataFrame) -> set[tuple[int, int | None]]:
    """Helper: each listed row as (transaction id, piece id or None)."""
    keys = set()
    for row in frame.to_dict("records"):
        piece = None if pd.isna(row["split_id"]) else int(row["split_id"])
        keys.add((int(row["transaction_id"]), piece))
    return keys


def whole(transaction_id: int) -> tuple[int, None]:
    """Helper: the key of a row that is not a split piece."""
    return (transaction_id, None)


def new_flight(connection: sqlite3.Connection) -> int:
    """Helper: add an invented flight (and its two airports); return its id."""
    connection.execute(
        "INSERT OR IGNORE INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'Airport A', 1, 1), ('BBB', 'Airport B', 2, 2)"
    )
    cursor = connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " travelers)"
        " VALUES ('AAA', 'BBB', 'one_way', '2026-03-15', 'p1+p2')"
    )
    return int(cursor.lastrowid)


@pytest.fixture
def map_world(connection) -> dict[str, int]:
    """Build an invented Map: places, stays, and one row per treatment.

    Returns:
        Ids by name: the places and accounts from `build_world`, plus each
        invented row.
    """
    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 25))
    add_stay(connection, ids["alpha"], "p2", day(3, 1), day(3, 25))
    set_mode(connection, "vehicle", "net_only")
    set_mode(connection, "casino", "never")

    ids["spend"] = add_map_row(connection, ids["k_check"], day(3, 5), -1000, "misc")
    ids["l_spend"] = add_map_row(connection, ids["l_check"], day(3, 6), -2000, "misc")
    ids["vehicle"] = add_map_row(
        connection, ids["k_check"], day(3, 7), -5000, "vehicle"
    )
    ids["income"] = add_map_row(connection, ids["k_check"], day(3, 8), 7000, "salary")
    ids["flight"] = add_map_row(connection, ids["k_check"], day(3, 9), -9000, "travel")
    link_to_flight(connection, ids["flight"])
    ids["omitted"] = add_map_row(connection, ids["k_check"], day(3, 10), -800, "misc")
    omit_row(connection, ids["omitted"])
    ids["never"] = add_map_row(connection, ids["k_check"], day(3, 11), -600, "casino")
    ids["no_place"] = add_map_row(connection, ids["k_check"], day(3, 28), -700, "misc")
    ids["transfer"] = add_map_row(
        connection, ids["k_check"], day(3, 12), -4000, "transfer"
    )

    # A row moved to another city by a per-row place correction.
    ids["in_beta"] = add_map_row(connection, ids["k_check"], day(3, 13), -3000, "misc")
    map_corrections.set_place(connection, ids["in_beta"], None, ids["beta"])
    return ids


def test_the_spend_view_lists_only_counted_spending(connection, map_world) -> None:
    """Check: the spend list holds counted spending, not net-only or income rows."""
    ids = map_world
    listed = place_rows(connection, SPEND_VIEW, ids["alpha"])
    assert row_keys(listed) == {whole(ids["spend"]), whole(ids["l_spend"])}


def test_the_net_view_adds_net_only_rows_and_income(connection, map_world) -> None:
    """Check: the net list also holds the vehicle row and the deposit."""
    ids = map_world
    listed = place_rows(connection, NET_VIEW, ids["alpha"])
    assert row_keys(listed) == {
        whole(ids["spend"]),
        whole(ids["l_spend"]),
        whole(ids["vehicle"]),
        whole(ids["income"]),
    }


@pytest.mark.parametrize("view", [SPEND_VIEW, NET_VIEW])
def test_rows_the_map_leaves_out_are_in_no_list(
    connection, map_world, view: str
) -> None:
    """Check: flight, omitted, never, no place and transfer rows are never listed."""
    ids = map_world
    everywhere: set[tuple[int, int | None]] = set()
    for place_name in ("aland", "alpha", "beta", "solo"):
        for level in queries.TARGET_LEVELS:
            everywhere |= row_keys(place_rows(connection, view, ids[place_name], level))
    for name in ("flight", "omitted", "never", "no_place", "transfer"):
        assert whole(ids[name]) not in everywhere, name


def test_a_per_row_place_correction_lists_the_row_at_its_new_place(
    connection, map_world
) -> None:
    """Check: the corrected row is in Beta's list and no longer in Alpha's."""
    ids = map_world
    assert row_keys(place_rows(connection, SPEND_VIEW, ids["beta"])) == {
        whole(ids["in_beta"])
    }
    assert whole(ids["in_beta"]) not in row_keys(
        place_rows(connection, SPEND_VIEW, ids["alpha"])
    )


def test_a_split_receipt_with_one_piece_on_a_flight_lists_the_other_piece(
    connection, map_world
) -> None:
    """Check: the flight-linked piece leaves the list; its sibling stays."""
    ids = map_world
    receipt = add_map_row(connection, ids["k_check"], day(3, 15), -5500, None)
    pieces = splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-4000, "groceries"), splits.SplitPiece(-1500, "travel")],
    )
    flights.link_ticket(connection, new_flight(connection), receipt, pieces[1])

    listed = row_keys(place_rows(connection, SPEND_VIEW, ids["alpha"]))
    assert (receipt, pieces[0]) in listed
    assert (receipt, pieces[1]) not in listed


def test_country_level_lists_the_countrys_own_rows_and_all_its_cities(
    connection, map_world
) -> None:
    """Check: Aland (country) holds Alpha's rows, Beta's row and its own row."""
    ids = map_world
    own_row = add_map_row(connection, ids["k_check"], day(3, 14), -450, "misc")
    map_corrections.set_place(connection, own_row, None, ids["aland"])

    country = row_keys(
        place_rows(connection, SPEND_VIEW, ids["aland"], queries.LEVEL_COUNTRY)
    )
    assert country == {
        whole(ids["spend"]),
        whole(ids["l_spend"]),
        whole(ids["in_beta"]),
        whole(own_row),
    }


def test_city_level_lists_only_that_places_own_rows(connection, map_world) -> None:
    """Check: at city level a country with its own row is a bubble of its own."""
    ids = map_world
    own_row = add_map_row(connection, ids["k_check"], day(3, 14), -450, "misc")
    map_corrections.set_place(connection, own_row, None, ids["aland"])

    city = place_rows(connection, SPEND_VIEW, ids["aland"], queries.LEVEL_CITY)
    assert row_keys(city) == {whole(own_row)}


def test_a_place_with_no_parent_lists_the_same_rows_at_both_levels(
    connection, map_world
) -> None:
    """Check: Soloville is its own group whichever level the bubble was drawn at."""
    ids = map_world
    row = add_map_row(connection, ids["k_check"], day(3, 14), -450, "misc")
    map_corrections.set_place(connection, row, None, ids["solo"])

    for level in queries.TARGET_LEVELS:
        listed = place_rows(connection, SPEND_VIEW, ids["solo"], level)
        assert row_keys(listed) == {whole(row)}


def test_the_filter_bars_person_narrows_a_place_list(connection, map_world) -> None:
    """Check: the Map follows the person, so a bubble's list does too."""
    ids = map_world
    only_p2 = place_rows(connection, SPEND_VIEW, ids["alpha"], person="p2")
    assert row_keys(only_p2) == {whole(ids["l_spend"])}
    only_p1 = place_rows(connection, SPEND_VIEW, ids["alpha"], person="p1")
    assert row_keys(only_p1) == {whole(ids["spend"])}


def test_a_place_that_does_not_exist_lists_nothing(connection, map_world) -> None:
    """Check: a deleted or made-up place id matches no row, in either view."""
    for view in (SPEND_VIEW, NET_VIEW):
        assert place_rows(connection, view, 99_999).empty


def test_search_text_narrows_a_place_list_further(connection, map_world) -> None:
    """Check: the search box still applies on top of the bubble's rows."""
    ids = map_world
    listed = place_rows(connection, NET_VIEW, ids["alpha"], search="vehicle")
    assert row_keys(listed) == {whole(ids["vehicle"])}


def test_a_row_with_no_rate_is_listed_even_though_the_bubble_skips_it(
    connection, map_world
) -> None:
    """Check: a no-rate row that would be counted is listed, unconverted."""
    ids = map_world
    nzd_account = records.add_account(
        connection, "K NZ", "Test Bank", "p1", "NZD", account_type="checking"
    )
    counted = add_map_row(connection, nzd_account, day(3, 16), -5000, "misc", "NZD")
    net_only = add_map_row(connection, nzd_account, day(3, 17), -6000, "vehicle", "NZD")

    spend_list = place_rows(connection, SPEND_VIEW, ids["alpha"])
    net_list = place_rows(connection, NET_VIEW, ids["alpha"])
    assert whole(counted) in row_keys(spend_list)
    assert whole(counted) in row_keys(net_list)
    assert whole(net_only) not in row_keys(spend_list)
    assert whole(net_only) in row_keys(net_list)

    unconverted = spend_list[spend_list["transaction_id"] == counted]
    assert unconverted["reporting_amount_cents"].isna().all()


def test_a_foreign_row_with_a_stored_rate_is_converted_at_its_own_date(
    connection, map_world
) -> None:
    """Check: the converted row is in the list and in the bubble, by the same amount."""
    ids = map_world
    nzd_account = records.add_account(
        connection, "K NZ", "Test Bank", "p1", "NZD", account_type="checking"
    )
    store_rates(
        connection,
        {("2026-03-16", "USD"): 1_080_000, ("2026-03-16", "NZD"): 1_800_000},
    )
    row = add_map_row(connection, nzd_account, day(3, 16), -5000, "misc", "NZD")

    listed = place_rows(connection, SPEND_VIEW, ids["alpha"])
    assert whole(row) in row_keys(listed)
    converted = listed[listed["transaction_id"] == row]["reporting_amount_cents"]
    assert int(converted.iloc[0]) == -3000

    filters = Filters(*MARCH_RANGE, target=place_target(SPEND_VIEW, ids["alpha"]))
    summary = queries.get_spending_summary(connection, filters)
    bubble_row = queries.get_map_data(
        connection, Filters(*MARCH_RANGE), today=day(3, 31)
    ).bubbles.set_index("place_name")["spend_cents"]["Alpha"]
    assert summary.spent_cents == int(bubble_row)


# --- The group filter ----------------------------------------------------------


def test_the_group_filter_keeps_only_that_groups_rows(connection, account_id) -> None:
    """Check: Filters(category_group=...) narrows the grid and the chart query."""
    groceries = records.add_transaction(
        connection, account_id, START, -500, "NZD", "SHOP A"
    )
    records.set_override(connection, groceries, category="groceries")
    gifts = records.add_transaction(
        connection, account_id, START, -300, "NZD", "SHOP B"
    )
    records.set_override(connection, gifts, category="gifts")
    base = Filters(START, START, currency="NZD")

    everything = queries.get_transactions(connection, base)
    food_only = queries.get_transactions(
        connection, dataclasses.replace(base, category_group="Test food")
    )

    assert len(everything) == 2
    assert list(food_only["category"]) == ["groceries"]
    chart = queries.get_spending_by_category(
        connection, dataclasses.replace(base, category_group="Test food")
    )
    assert list(chart["category"]) == ["groceries"]


def test_no_group_filter_keeps_everything(connection, account_id) -> None:
    """Check: category_group None switches the filter off."""
    records.add_transaction(connection, account_id, START, -500, "NZD", "SHOP A")
    base = Filters(START, START, currency="NZD")
    assert len(queries.get_transactions(connection, base)) == 1
    assert base.category_group is None


# --- extra categories ------------------------------------------------------------


def test_search_finds_an_extra_but_totals_use_the_primary(
    connection, p1_account
) -> None:
    """Check: found by an extra, counted under the primary."""
    row = add_row(connection, p1_account, MID_YEAR, -1999, "Shop")
    records.set_override(connection, row, category="groceries")
    connection.execute(
        "INSERT INTO extra_categories (transaction_id, category, position)"
        " VALUES (?, 'gifts', 1)",
        (row,),
    )
    connection.execute("UPDATE overrides SET extras_by_hand = 1")

    def found(**narrowing: str) -> int:
        """How many rows these filters give."""
        filters = dataclasses.replace(Filters.for_year(2025), **narrowing)
        return len(queries.get_transactions(connection, filters))

    assert found(search="GIFT") == found(search="grocer") == 1
    # The list is stored as text like ["gifts"]; its punctuation is not a name.
    assert found(search='["') == found(search="treats") == 0
    # The Category and Group filters look at the primary only.
    assert found(category="gifts") == 0
    assert found(category_group="Test things") == 0
    assert found(category_group="Test food") == 1

    spending = queries.get_spending_by_category(connection, Filters.for_year(2025))
    assert spending["category"].tolist() == ["groceries"]
    frame = queries.get_transactions(connection, Filters.for_year(2025))
    assert frame.iloc[0]["extra_categories"] == '["gifts"]'
    assert frame.iloc[0]["extras_source"] == "hand"
