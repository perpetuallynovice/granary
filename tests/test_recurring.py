"""Tests for finding monthly charges (invented data only).

The first half tests the pure functions (no database). The second half tests
reading candidate charges and storing the findings.
"""

import datetime
import sqlite3

import pytest
from conftest import (
    CARD_ONE_WORD,
    CARD_ONE_WORD_OTHER_TOWN,
    ELV_LONG,
    ORDINARY_ROW,
    PAYPAL_NO_SHOP,
    PAYPAL_WITH_SHOP,
)

from finance import (
    category_jobs,
    db,
    records,
    recurring,
    rules,
    splits,
    transfers,
)
from finance.recurring import Charge

FIRST_DAY = datetime.date(2025, 1, 5)


def make_charge(
    transaction_id: int,
    when: datetime.date,
    cents: int,
    description: str = "SAMPLE STREAM",
    account_id: int = 1,
    currency: str = "USD",
) -> Charge:
    """Helper: one invented money-out charge (the amount is given positive)."""
    return Charge(
        transaction_id=transaction_id,
        account_id=account_id,
        txn_date=when,
        amount_cents=-cents,
        currency=currency,
        description=description,
    )


def monthly_charges(
    cents_list: list[int],
    first_id: int = 1,
    gaps: list[int] | None = None,
    **keywords: object,
) -> list[Charge]:
    """Helper: charges roughly a month apart (or by the given day gaps)."""
    gap_days = gaps if gaps is not None else [30] * (len(cents_list) - 1)
    when = FIRST_DAY
    charges = []
    for index, cents in enumerate(cents_list):
        if index > 0:
            when = when + datetime.timedelta(days=gap_days[index - 1])
        charges.append(make_charge(first_id + index, when, cents, **keywords))
    return charges


# --- merchant_key -------------------------------------------------------------


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("SAMPLE MOBILE AND INTERNET", "SAMPLE MOBILE"),
        ("sample mobile", "SAMPLE MOBILE"),
        ("SQ *CORNER CAFE", "CORNER CAFE"),
        ("TST* PIZZA PLACE 12", "PIZZA PLACE"),
        ("SP *SOME SHOP", "SOME SHOP"),
        ("PY *PARK METER", "PARK METER"),
        ("PAYPAL *STREAMCO 4029", "STREAMCO"),
        ("DD *RIDES", "RIDES"),
        ("IC *GROCERY RUN", "GROCERY RUN"),
        ("STREAMCO*1234ABC", "STREAMCO"),
        ("STREAMCO 1234", "STREAMCO"),
        ("ÖBB TICKET 99", "ÖBB TICKET"),
        ("  Fit-Gym  Club ", "FIT GYM"),
    ],
)
def test_merchant_key(description: str, expected: str) -> None:
    """Check: the merchant key is the first two letter-words, prefixes removed."""
    assert recurring.merchant_key(description) == expected


def test_a_description_with_no_letters_has_an_empty_key() -> None:
    """Check: nothing to group on gives an empty key."""
    assert recurring.merchant_key("12345 67") == ""


# --- is_monthly_gap -----------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "expected"),
    [(30, True), (31, True), (28, True), (61, True), (45, False), (20, False)],
)
def test_is_monthly_gap(days: int, expected: bool) -> None:
    """Check: about 1 or 2 months count; 45 or 20 days do not."""
    assert recurring.is_monthly_gap(days) is expected


# --- find_monthly_series: the awkward cases ---------------------------------------


def test_a_plain_monthly_charge_is_found() -> None:
    """Check: four charges a month apart at one price are one series."""
    charges = monthly_charges([999, 999, 999, 999])
    series = recurring.find_monthly_series(charges)
    assert len(series) == 1
    assert series[0].merchant_key == "SAMPLE STREAM"
    assert series[0].usual_amount_cents == 999
    assert series[0].transaction_ids == (1, 2, 3, 4)
    assert type(series[0].usual_amount_cents) is int


def test_a_skipped_month_still_counts() -> None:
    """Check: one missing month (a 61-day gap) does not break the series."""
    charges = monthly_charges([999] * 4, gaps=[30, 61, 30])
    assert len(recurring.find_monthly_series(charges)) == 1


def test_a_price_change_stays_one_series() -> None:
    """Check: 9.99 then 10.99 is one series (10% apart is within 25%)."""
    charges = monthly_charges([999, 999, 1099, 1099])
    series = recurring.find_monthly_series(charges)
    assert len(series) == 1
    assert series[0].transaction_ids == (1, 2, 3, 4)
    # median_low of [999, 999, 1099, 1099] is the lower middle value.
    assert series[0].usual_amount_cents == 999


def test_two_prices_from_one_merchant_are_two_series() -> None:
    """Check: 2.99 and 9.99 from the same merchant do not merge."""
    cheap = monthly_charges([299, 299, 299], first_id=1)
    dear = monthly_charges([999, 999, 999], first_id=10)
    series = recurring.find_monthly_series(cheap + dear)
    assert [(s.usual_amount_cents, s.transaction_ids) for s in series] == [
        (299, (1, 2, 3)),
        (999, (10, 11, 12)),
    ]


def test_grocery_trips_a_month_apart_are_not_monthly() -> None:
    """Check: prices far apart (over 25%) never form a series."""
    charges = monthly_charges([5420, 8800, 6110, 9730, 12000, 3000], gaps=[30] * 5)
    assert recurring.find_monthly_series(charges) == []


def test_a_foreign_currency_series_with_a_constant_original_amount_is_found() -> None:
    """Check: the price is judged in the charge's own currency."""
    charges = monthly_charges([1500] * 4, currency="EUR")
    series = recurring.find_monthly_series(charges)
    assert len(series) == 1
    assert series[0].currency == "EUR"


def test_two_charges_are_not_enough() -> None:
    """Check: MIN_CHARGES is 3."""
    assert recurring.find_monthly_series(monthly_charges([999, 999])) == []


def test_every_other_month_is_not_monthly() -> None:
    """Check: gaps of two months, with no one-month gaps, are not a series."""
    charges = monthly_charges([999] * 4, gaps=[61, 61, 61])
    assert recurring.find_monthly_series(charges) == []


def test_weekly_charges_are_not_monthly() -> None:
    """Check: 7-day gaps are not monthly."""
    charges = monthly_charges([999] * 5, gaps=[7] * 4)
    assert recurring.find_monthly_series(charges) == []


def test_the_same_merchant_on_two_accounts_is_two_series() -> None:
    """Check: two accounts' subscriptions to one service stay separate."""
    mine = monthly_charges([999] * 3, first_id=1, account_id=1)
    theirs = monthly_charges([999] * 3, first_id=10, account_id=2)
    series = recurring.find_monthly_series(mine + theirs)
    assert [(s.account_id, s.transaction_ids) for s in series] == [
        (1, (1, 2, 3)),
        (2, (10, 11, 12)),
    ]


def test_two_subscriptions_on_one_list_would_not_look_monthly() -> None:
    """Check: grouping by account means one shared list is not mistaken for monthly."""
    mine = monthly_charges([999] * 3, first_id=1, account_id=1)
    theirs = monthly_charges([999] * 3, first_id=10, account_id=1)
    # Same account, same merchant, same price: they merge into six charges
    # whose gaps are 0 and 30 days, so the list is not a monthly series.
    assert recurring.find_monthly_series(mine + theirs) == []


def test_different_merchants_are_separate_series() -> None:
    """Check: results are ordered by account, merchant, currency, price."""
    zeta = monthly_charges([999] * 3, first_id=20, description="ZETA PLAN")
    alpha = monthly_charges([999] * 3, first_id=1, description="ALPHA PLAN")
    series = recurring.find_monthly_series(zeta + alpha)
    assert [s.merchant_key for s in series] == ["ALPHA PLAN", "ZETA PLAN"]


def test_ids_come_back_in_date_order_whatever_order_they_were_given() -> None:
    """Check: a series lists its ids oldest first."""
    charges = monthly_charges([999] * 3)
    series = recurring.find_monthly_series(list(reversed(charges)))
    assert series[0].transaction_ids == (1, 2, 3)


def test_an_empty_merchant_key_is_never_a_series() -> None:
    """Check: rows with no letters cannot be grouped, so they are skipped."""
    charges = monthly_charges([999] * 4, description="12345")
    assert recurring.find_monthly_series(charges) == []


def test_no_charges_gives_no_series() -> None:
    """Check: an empty list gives an empty list."""
    assert recurring.find_monthly_series([]) == []


# --- reading candidates and storing findings (database) --------------------------


@pytest.fixture
def checking(connection: sqlite3.Connection) -> int:
    """An invented USD checking account owned by p1."""
    return records.add_account(connection, "Chk", "Test Bank", "p1", "USD")


def add_series(
    connection: sqlite3.Connection,
    account_id: int,
    description: str = "SAMPLE STREAM",
    cents: int = -999,
    count: int = 4,
) -> list[int]:
    """Helper: add `count` monthly manual rows and return their ids."""
    ids = []
    when = FIRST_DAY
    for _ in range(count):
        ids.append(
            records.add_transaction(
                connection, account_id, when, cents, "USD", description
            )
        )
        when += datetime.timedelta(days=30)
    return ids


def refresh(connection: sqlite3.Connection) -> int:
    """Helper: find and store the monthly charges, as the category job does."""
    with db.write_transaction(connection):
        return category_jobs.refresh_monthly_charges(connection)


def stored_findings(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every monthly_charges row, ordered."""
    rows = connection.execute("SELECT * FROM monthly_charges ORDER BY transaction_id")
    return [tuple(row) for row in rows.fetchall()]


def test_candidates_skip_refunds_and_money_in(connection, checking) -> None:
    """Check: only money-out whole rows are candidates."""
    out_id = records.add_transaction(connection, checking, FIRST_DAY, -500, "USD", "A")
    records.add_transaction(connection, checking, FIRST_DAY, 500, "USD", "B REFUND")
    candidates = recurring.read_candidate_charges(connection)
    assert [c.transaction_id for c in candidates] == [out_id]
    assert candidates[0].amount_cents == -500
    assert candidates[0].txn_date == FIRST_DAY


def test_candidates_skip_confirmed_transfers(connection, checking) -> None:
    """Check: a confirmed transfer pair's rows are not charges."""
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    records.add_transaction(connection, checking, FIRST_DAY, -5000, "USD", "CARD PAY")
    records.add_transaction(connection, card, FIRST_DAY, 5000, "USD", "PAYMENT")
    transfers.detect_transfers(connection)
    assert recurring.read_candidate_charges(connection) == []


def test_candidates_skip_rows_a_transfer_rule_names(connection, checking) -> None:
    """Check: a row whose rule category is `transfer` is not a charge."""
    rules.add_rule(connection, "VENMO", "transfer")
    records.add_transaction(connection, checking, FIRST_DAY, -500, "USD", "VENMO PAY")
    assert recurring.read_candidate_charges(connection) == []


def test_candidates_skip_split_pieces(connection, checking) -> None:
    """Check: pieces of a split receipt are never candidates."""
    receipt = records.add_transaction(
        connection, checking, FIRST_DAY, -1000, "USD", "BIG SHOP"
    )
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-600), splits.SplitPiece(-400)]
    )
    assert recurring.read_candidate_charges(connection) == []


def test_candidates_include_rows_set_by_hand(connection, checking) -> None:
    """Check: a hand choice on one charge does not break its series."""
    row_id = records.add_transaction(connection, checking, FIRST_DAY, -500, "USD", "A")
    records.save_correction(connection, row_id, None, "category", "groceries")
    assert [c.transaction_id for c in recurring.read_candidate_charges(connection)] == [
        row_id
    ]


def test_refresh_stores_one_row_per_charge(connection, checking) -> None:
    """Check: each charge of a found series is stored with the series' figures."""
    ids = add_series(connection, checking)
    stored = refresh(connection)
    assert stored == 4
    assert stored_findings(connection) == [
        (transaction_id, "SAMPLE STREAM", 999, "USD", 4) for transaction_id in ids
    ]


def test_refresh_replaces_the_previous_contents(connection, checking) -> None:
    """Check: a second refresh forgets findings that no longer hold."""
    ids = add_series(connection, checking, count=3)
    assert refresh(connection) == 3
    # Turn the third charge into a transfer-like row so the series breaks.
    records.save_correction(connection, ids[2], None, "category", "transfer")
    assert refresh(connection) == 0
    assert stored_findings(connection) == []


def test_refresh_never_changes_transactions_or_overrides(connection, checking) -> None:
    """Check: findings are separate from raw rows and hand choices."""
    ids = add_series(connection, checking)
    records.save_correction(connection, ids[0], None, "category", "groceries")
    before = [
        [tuple(r) for r in connection.execute(f"SELECT * FROM {table}")]
        for table in ("transactions", "overrides")
    ]
    refresh(connection)
    after = [
        [tuple(r) for r in connection.execute(f"SELECT * FROM {table}")]
        for table in ("transactions", "overrides")
    ]
    assert after == before


def test_a_found_series_shows_in_the_view_as_monthly(connection, checking) -> None:
    """Check: after a refresh, the rows are monthly in the view, and still wait."""
    ids = add_series(connection, checking)
    refresh(connection)
    row = connection.execute(
        "SELECT category, category_source, is_monthly, needs_review"
        " FROM v_effective_transactions WHERE transaction_id = ?",
        (ids[0],),
    ).fetchone()
    assert tuple(row) == ("uncategorized", "monthly", 1, 1)


# --- The merchant key reads the merchant text ----------------------------------


def test_a_one_word_card_payee_has_no_town_in_its_key() -> None:
    """The key is the payee alone, not `SAMPLEMARKT MUSTERSTADT`."""
    assert recurring.merchant_key(CARD_ONE_WORD) == "SAMPLEMARKT"


def test_one_card_merchant_in_two_towns_shares_a_key() -> None:
    """The town no longer splits one merchant into two."""
    assert recurring.merchant_key(CARD_ONE_WORD) == recurring.merchant_key(
        CARD_ONE_WORD_OTHER_TOWN
    )


def test_paypal_keys() -> None:
    """A PayPal row with a shop is keyed by the shop, without one by PAYPAL."""
    assert recurring.merchant_key(PAYPAL_WITH_SHOP) == "EXAMPLE SHOES"
    assert recurring.merchant_key(PAYPAL_NO_SHOP) == "PAYPAL"


def test_other_shapes_and_ordinary_rows_keep_sensible_keys() -> None:
    """Terminal rows are keyed by the name; ordinary rows are unchanged."""
    assert recurring.merchant_key(ELV_LONG) == "SAMPLE DROGERIE"
    assert recurring.merchant_key(ORDINARY_ROW) == "EXAMPLE MOBILE"


# --- Nothing waits for an approval any more -------------------------------------


def test_the_refresh_needs_no_approval(connection, checking) -> None:
    """Findings are stored at once, and new series join the old ones."""
    add_series(connection, checking)
    assert refresh(connection) == 4
    add_series(connection, checking, "OTHER STREAM", -1500)
    assert refresh(connection) == 8
