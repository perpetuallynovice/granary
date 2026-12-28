"""Tests that a deleted purchase stays out when the bank sends it again.

Every way of coming back is here: the same file, another file of the same bank,
SimpleFIN and Enable Banking, with a date up to five days off and with another
text; each is loaded twice. Then the rows that only nearly fit, which must count. No
network and no real data: the files and replies are invented.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import (
    add_brokerage_row,
    capital_one_card_file,
    easybank_card_file,
)
from sync_stand_in import synced_row
from test_cross_source import counted_total, load_csv, load_sync, transaction_id_of

from finance import (
    deleted,
    deleted_list,
    duplicate_pairs,
    duplicates,
    records,
    transfers,
    uploads,
)
from finance.parsers.common import UploadError
from finance.sync_rows import SyncedRow

NOW = datetime.datetime(2026, 11, 3, 9, 0)
MARCH_10 = datetime.date(2026, 3, 10)
COFFEE_TEXT = "STARBUCKS #123 SEATTLE"
OTHER_ROW = (MARCH_10, -1999, "BOOK NOOK")


def day(offset: int) -> datetime.date:
    """Helper: a day before or after 10 March."""
    return MARCH_10 + datetime.timedelta(days=offset)


def coffee(offset: int = 0, cents: int = -450, text: str = COFFEE_TEXT) -> tuple:
    """Helper: a coffee as a row of a card file."""
    return day(offset), cents, text


def synced(name: str, offset: int = 0, cents: int = -450) -> SyncedRow:
    """Helper: a coffee as the bank's service writes it."""
    return synced_row(name, day(offset), cents, "Starbucks")


@pytest.fixture
def card(make_account: Callable[[str], int]) -> int:
    """An invented Capital One card account (USD)."""
    return make_account("capital_one_card")


@pytest.fixture
def deleted_coffee(connection: sqlite3.Connection, card: int) -> int:
    """A coffee from a card file that the user deleted; another row still counts."""
    load_csv(connection, card, [coffee(), OTHER_ROW])
    row = transaction_id_of(connection, COFFEE_TEXT)
    deleted.delete(connection, [row], NOW)
    assert counted_total(connection) == OTHER_ROW[1]
    return row


def copies(connection: sqlite3.Connection) -> list[tuple[int, int]]:
    """Helper: every copy with the row it looks like."""
    rows = connection.execute(
        "SELECT transaction_id, copy_of FROM deleted_transactions"
        " WHERE copy_of IS NOT NULL ORDER BY transaction_id"
    )
    return [tuple(row) for row in rows]


# --- Every way of coming back -----------------------------------------------------

Load = Callable[[sqlite3.Connection, int], uploads.LoadResult]
# Way -> how it is loaded, and how many rows it leaves out the first time.
WAYS: dict[str, tuple[Load, int]] = {
    "the same file": (lambda c, a: load_csv(c, a, [coffee(), OTHER_ROW]), 0),
    "the same rows in another order": (
        lambda c, a: load_csv(c, a, [OTHER_ROW, coffee()]),
        0,
    ),
    "another file, other text": (
        lambda c, a: load_csv(c, a, [coffee(text="STARBUCKS 123"), OTHER_ROW]),
        1,
    ),
    "another file, 5 days later": (lambda c, a: load_csv(c, a, [coffee(5)]), 1),
    "another file, 5 days earlier": (lambda c, a: load_csv(c, a, [coffee(-5)]), 1),
    "SimpleFIN, same day": (lambda c, a: load_sync(c, a, [synced("sf-1")]), 1),
    "SimpleFIN, 2 days later": (lambda c, a: load_sync(c, a, [synced("sf-1", 2)]), 1),
    "SimpleFIN, 5 days later": (lambda c, a: load_sync(c, a, [synced("sf-1", 5)]), 1),
    "SimpleFIN, 5 days earlier": (
        lambda c, a: load_sync(c, a, [synced("sf-1", -5)]),
        1,
    ),
}


@pytest.mark.parametrize("way", WAYS)
def test_a_deleted_purchase_does_not_come_back(
    connection: sqlite3.Connection, card: int, deleted_coffee: int, way: str
) -> None:
    """Check: no total changes, also the second time."""
    load, left_out = WAYS[way]
    total = counted_total(connection)

    first = load(connection, card)

    assert counted_total(connection) == total
    assert first.left_out_as_deleted == left_out
    assert first.possible_duplicates == 0
    assert [original for _, original in copies(connection)] == (
        [deleted_coffee] * left_out
    )
    # The rows are stored all the same, because bank rows are never thrown away.
    assert first.rows_added == left_out

    again = load(connection, card)

    assert counted_total(connection) == total
    assert (again.rows_added, again.left_out_as_deleted) == (0, 0)


@pytest.mark.parametrize("offset", [0, 2, 5, -5])
def test_a_deleted_euro_purchase_does_not_come_back_by_enable_banking(
    connection: sqlite3.Connection, offset: int
) -> None:
    """Check: for the other service, by purchase day and by booking day."""
    account = records.add_account(
        connection, "Euro Card", "Test Bank", "p2", "EUR", "easybank_card"
    )
    file = easybank_card_file(
        [
            (
                "1000000001",
                "10.03.2026",
                "-4,50 €",
                "Belastung",
                "abgerechnet",
                "TEST CAFE",
            )
        ]
    )
    uploads.load_upload(connection, account, "easy.csv", file, NOW)
    assert counted_total(connection) == -450
    deleted.delete(connection, [transaction_id_of(connection, "TEST CAFE")], NOW)

    by_day = SyncedRow("eb-1", day(offset), -450, "EUR", "Test Cafe", True)
    # Bought 9 days earlier, but booked near the deleted row.
    by_booking = SyncedRow(
        "eb-1", day(-9), -450, "EUR", "Test Cafe", True, booked_on=day(offset)
    )
    row = by_day if offset != 2 else by_booking
    for expected in (1, 0):
        result = uploads.load_sync(connection, account, "enable_banking", [row], NOW)
        assert result.left_out_as_deleted == expected
        assert counted_total(connection) == 0
    # The bank's own file again.
    again = uploads.load_upload(connection, account, "easy.csv", file, NOW)
    assert (again.rows_added, counted_total(connection)) == (0, 0)


def test_a_deleted_synced_purchase_does_not_come_back_by_file_or_new_id(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the other way round, also when the service gives a new ID."""
    load_sync(connection, card, [synced("sf-1")])
    deleted.delete(connection, [transaction_id_of(connection, "Starbucks")], NOW)

    assert load_sync(connection, card, [synced("sf-1")]).rows_added == 0
    assert load_sync(connection, card, [synced("sf-9", 1)]).left_out_as_deleted == 1
    # The new ID is a copy now. So the next file finds the deleted row itself.
    assert load_csv(connection, card, [coffee(2)]).left_out_as_deleted == 1
    assert counted_total(connection) == 0


def test_ten_syncs_later_it_is_still_out(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: there is still only one copy."""
    total = counted_total(connection)
    for _ in range(10):
        load_sync(connection, card, [synced("sf-1", 2)])
        assert counted_total(connection) == total
    assert len(copies(connection)) == 1


def test_a_deleted_transfer_that_arrives_again_stays_out_on_both_sides(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: each half is a copy of its own row, and no new pair is made."""
    accounts = [make_account("capital_one_card") for _ in range(2)]
    for account, cents in zip(accounts, (-30000, 30000), strict=True):
        load_csv(connection, account, [coffee(0, cents, f"MOVE {cents}")])
    assert connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0] == 1
    deleted.delete(connection, [transaction_id_of(connection, "MOVE 30000")], NOW)

    for account, cents in zip(accounts, (-30000, 30000), strict=True):
        result = load_sync(connection, account, [synced(f"sf{account}", 1, cents)])
        assert result.left_out_as_deleted == 1
        assert result.transfers_found == 0
    assert counted_total(connection) == 0
    assert transfers.detect_transfers(connection, NOW).pairs_added == 0
    (group,) = deleted_list.list_deleted(connection)
    assert (len(group.rows), len(group.copies)) == (2, 2)


def test_a_copy_of_half_a_transfer_is_not_counted(
    connection: sqlite3.Connection, make_account: Callable[..., int]
) -> None:
    """Check: alone it would be spending, although the money went to the broker."""
    card, broker = make_account("capital_one_card"), make_account("schwab_brokerage")
    add_brokerage_row(connection, broker, "2026-03-11", "Funds Received", 70000)
    load_csv(connection, card, [coffee(0, -70000, "TO THE BROKER")])
    ((status,),) = connection.execute("SELECT status FROM transfer_pairs").fetchall()
    assert status == "confirmed"
    moved = transaction_id_of(connection, "TO THE BROKER")
    deleted.delete(connection, [moved], NOW)
    load_sync(connection, card, [synced("sf-1", 1, -70000)])
    ((copy, _),) = copies(connection)

    with pytest.raises(deleted.DeleteError, match="Restore the transfer"):
        deleted.count_copy(connection, copy, NOW)
    assert len(copies(connection)) == 1
    # With the transfer back, the user may say that there were two.
    deleted.restore(connection, [moved], NOW)
    deleted.count_copy(connection, copy, NOW)
    assert copies(connection) == []


# --- Rows that only nearly fit ----------------------------------------------------


@pytest.mark.parametrize(
    "row",
    [
        synced("sf-1", 6),
        synced("sf-1", 0, -451),
        synced("sf-1", 0, 450),
    ],
    ids=["6 days", "one cent more", "money in"],
)
def test_a_row_that_only_nearly_fits_counts(
    connection: sqlite3.Connection, card: int, deleted_coffee: int, row: SyncedRow
) -> None:
    """Check: a row that only nearly fits counts."""
    total = counted_total(connection)
    result = load_sync(connection, card, [row])
    assert result.left_out_as_deleted == 0
    assert counted_total(connection) == total + row.amount_cents


def test_another_account_and_another_currency_count(
    connection: sqlite3.Connection,
    make_account: Callable[[str], int],
    card: int,
    deleted_coffee: int,
) -> None:
    """Check: the currency is the account's, so it is another account too."""
    euros = records.add_account(
        connection, "Euro Card", "Test Bank", "p2", "EUR", "easybank_card"
    )
    total = counted_total(connection)
    assert load_csv(connection, make_account("capital_one_card"), [coffee()])
    row = SyncedRow("eb-1", MARCH_10, -450, "EUR", "Test Cafe", True)
    uploads.load_sync(connection, euros, "enable_banking", [row], NOW)
    assert counted_total(connection) == total - 900
    assert copies(connection) == []


def test_a_typed_row_holds_nothing_back(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the last line. Only bank rows are compared."""
    typed = records.add_transaction(connection, card, MARCH_10, -450, "USD", "HAND")
    deleted.delete(connection, [typed], NOW)
    assert load_csv(connection, card, [coffee()]).left_out_as_deleted == 0
    assert counted_total(connection) == -450


def test_the_five_days_do_not_wander(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: a copy 4 days away holds back nothing 4 days further on."""
    total = counted_total(connection)
    load_csv(connection, card, [coffee(4)])
    assert counted_total(connection) == total
    result = load_csv(connection, card, [coffee(8)])
    assert result.left_out_as_deleted == 0
    assert counted_total(connection) == total - 450


# --- Accounted for ----------------------------------------------------------------


def test_a_second_coffee_counts_when_the_file_also_holds_the_deleted_one(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: the bank shows two purchases, so the new one is a real one."""
    total = counted_total(connection)
    result = load_csv(connection, card, [coffee(), coffee(1)])
    assert (result.rows_added, result.left_out_as_deleted) == (1, 0)
    assert counted_total(connection) == total - 450


def test_an_equal_second_row_in_the_same_file_counts(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: two equal lines on one day are two purchases."""
    total = counted_total(connection)
    result = load_csv(connection, card, [coffee(), coffee()])
    assert (result.rows_added, result.left_out_as_deleted) == (1, 0)
    assert counted_total(connection) == total - 450


def test_a_copy_that_arrives_again_accounts_for_its_group(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: the sync knows the first coffee by its ID, so the second one is new."""
    load_sync(connection, card, [synced("sf-1", 1)])
    total = counted_total(connection)
    result = load_sync(connection, card, [synced("sf-1", 1), synced("sf-2", 2)])
    assert (result.rows_added, result.left_out_as_deleted) == (1, 0)
    assert counted_total(connection) == total - 450


def test_a_possible_duplicate_that_arrives_again_accounts_for_its_group(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the sync's twin was left out before the row was deleted."""
    load_csv(connection, card, [coffee()])
    assert load_sync(connection, card, [synced("sf-1", 1)]).possible_duplicates == 1
    deleted.delete(connection, [transaction_id_of(connection, COFFEE_TEXT)], NOW)
    assert counted_total(connection) == 0

    # The twin alone changes nothing; with a second coffee beside it, that one counts.
    assert load_sync(connection, card, [synced("sf-1", 1)]).rows_added == 0
    assert counted_total(connection) == 0
    result = load_sync(connection, card, [synced("sf-1", 1), synced("sf-2", 2)])
    assert (result.possible_duplicates, result.left_out_as_deleted) == (0, 0)
    assert counted_total(connection) == -450


def test_a_row_before_the_sync_start_accounts_for_its_group(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: "what arrives" is the whole reply, before anything is skipped."""
    load_sync(connection, card, [synced("sf-1", -3)])
    deleted.delete(connection, [transaction_id_of(connection, "Starbucks")], NOW)
    # The file moves the sync's start day to 10 March, after the deleted row.
    load_csv(connection, card, [(day(5), -80, "KIOSK")])
    assert uploads.sync_start_point(connection, card) == MARCH_10
    total = counted_total(connection)

    result = load_sync(connection, card, [synced("sf-1", -3), synced("sf-2", 1)])

    assert (result.before_start_skipped, result.rows_added) == (1, 1)
    assert result.left_out_as_deleted == 0
    assert counted_total(connection) == total - 450


def test_two_deleted_rows_hold_back_two_arrivals(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: a third one counts."""
    load_csv(connection, card, [coffee(), coffee()])
    rows = connection.execute("SELECT transaction_id FROM transactions").fetchall()
    deleted.delete(connection, [row[0] for row in rows], NOW)
    reply = [synced("sf-1"), synced("sf-2", 1), synced("sf-3", 2)]
    assert load_sync(connection, card, reply).left_out_as_deleted == 2
    assert counted_total(connection) == -450
    assert {original for _, original in copies(connection)} == {row[0] for row in rows}


def test_a_row_that_counts_is_matched_before_a_deleted_one(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: two equal coffees, one deleted. The sync brings one, then both."""
    load_csv(connection, card, [coffee(), coffee()])
    first = transaction_id_of(connection, COFFEE_TEXT)
    deleted.delete(connection, [first], NOW)
    one = load_sync(connection, card, [synced("sf-1")])
    assert (one.possible_duplicates, one.left_out_as_deleted) == (1, 0)
    other = load_sync(connection, card, [synced("sf-1"), synced("sf-2")])
    assert (other.possible_duplicates, other.left_out_as_deleted) == (0, 1)
    assert counted_total(connection) == -450


# --- All or nothing, and counting a copy ------------------------------------------


def test_a_refused_file_leaves_nothing_behind(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: one bad line refuses the file, copies and all."""
    rows_before = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    file = capital_one_card_file(
        [("2026-03-12", "STARBUCKS", "4.50", ""), ("no date", "KIOSK", "1.00", "")]
    )
    with pytest.raises(UploadError):
        uploads.load_upload(connection, card, "bad.csv", file, NOW)
    after = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert (after, copies(connection)) == (rows_before, [])


def test_an_error_while_marking_stores_no_row(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: a row and its mark are saved together, or a deleted row would count."""
    connection.execute(
        "CREATE TRIGGER stop_here BEFORE INSERT ON deleted_transactions"
        " BEGIN SELECT RAISE(ABORT, 'stopped'); END"
    )
    total = counted_total(connection)
    uploads_before = connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="stopped"):
        load_sync(connection, card, [synced("sf-1", 1)])
    assert counted_total(connection) == total
    after = connection.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]
    assert after == uploads_before


def test_a_counted_copy_counts_for_good(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: ten syncs and the same file later too."""
    total = counted_total(connection)
    load_sync(connection, card, [synced("sf-1", 2)])
    ((copy, _),) = copies(connection)

    deleted.count_copy(connection, copy, NOW)

    assert counted_total(connection) == total - 450
    for _ in range(10):
        load_sync(connection, card, [synced("sf-1", 2)])
    load_csv(connection, card, [coffee(), OTHER_ROW])
    assert counted_total(connection) == total - 450
    # Restored as well, both count: the user said that they are two purchases.
    deleted.restore(connection, [deleted_coffee], NOW)
    assert counted_total(connection) == total - 900


def test_a_restored_row_keeps_its_copy_out(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: the purchase counts once, also after the next sync."""
    total = counted_total(connection)
    load_sync(connection, card, [synced("sf-1", 2)])
    deleted.restore(connection, [deleted_coffee], NOW)
    assert counted_total(connection) == total - 450
    load_sync(connection, card, [synced("sf-1", 2)])
    assert counted_total(connection) == total - 450
    # It can be deleted once more, and the copy changes nothing about that.
    deleted.delete(connection, [deleted_coffee], NOW)
    assert counted_total(connection) == total


def test_another_purchase_after_a_restore_counts(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: the restored row's twin came already, so the next one is new."""
    total = counted_total(connection)
    load_sync(connection, card, [synced("sf-1", 1)])
    deleted.restore(connection, [deleted_coffee], NOW)
    result = load_sync(connection, card, [synced("sf-1", 1), synced("sf-2", 3)])
    assert result.left_out_as_deleted == 0
    assert counted_total(connection) == total - 900


# --- The Duplicates page ----------------------------------------------------------


def test_a_waiting_pair_rests_while_its_kept_row_is_deleted(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: no question, no choice, and the same question after Restore."""
    load_csv(connection, card, [coffee()])
    load_sync(connection, card, [synced("sf-1", 1)])
    before = duplicate_pairs.list_pairs(connection)
    assert (len(before), duplicates.count_waiting(connection)) == (1, 1)
    row = transaction_id_of(connection, COFFEE_TEXT)
    deleted.delete(connection, [row], NOW)

    assert duplicate_pairs.list_pairs(connection) == []
    assert duplicates.count_waiting(connection) == 0
    with pytest.raises(ValueError, match="deleted. Restore it first"):
        duplicates.keep_both(connection, before[0].mark_id)
    duplicates.confirm_marks(connection, [before[0].mark_id])

    deleted.restore(connection, [row], NOW)
    assert duplicate_pairs.list_pairs(connection) == before
    assert duplicates.count_waiting(connection) == 1


def test_a_decided_pair_says_which_side_is_deleted_and_keeps_its_choice(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: it stays in the list of decided pairs, without a way to undo it."""
    load_csv(connection, card, [coffee()])
    load_sync(connection, card, [synced("sf-1", 1)])
    mark_id = duplicate_pairs.list_pairs(connection)[0].mark_id
    duplicates.confirm_marks(connection, [mark_id])
    deleted.delete(connection, [transaction_id_of(connection, COFFEE_TEXT)], NOW)

    (pair,) = duplicate_pairs.list_pairs(connection, (duplicates.CONFIRMED,))
    assert (pair.first.is_deleted, pair.second.is_deleted) == (True, False)
    assert (pair.first.left_out, pair.second.left_out) == (True, True)
    with pytest.raises(ValueError, match="deleted. Restore it first"):
        duplicates.undo_choice(connection, mark_id)


def test_one_of_two_rows_that_are_no_duplicates_can_be_deleted(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: "Not a duplicate" was chosen, so only the deleted one leaves."""
    load_csv(connection, card, [coffee()])
    load_sync(connection, card, [synced("sf-1", 1)])
    duplicates.keep_both(connection, duplicate_pairs.list_pairs(connection)[0].mark_id)
    assert counted_total(connection) == -900
    deleted.delete(connection, [transaction_id_of(connection, "Starbucks")], NOW)
    assert counted_total(connection) == -450


def test_a_deleted_row_is_no_third_charge(
    connection: sqlite3.Connection, card: int
) -> None:
    """Check: the warning about a third equal charge goes with the row."""
    load_csv(connection, card, [coffee(), coffee(3, text="THIRD")])
    load_sync(connection, card, [synced("sf-1")])
    assert duplicate_pairs.list_pairs(connection)[0].third_charge_date == day(3)
    deleted.delete(connection, [transaction_id_of(connection, "THIRD")], NOW)
    assert duplicate_pairs.list_pairs(connection)[0].third_charge_date is None


def test_no_new_possible_duplicate_leans_on_a_deleted_row(
    connection: sqlite3.Connection, card: int, deleted_coffee: int
) -> None:
    """Check: `read_partners` leaves out deleted rows and copies."""
    load_csv(connection, card, [coffee(1)])
    partners = duplicates.read_partners(connection, card, "simplefin", day(-5), day(5))
    assert [one.amount_cents for one in partners] == [OTHER_ROW[1]]
