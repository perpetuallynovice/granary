"""Tests for spending, income, and monthly figures (invented data only).

Every expected figure is worked out by hand in whole cents.
"""

import dataclasses
import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import (
    add_brokerage_row,
    insert_remembered,
    raw_refund_link,
    seed_test_categories,
    store_rates,
)
from household import IDS, start_people
from stored_marks import store_mark

from finance import (
    db,
    extra_categories,
    fx,
    items,
    queries,
    records,
    splits,
    transfers,
)
from finance.queries import ChartTarget, Filters

YEAR = Filters.for_year(2025)
JAN = datetime.date(2025, 1, 10)
FEB = datetime.date(2025, 2, 10)
MAR = datetime.date(2025, 3, 10)

# The fresh sample's 2026 grand totals, in cents, measured BEFORE it had
# category groups. Moving the sample onto the new category list renames and
# merges categories but must never change these totals.
SAMPLE_2026_SPENDING_CENTS_BEFORE_GROUPS = 2_178_000
SAMPLE_2026_INCOME_CENTS_BEFORE_GROUPS = 6_192_000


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


def spending(connection: sqlite3.Connection, filters: Filters = YEAR) -> dict:
    """Helper: spending as {(currency, category): cents}."""
    frame = queries.get_spending_by_category(connection, filters)
    return {(r.currency, r.category): int(r.spent_cents) for r in frame.itertuples()}


def income(connection: sqlite3.Connection, filters: Filters = YEAR) -> dict:
    """Helper: income as {(currency, source): cents}."""
    frame = queries.get_income_by_source(connection, filters)
    return {(r.currency, r.source): int(r.earned_cents) for r in frame.itertuples()}


def test_split_receipt_counts_once(connection, make_typed_account) -> None:
    """Check: groceries 10000 and household 2000, total 12000 (not 24000)."""
    card = make_typed_account("Card", "p1", "credit_card")
    receipt = add(connection, card, JAN, -12000)
    pieces = [
        splits.SplitPiece(-10000, "groceries"),
        splits.SplitPiece(-2000, "household"),
    ]
    splits.split_transaction(connection, receipt, pieces)
    figures = spending(connection)
    assert figures == {("USD", "groceries"): 10000, ("USD", "household"): 2000}
    assert sum(figures.values()) == 12000


def test_transfers_are_left_out(connection, make_typed_account) -> None:
    """Check: a card payment marked transfer on both sides is not counted."""
    checking = make_typed_account("Checking", "p1", "checking")
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, checking, JAN, -50000, "transfer")
    add(connection, card, JAN, 50000, "transfer")
    assert spending(connection) == {}
    assert income(connection) == {}


def test_card_refund_cancels_the_purchase(connection, make_typed_account) -> None:
    """Check: a purchase and its refund leave 0 spending and no income."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -4000, "clothing")
    add(connection, card, FEB, 4000, "clothing")
    assert spending(connection) == {("USD", "clothing"): 0}
    assert income(connection) == {}


def test_checking_deposit_is_income(connection, make_typed_account) -> None:
    """Check: money into checking is income."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 300000, "salary")
    assert income(connection) == {("USD", "salary"): 300000}
    assert spending(connection) == {}


def test_income_sources_stay_separate(connection, make_typed_account) -> None:
    """Check: two sources in one currency give two rows (not one merged row).

    Regression: the view has its own column named `source`, which an SQL alias
    of the same name once lost to in GROUP BY.
    """
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 300000, "salary")
    add(connection, checking, FEB, 5000, "gifts")
    assert income(connection) == {("USD", "salary"): 300000, ("USD", "gifts"): 5000}


def test_tax_refund_changed_to_refund(connection, make_typed_account) -> None:
    """Check: a refund-marked deposit lowers taxes and is not income."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, -100000, "taxes")
    deposit = add(connection, checking, FEB, 60000, "taxes")
    records.set_money_in_kind(connection, deposit, "refund")
    assert spending(connection) == {("USD", "taxes"): 40000}
    assert income(connection) == {}


def test_removing_the_change_restores_the_default(
    connection, make_typed_account
) -> None:
    """Check: clearing a change returns each row to its account default."""
    checking = make_typed_account("Checking", "p1", "checking")
    card = make_typed_account("Card", "p1", "credit_card")
    deposit = add(connection, checking, JAN, 1000, "gift")
    refund = add(connection, card, JAN, 2000, "gift")
    records.set_money_in_kind(connection, deposit, "refund")
    records.set_money_in_kind(connection, refund, "income")
    assert income(connection) == {("USD", "gift"): 2000}

    records.set_money_in_kind(connection, deposit, None)
    records.set_money_in_kind(connection, refund, None)
    assert income(connection) == {("USD", "gift"): 1000}
    assert spending(connection) == {("USD", "gift"): -2000}


def test_quiet_months_are_listed_as_zeros(connection, make_typed_account) -> None:
    """Check: a month with nothing appears with 0, 0, 0."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, -1000, "food")
    add(connection, checking, MAR, 5000, "salary")
    frame = queries.get_monthly_figures(connection, Filters(JAN, MAR))
    rows = [tuple(r) for r in frame.itertuples(index=False)]
    assert rows == [
        ("2025-01", "USD", 1000, 0, -1000, 0),
        ("2025-02", "USD", 0, 0, 0, 0),
        ("2025-03", "USD", 0, 5000, 5000, 0),
    ]


def test_refund_in_a_later_range_goes_negative(connection, make_typed_account) -> None:
    """Check: a refund of last year's purchase is negative spending, not income."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, datetime.date(2024, 12, 20), -4000, "electronics")
    add(connection, card, JAN, 4000, "electronics")
    assert spending(connection) == {("USD", "electronics"): -4000}
    assert income(connection) == {}


def test_uncategorized_refund_and_income(connection, make_typed_account) -> None:
    """Check: no category shows as 'uncategorized' in both reports."""
    card = make_typed_account("Card", "p1", "credit_card")
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, card, JAN, 700)
    add(connection, checking, JAN, 7500)
    assert spending(connection) == {("USD", "uncategorized"): -700}
    assert income(connection) == {("USD", "uncategorized"): 7500}


def test_money_in_pieces_follow_the_parent(connection, make_typed_account) -> None:
    """Check: pieces of a deposit follow its change; a transfer piece is left out."""
    checking = make_typed_account("Checking", "p1", "checking")
    deposit = add(connection, checking, JAN, 10000)
    pieces = [splits.SplitPiece(6000, "salary"), splits.SplitPiece(4000, "transfer")]
    splits.split_transaction(connection, deposit, pieces)
    assert income(connection) == {("USD", "salary"): 6000}

    records.set_money_in_kind(connection, deposit, "refund")
    assert income(connection) == {}
    assert spending(connection) == {("USD", "salary"): -6000}


def test_leap_year_months(connection, make_typed_account) -> None:
    """Check: 2024-01-31 to 2024-03-01 lists January, February, March."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, datetime.date(2024, 2, 29), -100, "food")
    filters = Filters(datetime.date(2024, 1, 31), datetime.date(2024, 3, 1))
    frame = queries.get_monthly_figures(connection, filters)
    assert list(frame["month"]) == ["2024-01", "2024-02", "2024-03"]


def test_monthly_saved_is_earned_minus_spent(connection, make_typed_account) -> None:
    """Check: saved_cents == earned_cents - spent_cents on every row."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, -1234, "food")
    add(connection, checking, FEB, 9999, "salary")
    frame = queries.get_monthly_figures(connection, YEAR)
    assert (frame["saved_cents"] == frame["earned_cents"] - frame["spent_cents"]).all()


def test_empty_range_gives_empty_frames_with_columns(connection) -> None:
    """Check: no rows gives no rows but every column."""
    spending_frame = queries.get_spending_by_category(connection, YEAR)
    income_frame = queries.get_income_by_source(connection, YEAR)
    monthly_frame = queries.get_monthly_figures(connection, YEAR)
    assert spending_frame.empty
    assert list(spending_frame.columns) == [
        "currency",
        "category",
        "category_group",
        "spent_cents",
        "rows_left_out",
    ]
    assert income_frame.empty
    assert list(income_frame.columns) == [
        "currency",
        "source",
        "earned_cents",
        "rows_left_out",
    ]
    assert monthly_frame.empty
    assert list(monthly_frame.columns) == [
        "month",
        "currency",
        "spent_cents",
        "earned_cents",
        "saved_cents",
        "rows_left_out",
    ]


def test_everyone_equals_p1_plus_p2(connection, make_typed_account) -> None:
    """Check: each everyone figure is the p1 figure plus the p2 figure."""
    p1_checking = make_typed_account("K Checking", "p1", "checking")
    p2_card = make_typed_account("L Card", "p2", "credit_card")
    add(connection, p1_checking, JAN, -3000, "rent")
    add(connection, p1_checking, JAN, 8000, "salary")
    add(connection, p2_card, FEB, -1111, "rent")
    add(connection, p2_card, FEB, 111, "rent")
    for report in (spending, income):
        everyone = report(connection, YEAR)
        p1_only = report(connection, Filters.for_year(2025, "p1"))
        p2_only = report(connection, Filters.for_year(2025, "p2"))
        for key, value in everyone.items():
            assert value == p1_only.get(key, 0) + p2_only.get(key, 0)


def test_totals_equal_the_sum_of_their_rows(connection, make_typed_account) -> None:
    """Check: spending and income equal plain sums over the listed rows."""
    card = make_typed_account("Card", "p1", "credit_card")
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, card, JAN, -2500, "food")
    add(connection, card, FEB, 500, "food")
    add(connection, checking, JAN, 90000, "salary")
    add(connection, checking, FEB, -20000, "transfer")
    rows = queries.get_transactions(connection, YEAR)
    rows = rows[rows["category"] != "transfer"]
    expected_spent = 0
    expected_earned = 0
    for row in rows.itertuples():
        if row.amount_cents < 0 or row.money_in_kind == "refund":
            expected_spent -= int(row.amount_cents)
        elif row.money_in_kind == "income":
            expected_earned += int(row.amount_cents)
    assert sum(spending(connection).values()) == expected_spent == 2000
    assert sum(income(connection).values()) == expected_earned == 90000


def test_money_columns_are_int64(connection, make_typed_account) -> None:
    """Check: every money column is int64."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, -100, "food")
    add(connection, checking, JAN, 200, "salary")
    for frame, column in [
        (queries.get_spending_by_category(connection, YEAR), "spent_cents"),
        (queries.get_income_by_source(connection, YEAR), "earned_cents"),
    ]:
        assert str(frame[column].dtype) == "int64"
    monthly = queries.get_monthly_figures(connection, YEAR)
    for column in ("spent_cents", "earned_cents", "saved_cents"):
        assert str(monthly[column].dtype) == "int64"


# --- set_money_in_kind ---------------------------------------------------------


def override_row(connection: sqlite3.Connection, transaction_id: int) -> dict | None:
    """Helper: the raw override row for a transaction, or None."""
    row = connection.execute(
        "SELECT * FROM overrides WHERE transaction_id = ?", (transaction_id,)
    ).fetchone()
    return None if row is None else dict(row)


def test_set_money_in_kind_refuses_unknown_kind(connection, make_typed_account) -> None:
    """Check: 'gift' is refused with the allowed kinds listed; nothing stored."""
    account = make_typed_account("Acc", "p1", "checking")
    row = add(connection, account, JAN, 100)
    with pytest.raises(ValueError, match="refund.*income"):
        records.set_money_in_kind(connection, row, "gift")
    assert override_row(connection, row) is None


def test_set_money_in_kind_leaves_other_fields(connection, make_typed_account) -> None:
    """Check: an existing override keeps its category and notes."""
    account = make_typed_account("Acc", "p1", "checking")
    row = add(connection, account, JAN, 100)
    records.set_override(connection, row, category="gifts", notes="from aunt")
    records.set_money_in_kind(connection, row, "refund")
    stored = override_row(connection, row)
    assert stored["category"] == "gifts"
    assert stored["notes"] == "from aunt"
    assert stored["money_in_kind"] == "refund"


def test_set_override_keeps_and_remove_override_clears(
    connection, make_typed_account
) -> None:
    """Check: set_override leaves money_in_kind alone; remove_override clears it."""
    account = make_typed_account("Acc", "p1", "checking")
    row = add(connection, account, JAN, 100)
    records.set_money_in_kind(connection, row, "refund")
    records.set_override(connection, row, category="gifts")
    assert override_row(connection, row)["money_in_kind"] == "refund"
    records.remove_override(connection, row)
    assert override_row(connection, row) is None


def test_clearing_with_no_override_stores_nothing(
    connection, make_typed_account
) -> None:
    """Check: set_money_in_kind(None) never creates an empty override."""
    account = make_typed_account("Acc", "p1", "checking")
    row = add(connection, account, JAN, 100)
    records.set_money_in_kind(connection, row, None)
    assert connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 0


# --- Reporting currency ------------------------------------------------------------


# Invented rates: 1 EUR = 1.080000 USD = 1.800000 NZD on both days.
JAN_AND_FEB_RATES = {
    ("2025-01-10", "USD"): 1_080_000,
    ("2025-01-10", "NZD"): 1_800_000,
    ("2025-02-10", "USD"): 1_080_000,
    ("2025-02-10", "NZD"): 1_800_000,
}


def two_currency_household(connection, make_typed_account) -> None:
    """Helper: a USD account and an NZD account with groceries in each."""
    usd = make_typed_account("US", "p1", "checking")
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    add(connection, usd, JAN, -1000, "groceries")
    add(connection, nzd, JAN, -10000, "groceries", "NZD")
    add(connection, nzd, FEB, -8451, "dining", "NZD")


def test_foreign_rows_are_converted_and_added(connection, make_typed_account) -> None:
    """Check: USD and NZD spending make one USD total."""
    two_currency_household(connection, make_typed_account)
    store_rates(connection, JAN_AND_FEB_RATES)
    # 100.00 NZD -> 60.00 USD; 84.51 NZD -> 50.706 -> 50.71 USD.
    assert spending(connection) == {
        ("USD", "groceries"): 1000 + 6000,
        ("USD", "dining"): 5071,
    }


def test_the_same_data_reported_in_nzd(connection, make_typed_account) -> None:
    """Check: choosing NZD gives one NZD total."""
    two_currency_household(connection, make_typed_account)
    store_rates(connection, JAN_AND_FEB_RATES)
    nzd = dataclasses.replace(YEAR, currency="NZD")
    # 10.00 USD -> 10.00 * 1.8 / 1.08 = 16.666... -> 16.67 NZD.
    assert spending(connection, nzd) == {
        ("NZD", "groceries"): 1667 + 10000,
        ("NZD", "dining"): 8451,
    }


def test_no_rate_rows_are_left_out_and_counted(connection, make_typed_account) -> None:
    """Check: missing rates are counted, never silently dropped."""
    two_currency_household(connection, make_typed_account)
    # Only the January rates exist, so the February NZD row has no rate.
    store_rates(
        connection, {k: v for k, v in JAN_AND_FEB_RATES.items() if k[0] == "2025-01-10"}
    )
    # The February row is 31 days after January: more than 7 days, so no rate.
    frame = queries.get_spending_by_category(connection, YEAR)
    rows = {
        r.category: (int(r.spent_cents), int(r.rows_left_out))
        for r in frame.itertuples()
    }
    assert rows == {"groceries": (7000, 0), "dining": (0, 1)}


def test_left_out_counts_in_income_and_monthly_too(
    connection, make_typed_account
) -> None:
    """Check: rows_left_out also appears in income and monthly figures."""
    usd = make_typed_account("US", "p1", "checking")
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    add(connection, usd, JAN, 5000, "salary")
    add(connection, nzd, JAN, 3000, "salary", "NZD")
    add(connection, nzd, JAN, -200, "food", "NZD")
    income_frame = queries.get_income_by_source(connection, YEAR)
    assert [(r.earned_cents, r.rows_left_out) for r in income_frame.itertuples()] == [
        (5000, 1)
    ]
    monthly_frame = queries.get_monthly_figures(connection, Filters(JAN, JAN))
    only = monthly_frame.iloc[0]
    assert (only["spent_cents"], only["earned_cents"], only["rows_left_out"]) == (
        0,
        5000,
        2,
    )


def test_totals_equal_the_sum_of_their_converted_rows(
    connection, make_typed_account
) -> None:
    """Check: totals match the Transactions rows to the cent."""
    two_currency_household(connection, make_typed_account)
    card = make_typed_account("Card", "p1", "credit_card", "NZD")
    add(connection, card, JAN, 2500, "dining", "NZD")  # a refund
    add(connection, card, JAN, 1234, "salary", "NZD")
    records.set_money_in_kind(
        connection,
        connection.execute("SELECT MAX(transaction_id) FROM transactions").fetchone()[
            0
        ],
        "income",
    )
    store_rates(connection, JAN_AND_FEB_RATES)

    rows = queries.get_transactions(connection, YEAR)
    assert rows["reporting_amount_cents"].notna().all()

    spent = spending(connection)
    for category, expected in {
        category: -int(group["reporting_amount_cents"].sum())
        for category, group in rows[
            (rows["amount_cents"] < 0) | (rows["money_in_kind"] == "refund")
        ].groupby("category")
    }.items():
        assert spent[("USD", category)] == expected

    earned = income(connection)
    income_rows = rows[rows["money_in_kind"] == "income"]
    assert sum(earned.values()) == int(income_rows["reporting_amount_cents"].sum())

    monthly_frame = queries.get_monthly_figures(connection, YEAR)
    assert int(monthly_frame["spent_cents"].sum()) == sum(spent.values())
    assert int(monthly_frame["earned_cents"].sum()) == sum(earned.values())


def test_transfers_and_refunds_after_conversion(connection, make_typed_account) -> None:
    """Check: transfers stay out and refunds still lower spending when converted."""
    nzd = make_typed_account("NZ Card", "p1", "credit_card", "NZD")
    add(connection, nzd, JAN, -18000, "electronics", "NZD")
    add(connection, nzd, JAN, 9000, "electronics", "NZD")
    add(connection, nzd, JAN, 5000, "transfer", "NZD")
    store_rates(connection, JAN_AND_FEB_RATES)
    # (-180.00 + 90.00) NZD = -90.00 NZD -> 54.00 USD of net spending.
    assert spending(connection) == {("USD", "electronics"): 5400}
    assert income(connection) == {}


def test_a_foreign_split_receipt_adds_up_when_converted(
    connection, make_typed_account
) -> None:
    """Check: pieces sum to the converted receipt, even after a filter."""
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    receipt = add(connection, nzd, JAN, -10000, None, "NZD")
    pieces = [splits.SplitPiece(-3333, "a"), splits.SplitPiece(-3333, "b")]
    pieces.append(splits.SplitPiece(-3334, "c"))
    splits.split_transaction(connection, receipt, pieces)
    store_rates(
        connection,
        {("2025-01-10", "USD"): 1_083_333, ("2025-01-10", "NZD"): 1_777_777},
    )
    converted_total = fx.convert_cents(-10000, 1_777_777, 1_083_333)

    everything = queries.get_transactions(connection, YEAR)
    assert int(everything["reporting_amount_cents"].sum()) == converted_total

    # A category filter hides two pieces; the one left keeps the SAME share.
    only_b = queries.get_transactions(
        connection, dataclasses.replace(YEAR, category="b")
    )
    share_when_shown = int(
        everything[everything["category"] == "b"]["reporting_amount_cents"].iloc[0]
    )
    assert int(only_b["reporting_amount_cents"].iloc[0]) == share_when_shown

    # The original receipt view and a single piece agree as well.
    original = queries.get_split_original(connection, receipt)
    assert int(original["reporting_amount_cents"].sum()) == converted_total
    one = queries.get_effective_row(connection, receipt, int(original["split_id"][0]))
    assert int(one["reporting_amount_cents"].iloc[0]) == int(
        original["reporting_amount_cents"].iloc[0]
    )


def test_odd_cent_foreign_split_categories_and_months_agree(
    connection, make_typed_account
) -> None:
    """Check: categories and months each add up to the same exact total."""
    nzd = make_typed_account("NZ", "p1", "checking", "NZD")
    receipt = add(connection, nzd, JAN, -10000, None, "NZD")
    pieces = [splits.SplitPiece(-3333, "a"), splits.SplitPiece(-3333, "b")]
    pieces.append(splits.SplitPiece(-3334, "c"))
    splits.split_transaction(connection, receipt, pieces)
    add(connection, nzd, FEB, -777, "a", "NZD")
    store_rates(
        connection,
        {
            ("2025-01-10", "USD"): 1_083_333,
            ("2025-01-10", "NZD"): 1_777_777,
            ("2025-02-10", "USD"): 1_083_333,
            ("2025-02-10", "NZD"): 1_777_777,
        },
    )
    by_category = sum(spending(connection).values())
    monthly = queries.get_monthly_figures(connection, YEAR)
    # The January receipt (100.00 NZD) is 60.94 USD; 7.77 NZD is 4.73 USD.
    assert by_category == int(monthly["spent_cents"].sum()) == 6094 + 473


def test_person_filter_narrows_categories_and_income(
    connection, make_typed_account
) -> None:
    """Check: person p2 sees only rows paid by p2, in both queries."""
    kira = make_typed_account("K Checking", "p1", "checking")
    lennox = make_typed_account("L Checking", "p2", "checking")
    add(connection, kira, JAN, -900, "rent")
    add(connection, kira, JAN, 7000, "salary")
    add(connection, lennox, JAN, -250, "food")
    add(connection, lennox, JAN, 3000, "salary")
    only_p2 = dataclasses.replace(YEAR, person="p2")
    assert spending(connection, only_p2) == {("USD", "food"): 250}
    assert income(connection, only_p2) == {("USD", "salary"): 3000}


# --- get_money_in_summary (the total above the Money in list) -----------------


def _sample_month_filters(year: int, person: str = "everyone") -> Filters:
    """Helper: a whole-year Filters on the sample household."""
    return Filters.for_year(year, person)


def _earned_total(connection: sqlite3.Connection, filters: Filters) -> int:
    """Helper: the Dashboard's income for the filters, in cents."""
    frame = queries.get_monthly_figures(connection, filters)
    return int(frame["earned_cents"].sum())


def test_money_in_summary_on_the_sample(sample_connection) -> None:
    """Check: 2026 gives 61,920.00 over 16 rows; person p2 gives 25,620.00."""
    summary = queries.get_money_in_summary(
        sample_connection, _sample_month_filters(2026)
    )
    assert summary.currency == "USD"
    assert summary.income_cents == 6_192_000
    assert summary.money_in_rows == 16
    assert summary.rows_left_out == 0

    only_p2 = queries.get_money_in_summary(
        sample_connection, _sample_month_filters(2026, "p2")
    )
    assert only_p2.income_cents == 2_562_000


def test_money_in_summary_with_no_money_in(sample_connection) -> None:
    """Check: a range where nothing came in has 0 rows and 0 income."""
    january_2020 = Filters(datetime.date(2020, 1, 1), datetime.date(2020, 1, 31))
    summary = queries.get_money_in_summary(sample_connection, january_2020)
    assert summary.money_in_rows == 0
    assert summary.income_cents == 0


@pytest.mark.parametrize("year", [2025, 2026])
@pytest.mark.parametrize("person", ["everyone", "p2"])
def test_money_in_summary_equals_the_dashboards_income(
    sample_connection, year: int, person: str
) -> None:
    """Check: the total is the Dashboard's income to the cent."""
    filters = _sample_month_filters(year, person)
    summary = queries.get_money_in_summary(sample_connection, filters)
    assert summary.income_cents == _earned_total(sample_connection, filters)


def test_switching_a_refund_to_income_and_back(sample_connection) -> None:
    """Check: the tax office refund adds 600.00 as income, and back again."""
    filters = _sample_month_filters(2026)
    refund_row = sample_connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = ?",
        ("SAMPLE TAX OFFICE REFUND",),
    ).fetchone()
    transaction_id = refund_row["transaction_id"]
    raw_before = tuple(
        sample_connection.execute(
            "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()
    )

    records.save_correction(
        sample_connection, transaction_id, None, "money_in_kind", "income"
    )
    summary = queries.get_money_in_summary(sample_connection, filters)
    assert summary.income_cents == 6_252_000
    assert _earned_total(sample_connection, filters) == 6_252_000

    records.save_correction(
        sample_connection, transaction_id, None, "money_in_kind", "refund"
    )
    summary = queries.get_money_in_summary(sample_connection, filters)
    assert summary.income_cents == 6_192_000
    assert _earned_total(sample_connection, filters) == 6_192_000

    # The bank's own row never changed.
    raw_after = tuple(
        sample_connection.execute(
            "SELECT * FROM transactions WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()
    )
    assert raw_after == raw_before


def test_money_in_summary_refunds_and_transfers(connection, make_typed_account) -> None:
    """Check: a refund is a Money in row but not income; a transfer is neither."""
    checking = make_typed_account("Checking", "p1", "checking")
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, 4000, "clothing")
    add(connection, checking, JAN, 300000, "salary")
    add(connection, checking, JAN, 90000, "transfer")

    summary = queries.get_money_in_summary(connection, YEAR)
    assert summary.money_in_rows == 2
    assert summary.income_cents == 300000


def test_money_in_summary_converts_at_the_rows_own_date(
    connection, make_typed_account
) -> None:
    """Check: a EUR deposit is added at its date's rate and matches the Dashboard."""
    checking = make_typed_account("Checking", "p1", "checking")
    store_rates(connection, {("2025-01-10", "USD"): 1_100_000})
    add(connection, checking, JAN, 100000, "salary", currency="EUR")
    add(connection, checking, FEB, 5000, "salary")

    summary = queries.get_money_in_summary(connection, YEAR)
    assert summary.income_cents == _earned_total(connection, YEAR)
    assert summary.income_cents == 110000 + 5000


def test_money_in_summary_counts_a_row_with_no_rate(
    connection, make_typed_account
) -> None:
    """Check: an income row with no rate is left out and counted."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary", currency="EUR")
    add(connection, checking, FEB, 5000, "salary")

    summary = queries.get_money_in_summary(connection, YEAR)
    assert summary.income_cents == 5000
    assert summary.rows_left_out == 1
    assert summary.money_in_rows == 2


def test_money_in_summary_counts_each_income_piece_once(
    connection, make_typed_account
) -> None:
    """Check: a split income receipt counts its pieces, never the parent."""
    checking = make_typed_account("Checking", "p1", "checking")
    receipt = add(connection, checking, JAN, 100000)
    splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(60000, "salary"), splits.SplitPiece(40000, "bonus")],
    )
    summary = queries.get_money_in_summary(connection, YEAR)
    assert summary.income_cents == 100000
    assert summary.money_in_rows == 2


def test_money_in_summary_follows_search_and_ignores_show(
    connection, make_typed_account
) -> None:
    """Check: search narrows the total; a Money out Show passed in is ignored."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 300000, "salary")
    add(connection, checking, FEB, 7000, "gifts")

    searched = dataclasses.replace(YEAR, search="gifts")
    assert queries.get_money_in_summary(connection, searched).income_cents == 7000

    wrong_show = dataclasses.replace(YEAR, show=queries.SHOW_MONEY_OUT)
    assert queries.get_money_in_summary(connection, wrong_show).income_cents == 307000


# --- get_income_by_month (the Income chart's data) ------------------------------


def _piece_total(result: queries.IncomeByMonth, month: str | None = None) -> int:
    """Helper: add up the pieces (of one month, or all of them) in cents."""
    pieces = result.pieces
    if month is not None:
        pieces = pieces[pieces["month"] == month]
    return int(pieces["earned_cents"].sum())


def test_income_by_month_on_the_sample(sample_connection) -> None:
    """Check: 2026 has 12 months and the January, February, April amounts."""
    filters = _sample_month_filters(2026)
    result = queries.get_income_by_month(sample_connection, filters)
    assert result.currency == "USD"
    assert result.months == [f"2026-{month:02d}" for month in range(1, 13)]
    assert _piece_total(result, "2026-01") == 900_000
    assert _piece_total(result, "2026-02") == 942_000
    assert _piece_total(result, "2026-04") == 1_650_000
    assert _piece_total(result) == 6_192_000
    summary = queries.get_money_in_summary(sample_connection, filters)
    assert _piece_total(result) == summary.income_cents


def test_income_by_month_each_month_equals_the_dashboards_income(
    sample_connection,
) -> None:
    """Check: every month's pieces equal that month's `earned_cents`."""
    filters = _sample_month_filters(2026)
    result = queries.get_income_by_month(sample_connection, filters)
    monthly = queries.get_monthly_figures(sample_connection, filters)
    for line in monthly.itertuples():
        assert _piece_total(result, line.month) == int(line.earned_cents)


def test_income_by_month_ranks_salary_above_resale(sample_connection) -> None:
    """Check: p1 and p2 each have salary at rank 0 and Resale proceeds at rank 1."""
    result = queries.get_income_by_month(sample_connection, _sample_month_filters(2026))
    ranks = {
        (piece.person, piece.source): (piece.source_rank, piece.source_count)
        for piece in result.pieces.itertuples()
    }
    for person in ("p1", "p2"):
        assert ranks[(person, "Salary")] == (0, 2)
        assert ranks[(person, "Resale proceeds")] == (1, 2)


def test_income_by_month_for_one_person(sample_connection) -> None:
    """Check: person p2 gives only p2 pieces, adding to 25,620.00."""
    result = queries.get_income_by_month(
        sample_connection, _sample_month_filters(2026, "p2")
    )
    assert set(result.pieces["person"]) == {"p2"}
    assert _piece_total(result) == 2_562_000


def test_income_by_month_piece_order_and_types(sample_connection) -> None:
    """Check: ordered by month, person (p1, p2, p1+p2), rank; whole-number columns."""
    result = queries.get_income_by_month(sample_connection, _sample_month_filters(2026))
    person_position = {"p1": 0, "p2": 1, "p1+p2": 2}
    keys = [
        (piece.month, person_position[piece.person], piece.source_rank)
        for piece in result.pieces.itertuples()
    ]
    assert keys == sorted(keys)
    for column in ("earned_cents", "source_rank", "source_count"):
        assert str(result.pieces[column].dtype) == "int64"


def test_income_by_month_ignores_the_show_choice(sample_connection) -> None:
    """Check: a Money out Show passed in does not remove the income."""
    filters = dataclasses.replace(
        _sample_month_filters(2026), show=queries.SHOW_MONEY_OUT
    )
    result = queries.get_income_by_month(sample_connection, filters)
    assert _piece_total(result) == 6_192_000


def test_income_by_month_shared_account_gives_a_joint_piece(
    connection, make_typed_account
) -> None:
    """Check: a deposit on a p1+p2 account is a p1+p2 piece."""
    joint = make_typed_account("Joint", "p1+p2", "checking")
    add(connection, joint, JAN, 40000, "salary")
    result = queries.get_income_by_month(connection, YEAR)
    assert list(result.pieces["person"]) == ["p1+p2"]


def test_income_by_month_ties_are_ranked_by_name_in_every_month(
    connection, make_typed_account
) -> None:
    """Check: equal totals rank A before B, the same in every month and call."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 10000, "bonus")
    add(connection, checking, FEB, 10000, "alimony")
    add(connection, checking, FEB, 10000, "bonus")
    add(connection, checking, JAN, 10000, "alimony")

    for _repeat in range(2):
        result = queries.get_income_by_month(connection, YEAR)
        ranks = {
            (piece.month, piece.source): piece.source_rank
            for piece in result.pieces.itertuples()
        }
        for month in ("2025-01", "2025-02"):
            assert ranks[(month, "alimony")] == 0
            assert ranks[(month, "bonus")] == 1


def test_income_by_month_names_sales_and_uncategorized(
    connection, make_typed_account
) -> None:
    """Check: a sale row is `Resale proceeds`; no category is `uncategorized`."""
    checking = make_typed_account("Checking", "p1", "checking")
    sale = add(connection, checking, JAN, 70000, "vehicle")
    add(connection, checking, FEB, 1000)
    bike = items.add_item(connection, "Bike")
    items.link_transaction(connection, sale, bike, items.SALE)

    result = queries.get_income_by_month(connection, YEAR)
    sources_by_month = {
        piece.month: piece.source for piece in result.pieces.itertuples()
    }
    assert sources_by_month["2025-01"] == "Resale proceeds"
    assert sources_by_month["2025-02"] == "uncategorized"


def test_income_by_month_with_no_income(connection, make_typed_account) -> None:
    """Check: an empty range keeps every column and the whole month list."""
    result = queries.get_income_by_month(connection, YEAR)
    assert result.pieces.empty
    assert list(result.pieces.columns) == [
        "month",
        "person",
        "source",
        "source_rank",
        "source_count",
        "earned_cents",
    ]
    assert len(result.months) == 12


def test_income_by_month_counts_a_row_with_no_rate(
    connection, make_typed_account
) -> None:
    """Check: a no-rate income row is in no piece and is counted."""
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 100000, "salary", currency="EUR")
    add(connection, checking, FEB, 5000, "salary")
    result = queries.get_income_by_month(connection, YEAR)
    assert result.rows_left_out == 1
    assert _piece_total(result) == 5000


def test_income_by_month_counts_split_pieces_once(
    connection, make_typed_account
) -> None:
    """Check: a split income receipt is counted once, as its pieces."""
    checking = make_typed_account("Checking", "p1", "checking")
    receipt = add(connection, checking, JAN, 100000)
    splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(60000, "salary"), splits.SplitPiece(40000, "bonus")],
    )
    result = queries.get_income_by_month(connection, YEAR)
    assert _piece_total(result) == 100000


# --- Chart targets: narrowed totals equal the bars --------------------------

RENT_2026 = queries.ChartTarget(queries.TARGET_SPENDING, category="Rent")
SAMPLE_YEARS = (2025, 2026)


def _spending_target_filters(
    year: int, target: queries.ChartTarget | None, person: str = "everyone"
) -> Filters:
    """Helper: whole-year filters carrying a spending target (Show All)."""
    return dataclasses.replace(Filters.for_year(year, person), target=target)


def _income_target_filters(year: int, target: queries.ChartTarget) -> Filters:
    """Helper: whole-year filters carrying an income target (Show Money in)."""
    return dataclasses.replace(
        Filters.for_year(year), show=queries.SHOW_MONEY_IN, target=target
    )


def test_figures_do_not_change_with_an_explicit_empty_target(
    sample_connection,
) -> None:
    """Check: target=None gives the very same charts as no target."""
    for year in SAMPLE_YEARS:
        plain = Filters.for_year(year)
        explicit = dataclasses.replace(plain, target=None)
        for query in (
            queries.get_spending_by_category,
            queries.get_monthly_figures,
            queries.get_income_by_month,
        ):
            first, second = (
                query(sample_connection, plain),
                query(sample_connection, explicit),
            )
            if hasattr(first, "pieces"):
                first, second = first.pieces, second.pieces
            assert first.equals(second)


def test_rent_total_equals_the_rent_bar(sample_connection) -> None:
    """Check: 2026 rent is 13,200.00 and equals the bar."""
    filters = _spending_target_filters(2026, RENT_2026)
    summary = queries.get_spending_summary(sample_connection, filters)
    assert summary.spent_cents == 1_320_000
    chart = queries.get_spending_by_category(sample_connection, Filters.for_year(2026))
    rent_line = chart[chart["category"] == "Rent"]["spent_cents"].iloc[0]
    assert summary.spent_cents == int(rent_line)


@pytest.mark.parametrize("person", ["everyone", "p2"])
def test_every_category_total_equals_its_bar(sample_connection, person: str) -> None:
    """Check: no category of 2025 or 2026 differs from its bar."""
    mismatches = []
    for year in SAMPLE_YEARS:
        chart = queries.get_spending_by_category(
            sample_connection, Filters.for_year(year, person)
        )
        for line in chart.itertuples():
            target = queries.ChartTarget(
                queries.TARGET_SPENDING, category=line.category
            )
            filters = _spending_target_filters(year, target, person)
            summary = queries.get_spending_summary(sample_connection, filters)
            if summary.spent_cents != int(line.spent_cents):
                mismatches.append((year, line.category))
    assert mismatches == []


def test_spending_summary_without_a_target_is_the_sum_of_the_bars(
    sample_connection,
) -> None:
    """Check: no target means every spending row."""
    chart = queries.get_spending_by_category(sample_connection, Filters.for_year(2026))
    summary = queries.get_spending_summary(sample_connection, Filters.for_year(2026))
    assert summary.spent_cents == int(chart["spent_cents"].sum())


def test_spending_summary_refund_lowers_the_total(
    connection, make_typed_account
) -> None:
    """Check: a refund in the category lowers it, still equal to the bar."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -4000, "clothing")
    add(connection, card, FEB, 1500, "clothing")
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="clothing")
    summary = queries.get_spending_summary(
        connection, dataclasses.replace(YEAR, target=target)
    )
    assert summary.spent_cents == 2500
    assert summary.rows == 2
    assert spending(connection)[("USD", "clothing")] == 2500


def test_spending_summary_refunds_that_cancel_everything(
    connection, make_typed_account
) -> None:
    """Check: total 0 but rows > 0, so the page lists rows rather than 'nothing'."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -4000, "clothing")
    add(connection, card, FEB, 4000, "clothing")
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="clothing")
    summary = queries.get_spending_summary(
        connection, dataclasses.replace(YEAR, target=target)
    )
    assert (summary.spent_cents, summary.rows) == (0, 2)


def test_spending_summary_for_one_split_piece(connection, make_typed_account) -> None:
    """Check: only the piece's own share is added."""
    card = make_typed_account("Card", "p1", "credit_card")
    receipt = add(connection, card, JAN, -12000)
    splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-10000, "groceries"), splits.SplitPiece(-2000, "household")],
    )
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="household")
    summary = queries.get_spending_summary(
        connection, dataclasses.replace(YEAR, target=target)
    )
    assert summary.spent_cents == 2000


def test_spending_summary_converts_and_counts_a_missing_rate(
    connection, make_typed_account
) -> None:
    """Check: a EUR row converts at its own date; a row with no rate is counted."""
    card = make_typed_account("Card", "p1", "credit_card")
    store_rates(connection, {("2025-01-10", "USD"): 1_100_000})
    add(connection, card, JAN, -10000, "dining", "EUR")
    add(connection, card, FEB, -10000, "dining", "EUR")
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="dining")
    summary = queries.get_spending_summary(
        connection, dataclasses.replace(YEAR, target=target)
    )
    assert summary.spent_cents == 11000
    assert summary.rows_left_out == 1
    assert summary.rows == 2
    assert spending(connection)[("USD", "dining")] == 11000


def test_spending_summary_when_nothing_matches(connection, make_typed_account) -> None:
    """Check: no rows gives zeros."""
    target = queries.ChartTarget(queries.TARGET_SPENDING, category="nothing")
    summary = queries.get_spending_summary(
        connection, dataclasses.replace(YEAR, target=target)
    )
    assert (summary.spent_cents, summary.rows, summary.rows_left_out) == (0, 0, 0)


def test_every_month_total_equals_its_bar(sample_connection) -> None:
    """Check: spending and income totals of every month equal the bars."""
    mismatches = []
    for year in SAMPLE_YEARS:
        monthly = queries.get_monthly_figures(sample_connection, Filters.for_year(year))
        for line in monthly.itertuples():
            spend_target = queries.ChartTarget(
                queries.TARGET_SPENDING, month=line.month
            )
            spent = queries.get_spending_summary(
                sample_connection, _spending_target_filters(year, spend_target)
            ).spent_cents
            earn_target = queries.ChartTarget(queries.TARGET_INCOME, month=line.month)
            earned = queries.get_money_in_summary(
                sample_connection, _income_target_filters(year, earn_target)
            ).income_cents
            if (spent, earned) != (int(line.spent_cents), int(line.earned_cents)):
                mismatches.append((year, line.month))
    assert mismatches == []


def test_income_months_of_2026(sample_connection) -> None:
    """Check: April, January and February income of 2026."""
    expected = {"2026-04": 1_650_000, "2026-01": 900_000, "2026-02": 942_000}
    for month, cents in expected.items():
        target = queries.ChartTarget(queries.TARGET_INCOME, month=month)
        summary = queries.get_money_in_summary(
            sample_connection, _income_target_filters(2026, target)
        )
        assert summary.income_cents == cents


def test_partial_month_total_equals_the_ranges_bar(sample_connection) -> None:
    """Check: March inside 2026-03-15..2026-06-30 equals that bar."""
    start, end = datetime.date(2026, 3, 15), datetime.date(2026, 6, 30)
    monthly = queries.get_monthly_figures(sample_connection, Filters(start, end))
    march = monthly[monthly["month"] == "2026-03"].iloc[0]
    target = queries.ChartTarget(queries.TARGET_SPENDING, month="2026-03")
    summary = queries.get_spending_summary(
        sample_connection, Filters(start, end, target=target)
    )
    assert summary.spent_cents == int(march["spent_cents"])


def test_april_income_lists_the_tax_refund_but_does_not_count_it(
    sample_connection,
) -> None:
    """Check: the refund is a Money in row, not income."""
    target = queries.ChartTarget(queries.TARGET_INCOME, month="2026-04")
    filters = _income_target_filters(2026, target)
    summary = queries.get_money_in_summary(sample_connection, filters)
    listed = queries.get_transactions(sample_connection, filters)
    assert summary.money_in_rows == len(listed)
    assert (listed["money_in_kind"] == "refund").any()
    assert listed[listed["money_in_kind"] == "income"][
        "reporting_amount_cents"
    ].sum() == (summary.income_cents)


@pytest.mark.parametrize("person", ["everyone", "p2"])
def test_every_income_piece_total_equals_its_piece(
    sample_connection, person: str
) -> None:
    """Check: every piece of the Income chart equals its narrowed total."""
    mismatches = []
    for year in SAMPLE_YEARS:
        data = queries.get_income_by_month(
            sample_connection, Filters.for_year(year, person)
        )
        for piece in data.pieces.itertuples():
            target = queries.ChartTarget(
                queries.TARGET_INCOME,
                month=piece.month,
                person=piece.person,
                source=piece.source,
            )
            filters = dataclasses.replace(
                _income_target_filters(year, target), person=person
            )
            summary = queries.get_money_in_summary(sample_connection, filters)
            if summary.income_cents != int(piece.earned_cents):
                mismatches.append((year, piece.month, piece.person, piece.source))
    assert mismatches == []


def test_income_piece_rules(connection, make_typed_account) -> None:
    """Check: sale, salary, p1+p2 and uncategorized pieces count the right rows."""
    checking = make_typed_account("Checking", "p1", "checking")
    joint = make_typed_account("Joint", "p1+p2", "checking")
    sale = add(connection, checking, JAN, 70000, "salary")
    items.link_transaction(
        connection, sale, items.add_item(connection, "Bike"), items.SALE
    )
    add(connection, checking, JAN, 300000, "salary")
    add(connection, checking, JAN, 1000)
    add(connection, joint, JAN, 5000, "salary")
    refund = add(connection, checking, JAN, 800, "salary")
    records.set_money_in_kind(connection, refund, "refund")

    def total(person: str, source: str) -> queries.MoneyInSummary:
        target = queries.ChartTarget(
            queries.TARGET_INCOME, month="2025-01", person=person, source=source
        )
        return queries.get_money_in_summary(
            connection, _income_target_filters(2025, target)
        )

    assert total("p1", queries.RESALE_PROCEEDS_SOURCE).income_cents == 70000
    salary = total("p1", "salary")
    assert salary.income_cents == 300000
    # The refund is listed in Money in but adds nothing to the piece.
    assert salary.money_in_rows == 2
    assert total("p1+p2", "salary").income_cents == 5000
    assert total("p1", "uncategorized").income_cents == 1000


def test_edit_that_moves_a_row_out_of_the_view(sample_connection) -> None:
    """Check: a rent row saved as utilities leaves the rent view."""
    filters = _spending_target_filters(2026, RENT_2026)
    listed = queries.get_transactions(sample_connection, filters)
    row = listed.iloc[0]
    before = queries.get_spending_summary(sample_connection, filters)
    rent_before = queries.get_spending_by_category(
        sample_connection, Filters.for_year(2026)
    ).set_index("category")["spent_cents"]
    raw_before = sample_connection.execute(
        "SELECT * FROM transactions WHERE transaction_id = ?",
        (int(row["transaction_id"]),),
    ).fetchone()

    records.save_correction(
        sample_connection, int(row["transaction_id"]), None, "category", "Utilities"
    )

    after = queries.get_spending_summary(sample_connection, filters)
    assert len(queries.get_transactions(sample_connection, filters)) == len(listed) - 1
    assert before.spent_cents - after.spent_cents == -int(row["reporting_amount_cents"])
    rent_after = queries.get_spending_by_category(
        sample_connection, Filters.for_year(2026)
    ).set_index("category")["spent_cents"]
    moved = int(rent_before["Rent"]) - int(rent_after["Rent"])
    assert moved == before.spent_cents - after.spent_cents
    assert int(rent_after["Utilities"]) - int(rent_before["Utilities"]) == moved
    raw_after = sample_connection.execute(
        "SELECT * FROM transactions WHERE transaction_id = ?",
        (int(row["transaction_id"]),),
    ).fetchone()
    assert tuple(raw_before) == tuple(raw_after)


# --- People points: each total equals its step on the "paid so far" chart -----


def _people_filters(
    year: int, person_clicked: str, month: str, filter_person: str = "everyone"
) -> Filters:
    """Helper: whole-year filters carrying a People point's target (Show All)."""
    target = queries.ChartTarget(
        queries.TARGET_SPENDING, month=month, counted_person=person_clicked
    )
    return _spending_target_filters(year, target, filter_person)


def test_march_2026_points_match_the_sample_chart(sample_connection) -> None:
    """Check: p1 paid 2,820.00 and p2 790.00 in March; together the 3,610.00 bar."""
    p1_summary = queries.get_spending_summary(
        sample_connection, _people_filters(2026, "p1", "2026-03")
    )
    p2_summary = queries.get_spending_summary(
        sample_connection, _people_filters(2026, "p2", "2026-03")
    )
    assert p1_summary.spent_cents == 282_000
    assert p2_summary.spent_cents == 79_000
    assert p1_summary.spent_cents + p2_summary.spent_cents == 361_000

    monthly = queries.get_monthly_figures(sample_connection, Filters.for_year(2026))
    march_bar = monthly[monthly["month"] == "2026-03"]["spent_cents"].iloc[0]
    assert p1_summary.spent_cents + p2_summary.spent_cents == int(march_bar)


def test_a_flat_month_has_no_rows(sample_connection) -> None:
    """Check: a month where p1 paid nothing lists nothing and totals zero."""
    summary = queries.get_spending_summary(
        sample_connection, _people_filters(2026, "p1", "2026-07")
    )
    assert (summary.rows, summary.spent_cents) == (0, 0)


@pytest.mark.parametrize("filter_person", ["everyone", "p2"])
def test_every_people_point_equals_its_chart_step(
    sample_connection, filter_person: str
) -> None:
    """Check: no point of 2025 or 2026 differs from `paid_cents`."""
    mismatches = []
    for year in SAMPLE_YEARS:
        chart = queries.get_who_paid(sample_connection, Filters.for_year(year))
        for person in IDS:
            for month in chart.months:
                filters = _people_filters(year, person, month, filter_person)
                summary = queries.get_spending_summary(sample_connection, filters)
                if summary.spent_cents != chart.cents[person][month]:
                    mismatches.append((year, person, month))
    assert mismatches == []


def test_no_people_list_holds_a_transfer_or_income_row(sample_connection) -> None:
    """Check: every listed row is spending (money out or a refund)."""
    for person in ("p1", "p2"):
        for month in ("2026-01", "2026-03", "2026-04"):
            listed = queries.get_transactions(
                sample_connection, _people_filters(2026, person, month)
            )
            assert "transfer" not in set(listed["category"])
            income_rows = listed[
                (listed["amount_cents"] > 0) & (listed["money_in_kind"] == "income")
            ]
            assert income_rows.empty


# --- Map bubbles: net totals, place names, and bubble reconciliation -----------

LEVELS = ("city", "country")


def _place_id(connection: sqlite3.Connection, name: str) -> int:
    """Helper: the id of the sample's place with this name."""
    row = connection.execute(
        "SELECT place_id FROM places WHERE name = ?", (name,)
    ).fetchone()
    return int(row["place_id"])


def _bubble_filters(
    kind: str,
    place_id: int,
    level: str,
    year: int = 2025,
    person: str = "everyone",
) -> Filters:
    """Helper: whole-year filters carrying a Map bubble's target (Show All)."""
    target = queries.ChartTarget(kind, place_id=place_id, level=level)
    return dataclasses.replace(Filters.for_year(year, person), target=target)


def test_net_summary_adds_spending_and_income_with_the_right_signs(
    connection, make_typed_account
) -> None:
    """Check: net is spending minus income; refunds lower spending."""
    from test_map_queries import add_row, add_stay, build_world, day

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 31))
    add_row(connection, ids["k_check"], day(3, 5), -10001, "misc")
    # Money in on a credit card is a refund by default; elsewhere it is income.
    add_row(connection, ids["k_credit"], day(3, 6), 2501, "misc")
    add_row(connection, ids["k_check"], day(3, 7), 50000, "salary")

    target = queries.ChartTarget(
        queries.TARGET_NET, place_id=ids["alpha"], level="city"
    )
    filters = Filters(day(3, 1), day(3, 31), target=target)
    summary = queries.get_net_summary(connection, filters)

    assert summary.currency == "USD"
    assert summary.spent_cents == 7500
    assert summary.income_cents == 50000
    assert summary.net_cents == 7500 - 50000
    assert (summary.rows, summary.rows_left_out) == (3, 0)


def test_net_summary_counts_a_no_rate_row_but_adds_no_money_for_it(
    connection,
) -> None:
    """Check: the row is in `rows` and `rows_left_out`, and in no sum."""
    from test_map_queries import add_row, add_stay, build_world, day

    ids = build_world(connection)
    nzd_account = records.add_account(
        connection, "K NZ", "Test Bank", "p1", "NZD", account_type="checking"
    )
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 31))
    add_row(connection, ids["k_check"], day(3, 5), -4000, "misc")
    add_row(connection, nzd_account, day(3, 6), -9999, "misc", "NZD")

    target = queries.ChartTarget(
        queries.TARGET_NET, place_id=ids["alpha"], level="city"
    )
    summary = queries.get_net_summary(
        connection, Filters(day(3, 1), day(3, 31), target=target)
    )
    assert (summary.spent_cents, summary.income_cents) == (4000, 0)
    assert (summary.rows, summary.rows_left_out) == (2, 1)


def test_net_summary_of_an_empty_list_is_all_zeros(connection) -> None:
    """Check: nothing matches gives zeros, not an error."""
    target = queries.ChartTarget(queries.TARGET_NET, place_id=99, level="city")
    filters = dataclasses.replace(Filters.for_year(2025), target=target)
    summary = queries.get_net_summary(connection, filters)
    assert summary == queries.NetSummary("USD", 0, 0, 0, 0, 0)


def test_get_place_name_gives_the_name_or_none(sample_connection) -> None:
    """Check: a real id gives its name; a missing id gives None."""
    portland = _place_id(sample_connection, "Portland")
    assert queries.get_place_name(sample_connection, portland) == "Portland"
    assert queries.get_place_name(sample_connection, 99_999) is None


def test_portland_2025_on_the_sample(sample_connection) -> None:
    """Check: spend 23,320.00 (p2's share 5,950.00); net view -25,955.00 net gain."""
    portland = _place_id(sample_connection, "Portland")
    spend = queries.get_spending_summary(
        sample_connection, _bubble_filters("spending", portland, "city")
    )
    assert spend.spent_cents == 2_332_000
    mine = queries.get_spending_summary(
        sample_connection, _bubble_filters("spending", portland, "city", person="p2")
    )
    assert mine.spent_cents == 595_000

    net = queries.get_net_summary(
        sample_connection, _bubble_filters("net", portland, "city")
    )
    assert net.net_cents == -2_595_500
    assert net.spent_cents == 3_232_000
    assert net.income_cents == 5_827_500


def test_new_zealand_2025_on_the_sample(sample_connection) -> None:
    """Check: Queenstown and the country keep their no-rate rows out of the sums."""
    queenstown = _place_id(sample_connection, "Queenstown")
    new_zealand = _place_id(sample_connection, "New Zealand")

    town = queries.get_spending_summary(
        sample_connection, _bubble_filters("spending", queenstown, "city")
    )
    assert (town.spent_cents, town.rows_left_out) == (238_000, 1)

    country = queries.get_spending_summary(
        sample_connection, _bubble_filters("spending", new_zealand, "country")
    )
    assert (country.spent_cents, country.rows_left_out) == (317_000, 2)
    net = queries.get_net_summary(
        sample_connection, _bubble_filters("net", new_zealand, "country")
    )
    assert net.net_cents == -103_000


def test_a_year_with_only_flights_and_omitted_rows_lists_nothing(
    sample_connection,
) -> None:
    """Check: p1's 2024 Portland bubble has no counted rows."""
    portland = _place_id(sample_connection, "Portland")
    summary = queries.get_spending_summary(
        sample_connection, _bubble_filters("spending", portland, "city", 2024, "p1")
    )
    assert summary.rows == 0


@pytest.mark.parametrize("person", ["everyone", "p1", "p2"])
@pytest.mark.parametrize("level", LEVELS)
def test_every_2025_bubble_equals_its_list_in_both_views(
    sample_connection, level: str, person: str
) -> None:
    """Check: each bubble's figures equal the totals of its own list."""
    from datetime import date

    data = queries.get_map_data(
        sample_connection,
        Filters.for_year(2025, person),
        level,
        today=date(2026, 10, 30),
    )
    assert not data.bubbles.empty

    mismatches = []
    for bubble_row in data.bubbles.itertuples():
        place_id = int(bubble_row.place_id)
        spend = queries.get_spending_summary(
            sample_connection,
            _bubble_filters("spending", place_id, level, 2025, person),
        )
        net = queries.get_net_summary(
            sample_connection, _bubble_filters("net", place_id, level, 2025, person)
        )
        shown = (
            int(bubble_row.spend_cents),
            int(bubble_row.net_cents),
            int(bubble_row.gross_spend_cents),
            int(bubble_row.income_cents),
        )
        listed = (spend.spent_cents, net.net_cents, net.spent_cents, net.income_cents)
        if shown != listed:
            mismatches.append((bubble_row.place_name, shown, listed))
    assert mismatches == []


@pytest.mark.parametrize("level", LEVELS)
def test_bubble_lists_never_hold_what_the_map_leaves_out(
    sample_connection, level: str
) -> None:
    """Check: no transfer, flight, omitted, never or no-place row is listed."""
    from datetime import date

    modes = queries._read_map_modes(sample_connection)
    data = queries.get_map_data(
        sample_connection, Filters.for_year(2025), level, today=date(2026, 10, 30)
    )
    for bubble_row in data.bubbles.itertuples():
        for kind in ("spending", "net"):
            filters = _bubble_filters(kind, int(bubble_row.place_id), level)
            listed = queries.get_transactions(sample_connection, filters)
            assert "transfer" not in set(listed["category"])
            assert listed["place_id"].notna().all()
            assert listed["flight_id"].isna().all()
            assert not (listed["omit_from_map"] == 1).any()
            assert (
                not listed["category"]
                .map(lambda category: modes.get(category) == "never")
                .any()
            )
            if kind == "spending":
                net_only = listed["category"].map(
                    lambda category: modes.get(category) == "net_only"
                )
                assert not net_only.any()


# --- Editing a row from a People or Map list moves the figures with it ---------


def test_omitting_a_row_in_a_bubble_list_lowers_the_list_and_the_bubble(
    connection,
) -> None:
    """Check: the omitted row leaves the list and the bubble by its amount."""
    from datetime import date

    from test_map_queries import add_row, add_stay, build_world, day

    from finance import map_corrections

    ids = build_world(connection)
    add_stay(connection, ids["alpha"], "p1", day(3, 1), day(3, 31))
    keep = add_row(connection, ids["k_check"], day(3, 5), -10001, "misc")
    omit = add_row(connection, ids["k_check"], day(3, 6), -2503, "misc")
    march = Filters(day(3, 1), day(3, 31))
    target = queries.ChartTarget(
        queries.TARGET_SPENDING, place_id=ids["alpha"], level="city"
    )
    narrowed = dataclasses.replace(march, target=target)

    def bubble_spend() -> int:
        data = queries.get_map_data(connection, march, today=date(2026, 3, 31))
        return int(data.bubbles.set_index("place_name")["spend_cents"]["Alpha"])

    raw_before = connection.execute(
        "SELECT * FROM transactions WHERE transaction_id = ?", (omit,)
    ).fetchone()
    before_total = queries.get_spending_summary(connection, narrowed).spent_cents
    before_bubble = bubble_spend()
    assert before_total == before_bubble == 12504

    map_corrections.set_no_location(connection, omit, None)

    listed = queries.get_transactions(connection, narrowed)
    assert [int(value) for value in listed["transaction_id"]] == [keep]
    after_total = queries.get_spending_summary(connection, narrowed).spent_cents
    assert before_total - after_total == 2503
    assert before_bubble - bubble_spend() == 2503
    raw_after = connection.execute(
        "SELECT * FROM transactions WHERE transaction_id = ?", (omit,)
    ).fetchone()
    assert tuple(raw_before) == tuple(raw_after)


def test_changing_who_funded_a_row_moves_it_between_peoples_lists(
    connection, make_typed_account
) -> None:
    """Check: the row changes list and both points change by its amount."""
    card = make_typed_account("K Card", "p1", "credit_card")
    row = add(connection, card, JAN, -6001, "dining")
    add(connection, card, JAN, -999, "dining")
    january = Filters(datetime.date(2025, 1, 1), datetime.date(2025, 1, 31))

    def list_for(person: str) -> set[int]:
        target = queries.ChartTarget(
            queries.TARGET_SPENDING, month="2025-01", counted_person=person
        )
        listed = queries.get_transactions(
            connection, dataclasses.replace(january, target=target)
        )
        return {int(value) for value in listed["transaction_id"]}

    def paid(person: str) -> int:
        return queries.get_who_paid(connection, january).cents[person]["2025-01"]

    assert row in list_for("p1")
    assert row not in list_for("p2")
    p1_before, p2_before = paid("p1"), paid("p2")

    # The same save the grid makes when someone changes the "Funded by" cell.
    records.save_correction(connection, row, None, "funded_by", "p2")

    assert row in list_for("p2")
    assert row not in list_for("p1")
    assert p1_before - paid("p1") == 6001
    assert paid("p2") - p2_before == 6001


def test_a_bank_row_paired_with_a_brokerage_row_names_its_partner(
    connection: sqlite3.Connection,
) -> None:
    """Check: the partner's date and account fill in; bank pairs unchanged."""
    from app.components.transactions_grid import transfer_label

    checking = records.add_account(
        connection, "K Checking", "Test Bank", "p1", "USD", account_type="checking"
    )
    savings = records.add_account(
        connection, "K Savings", "Test Bank", "p1", "USD", account_type="savings"
    )
    brokerage = records.add_account(
        connection,
        "K Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )
    to_brokerage = add(connection, checking, JAN, -600000)
    bank_out = add(connection, checking, MAR, -1500)
    bank_in = add(connection, savings, MAR, 1500)
    add_brokerage_row(connection, brokerage, "2025-01-12", "Funds Received", 600000)
    transfers.detect_transfers(connection)

    frame = queries.get_transactions(connection, YEAR).set_index("transaction_id")

    # The brokerage partner is named, but its id (a bank row id) stays empty.
    row = frame.loc[to_brokerage].to_dict()
    assert row["category"] == "transfer"
    assert pd.isna(row["transfer_partner_id"])
    assert row["partner_txn_date"] == "2025-01-12"
    assert row["partner_account_name"] == "K Brokerage"
    assert transfer_label(row) == "2025-01-12 \u00b7 K Brokerage (found automatically)"

    # A bank-to-bank pair is read exactly as before.
    other = frame.loc[bank_out].to_dict()
    assert other["transfer_partner_id"] == bank_in
    assert other["partner_account_name"] == "K Savings"

    # The Transactions rows of a single row, read after an edit, are named too.
    one = queries.get_effective_row(connection, to_brokerage, None)
    assert one["partner_account_name"][0] == "K Brokerage"


def test_sample_2026_grand_totals_are_unchanged(sample_connection) -> None:
    """Check: the sample's 2026 spending and income match the baseline."""
    filters = Filters.for_year(2026)
    spent = queries.get_spending_by_category(sample_connection, filters)
    earned = queries.get_income_by_source(sample_connection, filters)
    assert int(spent["spent_cents"].sum()) == SAMPLE_2026_SPENDING_CENTS_BEFORE_GROUPS
    assert int(earned["earned_cents"].sum()) == SAMPLE_2026_INCOME_CENTS_BEFORE_GROUPS


# --- Groups and categories add up the same -------------------------------------


def spending_by_group(connection, filters: Filters = YEAR) -> dict:
    """Helper: spending as {(currency, group): cents}."""
    frame = queries.get_spending_by_group(connection, filters)
    return {
        (r.currency, r.category_group): int(r.spent_cents) for r in frame.itertuples()
    }


def test_the_sample_group_total_equals_the_category_total(sample_connection) -> None:
    """Check: same grand total at both levels, equal to the baseline."""
    filters = Filters.for_year(2026)
    by_category = queries.get_spending_by_category(sample_connection, filters)
    by_group = queries.get_spending_by_group(sample_connection, filters)
    assert int(by_group["spent_cents"].sum()) == int(by_category["spent_cents"].sum())
    assert int(by_group["spent_cents"].sum()) == (
        SAMPLE_2026_SPENDING_CENTS_BEFORE_GROUPS
    )


def test_each_sample_group_is_the_sum_of_its_categories(sample_connection) -> None:
    """Check: a group's figure is its categories' figures added up."""
    filters = Filters.for_year(2025)
    categories_frame = queries.get_spending_by_category(sample_connection, filters)
    group_of = dict(
        sample_connection.execute("SELECT name, group_name FROM categories").fetchall()
    )
    expected: dict[str, int] = {}
    for line in categories_frame.itertuples():
        group = group_of.get(line.category, "No group")
        expected[group] = expected.get(group, 0) + int(line.spent_cents)
    found = spending_by_group(sample_connection, filters)
    assert {group: cents for (_, group), cents in found.items()} == expected


def test_groups_use_the_same_spending_rules(connection, make_typed_account) -> None:
    """Check: transfers are out, refunds lower their group, at group level too."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -4000, "groceries")
    add(connection, card, FEB, 1000, "groceries")
    add(connection, card, JAN, -2500, "gifts")
    add(connection, card, JAN, -9999, "transfer")
    assert spending_by_group(connection) == {
        ("USD", "Test food"): 3000,
        ("USD", "Test things"): 2500,
    }
    assert (
        queries.get_spending_by_group(connection, YEAR).iloc[0]["spent_cents"] == 3000
    )


def test_an_old_unlisted_name_counts_under_no_group(connection, make_typed_account):
    """Check: a name outside the list is spending under `No group`, not lost."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -700, "long-gone")
    add(connection, card, JAN, -300, "groceries")
    figures = spending_by_group(connection)
    assert figures == {("USD", "No group"): 700, ("USD", "Test food"): 300}
    assert sum(figures.values()) == 1000


def test_rows_left_out_match_at_both_levels(connection, make_typed_account) -> None:
    """Check: a row with no exchange rate is left out of both levels alike."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -700, "groceries", "NZD")
    by_category = queries.get_spending_by_category(connection, YEAR)
    by_group = queries.get_spending_by_group(connection, YEAR)
    assert int(by_group["rows_left_out"].sum()) == int(
        by_category["rows_left_out"].sum()
    )
    assert int(by_group["rows_left_out"].sum()) == 1


def test_the_group_frame_has_its_columns_even_when_empty(connection) -> None:
    """Check: no spending still gives the four documented columns."""
    frame = queries.get_spending_by_group(connection, YEAR)
    assert list(frame.columns) == [
        "currency",
        "category_group",
        "spent_cents",
        "rows_left_out",
    ]
    assert frame.empty


def test_shop_memory_never_changes_amounts_counts_or_income(
    connection, make_typed_account
) -> None:
    """Check: a remembered category changes no amount, count, or income.

    It only changes which category a row counts in: the row's whole amount moves
    from uncategorized to that category, so the grand total per currency is
    identical. A remembered refund stays a refund and adds nothing to income.
    """
    card = make_typed_account("Card", "p1", "credit_card")
    spend_one = add(connection, card, JAN, -1250)
    spend_two = add(connection, card, FEB, -999)
    add(connection, card, MAR, -5001)
    refund = add(connection, card, MAR, 700)

    def snapshot() -> tuple:
        frame = connection.execute(
            "SELECT transaction_id, amount_cents, currency, money_in_kind"
            " FROM v_effective_transactions ORDER BY transaction_id"
        ).fetchall()
        return tuple(tuple(row) for row in frame), income(connection)

    before = snapshot()
    total_before = sum(spending(connection).values())
    assert before[1] == {}

    insert_remembered(connection, spend_one, "dining")
    insert_remembered(connection, spend_two, "groceries")
    insert_remembered(connection, refund, "dining")

    assert snapshot() == before
    # The refund is still a refund, and now lowers spending in its category.
    refund_row = connection.execute(
        "SELECT money_in_kind, category FROM v_effective_transactions"
        " WHERE transaction_id = ?",
        (refund,),
    ).fetchone()
    assert tuple(refund_row) == ("refund", "dining")
    spent = spending(connection)
    assert spent[("USD", "dining")] == 1250 - 700
    assert spent[("USD", "groceries")] == 999
    # The row nothing decided stays in `uncategorized`, counted only there.
    assert spent[("USD", "uncategorized")] == 5001
    assert sum(spent.values()) == total_before


# --- A Refunds & Rewards deposit is not income ----------------------------------


def test_refunds_and_rewards_deposit_lowers_spending_and_is_no_income(
    connection, make_typed_account
) -> None:
    """The deposit is a refund: no income, and spending drops by it.

    The same cents are left out of income and reduce the category's spending, so
    nothing is counted twice and nothing is lost.
    """
    checking = make_typed_account("Checking", "p1", "checking")
    add(connection, checking, JAN, -10000, "Refunds & Rewards")
    add(connection, checking, FEB, 2500, "Refunds & Rewards")
    add(connection, checking, FEB, 300000, "salary")

    assert income(connection) == {("USD", "salary"): 300000}
    assert spending(connection) == {("USD", "Refunds & Rewards"): 7500}


# --- One category, itself and as an extra -----------------------------------------

TODAY = datetime.date(2025, 6, 30)


def give_extras(connection, row_id: int, names: list[str], split_id=None) -> None:
    """Helper: set a row's extras by hand; its main category stays."""
    shown = queries.get_effective_row(connection, row_id, split_id).iloc[0]
    extra_categories.save_categories(
        connection, row_id, split_id, shown["category"], names, keep_primary=True
    )


def test_a_categorys_two_amounts_stay_apart(connection, make_typed_account) -> None:
    """Check: spending, refunds, pieces and money in, never added."""
    card = make_typed_account("Card", "p1", "credit_card")
    add(connection, card, JAN, -1299, "misc")
    add(connection, card, JAN, -5000, "food")
    for cents, kind in ((-10001, None), (300, "refund"), (50, "income")):
        row_id = add(connection, card, FEB, cents, "food")
        if kind is not None:
            records.save_correction(connection, row_id, None, "money_in_kind", kind)
        give_extras(connection, row_id, ["misc"])
    receipt = add(connection, card, MAR, -1001)
    splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-501, "x"), splits.SplitPiece(-500, "y")],
    )
    piece = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE amount_cents = -501"
    ).fetchone()["split_id"]
    give_extras(connection, receipt, ["misc"], piece)

    before = spending(connection)
    amounts = queries.get_category_amounts(connection, "misc", TODAY)

    assert amounts.spent_cents == before["USD", "misc"] == 1299
    assert amounts.extra_spent_cents == 10001 + 501 - 300
    assert (amounts.earned_cents, amounts.extra_earned_cents) == (0, 50)
    assert amounts.rows_left_out == 0
    assert amounts.has_extra_rows and amounts.currency == "USD"
    assert spending(connection) == before


def test_a_category_that_is_nobodys_extra(connection, make_typed_account) -> None:
    """Check: a category that is nobody's extra."""
    card = make_typed_account("Card", "p1", "credit_card")
    give_extras(connection, add(connection, card, JAN, -5000, "food"), ["misc"])
    amounts = queries.get_category_amounts(connection, "food", TODAY)
    assert (amounts.spent_cents, amounts.has_extra_rows) == (5000, False)


def test_only_the_last_twelve_months_count(connection, make_typed_account) -> None:
    """Check: from the day after the same day last year to today."""
    card = make_typed_account("Card", "p1", "credit_card")
    for when, cents in (
        (datetime.date(2024, 6, 30), -1),
        (datetime.date(2024, 7, 1), -20),
        (TODAY, -300),
        (datetime.date(2025, 7, 1), -4000),
    ):
        give_extras(connection, add(connection, card, when, cents, "food"), ["misc"])
    amounts = queries.get_category_amounts(connection, "misc", TODAY)
    assert amounts.extra_spent_cents == 320
    leap_day = datetime.date(2024, 2, 29)
    assert queries.get_category_amounts(connection, "misc", leap_day).spent_cents == 0


def test_euros_convert_and_missing_rates_are_counted(
    connection, make_typed_account
) -> None:
    """Check: the edge case, money with no rate is left out and said so."""
    card = make_typed_account("Card", "p2", "credit_card")
    store_rates(connection, {(JAN.isoformat(), "USD"): 1_100_000})
    give_extras(connection, add(connection, card, JAN, -1000, "food", "EUR"), ["misc"])
    give_extras(connection, add(connection, card, JAN, -999, "food", "NZD"), ["misc"])
    add(connection, card, JAN, -888, "misc", "NZD")
    amounts = queries.get_category_amounts(connection, "misc", TODAY)
    assert (amounts.extra_spent_cents, amounts.rows_left_out) == (1100, 2)


# --- A linked refund counts where its purchase counts -----------------------------

BOTH_YEARS = Filters(datetime.date(2025, 1, 1), datetime.date(2026, 12, 31))
LATE = datetime.date(2026, 11, 5)


def household_with_refunds(
    connection: sqlite3.Connection, make_account, linked: bool
) -> None:
    """Helper: purchases of March 2025 with refunds, one whole and one in pieces.

    With `linked` the refunds arrive in November 2026, on other accounts and with
    other categories, and are then linked. Without it, the same money is written down
    as it should count: on the purchase's day, with its category and people. So every
    figure of the two households must be the same.
    """
    p1_card = make_account("K Card", "p1", "credit_card")
    p2_card = make_account("L Card", "p2", "credit_card")
    checking = make_account("Checking", "p1", "checking")
    add(connection, checking, JAN, 300000, "salary")
    add(connection, checking, LATE, 250000, "salary")
    add(connection, p2_card, LATE, -900, "dining")

    shoes = add(connection, p1_card, MAR, -12000, "shopping")
    records.save_correction(connection, shoes, None, "funded_by", "p2")
    store_mark(connection, shoes, None, "personal")
    lamp = add(connection, p2_card, MAR, -5000, "household")
    if linked:
        refund = add(connection, checking, LATE, 4001, "misc")
        raw_refund_link(connection, (refund, None), (shoes, None))
        # One payment back for two purchases, and a bit that belongs to neither.
        both = add(connection, p2_card, LATE, 3000)
        parts = [(1500, "gifts"), (1000, "gifts"), (500, "misc")]
        pieces = [splits.SplitPiece(cents, category) for cents, category in parts]
        first, second, _ = splits.split_transaction(connection, both, pieces)
        raw_refund_link(connection, (both, first), (shoes, None))
        raw_refund_link(connection, (both, second), (lamp, None))
        return

    for cents in (4001, 1500):
        row = add(connection, p1_card, MAR, cents, "shopping")
        records.save_correction(connection, row, None, "funded_by", "p2")
        store_mark(connection, row, None, "personal")
    add(connection, p2_card, MAR, 1000, "household")
    add(connection, p2_card, LATE, 500, "misc")


def every_figure(connection: sqlite3.Connection, filters: Filters) -> dict[str, str]:
    """Helper: every public total and chart, as text, by the function's name.

    Without the refunds that count as money sent: they are about a link
    itself, and the household it is compared with has none. The test below has them.
    """
    figures = {}
    for read in (
        queries.get_spending_by_category,
        queries.get_spending_by_group,
        queries.get_income_by_source,
        queries.get_monthly_figures,
        queries.get_uncategorized_income,
    ):
        figures[read.__name__] = read(connection, filters).to_csv()
    figures["person totals"] = queries.get_person_totals(
        connection, filters, with_refunds_sent=False
    ).to_csv()
    figures["streams"] = str(queries.get_money_streams(connection, filters))
    figures["who paid"] = str(
        queries.get_who_paid(connection, filters, with_refunds_sent=False)
    )
    income = queries.get_income_by_month(connection, filters)
    figures["income by month"] = f"{income.months} {income.pieces.to_csv()}"
    figures["money in"] = str(
        queries.get_money_in_summary(connection, filters).income_cents
    )
    figures["saving"] = queries.get_saving_history(
        connection, filters.person, "USD", today=datetime.date(2026, 12, 23)
    ).to_csv()
    for month in ("2025-03", "2026-11"):
        target = ChartTarget("spending", month=month)
        narrowed = dataclasses.replace(filters, target=target)
        summary = queries.get_spending_summary(connection, narrowed)
        figures[f"clicked {month}"] = str(summary)
    return figures


@pytest.mark.parametrize("person", ["everyone", "p1", "p2"])
@pytest.mark.parametrize("filters", [YEAR, Filters.for_year(2026), BOTH_YEARS])
def test_every_figure_counts_a_linked_refund_at_its_purchase(
    connection, make_typed_account, tmp_path, person, filters
) -> None:
    """Check: across a year's end, for whole refunds and pieces of one."""
    household_with_refunds(connection, make_typed_account, linked=True)
    expected = db.connect(tmp_path / "expected.db")
    db.create_schema(expected)
    start_people(expected)
    seed_test_categories(expected)

    def account_there(name: str, owner: str, account_type: str) -> int:
        """Helper: the same account in the second household."""
        return records.add_account(
            expected, name, "Test Bank", owner, "USD", account_type=account_type
        )

    household_with_refunds(expected, account_there, linked=False)
    filters = dataclasses.replace(filters, person=person)

    assert every_figure(connection, filters) == every_figure(expected, filters)
    expected.close()


def test_a_refund_on_the_others_account_moves_only_who_paid(
    connection, make_typed_account
) -> None:
    """Check: 40.01 of p2's shoes came to p1 in November 2026.

    So p2's November is 40.01 higher and p1's as much lower. No other month changes.
    """
    household_with_refunds(connection, make_typed_account, linked=True)
    before = queries.get_who_paid(connection, BOTH_YEARS, with_refunds_sent=False)
    after = queries.get_who_paid(connection, BOTH_YEARS)
    changes = {
        (person, month): after.cents[person][month] - before.cents[person][month]
        for person in ("p1", "p2")
        for month in after.months
        if after.cents[person][month] != before.cents[person][month]
    }
    assert changes == {("p1", "2026-11"): -4001, ("p2", "2026-11"): 4001}
    totals = queries.get_person_totals(connection, BOTH_YEARS)
    assert list(totals["paid_cents"]) == [-4001, 14900]


def test_a_clicked_bar_lists_exactly_its_rows(connection, make_typed_account) -> None:
    """Check: the November refunds are in March's list, with their own date."""
    household_with_refunds(connection, make_typed_account, linked=True)
    march = dataclasses.replace(YEAR, target=ChartTarget("spending", month="2025-03"))
    listed = queries.get_transactions(connection, march)

    assert sorted(listed["amount_cents"]) == [-12000, -5000, 1000, 1500, 4001]
    assert list(listed["txn_date"].unique()) == ["2025-03-10", "2026-11-05"]
    summary = queries.get_spending_summary(connection, march)
    assert summary.spent_cents == -listed["reporting_amount_cents"].sum() == 10499
    monthly = queries.get_monthly_figures(connection, YEAR)
    assert monthly["spent_cents"][2] == 10499


def test_a_plain_list_goes_by_real_dates(connection, make_typed_account) -> None:
    """Check: without a clicked chart each year lists its own bank rows."""
    household_with_refunds(connection, make_typed_account, linked=True)

    in_2025 = queries.get_transactions(connection, YEAR)
    in_2026 = queries.get_transactions(connection, Filters.for_year(2026))
    assert sorted(in_2025["amount_cents"]) == [-12000, -5000, 300000]
    assert sorted(in_2026["amount_cents"]) == [-900, 500, 1000, 1500, 4001, 250000]


def test_a_refund_in_pieces_still_converts_to_the_whole(
    connection, make_typed_account
) -> None:
    """Check: pieces that count in two years share one converted total."""
    # Two euro cards. 1.10 dollars to the euro when bought, 1.25 when it came back.
    card = make_typed_account("Euro Card", "p2", "credit_card", "EUR")
    store_rates(
        connection, {("2025-03-10", "USD"): 1_100_000, ("2026-11-05", "USD"): 1_250_000}
    )
    bought = add(connection, card, MAR, -9000, "household", "EUR")
    back = add(connection, card, LATE, 1001, None, "EUR")
    pieces = [splits.SplitPiece(334), splits.SplitPiece(333), splits.SplitPiece(334)]
    first, _, _ = splits.split_transaction(connection, back, pieces)
    raw_refund_link(connection, (back, first), (bought, None))

    # 10.01 EUR is 12.51 USD (1251.25 cents): shares 417.4, 416.2, 417.4.
    # The one cent left over goes to the first piece.
    march = queries.get_monthly_figures(connection, YEAR)["spent_cents"][2]
    later = queries.get_monthly_figures(connection, Filters.for_year(2026))
    assert march == 9900 - 418
    assert later["spent_cents"].sum() == -(1251 - 418)
