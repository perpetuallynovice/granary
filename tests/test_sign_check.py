"""Tests for finance/sync/sign_check.py: do a sync's signs match the CSV?

All rows are invented.
"""

import datetime
import sqlite3

import pytest
from conftest import capital_one_card_file
from sync_stand_in import synced_row

from finance import records, sync_rows, uploads
from finance.parsers.common import ParsedBankRow
from finance.sync import links, reasons, sign_check
from finance.sync import records as sync_records
from finance.sync.sign_check import CsvAmount, SignComparison

NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)


def day(number: int) -> datetime.date:
    """Helper: a day in December 2026."""
    return datetime.date(2026, 12, number)


def synced(rows: list[tuple[int, int]]) -> list[ParsedBankRow]:
    """Helper: posted synced rows from `(day of month, cents)` pairs."""
    raw = [
        synced_row(f"id-{index}", day(number), cents, "Invented")
        for index, (number, cents) in enumerate(rows)
    ]
    return sync_rows.to_parsed_rows("simplefin", raw, "USD")


def compare(
    synced_pairs: list[tuple[int, int]], csv_pairs: list[tuple[int, int]]
) -> SignComparison:
    """Helper: compare `(day, cents)` lists from each source."""
    csv_rows = [CsvAmount(day(number), cents) for number, cents in csv_pairs]
    return sign_check.compare_signs(synced(synced_pairs), csv_rows)


# --- compare_signs --------------------------------------------------------------


@pytest.mark.parametrize(
    ("synced_pairs", "csv_pairs", "agreeing", "disagreeing"),
    [
        ([], [], 0, 0),
        ([(10, -1234)], [(10, -1234)], 1, 0),
        ([(10, -1234)], [(10, 1234)], 0, 1),
        # Odd cents: one cent out against one cent in.
        ([(10, -1)], [(10, 1)], 0, 1),
        ([(10, -1234)], [(10, -1235)], 0, 0),
        # Five days apart pairs; six does not.
        ([(10, -500)], [(15, -500)], 1, 0),
        ([(10, -500)], [(16, -500)], 0, 0),
        ([(10, -500)], [(4, 500)], 0, 0),
        # One CSV row can prove only one synced row.
        ([(10, -500), (11, -500)], [(10, -500)], 1, 0),
        # A same-sign partner is taken before a nearer opposite-sign one.
        ([(10, -500)], [(10, 500), (13, -500)], 1, 0),
        # A zero amount has no sign, so it proves nothing.
        ([(10, 0)], [(10, 0)], 0, 0),
    ],
)
def test_pairing(
    synced_pairs: list, csv_pairs: list, agreeing: int, disagreeing: int
) -> None:
    """Check: one to one, same size, within 5 days, same sign first."""
    assert compare(synced_pairs, csv_pairs) == SignComparison(agreeing, disagreeing)


def test_a_refund_of_the_same_size_does_not_make_a_correct_reply_disagree() -> None:
    """Check: every same-sign pair is made before any opposite-sign one.

    The purchase on the 8th is not in the CSV. It must not grab the refund's
    CSV row and leave the correctly signed refund without a partner.
    """
    assert compare([(8, -2500), (11, 2500)], [(11, 2500)]) == SignComparison(1, 0)


def test_the_nearest_same_sign_row_is_taken() -> None:
    """Check: the later synced row still finds the partner left for it."""
    result = compare([(10, -500), (14, -500)], [(14, -500), (10, -500)])

    assert result == SignComparison(2, 0)


# --- decide: every stored state against every comparison -------------------------

MISMATCH = "sign_mismatch"
UNCHECKED = "sign_unchecked"


@pytest.mark.parametrize(
    ("status", "agreeing", "disagreeing", "expected"),
    [
        # More disagree than agree: refused, whatever the link was before.
        ("unchecked", 0, 1, ("refused", MISMATCH)),
        ("confirmed", 0, 1, ("refused", MISMATCH)),
        ("refused", 0, 1, (None, MISMATCH)),
        ("unchecked", 3, 4, ("refused", MISMATCH)),
        ("confirmed", 3, 4, ("refused", MISMATCH)),
        # At least 3 agree and more agree than disagree: confirmed.
        ("unchecked", 3, 0, ("confirmed", None)),
        ("refused", 3, 0, ("confirmed", None)),
        ("confirmed", 3, 0, (None, None)),
        ("unchecked", 4, 3, ("confirmed", None)),
        # Anything else: an unproven link waits, a confirmed one stores.
        ("unchecked", 0, 0, (None, UNCHECKED)),
        ("refused", 0, 0, (None, UNCHECKED)),
        ("confirmed", 0, 0, (None, None)),
        ("unchecked", 2, 0, (None, UNCHECKED)),
        ("refused", 2, 0, (None, UNCHECKED)),
        ("confirmed", 2, 0, (None, None)),
        ("unchecked", 3, 3, (None, UNCHECKED)),
        ("refused", 3, 3, (None, UNCHECKED)),
        ("confirmed", 3, 3, (None, None)),
    ],
)
def test_decide(status: str, agreeing: int, disagreeing: int, expected: tuple) -> None:
    """Check: (new status or None, stop reason or None)."""
    comparison = SignComparison(agreeing, disagreeing)

    assert sign_check.decide(status, comparison) == expected


# --- reading the CSV rows, and check_link ---------------------------------------


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented card account holding three CSV purchases."""
    account = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    csv_file = capital_one_card_file(
        [
            ("2026-12-02", "SHOP ONE", "10.01", ""),
            ("2026-12-05", "SHOP TWO", "20.03", ""),
            ("2026-12-09", "SHOP THREE", "30.07", ""),
        ]
    )
    uploads.load_upload(connection, account, "invented.csv", csv_file)
    return account


def test_only_csv_bank_rows_of_the_account_and_range_are_read(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: manual rows, synced rows, other accounts and other dates are left out."""
    records.add_transaction(connection, card, day(5), -4040, "USD", "Manual row")
    other = records.add_account(
        connection, "Other", "Test Bank", "p1", "USD", "capital_one_card"
    )
    other_file = capital_one_card_file([("2026-12-05", "SHOP", "50.05", "")])
    uploads.load_upload(connection, other, "other.csv", other_file)
    later_row = synced_row("s-1", day(14), -6060, "Synced row")
    uploads.load_sync(connection, card, "simplefin", [later_row])

    everything = sign_check.read_csv_amounts(connection, card, day(1), day(31))
    narrow = sign_check.read_csv_amounts(connection, card, day(5), day(5))

    assert sorted(row.amount_cents for row in everything) == [-3007, -2003, -1001]
    assert narrow == [CsvAmount(day(5), -2003)]


def linked(connection: sqlite3.Connection, card: int) -> links.AccountLink:
    """Helper: link the card account and return the link."""
    links.link_account(connection, card, "simplefin", "fake-1")
    (link,) = links.list_links(connection)
    return link


def test_check_link_confirms_and_records_when(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: three agreeing rows confirm, and nothing stops the sync."""
    link = linked(connection, card)
    rows = synced([(2, -1001), (5, -2003), (9, -3007)])

    reason = sign_check.check_link(connection, link, rows, NOW)

    assert reason is None
    (stored,) = links.list_links(connection)
    assert stored.sign_status == "confirmed"
    assert stored.sign_checked_at == sync_records.sync_time(NOW)


def test_check_link_refuses_flipped_signs(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the same rows with every sign flipped."""
    link = linked(connection, card)
    rows = synced([(2, 1001), (5, 2003), (9, 3007)])

    reason = sign_check.check_link(connection, link, rows, NOW)

    assert reason == "sign_mismatch"
    assert links.list_links(connection)[0].sign_status == "refused"


def test_check_link_writes_nothing_when_the_status_stays(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: `sign_checked_at` is when the status last CHANGED."""
    link = linked(connection, card)

    reason = sign_check.check_link(connection, link, [], NOW)

    assert reason == "sign_unchecked"
    (stored,) = links.list_links(connection)
    assert (stored.sign_status, stored.sign_checked_at) == ("unchecked", None)


def test_no_sign_message_says_purchases() -> None:
    """Check: any matching transaction counts, so no message names purchases."""
    for code in (reasons.REASON_SIGN_UNCHECKED, reasons.REASON_SIGN_MISMATCH):
        assert "purchase" not in reasons.describe(code, "SimpleFIN")
    assert "3 matching transactions" in reasons.describe(
        reasons.REASON_SIGN_UNCHECKED, "SimpleFIN"
    )
