"""Tests for deleting and restoring a transaction (`finance/deleted.py`).

They come in this order: the table and its triggers, the view,
what goes along, deleting, restoring, and what is refused while a row is deleted. How a
deleted row stays out when the bank sends it again is in `test_deleted_arrivals.py`.

The yardstick for deleting is a copy of the same household from which the row was really
removed: every figure must be the same in both. Everything here is invented.
"""

import dataclasses
import datetime
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import everything_before
import other_households
import pytest
import whole_answers
from conftest import TEST_DATE, copy_of, insert_cross_source_pair
from everything_before import NOW, Household

from finance import (
    break_up,
    bulk_categories,
    categories,
    category_changes,
    category_jobs,
    db,
    deleted,
    deleted_guards,
    deleted_list,
    duplicates,
    extra_categories,
    flights,
    items,
    linking,
    manual_entries,
    map_corrections,
    people,
    queries,
    records,
    refund_guards,
    refund_links,
    search,
    splits,
    transfers,
)

MARK_SQL = "INSERT INTO deleted_transactions VALUES (?, '2026-12-26T12:00:00', ?)"
SPENDING = queries.Filters(datetime.date(2026, 1, 1), datetime.date(2026, 12, 31))


@pytest.fixture(scope="module")
def household_template(
    tmp_path_factory: pytest.TempPathFactory, empty_template: sqlite3.Connection
) -> Iterator[tuple[sqlite3.Connection, Household]]:
    """Build the household with one row of every kind once for this file."""
    folder = tmp_path_factory.mktemp("deleted")
    template = copy_of(empty_template, folder / "household.db")
    yield template, everything_before.build_every_kind(template)
    template.close()


@pytest.fixture
def home(
    household_template: tuple[sqlite3.Connection, Household], tmp_path: Path
) -> Iterator[tuple[sqlite3.Connection, Household]]:
    """Give a test its own copy of the household, and the numbers of its rows."""
    template, rows = household_template
    own_copy = copy_of(template, tmp_path / "home.db")
    yield own_copy, rows
    own_copy.close()


@pytest.fixture(scope="module")
def figures_before(
    household_template: tuple[sqlite3.Connection, Household],
) -> dict[str, str]:
    """Collect the household's main figures once, before anything is deleted."""
    return everything_before.main_figures(household_template[0])


def mark(connection: sqlite3.Connection, row: int, copy_of_row: int | None = None):
    """Helper: put a mark on a row by raw SQL."""
    connection.execute(MARK_SQL, (row, copy_of_row))


def shown_ids(connection: sqlite3.Connection) -> list[int]:
    """Helper: the numbers of the rows in the view, once per piece."""
    rows = connection.execute(
        "SELECT transaction_id FROM v_effective_transactions ORDER BY transaction_id"
    )
    return [row[0] for row in rows]


def spent_by_month(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: what was spent in each month of 2026, in cents."""
    frame = queries.get_monthly_figures(connection, SPENDING)
    return dict(zip(frame["month"], frame["spent_cents"], strict=True))


# --- The table and its triggers ---------------------------------------------------


def test_a_mark_needs_a_real_row_and_a_time(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: no unknown row, no empty time, no second mark, no copy of itself."""
    row = add_txn(-500)
    for values in ((999, "now", None), (row, "", None), (row, "now", row)):
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO deleted_transactions VALUES (?, ?, ?)", values
            )
    mark(connection, row)
    with pytest.raises(sqlite3.IntegrityError):
        mark(connection, row)


def test_a_copy_must_look_like_its_original(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: same account, currency and amount, and both from the bank."""
    account = make_account("capital_one_card")
    other_account = make_account("capital_one_card")
    first, twin = insert_cross_source_pair(
        connection, account, -500, "2026-03-01", "2026-03-02"
    )
    other_amount, _ = insert_cross_source_pair(
        connection, account, -501, "2026-03-01", "2026-03-02"
    )
    elsewhere, _ = insert_cross_source_pair(
        connection, other_account, -500, "2026-03-01", "2026-03-02"
    )
    euros, _ = insert_cross_source_pair(
        connection, account, -500, "2026-03-05", "2026-03-06", "EUR"
    )
    typed = records.add_transaction(connection, account, TEST_DATE, -500, "USD", "HAND")
    for wrong in (other_amount, elsewhere, euros, typed):
        with pytest.raises(sqlite3.IntegrityError, match="looks like"):
            mark(connection, wrong, first)
    mark(connection, twin, first)


def test_a_mark_never_changes(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: it can only be taken away."""
    mark(connection, add_txn(-500))
    with pytest.raises(sqlite3.IntegrityError, match="never changed"):
        connection.execute("UPDATE deleted_transactions SET deleted_at = 'later'")


# What the database itself refuses for the deleted row 1, beside the live row 2.
REFUSED_BY_THE_DATABASE = {
    "a pair, money out": "INSERT INTO transfer_pairs (out_transaction_id,"
    " in_transaction_id, status, made_by, created_at)"
    " VALUES (1, 2, 'confirmed', 'user', 'now')",
    "a rejected pair": "INSERT INTO transfer_pairs (out_transaction_id,"
    " in_transaction_id, status, made_by, created_at)"
    " VALUES (1, 2, 'rejected', 'user', 'now')",
    "a refund link": "INSERT INTO refund_links (refund_transaction_id,"
    " purchase_transaction_id, created_at) VALUES (2, 1, 'now')",
    "an item link": "INSERT INTO item_links (transaction_id, item_id, role)"
    " VALUES (1, 1, 'cost')",
    "a flight link": "INSERT INTO flight_links (flight_id, transaction_id)"
    " VALUES (1, 1)",
    "a piece": "INSERT INTO transaction_splits (parent_transaction_id, piece_number,"
    " amount_cents) VALUES (1, 1, -500)",
    "another amount": "UPDATE transactions SET amount_cents = -1"
    " WHERE transaction_id = 1",
}


@pytest.mark.parametrize("what", REFUSED_BY_THE_DATABASE)
def test_the_database_refuses_to_touch_a_deleted_row(
    connection: sqlite3.Connection, account_id: int, what: str
) -> None:
    """Check: by raw SQL, so whatever the code does."""
    row = records.add_transaction(connection, account_id, TEST_DATE, -500, "USD", "OUT")
    second = records.add_account(connection, "Other", "Test Bank", "p2", "USD")
    back = records.add_transaction(connection, second, TEST_DATE, 500, "USD", "IN")
    assert (row, back) == (1, 2)
    items.add_item(connection, "Desk")
    mark(connection, row)
    with pytest.raises(sqlite3.IntegrityError, match="deleted transaction"):
        connection.execute(REFUSED_BY_THE_DATABASE[what])


def test_the_database_keeps_a_deleted_rows_pair_and_pieces(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: a pair is not rejected and pieces are not removed meanwhile."""
    connection, rows = home
    for row in (rows.sent, rows.received, rows.receipt):
        mark(connection, row)
    with pytest.raises(sqlite3.IntegrityError, match="keeps its pair"):
        connection.execute(
            "UPDATE transfer_pairs SET status = 'rejected' WHERE pair_id = 1"
        )
    connection.execute("DELETE FROM flight_links")
    connection.execute("DELETE FROM item_links")
    connection.execute("DELETE FROM refund_links")
    with pytest.raises(sqlite3.IntegrityError, match="keeps its pieces"):
        connection.execute("DELETE FROM transaction_splits")


def test_the_database_refuses_a_new_possible_duplicate_with_a_deleted_row(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: on both sides of the pair."""
    first, twin = insert_cross_source_pair(
        connection, account_id, -500, "2026-03-01", "2026-03-02", "NZD"
    )
    mark(connection, first)
    with (
        db.write_transaction(connection),
        pytest.raises(sqlite3.IntegrityError, match="deleted transaction"),
    ):
        duplicates.insert_marks(connection, [(twin, first)], "now")


# --- The view ---------------------------------------------------------------------


def without_deleting(text: str) -> str:
    """Helper: some views' text with the deleted rows no longer left out."""
    text, count = re.subn(
        r"AND NOT EXISTS \(\s+SELECT 1 FROM deleted_transactions AS gone.*?\n\)\n",
        "",
        text,
        flags=re.DOTALL,
    )
    assert count == 2
    return text


def test_with_nothing_deleted_the_view_gives_the_same_rows_as_before(
    tmp_path: Path, dash_app: object
) -> None:
    """Check: the big household, by the view with and without the new condition.

    `test_sample_answers.py` compares the figures and pages with saved answers.
    """
    connection = whole_answers.build_household(tmp_path / "big.db")
    views = ("v_effective_transactions", "v_refunds_when_they_arrived")

    def read_views() -> list[list[tuple]]:
        found = [connection.execute(f"SELECT * FROM {view}") for view in views]
        return [[tuple(row) for row in rows] for rows in found]

    now = read_views()
    connection.executescript(without_deleting(db.VIEWS_PATH.read_text("utf-8")))
    assert len(now[0]) > 100
    assert read_views() == now
    connection.close()


def test_the_view_leaves_out_a_row_and_all_pieces_of_a_receipt(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: in both halves of the view."""
    connection, rows = home
    before = shown_ids(connection)
    assert before.count(rows.receipt) == 3
    mark(connection, rows.plain)
    mark(connection, rows.receipt)
    gone = {rows.plain, rows.receipt}
    assert shown_ids(connection) == [row for row in before if row not in gone]


@pytest.mark.parametrize("side", ["refund", "purchase"])
def test_a_refund_link_rests_while_one_side_is_deleted(
    home: tuple[sqlite3.Connection, Household], side: str
) -> None:
    """Check: the other row stands by itself, with its own category and day."""
    connection, rows = home
    mark(connection, getattr(rows, side))
    other = rows.purchase if side == "refund" else rows.refund
    row = connection.execute(
        "SELECT * FROM v_effective_transactions WHERE transaction_id = ?", (other,)
    ).fetchone()
    assert row["counts_on"] == row["txn_date"]
    assert row["refund_count"] == 0
    assert row["category"] == ("shopping" if side == "refund" else "misc")


# --- What goes along --------------------------------------------------------------


def names_of(plan: deleted.DeletePlan) -> dict[str, object]:
    """Helper: the effects of a plan that are not empty."""
    fields = {name: getattr(plan, name) for name in plan.__dataclass_fields__}
    rows = {"ticked", "other_halves"}
    return {name: value for name, value in fields.items() if value and name not in rows}


def test_a_plain_row_takes_nothing_along(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: only the row itself, as the window names it."""
    connection, rows = home
    plan = deleted.what_goes_along(connection, [rows.plain])
    assert plan.transaction_ids == (rows.plain,)
    assert names_of(plan) == {}
    (row,) = plan.ticked
    assert (row.txn_date, row.description, row.amount_cents, row.currency) == (
        "2026-03-02",
        "CORNER BAKERY",
        -8420,
        "USD",
    )
    assert (row.account_name, row.is_typed) == ("First Card", False)


@pytest.mark.parametrize("half", ["sent", "received"])
def test_a_transfer_goes_with_its_other_half(
    home: tuple[sqlite3.Connection, Household], half: str
) -> None:
    """Check: from either half, and Who paid loses the amount."""
    connection, rows = home
    plan = deleted.what_goes_along(connection, [getattr(rows, half)])
    assert set(plan.transaction_ids) == {rows.sent, rows.received}
    assert len(plan.ticked) == len(plan.other_halves) == 1
    assert plan.sent_between_people == (deleted.SentMoney(30000, "USD"),)
    # Only the first account has a known balance to work back from.
    assert plan.worked_out_balances == ("First Checking",)


def test_a_transfer_with_both_halves_ticked_is_named_once(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: nothing is marked twice and nothing is "the other half"."""
    connection, rows = home
    plan = deleted.what_goes_along(connection, [rows.sent, rows.received, rows.sent])
    assert plan.transaction_ids == (rows.sent, rows.received)
    assert plan.other_halves == ()
    assert len(plan.sent_between_people) == 1


def test_a_transfer_to_a_brokerage_account_is_only_its_bank_half(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the brokerage half is no transaction, and nobody was sent money."""
    connection, rows = home
    plan = deleted.what_goes_along(connection, [rows.invested])
    assert plan.transaction_ids == (rows.invested,)
    assert names_of(plan) == {"worked_out_balances": ("First Checking",)}


def test_a_purchase_names_its_refund_and_a_refund_its_purchase(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the one that stays is named; with both deleted, neither is."""
    connection, rows = home
    of_purchase = deleted.what_goes_along(connection, [rows.purchase])
    assert names_of(of_purchase) == {
        "resting_refunds": (
            deleted.RestingRefund(rows.refund, None, "2026-04-09", 4000, "USD"),
        )
    }
    of_refund = deleted.what_goes_along(connection, [rows.refund])
    assert names_of(of_refund) == {
        "purchases_left": (deleted.LeftPurchase(rows.purchase, "2026-03-28", True),)
    }
    both = deleted.what_goes_along(connection, [rows.purchase, rows.refund])
    assert names_of(both) == {}
    assert both.transaction_ids == (rows.purchase, rows.refund)


def test_a_receipt_with_several_ties_names_them_all(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: three pieces, an item, a flight and a refund on one row."""
    connection, rows = home
    # Two pieces of one receipt were ticked: both give the number of the whole row.
    plan = deleted.what_goes_along(connection, [rows.receipt, rows.receipt])
    assert plan.transaction_ids == (rows.receipt,)
    assert names_of(plan) == {
        "receipts": (deleted.Receipt(rows.receipt, 3),),
        "resting_refunds": (
            deleted.RestingRefund(rows.piece_refund, None, "2026-05-20", 1000, "USD"),
        ),
        "items": ("Desk",),
        "flights": ("AKL to PDX",),
    }


def test_a_typed_row_does_not_change_balances_worked_out_from_bank_rows(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: such a row is left out of them anyway, so nothing is said."""
    connection, rows = home
    typed = records.add_transaction(
        connection, rows.card, datetime.date(2026, 9, 1), -100, "USD", "HAND"
    )
    connection.execute(
        "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
        " entered_at) VALUES (?, '2026-12-01', -5000, 'USD', 'now')",
        (rows.card,),
    )
    assert deleted.what_goes_along(connection, [typed]).worked_out_balances == ()
    of_bank_row = deleted.what_goes_along(connection, [rows.plain])
    assert of_bank_row.worked_out_balances == ("First Card",)


def test_a_purchase_with_another_refund_does_not_count_in_full(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: of two refunds one goes; with both gone it counts in full."""
    connection, rows = home
    second = records.add_transaction(
        connection, rows.card, datetime.date(2026, 4, 12), 1000, "USD", "BOOTS BACK"
    )
    refund_links.link(connection, (second, None), (rows.purchase, None), NOW)

    def left(*going: int) -> list[bool]:
        plan = deleted.what_goes_along(connection, going)
        return [one.counts_in_full for one in plan.purchases_left]

    assert left(rows.refund) == [False]
    assert left(rows.refund, second) == [True]
    deleted.delete(connection, [second], NOW)
    assert left(rows.refund) == [True]


def test_the_last_bank_row_hands_past_balances_to_the_typed_rows(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: only the last one is named, and only when typed rows wait there."""
    connection, rows = home
    connection.execute(
        "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
        " entered_at) VALUES (?, '2026-12-01', -5000, 'USD', 'now')",
        (rows.card,),
    )
    found = connection.execute(
        "SELECT DISTINCT transaction_id FROM v_effective_transactions"
        " WHERE account_id = ? AND source = 'bank'",
        (rows.card,),
    )
    all_of_them = [row[0] for row in found]
    records.add_transaction(
        connection, rows.card, datetime.date(2026, 9, 1), -100, "USD", "HAND"
    )
    but_one = deleted.what_goes_along(connection, all_of_them[1:])
    assert but_one.balances_from_typed_rows == ()
    everything = deleted.what_goes_along(connection, all_of_them)
    assert everything.balances_from_typed_rows == ("First Card",)
    typed = [
        row[0]
        for row in connection.execute(
            "SELECT transaction_id FROM v_effective_transactions"
            " WHERE account_id = ? AND source = 'manual'",
            (rows.card,),
        )
    ]
    with_typed = deleted.what_goes_along(connection, [*all_of_them, *typed])
    assert with_typed.balances_from_typed_rows == ()


# --- Deleting ---------------------------------------------------------------------

KINDS = [
    "plain",
    "decorated",
    "sent",
    "received",
    "invested",
    "purchase",
    "refund",
    "receipt",
    "piece_refund",
    "item_cost",
    "ticket",
    "typed",
    "monthly",
    "known_shop",
]


# Confirmed pairs of two bank rows with exactly one of them deleted. There may be none:
# the half that is left would be a transfer to a row that nobody can see.
HALF_DELETED_PAIRS_SQL = (
    "SELECT pair_id FROM transfer_pairs AS pair JOIN deleted_transactions AS gone"
    " ON gone.transaction_id IN (pair.out_transaction_id, pair.in_transaction_id)"
    " WHERE pair.status = 'confirmed' AND pair.out_transaction_id IS NOT NULL"
    " AND pair.in_transaction_id IS NOT NULL"
    " GROUP BY pair_id HAVING COUNT(*) = 1"
)


def without_resting_links(found: dict[str, str]) -> dict[str, str]:
    """Helper: figures without the two columns that say a refund's link rests.

    In the yardstick the purchase is really gone, so its refund has no link at all.
    """

    def cleaned(value: object) -> object:
        if isinstance(value, dict):
            return {
                key: cleaned(one)
                for key, one in value.items()
                if key
                not in ("refund_link_id", "refund_link_on_hold", "purchase_txn_date")
            }
        if isinstance(value, list):
            return [cleaned(one) for one in value]
        return value

    return {name: json.dumps(cleaned(json.loads(text))) for name, text in found.items()}


@pytest.mark.parametrize("kind", KINDS)
def test_delete_and_restore_give_back_every_table_and_figure(
    home: tuple[sqlite3.Connection, Household],
    figures_before: dict[str, str],
    tmp_path: Path,
    kind: str,
) -> None:
    """Check: for a row of every kind.

    After deleting, every figure is the one of a household without the row. After
    restoring, every table and figure is as before.
    """
    connection, rows = home
    tables_before = everything_before.tables(connection)
    gone = deleted.delete(connection, [getattr(rows, kind)], NOW)

    is_transfer = kind in ("sent", "received")
    assert len(gone) == (2 if is_transfer else 1)
    assert connection.execute(HALF_DELETED_PAIRS_SQL).fetchall() == []
    tables_after = everything_before.tables(connection)
    changed = everything_before.differences(tables_before, tables_after)
    # The jobs' own tables are worked out again; nothing else but the marks changes.
    worked_out = {"category_suggestions", "monthly_charges", "category_job_runs"}
    assert set(changed) - worked_out == {"deleted_transactions"}

    yardstick = copy_of(connection, tmp_path / "yardstick.db")
    yardstick.execute("DELETE FROM deleted_transactions")
    everything_before.remove_for_real(yardstick, list(gone))
    wanted = without_resting_links(everything_before.main_figures(yardstick))
    found = everything_before.main_figures(connection)
    yardstick.close()
    # A lookup of the brokerage half of every stored pair. The pair itself rests, so no
    # list shows it ("pairs" and "transfer pairs" are compared); Restore needs it.
    del wanted["brokerage partners"]
    counted = without_resting_links(found)
    del counted["brokerage partners"]
    assert everything_before.differences(wanted, counted) == []
    assert everything_before.differences(figures_before, found) != []

    assert deleted.restore(connection, [getattr(rows, kind)], NOW) == len(gone)
    tables_restored = everything_before.tables(connection)
    assert everything_before.differences(tables_before, tables_restored) == []
    figures_restored = everything_before.main_figures(connection)
    assert everything_before.differences(figures_before, figures_restored) == []


def test_everything_deleted_and_restored_gives_every_figure_back(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: with all kinds together, in every currency and period."""
    connection, rows = home
    tables_before = everything_before.tables(connection)
    figures_before = everything_before.figures(connection)
    gone = deleted.delete(connection, [getattr(rows, kind) for kind in KINDS], NOW)
    assert not set(gone) & set(shown_ids(connection))
    deleted.restore(connection, gone, NOW)
    after = everything_before.tables(connection)
    assert everything_before.differences(tables_before, after) == []
    figures_after = everything_before.figures(connection)
    assert everything_before.differences(figures_before, figures_after) == []


def test_the_figures_change_by_exactly_what_the_window_said(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: in cents by month."""
    connection, rows = home
    before = spent_by_month(connection)

    def change(row: int) -> dict[str, int]:
        """Delete a row, compare the months, and restore it."""
        deleted.delete(connection, [row], NOW)
        after = spent_by_month(connection)
        deleted.restore(connection, [row], NOW)
        months = set(before) | set(after)
        moved = {month: after.get(month, 0) - before.get(month, 0) for month in months}
        return {month: cents for month, cents in moved.items() if cents}

    assert change(rows.plain) == {"2026-03": -8420}
    # The purchase counted 100.00 less its refund of 40.00, all in March.
    assert change(rows.purchase)["2026-03"] == -6000
    assert change(rows.refund) == {"2026-03": 4000}
    assert change(rows.sent) == {}
    assert change(rows.invested) == {}


def test_who_paid_no_longer_counts_a_deleted_transfer(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: for the sender and for the receiver."""
    connection, rows = home

    def moved() -> list[tuple[int, int]]:
        frame = queries.get_person_totals(connection, SPENDING)
        return list(zip(frame["sent_cents"], frame["received_cents"], strict=True))

    assert (30000, 0) in moved() and (0, 30000) in moved()
    deleted.delete(connection, [rows.received], NOW)
    assert set(moved()) == {(0, 0)}


def test_nothing_is_deleted_when_one_row_cannot_be(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: a second window that comes too late."""
    connection, rows = home
    with pytest.raises(deleted.DeleteError, match="no longer exists"):
        deleted.delete(connection, [rows.plain, 999], NOW)
    assert rows.plain in shown_ids(connection)

    deleted.delete(connection, [rows.plain], NOW)
    before = everything_before.tables(connection)
    with pytest.raises(deleted.DeleteError, match="already deleted"):
        deleted.delete(connection, [rows.decorated, rows.plain], NOW)
    assert everything_before.tables(connection) == before


def test_an_error_in_the_middle_deletes_nothing(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: when the database stops after the first mark."""
    connection, rows = home
    connection.execute(
        "CREATE TRIGGER stop_here BEFORE INSERT ON deleted_transactions"
        f" WHEN NEW.transaction_id = {rows.received:d}"
        " BEGIN SELECT RAISE(ABORT, 'stopped'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="stopped"):
        deleted.delete(connection, [rows.sent], NOW)
    assert connection.execute("SELECT * FROM deleted_transactions").fetchall() == []


def test_a_row_left_out_as_a_possible_duplicate_cannot_be_deleted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: it is in no list; the other row of the pair can be deleted."""
    kept, hidden = insert_cross_source_pair(
        connection, account_id, -500, "2026-03-01", "2026-03-02"
    )
    with db.write_transaction(connection):
        duplicates.insert_marks(connection, [(hidden, kept)], "now")
    with pytest.raises(deleted.DeleteError, match="possible duplicate"):
        deleted.delete(connection, [hidden], NOW)
    deleted.delete(connection, [kept], NOW)
    # The hidden one stays hidden: the purchase was deleted, not only this row.
    assert shown_ids(connection) == []


# --- Restoring --------------------------------------------------------------------


@pytest.mark.parametrize("half", ["sent", "received"])
def test_both_halves_come_back_as_a_pair(
    home: tuple[sqlite3.Connection, Household], half: str
) -> None:
    """Check: whichever half Restore is pressed on, or both at once."""
    connection, rows = home
    pairs = queries.read_confirmed_pairs(connection)
    gone = deleted.delete(connection, [rows.sent], NOW)
    assert len(queries.read_confirmed_pairs(connection)) == len(pairs) - 1
    assert deleted.restore(connection, [getattr(rows, half)], NOW) == 2
    assert queries.read_confirmed_pairs(connection) == pairs
    deleted.delete(connection, [rows.sent], NOW)
    assert deleted.restore(connection, gone, NOW) == 2


def test_restoring_twice_is_refused(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: all or none, when another window was quicker."""
    connection, rows = home
    deleted.delete(connection, [rows.plain, rows.ticket], NOW)
    deleted.restore(connection, [rows.plain], NOW)
    with pytest.raises(deleted.DeleteError, match="not deleted any more"):
        deleted.restore(connection, [rows.ticket, rows.plain], NOW)
    assert rows.ticket not in shown_ids(connection)


def test_changes_made_on_purpose_meanwhile_stay(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: a renamed category, a deleted item and a removed link."""
    connection, rows = home
    link_id = connection.execute(
        "SELECT refund_link_id FROM refund_links WHERE purchase_transaction_id = ?",
        (rows.purchase,),
    ).fetchone()[0]
    deleted.delete(
        connection, [rows.decorated, rows.item_cost, rows.purchase, rows.receipt], NOW
    )

    category_changes.rename_category(connection, "gifts", "presents")
    category_changes.rename_category(connection, "household", "home")
    items.delete_item(connection, rows.item)
    flights.delete_flight(connection, rows.flight)
    refund_links.unlink(connection, link_id)
    deleted.restore(
        connection, [rows.decorated, rows.item_cost, rows.purchase, rows.receipt], NOW
    )

    shown = {
        (row["transaction_id"], row["piece_number"]): row
        for row in connection.execute("SELECT * FROM v_effective_transactions")
    }
    assert shown[rows.decorated, None]["category"] == "presents"
    assert shown[rows.receipt, 1]["category"] == "home"
    assert shown[rows.receipt, 1]["item_id"] is None
    assert shown[rows.receipt, 2]["flight_id"] is None
    assert shown[rows.item_cost, None]["item_id"] is None
    assert shown[rows.purchase, None]["refund_count"] == 0
    assert shown[rows.receipt, 3]["refund_count"] == 1


def test_a_category_that_only_a_deleted_row_uses_cannot_be_deleted(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: it counts no row, but Restore must find it again."""
    connection, rows = home

    def rows_using() -> int:
        frame = categories.list_categories(connection).set_index("name")
        return int(frame.loc["gifts", "rows_using"])

    assert rows_using() == 1
    deleted.delete(connection, [rows.decorated], NOW)
    assert rows_using() == 0
    with pytest.raises(categories.CategoryError, match="1 row choice"):
        categories.delete_category(connection, "gifts")


# --- Refused while deleted --------------------------------------------------------


def _link_of(connection: sqlite3.Connection, refund: int) -> int:
    """Helper: the number of a refund's link."""
    return connection.execute(
        "SELECT refund_link_id FROM refund_links WHERE refund_transaction_id = ?",
        (refund,),
    ).fetchone()[0]


Change = Callable[[sqlite3.Connection, Household], object]
CHANGES: dict[str, Change] = {
    "category": lambda c, r: records.save_correction(
        c, r.plain, None, "category", "misc"
    ),
    "note": lambda c, r: records.save_correction(c, r.plain, None, "notes", "x"),
    "override": lambda c, r: records.set_override(c, r.plain, category="misc"),
    "no override": lambda c, r: records.remove_override(c, r.decorated),
    "money in": lambda c, r: records.set_money_in_kind(c, r.refund, "income"),
    "several categories": lambda c, r: extra_categories.save_categories(
        c, r.plain, None, "misc", ["dining"], False
    ),
    "the rule's extras": lambda c, r: extra_categories.use_rule_extras(
        c, r.decorated, None
    ),
    "break up": lambda c, r: splits.split_transaction(
        c, r.plain, [splits.SplitPiece(-420), splits.SplitPiece(-8000)]
    ),
    "undo break up": lambda c, r: splits.undo_split(c, r.receipt),
    "break-up window": lambda c, r: break_up.open_break_up(c, r.plain),
    "receipt amount": lambda c, r: break_up.receipt_amount(c, r.plain),
    "item": lambda c, r: items.link_transaction(c, r.plain, r.item, "cost"),
    "no item": lambda c, r: items.unlink_transaction(c, r.item_cost),
    "item role": lambda c, r: items.set_link_role(c, r.item_cost, None, "cost"),
    "flight": lambda c, r: flights.link_ticket(c, r.flight, r.plain),
    "no flight": lambda c, r: flights.unlink_ticket(c, r.ticket),
    "place": lambda c, r: map_corrections.set_place(c, r.plain, None, r.place),
    "no location": lambda c, r: map_corrections.set_no_location(c, r.plain, None),
    "link window": lambda c, r: linking.plan_link(
        c,
        linking.source_target(r.plain, None),
        linking.LinkTarget("item", item_id=r.item),
    ),
    "link search": lambda c, r: search.search_link_candidates(
        c, linking.source_target(r.plain, None), ""
    ),
    "typed row": lambda c, r: manual_entries.edit_manual_row(
        c, r.typed, "description", "OTHER"
    ),
    "refund link": lambda c, r: refund_links.link_purchase(
        c, (r.refund, None), (r.plain, None)
    ),
    "no purchase": lambda c, r: refund_links.mark_no_purchase(c, (r.refund, None)),
    "purchase after all": lambda c, r: refund_links.clear_no_purchase(
        c, (r.refund, None)
    ),
    "unlink a refund": lambda c, r: refund_links.unlink(c, _link_of(c, r.refund)),
    "undo a transfer": lambda c, r: transfers.reject_pair(c, 1),
}


@pytest.mark.parametrize("what", CHANGES)
def test_an_open_window_cannot_change_a_deleted_row(
    home: tuple[sqlite3.Connection, Household], what: str
) -> None:
    """Check: it says to restore first, and no table changes."""
    connection, rows = home
    for kind in KINDS:
        mark(connection, getattr(rows, kind)) if kind != "purchase" else None
    before = everything_before.tables(connection)
    with pytest.raises(ValueError, match="deleted.*Restore"):
        CHANGES[what](connection, rows)
    assert everything_before.tables(connection) == before


def test_saving_a_break_up_from_an_old_window_says_so(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: this window shows a list of problems instead of raising."""
    connection, rows = home
    window = break_up.open_break_up(connection, rows.receipt)
    deleted.delete(connection, [rows.receipt], NOW)
    problems = break_up.save_break_up(
        connection, rows.receipt, list(window.lines), window.opened_version, NOW
    )
    assert problems == [deleted_guards.DELETED_MESSAGE]


def test_a_change_of_several_rows_leaves_the_deleted_one_alone(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: Undo of an earlier change of category skips a row deleted since."""
    connection, rows = home
    chosen = [(rows.plain, None), (rows.ticket, None)]
    note = bulk_categories.change_category(connection, chosen, "misc")
    deleted.delete(connection, [rows.plain], NOW)
    undone = bulk_categories.undo_change(connection, note)
    assert undone.kept
    deleted.restore(connection, [rows.plain], NOW)
    kept = connection.execute(
        "SELECT category FROM v_effective_transactions WHERE transaction_id = ?",
        (rows.plain,),
    ).fetchone()
    assert kept[0] == "misc"


# --- The jobs and the report ------------------------------------------------------


def test_monthly_charges_and_shop_memory_follow(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: a charge seen too rarely and a shop known from one row only."""
    connection, rows = home

    def answers() -> tuple[int, int]:
        monthly = connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()
        known = connection.execute(
            "SELECT COUNT(*) FROM category_suggestions WHERE source = 'memory'"
        ).fetchone()
        return monthly[0], known[0]

    before = answers()
    assert before == (6, 1)
    charges = connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = 'STREAM BOX'"
    ).fetchall()
    some = [row[0] for row in charges[1:]]
    gone = deleted.delete(connection, [*some, rows.known_shop], NOW)
    assert answers() == (0, 0)
    deleted.restore(connection, gone, NOW)
    assert answers() == before
    due = connection.execute("SELECT * FROM category_jobs_due").fetchall()
    assert due == []


def test_deleting_and_restoring_pair_nothing_new(
    connection: sqlite3.Connection,
) -> None:
    """Check: with one of two possible halves gone, no transfer is guessed."""
    accounts = [
        records.add_account(connection, name, "Test Bank", "p1", "USD")
        for name in ("One", "Two", "Three")
    ]
    amounts = (-500, 500, 500)
    rows = [
        records.add_transaction(connection, account, TEST_DATE, cents, "USD", "MOVE")
        for account, cents in zip(accounts, amounts, strict=True)
    ]
    assert transfers.detect_transfers(connection, NOW).pairs_added == 0
    deleted.delete(connection, [rows[2]], NOW)
    deleted.restore(connection, [rows[2]], NOW)
    assert connection.execute("SELECT * FROM transfer_pairs").fetchall() == []


# --- The list ---------------------------------------------------------------------


def at(day: str) -> datetime.datetime:
    """Helper: noon of a day."""
    return datetime.datetime.fromisoformat(f"{day}T12:00:00")


def test_an_untouched_household_has_an_empty_list(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: so the link stays away."""
    connection, _ = home
    assert deleted_list.list_deleted(connection) == []
    assert deleted_list.count_for_link(connection, NOW.date()) == (0, 0)


def test_the_newest_deletion_stands_first_and_transfers_stand_together(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: one group per Restore."""
    connection, rows = home
    deleted.delete(connection, [rows.typed], at("2026-12-01"))
    deleted.delete(connection, [rows.received], at("2026-12-03"))
    deleted.delete(connection, [rows.plain], at("2026-12-02"))
    groups = deleted_list.list_deleted(connection)
    ids = [{row.transaction_id for row in group.rows} for group in groups]
    assert ids == [{rows.sent, rows.received}, {rows.plain}, {rows.typed}]
    # The half where the money went out stands first, whichever was asked for.
    assert groups[0].rows[0].transaction_id == rows.sent
    assert all(group.copies == () and not group.counts_again for group in groups)
    plain, typed = groups[1].rows[0], groups[2].rows[0]
    assert (plain.method_label, typed.method_label) == ("CSV", None)
    assert (plain.left_out_at, plain.account_name) == (
        "2026-12-02T12:00:00",
        "First Card",
    )
    # The link counts transactions, so a transfer counts twice.
    assert deleted_list.count_for_link(connection, NOW.date()) == (4, 0)


def test_copies_stand_under_their_row_and_alone_after_a_restore(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the 30 days."""
    account = make_account("capital_one_card")
    row, copy = insert_cross_source_pair(
        connection, account, -500, "2026-03-01", "2026-03-02"
    )
    deleted.delete(connection, [row], at("2026-12-01"))
    connection.execute(
        "INSERT INTO deleted_transactions VALUES (?, '2026-12-05T08:00:00', ?)",
        (copy, row),
    )

    (group,) = deleted_list.list_deleted(connection)
    assert [one.transaction_id for one in group.rows] == [row]
    assert [one.transaction_id for one in group.copies] == [copy]
    assert group.copies[0].method_label == "SimpleFIN"
    assert not group.counts_again
    last_day = datetime.date(2027, 1, 4)
    assert deleted_list.count_for_link(connection, last_day) == (1, 1)
    day_after = last_day + datetime.timedelta(days=1)
    assert deleted_list.count_for_link(connection, day_after) == (1, 0)

    deleted.restore(connection, [row], NOW)
    assert shown_ids(connection) == [row]
    (alone,) = deleted_list.list_deleted(connection)
    assert (alone.rows, alone.counts_again) == ((), True)
    assert [one.transaction_id for one in alone.copies] == [copy]
    assert deleted_list.count_for_link(connection, day_after) == (1, 0)

    with pytest.raises(deleted.DeleteError, match="not deleted any more"):
        deleted.restore(connection, [copy], NOW)
    deleted.count_copy(connection, copy, NOW)
    assert shown_ids(connection) == [row, copy]
    assert deleted_list.list_deleted(connection) == []
    with pytest.raises(deleted.DeleteError, match="as a copy any more"):
        deleted.count_copy(connection, copy, NOW)


# --- Households of other sizes ----------------------------------------------------


@pytest.mark.parametrize("size", ["one", "three", "eight"])
def test_households_of_other_sizes_go_there_and_back(tmp_path: Path, size: str) -> None:
    """Check: with other people than the usual two, each row can go and come back.

    "Who paid" loses what the window says it loses, whoever the two people are.
    """
    path = tmp_path / "household.db"
    other_households.make(path, size)
    connection = db.connect(path)
    today = other_households.TODAY
    everything = queries.Filters(datetime.date(1990, 1, 1), today)

    def figures() -> tuple[int, str]:
        """What people sent each other in all, and every figure of every person."""
        frame = queries.get_person_totals(connection, everything)
        return int(frame["sent_cents"].sum()), frame.to_json()

    # Deleting runs these jobs. They have run before, as in the real app.
    category_jobs.run_jobs(connection, NOW)
    tables_before = everything_before.tables(connection)
    sent_before, figures_before = figures()
    transfers_seen = 0
    for row in dict.fromkeys(shown_ids(connection)):
        plan = deleted.what_goes_along(connection, [row])
        said = sum(one.amount_cents for one in plan.sent_between_people)
        transfers_seen += len(plan.other_halves)
        deleted.delete(connection, [row], NOW)
        assert sent_before - figures()[0] == said
        deleted.restore(connection, [row], NOW)
        assert figures()[1] == figures_before
    after = everything_before.tables(connection)
    connection.close()
    assert everything_before.differences(tables_before, after) == []
    # One person has nobody to send money to.
    assert (transfers_seen > 0) == (size != "one")
    assert (sent_before > 0) == (size != "one")


@pytest.mark.parametrize("column", ["paid_by", "funded_by"])
def test_a_person_named_on_a_deleted_row_cannot_be_removed(
    home: tuple[sqlite3.Connection, Household], column: str
) -> None:
    """Check: Restore would name somebody who is gone."""
    connection, rows = home
    color = people.free_color(people.read_household(connection))
    newcomer = people.add_person(connection, "Invented Third", color).person_id
    records.save_correction(connection, rows.plain, None, column, newcomer)
    deleted.delete(connection, [rows.plain], NOW)

    with pytest.raises(people.PeopleError):
        people.remove_person(connection, newcomer)
    deleted.restore(connection, [rows.plain], NOW)
    assert newcomer in people.read_household(connection).person_ids


def test_a_link_to_a_deleted_row_says_to_restore_it_first(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: "Unlink it" would lead nowhere, because no window shows that link."""
    connection, rows = home
    pieces = [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    with pytest.raises(splits.SplitError, match="Unlink it before"):
        splits.split_transaction(connection, rows.purchase, pieces)
    deleted.delete(connection, [rows.refund], NOW)
    with pytest.raises(splits.SplitError, match="Restore that one first"):
        splits.split_transaction(connection, rows.purchase, pieces)
    window = break_up.open_break_up(connection, rows.purchase)
    assert window.refusal == refund_guards.DELETED_LINK_MESSAGE


def test_nothing_is_deleted_when_the_plan_changed(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the same rows would go, but a refund was unlinked since."""
    connection, rows = home
    shown = deleted.what_goes_along(connection, [rows.purchase]).fingerprint
    assert deleted.what_goes_along(connection, [rows.purchase]).fingerprint == shown
    connection.execute(
        "DELETE FROM refund_links WHERE refund_transaction_id = ?", (rows.refund,)
    )
    with pytest.raises(deleted.PlanChangedError):
        deleted.delete(connection, [rows.purchase], NOW, shown)
    assert rows.purchase in shown_ids(connection)


def _stored_marks_and_links(connection: sqlite3.Connection) -> tuple[list, list]:
    """Helper: every mark, and which rows each refund link joins."""
    marks = connection.execute("SELECT * FROM deleted_transactions").fetchall()
    links = connection.execute(
        "SELECT refund_link_id, refund_transaction_id, purchase_transaction_id,"
        " made_by_sharing, created_at FROM refund_links ORDER BY 1"
    ).fetchall()
    return [tuple(one) for one in marks], [tuple(one) for one in links]


def _same_pieces(connection: sqlite3.Connection, row: int) -> list[splits.SplitPiece]:
    """Helper: a receipt's pieces as its window sends them, unchanged."""
    return [
        splits.SplitPiece(
            one["amount_cents"],
            one["category"],
            one["notes"],
            one["for_whom"],
            replaces_split_id=one["split_id"],
        )
        for one in connection.execute(
            "SELECT * FROM transaction_splits WHERE parent_transaction_id = ?"
            " ORDER BY split_id",
            (row,),
        )
    ]


def test_a_receipt_can_be_edited_while_the_refund_of_a_piece_is_deleted(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the save works, and mark and link are the same after it."""
    connection, rows = home
    deleted.delete(connection, [rows.piece_refund], NOW)
    before = _stored_marks_and_links(connection)
    pieces = _same_pieces(connection, rows.receipt)
    pieces[0] = dataclasses.replace(pieces[0], notes="edited")
    splits.split_transaction(connection, rows.receipt, pieces, NOW)
    assert _stored_marks_and_links(connection) == before
    # The refund can come back, and its link works again.
    deleted.restore(connection, [rows.piece_refund], NOW)
    (on_hold,) = connection.execute(
        "SELECT refund_link_on_hold FROM v_effective_transactions"
        " WHERE transaction_id = ?",
        (rows.piece_refund,),
    ).fetchone()
    assert on_hold == 0


def test_a_broken_up_refund_can_be_edited_while_its_purchase_is_deleted(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: the same from the other side of the link."""
    connection, rows = home
    connection.execute(
        "DELETE FROM refund_links WHERE refund_transaction_id = ?", (rows.refund,)
    )
    halves = [splits.SplitPiece(2500), splits.SplitPiece(1500)]
    first, _ = splits.split_transaction(connection, rows.refund, halves, NOW)
    refund_links.link(connection, (rows.refund, first), (rows.purchase, None), NOW)
    deleted.delete(connection, [rows.purchase], NOW)
    before = _stored_marks_and_links(connection)
    pieces = _same_pieces(connection, rows.refund)
    pieces[1] = dataclasses.replace(pieces[1], notes="edited")
    splits.split_transaction(connection, rows.refund, pieces, NOW)
    assert _stored_marks_and_links(connection) == before


def test_the_advice_is_about_the_piece_in_the_way(
    home: tuple[sqlite3.Connection, Household],
) -> None:
    """Check: another piece's deleted refund does not change what to do for this one."""
    connection, rows = home
    pieces = _same_pieces(connection, rows.receipt)
    first = pieces[0].replaces_split_id
    second = records.add_transaction(
        connection, rows.card, datetime.date(2026, 5, 25), 100, "USD", "FIRST BACK"
    )
    refund_links.link(connection, (second, None), (rows.receipt, first), NOW)
    deleted.delete(connection, [rows.piece_refund], NOW)
    anew = dataclasses.replace(pieces[0], replaces_split_id=None)
    with pytest.raises(splits.SplitError) as refusal:
        splits.split_transaction(connection, rows.receipt, [anew, *pieces[1:]])
    assert str(refusal.value) == refund_guards.REMOVE_PIECE_MESSAGE
    anew = dataclasses.replace(pieces[2], replaces_split_id=None)
    with pytest.raises(splits.SplitError) as refusal:
        splits.split_transaction(connection, rows.receipt, [*pieces[:2], anew])
    assert str(refusal.value) == refund_guards.DELETED_LINK_MESSAGE


def test_undoing_a_kept_pair_says_to_restore_the_deleted_refund(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: the row that was kept is linked to a refund that is deleted since."""
    card = make_account("capital_one_card")
    older, newer = insert_cross_source_pair(
        connection, card, -5000, "2026-03-01", "2026-03-02"
    )
    mark_id = connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " status, found_at, status_changed_at)"
        " VALUES (?, ?, 'waiting', 'now', 'now')",
        (newer, older),
    ).lastrowid
    duplicates.keep_both(connection, mark_id, NOW)
    refund = records.add_transaction(
        connection, card, datetime.date(2026, 3, 9), 5000, "USD", "BACK"
    )
    refund_links.link(connection, (refund, None), (newer, None), NOW)
    with pytest.raises(ValueError, match="Unlink it on the Transactions page"):
        duplicates.undo_choice(connection, mark_id, NOW)
    deleted.delete(connection, [refund], NOW)
    with pytest.raises(ValueError, match="Restore that one first"):
        duplicates.undo_choice(connection, mark_id, NOW)
