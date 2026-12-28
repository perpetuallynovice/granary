"""Tests for transfer detection and the Transfers page data (invented data only)."""

import dataclasses
import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import (
    add_brokerage_row,
    easybank_card_file,
    effective_row,
    schwab_brokerage_file,
    schwab_checking_file,
    sparkasse_checking_file,
    sparkasse_row,
    store_rates,
)

from finance import (
    fx,
    items,
    manual_entries,
    queries,
    records,
    rules,
    splits,
    transfer_search,
    transfers,
    uploads,
)
from finance.queries import Filters
from finance.transfer_search import (
    CandidatePair,
    CrossCurrencyMatch,
    PairableRow,
    find_candidate_pairs,
    separate_clear_pairs,
)
from finance.transfers import DetectionResult, TransferError

DAY = datetime.date(2025, 3, 3)
YEAR = Filters.for_year(2025)


def row(
    transaction_id: int,
    account_id: int,
    cents: int,
    days_after: int = 0,
    currency: str = "USD",
    activity_id: int | None = None,
) -> PairableRow:
    """Helper: a PairableRow a number of days after the base day.

    Giving an `activity_id` makes it a brokerage row (and the bank id None).
    """
    return PairableRow(
        None if activity_id is not None else transaction_id,
        account_id,
        DAY + datetime.timedelta(days=days_after),
        cents,
        currency,
        activity_id,
    )


# --- Pure matching (no database) ----------------------------------------------------


def test_opposite_amounts_two_days_apart_pair_up() -> None:
    """Check: one out and one in, two accounts, 2 days apart, is a candidate."""
    rows = [row(1, 10, -50000), row(2, 20, 50000, days_after=2)]
    assert find_candidate_pairs(rows, set()) == [CandidatePair(1, 2)]


@pytest.mark.parametrize(
    ("out_row", "in_row"),
    [
        (row(1, 10, -50000), row(2, 10, 50000)),  # same account
        (row(1, 10, -50000), row(2, 20, 50000, days_after=8)),  # outside window
        (row(1, 10, -50000), row(2, 20, 49750)),  # off by a fee
        (row(1, 10, -12345), row(2, 20, 12344)),  # odd cents differ by one
        (row(1, 10, -50000), row(2, 20, 50000, currency="NZD")),  # currencies
        (row(1, 10, -50000), row(2, 20, -50000)),  # both negative
        (row(1, 10, 50000), row(2, 20, 50000)),  # both positive
        (row(1, 10, 0), row(2, 20, 0)),  # zero amounts
    ],
)
def test_look_alike_rows_never_pair(out_row: PairableRow, in_row: PairableRow) -> None:
    """Check: each near-miss is left alone."""
    assert find_candidate_pairs([out_row, in_row], set()) == []


def test_seven_days_apart_pairs_in_either_order_and_eight_does_not() -> None:
    """Check: the window boundary is 7 days, and the in row may come first."""
    after = [row(1, 10, -700), row(2, 20, 700, days_after=7)]
    before = [row(1, 10, -700, days_after=7), row(2, 20, 700)]
    too_far = [row(1, 10, -700), row(2, 20, 700, days_after=8)]
    assert find_candidate_pairs(after, set()) == [CandidatePair(1, 2)]
    assert find_candidate_pairs(before, set()) == [CandidatePair(1, 2)]
    assert find_candidate_pairs(too_far, set()) == []


def test_a_pair_on_record_is_left_out() -> None:
    """Check: a rejected pair in known_pairs is never proposed again."""
    rows = [row(1, 10, -700), row(2, 20, 700)]
    assert find_candidate_pairs(rows, {CandidatePair(1, 2)}) == []


def test_clear_pairs_and_ambiguous_one_out_two_ins() -> None:
    """Check: one out with two ins is ambiguous."""
    rows = [row(1, 10, -500), row(2, 20, 500), row(3, 30, 500, days_after=1)]
    candidates = find_candidate_pairs(rows, set())
    clear, ambiguous = separate_clear_pairs(candidates)
    assert clear == []
    assert ambiguous == [CandidatePair(1, 2), CandidatePair(1, 3)]


def test_ambiguous_one_in_two_outs() -> None:
    """Check: one in with two outs is ambiguous too."""
    rows = [row(1, 10, -500), row(2, 30, -500), row(3, 20, 500)]
    clear, ambiguous = separate_clear_pairs(find_candidate_pairs(rows, set()))
    assert clear == []
    assert len(ambiguous) == 2


def test_two_unrelated_pairs_are_both_clear_and_ordered() -> None:
    """Check: unrelated pairs are clear, ordered by out id then in id."""
    rows = [
        row(5, 10, -100),
        row(6, 20, 100),
        row(1, 10, -900),
        row(2, 20, 900),
    ]
    clear, ambiguous = separate_clear_pairs(find_candidate_pairs(rows, set()))
    assert ambiguous == []
    assert clear == [CandidatePair(1, 2), CandidatePair(5, 6)]


def test_six_known_pairs_found_and_no_look_alikes() -> None:
    """Check: exactly the 6 real pairs are found among 8 look-alikes."""
    rows = []
    expected = []
    for number in range(6):
        out_id = 100 + number * 2
        rows.append(row(out_id, 10, -(10000 + number * 111)))
        rows.append(row(out_id + 1, 20, 10000 + number * 111, days_after=number % 5))
        expected.append(CandidatePair(out_id, out_id + 1))
    look_alikes = [
        row(1, 10, -77777),
        row(2, 10, 77777),  # same account
        row(3, 10, -66666),
        row(4, 20, 66666, days_after=9),  # too far apart
        row(5, 10, -55555),
        row(6, 20, 55554),  # off by one cent
        row(7, 10, -44444, currency="NZD"),
        row(8, 20, 44444),  # other currency
    ]
    found = find_candidate_pairs(rows + look_alikes, set())
    clear, ambiguous = separate_clear_pairs(found)
    assert ambiguous == []
    assert clear == expected


def test_two_brokerage_rows_are_never_a_candidate() -> None:
    """Check: money between two brokerage accounts is not a bank transfer."""
    rows = [
        row(0, 10, -90000, activity_id=1),
        row(0, 20, 90000, days_after=1, activity_id=2),
    ]
    assert find_candidate_pairs(rows, set()) == []


def test_a_bank_row_and_a_brokerage_row_pair_with_their_own_kind_of_id() -> None:
    """Check: the candidate holds a bank id on one side, an activity id on the other."""
    rows = [row(4, 10, -600000), row(0, 20, 600000, days_after=2, activity_id=12)]
    expected = CandidatePair(4, None, in_activity_id=12)
    assert find_candidate_pairs(rows, set()) == [expected]
    assert expected.out_key == ("bank", 4)
    assert expected.in_key == ("brokerage", 12)


def test_bank_row_4_and_brokerage_row_4_are_different_rows() -> None:
    """Check: the same number in two tables is never confused."""
    bank_out = row(4, 10, -500)
    bank_in = row(8, 20, 500)
    brokerage_out = row(0, 30, -700, activity_id=4)
    bank_in_two = row(9, 20, 700)
    candidates = find_candidate_pairs(
        [bank_out, bank_in, brokerage_out, bank_in_two], set()
    )

    # Each candidate has its own out row, so both are clear.
    clear, ambiguous = separate_clear_pairs(candidates)
    assert ambiguous == []
    assert len(clear) == 2

    # And in the waiting groups, two candidates that merely share a NUMBER
    # (bank 4 and brokerage 4) do not share a group.
    separate = [CandidatePair(4, 8), CandidatePair(None, 9, out_activity_id=4)]
    assert transfers._group_numbers(separate) == [1, 2]


def test_a_bank_row_with_a_bank_partner_and_a_brokerage_partner_is_ambiguous() -> None:
    """Check: neither kind wins a tie."""
    rows = [
        row(1, 10, -500),
        row(2, 20, 500, days_after=1),
        row(0, 30, 500, days_after=2, activity_id=7),
    ]
    clear, ambiguous = separate_clear_pairs(find_candidate_pairs(rows, set()))
    assert clear == []
    assert len(ambiguous) == 2
    assert transfers._group_numbers(ambiguous) == [1, 1]


def test_odd_cent_amounts_pair_only_with_their_exact_opposite() -> None:
    """Check: -123457 pairs with +123457 but never with +123456."""
    rows = [
        row(1, 10, -123457),
        row(2, 20, 123456),
        row(0, 30, 123457, activity_id=3),
    ]
    assert find_candidate_pairs(rows, set()) == [
        CandidatePair(1, None, in_activity_id=3)
    ]


def test_a_large_whole_amount_pairs_exactly() -> None:
    """Check: -1950000 pairs with +1950000."""
    rows = [row(1, 10, -1950000), row(0, 20, 1950000, activity_id=5)]
    assert len(find_candidate_pairs(rows, set())) == 1


def test_a_pair_crosses_the_new_year() -> None:
    """Check: 30 Dec and 2 Jan of the next year are 3 days apart."""
    out_row = PairableRow(1, 10, datetime.date(2025, 12, 30), -4000, "USD")
    in_row = PairableRow(None, 20, datetime.date(2026, 1, 2), 4000, "USD", 6)
    assert find_candidate_pairs([out_row, in_row], set()) == [
        CandidatePair(1, None, in_activity_id=6)
    ]


def test_a_known_brokerage_pair_is_never_proposed_again() -> None:
    """Check: a pair on record, with an activity id, is left out."""
    rows = [row(1, 10, -700), row(0, 20, 700, activity_id=9)]
    known = {CandidatePair(1, None, in_activity_id=9)}
    assert find_candidate_pairs(rows, known) == []


def test_candidates_are_ordered_by_out_key_then_in_key() -> None:
    """Check: the result order is fixed, so group numbers are stable."""
    rows = [
        row(9, 10, -100),
        row(2, 11, -200),
        row(0, 20, 100, activity_id=1),
        row(8, 21, 200),
    ]
    found = find_candidate_pairs(rows, set())
    assert [pair.out_key for pair in found] == [("bank", 2), ("bank", 9)]


# --- The database part ----------------------------------------------------------------


@pytest.fixture
def checking(connection: sqlite3.Connection) -> int:
    """An invented USD checking account owned by p1."""
    return records.add_account(
        connection, "K Checking", "Test Bank", "p1", "USD", account_type="checking"
    )


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "K Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


@pytest.fixture
def second_card(connection: sqlite3.Connection) -> int:
    """A second invented USD credit card owned by p2."""
    return records.add_account(
        connection, "L Card", "Test Bank", "p2", "USD", account_type="credit_card"
    )


def add(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    days_after: int = 0,
    description: str = "TEST ROW",
) -> int:
    """Helper: add one manual USD row."""
    when = DAY + datetime.timedelta(days=days_after)
    return records.add_transaction(
        connection, account_id, when, cents, "USD", description
    )


# --- Cross-currency matching, pure -------------------------------------------------
#
# Invented rates: 1 euro = 1.25 USD (stored for Friday 2025-02-28, so the base
# day Monday 2025-03-03 uses it through the weekend rule). At that rate
# 800.00 EUR is exactly 1,000.00 USD, which keeps the expected gaps exact.

USD_RATE = 1_250_000
RATE_FRIDAY = datetime.date(2025, 2, 28)


def usd_rate_book(rate: int = USD_RATE) -> fx.RateBook:
    """Helper: a rate book with a USD rate the Friday before DAY and one a week on."""
    later_day = datetime.date(2025, 3, 10)
    return fx.RateBook(
        dates_by_currency={"USD": [RATE_FRIDAY, later_day]},
        rates_by_currency={"USD": [rate, rate]},
    )


def usd_out(
    transaction_id: int = 1,
    cents: int = -100_000,
    days_after: int = 0,
    account_id: int = 10,
    activity_id: int | None = None,
) -> PairableRow:
    """Helper: a USD money-out row (1,000.00 by default)."""
    return row(transaction_id, account_id, cents, days_after, "USD", activity_id)


def eur_in(
    transaction_id: int = 2,
    cents: int = 80_000,
    days_after: int = 1,
    account_id: int = 20,
    activity_id: int | None = None,
) -> PairableRow:
    """Helper: a EUR money-in row (800.00 by default, worth 1,000.00 USD)."""
    return row(transaction_id, account_id, cents, days_after, "EUR", activity_id)


def cross_search(rows, known=None, book=None) -> transfer_search.CrossCurrencySearch:
    """Helper: run `find_cross_currency_candidates` with the invented rates."""
    return transfer_search.find_cross_currency_candidates(
        rows, known or set(), book or usd_rate_book()
    )


def test_a_close_cross_currency_pair_is_offered_with_its_gap_and_rate_date() -> None:
    """Check: 1,000.00 USD out and 803.20 EUR in are 0.40% apart (40 basis points)."""
    search = cross_search([usd_out(), eur_in(cents=80_320)])
    assert search.matches == [CrossCurrencyMatch(CandidatePair(1, 2), RATE_FRIDAY, 40)]
    assert search.rows_without_rate == 0


def test_the_euro_side_works_in_either_direction() -> None:
    """Check: EUR out and USD in is found too."""
    rows = [
        row(1, 10, -80_000, 0, "EUR"),
        row(2, 20, 100_000, 1, "USD"),
    ]
    assert [match.pair for match in cross_search(rows).matches] == [CandidatePair(1, 2)]


def test_amounts_ten_percent_apart_are_not_offered() -> None:
    """Check: a 10% gap is too wide."""
    assert cross_search([usd_out(), eur_in(cents=88_000)]).matches == []


def test_nine_days_apart_is_not_offered_but_seven_days_before_is() -> None:
    """Check: the window is 7 days either way."""
    assert cross_search([usd_out(), eur_in(days_after=9)]).matches == []
    assert cross_search([usd_out(days_after=7), eur_in(days_after=0)]).matches != []
    assert cross_search([usd_out(), eur_in(days_after=7)]).matches != []
    assert cross_search([usd_out(), eur_in(days_after=8)]).matches == []


@pytest.mark.parametrize(
    ("out_cents", "in_cents", "offered"),
    [
        (-12_499, 9_999, False),  # money-in 99.99 EUR is under the minimum
        (-12_500, 10_000, True),  # money-in exactly 100.00 EUR
    ],
)
def test_the_money_in_row_must_be_at_least_100(
    out_cents: int, in_cents: int, offered: bool
) -> None:
    """Check: 99.99 is out, 100.00 is in (own currency, cents)."""
    matches = cross_search([usd_out(cents=out_cents), eur_in(cents=in_cents)]).matches
    assert bool(matches) is offered


def test_the_money_out_row_must_be_at_least_100() -> None:
    """Check: 99.99 EUR out is left out, 100.00 EUR out is offered."""
    for out_cents, offered in ((-9_999, False), (-10_000, True)):
        rows = [row(1, 10, out_cents, 0, "EUR"), row(2, 20, 12_500, 1, "USD")]
        assert bool(cross_search(rows).matches) is offered


@pytest.mark.parametrize(
    ("in_cents", "offered"),
    [
        (82_400, True),  # 103,000.00 -> exactly 3.00% over
        (82_408, False),  # 3.01%
        (77_600, True),  # exactly 3.00% under
        (77_592, False),  # 3.01% under
    ],
)
def test_the_tolerance_is_exactly_three_percent(in_cents: int, offered: bool) -> None:
    """Check: 3.00% apart is offered; 3.01% is not."""
    matches = cross_search([usd_out(), eur_in(cents=in_cents)]).matches
    assert bool(matches) is offered
    if offered:
        assert matches[0].gap_basis_points == 300


def test_a_half_cent_rounds_away_from_zero_once() -> None:
    """Check: the converted amount rounds once, half away from zero."""
    # At 1 euro = 1.5 USD, 687.01 EUR is exactly 1,030.515 USD, which rounds
    # up to 1,030.52: 30.02 away from 1,000.50, over the 30.015 allowed.
    # 686.99 EUR is 1,030.485 USD, which rounds to 1,030.49: inside.
    book = usd_rate_book(1_500_000)
    out = usd_out(cents=-100_050)
    assert cross_search([out, eur_in(cents=68_701)], book=book).matches == []
    assert cross_search([out, eur_in(cents=68_699)], book=book).matches != []


def test_cross_currency_never_pairs_these() -> None:
    """Check: same account, two brokerage rows, same currency, known pair."""
    same_account = [usd_out(account_id=10), eur_in(account_id=10)]
    two_brokerage = [usd_out(activity_id=5), eur_in(activity_id=6)]
    same_currency = [usd_out(), row(2, 20, 100_000, 1, "USD")]
    assert cross_search(same_account).matches == []
    assert cross_search(two_brokerage).matches == []
    assert cross_search(same_currency).matches == []
    known = {CandidatePair(1, 2)}
    assert cross_search([usd_out(), eur_in()], known).matches == []


def test_a_brokerage_half_may_pair_with_a_bank_row_across_currencies() -> None:
    """Check: a brokerage wire out and a bank credit in are a candidate."""
    rows = [usd_out(transaction_id=0, activity_id=5), eur_in()]
    expected = CandidatePair(None, 2, out_activity_id=5)
    assert [match.pair for match in cross_search(rows).matches] == [expected]


def test_a_missing_rate_gives_no_match_and_counts_the_out_row_once() -> None:
    """Check: no rate within a week of the out date -> not checked, counted once."""
    empty_book = fx.RateBook()
    rows = [usd_out(), eur_in(2), eur_in(3, days_after=2)]
    search = cross_search(rows, book=empty_book)
    assert search.matches == []
    assert search.rows_without_rate == 1


def test_a_row_with_no_possible_partner_is_not_counted_as_unchecked() -> None:
    """Check: a USD row with nothing to pair with needs no rate."""
    search = cross_search([usd_out()], book=fx.RateBook())
    assert search.rows_without_rate == 0


def test_two_close_partners_give_two_matches_in_key_order() -> None:
    """Check: one out and two ins both within 3% -> two matches, ordered."""
    rows = [eur_in(3, cents=80_100), usd_out(), eur_in(2)]
    search = cross_search(rows)
    assert [match.pair for match in search.matches] == [
        CandidatePair(1, 2),
        CandidatePair(1, 3),
    ]
    assert [match.gap_basis_points for match in search.matches] == [0, 13]


def test_the_rate_date_is_the_earlier_of_the_two_currencies() -> None:
    """Check: with USD and NZD rates, the older date is shown."""
    book = fx.RateBook(
        dates_by_currency={"USD": [RATE_FRIDAY], "NZD": [datetime.date(2025, 3, 1)]},
        rates_by_currency={"USD": [USD_RATE], "NZD": [1_800_000]},
    )
    rows = [
        row(1, 10, -100_000, 0, "USD"),
        row(2, 20, 144_000, 1, "NZD"),  # 1,440.00 NZD = 800.00 EUR = 1,000.00 USD
    ]
    [match] = cross_search(rows, book=book).matches
    assert match.rate_date == RATE_FRIDAY


# --- Clear and ambiguous with cross-currency candidates ------------------------------


def test_separate_clear_pairs_with_one_argument_is_unchanged() -> None:
    """Check: the old call still works."""
    clear, ambiguous = separate_clear_pairs([CandidatePair(1, 2)])
    assert (clear, ambiguous) == ([CandidatePair(1, 2)], [])


def test_a_cross_currency_candidate_alone_is_ambiguous() -> None:
    """Check: a cross-currency candidate is never clear."""
    match = CrossCurrencyMatch(CandidatePair(1, 2), RATE_FRIDAY, 40)
    clear, ambiguous = separate_clear_pairs([], [match])
    assert clear == []
    assert ambiguous == [CandidatePair(1, 2)]


def test_a_cross_currency_candidate_holds_back_a_clear_same_currency_pair() -> None:
    """Check: sharing a row makes both wait."""
    same = CandidatePair(1, 3)
    match = CrossCurrencyMatch(CandidatePair(1, 2), RATE_FRIDAY, 40)
    clear, ambiguous = separate_clear_pairs([same], [match])
    assert clear == []
    assert ambiguous == [same, CandidatePair(1, 2)]


def test_an_unrelated_clear_pair_stays_clear_beside_a_cross_currency_one() -> None:
    """Check: only pairs that share a row are held back."""
    same = CandidatePair(5, 6)
    match = CrossCurrencyMatch(CandidatePair(1, 2), RATE_FRIDAY, 40)
    clear, ambiguous = separate_clear_pairs([same], [match])
    assert clear == [same]
    assert ambiguous == [CandidatePair(1, 2)]


def paired_example(connection, checking, card) -> tuple[int, int]:
    """Helper: a -500.00 checking row and a +500.00 card row, found as a pair."""
    out_id = add(connection, checking, -50000, description="CARD PAYMENT")
    in_id = add(connection, card, 50000, 2, "PAYMENT THANK YOU")
    result = transfers.detect_transfers(connection)
    assert result == DetectionResult(1, 0)
    return out_id, in_id


def test_detection_stores_clear_pairs_and_leaves_totals_alone(
    connection, checking, card
) -> None:
    """Check: a pair is a transfer on both sides, not a refund."""
    out_id, in_id = paired_example(connection, checking, card)
    add(connection, card, -1200, description="TEST SHOP")

    out_row = effective_row(connection, out_id)
    in_row = effective_row(connection, in_id)
    assert out_row["category"] == in_row["category"] == "transfer"
    assert out_row["category_source"] == "transfer"
    assert out_row["transfer_made_by"] == "detected"
    assert out_row["transfer_partner_id"] == in_id
    assert out_row["partner_txn_date"] == "2025-03-05"
    assert out_row["partner_account_name"] == "K Card"
    assert in_row["partner_account_name"] == "K Checking"

    spending = queries.get_spending_by_category(connection, YEAR)
    assert list(spending["category"]) == ["uncategorized"]
    assert list(spending["spent_cents"]) == [1200]
    income = queries.get_income_by_source(connection, YEAR)
    assert income.empty


def test_running_detection_again_adds_nothing(connection, checking, card) -> None:
    """Check: detection never changes or repeats an existing record."""
    paired_example(connection, checking, card)
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0] == 1


def test_rows_that_must_not_be_paired(connection, checking, card) -> None:
    """Check: split receipts, item links, and hand categories block pairing."""
    # A split receipt.
    split_out = add(connection, checking, -3000)
    splits.split_transaction(
        connection,
        split_out,
        [splits.SplitPiece(-1000, "a"), splits.SplitPiece(-2000, "b")],
    )
    add(connection, card, 3000)
    # A row linked to an item.
    linked_out = add(connection, checking, -4000, 20)
    item_id = items.add_item(connection, "Couch")
    items.link_transaction(connection, linked_out, item_id, "purchase")
    add(connection, card, 4000, 20)
    # A row with a hand category.
    by_hand = add(connection, checking, -5000, 40)
    records.set_override(connection, by_hand, category="groceries")
    add(connection, card, 5000, 40)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)


def test_hand_transfer_category_may_be_paired(connection, checking, card) -> None:
    """Check: a hand 'transfer' mark still pairs and keeps its source 'hand'."""
    out_id = add(connection, checking, -50000)
    add(connection, card, 50000, 1)
    records.set_override(connection, out_id, category="transfer")
    assert transfers.detect_transfers(connection).pairs_added == 1
    row = effective_row(connection, out_id)
    assert (row["category"], row["category_source"]) == ("transfer", "hand")
    assert row["transfer_made_by"] == "detected"


def test_ambiguous_choices_wait_and_choosing_applies_one(
    connection, checking, card, second_card
) -> None:
    """Check: nothing is paired until somebody picks one."""
    out_id = add(connection, checking, -50000)
    first_in = add(connection, card, 50000, 1)
    second_in = add(connection, second_card, 50000, 2)

    result = transfers.detect_transfers(connection)
    assert result == DetectionResult(0, 1)
    assert effective_row(connection, out_id)["category"] == "uncategorized"

    choices = transfers.list_choices(connection)
    assert list(choices.columns) == transfers.CHOICE_COLUMNS
    assert list(choices["group_number"]) == [1, 1]
    assert sorted(choices["in_transaction_id"]) == [first_in, second_in]

    after = transfers.choose_pair(connection, CandidatePair(out_id, second_in))
    assert after == DetectionResult(0, 0)
    assert transfers.list_choices(connection).empty
    row = effective_row(connection, out_id)
    assert row["transfer_made_by"] == "user"
    assert row["transfer_partner_id"] == second_in
    assert effective_row(connection, first_in)["category"] == "uncategorized"


def test_reject_candidate_is_remembered(
    connection, checking, card, second_card
) -> None:
    """Check: 'Not a pair' stores a rejection and the candidate goes away."""
    out_id = add(connection, checking, -50000)
    first_in = add(connection, card, 50000, 1)
    second_in = add(connection, second_card, 50000, 2)
    transfers.detect_transfers(connection)

    transfers.reject_candidate(connection, CandidatePair(out_id, first_in))

    # With one candidate gone, the other is now clear and is applied.
    result = transfers.detect_transfers(connection)
    assert result.pairs_added == 1
    assert effective_row(connection, out_id)["transfer_partner_id"] == second_in


def test_choose_and_reject_refuse_what_is_not_a_candidate(
    connection, checking, card
) -> None:
    """Check: a pair that is not a current candidate raises TransferError."""
    out_id = add(connection, checking, -50000)
    other = add(connection, card, 123)
    with pytest.raises(TransferError):
        transfers.choose_pair(connection, CandidatePair(out_id, other))
    with pytest.raises(TransferError):
        transfers.reject_candidate(connection, CandidatePair(out_id, other))
    assert connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0] == 0


def test_not_a_transfer_undoes_the_pair_for_good(connection, checking, card) -> None:
    """Check: the rows go back and are never paired again."""
    out_id, in_id = paired_example(connection, checking, card)
    rules.add_rule(connection, "PAYMENT THANK YOU", "payments")
    pair_id = int(transfers.list_pairs(connection, YEAR)["pair_id"][0])

    transfers.reject_pair(connection, pair_id)

    assert effective_row(connection, out_id)["category"] == "uncategorized"
    assert effective_row(connection, in_id)["category"] == "payments"
    spending = queries.get_spending_by_category(connection, YEAR)
    # Once unpaired, the card's +500.00 is an ordinary refund, so it lowers
    # spending in its own category.
    assert dict(zip(spending["category"], spending["spent_cents"], strict=True)) == {
        "uncategorized": 50000,
        "payments": -50000,
    }
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    with pytest.raises(TransferError):
        transfers.reject_pair(connection, pair_id)
    with pytest.raises(TransferError):
        transfers.reject_pair(connection, 999)


def test_hand_transfer_mark_on_one_row(connection, checking) -> None:
    """Check: typing 'transfer' leaves a row out of totals; clearing restores."""
    row_id = add(connection, checking, -9900)
    records.save_correction(connection, row_id, None, "category", "transfer")
    assert queries.get_spending_by_category(connection, YEAR).empty
    records.save_correction(connection, row_id, None, "category", "")
    assert list(queries.get_spending_by_category(connection, YEAR)["spent_cents"]) == [
        9900
    ]


def test_a_paired_row_cannot_be_split_until_undone(connection, checking, card) -> None:
    """Check: splitting a paired row is refused; allowed after undo."""
    out_id, _ = paired_example(connection, checking, card)
    pieces = [splits.SplitPiece(-20000, "a"), splits.SplitPiece(-30000, "b")]
    with pytest.raises(splits.SplitError, match="part of a transfer"):
        splits.split_transaction(connection, out_id, pieces)
    assert (
        connection.execute("SELECT COUNT(*) FROM transaction_splits").fetchone()[0] == 0
    )

    transfers.reject_pair(connection, 1)
    splits.split_transaction(connection, out_id, pieces)


def test_a_paired_row_refuses_a_spending_category(connection, checking, card) -> None:
    """Check: a real category on a paired row raises PairedRowError."""
    out_id, in_id = paired_example(connection, checking, card)
    with pytest.raises(records.PairedRowError, match="part of a transfer"):
        records.save_correction(connection, out_id, None, "category", "groceries")
    assert connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 0

    # These are allowed.
    records.save_correction(connection, out_id, None, "category", "transfer")
    records.save_correction(connection, out_id, None, "category", "")
    records.save_correction(connection, in_id, None, "notes", "a note")

    transfers.reject_pair(connection, 1)
    records.save_correction(connection, out_id, None, "category", "groceries")


def test_list_pairs_shape_and_range(connection, checking, card) -> None:
    """Check: pairs with a row in range are listed whole; rejected ones are not."""
    out_id, in_id = paired_example(connection, checking, card)
    frame = transfers.list_pairs(connection, YEAR)
    assert list(frame.columns) == transfers.PAIR_COLUMNS
    row = frame.iloc[0]
    assert (row["out_transaction_id"], row["in_transaction_id"]) == (out_id, in_id)
    assert row["amount_cents"] == 50000
    assert row["made_by"] == "detected"
    assert (row["out_account_name"], row["in_account_name"]) == ("K Checking", "K Card")

    # A range holding only the money-in day still lists the whole pair.
    in_day = Filters(DAY + datetime.timedelta(days=2), DAY + datetime.timedelta(days=2))
    assert len(transfers.list_pairs(connection, in_day)) == 1
    assert transfers.list_pairs(connection, Filters.for_year(2030)).empty

    transfers.reject_pair(connection, int(row["pair_id"]))
    assert transfers.list_pairs(connection, YEAR).empty


def test_list_pairs_has_the_money_out_amount_and_currency(
    connection, checking, card, brokerage
) -> None:
    """Check: `out_amount_cents` and `out_currency` come from the money-out half."""
    paired_example(connection, checking, card)
    add(connection, checking, -70000, days_after=10)
    add_cash(connection, brokerage, 70000, days_after=11)
    transfers.detect_transfers(connection)

    listed = transfers.list_pairs(connection, YEAR)
    assert list(listed.columns) == transfers.PAIR_COLUMNS
    assert "out_amount_cents" in transfers.PAIR_COLUMNS
    assert "out_currency" in transfers.PAIR_COLUMNS
    bank_pair, brokerage_pair = listed.to_dict("records")
    for line, size in ((bank_pair, 50000), (brokerage_pair, 70000)):
        assert line["out_amount_cents"] == -size
        assert line["amount_cents"] == size
        assert line["out_currency"] == line["currency"] == "USD"
    assert str(listed["out_amount_cents"].dtype) == "int64"


def test_messages_hold_no_bank_data(connection, checking) -> None:
    """Check: error text never contains a description or amount."""
    row_id = add(connection, checking, -123456, description="SECRET SHOP")
    with pytest.raises(TransferError) as error:
        transfers.choose_pair(connection, CandidatePair(row_id, row_id))
    assert "SECRET" not in str(error.value)
    assert "1234" not in str(error.value)


# --- Bank-to-brokerage transfers ----------------------------------------------------


@pytest.fixture
def brokerage(connection: sqlite3.Connection) -> int:
    """An invented USD brokerage account owned by p1."""
    return records.add_account(
        connection,
        "K Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )


@pytest.fixture
def roth(connection: sqlite3.Connection) -> int:
    """An invented USD retirement (Roth IRA) brokerage account owned by p1."""
    return records.add_account(
        connection,
        "K Roth IRA",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )


# Schwab's name for a deposit from outside, such as an employer.
MONEYLINK = "MoneyLink Deposit"


def add_cash(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int,
    days_after: int = 0,
    action: str = "Funds Received",
    currency: str = "USD",
) -> int:
    """Helper: add one invented brokerage cash row a number of days after DAY."""
    when = (DAY + datetime.timedelta(days=days_after)).isoformat()
    return add_brokerage_row(
        connection, account_id, when, action, cents, currency=currency
    )


def pair_records(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every `transfer_pairs` record as (ids..., status, made_by)."""
    rows = connection.execute(
        "SELECT out_transaction_id, in_transaction_id, out_activity_id,"
        " in_activity_id, status, made_by FROM transfer_pairs ORDER BY pair_id"
    ).fetchall()
    return [tuple(row) for row in rows]


def spending_and_income(connection: sqlite3.Connection) -> tuple[int, int]:
    """Helper: (spent, earned) for the whole year, in cents."""
    months = queries.get_monthly_figures(connection, YEAR)
    return int(months["spent_cents"].sum()), int(months["earned_cents"].sum())


def test_checking_out_and_funds_received_pair_up(
    connection, checking, brokerage
) -> None:
    """Check: a transfer to the brokerage leaves spending."""
    out_id = add(connection, checking, -600000, description="SCHWAB TRANSFER")
    activity_id = add_cash(connection, brokerage, 600000, days_after=2)
    before = spending_and_income(connection)

    result = transfers.detect_transfers(connection)

    assert result == DetectionResult(1, 0)
    assert pair_records(connection) == [
        (out_id, None, None, activity_id, "confirmed", "detected")
    ]
    row = effective_row(connection, out_id)
    assert row["category"] == "transfer"
    assert before == (600000, 0)
    assert spending_and_income(connection) == (0, 0)
    assert queries.get_map_data(connection, YEAR).bubbles.empty
    spending_rows = queries.get_transactions(connection, YEAR)
    assert list(spending_rows["category"]) == ["transfer"]


def test_wire_sent_and_checking_in_pair_up(connection, checking, brokerage) -> None:
    """Check: money coming back from the brokerage is not income."""
    activity_id = add_cash(connection, brokerage, -200000, action="Wire Sent")
    in_id = add(connection, checking, 200000, days_after=1)

    assert transfers.detect_transfers(connection) == DetectionResult(1, 0)
    assert pair_records(connection) == [
        (None, in_id, activity_id, None, "confirmed", "detected")
    ]
    assert effective_row(connection, in_id)["category"] == "transfer"
    assert spending_and_income(connection) == (0, 0)
    assert queries.get_income_by_source(connection, YEAR).empty


def test_checking_out_and_a_cash_journal_into_a_roth_pair_up(
    connection, checking, roth
) -> None:
    """Check: a Journal with no symbol or shares is cash."""
    out_id = add(connection, checking, -300000)
    activity_id = add_cash(connection, roth, 300000, days_after=3, action="Journal")

    assert transfers.detect_transfers(connection) == DetectionResult(1, 0)
    assert pair_records(connection) == [
        (out_id, None, None, activity_id, "confirmed", "detected")
    ]


@pytest.mark.parametrize(
    ("action", "symbol", "quantity", "cents"),
    [
        ("Journal", "TEST", 100000, None),  # a share journal has no cash
        ("Buy", "TEST", 100000, 50000),
        ("Sell", "TEST", 100000, 50000),
        ("Cash Dividend", "TEST", None, 50000),
        ("Bank Interest", "", None, 50000),
        ("Service Fee", "", None, 50000),
        ("Mystery Action", "", None, 50000),
        ("Funds Received", "", None, None),  # no cash amount at all
    ],
)
def test_other_brokerage_rows_are_never_candidates(
    connection, checking, brokerage, action, symbol, quantity, cents
) -> None:
    """Check: only the 'Money in or out' group can be the other half."""
    add(connection, checking, -50000)
    add_brokerage_row(
        connection,
        brokerage,
        DAY.isoformat(),
        action,
        cents,
        symbol=symbol,
        quantity_ten_thousandths=quantity,
    )
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert pair_records(connection) == []


def test_a_moneylink_deposit_pairs_with_an_equal_amount(
    connection, checking, brokerage
) -> None:
    """Check: seven days apart, the last usual day, it is a transfer."""
    out_id = add(connection, checking, -50005)
    days = transfer_search.TRANSFER_WINDOW_DAYS
    activity_id = add_cash(connection, brokerage, 50005, days, MONEYLINK)

    assert transfers.detect_transfers(connection) == DetectionResult(1, 0)
    assert pair_records(connection) == [
        (out_id, None, None, activity_id, "confirmed", "detected")
    ]
    assert spending_and_income(connection) == (0, 0)


@pytest.mark.parametrize(
    ("bank_cents", "days_after"),
    [
        (None, 0),  # from an employer: nothing left an account of the household
        (-50004, 0),  # one cent less left the account
        (50005, 0),  # the same amount came in, it did not leave
        (-50005, transfer_search.TRANSFER_WINDOW_DAYS + 1),  # one day too late
        (-50005, -transfer_search.TRANSFER_WINDOW_DAYS - 1),  # one day too early
    ],
)
def test_any_other_moneylink_deposit_is_not_offered(
    connection, checking, brokerage, bank_cents, days_after
) -> None:
    """Check: no pair, no choice, and no spending or income changes."""
    if bank_cents is not None:
        add(connection, checking, bank_cents)
    before = spending_and_income(connection)
    add_cash(connection, brokerage, 50005, days_after, MONEYLINK)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert pair_records(connection) == []
    assert transfers.list_choices(connection).empty
    assert spending_and_income(connection) == before


def test_moneylink_deposits_leave_existing_pairs_alone(
    connection, checking, card, brokerage
) -> None:
    """Check: an equal deposit on the same day takes nobody's partner."""
    add(connection, checking, -50005)
    add_cash(connection, brokerage, 50005, days_after=1)
    add(connection, checking, -7000)
    add(connection, card, 7000)
    assert transfers.detect_transfers(connection) == DetectionResult(2, 0)
    before = pair_records(connection), spending_and_income(connection)

    add_cash(connection, brokerage, 50005, action=MONEYLINK)
    add_cash(connection, brokerage, 7000, action=MONEYLINK)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert transfers.list_choices(connection).empty
    assert (pair_records(connection), spending_and_income(connection)) == before


def test_money_between_two_brokerage_accounts_is_never_paired(
    connection, brokerage, roth
) -> None:
    """Check: an Individual to Roth journal pair is left alone."""
    add_cash(connection, brokerage, -90000, action="Journal")
    add_cash(connection, roth, 90000, days_after=1, action="Journal")
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert pair_records(connection) == []


def test_currencies_never_cross(connection, checking, brokerage) -> None:
    """Check: EUR out and USD in with a different number do not pair."""
    eur_account = records.add_account(connection, "EUR Bank", "Test Bank", "p1", "EUR")
    records.add_transaction(connection, eur_account, DAY, -100000, "EUR", "TO BROKER")
    add_cash(connection, brokerage, 108437)
    # A EUR brokerage movement never pairs with a USD bank row of equal number.
    add(connection, checking, -70000)
    eur_brokerage = records.add_account(
        connection,
        "EUR Brokerage",
        "Test Brokerage",
        "p1",
        "EUR",
        export_format="schwab_brokerage",
    )
    add_cash(connection, eur_brokerage, 70000, currency="EUR")
    # No exchange rates are stored, so the two cross-currency look-alikes
    # cannot even be checked (`rows_without_rate`); nothing pairs or waits.
    result = transfers.detect_transfers(connection)
    assert (result.pairs_added, result.choices_waiting) == (0, 0)


def test_a_manual_hand_transfer_category_leaves_totals_unchanged(
    connection, checking, brokerage
) -> None:
    """Check: a hand 'transfer' mark gives the same totals."""
    out_id = add(connection, checking, -80000)
    records.save_correction(connection, out_id, None, "category", "transfer")
    before = spending_and_income(connection)
    add_cash(connection, brokerage, 80000)
    transfers.detect_transfers(connection)
    assert spending_and_income(connection) == before == (0, 0)
    assert len(pair_records(connection)) == 1


def test_a_rule_category_does_not_stop_a_pair(connection, checking, brokerage) -> None:
    """Check: a rule saying groceries still gives way to a detected transfer."""
    rules.add_rule(connection, "SCHWAB", "groceries")
    out_id = add(connection, checking, -45000, description="SCHWAB TRANSFER")
    assert queries.get_spending_by_category(connection, YEAR)["spent_cents"][0] == 45000
    add_cash(connection, brokerage, 45000)
    transfers.detect_transfers(connection)
    assert effective_row(connection, out_id)["category"] == "transfer"
    assert queries.get_spending_by_category(connection, YEAR).empty


@pytest.mark.parametrize("blocker", ["split", "item", "hand_category"])
def test_rows_that_must_not_pair_with_a_brokerage_row(
    connection, checking, brokerage, blocker
) -> None:
    """Check: a split row, an item-linked row, or a hand category never pairs."""
    out_id = add(connection, checking, -50000)
    if blocker == "split":
        pieces = [splits.SplitPiece(-20000, "a"), splits.SplitPiece(-30000, "b")]
        splits.split_transaction(connection, out_id, pieces)
    elif blocker == "item":
        item_id = items.add_item(connection, "Couch")
        items.link_transaction(connection, out_id, item_id, "purchase")
    else:
        records.save_correction(connection, out_id, None, "category", "groceries")
    add_cash(connection, brokerage, 50000)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert pair_records(connection) == []


def test_a_bank_row_already_paired_with_a_bank_row_is_not_offered_again(
    connection, checking, card, brokerage
) -> None:
    """Check: a confirmed bank-to-bank pair keeps its rows out of new candidates."""
    out_id, in_id = paired_example(connection, checking, card)
    add_cash(connection, brokerage, 50000)
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert len(pair_records(connection)) == 1


def test_a_brokerage_row_in_a_confirmed_pair_is_not_a_candidate_again(
    connection, checking, brokerage
) -> None:
    """Check: a second bank row cannot take the same brokerage row."""
    add(connection, checking, -50000)
    add_cash(connection, brokerage, 50000)
    transfers.detect_transfers(connection)
    add(connection, checking, -50000, days_after=1)
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert len(pair_records(connection)) == 1


def test_detection_twice_adds_nothing_the_second_time(
    connection, checking, brokerage
) -> None:
    """Check: running detection again changes nothing."""
    add(connection, checking, -50000)
    add_cash(connection, brokerage, 50000)
    assert transfers.detect_transfers(connection).pairs_added == 1
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert len(pair_records(connection)) == 1


@pytest.mark.parametrize(("days", "pairs"), [(7, 1), (8, 0), (-7, 1), (-8, 0)])
def test_the_window_is_seven_days_in_either_order(
    connection, checking, brokerage, days, pairs
) -> None:
    """Check: 7 days apart pairs, 8 does not, with the brokerage row on either side."""
    add(connection, checking, -50000)
    add_cash(connection, brokerage, 50000, days_after=days)
    assert transfers.detect_transfers(connection).pairs_added == pairs


def test_a_brokerage_transfer_from_p2_leaves_p2s_spending(
    connection, brokerage
) -> None:
    """Check: p2's USD checking to p1's brokerage leaves p2's spending.

    Money p2 sends to a p1 account (a brokerage account too)
    is "sent to other": it leaves p2's shared spending and shows as p2's `sent`.
    """
    p2_checking = records.add_account(
        connection, "L Checking", "Test Bank", "p2", "USD", account_type="checking"
    )
    add(connection, p2_checking, -80000)
    totals = queries.get_person_totals(connection, YEAR)
    assert int(totals.set_index("person").loc["p2", "paid_cents"]) == 80000

    add_cash(connection, brokerage, 80000, days_after=6)
    transfers.detect_transfers(connection)

    line = queries.get_person_totals(connection, YEAR).set_index("person").loc["p2"]
    assert int(line["spent_cents"]) == 0
    assert int(line["sent_cents"]) == 80000
    assert int(line["paid_cents"]) == 80000


def test_a_paired_manual_row_cannot_change_date_or_amount(
    connection, checking, brokerage
) -> None:
    """Check: the manual-row lock covers a bank-to-brokerage pair."""
    out_id = add(connection, checking, -50000)
    add_cash(connection, brokerage, 50000)
    transfers.detect_transfers(connection)
    for field, value in (("amount", "-400.00"), ("txn_date", "2025-03-04")):
        with pytest.raises(manual_entries.ManualEditError, match="transfer"):
            manual_entries.edit_manual_row(connection, out_id, field, value)


def test_uploading_the_same_two_files_twice_pairs_once(connection) -> None:
    """Check: re-uploads add no rows and no pairs, and pairs keep their ids."""
    checking_id = records.add_account(
        connection,
        "Up Checking",
        "Test Bank",
        "p1",
        "USD",
        export_format="schwab_checking",
    )
    brokerage_id = records.add_account(
        connection,
        "Up Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )
    checking_file = schwab_checking_file(
        [("01/10/2025", "Posted", "TO SCHWAB", "$6,000.00", "")]
    )
    brokerage_file = schwab_brokerage_file(
        [["01/12/2025", "Funds Received", "", "Invented", "", "", "", "$6,000.00"]]
    )
    uploads.load_upload(connection, checking_id, "c.csv", checking_file)
    first = uploads.load_upload(connection, brokerage_id, "b.csv", brokerage_file)
    assert first.transfers_found == 1
    pair_ids_before = [
        row[0] for row in connection.execute("SELECT pair_id FROM transfer_pairs")
    ]

    again_checking = uploads.load_upload(
        connection, checking_id, "c2.csv", checking_file
    )
    again_brokerage = uploads.load_upload(
        connection, brokerage_id, "b2.csv", brokerage_file
    )

    assert again_checking.transfers_found == again_brokerage.transfers_found == 0
    # Fixed statements, never SQL built from text.
    bank_count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    activity_count = connection.execute(
        "SELECT COUNT(*) FROM investment_activity"
    ).fetchone()[0]
    assert (bank_count, activity_count) == (1, 1)
    pair_ids_after = [
        row[0] for row in connection.execute("SELECT pair_id FROM transfer_pairs")
    ]
    assert pair_ids_after == pair_ids_before


def test_read_brokerage_partners_names_only_brokerage_halves(
    connection, checking, card, brokerage
) -> None:
    """Check: one partner per confirmed brokerage pair; none for bank-to-bank."""
    paired_example(connection, checking, card)
    add(connection, checking, -70000, days_after=10)
    activity_id = add_cash(connection, brokerage, 70000, days_after=11)
    transfers.detect_transfers(connection)

    partners = queries.read_brokerage_partners(connection)
    assert len(partners) == 1
    pair_id, partner = next(iter(partners.items()))
    assert pair_id == 2
    assert partner == queries.BrokeragePartner(
        activity_id, "2025-03-14", "K Brokerage", 70000, "USD", "p1"
    )

    # A rejected pair names nothing.
    transfers.reject_pair(connection, pair_id)
    assert queries.read_brokerage_partners(connection) == {}


def test_list_pairs_lists_a_brokerage_pair_in_both_directions(
    connection, checking, brokerage
) -> None:
    """Check: the brokerage side has an activity id, its date and account name."""
    out_id = add(connection, checking, -60000, description="TO BROKER")
    in_activity = add_cash(connection, brokerage, 60000, days_after=2)
    in_id = add(connection, checking, 20000, days_after=4)
    out_activity = add_cash(
        connection, brokerage, -20000, days_after=5, action="Wire Sent"
    )
    transfers.detect_transfers(connection)

    listed = transfers.list_pairs(connection, YEAR)
    assert list(listed.columns) == transfers.PAIR_COLUMNS
    first, second = listed.to_dict("records")
    assert first["out_transaction_id"] == out_id
    assert first["in_activity_id"] == in_activity
    assert pd.isna(first["in_transaction_id"]) and pd.isna(first["out_activity_id"])
    assert first["in_txn_date"] == "2025-03-05"
    assert first["in_account_name"] == "K Brokerage"
    assert first["out_account_name"] == "K Checking"
    assert first["amount_cents"] == 60000
    assert first["made_by"] == "detected"
    assert second["out_activity_id"] == out_activity
    assert second["in_transaction_id"] == in_id
    assert second["amount_cents"] == 20000
    for column in (
        "out_transaction_id",
        "in_transaction_id",
        "out_activity_id",
        "in_activity_id",
    ):
        assert str(listed[column].dtype) == "Int64"


def test_list_pairs_shows_a_pair_whole_across_the_date_edge(
    connection, checking, brokerage
) -> None:
    """Check: either half in the dates is enough."""
    add(connection, checking, -50000)
    add_cash(connection, brokerage, 50000, days_after=3)
    transfers.detect_transfers(connection)

    bank_day = Filters(DAY, DAY)
    brokerage_day = Filters(
        DAY + datetime.timedelta(days=3), DAY + datetime.timedelta(days=3)
    )
    assert len(transfers.list_pairs(connection, bank_day)) == 1
    assert len(transfers.list_pairs(connection, brokerage_day)) == 1
    assert transfers.list_pairs(connection, Filters.for_year(2030)).empty


# --- Waiting choices with a brokerage half ------------------------------------------


def test_one_bank_row_and_two_brokerage_movements_wait(
    connection, checking, brokerage, roth
) -> None:
    """Check: nothing is stored; one group has two options."""
    out_id = add(connection, checking, -50000)
    first = add_cash(connection, brokerage, 50000, days_after=1)
    second = add_cash(connection, roth, 50000, days_after=2, action="Journal")

    assert transfers.detect_transfers(connection) == DetectionResult(0, 1)
    assert pair_records(connection) == []
    choices = transfers.list_choices(connection)
    assert list(choices.columns) == transfers.CHOICE_COLUMNS
    assert list(choices["group_number"]) == [1, 1]
    assert list(choices["out_transaction_id"]) == [out_id, out_id]
    assert sorted(choices["in_activity_id"]) == [first, second]
    assert set(choices["in_account_name"]) == {"K Brokerage", "K Roth IRA"}
    assert set(choices["in_txn_date"]) == {"2025-03-04", "2025-03-05"}


def test_one_brokerage_movement_and_two_bank_rows_wait(
    connection, checking, card, brokerage
) -> None:
    """Check: two bank rows can both be its other half."""
    first = add(connection, checking, -50000)
    second = add(connection, card, -50000, days_after=1)
    activity_id = add_cash(connection, brokerage, 50000, days_after=2)
    assert transfers.detect_transfers(connection) == DetectionResult(0, 1)
    choices = transfers.list_choices(connection)
    assert sorted(choices["out_transaction_id"]) == [first, second]
    assert set(choices["in_activity_id"]) == {activity_id}


def test_a_bank_partner_and_a_brokerage_partner_wait_together(
    connection, checking, card, brokerage
) -> None:
    """Check: neither kind wins a tie."""
    out_id = add(connection, checking, -50000)
    bank_in = add(connection, card, 50000, 1)
    activity_id = add_cash(connection, brokerage, 50000, days_after=2)
    assert transfers.detect_transfers(connection) == DetectionResult(0, 1)
    choices = transfers.list_choices(connection)
    assert len(choices) == 2
    assert sorted(choices["in_transaction_id"].dropna()) == [bank_in]
    assert sorted(choices["in_activity_id"].dropna()) == [activity_id]
    assert pair_records(connection) == []
    assert effective_row(connection, out_id)["category"] == "uncategorized"


def test_choosing_a_brokerage_candidate_pairs_it(
    connection, checking, brokerage, roth
) -> None:
    """Check: the chosen pair is confirmed by the user."""
    out_id = add(connection, checking, -50000)
    first = add_cash(connection, brokerage, 50000, days_after=1)
    second = add_cash(connection, roth, 50000, days_after=2, action="Journal")
    transfers.detect_transfers(connection)

    after = transfers.choose_pair(
        connection, CandidatePair(out_id, None, in_activity_id=second)
    )

    assert after == DetectionResult(0, 0)
    assert pair_records(connection) == [
        (out_id, None, None, second, "confirmed", "user")
    ]
    assert transfers.list_choices(connection).empty
    unpaired = connection.execute(
        "SELECT COUNT(*) FROM transfer_pairs WHERE in_activity_id = ?", (first,)
    ).fetchone()[0]
    assert unpaired == 0


def test_rejecting_a_brokerage_candidate_is_remembered_after_a_new_upload(
    connection,
) -> None:
    """Check: 'not a pair' survives uploading the same files."""
    checking_id = records.add_account(
        connection,
        "Rej Checking",
        "Test Bank",
        "p1",
        "USD",
        export_format="schwab_checking",
    )
    brokerage_id = records.add_account(
        connection,
        "Rej Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )
    checking_file = schwab_checking_file(
        [("01/10/2025", "Posted", "TO SCHWAB", "$500.00", "")]
    )
    brokerage_file = schwab_brokerage_file(
        [["01/12/2025", "Funds Received", "", "Invented", "", "", "", "$500.00"]]
    )
    uploads.load_upload(connection, checking_id, "c.csv", checking_file)
    # A second bank row of the same size makes the candidate ambiguous.
    other_checking = records.add_account(
        connection, "Rej Other", "Test Bank", "p1", "USD", account_type="savings"
    )
    records.add_transaction(
        connection, other_checking, datetime.date(2025, 1, 11), -50000, "USD", "ALSO"
    )
    uploads.load_upload(connection, brokerage_id, "b.csv", brokerage_file)
    choices = transfers.list_choices(connection)
    assert len(choices) == 2

    first_choice = choices.iloc[0]
    candidate = transfers_candidate(first_choice)
    transfers.reject_candidate(connection, candidate)
    uploads.load_upload(connection, checking_id, "c2.csv", checking_file)
    uploads.load_upload(connection, brokerage_id, "b2.csv", brokerage_file)

    rejected = [
        record for record in pair_records(connection) if record[4] == "rejected"
    ]
    assert len(rejected) == 1
    assert candidate not in transfer_search.current_candidates(connection).clear
    assert candidate not in transfer_search.current_candidates(connection).ambiguous


def transfers_candidate(choice_row) -> CandidatePair:
    """Helper: the CandidatePair a `list_choices` row describes."""

    def whole_or_none(value) -> int | None:
        return None if pd.isna(value) else int(value)

    return CandidatePair(
        whole_or_none(choice_row["out_transaction_id"]),
        whole_or_none(choice_row["in_transaction_id"]),
        whole_or_none(choice_row["out_activity_id"]),
        whole_or_none(choice_row["in_activity_id"]),
    )


def test_a_non_candidate_brokerage_pair_is_refused(
    connection, checking, brokerage
) -> None:
    """Check: choosing or rejecting something that is not a candidate stores nothing."""
    out_id = add(connection, checking, -50000)
    other = add_cash(connection, brokerage, 12345)
    pair = CandidatePair(out_id, None, in_activity_id=other)
    with pytest.raises(TransferError):
        transfers.choose_pair(connection, pair)
    with pytest.raises(TransferError):
        transfers.reject_candidate(connection, pair)
    assert pair_records(connection) == []


def test_a_checking_row_stays_in_spending_until_the_brokerage_file_arrives(
    connection,
) -> None:
    """Check: the pairing happens on the later upload."""
    checking_id = records.add_account(
        connection,
        "Late Checking",
        "Test Bank",
        "p1",
        "USD",
        export_format="schwab_checking",
    )
    brokerage_id = records.add_account(
        connection,
        "Late Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )
    uploads.load_upload(
        connection,
        checking_id,
        "c.csv",
        schwab_checking_file([("01/10/2025", "Posted", "TO SCHWAB", "$1,200.00", "")]),
    )
    assert spending_and_income(connection) == (120000, 0)

    uploads.load_upload(
        connection,
        brokerage_id,
        "b.csv",
        schwab_brokerage_file(
            [["01/11/2025", "Funds Received", "", "Invented", "", "", "", "$1,200.00"]]
        ),
    )
    assert spending_and_income(connection) == (0, 0)


def test_a_wire_sent_with_no_bank_partner_stores_nothing(connection, brokerage) -> None:
    """Check: a lone brokerage movement waits for its bank file."""
    add_cash(connection, brokerage, -90000, action="Wire Sent")
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert pair_records(connection) == []


# --- Undo ---------------------------------------------------------------------------


def snapshot(connection: sqlite3.Connection, table: str) -> list[tuple]:
    """Helper: every row of a raw table, for before-and-after comparisons."""
    # Table names cannot be `?` parameters, so only two fixed names are allowed.
    if table == "transactions":
        rows = connection.execute("SELECT * FROM transactions ORDER BY 1").fetchall()
    else:
        rows = connection.execute(
            "SELECT * FROM investment_activity ORDER BY 1"
        ).fetchall()
    return [tuple(row) for row in rows]


def test_undoing_a_brokerage_pair_restores_every_total_and_changes_no_raw_row(
    connection, checking, brokerage
) -> None:
    """Check: and the undo is remembered."""
    out_id = add(connection, checking, -50000, description="CARD PAYMENT")
    rules.add_rule(connection, "CARD PAYMENT", "groceries")
    add_cash(connection, brokerage, 50000, days_after=1)
    before_totals = spending_and_income(connection)
    before_bank = snapshot(connection, "transactions")
    before_brokerage = snapshot(connection, "investment_activity")

    transfers.detect_transfers(connection)
    assert spending_and_income(connection) == (0, 0)
    pair_id = int(transfers.list_pairs(connection, YEAR)["pair_id"][0])

    transfers.reject_pair(connection, pair_id)

    assert spending_and_income(connection) == before_totals
    assert effective_row(connection, out_id)["category"] == "groceries"
    assert snapshot(connection, "transactions") == before_bank
    assert snapshot(connection, "investment_activity") == before_brokerage

    # Never paired again, by detection or by uploading the same rows again.
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0)
    assert pair_records(connection)[0][4] == "rejected"
    with pytest.raises(TransferError):
        transfers.reject_pair(connection, pair_id)


# --- Sparkasse checking and the easybank card (euros) --------------------

# These accounts are in euros, so the totals are read in euros (the
# default reporting currency is USD, which would leave every row out).
YEAR_2026 = dataclasses.replace(Filters.for_year(2026), currency="EUR")
SPARKASSE_PAYEE = "Beguenstigter/Zahlungspflichtiger"


@pytest.fixture
def sparkasse(connection: sqlite3.Connection) -> int:
    """An invented Sparkasse checking account (p2, EUR)."""
    return records.add_account(
        connection,
        "L Town Giro",
        "Sparkasse",
        "p2",
        "EUR",
        export_format="sparkasse_checking",
        account_type="checking",
    )


@pytest.fixture
def easybank(connection: sqlite3.Connection) -> int:
    """An invented easybank credit card (p2, EUR)."""
    return records.add_account(
        connection,
        "L easybank",
        "easybank",
        "p2",
        "EUR",
        export_format="easybank_card",
        account_type="credit_card",
    )


# The card's side: a card payment arriving as money in on 05.03.2026.
CARD_PAYMENT_FILE = easybank_card_file(
    [
        (
            "111000000000000000001",
            "05.03.2026",
            "+300,00 €",
            "Gutschrift",
            "abgerechnet",
            "TEST CARD PAYMENT",
        )
    ]
)

# The checking side: the same 300.00 leaving as BARCLAYS on 04.03.26.
BARCLAYS_ROW = sparkasse_row(
    Buchungstag="04.03.26",
    Betrag="-300,00",
    **{SPARKASSE_PAYEE: "BARCLAYS", "Verwendungszweck": "Example card settlement"},
)
SPARKASSE_PAYMENT_FILE = sparkasse_checking_file([BARCLAYS_ROW])

# An unrelated direct debit of the same size, four days later: a second
# possible partner for the card row.
LOOKALIKE_ROW = sparkasse_row(
    Buchungstag="08.03.26",
    Betrag="-300,00",
    **{SPARKASSE_PAYEE: "Example Landlord", "Verwendungszweck": "Rent"},
)


def load_file(connection: sqlite3.Connection, account_id: int, data: bytes) -> None:
    """Helper: load an invented file into an account."""
    uploads.load_upload(connection, account_id, "file.csv", data)


def effective_row_by_amount(
    connection: sqlite3.Connection, account_id: int, cents: int
) -> dict:
    """Helper: the one effective row of an account with this amount."""
    ids = [
        row[0]
        for row in connection.execute(
            "SELECT transaction_id FROM transactions"
            " WHERE account_id = ? AND amount_cents = ?",
            (account_id, cents),
        )
    ]
    assert len(ids) == 1
    return effective_row(connection, ids[0])


def spending_and_income_2026(connection: sqlite3.Connection) -> tuple[int, int]:
    """Helper: (spent, earned) for 2026, in cents."""
    months = queries.get_monthly_figures(connection, YEAR_2026)
    return int(months["spent_cents"].sum()), int(months["earned_cents"].sum())


@pytest.mark.parametrize("card_file_first", [True, False])
def test_card_payment_pairs_in_either_load_order(
    connection, sparkasse, easybank, card_file_first
) -> None:
    """Check T1 and T2: BARCLAYS out and Gutschrift in pair, whichever loads first."""
    loads = [
        (easybank, CARD_PAYMENT_FILE),
        (sparkasse, SPARKASSE_PAYMENT_FILE),
    ]
    if not card_file_first:
        loads.reverse()
    load_file(connection, *loads[0])
    if not card_file_first:
        # Alone, the payment is still ordinary spending (so the check below
        # proves the pairing is what removed it).
        assert spending_and_income_2026(connection) == (30000, 0)
    load_file(connection, *loads[1])

    assert len(pair_records(connection)) == 1
    assert pair_records(connection)[0][4:] == ("confirmed", "detected")
    out_row = effective_row_by_amount(connection, sparkasse, -30000)
    in_row = effective_row_by_amount(connection, easybank, 30000)
    assert out_row["category"] == in_row["category"] == "transfer"
    assert spending_and_income_2026(connection) == (0, 0)


def test_an_ambiguous_card_payment_waits_for_a_choice(
    connection, sparkasse, easybank
) -> None:
    """Check: two possible partners means no pair until somebody picks BARCLAYS."""
    load_file(connection, easybank, CARD_PAYMENT_FILE)
    load_file(
        connection,
        sparkasse,
        sparkasse_checking_file([BARCLAYS_ROW, LOOKALIKE_ROW]),
    )

    assert pair_records(connection) == []
    choices = transfers.list_choices(connection)
    assert len(choices) == 2

    barclays_id = effective_row_by_amount(connection, easybank, 30000)["transaction_id"]
    out_ids = [
        row[0]
        for row in connection.execute(
            "SELECT transaction_id FROM transactions WHERE account_id = ?"
            " AND txn_date = '2026-03-04'",
            (sparkasse,),
        )
    ]
    transfers.choose_pair(connection, CandidatePair(out_ids[0], barclays_id))

    assert len(pair_records(connection)) == 1
    assert effective_row(connection, out_ids[0])["category"] == "transfer"
    lookalike = [
        row[0]
        for row in connection.execute(
            "SELECT transaction_id FROM transactions WHERE account_id = ?"
            " AND txn_date = '2026-03-08'",
            (sparkasse,),
        )
    ]
    assert effective_row(connection, lookalike[0])["category"] != "transfer"
    assert spending_and_income_2026(connection) == (30000, 0)


# --- Cross-currency transfers in the database ---------------------------------------
#
# A USD wire out of 1,000.00 and a EUR credit of 803.20 a day later are 0.40%
# apart at the invented rate of 1 euro = 1.25 USD.

WIRE_OUT_CENTS = -100_000
EUR_IN_CENTS = 80_320


@pytest.fixture
def euro_account(connection: sqlite3.Connection) -> int:
    """An invented EUR checking account owned by p2."""
    return records.add_account(
        connection, "L Euro", "Test Bank", "p2", "EUR", account_type="checking"
    )


@pytest.fixture
def usd_rates(connection: sqlite3.Connection) -> None:
    """Store the invented USD rate on the base day and the day after."""
    store_rates(
        connection,
        {("2025-03-03", "USD"): USD_RATE, ("2025-03-04", "USD"): USD_RATE},
    )


def add_euro(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int = EUR_IN_CENTS,
    days_after: int = 1,
) -> int:
    """Helper: add one manual EUR row."""
    when = DAY + datetime.timedelta(days=days_after)
    return records.add_transaction(
        connection, account_id, when, cents, "EUR", "EURO ROW"
    )


def test_a_cross_currency_candidate_waits_and_changes_nothing(
    connection, checking, euro_account, usd_rates
) -> None:
    """Check: nothing is stored and neither row's category moves."""
    out_id = add(connection, checking, WIRE_OUT_CENTS, description="WIRE")
    in_id = add_euro(connection, euro_account)
    before = [
        effective_row(connection, row_id)["category"] for row_id in (out_id, in_id)
    ]

    result = transfers.detect_transfers(connection)

    assert result == DetectionResult(0, 1, 0)
    assert pair_records(connection) == []
    after = [
        effective_row(connection, row_id)["category"] for row_id in (out_id, in_id)
    ]
    assert after == before


def test_a_brokerage_wire_out_and_a_euro_credit_wait_too(
    connection, brokerage, euro_account, usd_rates
) -> None:
    """Check: a brokerage half may be one side of a cross-currency candidate."""
    activity_id = add_cash(connection, brokerage, WIRE_OUT_CENTS, action="Wire Sent")
    in_id = add_euro(connection, euro_account)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 1, 0)
    choices = transfers.list_choices(connection)
    assert transfers_candidate(choices.iloc[0]) == CandidatePair(
        None, in_id, out_activity_id=activity_id
    )


def test_the_waiting_choice_shows_both_amounts_the_rate_date_and_the_gap(
    connection, checking, card, euro_account, usd_rates
) -> None:
    """Check: the new columns are filled for cross-currency, empty for same-currency."""
    out_id = add(connection, checking, WIRE_OUT_CENTS)
    in_id = add_euro(connection, euro_account)
    # A same-currency pair that shares no row stays clear, so add an
    # ambiguous same-currency one: one out with two matching ins.
    same_out = add(connection, checking, -50000, days_after=20)
    add(connection, card, 50000, days_after=21)
    add(connection, card, 50000, days_after=22)

    transfers.detect_transfers(connection)
    choices = transfers.list_choices(connection)
    assert list(choices.columns) == transfers.CHOICE_COLUMNS

    cross = choices[choices["in_transaction_id"] == in_id].iloc[0]
    assert cross["out_transaction_id"] == out_id
    assert cross["out_amount_cents"] == WIRE_OUT_CENTS
    assert cross["out_currency"] == "USD"
    assert (cross["amount_cents"], cross["currency"]) == (EUR_IN_CENTS, "EUR")
    assert cross["rate_date"] == "2025-03-03"
    assert cross["gap_basis_points"] == 40

    same = choices[choices["out_transaction_id"] == same_out]
    assert len(same) == 2
    assert same["rate_date"].isna().all()
    assert same["gap_basis_points"].isna().all()
    assert str(choices["gap_basis_points"].dtype) == "Int64"


def income_in_dollars(connection: sqlite3.Connection) -> int:
    """Helper: 2025 income in the reporting currency (USD), in cents."""
    return spending_and_income(connection)[1]


def test_choosing_a_cross_currency_pair_removes_the_euro_row_from_income(
    connection, checking, euro_account, usd_rates
) -> None:
    """Check: confirming makes the EUR row a transfer."""
    out_id = add(connection, checking, WIRE_OUT_CENTS)
    in_id = add_euro(connection, euro_account)
    assert income_in_dollars(connection) == 100_400

    transfers.choose_pair(connection, CandidatePair(out_id, in_id))

    assert effective_row(connection, in_id)["category"] == "transfer"
    assert income_in_dollars(connection) == 0
    assert pair_records(connection) == [
        (out_id, in_id, None, None, "confirmed", "user")
    ]


def test_rejecting_a_cross_currency_candidate_is_remembered_after_a_new_upload(
    connection, euro_account, usd_rates
) -> None:
    """Check: the EUR row stays income and the pair never comes back."""
    checking_id = records.add_account(
        connection,
        "Up Checking",
        "Test Bank",
        "p1",
        "USD",
        export_format="schwab_checking",
    )
    csv_file = schwab_checking_file(
        [("03/03/2025", "Posted", "WIRE OUT", "$1,000.00", "")]
    )
    uploads.load_upload(connection, checking_id, "c.csv", csv_file)
    add_euro(connection, euro_account)
    transfers.detect_transfers(connection)
    candidate = transfers_candidate(transfers.list_choices(connection).iloc[0])

    transfers.reject_candidate(connection, candidate)
    uploads.load_upload(connection, checking_id, "c2.csv", csv_file)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 0, 0)
    assert transfers.list_choices(connection).empty
    assert income_in_dollars(connection) == 100_400


def test_undoing_a_confirmed_cross_currency_pair_restores_income_for_good(
    connection, checking, euro_account, usd_rates
) -> None:
    """Check: undo works for cross-currency, and the pair is not offered again."""
    out_id = add(connection, checking, WIRE_OUT_CENTS)
    in_id = add_euro(connection, euro_account)
    transfers.choose_pair(connection, CandidatePair(out_id, in_id))
    pair_id = int(transfers.list_pairs(connection, YEAR).iloc[0]["pair_id"])

    transfers.reject_pair(connection, pair_id)

    assert income_in_dollars(connection) == 100_400
    assert transfers.detect_transfers(connection) == DetectionResult(0, 0, 0)


def test_two_euro_credits_in_range_form_one_group_and_choosing_one_drops_the_other(
    connection, checking, euro_account, usd_rates
) -> None:
    """Check: both candidates share the out row, so they are one choice."""
    out_id = add(connection, checking, WIRE_OUT_CENTS)
    first = add_euro(connection, euro_account)
    second = add_euro(connection, euro_account, cents=80_400, days_after=2)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 1, 0)
    choices = transfers.list_choices(connection)
    assert list(choices["group_number"]) == [1, 1]

    transfers.choose_pair(connection, CandidatePair(out_id, first))
    assert transfers.list_choices(connection).empty
    assert effective_row(connection, second)["category"] != "transfer"


def test_a_stored_cross_currency_candidate_holds_back_a_same_currency_pair(
    connection, checking, card, euro_account, usd_rates
) -> None:
    """Check: sharing a row makes the same-currency pair wait too."""
    add(connection, checking, WIRE_OUT_CENTS)
    add(connection, card, 100_000, days_after=1)
    add_euro(connection, euro_account)

    assert transfers.detect_transfers(connection) == DetectionResult(0, 1, 0)
    assert pair_records(connection) == []
    assert len(transfers.list_choices(connection)) == 2


def test_a_missing_rate_is_reported_not_guessed(
    connection, checking, euro_account
) -> None:
    """Check: no stored rate -> no candidate and one unchecked row."""
    add(connection, checking, WIRE_OUT_CENTS)
    add_euro(connection, euro_account)

    result = transfers.detect_transfers(connection)
    assert result == DetectionResult(0, 0, 1)
    waiting = transfers.get_waiting_choices(connection)
    assert waiting.rows_without_rate == 1
    assert waiting.choices.empty
    assert DetectionResult(2, 1).rows_without_rate == 0


def test_detection_never_reaches_the_internet(
    connection, checking, euro_account, monkeypatch
) -> None:
    """Check: matching only reads stored rates."""
    import urllib.request

    def refuse(*args, **kwargs):
        raise AssertionError("matching must not use the internet")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    add(connection, checking, WIRE_OUT_CENTS)
    add_euro(connection, euro_account)
    transfers.detect_transfers(connection)
    transfers.list_choices(connection)


@pytest.mark.parametrize(
    ("out_cents", "in_cents", "in_currency", "allowed"),
    [
        (-100_000, 80_320, "EUR", True),  # different currencies, any amounts
        (-100_000, 100_000, "USD", True),  # same currency, exactly opposite
        (-100_000, 99_999, "USD", False),  # same currency, not opposite
        (-100_000, -80_320, "EUR", False),  # money in must be money in
    ],
)
def test_the_database_last_line_of_defence_for_pairs(
    connection, checking, euro_account, out_cents, in_cents, in_currency, allowed
) -> None:
    """Check: the database allows a cross-currency pair, nothing sloppier."""
    out_id = add(connection, checking, out_cents)
    when = DAY + datetime.timedelta(days=1)
    in_account = checking if in_currency == "USD" else euro_account
    if in_currency == "USD":
        in_account = records.add_account(
            connection, "K Other", "Test Bank", "p1", "USD", account_type="savings"
        )
    in_id = records.add_transaction(
        connection, in_account, when, in_cents, in_currency, "IN"
    )
    insert = (
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')"
    )
    if allowed:
        connection.execute(insert, (out_id, in_id))
        return
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(insert, (out_id, in_id))
