"""Tests for finance/sync/month_check.py: one month of SimpleFIN against the CSV.

Every row and reply is invented, and a fake transport answers instead of the
network. The month checked is November 2026; "now" is 16 December 2026.
"""

import datetime
import sqlite3
from pathlib import Path

import enable_banking_replies as banking
import pytest
import simplefin_replies as replies
from conftest import (
    capital_one_card_file,
    sparkasse_checking_file,
    sparkasse_row,
)

from finance import deleted, records, uploads, web
from finance.sync import consents, links, month_check, simplefin
from finance.sync.month_check import MonthCheckLine
from finance.sync.providers import StopAllAccounts
from finance.sync_rows import SyncedRow

NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)

# Three November purchases, with odd cents, as the CSV has them.
NOVEMBER_CSV = [
    ("2026-11-03", "SHOP ONE", "10.01", ""),
    ("2026-11-12", "SHOP TWO", "20.03", ""),
    ("2026-11-21", "SHOP THREE", "30.07", ""),
]


@pytest.fixture(autouse=True)
def connected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Save the invented access address in a temporary secrets folder."""
    replies.save_invented_access_address(monkeypatch, tmp_path)


@pytest.fixture
def account(connection: sqlite3.Connection) -> int:
    """A linked card account holding the three November CSV rows."""
    account_id = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    uploads.load_upload(
        connection, account_id, "invented.csv", capital_one_card_file(NOVEMBER_CSV)
    )
    links.link_account(connection, account_id, "simplefin", "acc-1")
    return account_id


def row(row_id: str, amount: str, month: int, day: int, **options: object) -> dict:
    """Helper: an invented posted SimpleFIN row at noon UTC on a day of 2026."""
    moment = datetime.datetime(2026, month, day, 12, tzinfo=datetime.UTC)
    return replies.transaction(row_id, amount, int(moment.timestamp()), **options)


def same_three(sign: str = "-") -> list[dict]:
    """Helper: the three November purchases as SimpleFIN would send them."""
    return [
        row("s-1", sign + "10.01", 11, 3),
        row("s-2", sign + "20.03", 11, 12),
        row("s-3", sign + "30.07", 11, 21),
    ]


def check(
    connection: sqlite3.Connection, transactions: list[dict], errlist: tuple = ()
) -> list[MonthCheckLine]:
    """Helper: check November against a reply holding these transactions."""
    text = replies.reply(
        [replies.account("acc-1", "Card", "con-1", "USD", transactions)], [], errlist
    )
    return month_check.check_month(
        connection, 2026, 11, NOW, replies.FakeTransport(text)
    )


def test_it_sends_one_counted_request_for_the_month_and_five_days_each_side(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: 27 October to 6 December, purpose `month_check`."""
    transport = replies.FakeTransport(replies.reply([], []))

    month_check.check_month(connection, 2026, 11, NOW, transport)

    (request,) = transport.requests
    assert request.query == {
        "version": "2",
        "start-date": str(simplefin.start_seconds(datetime.date(2026, 10, 27))),
        "end-date": str(simplefin.start_seconds(datetime.date(2026, 12, 6))),
    }
    purposes = connection.execute("SELECT purpose FROM sync_requests").fetchall()
    assert [tuple(purpose) for purpose in purposes] == [("month_check",)]


def test_december_ends_in_the_next_year() -> None:
    """Check: the month after December is January of the next year."""
    assert month_check.month_bounds(2026, 12) == (
        datetime.date(2026, 12, 1),
        datetime.date(2026, 12, 31),
    )


def test_a_matching_month(connection: sqlite3.Connection, account: int) -> None:
    """Check: same counts, same totals, nothing new, every sign agrees."""
    assert check(connection, same_three()) == [
        MonthCheckLine(
            account_id=account,
            account_name="Card",
            currency="USD",
            csv_count=3,
            csv_total_cents=-6011,
            synced_count=3,
            synced_total_cents=-6011,
            would_be_new=0,
            sign_agreeing=3,
            sign_disagreeing=0,
            refused=None,
        )
    ]


def test_only_posted_rows_dated_inside_the_month_are_counted(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: rows of the five extra days and pending rows are left out."""
    extra = [
        row("before", "-1.11", 10, 30),
        row("after", "-2.22", 12, 2),
        row("pending", "-3.33", 11, 25, pending=True),
    ]

    (line,) = check(connection, same_three() + extra)

    assert (line.synced_count, line.synced_total_cents) == (3, -6011)


def test_a_row_the_csv_does_not_have_would_be_new(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: neither a stored ID nor a duplicate partner."""
    (line,) = check(connection, same_three() + [row("s-4", "-0.07", 11, 15)])

    assert (line.synced_count, line.would_be_new) == (4, 1)


def test_two_identical_purchases_pair_with_one_csv_row_only(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: pairing is one to one, so the second coffee would be new."""
    (line,) = check(connection, same_three() + [row("s-4", "-10.01", 11, 3)])

    assert line.would_be_new == 1


def test_a_row_stored_by_its_id_is_not_new(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: a row an earlier sync stored, with no CSV partner at all."""
    stored = SyncedRow(
        transaction_id="s-4",
        txn_date=datetime.date(2026, 11, 28),
        amount_cents=-7,
        currency="USD",
        description="INVENTED KIOSK",
        is_posted=True,
    )
    loaded = uploads.load_sync(connection, account, "simplefin", [stored])
    assert loaded.rows_added == 1

    (line,) = check(connection, same_three() + [row("s-4", "-0.07", 11, 28)])

    assert line.would_be_new == 0
    # The stored synced row is not a CSV row, so the CSV column does not move.
    assert line.csv_count == 3


def test_the_twin_of_a_deleted_row_is_not_new(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: a sync would leave it out, so it would count nowhere."""
    rows = connection.execute("SELECT transaction_id FROM transactions").fetchall()
    deleted.delete(connection, [row[0] for row in rows])

    (line,) = check(connection, same_three())

    assert (line.would_be_new, line.csv_count, line.sign_agreeing) == (0, 3, 3)


def test_flipped_signs_are_counted_as_disagreeing(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: a service that writes purchases as positive is caught."""
    (line,) = check(connection, same_three(sign=""))

    assert (line.sign_agreeing, line.sign_disagreeing) == (0, 3)


@pytest.mark.parametrize(
    ("transactions", "errlist", "reason"),
    [
        ([row("bad", "1.234", 11, 3)], (), "reply_refused"),
        ([], (replies.error("con.auth", conn_id="con-1"),), "bank_login_needed"),
    ],
)
def test_an_account_that_cannot_be_read_says_why(
    connection: sqlite3.Connection,
    account: int,
    transactions: list[dict],
    errlist: tuple,
    reason: str,
) -> None:
    """Check: the line carries the same reason a sync would record."""
    (line,) = check(connection, transactions, errlist)

    assert line.refused == reason
    assert (line.synced_count, line.would_be_new) == (0, 0)


def test_a_linked_account_missing_from_the_reply_says_so(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: `account_not_in_reply`."""
    transport = replies.FakeTransport(replies.reply([], []))

    (line,) = month_check.check_month(connection, 2026, 11, NOW, transport)

    assert line.refused == "account_not_in_reply"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("<html>maintenance</html>", "reply_refused"),
        (replies.reply([], [], [replies.error("gen.auth")]), "access_turned_off"),
    ],
)
def test_a_reply_that_stops_everything_raises(
    connection: sqlite3.Connection, account: int, text: str, reason: str
) -> None:
    """Check: an unreadable reply and `gen.auth`."""
    with pytest.raises(StopAllAccounts) as stopped:
        month_check.check_month(connection, 2026, 11, NOW, replies.FakeTransport(text))

    assert stopped.value.reason == reason


def test_no_simplefin_links_sends_nothing(connection: sqlite3.Connection) -> None:
    """Check: there is nothing to compare, so no request is spent."""
    transport = replies.FakeTransport()

    assert month_check.check_month(connection, 2026, 11, NOW, transport) == []
    assert transport.requests == []


def test_nothing_is_stored_except_the_request_count(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: even a row that would be new is not stored."""

    def data_lines() -> list[str]:
        return [
            line
            for line in connection.iterdump()
            if "sync_requests" not in line and "sqlite_sequence" not in line
        ]

    before = data_lines()

    check(connection, same_three() + [row("s-4", "-0.07", 11, 15)])

    assert data_lines() == before


def test_a_service_error_passes_through(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: the command line prints its fixed message."""
    error = web.ServiceError("SimpleFIN", "unreachable", None)

    with pytest.raises(web.ServiceError):
        month_check.check_month(
            connection, 2026, 11, NOW, replies.FakeTransport(error=error)
        )


def test_a_brokerage_account_is_not_checked(
    connection: sqlite3.Connection, account: int
) -> None:
    """Check: it has no transactions to compare."""
    brokerage = records.add_account(
        connection, "Invest", "Test Bank", "p1", "USD", "schwab_brokerage"
    )
    links.link_account(connection, brokerage, "simplefin", "acc-2")
    assert [line.account_name for line in check(connection, [])] == ["Card"]


# --- Enable Banking -------------------------------------------------------------


@pytest.fixture
def lennoxs_account(
    connection: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> int:
    """An invented euro account with one November CSV row, covered and linked."""
    banking.save_invented_key(monkeypatch, tmp_path)
    account_id = records.add_account(
        connection, "L Town Giro", "Test Bank", "p2", "EUR", "sparkasse_checking"
    )
    csv_row = sparkasse_row(Buchungstag="10.11.26", Betrag="-12,34")
    uploads.load_upload(
        connection, account_id, "invented.csv", sparkasse_checking_file([csv_row])
    )
    consents.save_consent(
        connection,
        banking.BANK_NAME,
        "DE",
        NOW + datetime.timedelta(days=90),
        [
            consents.ConsentAccount(
                banking.ACCOUNT_HASH, "uid-1", "Girokonto", "EUR", "CACC"
            )
        ],
        NOW,
    )
    links.link_account(connection, account_id, "enable_banking", banking.ACCOUNT_HASH)
    return account_id


def check_enable_banking(
    connection: sqlite3.Connection, rows: object
) -> tuple[MonthCheckLine, banking.FakeBank]:
    """Helper: check November against these transactions."""
    fake = banking.FakeBank({"/transactions": rows})
    [line] = month_check.check_month(
        connection, 2026, 11, NOW, fake, service="enable_banking"
    )
    return line, fake


def test_an_enable_banking_month_is_compared_the_same_way(
    connection: sqlite3.Connection, lennoxs_account: int
) -> None:
    """Check: one matching row and one the CSV does not have."""
    line, fake = check_enable_banking(
        connection,
        banking.page(
            banking.entry("a", "12.34", booking_date="2026-11-10"),
            banking.entry("b", "5.01", booking_date="2026-11-20"),
            banking.entry("c", "9.99", booking_date="2026-12-03"),
            banking.entry(None, "1.00", status="PDNG"),
        ),
    )
    assert (line.account_id, line.currency) == (lennoxs_account, "EUR")
    assert (line.csv_count, line.csv_total_cents) == (1, -1234)
    assert (line.synced_count, line.synced_total_cents) == (2, -1735)
    assert line.would_be_new == 1
    assert (line.sign_agreeing, line.sign_disagreeing) == (1, 0)

    [request] = fake.requests
    assert request.query["date_from"] == "2026-10-27"
    assert request.query["date_to"] == "2026-12-05"
    purposes = connection.execute("SELECT purpose FROM sync_requests").fetchall()
    assert [row["purpose"] for row in purposes] == ["month_check"]
    stored = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert stored == 1


def test_a_csv_row_stored_under_its_booking_day_is_not_new(
    connection: sqlite3.Connection, lennoxs_account: int
) -> None:
    """Check: the CSV row is dated 10 November; the purchase was on the 2nd."""
    late = banking.entry(
        "a", "12.34", booking_date="2026-11-10", note=("2026-11-02T14:32 Debitk.1",)
    )
    line, _ = check_enable_banking(connection, banking.page(late))
    assert line.synced_count == 1
    assert line.would_be_new == 0


def test_an_enable_banking_account_that_cannot_be_read_says_why(
    connection: sqlite3.Connection, lennoxs_account: int
) -> None:
    """Check: a bank that does not go back that far."""
    line, _ = check_enable_banking(
        connection, banking.service_error("WRONG_TRANSACTIONS_PERIOD")
    )
    assert line.refused == "history_too_short"
    assert line.synced_count == 0


def test_each_service_checks_only_its_own_accounts(
    connection: sqlite3.Connection, account: int, lennoxs_account: int
) -> None:
    """Check: SimpleFIN's check never asks Enable Banking, and the other way round."""
    transport = replies.FakeTransport(replies.reply([], []))
    lines = month_check.check_month(connection, 2026, 11, NOW, transport)
    assert [line.account_id for line in lines] == [account]
    assert len(transport.requests) == 1

    line, _ = check_enable_banking(connection, banking.page())
    assert line.account_id == lennoxs_account
