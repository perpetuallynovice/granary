"""Tests for typed past values (`finance/past_values.py`). All data is invented."""

import datetime
import sqlite3

import pytest

from finance import money, records
from finance import past_values as pv

TODAY = datetime.date(2026, 12, 22)
JUNE_30 = datetime.date(2025, 6, 30)
NOW = datetime.datetime(2026, 12, 22, 9, 0, tzinfo=datetime.UTC)


@pytest.fixture
def broker(connection: sqlite3.Connection) -> int:
    """An invented brokerage account (no account type), in USD."""
    return records.add_account(
        connection, "K Brokerage", "Test Bank", "p1", "USD", "schwab_brokerage"
    )


@pytest.fixture
def checking(connection: sqlite3.Connection) -> int:
    """An invented checking account, in EUR."""
    return records.add_account(
        connection, "L Checking", "Test Bank", "p2", "EUR", account_type="checking"
    )


def only_id(connection: sqlite3.Connection) -> int:
    """Helper: the id of the one typed value."""
    [value] = pv.list_past_values(connection)
    return value.past_value_id


def refused_paste(connection: sqlite3.Connection, account_id: int, pasted: str) -> str:
    """Helper: paste, expect a refusal, and give its message."""
    with pytest.raises(pv.PastValueError) as refusal:
        pv.add_pasted_values(connection, account_id, pasted, TODAY)
    return str(refusal.value)


def stored(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every stored row, without its id."""
    rows = connection.execute(
        "SELECT account_id, value_date, value_cents, currency, entered_at"
        " FROM past_values ORDER BY past_value_id"
    ).fetchall()
    return [tuple(row) for row in rows]


def test_it_saves_and_lists(connection: sqlite3.Connection, broker: int) -> None:
    """Check: K Brokerage, 2025-06-30, 12,345.67 is stored as typed."""
    pv.add_past_value(connection, broker, JUNE_30, " 12,345.67 ", TODAY, NOW)
    new_id = only_id(connection)

    assert stored(connection) == [
        (broker, "2025-06-30", 1_234_567, "USD", "2026-12-22T09:00:00+00:00")
    ]
    assert pv.list_past_values(connection) == [
        pv.PastValue(new_id, broker, "K Brokerage", JUNE_30, 1_234_567, "USD", False)
    ]


def test_the_list_is_newest_day_first(
    connection: sqlite3.Connection, broker: int, checking: int
) -> None:
    """Check: the list is newest day first."""
    pv.add_past_value(connection, broker, datetime.date(2024, 1, 31), "1", TODAY)
    pv.add_past_value(connection, checking, datetime.date(2025, 3, 31), "2", TODAY)
    pv.add_past_value(connection, broker, datetime.date(2025, 1, 31), "3", TODAY)
    days = [value.value_date.isoformat() for value in pv.list_past_values(connection)]
    assert days == ["2025-03-31", "2025-01-31", "2024-01-31"]


def test_the_list_says_when_a_saved_balance_is_used(
    connection: sqlite3.Connection, checking: int
) -> None:
    """Check: a sync saved a balance for the same day."""
    pv.add_past_value(connection, checking, JUNE_30, "5", TODAY)
    pv.add_past_value(connection, checking, TODAY, "6", TODAY)
    connection.execute(
        "INSERT INTO balance_snapshots (account_id, service, as_of_date, fetched_at,"
        " balance_cents, currency, signs_proven)"
        " VALUES (?, 'enable_banking', ?, '2026-12-22T06:00:00+00:00', 1, 'EUR', 1)",
        (checking, TODAY.isoformat()),
    )
    used = [value.saved_balance_used for value in pv.list_past_values(connection)]
    assert used == [True, False]


def test_the_currency_is_the_accounts(
    connection: sqlite3.Connection, checking: int
) -> None:
    """Check: a euro account's value is stored in euros."""
    pv.add_past_value(connection, checking, JUNE_30, "100", TODAY)
    assert stored(connection)[0][3] == "EUR"


def test_a_negative_checking_value_is_allowed(
    connection: sqlite3.Connection, checking: int
) -> None:
    """Check: an overdraft is a real balance."""
    pv.add_past_value(connection, checking, JUNE_30, "-25.50", TODAY)
    assert stored(connection)[0][2] == -2_550


def test_today_itself_is_allowed(connection: sqlite3.Connection, broker: int) -> None:
    """Check: only days AFTER today are refused."""
    pv.add_past_value(connection, broker, TODAY, "0", TODAY)
    assert len(stored(connection)) == 1


@pytest.mark.parametrize(
    ("account", "when", "amount", "message"),
    [
        (None, JUNE_30, "1", pv.MISSING_ACCOUNT_MESSAGE),
        ("broker", None, "1", pv.MISSING_DATE_MESSAGE),
        ("broker", JUNE_30, None, pv.MISSING_AMOUNT_MESSAGE),
        ("broker", JUNE_30, "   ", pv.MISSING_AMOUNT_MESSAGE),
        (999, JUNE_30, "1", pv.UNKNOWN_ACCOUNT_MESSAGE),
        ("broker", datetime.date(2026, 12, 23), "1", pv.FUTURE_DATE_MESSAGE),
        ("broker", JUNE_30, "12.345", pv.NOT_MONEY_MESSAGE),
        ("broker", JUNE_30, "abc", pv.NOT_MONEY_MESSAGE),
        ("broker", JUNE_30, "12,34", money.COMMA_ADVICE),
        ("broker", JUNE_30, "-0.01", pv.NEGATIVE_BROKERAGE_MESSAGE),
    ],
)
def test_a_bad_value_is_refused_and_nothing_saved(
    connection: sqlite3.Connection,
    broker: int,
    account: object,
    when: datetime.date | None,
    amount: str | None,
    message: str,
) -> None:
    """Check: the message says what to fix."""
    account_id = broker if account == "broker" else account
    with pytest.raises(pv.PastValueError) as refusal:
        pv.add_past_value(connection, account_id, when, amount, TODAY)
    assert str(refusal.value) == message
    assert stored(connection) == []


def test_a_second_value_for_the_day_is_refused(
    connection: sqlite3.Connection, broker: int, checking: int
) -> None:
    """Check: the message names the account and day; another account may use it."""
    pv.add_past_value(connection, broker, JUNE_30, "1", TODAY)
    with pytest.raises(pv.PastValueError, match="K Brokerage already has a typed"):
        pv.add_past_value(connection, broker, JUNE_30, "2", TODAY)
    pv.add_past_value(connection, checking, JUNE_30, "2", TODAY)
    assert [row[2] for row in stored(connection)] == [100, 200]


def test_remove_takes_it_away(connection: sqlite3.Connection, broker: int) -> None:
    """Check: True the first time, False when there is nothing left to remove."""
    pv.add_past_value(connection, broker, JUNE_30, "1", TODAY)
    new_id = only_id(connection)
    assert pv.remove_past_value(connection, new_id) is True
    assert pv.remove_past_value(connection, new_id) is False
    assert pv.list_past_values(connection) == []
    # It can be typed again.
    pv.add_past_value(connection, broker, JUNE_30, "1", TODAY)


# --- Pasting and replacing -------------------------------------------------------


def test_pasted_lines_are_all_saved_to_the_cent(
    connection: sqlite3.Connection, checking: int
) -> None:
    """Check: several forms of a date, odd cents, a negative and an empty line."""
    pasted = "2025-01-31 0.01\n\nFeb 28, 2025\t-1,234.57\n31 Mar 2025 24,692.89"

    result = pv.add_pasted_values(connection, checking, pasted, TODAY, NOW)

    assert [entry.value_cents for entry in result.saved] == [1, -123_457, 2_469_289]
    assert [row[1:3] for row in stored(connection)] == [
        ("2025-01-31", 1),
        ("2025-02-28", -123_457),
        ("2025-03-31", 2_469_289),
    ]


@pytest.mark.parametrize(
    ("wrong_line", "words"),
    [
        ("2025-02-28", pv.LINE_SHAPE_MESSAGE),
        ("2025-02-30 5", pv.LINE_SHAPE_MESSAGE),
        ("03/04/2025 5", pv.LINE_SHAPE_MESSAGE),
        ("2025-02-28 5 USD", pv.LINE_SHAPE_MESSAGE),
        ("2025-02-28 12.345", pv.NOT_MONEY_MESSAGE),
        ("2025-02-28 12,34", money.COMMA_ADVICE),
        ("2027-01-01 5", pv.FUTURE_DATE_MESSAGE),
        ("Jan 31, 2025 5", "Jan 31, 2025 is also on line 1."),
    ],
)
def test_one_wrong_line_saves_nothing_and_is_named(
    connection: sqlite3.Connection, checking: int, wrong_line: str, words: str
) -> None:
    """Check: all lines are checked before any is stored."""
    message = refused_paste(connection, checking, f"2025-01-31 1\n{wrong_line}")

    assert message == f"Line 2: {words} Nothing was saved."
    assert stored(connection) == []


def test_nothing_pasted_and_a_negative_brokerage_line(
    connection: sqlite3.Connection, broker: int
) -> None:
    """Check: the account's own rules hold for pasted lines too."""
    assert refused_paste(connection, broker, " \n ") == pv.NOTHING_PASTED_MESSAGE
    assert "less than zero" in refused_paste(connection, broker, "2025-01-31 -1")


def test_a_paste_over_a_taken_day_saves_nothing_until_agreed(
    connection: sqlite3.Connection, broker: int
) -> None:
    """Check: the old and new cents; Replace then writes every line."""
    pv.add_past_value(connection, broker, JUNE_30, "100", TODAY)
    pasted = "2025-01-31 7\n2025-06-30 100.01"

    with pytest.raises(pv.DayTakenError) as taken:
        pv.add_pasted_values(connection, broker, pasted, TODAY)

    assert taken.value.replacements == (pv.Replacement(JUNE_30, 10_000, 10_001),)
    assert [row[2] for row in stored(connection)] == [10_000]
    result = pv.add_pasted_values(
        connection, broker, pasted, TODAY, agreed=taken.value.confirmation
    )
    assert len(result.saved) == 2
    assert sorted(row[2] for row in stored(connection)) == [700, 10_001]


def test_an_agreement_is_void_when_the_stored_amount_changed(
    connection: sqlite3.Connection, broker: int
) -> None:
    """Check: a change made meanwhile (another window) is asked about again."""
    pv.add_past_value(connection, broker, JUNE_30, "100", TODAY)
    with pytest.raises(pv.DayTakenError) as first:
        pv.add_past_value(connection, broker, JUNE_30, "200", TODAY)
    connection.execute("UPDATE past_values SET value_cents = 15000")

    with pytest.raises(pv.DayTakenError):
        pv.add_past_value(
            connection, broker, JUNE_30, "200", TODAY, agreed=first.value.confirmation
        )
    assert [row[2] for row in stored(connection)] == [15_000]


def test_the_same_amount_again_is_already_saved(
    connection: sqlite3.Connection, broker: int
) -> None:
    """Check: nothing is replaced, so nothing is asked."""
    pv.add_past_value(connection, broker, JUNE_30, "100", TODAY, NOW)

    result = pv.add_past_value(connection, broker, JUNE_30, "100.00", TODAY)

    assert result.saved == ()
    assert result.already == (pv.Entry(JUNE_30, 10_000),)
    assert len(stored(connection)) == 1


def test_replace_saves_nothing_when_a_free_day_is_now_typed(
    connection: sqlite3.Connection, broker: int
) -> None:
    """Check: the question was about June; July must not be saved by its button."""
    pv.add_past_value(connection, broker, JUNE_30, "100", TODAY)
    with pytest.raises(pv.DayTakenError) as taken:
        pv.add_past_value(connection, broker, JUNE_30, "250", TODAY)
    agreed = taken.value.confirmation

    with pytest.raises(
        pv.PastValueError, match="changed since the question. Nothing was saved"
    ):
        pv.add_past_value(
            connection,
            broker,
            datetime.date(2025, 7, 31),
            "250",
            TODAY,
            agreed=agreed,
        )
    assert [row[2] for row in stored(connection)] == [10_000]


def test_replace_pressed_twice_says_already_saved(
    connection: sqlite3.Connection, broker: int
) -> None:
    """Check: the second press must not claim that nothing was saved."""
    pv.add_past_value(connection, broker, JUNE_30, "100", TODAY)
    with pytest.raises(pv.DayTakenError) as taken:
        pv.add_past_value(connection, broker, JUNE_30, "250", TODAY)
    agreed = taken.value.confirmation
    pv.add_past_value(connection, broker, JUNE_30, "250", TODAY, agreed=agreed)

    result = pv.add_past_value(connection, broker, JUNE_30, "250", TODAY, agreed=agreed)

    assert result.already == (pv.Entry(JUNE_30, 25_000),)
    assert [row[2] for row in stored(connection)] == [25_000]
