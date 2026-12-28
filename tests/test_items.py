"""Tests for items, item links, and the item summary (invented data only)."""

import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import store_rates

from finance import (
    items,
    map_corrections,
    places,
    queries,
    records,
    refund_links,
)
from finance.queries import Filters

TODAY = datetime.date(2026, 10, 30)
YEAR_2025 = Filters.for_year(2025)
YEAR_2026 = Filters.for_year(2026)


def add_linked(
    connection: sqlite3.Connection,
    account_id: int,
    item_id: int,
    when: datetime.date,
    cents: int,
    role: str,
    currency: str = "USD",
    category: str | None = None,
) -> int:
    """Helper: add a transaction and link it to an item in one step."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, "TEST ROW"
    )
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    items.link_transaction(connection, transaction_id, item_id, role)
    return transaction_id


def summary(connection: sqlite3.Connection, **kwargs: object) -> pd.DataFrame:
    """Helper: the item summary with a fixed 'today'."""
    return queries.get_item_summary(connection, today=TODAY, **kwargs)


# --- items.py itself ---------------------------------------------------------


def test_new_item_is_held(connection) -> None:
    """Check: add_item starts as held."""
    item_id = items.add_item(connection, "Couch")
    row = connection.execute(
        "SELECT status FROM items WHERE item_id = ?", (item_id,)
    ).fetchone()
    assert row["status"] == "held"


def test_add_item_refuses_bad_input(connection) -> None:
    """Check: empty name, half an estimate, and a float estimate are refused."""
    with pytest.raises(ValueError):
        items.add_item(connection, "")
    with pytest.raises(ValueError):
        items.add_item(connection, "Couch", estimated_resale_cents=1000)
    with pytest.raises(ValueError):
        items.add_item(connection, "Couch", estimated_resale_currency="USD")
    with pytest.raises(TypeError):
        items.add_item(
            connection,
            "Couch",
            estimated_resale_cents=10.5,  # type: ignore[arg-type]
            estimated_resale_currency="USD",
        )
    assert connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_set_item_status(connection) -> None:
    """Check: status changes; 'lost' and unknown items are refused."""
    item_id = items.add_item(connection, "Couch")
    items.set_item_status(connection, item_id, "sold")
    row = connection.execute("SELECT status FROM items").fetchone()
    assert row["status"] == "sold"
    with pytest.raises(ValueError, match="held.*sold"):
        items.set_item_status(connection, item_id, "lost")
    with pytest.raises(ValueError, match="no item"):
        items.set_item_status(connection, 999, "sold")


def test_link_rules_and_raw_row_untouched(connection, make_typed_account) -> None:
    """Check: bad links are refused and linking never changes the bank row."""
    account = make_typed_account("Acc", "p1", "checking")
    first = items.add_item(connection, "Van")
    second = items.add_item(connection, "Couch")
    transaction_id = records.add_transaction(
        connection, account, datetime.date(2025, 3, 10), -500, "USD", "ROW"
    )
    before = tuple(
        connection.execute(
            "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()
    )

    with pytest.raises(ValueError, match="purchase.*cost.*fee.*sale"):
        items.link_transaction(connection, transaction_id, first, "gift")
    with pytest.raises(ValueError, match="no item"):
        items.link_transaction(connection, transaction_id, 999, "cost")
    with pytest.raises(ValueError, match="no transaction"):
        items.link_transaction(connection, 999, first, "cost")

    items.link_transaction(connection, transaction_id, first, "purchase")
    with pytest.raises(ValueError, match="already linked"):
        items.link_transaction(connection, transaction_id, first, "cost")
    with pytest.raises(ValueError, match="already linked"):
        items.link_transaction(connection, transaction_id, second, "cost")

    after = tuple(
        connection.execute(
            "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()
    )
    assert after == before


def test_unlink(connection, make_typed_account) -> None:
    """Check: unlink returns True the first time and False after."""
    account = make_typed_account("Acc", "p1", "checking")
    item_id = items.add_item(connection, "Van")
    transaction_id = records.add_transaction(
        connection, account, datetime.date(2025, 3, 10), -500, "USD", "ROW"
    )
    items.link_transaction(connection, transaction_id, item_id, "purchase")
    assert items.unlink_transaction(connection, transaction_id) is True
    assert items.unlink_transaction(connection, transaction_id) is False


# --- The van and the couch ---------------------------------------------------


def build_van(connection, checking: int, sale_account: int | None = None) -> int:
    """Helper: the van, bought 2025-03-10 and sold 2026-04-20."""
    van = items.add_item(connection, "Van")
    sale_account = checking if sale_account is None else sale_account
    add_linked(
        connection, checking, van, datetime.date(2025, 3, 10), -900000, "purchase"
    )
    add_linked(connection, checking, van, datetime.date(2025, 7, 2), -65000, "cost")
    add_linked(connection, checking, van, datetime.date(2026, 1, 15), -12000, "fee")
    add_linked(
        connection, sale_account, van, datetime.date(2026, 4, 20), 750000, "sale"
    )
    items.set_item_status(connection, van, "sold")
    return van


def build_couch(connection, checking: int) -> int:
    """Helper: the couch, bought 2025-11-05 and sold 2026-02-08."""
    couch = items.add_item(connection, "Couch")
    add_linked(
        connection, checking, couch, datetime.date(2025, 11, 5), -30000, "purchase"
    )
    add_linked(connection, checking, couch, datetime.date(2026, 2, 8), 42000, "sale")
    items.set_item_status(connection, couch, "sold")
    return couch


def test_van_summary(connection, make_typed_account) -> None:
    """Check: the van costs 977000, sold for 750000, net -227000, 406 days."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_van(connection, checking)
    row = summary(connection).iloc[0]
    assert row["name"] == "Van"
    assert (row["cost_cents"], row["proceeds_cents"], row["net_cents"]) == (
        977000,
        750000,
        -227000,
    )
    assert row["first_purchase_date"] == "2025-03-10"
    assert row["last_sale_date"] == "2026-04-20"
    assert row["days_held"] == 406
    assert not row["sale_before_purchase"]


def test_couch_summary(connection, make_typed_account) -> None:
    """Check: the couch nets 12000 over 95 days."""
    checking = make_typed_account("Checking", "p2", "checking")
    build_couch(connection, checking)
    row = summary(connection).iloc[0]
    assert (row["cost_cents"], row["proceeds_cents"], row["net_cents"]) == (
        30000,
        42000,
        12000,
    )
    assert row["days_held"] == 95


def test_resale_proceeds_is_income_even_on_a_card(
    connection, make_typed_account
) -> None:
    """Check: a categorized sale on a credit card is still Resale proceeds."""
    checking = make_typed_account("Checking", "p1", "checking")
    card = make_typed_account("Card", "p1", "credit_card")
    build_van(connection, checking, sale_account=card)
    build_couch(connection, checking)
    frame = queries.get_income_by_source(connection, YEAR_2026)
    assert [(r.source, r.earned_cents) for r in frame.itertuples()] == [
        ("Resale proceeds", 792000)
    ]


def test_2025_figures_do_not_move_when_2026_sales_arrive(
    connection, make_typed_account
) -> None:
    """Check: cash basis; adding the 2026 sales leaves 2025 unchanged."""
    checking = make_typed_account("Checking", "p1", "checking")
    van = items.add_item(connection, "Van")
    add_linked(
        connection, checking, van, datetime.date(2025, 3, 10), -900000, "purchase"
    )
    couch = items.add_item(connection, "Couch")
    add_linked(
        connection, checking, couch, datetime.date(2025, 11, 5), -30000, "purchase"
    )

    def figures() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        return (
            queries.get_spending_by_category(connection, YEAR_2025),
            queries.get_income_by_source(connection, YEAR_2025),
            queries.get_monthly_figures(connection, YEAR_2025),
        )

    before = figures()
    add_linked(connection, checking, van, datetime.date(2026, 4, 20), 750000, "sale")
    add_linked(connection, checking, couch, datetime.date(2026, 2, 8), 42000, "sale")
    after = figures()

    for old, new in zip(before, after, strict=True):
        pd.testing.assert_frame_equal(old, new)


def test_held_item(connection, make_typed_account) -> None:
    """Check: a held item has no proceeds and counts days up to today."""
    checking = make_typed_account("Checking", "p1", "checking")
    bike = items.add_item(connection, "Bike")
    add_linked(
        connection, checking, bike, datetime.date(2025, 10, 18), -45000, "purchase"
    )
    row = summary(connection).iloc[0]
    assert row["proceeds_cents"] == 0
    assert row["net_cents"] == -45000
    assert row["last_sale_date"] is None
    assert row["days_held"] == 377


def test_filters_limit_the_linked_rows(connection, make_typed_account) -> None:
    """Check: none means all time; a year counts only that year's rows."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_van(connection, checking)
    all_time = summary(connection, filters=None).iloc[0]
    assert all_time["cost_cents"] == 977000
    only_2025 = summary(connection, filters=YEAR_2025).iloc[0]
    assert only_2025["cost_cents"] == 965000
    assert only_2025["proceeds_cents"] == 0


# --- Edge cases ------------------------------------------------------------


def test_two_sales_are_summed(connection, make_typed_account) -> None:
    """Check: sold in parts; proceeds add and last_sale_date is the later one."""
    checking = make_typed_account("Checking", "p1", "checking")
    parts = items.add_item(connection, "Bike parts")
    add_linked(
        connection, checking, parts, datetime.date(2025, 1, 5), -10000, "purchase"
    )
    add_linked(connection, checking, parts, datetime.date(2025, 2, 5), 3000, "sale")
    add_linked(connection, checking, parts, datetime.date(2025, 4, 5), 4500, "sale")
    row = summary(connection).iloc[0]
    assert row["proceeds_cents"] == 7500
    assert row["last_sale_date"] == "2025-04-05"


def test_no_purchase(connection, make_typed_account) -> None:
    """Check: an item with only a sale has no first purchase and no days held."""
    checking = make_typed_account("Checking", "p1", "checking")
    gift = items.add_item(connection, "Gift")
    add_linked(connection, checking, gift, datetime.date(2025, 4, 5), 4500, "sale")
    row = summary(connection).iloc[0]
    assert row["first_purchase_date"] is None
    assert pd.isna(row["days_held"])


def test_sale_before_purchase_is_flagged(connection, make_typed_account) -> None:
    """Check: a backwards sale is reported as it is, with a flag."""
    checking = make_typed_account("Checking", "p1", "checking")
    odd = items.add_item(connection, "Odd")
    add_linked(connection, checking, odd, datetime.date(2025, 5, 1), -1000, "purchase")
    add_linked(connection, checking, odd, datetime.date(2025, 4, 1), 2000, "sale")
    row = summary(connection).iloc[0]
    assert row["sale_before_purchase"]
    assert (row["cost_cents"], row["proceeds_cents"]) == (1000, 2000)


def test_item_summary_foreign(connection, make_typed_account) -> None:
    """Check: each row converts at its own date; a missing rate is counted."""
    usd = make_typed_account("US", "p1", "checking")
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    camper = items.add_item(connection, "Camper")
    add_linked(connection, usd, camper, datetime.date(2025, 1, 5), -1000, "purchase")
    add_linked(connection, nzd, camper, datetime.date(2025, 1, 6), -3000, "cost", "NZD")
    add_linked(connection, nzd, camper, datetime.date(2025, 2, 6), -9999, "fee", "NZD")
    # Rates (millionths per euro): on 6 Jan 1.8 NZD and 1.08 USD buy one euro,
    # so 30.00 NZD is 18.00 USD. There is no rate at all for 6 February.
    store_rates(
        connection,
        {("2025-01-06", "USD"): 1_080_000, ("2025-01-06", "NZD"): 1_800_000},
    )

    row = summary(connection).iloc[0]

    assert row["currency"] == "USD"
    assert row["cost_cents"] == 1000 + 1800
    assert row["rows_left_out"] == 1
    assert row["linked_rows"] == 3


def test_item_summary_two_years(connection, make_typed_account) -> None:
    """Check: a range limits cost and net, but dates and days held do not move."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_van(connection, checking)

    only_2026 = summary(connection, filters=YEAR_2026).iloc[0]

    # Only the 2026 rows count: the fee (12000) and the sale (750000).
    assert only_2026["cost_cents"] == 12000
    assert only_2026["proceeds_cents"] == 750000
    assert only_2026["net_cents"] == 738000
    assert only_2026["first_purchase_date"] == "2025-03-10"
    assert only_2026["days_held"] == 406
    assert only_2026["linked_rows"] == 4


def test_items_with_nothing_counted_are_hidden_but_empty_ones_listed(
    connection, make_typed_account
) -> None:
    """Check: no links at all -> listed with zeros; links outside range -> hidden."""
    checking = make_typed_account("Checking", "p1", "checking")
    items.add_item(connection, "Lonely")
    old = items.add_item(connection, "Old thing")
    add_linked(connection, checking, old, datetime.date(2024, 5, 1), -500, "purchase")

    in_2026 = summary(connection, filters=YEAR_2026)
    everything = summary(connection)

    assert list(in_2026["name"]) == ["Lonely"]
    assert list(in_2026["cost_cents"]) == [0]
    assert list(everything["name"]) == ["Lonely", "Old thing"]
    mine = Filters(datetime.date(2024, 1, 1), datetime.date(2024, 12, 31), "p2")
    assert list(summary(connection, filters=mine)["name"]) == ["Lonely"]


def test_item_totals_and_rows(connection, make_typed_account) -> None:
    """Check: totals add the listed items; get_item_rows lists every row."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_van(connection, checking)
    build_couch(connection, checking)

    totals = queries.get_item_totals(summary(connection))

    assert totals == {
        "currency": "USD",
        "cost_cents": 977000 + 30000,
        "proceeds_cents": 750000 + 42000,
        "net_cents": -227000 + 12000,
        "rows_left_out": 0,
    }
    rows = queries.get_item_rows(connection, 1)
    assert list(rows["txn_date"]) == sorted(rows["txn_date"])
    assert len(rows) == 4
    assert (
        queries.get_item_totals(
            summary(
                connection,
                filters=Filters(datetime.date(2030, 1, 1), datetime.date(2030, 12, 31)),
            )
        )["net_cents"]
        == 0
    )


def test_all_time_keeps_person_and_currency() -> None:
    """Check: all_time widens only the dates."""
    narrow = Filters(
        datetime.date(2025, 1, 1), datetime.date(2025, 2, 1), "p2", currency="NZD"
    )

    wide = queries.all_time(narrow)

    assert (wide.person, wide.currency) == ("p2", "NZD")
    assert (wide.start_date, wide.end_date) == (
        queries.ALL_TIME_START,
        queries.ALL_TIME_END,
    )


def test_item_summary_sale_before_purchase(connection, make_typed_account) -> None:
    """Check: a sale dated before the purchase is flagged."""
    checking = make_typed_account("Checking", "p1", "checking")
    odd = items.add_item(connection, "Odd")
    add_linked(connection, checking, odd, datetime.date(2025, 5, 1), 900, "sale")
    add_linked(connection, checking, odd, datetime.date(2025, 6, 1), -500, "purchase")
    assert summary(connection).iloc[0]["sale_before_purchase"]


def test_item_summary_of_a_van(connection, make_typed_account) -> None:
    """Check: purchase 8,400.00 + 120.00 + 45.00, sale 6,900.00: net -1,665.00."""
    checking = make_typed_account("Checking", "p1", "checking")
    van = items.add_item(connection, "Van")
    add_linked(
        connection, checking, van, datetime.date(2025, 3, 14), -840000, "purchase"
    )
    add_linked(connection, checking, van, datetime.date(2025, 5, 1), -12000, "cost")
    add_linked(connection, checking, van, datetime.date(2025, 6, 1), -4500, "fee")
    add_linked(connection, checking, van, datetime.date(2026, 6, 7), 690000, "sale")
    items.set_item_status(connection, van, "sold")

    row = summary(connection).iloc[0]

    assert (row["cost_cents"], row["proceeds_cents"], row["net_cents"]) == (
        856500,
        690000,
        -166500,
    )
    assert row["days_held"] == 450
    assert row["first_purchase_date"] == "2025-03-14"
    assert row["last_sale_date"] == "2026-06-07"


def test_days_held_counts_the_leap_day(connection, make_typed_account) -> None:
    """Check: 2028-02-28 to 2028-03-01 is 2 days because 29 February exists."""
    checking = make_typed_account("Checking", "p1", "checking")
    leap = items.add_item(connection, "Leap")
    add_linked(connection, checking, leap, datetime.date(2028, 2, 28), -100, "purchase")
    add_linked(connection, checking, leap, datetime.date(2028, 3, 1), 200, "sale")
    items.set_item_status(connection, leap, "sold")
    assert summary(connection).iloc[0]["days_held"] == 2


def test_item_without_linked_rows_is_listed_with_zeros(connection) -> None:
    """Check: an item nothing is linked to is listed with zeros."""
    items.add_item(connection, "Lonely")
    row = summary(connection).iloc[0]
    assert (row["cost_cents"], row["net_cents"], row["linked_rows"]) == (0, 0, 0)
    assert pd.isna(row["days_held"])


def test_summary_types(connection, make_typed_account) -> None:
    """Check: days_held is Int64 and money columns are int64."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_couch(connection, checking)
    frame = summary(connection)
    assert str(frame["days_held"].dtype) == "Int64"
    for column in ("cost_cents", "proceeds_cents", "net_cents"):
        assert str(frame[column].dtype) == "int64"


# --- Links on pieces, roles, merge, and edits --------------------------------------


def make_row(connection, account_id: int, cents: int, day: str = "2026-03-01") -> int:
    """Helper: one invented manual row."""
    return records.add_transaction(
        connection,
        account_id,
        datetime.date.fromisoformat(day),
        cents,
        "USD",
        "TEST ROW",
    )


@pytest.fixture
def card(connection, make_typed_account) -> int:
    """An invented checking account."""
    return make_typed_account("Test card", "p1", "checking")


def test_item_error_is_a_value_error() -> None:
    """Check: callers catching ValueError also catch ItemError."""
    assert issubclass(items.ItemError, ValueError)


def test_add_item_trims_the_name(connection) -> None:
    """Check: spaces around a name go; a spaces-only name is refused."""
    item_id = items.add_item(connection, "  Van  ")
    assert connection.execute("SELECT name FROM items").fetchone()[0] == "Van"
    assert item_id == 1
    with pytest.raises(items.ItemError):
        items.add_item(connection, "   ")


def test_link_one_piece_leaves_the_other_unlinked(connection, card) -> None:
    """Check: a piece is linked on its own."""
    from finance import splits

    receipt = make_row(connection, card, -10000)
    first, second = splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    van = items.add_item(connection, "Van")

    items.link_transaction(connection, receipt, van, "cost", split_id=first)

    rows = queries.get_effective_transactions(connection)
    assert [row["item_name"] for row in rows] == ["Van", None]
    assert items.unlink_transaction(connection, receipt, split_id=second) is False
    assert items.unlink_transaction(connection, receipt, split_id=first) is True


def test_links_that_do_not_fit_are_refused(connection, card) -> None:
    """Check: whole-row link on a split, wrong direction, and transfers."""
    from finance import splits

    van = items.add_item(connection, "Van")
    receipt = make_row(connection, card, -10000)
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    out_row = make_row(connection, card, -500)
    in_row = make_row(connection, card, 500)

    with pytest.raises(items.ItemError, match="broken up"):
        items.link_transaction(connection, receipt, van, "cost")
    with pytest.raises(items.ItemError, match="coming in"):
        items.link_transaction(connection, out_row, van, "sale")
    with pytest.raises(items.ItemError, match="going out"):
        items.link_transaction(connection, in_row, van, "cost")
    with pytest.raises(items.ItemError, match="piece"):
        items.link_transaction(connection, out_row, van, "cost", split_id=999)
    assert connection.execute("SELECT COUNT(*) FROM item_links").fetchone()[0] == 0


def test_a_transfer_row_cannot_be_linked(connection, make_typed_account) -> None:
    """Check: a row in a confirmed pair is refused with a plain message."""
    first = make_typed_account("A", "p1", "checking")
    second = make_typed_account("B", "p1", "savings")
    out_id = make_row(connection, first, -500)
    in_id = make_row(connection, second, 500)
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_id, in_id),
    )
    van = items.add_item(connection, "Van")

    with pytest.raises(items.ItemError, match="transfer"):
        items.link_transaction(connection, out_id, van, "cost")


def test_set_link_role_and_suggested_role(connection, card) -> None:
    """Check: role changes obey direction; suggestion is purchase then cost."""
    van = items.add_item(connection, "Van")
    out_row = make_row(connection, card, -500)
    sale_row = make_row(connection, card, 900)
    assert items.suggested_role(connection, van) == "purchase"
    items.link_transaction(connection, out_row, van, "purchase")
    items.link_transaction(connection, sale_row, van, "sale")
    assert items.suggested_role(connection, van) == "cost"

    items.set_link_role(connection, out_row, None, "fee")
    assert effective_role(connection, out_row) == "fee"
    with pytest.raises(items.ItemError):
        items.set_link_role(connection, out_row, None, "sale")
    with pytest.raises(items.ItemError, match="not linked"):
        items.set_link_role(connection, make_row(connection, card, -1), None, "cost")


def effective_role(connection, transaction_id: int) -> str:
    """Helper: a row's role in the view."""
    return queries.get_effective_row(connection, transaction_id, None).iloc[0][
        "item_role"
    ]


def test_merge_items(connection, card) -> None:
    """Check: links move, kept item keeps name/status/estimate, notes append."""
    keep = items.add_item(connection, "Van", "first note", 100000, "USD")
    remove = items.add_item(connection, "Old van", "second note")
    items.set_item_status(connection, keep, "sold")
    first = make_row(connection, card, -500)
    second = make_row(connection, card, -700)
    items.link_transaction(connection, first, keep, "purchase")
    items.link_transaction(connection, second, remove, "cost")

    moved = items.merge_items(connection, keep, remove)

    assert moved == 1
    row = connection.execute("SELECT * FROM items").fetchall()
    assert len(row) == 1
    assert (row[0]["name"], row[0]["status"]) == ("Van", "sold")
    assert row[0]["notes"] == "first note\nsecond note"
    assert row[0]["estimated_resale_cents"] == 100000
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM item_links WHERE item_id = ?", (keep,)
        ).fetchone()[0]
        == 2
    )


def test_refused_merge(connection) -> None:
    """Check: an item cannot be merged into itself."""
    van = items.add_item(connection, "Van")
    with pytest.raises(items.ItemError):
        items.merge_items(connection, van, van)
    assert connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_a_linked_sale_counts_as_resale_proceeds(connection, card) -> None:
    """Check: linking makes a deposit Resale proceeds income; unlinking undoes it."""
    van = items.add_item(connection, "Van")
    sale = make_row(connection, card, 900000)
    assert effective_kind(connection, sale) == "income"
    items.link_transaction(connection, sale, van, "sale")
    frame = queries.get_income_by_source(connection, YEAR_2026)
    assert queries.RESALE_PROCEEDS_SOURCE in set(frame["source"])
    items.unlink_transaction(connection, sale)
    frame = queries.get_income_by_source(connection, YEAR_2026)
    assert queries.RESALE_PROCEEDS_SOURCE not in set(frame["source"])


def effective_kind(connection, transaction_id: int) -> str:
    """Helper: a row's money-in kind."""
    return queries.get_effective_row(connection, transaction_id, None).iloc[0][
        "money_in_kind"
    ]


def test_update_item_fields(connection, card) -> None:
    """Check: name, status, notes, and estimate edits, with plain refusals."""
    item_id = items.add_item(connection, "Van")
    items.update_item(connection, item_id, "name", " Big van ", "USD")
    items.update_item(connection, item_id, "status", "sold", "USD")
    items.update_item(connection, item_id, "notes", "blue", "USD")
    items.update_item(connection, item_id, "estimate", "300.00", "USD")
    row = connection.execute("SELECT * FROM items").fetchone()
    assert tuple(row)[1:] == ("Big van", "sold", "blue", 30000, "USD")

    items.update_item(connection, item_id, "estimate", "300.00 NZD", "USD")
    assert (
        connection.execute("SELECT estimated_resale_currency FROM items").fetchone()[0]
        == "NZD"
    )
    items.update_item(connection, item_id, "estimate", "", "USD")
    row = connection.execute("SELECT * FROM items").fetchone()
    assert (row["estimated_resale_cents"], row["estimated_resale_currency"]) == (
        None,
        None,
    )
    for field, value, words in [
        ("estimate", "lots", "Estimated resale value"),
        ("estimate", "300.001", "Estimated resale value"),
        ("estimate", "300.00 nzdx", "three letters"),
        ("name", "  ", "Name"),
        ("status", "lost", "Status"),
    ]:
        with pytest.raises(items.ItemError, match=words):
            items.update_item(connection, item_id, field, value, "USD")


def test_delete_item_keeps_the_rows(connection, card) -> None:
    """Check: links go, rows stay, and a sale is no longer Resale proceeds."""
    van = items.add_item(connection, "Van")
    sale = make_row(connection, card, 900000)
    items.link_transaction(connection, sale, van, "sale")

    assert items.delete_item(connection, van) == 1

    assert connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    frame = queries.get_income_by_source(connection, YEAR_2026)
    assert queries.RESALE_PROCEEDS_SOURCE not in set(frame["source"])


def test_list_item_choices(connection, card) -> None:
    """Check: ordered by name, with the first purchase date."""
    couch = items.add_item(connection, "Couch")
    van = items.add_item(connection, "Van")
    items.link_transaction(
        connection, make_row(connection, card, -500, "2026-05-01"), van, "cost"
    )
    items.link_transaction(
        connection, make_row(connection, card, -900, "2026-04-01"), van, "purchase"
    )

    frame = items.list_item_choices(connection)

    assert list(frame["name"]) == ["Couch", "Van"]
    assert frame["first_purchase_date"].isna().tolist() == [True, False]
    assert frame["first_purchase_date"][1] == "2026-04-01"
    assert couch != van


# --- Where an item was bought and sold -------------------------------------------


def add_place_stays(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: p1 is in Paris for 2025 and in Rome for 2026 (invented places)."""
    paris = places.add_place(connection, "Paris", 48.9, 2.3)
    rome = places.add_place(connection, "Rome", 41.9, 12.5)
    places.add_stay(
        connection, paris, "p1", datetime.date(2025, 1, 1), datetime.date(2025, 12, 31)
    )
    places.add_stay(connection, rome, "p1", datetime.date(2026, 1, 1), None)
    return {"paris": paris, "rome": rome}


def test_item_shows_where_it_was_bought_and_sold(
    connection, make_typed_account
) -> None:
    """Check: bought_at and sold_at name the places of the linked rows."""
    checking = make_typed_account("Checking", "p1", "checking")
    add_place_stays(connection)
    build_van(connection, checking)

    row = summary(connection).iloc[0]

    # Bought in Paris (2025) with a repair there; sold in Rome (2026).
    assert row["bought_at"] == "Paris"
    assert row["sold_at"] == "Rome"


def test_bought_at_lists_each_place_once_in_date_order(
    connection, make_typed_account
) -> None:
    """Check: two purchases in two places give both names, oldest first."""
    checking = make_typed_account("Checking", "p1", "checking")
    add_place_stays(connection)
    tent = items.add_item(connection, "Tent")
    add_linked(connection, checking, tent, datetime.date(2026, 2, 1), -5000, "purchase")
    add_linked(connection, checking, tent, datetime.date(2025, 5, 1), -4000, "purchase")
    add_linked(connection, checking, tent, datetime.date(2025, 6, 1), -1000, "purchase")

    row = summary(connection).iloc[0]

    assert row["bought_at"] == "Paris, Rome"
    assert row["sold_at"] == ""


def test_places_use_all_rows_whatever_the_filters(
    connection, make_typed_account
) -> None:
    """Check: a one-year filter does not hide the place of a row in another year."""
    checking = make_typed_account("Checking", "p1", "checking")
    add_place_stays(connection)
    build_van(connection, checking)

    row = summary(connection, filters=YEAR_2025).iloc[0]

    assert row["bought_at"] == "Paris"
    assert row["sold_at"] == "Rome"


def test_rows_with_no_place_give_blank_places(connection, make_typed_account) -> None:
    """Check: with no stays, both columns are empty text, not None."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_van(connection, checking)

    row = summary(connection).iloc[0]

    assert row["bought_at"] == ""
    assert row["sold_at"] == ""


def test_an_item_with_no_rows_has_blank_places(connection) -> None:
    """Check: an unlinked item is still listed, with blank places."""
    items.add_item(connection, "Lonely")

    row = summary(connection).iloc[0]

    assert row["bought_at"] == ""
    assert row["sold_at"] == ""


def test_a_corrected_place_shows_on_the_item(connection, make_typed_account) -> None:
    """Check: correcting a row's place changes the item's bought_at."""
    checking = make_typed_account("Checking", "p1", "checking")
    ids = add_place_stays(connection)
    couch = items.add_item(connection, "Couch")
    bought = add_linked(
        connection, checking, couch, datetime.date(2025, 3, 1), -3000, "purchase"
    )
    map_corrections.set_place(connection, bought, None, ids["rome"])

    assert summary(connection).iloc[0]["bought_at"] == "Rome"


def test_other_item_columns_are_unchanged_by_places(
    connection, make_typed_account
) -> None:
    """Check: adding places does not move any money or date column."""
    checking = make_typed_account("Checking", "p1", "checking")
    build_van(connection, checking)
    before = summary(connection).iloc[0].drop(["bought_at", "sold_at"])
    add_place_stays(connection)
    after = summary(connection).iloc[0].drop(["bought_at", "sold_at"])

    assert before.equals(after)


def test_a_refund_of_the_purchase_lowers_the_items_cost(
    connection, make_typed_account
) -> None:
    """Check: the last table of 039; the item can still be sold afterwards."""
    card = make_typed_account("Card", "p1", "credit_card")
    van = items.add_item(connection, "Van")
    bought = add_linked(
        connection, card, van, datetime.date(2025, 3, 12), -500000, "purchase"
    )
    # Dated before the purchase (a deposit came back early): it may not become the
    # item's first purchase day.
    refund = records.add_transaction(
        connection, card, datetime.date(2025, 1, 5), 20000, "USD", "VAN SELLER"
    )
    refund_links.link(connection, (refund, None), (bought, None))
    add_linked(connection, card, van, datetime.date(2026, 6, 1), 400000, "sale")

    row = summary(connection).iloc[0]
    assert (row["cost_cents"], row["proceeds_cents"]) == (480000, 400000)
    assert row["first_purchase_date"] == "2025-03-12"
    choices = items.list_item_choices(connection)
    assert list(choices["first_purchase_date"]) == ["2025-03-12"]
    listed = queries.get_item_rows(connection, van)
    assert sorted(listed["amount_cents"]) == [-500000, 20000, 400000]
