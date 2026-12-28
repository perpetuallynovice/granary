"""Tests for the balance-history math (`finance/balance_history.py`).

Every account, day and amount here is invented. Each expected balance is worked
out by hand in the test's comments, so a reader can follow it to the cent.
"""

import datetime

import pytest

from finance import balance_history as bh

ACCOUNT = 7


def day(month: int, day_of_month: int, year: int = 2025) -> datetime.date:
    """Helper: a date in 2025 unless another year is given."""
    return datetime.date(year, month, day_of_month)


def saved(when: datetime.date, cents: int, proven: bool = True) -> bh.KnownValue:
    """Helper: a balance a sync saved."""
    return bh.KnownValue(when, cents, "USD", bh.HOW_SAVED, proven)


def typed(when: datetime.date, cents: int) -> bh.KnownValue:
    """Helper: a value typed by hand (always proven)."""
    return bh.KnownValue(when, cents, "USD", bh.HOW_TYPED, True)


def bank(known: list[bh.KnownValue], changes: dict) -> bh.AccountHistory:
    """Helper: a checking account's history."""
    history = bh.make_history(ACCOUNT, "USD", False, known, changes)
    assert history is not None
    return history


def brokerage(known: list[bh.KnownValue], moves: dict) -> bh.AccountHistory:
    """Helper: a brokerage account's history."""
    history = bh.make_history(ACCOUNT, "USD", True, known, moves)
    assert history is not None
    return history


def balance(history: bh.AccountHistory, when: datetime.date) -> int | None:
    """Helper: just the cents on one day, or None."""
    found = bh.balance_on(history, when)
    return None if found is None else found.balance_cents


def every_day(first: datetime.date, last: datetime.date) -> list[datetime.date]:
    """Helper: every day from `first` to `last`, both included."""
    return [
        first + datetime.timedelta(days=offset)
        for offset in range((last - first).days + 1)
    ]


# --- Known values ------------------------------------------------------------------


def test_a_saved_balance_beats_a_typed_value_on_the_same_day() -> None:
    """Check: the typed value of that day is dropped."""
    picked = bh.pick_known_values([saved(day(3, 31), 100)], [typed(day(3, 31), 999)])
    assert picked == [saved(day(3, 31), 100)]


def test_two_saved_balances_on_one_day_keep_the_one_given_last() -> None:
    """Check: the later fetch wins."""
    picked = bh.pick_known_values([saved(day(3, 31), 1), saved(day(3, 31), 2)], [])
    assert [value.balance_cents for value in picked] == [2]


def test_known_values_come_out_ordered_by_day() -> None:
    """Check: oldest first, both kinds mixed."""
    picked = bh.pick_known_values(
        [saved(day(5, 1), 5), saved(day(1, 1), 1)], [typed(day(3, 1), 3)]
    )
    assert [value.day for value in picked] == [day(1, 1), day(3, 1), day(5, 1)]
    assert [value.how for value in picked] == ["saved", "typed", "saved"]


def test_an_account_with_no_known_value_has_no_history() -> None:
    """Check: an account with no known value has no history."""
    assert bh.make_history(ACCOUNT, "USD", False, [], {day(3, 1): -500}) is None


def test_typed_and_estimated_are_the_estimates() -> None:
    """Check: the kinds Overview draws hatched."""
    kinds = {
        how: bh.DailyBalance(1, day(1, 1), 0, "USD", how, True).is_estimate
        for how in bh.HOW_TEXT
    }
    assert kinds == {
        "saved": False,
        "worked_out": False,
        "typed": True,
        "estimated": True,
    }


# --- Checking, savings and cards ---------------------------------------------------


def test_it_works_back_from_a_saved_balance() -> None:
    """Check: 1,000.00 on 31 March; -200.00 on 20 March, +50.00 on 25 March."""
    history = bank(
        [saved(day(3, 31), 100_000)], {day(3, 20): -20_000, day(3, 25): 5_000}
    )

    on_31 = bh.balance_on(history, day(3, 31))
    on_24 = bh.balance_on(history, day(3, 24))
    assert (on_31.balance_cents, on_31.how) == (100_000, "saved")
    # 1,000.00 - 50.00 = 950.00
    assert (on_24.balance_cents, on_24.how) == (95_000, "worked_out")
    # 950.00 + 200.00 = 1,150.00, on the day of the oldest row
    assert balance(history, day(3, 20)) == 95_000
    assert balance(history, day(3, 19)) is None


def test_the_oldest_row_day_and_the_day_before_it() -> None:
    """Check: history starts on the oldest row; the day before has none.

    The row on 20 March is already in the balance at the END of 20 March, so
    19 March would be 1,150.00, but no file reaches back that far.
    """
    history = bank(
        [saved(day(3, 31), 100_000)], {day(3, 20): -20_000, day(3, 25): 5_000}
    )
    assert history.first_day == day(3, 20)
    assert balance(history, day(3, 20)) == 95_000


def test_a_day_before_the_oldest_row_is_worked_back_through_it() -> None:
    """Check: 19 March = 1,150.00 when a row is older."""
    history = bank(
        [saved(day(3, 31), 100_000)],
        {day(3, 1): -1, day(3, 20): -20_000, day(3, 25): 5_000},
    )
    # 1,000.00 - 50.00 + 200.00 = 1,150.00
    assert balance(history, day(3, 19)) == 115_000


def test_each_day_uses_the_nearest_later_saved_balance() -> None:
    """Check: days 11-19 work back from the 20th; days before 10th from the 10th."""
    # The rows say 10 -> 20 March is +300; the saved balances say +250. The
    # mismatch stays between them instead of running back through history.
    history = bank(
        [saved(day(3, 10), 10_000), saved(day(3, 20), 10_250)],
        {day(3, 5): -400, day(3, 15): 300},
    )
    # From the 20th: 10,250 - 300 (the row on the 15th) = 9,950.
    assert balance(history, day(3, 11)) == 9_950
    assert balance(history, day(3, 14)) == 9_950
    # From the 20th, the 15th's row is already in: 10,250.
    assert balance(history, day(3, 15)) == 10_250
    # From the 10th: 10,000, and before the 5th's row 10,400.
    assert balance(history, day(3, 9)) == 10_000
    assert balance(history, day(3, 5)) == 10_000
    assert history.first_day == day(3, 5)


def test_rows_after_the_last_saved_balance_work_forward() -> None:
    """Check: an upload after syncing stopped; the last day is the newest row."""
    history = bank([saved(day(3, 31), 100_000)], {day(4, 3): -2_500, day(4, 9): 1_001})
    after = bh.balance_on(history, day(4, 5))
    assert (after.balance_cents, after.how) == (97_500, "worked_out")
    assert balance(history, day(4, 9)) == 98_501
    assert history.last_day == day(4, 9)
    assert balance(history, day(4, 10)) is None


def test_a_saved_balance_newer_than_every_row_sets_the_last_day() -> None:
    """Check: whichever is later."""
    history = bank([saved(day(4, 30), 500)], {day(4, 3): -2_500})
    assert (history.first_day, history.last_day) == (day(4, 3), day(4, 30))
    assert balance(history, day(4, 2)) is None
    assert balance(history, day(5, 1)) is None


def test_a_typed_anchor_gives_estimates() -> None:
    """Check: days worked out from a typed value are estimates."""
    history = bank([typed(day(6, 30), 50_000)], {day(6, 10): -1_234})
    on_typed_day = bh.balance_on(history, day(6, 30))
    before = bh.balance_on(history, day(6, 9))
    assert (on_typed_day.how, on_typed_day.is_estimate) == ("typed", True)
    assert before is None  # the oldest row is on the 10th
    on_tenth = bh.balance_on(history, day(6, 10))
    assert (on_tenth.balance_cents, on_tenth.how) == (50_000, "estimated")


def test_an_unproven_anchor_marks_every_day_worked_from_it() -> None:
    """Check: an unproven anchor marks every day worked from it."""
    history = bank(
        [saved(day(3, 10), 1_000, proven=False), saved(day(3, 20), 2_000)],
        {day(3, 1): -5, day(3, 25): 7},
    )
    assert bh.balance_on(history, day(3, 5)).signs_proven is False
    assert bh.balance_on(history, day(3, 10)).signs_proven is False
    assert bh.balance_on(history, day(3, 15)).signs_proven is True
    assert bh.balance_on(history, day(3, 25)).signs_proven is True


def test_odd_cents_are_kept_exactly() -> None:
    """Check: sums to the cent, every day against a hand-worked list."""
    rows = {day(1, 2): -1, day(1, 3): 333, day(1, 5): -10_007}
    history = bank([saved(day(1, 6), 99_999)], rows)
    by_hand = {
        day(1, 6): 99_999,
        day(1, 5): 99_999,  # the row on the 5th is in this balance
        day(1, 4): 99_999 + 10_007,
        day(1, 3): 99_999 + 10_007,
        day(1, 2): 99_999 + 10_007 - 333,
    }
    assert {when: balance(history, when) for when in by_hand} == by_hand


def test_a_card_balance_owed_stays_negative() -> None:
    """Check: the sign rule, a card owes money; purchases make it more negative."""
    history = bank([saved(day(3, 31), -48_275)], {day(3, 30): -2_500, day(3, 31): -100})
    # Before the purchases of the 30th and 31st, less was owed.
    assert balance(history, day(3, 30)) == -48_175
    # The end of the 30th already holds the 30th's purchase: -48,275 + 100.
    assert balance(history, day(3, 31)) == -48_275


# --- month ends --------------------------------------------------------------------


def test_month_ends_list_each_month_and_the_last_part_month() -> None:
    """Check: the last day of each month, then `last_day` itself."""
    assert bh.month_ends(day(1, 15), day(3, 10)) == [day(1, 31), day(2, 28), day(3, 10)]
    assert bh.month_ends(day(2, 1, 2024), day(2, 29, 2024)) == [day(2, 29, 2024)]
    assert bh.month_ends(day(12, 31, 2024), day(1, 1)) == [day(12, 31, 2024), day(1, 1)]
    assert bh.month_ends(day(3, 1), day(2, 1)) == []


# --- Brokerage ---------------------------------------------------------------------


def test_brokerage_days_between_two_typed_values() -> None:
    """Check: 10,000 on 1 March, 13,000 on 31 March, 2,000 received on 11 March."""
    history = brokerage(
        [typed(day(3, 1), 1_000_000), saved(day(3, 31), 1_300_000)],
        {day(3, 11): 200_000},
    )
    [stretch] = bh.brokerage_stretches(history)
    assert (stretch.money_moved_cents, stretch.market_movement_cents) == (
        200_000,
        100_000,
    )
    # 10,000.00 + 2,000.00 + 1,000.00 x 10/30 = 12,333.33
    eleventh = bh.balance_on(history, day(3, 11))
    assert (eleventh.balance_cents, eleventh.how) == (1_233_333, "estimated")
    assert eleventh.is_estimate
    # The day before the deposit: 10,000.00 + 1,000.00 x 9/30 = 10,300.00
    assert balance(history, day(3, 10)) == 1_030_000


@pytest.mark.parametrize("length", [1, 3, 7, 31])
@pytest.mark.parametrize(
    ("start_cents", "end_cents", "moves"),
    [
        (1_000_001, 1_000_000, {}),  # one cent lost
        (333_333, 1_000_000, {1: 1}),
        (500_000, 123_457, {1: -100_000}),  # a withdrawal and a market fall
        (10_000, 10_007, {}),  # 7 cents over a long stretch
    ],
)
def test_every_stretch_ends_exactly_on_its_later_value(
    length: int, start_cents: int, end_cents: int, moves: dict
) -> None:
    """Check: for awkward cents and lengths."""
    start = day(1, 1)
    end = start + datetime.timedelta(days=length)
    changes = {
        start + datetime.timedelta(days=offset): c for offset, c in moves.items()
    }
    history = brokerage([saved(start, start_cents), saved(end, end_cents)], changes)

    [stretch] = bh.brokerage_stretches(history)
    assert (
        stretch.money_moved_cents + stretch.market_movement_cents
        == end_cents - start_cents
    )
    for when in every_day(start, end):
        assert isinstance(balance(history, when), int)
    assert balance(history, end) == end_cents


def test_negative_market_movement_and_a_withdrawal() -> None:
    """Check: a fall in the market and money taken out, each day by hand."""
    # 1,000.00 on 1 June, 500.00 taken out on 3 June, 400.00 on 5 June.
    # Money moved -500.00; market 400 - 1,000 + 500 = -100.00, -25.00 a day.
    history = brokerage(
        [saved(day(6, 1), 100_000), saved(day(6, 5), 40_000)], {day(6, 3): -50_000}
    )
    by_hand = {
        day(6, 1): 100_000,
        day(6, 2): 100_000 - 2_500,
        day(6, 3): 100_000 - 50_000 - 5_000,
        day(6, 4): 100_000 - 50_000 - 7_500,
        day(6, 5): 40_000,
    }
    assert {when: balance(history, when) for when in by_hand} == by_hand
    [stretch] = bh.brokerage_stretches(history)
    assert stretch.market_movement_cents == -10_000


def test_no_brokerage_value_before_the_first_or_after_the_last_known() -> None:
    """Check: no brokerage value before the first or after the last known."""
    history = brokerage(
        [saved(day(3, 1), 100), saved(day(3, 31), 200)], {day(2, 20): 50, day(4, 2): 9}
    )
    assert balance(history, day(2, 28)) is None
    assert balance(history, day(4, 1)) is None
    assert (history.first_day, history.last_day) == (day(3, 1), day(3, 31))


def test_a_one_day_stretch_has_nothing_in_between() -> None:
    """Check: two known values on neighbouring days are both used as they are."""
    history = brokerage([typed(day(3, 1), 100), typed(day(3, 2), 250)], {day(3, 2): 50})
    assert [balance(history, when) for when in (day(3, 1), day(3, 2))] == [100, 250]
    [stretch] = bh.brokerage_stretches(history)
    assert (stretch.money_moved_cents, stretch.market_movement_cents) == (50, 100)


def test_one_known_value_alone_is_its_only_day() -> None:
    """Check: a manual brokerage with one typed value."""
    history = brokerage([typed(day(3, 1), 100)], {})
    assert balance(history, day(3, 1)) == 100
    assert balance(history, day(3, 2)) is None
    assert bh.brokerage_stretches(history) == []


def test_an_unproven_end_marks_the_whole_stretch() -> None:
    """Check: an estimate is proven only when both ends are."""
    history = brokerage(
        [
            saved(day(3, 1), 100),
            saved(day(3, 11), 200, proven=False),
            saved(day(3, 21), 300),
        ],
        {},
    )
    assert bh.balance_on(history, day(3, 5)).signs_proven is False
    assert bh.balance_on(history, day(3, 11)).signs_proven is False
    assert bh.balance_on(history, day(3, 15)).signs_proven is False
    assert bh.balance_on(history, day(3, 21)).signs_proven is True


def test_money_moved_plus_market_equals_the_change_in_every_stretch() -> None:
    """Check: over several stretches."""
    history = brokerage(
        [saved(day(1, 1), 0), typed(day(2, 1), 99_999), saved(day(3, 1), 50_001)],
        {day(1, 10): 100_000, day(2, 14): -60_000, day(3, 1): 7},
    )
    stretches = bh.brokerage_stretches(history)
    assert [s.money_moved_cents for s in stretches] == [100_000, -59_993]
    for stretch in stretches:
        total = stretch.money_moved_cents + stretch.market_movement_cents
        assert total == stretch.end.balance_cents - stretch.start.balance_cents


def test_brokerage_values_are_saved_or_typed_on_their_own_days() -> None:
    """Check: known days keep their kind."""
    history = brokerage([typed(day(3, 1), 100), saved(day(3, 31), 200)], {})
    assert bh.balance_on(history, day(3, 1)).how == "typed"
    assert bh.balance_on(history, day(3, 31)).how == "saved"


# --- saved balances that disagree (for the report) ---------------------------------


def test_a_saved_balance_that_disagrees_is_listed_with_both_amounts() -> None:
    """Check: a saved balance that disagrees is listed with both amounts."""
    history = bank(
        [
            saved(day(3, 10), 10_000),
            saved(day(3, 20), 10_250),
            saved(day(3, 25), 10_250),
        ],
        {day(3, 15): 300},
    )
    assert bh.saved_mismatches(history) == [
        bh.Mismatch(day(3, 10), "USD", 10_000, 9_950, 50, signs_proven=True)
    ]


def test_a_mismatch_with_an_unproven_end_is_not_proven() -> None:
    """Check: either saved balance compared being unproven marks it."""
    history = bank(
        [saved(day(3, 10), 10_000), saved(day(3, 20), 10_250, proven=False)],
        {day(3, 15): 300},
    )
    [mismatch] = bh.saved_mismatches(history)
    assert mismatch.signs_proven is False


def test_typed_values_and_brokerage_have_no_mismatches() -> None:
    """Check: only saved balances are compared; brokerage moves with the market."""
    bank_history = bank([typed(day(3, 10), 1), saved(day(3, 20), 5)], {})
    broker_history = brokerage([saved(day(3, 10), 1), saved(day(3, 20), 5)], {})
    assert bh.saved_mismatches(bank_history) == []
    assert bh.saved_mismatches(broker_history) == []
