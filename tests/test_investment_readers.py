"""Tests for the readers behind the four Investments visuals.

The rules themselves are tested in `test_market_movement.py`, `test_money_purpose.py`
and `test_account_splits.py`. Here it is about what is read and how it is put together:
which accounts, which days, other currencies, and what is named as missing. All data is
invented; "today" is Dec 25, 2026.
"""

import datetime
import sqlite3

import pandas as pd
import pytest
from conftest import add_brokerage_row, load_sample_brokerage
from investment_stand_in import add_brokerage, load_file, save_day, type_value

from finance import (
    account_splits,
    fx,
    queries,
    records,
    sample_brokerage,
    transfers,
    uploads,
)
from finance.investment_figures import MoneyPurpose, PartYear
from finance.money_purpose import METHOD_HOLDINGS, METHOD_PERCENTAGE

TODAY = datetime.date(2026, 12, 25)
YEAR = (datetime.date(2026, 1, 1), TODAY)
EVER = (datetime.date.min, TODAY)
INDEX_FUND = ("AAA1", "Invented Index Fund", 400_000, 300_000)
EMPTY_FUND = ("EEE1", "Invented Empty Fund", 0, 2_500)


def day(text: str) -> datetime.date:
    """Read an ISO day."""
    return datetime.date.fromisoformat(text)


def store_rate(
    connection: sqlite3.Connection, on_day: str, dollars_in_millionths: int
) -> None:
    """Store how many US dollars a euro was worth on one day."""
    fx.store_rates(
        connection,
        "USD",
        [(day(on_day), dollars_in_millionths)],
        "2026-12-25T09:00:00",
    )


def split(connection: sqlite3.Connection, account_id: int, percent: int) -> None:
    """Divide an account by one percentage."""
    account_splits.save_split(
        connection, account_id, METHOD_PERCENTAGE, str(percent), {}
    )


def names_of(found: MoneyPurpose) -> list[str]:
    """Give the names of the accounts, in their order."""
    return [one.account.name for one in found.accounts]


# --- What the money is for --------------------


def test_no_account_at_all(connection: sqlite3.Connection) -> None:
    """A bank account does not count."""
    records.add_account(connection, "K Card", "Bank", "p1", "USD")

    assert not queries.can_show_investments(connection)
    assert queries.get_money_purpose(connection, TODAY) == MoneyPurpose(())


def test_an_account_without_a_value_is_named(connection: sqlite3.Connection) -> None:
    """It exists, so the page shows; it has nothing to divide."""
    add_brokerage(connection)

    found = queries.get_money_purpose(connection, TODAY)

    assert queries.can_show_investments(connection)
    assert (found.accounts, found.without_value) == ((), ("K Brokerage",))


def test_two_owners_and_a_shared_account_add_up(connection: sqlite3.Connection) -> None:
    """Each account's parts add up to it, and all accounts to the total."""
    p1_account = add_brokerage(connection)
    roth = add_brokerage(connection, "K Roth", is_long_term=True)
    p2_account = add_brokerage(connection, "L Brokerage", "p2")
    shared = add_brokerage(connection, "Shared Brokerage", "p1+p2")
    for account_id, cents in ((p1_account, 688_001), (roth, 5), (p2_account, 333)):
        save_day(connection, account_id, "2026-12-24", cents)
    save_day(connection, shared, "2026-12-24", 1_001)
    split(connection, p1_account, 60)
    split(connection, shared, 33)

    found = queries.get_money_purpose(connection, TODAY)

    assert found.total_cents == 688_001 + 5 + 333 + 1_001
    parts = {one.account.name: one.parts for one in found.accounts}
    assert parts["K Brokerage"].savings == 412_801
    assert parts["K Roth"].long_term == 5
    assert parts["L Brokerage"].not_divided == 333
    assert parts["Shared Brokerage"].savings == 330
    assert {one.account.owner for one in found.accounts} == {"p1", "p2", "p1+p2"}
    # One order for every visual, and accounts of one owner stand together.
    owners = [one.account.owner for one in found.accounts]
    assert owners == sorted(owners, key=["p1", "p2", "p1+p2"].index)
    changeable = {one.account.name for one in found.accounts if one.can_be_divided}
    assert changeable == {"K Brokerage", "L Brokerage", "Shared Brokerage"}


@pytest.mark.parametrize(
    ("newest", "as_of"), [("2026-12-18", None), ("2026-12-17", day("2026-12-17"))]
)
def test_an_old_balance_names_its_day(
    connection: sqlite3.Connection, newest: str, as_of: datetime.date | None
) -> None:
    """More than 7 days old."""
    save_day(connection, add_brokerage(connection), newest, 100)

    [account] = queries.get_money_purpose(connection, TODAY).accounts

    assert account.as_of == as_of


def test_holdings_from_an_earlier_day_name_that_day(
    connection: sqlite3.Connection,
) -> None:
    """The last sync brought none, so Dec 23 is shown and said."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-23", 400_000, [INDEX_FUND])
    save_day(connection, account_id, "2026-12-24", 410_000, None)
    account_splits.save_split(connection, account_id, METHOD_HOLDINGS, "", {})

    [account] = queries.get_money_purpose(connection, TODAY).accounts

    assert account.as_of == day("2026-12-23")
    assert account.parts.not_marked == 400_000
    assert account.unmarked == ("Invented Index Fund",)


def test_only_holdings_worth_something_ask_for_a_mark(
    connection: sqlite3.Connection,
) -> None:
    """And only when the account is divided by marks."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-24", 400_000, [INDEX_FUND, EMPTY_FUND])
    [undivided] = queries.get_money_purpose(connection, TODAY).accounts
    account_splits.save_split(connection, account_id, METHOD_HOLDINGS, "", {})
    [by_marks] = queries.get_money_purpose(connection, TODAY).accounts
    split(connection, account_id, 50)
    [by_percentage] = queries.get_money_purpose(connection, TODAY).accounts

    assert undivided.unmarked == by_percentage.unmarked == ()
    assert by_marks.unmarked == ("Invented Index Fund",)


def test_a_negative_balance_keeps_its_star(connection: sqlite3.Connection) -> None:
    """Shown whole, not divided and not changeable."""
    save_day(connection, add_brokerage(connection), "2026-12-24", -500)

    [account] = queries.get_money_purpose(connection, TODAY).accounts

    assert account.parts.not_divided == -500
    assert not account.parts.signs_proven
    assert not account.can_be_divided


def test_a_euro_account_adds_up_in_dollars(connection: sqlite3.Connection) -> None:
    """The total is converted once and shared, so no cent is lost."""
    account_id = add_brokerage(connection, "L Depot", "p2", "EUR")
    save_day(connection, account_id, "2026-12-24", 100_001, currency="EUR")
    split(connection, account_id, 33)
    store_rate(connection, "2026-12-24", 1_100_000)

    [account] = queries.get_money_purpose(connection, TODAY).accounts

    # 1,000.01 euros at 1.10 are 1,100.01 dollars.
    assert account.parts.total == 110_001
    assert account.parts.savings + account.parts.current_use == 110_001
    assert account.parts.savings == 36_300


def test_a_euro_account_with_holdings_above_its_balance(
    connection: sqlite3.Connection,
) -> None:
    """A part below zero is converted too, and the parts still add up."""
    account_id = add_brokerage(connection, "L Depot", "p2", "EUR")
    fund = ("AAA1", "Invented", 100_333, None)
    save_day(connection, account_id, "2026-12-24", 100_001, [fund], currency="EUR")
    marks = {("symbol", "AAA1"): "savings"}
    account_splits.save_split(connection, account_id, METHOD_HOLDINGS, "", marks)
    store_rate(connection, "2026-12-24", 1_234_567)

    [account] = queries.get_money_purpose(connection, TODAY).accounts

    assert account.parts.total == 123_458
    assert account.parts.savings == 123_868
    assert account.parts.not_marked == -410


def test_a_missing_rate_leaves_the_account_out_and_names_it(
    connection: sqlite3.Connection,
) -> None:
    """In every reader that converts."""
    depot = add_brokerage(connection, "L Depot", "p2", "EUR")
    fund = ("AAA1", "Invented", 100, 50)
    save_day(connection, depot, "2026-12-23", 90, [fund], currency="EUR")
    save_day(connection, depot, "2026-12-24", 100, [fund], currency="EUR")
    save_day(connection, add_brokerage(connection), "2026-12-24", 100)

    purpose = queries.get_money_purpose(connection, TODAY)

    assert names_of(purpose) == ["K Brokerage"]
    assert purpose.without_rate == ("L Depot",)
    for reader in (
        queries.get_values_over_time,
        queries.get_added_or_grown,
        queries.get_holdings_on,
    ):
        found = reader(connection, *YEAR)
        assert found.without_rate == ("L Depot",)
        assert "L Depot" not in [one.account.name for one in found.accounts]


def test_only_the_rows_that_count_need_a_rate(connection: sqlite3.Connection) -> None:
    """A purchase is in no figure, so its missing rate hides nothing."""
    depot = add_brokerage(connection, "L Depot", "p2", "EUR")
    rows = [
        ("2026-02-02", "Buy", "AAA1", "2", "-$10.00"),
        ("2026-03-02", "Cash Dividend", "AAA1", "", "$5.00"),
    ]
    load_file(connection, depot, rows, runs_through="2026-12-01")
    store_rate(connection, "2026-03-02", 1_100_000)

    dividends = queries.get_dividends(connection, *YEAR)
    added = queries.get_added_by_year(connection, *YEAR)

    assert (len(dividends.accounts), dividends.without_rate) == (1, ())
    assert (len(added.accounts), added.without_rate) == (1, ())
    # Without the dividend's own rate, only the dividends leave the account out.
    connection.execute("DELETE FROM fx_rates")
    assert queries.get_dividends(connection, *YEAR).without_rate == ("L Depot",)
    assert queries.get_added_by_year(connection, *YEAR).without_rate == ()


# --- Value over time --------------------


def test_values_are_the_known_ones_only(connection: sqlite3.Connection) -> None:
    """Typed and saved values in the dates; the saved one wins on one day."""
    account_id = add_brokerage(connection)
    type_value(connection, account_id, "2025-12-31", 1)
    type_value(connection, account_id, "2026-04-30", 720_000)
    type_value(connection, account_id, "2026-12-17", 5)
    save_day(connection, account_id, "2026-12-17", 950_000)
    save_day(connection, account_id, "2026-12-20", 960_000)

    [account] = queries.get_values_over_time(connection, *YEAR).accounts

    found = [(point.day, point.cents, point.is_typed) for point in account.points]
    assert found == [
        (day("2026-04-30"), 720_000, True),
        (day("2026-12-17"), 950_000, False),
        (day("2026-12-20"), 960_000, False),
    ]
    assert account.first_saved_day == day("2026-12-17")


def test_an_account_without_a_value_in_the_dates_has_no_line(
    connection: sqlite3.Connection,
) -> None:
    """Nothing is drawn before the first value."""
    save_day(connection, add_brokerage(connection), "2026-12-24", 100)

    before = (day("2025-01-01"), day("2025-12-31"))
    assert queries.get_values_over_time(connection, *before).accounts == ()


def test_each_value_is_converted_at_its_own_day(connection: sqlite3.Connection) -> None:
    """One euro is 1.10 dollars on one day and 1.20 on the other."""
    account_id = add_brokerage(connection, "L Depot", "p2", "EUR")
    store_rate(connection, "2026-12-20", 1_100_000)
    store_rate(connection, "2026-12-24", 1_200_000)
    save_day(connection, account_id, "2026-12-20", 10_000, currency="EUR")
    save_day(connection, account_id, "2026-12-24", 10_000, currency="EUR")

    [line] = queries.get_values_over_time(connection, *YEAR).accounts
    [growth] = queries.get_added_or_grown(connection, *YEAR).accounts

    assert [point.cents for point in line.points] == [11_000, 12_000]
    assert growth.is_foreign


# --- Added or grown --------------------


def test_the_quiet_account(connection: sqlite3.Connection) -> None:
    """A quiet account, before and after somebody sets the day its file runs through."""
    account_id = add_brokerage(connection, "K Roth")
    type_value(connection, account_id, "2026-08-31", 784_000)
    type_value(connection, account_id, "2026-11-16", 802_000)
    rows = [
        ("2026-08-01", "Journal", "", "", "$10.00"),
        ("2026-09-28", "Cash Dividend", "DDD1", "", "$36.00"),
    ]
    upload_id = load_file(connection, account_id, rows, loaded="2026-11-17")

    [before] = queries.get_added_or_grown(connection, *YEAR).accounts
    connection.execute(
        "UPDATE uploads SET runs_through = '2026-11-16' WHERE upload_id = ?",
        (upload_id,),
    )
    [after] = queries.get_added_or_grown(connection, *YEAR).accounts

    assert before.known_up_to == day("2026-09-28")
    assert [part.cents for part in before.change.not_sorted] == [18_000]
    assert after.known_up_to == day("2026-11-16")
    assert after.change.not_sorted == ()
    assert (after.change.added_cents, after.change.movement_cents) == (0, 18_000)
    assert after.change.dividends_cents == 3_600
    assert after.change.prices_cents == 14_400


def add_covered_row_in_euros(
    connection: sqlite3.Connection, account_id: int, cents: int
) -> None:
    """Add a deposit on Dec 22, in a file that covers Dec 20 to 24.

    The Schwab reader stores dollars only, so the row is written directly.
    """
    add_brokerage_row(
        connection, account_id, "2026-12-22", "Funds Received", cents, currency="EUR"
    )
    connection.execute(
        "UPDATE uploads SET uploaded_at = '2026-12-25T09:00:00',"
        " first_date = '2026-12-20', runs_through = '2026-12-24'"
    )
    connection.commit()


def test_rows_are_converted_at_their_own_day(connection: sqlite3.Connection) -> None:
    """100 euros added at 1.10; the rest of the change is movement."""
    account_id = add_brokerage(connection, "L Depot", "p2", "EUR")
    store_rate(connection, "2026-12-20", 1_000_000)
    store_rate(connection, "2026-12-22", 1_100_000)
    store_rate(connection, "2026-12-23", 1_200_000)
    save_day(connection, account_id, "2026-12-20", 10_000, currency="EUR")
    save_day(connection, account_id, "2026-12-23", 20_000, currency="EUR")
    add_covered_row_in_euros(connection, account_id, 10_000)

    [growth] = queries.get_added_or_grown(connection, *YEAR).accounts

    assert growth.change.last.balance_cents == 24_000
    assert growth.change.added_cents == 11_000
    assert growth.change.movement_cents == 3_000


def test_a_row_in_another_currency_is_not_sorted(
    connection: sqlite3.Connection,
) -> None:
    """Its amount cannot be used, and it is not guessed."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-20", 100)
    save_day(connection, account_id, "2026-12-23", 200)
    add_covered_row_in_euros(connection, account_id, 100)

    [growth] = queries.get_added_or_grown(connection, *YEAR).accounts

    [part] = growth.change.not_sorted
    assert [reason.kind for reason in part.reasons] == ["row_without_amount"]


def test_one_known_value_and_no_file(connection: sqlite3.Connection) -> None:
    """The account is listed without figures."""
    save_day(connection, add_brokerage(connection), "2026-12-24", 100)
    add_brokerage(connection, "K Empty")

    [growth] = queries.get_added_or_grown(connection, *YEAR).accounts

    assert (growth.change, growth.known_up_to, growth.has_files) == (None, None, False)


# --- Holdings --------------------


def test_holdings_of_a_past_range(connection: sqlite3.Connection) -> None:
    """The last saved day in the dates, the largest first, worth nothing last."""
    account_id = add_brokerage(connection)
    small = ("BBB1", "Invented Bond Fund", 100, 0)
    save_day(connection, account_id, "2026-12-17", 1, [("OLD1", "Old", 1, 1)])
    funds = [EMPTY_FUND, small, INDEX_FUND]
    save_day(connection, account_id, "2026-12-20", 400_100, funds)
    save_day(connection, account_id, "2026-12-21", 400_100, None)
    save_day(connection, account_id, "2026-12-24", 7, [("NEW1", "New", 7, 7)])

    found = queries.get_holdings_on(connection, day("2026-12-01"), day("2026-12-22"))

    [account] = found.accounts
    assert account.day == day("2026-12-20")
    assert [(one.symbol, one.gain_cents) for one in account.holdings] == [
        ("AAA1", 100_000),
        ("BBB1", None),
        ("EEE1", None),
    ]
    assert found.first_day == day("2026-12-17")


def test_no_holdings_before_the_first_saved_day(connection: sqlite3.Connection) -> None:
    """The first day is still told, so that the page can name it."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-17", 400_000, [INDEX_FUND])
    type_value(connection, account_id, "2026-04-30", 5)

    found = queries.get_holdings_on(connection, day("2026-01-01"), day("2026-06-30"))

    assert (found.accounts, found.first_day) == ((), day("2026-12-17"))


def test_a_day_on_which_everything_was_sold(connection: sqlite3.Connection) -> None:
    """The empty list is the last saved day; the older holdings are gone."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-17", 400_000, [INDEX_FUND])
    save_day(connection, account_id, "2026-12-20", 400_000, [])

    [account] = queries.get_holdings_on(connection, *YEAR).accounts

    assert (account.day, account.holdings) == (day("2026-12-20"), ())


def test_a_holding_in_another_currency_is_said(connection: sqlite3.Connection) -> None:
    """The account cannot be shown, and it does not vanish without a word."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-17", 9, [INDEX_FUND], fund_currency="EUR")

    found = queries.get_holdings_on(connection, *YEAR)

    assert (found.accounts, found.other_currency) == ((), ("K Brokerage",))


# --- Dividends and Added by year --------------------

LONG_ROWS = [
    ("2025-03-10", "Funds Received", "", "", "$1,000.00"),
    ("2025-04-01", "Cash Dividend", "AAA1", "", "$10.00"),
    ("2025-04-20", "Bank Interest", "", "", "$1.50"),
    ("2026-02-02", "Wire Sent", "", "", "-$300.00"),
    ("2026-02-03", "Funds Received", "", "", "$50.00"),
]


def test_dividends_per_month_within_the_known_days(
    connection: sqlite3.Connection,
) -> None:
    """No month before the first row or after the day the file runs through."""
    account_id = add_brokerage(connection)
    load_file(connection, account_id, LONG_ROWS, runs_through="2026-02-20")

    found = queries.get_dividends(connection, *EVER)

    assert (found.periods[0], found.periods[-1]) == (
        day("2025-03-01"),
        day("2026-02-01"),
    )
    [account] = found.accounts
    by_month = dict(zip(found.periods, account.cents, strict=True))
    assert by_month[day("2025-04-01")] == 1_150
    assert sum(account.cents) == 1_150
    assert account.covered.known_up_to == day("2026-02-20")
    assert account.covered.missing == ()


@pytest.mark.parametrize(
    ("first_row", "by_year"), [("2021-03-10", False), ("2021-02-28", True)]
)
def test_more_than_60_months_are_shown_by_year(
    connection: sqlite3.Connection, first_row: str, by_year: bool
) -> None:
    """March 2021 to February 2026 are 60 months; one more makes them years."""
    rows = [(first_row, "Cash Dividend", "AAA1", "", "$2.00"), *LONG_ROWS]
    account_id = add_brokerage(connection)
    load_file(connection, account_id, rows, runs_through="2026-02-20")

    found = queries.get_dividends(connection, *EVER)

    assert found.by_year is by_year
    assert len(found.periods) == (6 if by_year else 60)
    assert sum(found.accounts[0].cents) == 1_350


def test_added_by_year_with_part_years(connection: sqlite3.Connection) -> None:
    """Added and taken out stay apart, and each part year says which part."""
    account_id = add_brokerage(connection)
    load_file(connection, account_id, LONG_ROWS, runs_through="2026-02-20")

    found = queries.get_added_by_year(connection, *EVER)

    [account] = found.accounts
    assert found.years == (2025, 2026)
    assert (account.added, account.taken_out) == ((100_000, 5_000), (0, 30_000))
    assert found.part_years == {
        2025: PartYear(day("2025-03-10"), None),
        2026: PartYear(None, day("2026-02-20")),
    }


def test_days_in_no_file_are_named(connection: sqlite3.Connection) -> None:
    """Between two files, and only those inside the dates."""
    account_id = add_brokerage(connection)
    load_file(connection, account_id, LONG_ROWS[:3], runs_through="2025-05-31")
    load_file(connection, account_id, LONG_ROWS[3:], runs_through="2026-02-20")

    found = queries.get_dividends(connection, *EVER)
    recent = queries.get_added_by_year(connection, *YEAR)

    missing = (day("2025-06-01"), day("2026-02-01"))
    assert found.accounts[0].covered.missing == (missing,)
    assert recent.accounts[0].covered.missing == ((day("2026-01-01"), missing[1]),)


def test_no_file_in_the_dates(connection: sqlite3.Connection) -> None:
    """Nothing is drawn, and nothing breaks."""
    account_id = add_brokerage(connection)
    assert queries.get_dividends(connection, *EVER).accounts == ()
    load_file(connection, account_id, LONG_ROWS, runs_through="2026-02-20")

    after = (day("2026-03-01"), TODAY)
    assert queries.get_dividends(connection, *after).periods == ()
    assert queries.get_added_by_year(connection, *after).years == ()


# --- A split moves nothing else --------------------


def test_a_split_changes_no_other_reader(connection: sqlite3.Connection) -> None:
    """Only What the money is for follows it, and Overview does not."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-20", 400_000, [INDEX_FUND])
    save_day(connection, account_id, "2026-12-24", 410_000, [INDEX_FUND])
    load_file(connection, account_id, LONG_ROWS, runs_through="2026-02-20")

    def every_other_figure() -> list:
        """Read all that must not move."""
        found = [
            reader(connection, *EVER)
            for reader in (
                queries.get_values_over_time,
                queries.get_added_or_grown,
                queries.get_holdings_on,
                queries.get_dividends,
                queries.get_added_by_year,
            )
        ]
        bars = queries.get_account_totals(connection, *YEAR, "month", True, TODAY)
        return [*found, bars]

    before = every_other_figure()
    purpose_before = queries.get_money_purpose(connection, TODAY)
    split(connection, account_id, 60)

    assert every_other_figure() == before
    assert queries.get_money_purpose(connection, TODAY) != purpose_before


def test_the_colors_come_from_the_accounts_of_account_totals(
    connection: sqlite3.Connection,
) -> None:
    """The same accounts in the same order, so each has one color everywhere."""
    save_day(connection, add_brokerage(connection), "2026-12-24", 100)
    p2_account = add_brokerage(connection, "L Brokerage", "p2")
    type_value(connection, p2_account, "2026-12-01", 5)
    add_brokerage(connection, "K Empty")

    totals = queries.get_account_totals(connection, *YEAR, "month", True, TODAY)

    assert queries.list_color_accounts(connection) == tuple(totals.all_accounts)


# --- Files, transfers and spending leave each other alone --------------------


def every_figure(connection: sqlite3.Connection) -> list:
    """Read everything the Investments page shows, over all time."""
    readers = (
        queries.get_values_over_time,
        queries.get_added_or_grown,
        queries.get_holdings_on,
        queries.get_dividends,
        queries.get_added_by_year,
    )
    found = [reader(connection, *EVER) for reader in readers]
    return [*found, queries.get_money_purpose(connection, TODAY)]


def bank_halves(connection: sqlite3.Connection) -> tuple[int, int]:
    """Add the bank's rows of the sample's 6,000.00 in and 2,000.00 out.

    Returns:
        The checking account, and its row of 6,000.00 out.
    """
    checking = records.add_account(
        connection, "Checking", "Test Bank", "p1", "USD", account_type="checking"
    )
    sent = records.add_transaction(
        connection, checking, day("2025-01-08"), -600_000, "USD", "TO SCHWAB"
    )
    records.add_transaction(
        connection, checking, day("2026-05-16"), 200_000, "USD", "FROM SCHWAB"
    )
    return checking, sent


def test_pairing_and_undoing_a_transfer_changes_no_figure(
    connection: sqlite3.Connection,
) -> None:
    """A brokerage row counts here whether or not its bank half was found."""
    load_sample_brokerage(connection)
    bank_halves(connection)
    before = every_figure(connection)
    assert before[3].accounts and before[4].accounts

    assert transfers.detect_transfers(connection).pairs_added == 2
    assert every_figure(connection) == before
    for year in (2025, 2026):
        pairs = transfers.list_pairs(connection, queries.Filters.for_year(year))
        for pair_id in pairs["pair_id"]:
            transfers.reject_pair(connection, int(pair_id))
    assert every_figure(connection) == before


@pytest.mark.parametrize("decide", [transfers.choose_pair, transfers.reject_candidate])
def test_deciding_about_a_candidate_changes_no_figure(
    connection: sqlite3.Connection, decide: object
) -> None:
    """Two bank rows fit one brokerage row; somebody chooses or refuses one."""
    load_sample_brokerage(connection)
    checking, first = bank_halves(connection)
    records.add_transaction(
        connection, checking, day("2025-01-09"), -600_000, "USD", "TO SCHWAB TWO"
    )
    before = every_figure(connection)
    transfers.detect_transfers(connection)
    choices = transfers.list_choices(connection)
    assert len(choices) == 2

    activity_id = int(choices["in_activity_id"].iloc[0])
    decide(connection, transfers.CandidatePair(first, None, in_activity_id=activity_id))

    assert every_figure(connection) == before


def test_loading_the_same_file_twice_changes_nothing(
    connection: sqlite3.Connection,
) -> None:
    """The constitution's rule: one real row is stored and counted once."""
    account_ids = load_sample_brokerage(connection)
    before = every_figure(connection)

    for name, rows in (
        ("Invented Individual", sample_brokerage.INDIVIDUAL_ROWS),
        ("Invented Roth IRA", sample_brokerage.ROTH_ROWS),
    ):
        data = sample_brokerage.file_text(rows).encode()
        result = uploads.load_upload(connection, account_ids[name], "again.csv", data)
        assert result.rows_added == 0

    assert every_figure(connection)[3:5] == before[3:5]


def test_a_brokerage_file_changes_no_spending_figure(
    sample_connection: sqlite3.Connection,
) -> None:
    """Brokerage rows never enter spending or income."""
    connection = sample_connection
    years = queries.Filters(day("2025-01-01"), day("2026-12-31"))

    def spending_tables() -> list[pd.DataFrame]:
        """Read what the spending pages show."""
        return [
            queries.get_monthly_figures(connection, years),
            queries.get_transactions(connection, years),
            queries.get_spending_by_category(connection, years),
            queries.get_person_totals(connection, years),
            queries.get_saving_history(connection, "everyone", "USD", TODAY),
        ]

    # Every upload looks for transfers between bank accounts. Settle that first, so the
    # comparison shows only what the brokerage files change.
    transfers.detect_transfers(connection)
    before = spending_tables()
    load_sample_brokerage(connection)

    for old, new in zip(before, spending_tables(), strict=True):
        pd.testing.assert_frame_equal(old, new)
