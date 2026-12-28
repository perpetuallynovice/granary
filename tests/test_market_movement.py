"""Tests for `finance/market_movement.py`: money added against what the market did.

Every kind of movement has an example here, to the cent. All figures are invented.
"""

import datetime
import random

import pytest

from finance import investments, market_movement
from finance.balance_history import HOW_SAVED, HOW_TYPED, KnownValue
from finance.market_movement import (
    NOT_IN_FILES,
    ROW_WITHOUT_AMOUNT,
    SHARES_MOVED,
    UNKNOWN_ACTION,
    AccountChange,
    Activity,
)

YEAR_START = datetime.date(2026, 1, 1)
YEAR_END = datetime.date(2026, 12, 31)
WHOLE_YEAR = [(datetime.date(2025, 12, 1), YEAR_END)]


def day(text: str) -> datetime.date:
    """Read a day of 2026 written as "06-30"."""
    return datetime.date.fromisoformat(f"2026-{text}")


def value(
    text: str, cents: int, how: str = HOW_TYPED, proven: bool = True
) -> KnownValue:
    """Build a known value in dollars."""
    return KnownValue(day(text), cents, "USD", how, proven)


def row(
    text: str,
    action: str,
    cents: int | None,
    symbol: str = "",
    shares: int | None = None,
) -> Activity:
    """Build a row, in the group its action belongs to."""
    quantity = None if shares is None else shares * 10_000
    group = investments.action_group(action, symbol, quantity, cents)
    return Activity(day(text), action, group, symbol, quantity, cents)


def change_of(
    values: list[KnownValue],
    rows: list[Activity],
    known: list | None = None,
    start: datetime.date = YEAR_START,
    end: datetime.date = YEAR_END,
) -> AccountChange:
    """Sort the stretches and add them up, with every day in the files if not said."""
    days = WHOLE_YEAR if known is None else known
    stretches = market_movement.sort_stretches(values, rows, days)
    change = market_movement.account_change(stretches, start, end)
    assert change is not None
    assert_adds_up(change)
    return change


def assert_adds_up(change: AccountChange) -> None:
    """First + added - taken out + movement + not sorted is exactly the last value."""
    not_sorted = sum(part.cents for part in change.not_sorted)
    assert (
        change.first.balance_cents
        + change.added_cents
        - change.taken_out_cents
        + change.movement_cents
        + not_sorted
        == change.last.balance_cents
    )
    assert change.movement_cents == (
        change.dividends_cents + change.fees_cents + change.prices_cents
    )


def figures(change: AccountChange) -> tuple[int, int, int, int, int, int]:
    """Give added, taken out, movement, dividends, fees and prices."""
    return (
        change.added_cents,
        change.taken_out_cents,
        change.movement_cents,
        change.dividends_cents,
        change.fees_cents,
        change.prices_cents,
    )


# --- The examples --------------------------------

EXAMPLES = {
    "deposit": (
        [value("01-02", 1_000_000), value("06-30", 1_260_000)],
        [row("03-10", "Funds Received", 200_000)],
        (200_000, 0, 60_000, 0, 0, 60_000),
    ),
    "withdrawal with a fee": (
        [value("01-02", 1_000_000), value("06-30", 790_000)],
        [
            row("03-10", "Wire Sent", -200_000),
            row("03-10", "Service Fee", -2_500),
        ],
        (0, 200_000, -10_000, 0, -2_500, -7_500),
    ),
    "from checking": (
        [value("01-02", 500_000), value("06-30", 550_000)],
        [row("03-10", "Funds Received", 50_000)],
        (50_000, 0, 0, 0, 0, 0),
    ),
    "brokerage to Roth, the brokerage": (
        [value("01-02", 500_000), value("06-30", 452_000)],
        [row("03-10", "Journal", -50_000)],
        (0, 50_000, 2_000, 0, 0, 2_000),
    ),
    "brokerage to Roth, the Roth": (
        [value("01-02", 600_000), value("06-30", 656_000)],
        [row("03-10", "Journal", 50_000)],
        (50_000, 0, 6_000, 0, 0, 6_000),
    ),
    "dividend in cash": (
        [value("01-02", 1_000_000), value("06-30", 1_060_000)],
        [row("03-10", "Cash Dividend", 4_500, "AAA1")],
        (0, 0, 60_000, 4_500, 0, 55_500),
    ),
    "reinvested dividend": (
        [value("01-02", 100_000), value("06-30", 100_321)],
        [
            row("03-10", "Reinvest Dividend", 321, "MMF1"),
            row("03-10", "Reinvest Shares", -321, "MMF1", 3),
        ],
        (0, 0, 321, 321, 0, 0),
    ),
    "selling": (
        [value("01-02", 1_000_000), value("06-30", 1_000_000)],
        [row("03-10", "Sell", 150_000, "AAA1", 12)],
        (0, 0, 0, 0, 0, 0),
    ),
    "shares swapped, with a little cash": (
        [value("05-31", 1_000_000), value("06-30", 1_015_000)],
        [
            row("06-10", "Stock Merger", None, "AAA1", -40),
            row("06-10", "Stock Merger", None, "BBB1", 22),
            row("06-10", "Cash In Lieu", 1_840, "BBB1"),
        ],
        (0, 0, 15_000, 0, 0, 15_000),
    ),
    "shares paid out in cash": (
        [value("07-31", 1_000_000), value("08-31", 1_007_500)],
        [
            row("08-05", "Cash Merger", 106_000, "CCC1"),
            row("08-05", "Cash Merger Adj", None, "CCC1", -50),
        ],
        (0, 0, 7_500, 0, 0, 7_500),
    ),
    "a merger and a deposit in one stretch": (
        [value("07-31", 1_000_000), value("08-31", 1_057_500)],
        [
            row("08-05", "Cash Merger", 106_000, "CCC1"),
            row("08-05", "Cash Merger Adj", None, "CCC1", -50),
            row("08-20", "Funds Received", 50_000),
        ],
        (50_000, 0, 7_500, 0, 0, 7_500),
    ),
    "a stock split": (
        [value("07-31", 1_000_000), value("08-31", 1_001_000)],
        [row("08-05", "Stock Split", None, "AAA1", 5)],
        (0, 0, 1_000, 0, 0, 1_000),
    ),
}


@pytest.mark.parametrize("name", EXAMPLES)
def test_the_examples(name: str) -> None:
    """Each example gives the figures worked out by hand, all of it sorted."""
    values, rows, expected = EXAMPLES[name]

    change = change_of(values, rows)

    assert figures(change) == expected
    assert change.not_sorted == ()
    assert change.sorted_up_to == values[-1]


def test_the_quiet_account_before_and_after_its_day_is_set() -> None:
    """With the last row's date it is not sorted; with Nov 16 it is, to the cent."""
    values = [value("08-31", 784_000), value("11-16", 802_000)]
    rows = [row("09-28", "Cash Dividend", 3_600, "DDD1")]

    before = change_of(values, rows, [(day("03-01"), day("09-28"))])
    after = change_of(values, rows, [(day("03-01"), day("11-16"))])

    [part] = before.not_sorted
    assert (part.cents, before.movement_cents, before.sorted_up_to) == (18_000, 0, None)
    assert [reason.kind for reason in part.reasons] == [NOT_IN_FILES]
    assert part.reasons[0].days == ((day("09-29"), day("11-16")),)
    assert figures(after) == (0, 0, 18_000, 3_600, 0, 14_400)


def test_what_came_after_the_last_file_is_one_part() -> None:
    """The $10 since Dec 24 stand apart: 7,200 + 1,500 + 930 + 10 = 9,640."""
    values = [
        value("01-15", 720_000),
        value("12-24", 963_000, HOW_SAVED),
        value("12-25", 963_700, HOW_SAVED),
        value("12-26", 964_000, HOW_SAVED),
    ]
    rows = [
        row("03-10", "Funds Received", 150_000),
        row("04-10", "Cash Dividend", 12_400, "AAA1"),
        row("05-10", "Service Fee", -2_500),
    ]

    change = change_of(values, rows, [(day("01-01"), day("12-24"))])

    assert figures(change) == (150_000, 0, 93_000, 12_400, -2_500, 83_100)
    assert change.sorted_up_to == values[1]
    [part] = change.not_sorted
    assert (part.start.day, part.end.day, part.cents) == (
        day("12-24"),
        day("12-26"),
        1_000,
    )
    # The two days are named as one range, not one by one.
    assert part.reasons[0].days == ((day("12-25"), day("12-26")),)


# --- Why a stretch is not sorted --------------------


@pytest.mark.parametrize(
    ("rows", "kind", "names"),
    [
        ([row("03-10", "Journal", None, "AAA1", 5)], SHARES_MOVED, ()),
        (
            [row("03-10", "Invented Action", 500, "AAA1")],
            UNKNOWN_ACTION,
            ("Invented Action",),
        ),
        # A Journal of a shape that is not understood is named "Journal".
        ([row("03-10", "Journal", 500, "AAA1")], UNKNOWN_ACTION, ("Journal",)),
        ([row("03-10", "Funds Received", None)], ROW_WITHOUT_AMOUNT, ()),
        ([row("03-10", "Cash Dividend", None, "AAA1")], ROW_WITHOUT_AMOUNT, ()),
        ([row("03-10", "Service Fee", None)], ROW_WITHOUT_AMOUNT, ()),
    ],
)
def test_reasons(rows: list[Activity], kind: str, names: tuple[str, ...]) -> None:
    """Each reason leaves the whole stretch out, and says why."""
    change = change_of([value("01-02", 100_000), value("06-30", 130_000)], rows)

    assert figures(change) == (0, 0, 0, 0, 0, 0)
    [part] = change.not_sorted
    assert part.cents == 30_000
    assert [(reason.kind, reason.names) for reason in part.reasons] == [(kind, names)]


@pytest.mark.parametrize(
    "action",
    [
        "Qualified Dividend",
        "Credit Interest",
        "Long Term Cap Gain Reinvest",
        "Short Term Cap Gain Reinvest",
        "Pr Yr Long Term Cap Gain",
        "Pr Yr Short Term Cap Gain",
    ],
)
def test_dividends_and_interest_under_their_other_names(action: str) -> None:
    """$12.34 of it is market movement, under Dividends, and never money added."""
    values = [value("03-01", 100_000), value("03-31", 102_000)]
    change = change_of(values, [row("03-10", action, 1_234, "AAA1")])

    assert_adds_up(change)
    assert change.not_sorted == ()
    assert (change.added_cents, change.taken_out_cents) == (0, 0)
    assert (change.movement_cents, change.dividends_cents) == (2_000, 1_234)
    assert change.prices_cents == 766


def test_a_moneylink_deposit_is_money_added() -> None:
    """A deposit of $500.05 from an employer is no market gain."""
    values = [value("03-01", 100_000), value("03-31", 152_000)]
    change = change_of(values, [row("03-10", "MoneyLink Deposit", 50_005)])

    assert_adds_up(change)
    assert change.not_sorted == ()
    assert (change.added_cents, change.movement_cents) == (50_005, 1_995)
    assert change.dividends_cents == 0


def test_a_buy_without_an_amount_is_no_reason() -> None:
    """Buying never changes the figures, so its missing amount does not matter."""
    change = change_of(
        [value("01-02", 100_000), value("06-30", 130_000)],
        [row("03-10", "Buy", None, "AAA1", 5)],
    )

    assert change.not_sorted == ()
    assert change.movement_cents == 30_000


@pytest.mark.parametrize(
    ("back_on", "shares_back", "symbol", "is_sorted"),
    [
        ("03-10", -5, "AAA1", True),
        ("03-11", -5, "AAA1", False),
        ("03-10", -4, "AAA1", False),
        ("03-10", -5, "BBB1", False),
    ],
)
def test_shares_that_return_on_the_same_day(
    back_on: str, shares_back: int, symbol: str, is_sorted: bool
) -> None:
    """Only the same shares, all of them, on the same day do not matter."""
    rows = [
        row("03-10", "Journal", None, "AAA1", 5),
        row(back_on, "Journal", None, symbol, shares_back),
    ]

    change = change_of([value("01-02", 100_000), value("06-30", 130_000)], rows)

    assert (change.not_sorted == ()) is is_sorted


def test_a_gap_between_two_files_is_named() -> None:
    """The stretch over the gap is left out; the ones around it are sorted."""
    values = [
        value("01-02", 100_000),
        value("03-01", 110_000),
        value("04-01", 122_000),
        value("06-30", 125_000),
    ]
    known = [(day("01-01"), day("03-03")), (day("03-21"), day("12-31"))]
    # A row in the stretch that is left out counts nowhere.
    rows = [row("03-25", "Funds Received", 5_000), row("05-05", "Wire Sent", -1_000)]

    change = change_of(values, rows, known)

    assert figures(change) == (0, 1_000, 14_000, 0, 0, 14_000)
    [part] = change.not_sorted
    assert (part.start.day, part.end.day) == (day("03-01"), day("04-01"))
    assert part.cents == 12_000
    assert part.reasons[0].days == ((day("03-04"), day("03-20")),)
    assert change.sorted_up_to == values[-1]


def test_two_reasons_are_both_given() -> None:
    """Neighbors that are not sorted become one part with every reason once."""
    values = [value("01-02", 100), value("02-02", 200), value("03-02", 300)]
    rows = [
        row("01-10", "Adjustment", 5),
        row("01-11", "Zebra", 5),
        row("02-10", "Adjustment", 5),
        row("02-11", "Journal", None, "AAA1", 5),
    ]

    [part] = change_of(values, rows).not_sorted

    assert part.cents == 200
    assert [reason.kind for reason in part.reasons] == [SHARES_MOVED, UNKNOWN_ACTION]
    assert part.reasons[1].names == ("Adjustment", "Zebra")


# --- An account that started empty --------------------


def test_a_typed_zero_means_the_account_was_empty() -> None:
    """Days before the first file do not count then: nothing could have happened."""
    known = [(day("03-01"), day("12-31"))]
    rows = [row("03-01", "Funds Received", 100_000)]
    end = value("06-30", 104_000)

    from_zero = change_of([value("01-01", 0), end], rows, known)
    from_one_cent = change_of([value("01-01", 1), end], rows, known)
    from_saved_zero = change_of([value("01-01", 0, HOW_SAVED), end], rows, known)

    assert figures(from_zero) == (100_000, 0, 4_000, 0, 0, 4_000)
    assert from_zero.not_sorted == ()
    assert from_one_cent.not_sorted != ()
    assert from_saved_zero.not_sorted != ()


def test_a_typed_zero_does_not_hide_a_later_gap() -> None:
    """Only the days before the first file are excused."""
    known = [(day("03-01"), day("03-31")), (day("05-01"), day("12-31"))]

    change = change_of([value("01-01", 0), value("06-30", 104_000)], [], known)

    [part] = change.not_sorted
    assert part.reasons[0].days == ((day("04-01"), day("04-30")),)


@pytest.mark.parametrize("known", [[], [(day("07-01"), day("12-31"))]])
def test_a_typed_zero_that_was_filled_before_the_first_file(known: list) -> None:
    """Money that arrived before any file is unknown, not a gain."""
    change = change_of([value("01-01", 0), value("06-30", 104_000)], [], known)

    assert change.movement_cents == 0
    assert change.not_sorted[0].cents == 104_000


# --- Which days and values count --------------------


def test_the_first_day_does_not_count_and_the_last_day_does() -> None:
    """A value is the one at the END of its day."""
    rows = [
        row("01-02", "Funds Received", 1_000),
        row("06-30", "Funds Received", 20_000),
        row("07-01", "Funds Received", 300_000),
    ]

    change = change_of([value("01-02", 100_000), value("06-30", 130_000)], rows)

    assert change.added_cents == 20_000


def test_only_values_inside_the_dates_count() -> None:
    """The dates used are those of the first and last known value in the range."""
    values = [
        value("01-02", 1),
        value("02-02", 2),
        value("03-02", 4),
        value("04-02", 8),
    ]

    change = change_of(values, [], start=day("01-15"), end=day("03-15"))

    assert (change.first, change.last) == (values[1], values[2])
    assert change.movement_cents == 2


@pytest.mark.parametrize("values", [[], [value("06-30", 100)]])
def test_fewer_than_two_known_values_give_nothing(values: list[KnownValue]) -> None:
    """One value has nothing to be compared with."""
    stretches = market_movement.sort_stretches(values, [], WHOLE_YEAR)

    assert market_movement.account_change(stretches, YEAR_START, YEAR_END) is None


def test_a_star_follows_the_values_that_are_used() -> None:
    """The movement rests on the outer values, not on one that cancels out."""
    first, middle, last = (
        value(d, 100, HOW_SAVED) for d in ("01-02", "02-02", "03-02")
    )
    unproven = value("02-02", 100, HOW_SAVED, proven=False)
    unproven_end = value("03-02", 100, HOW_SAVED, proven=False)

    assert change_of([first, middle, last], []).signs_proven
    assert change_of([first, unproven, last], []).signs_proven
    assert not change_of([first, middle, unproven_end], []).signs_proven


# --- Many invented accounts --------------------


def test_it_adds_up_for_many_invented_accounts() -> None:
    """Whatever happens in an account, the figures explain the whole change."""
    chance = random.Random(46)
    actions = [
        ("Funds Received", "", None),
        ("Wire Sent", "", None),
        ("Journal", "", None),
        ("Journal", "AAA1", 5),
        ("Cash Dividend", "AAA1", None),
        ("Service Fee", "", None),
        ("Buy", "AAA1", 3),
        ("Cash Merger", "AAA1", None),
        ("Mystery", "AAA1", None),
    ]
    for _ in range(300):
        offsets = sorted(chance.sample(range(360), chance.randint(2, 12)))
        values = [
            KnownValue(
                YEAR_START + datetime.timedelta(days=offset),
                chance.randint(-5_000, 2_000_000),
                "USD",
                chance.choice([HOW_SAVED, HOW_TYPED]),
                chance.random() > 0.2,
            )
            for offset in offsets
        ]
        rows = []
        for _row in range(chance.randint(0, 15)):
            action, symbol, shares = chance.choice(actions)
            cents = None if shares == 5 else chance.randint(-90_001, 90_001)
            when = YEAR_START + datetime.timedelta(days=chance.randrange(360))
            rows.append(row(f"{when:%m-%d}", action, cents, symbol, shares))
        first = YEAR_START + datetime.timedelta(days=chance.randrange(200))
        known = [(first, first + datetime.timedelta(days=chance.randrange(200)))]

        # `change_of` checks that everything adds up.
        change_of(values, rows, known)
        change_of(values, rows)
