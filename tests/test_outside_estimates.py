"""Tests for estimates of what was spent outside the app.

They count only in "Who carried what", and a removed one leaves nothing behind. All data
is invented.
"""

import dataclasses
import datetime
import sqlite3

import outside_money_household as outside
import pytest
from conftest import store_rates

from finance import brokerage_marks as marks
from finance import carried, deleted, fx, people, queries, records, settings
from finance import outside_estimates as estimates
from finance.brokerage_marks import Choice

TODAY = outside.TODAY
YEAR = queries.Filters.for_year(2026)
GOOD = estimates.Typed(
    person_id="p2",
    account_name="Old bank",
    first_day=datetime.date(2026, 1, 1),
    last_day=datetime.date(2026, 5, 31),
    amount_cents=280_001,
    currency="USD",
    for_people=("p1", "p2"),
)


@pytest.fixture
def home(connection: sqlite3.Connection) -> tuple[sqlite3.Connection, outside.Rows]:
    """The household with money outside the bank accounts, nothing marked."""
    return connection, outside.build(connection)


def save(connection: sqlite3.Connection, **changes: object) -> int:
    """Helper: store the good estimate, with some values changed."""
    return estimates.save(connection, dataclasses.replace(GOOD, **changes), TODAY)


def view(connection: sqlite3.Connection) -> carried.Carried:
    """Helper: "Who carried what" as it is now."""
    return queries.get_who_carried_what(connection, "USD", queries.WITH_PURCHASE, TODAY)


def lines(connection: sqlite3.Connection) -> dict[str, carried.PersonLine]:
    """Helper: its line for each person."""
    return {line.person: line for line in view(connection).lines}


def test_an_estimate_counts_in_the_view_and_nowhere_else(home) -> None:
    """Check: after removing it all is as before."""
    connection, _rows = home
    before = outside.collect(connection)
    old = lines(connection)
    number = save(connection)

    new = lines(connection)
    assert new["p2"].paid_cents == old["p2"].paid_cents + 280_001
    assert new["p2"].paid_estimate_cents == 280_001
    assert new["p1"].paid_cents == old["p1"].paid_cents
    assert new["p1"].paid_estimate_cents == 0
    for person in ("p1", "p2"):
        part = new[person].costs_cents - old[person].costs_cents
        assert new[person].costs_estimate_cents == part
        assert new[person].income_cents == old[person].income_cents
    assert sum(line.costs_estimate_cents for line in new.values()) == 280_001
    paid_together = sum(line.paid_cents for line in new.values())
    assert paid_together == sum(line.costs_cents for line in new.values())
    everybody = view(connection).costs[0]
    assert everybody.is_everybody
    assert everybody.estimate_cents == 280_001

    after = outside.collect(connection)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {name for name in before if name.startswith("carried, ")}
    estimates.remove(connection, number)
    assert outside.collect(connection) == before


def test_an_estimate_for_one_person(home) -> None:
    """Check: it is a cost of that person only."""
    connection, _rows = home
    old = lines(connection)
    save(connection, for_people=("p1",))
    new = lines(connection)
    assert new["p1"].costs_estimate_cents == 280_001
    assert new["p1"].costs_cents == old["p1"].costs_cents + 280_001
    assert new["p2"].costs_cents == old["p2"].costs_cents
    found = [line for line in view(connection).costs if line.estimate_cents]
    assert [(line.set_id, line.is_everybody) for line in found] == [("p1", False)]


def test_an_estimate_can_be_changed(home) -> None:
    """Check: the same number, other values, and not refused because of itself."""
    connection, _rows = home
    number = save(connection)
    changed = dataclasses.replace(GOOD, amount_cents=5, account_name=" Old bank ")
    assert estimates.save(connection, changed, TODAY, number) == number
    (stored,) = estimates.list_estimates(connection)
    assert (stored.amount_cents, stored.account_name) == (5, "Old bank")
    estimates.remove(connection, number)
    with pytest.raises(estimates.EstimateError, match="no longer there"):
        estimates.save(connection, changed, TODAY, number)


@pytest.mark.parametrize(
    "wrong, message",
    [
        ({"person_id": None}, estimates.NO_PERSON_MESSAGE),
        ({"person_id": "p1+p2"}, estimates.NO_PERSON_MESSAGE),
        ({"account_name": "  "}, estimates.NO_ACCOUNT_MESSAGE),
        ({"first_day": None}, estimates.NO_DAYS_MESSAGE),
        ({"last_day": None}, estimates.NO_DAYS_MESSAGE),
        ({"first_day": datetime.date(2026, 6, 1)}, estimates.DAYS_TURNED_MESSAGE),
        (
            {"last_day": TODAY + datetime.timedelta(days=1)},
            estimates.FUTURE_MESSAGE,
        ),
        ({"amount_cents": 0}, estimates.AMOUNT_MESSAGE),
        ({"currency": "Usd"}, estimates.CURRENCY_MESSAGE),
        ({"for_people": ()}, estimates.NOBODY_MESSAGE),
    ],
)
def test_what_is_refused(home, wrong: dict, message: str) -> None:
    """Check: each refusal has its sentence, and nothing is stored."""
    connection, _rows = home
    with pytest.raises(estimates.EstimateError) as refusal:
        save(connection, **wrong)
    assert str(refusal.value) == message
    assert estimates.list_estimates(connection) == []


def test_the_same_days_of_one_account_are_refused(home) -> None:
    """Check: also in other capitals. Another person or account may have them."""
    connection, _rows = home
    save(connection)
    last = GOOD.last_day
    with pytest.raises(estimates.EstimateError, match="some of the same days"):
        save(connection, account_name="OLD BANK", first_day=last, last_day=last)
    next_day = last + datetime.timedelta(days=1)
    save(connection, first_day=next_day, last_day=next_day)
    save(connection, person_id="p1")
    save(connection, account_name="Other bank")
    assert len(estimates.list_estimates(connection)) == 4


@pytest.mark.parametrize(
    "first, last, start, today, part",
    [
        ("2026-01-01", "2026-01-10", "2026-01-01", "2026-12-26", 1_001),
        # Six of ten days.
        ("2026-01-01", "2026-01-10", "2026-01-05", "2026-12-26", 601),
        # 1001 * 5 / 10 is 500.5, which goes up.
        ("2026-01-01", "2026-01-10", "2026-01-06", "2026-12-26", 501),
        ("2026-01-01", "2026-01-10", "2026-01-10", "2026-12-26", 100),
        ("2026-01-01", "2026-01-10", "2026-01-11", "2026-12-26", 0),
        # The computer's clock was set back.
        ("2026-01-01", "2026-01-10", "2026-01-01", "2026-01-05", 501),
    ],
)
def test_only_the_days_since_the_starting_day_count(
    first: str, last: str, start: str, today: str, part: int
) -> None:
    """Check: the matching part of the days, in whole cents."""
    day = datetime.date.fromisoformat
    one = estimates.Estimate(
        1, "p2", "Old bank", day(first), day(last), 1_001, "USD", "p1+p2", 0
    )
    assert estimates.counted_part(one, day(start), day(today)) == part


def test_another_currency_is_converted_on_the_last_day(home) -> None:
    """Check: the rate is fetched like any other; without it the view says so."""
    connection, _rows = home
    before = view(connection)
    save(connection, currency="EUR", amount_cents=10_000)
    missing = view(connection)
    assert missing.lines == before.lines
    assert missing.costs_left_out == before.costs_left_out + 1
    assert ("EUR", GOOD.last_day) in fx._rates_needed(connection, "USD")
    store_rates(connection, {("2026-05-31", "USD"): 1_100_000})
    assert lines(connection)["p2"].paid_estimate_cents == 11_000


def test_the_warning_goes_once_an_estimate_reaches_the_wire(home) -> None:
    """Check: the receiver's own estimate, and one that ends late enough."""
    connection, rows = home
    marks.mark(connection, rows.wire, Choice(marks.SENT, sent_to="p2"))
    expected = (carried.WireWarning("p1", "p2", 300_000),)
    assert view(connection).outside.warnings == expected
    assert queries.get_who_paid(connection, YEAR).warnings == expected

    save(connection, person_id="p1")
    save(connection, last_day=datetime.date(2026, 4, 14))
    assert view(connection).outside.warnings == expected
    save(connection, account_name="B", last_day=datetime.date(2026, 4, 15))
    assert view(connection).outside.warnings == ()
    assert queries.get_who_paid(connection, YEAR).warnings == ()
    assert view(connection).outside.has_wire


def _add_account(connection: sqlite3.Connection, name: str, owner: str) -> int:
    """Helper: an account that turns up now."""
    return records.add_account(
        connection, name, "Test Bank", owner, "USD", account_type="checking"
    )


def test_an_account_that_turns_up_later_is_named(home) -> None:
    """Check: not the cards they use anyway, and not somebody else's account."""
    connection, rows = home
    number = save(connection)
    outside.bank_row(connection, rows.accounts["L Card"], "2026-02-02", -10, "food")
    assert estimates.find_overlaps(connection) == []

    other = _add_account(connection, "K New", "p1")
    outside.bank_row(connection, other, "2026-02-02", -10, "food")
    late = _add_account(connection, "L Late", "p2")
    outside.bank_row(connection, late, "2026-07-02", -10, "food")
    assert estimates.find_overlaps(connection) == []

    found = _add_account(connection, "Found again", "p1+p2")
    row = outside.bank_row(connection, found, "2026-02-02", -10, "food")
    assert view(connection).outside.overlaps == (("Old bank", "Found again"),)
    # Changing the estimate does not hide the account.
    estimates.save(connection, dataclasses.replace(GOOD, amount_cents=7), TODAY, number)
    assert len(estimates.find_overlaps(connection)) == 1
    deleted.delete(connection, [row], outside.NOW)
    assert estimates.find_overlaps(connection) == []


def test_an_account_that_had_older_rows_is_named_too(home) -> None:
    """Check: what counts is when the rows of those days arrived."""
    connection, _rows = home
    old = _add_account(connection, "L Old", "p2")
    outside.bank_row(connection, old, "2024-02-02", -10, "food")
    save(connection)
    assert estimates.find_overlaps(connection) == []
    outside.bank_row(connection, old, "2026-02-02", -10, "food")
    (found,) = estimates.find_overlaps(connection)
    assert found.account_name == "L Old"


def test_whoever_has_an_estimate_cannot_be_removed(home) -> None:
    """Check: the People card counts it once, also for whom it was."""
    connection, _rows = home
    assert people.read_belongings(connection, "p2").estimates == 0
    save(connection)
    assert people.read_belongings(connection, "p2").estimates == 1
    assert people.read_belongings(connection, "p1").estimates == 1


def test_waiting_money_and_early_files_are_named(home, monkeypatch) -> None:
    """Check: the notes about what cannot be known yet."""
    connection, rows = home
    marks.mark(connection, rows.wages, Choice(marks.GIFT, gift_for=["p1"]))
    assert view(connection).outside.waiting == 0
    outside.bank_row(connection, rows.accounts["K Checking"], "2026-02-01", -200_000)
    assert view(connection).outside.waiting == 1

    marks.mark(connection, rows.gift, Choice(marks.GIFT, gift_for=["p1"]))
    early = datetime.date(2026, 2, 28)
    ends = {rows.accounts["L Broker"]: early}
    # What waits from before the starting day changes no figure of the view.
    later = queries.get_who_carried_what
    settings.set_starting_day(connection, datetime.date(2026, 3, 1), TODAY)
    found = later(connection, "USD", queries.WITH_PURCHASE, TODAY)
    assert found.outside.waiting == 0
    settings.set_starting_day(connection, datetime.date(2026, 1, 1), TODAY)
    monkeypatch.setattr(
        queries.schwab_files, "known_up_to", lambda _connection, one: ends.get(one)
    )
    assert view(connection).outside.files_end == (carried.FilesEnd("L Broker", early),)


@pytest.mark.parametrize(
    ("days_before", "is_named"), [(0, False), (7, False), (8, True)]
)
def test_files_are_named_when_they_end_more_than_a_week_early(
    home, monkeypatch, days_before: int, is_named: bool
) -> None:
    """Check: seven days before the newest bank row is fine, eight is not."""
    connection, rows = home
    marks.mark(connection, rows.gift, Choice(marks.GIFT, gift_for=["p1"]))
    newest = datetime.date(2026, 12, 20)
    outside.bank_row(connection, rows.accounts["K Checking"], newest.isoformat(), -10)
    last_day = newest - datetime.timedelta(days=days_before)
    monkeypatch.setattr(
        queries.schwab_files, "known_up_to", lambda _connection, _account: last_day
    )
    wanted = (carried.FilesEnd("L Broker", last_day),) if is_named else ()
    assert view(connection).outside.files_end == wanted
