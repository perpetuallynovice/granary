"""Tests for gifts: of a bank account and of a brokerage account.

A gift is income, but it is shown apart from what somebody earned, and it belongs to the
people it is for. All data is invented.
"""

import dataclasses
import sqlite3
import sys

import compared_households
import dash
import household
import outside_money_household as outside
import pytest
from conftest import effective_row

from app.components import people_view, transactions_grid
from app.database import open_connection
from finance import (
    brokerage_marks,
    categories,
    category_changes,
    db,
    deleted,
    gift_for,
    people,
    queries,
    records,
    splits,
    transfers,
)
from finance.brokerage_marks import Choice
from finance.queries import ChartTarget, Filters

YEAR = Filters.for_year(2026)


@pytest.fixture
def home(connection: sqlite3.Connection) -> tuple[sqlite3.Connection, outside.Rows]:
    """The household with money outside the bank accounts, nothing marked."""
    return connection, outside.build(connection)


def by_person(connection: sqlite3.Connection, column: str) -> dict[str, int]:
    """Helper: one column of the People page."""
    totals = queries.get_person_totals(connection, YEAR).set_index("person")
    return {person: int(totals.loc[person, column]) for person in ("p1", "p2")}


def by_source(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: income by where it came from."""
    frame = queries.get_income_by_source(connection, YEAR)
    return dict(zip(frame["source"], frame["earned_cents"], strict=True))


def test_a_bank_gift_moves_from_earned_to_gifts(home) -> None:
    """Check: the income as a whole stays the same."""
    connection, rows = home
    before = queries.get_money_summary(connection, YEAR)
    assert by_person(connection, "earned_cents") == {"p1": 100_000, "p2": 200_000}
    gift_for.set_gift(connection, rows.aunt, ["p2", "p1"])

    assert by_person(connection, "earned_cents") == {"p1": 0, "p2": 200_000}
    assert by_person(connection, "gift_cents") == {"p1": 50_000, "p2": 50_000}
    assert queries.get_money_summary(connection, YEAR) == before
    assert by_source(connection) == {"salary": 200_000, "Gift": 100_000}

    part = ChartTarget(queries.TARGET_INCOME, source="Gift")
    behind = dataclasses.replace(YEAR, show=queries.SHOW_MONEY_IN, target=part)
    listed = queries.get_transactions(connection, behind)
    assert listed["transaction_id"].tolist() == [rows.aunt]
    assert queries.get_money_in_summary(connection, behind).income_cents == 100_000

    gift_for.set_gift(connection, rows.aunt, [])
    assert by_person(connection, "gift_cents") == {"p1": 0, "p2": 0}
    assert by_person(connection, "earned_cents") == {"p1": 100_000, "p2": 200_000}


def test_a_brokerage_gift_counts_for_whom_it_is_for(home) -> None:
    """Check: p2's account got it, for p1; odd cents stay whole."""
    connection, rows = home
    brokerage_marks.mark(
        connection, rows.gift, Choice(brokerage_marks.GIFT, gift_for=["p1"])
    )
    assert by_person(connection, "gift_cents") == {"p1": 500_001, "p2": 0}
    brokerage_marks.mark(
        connection, rows.gift, Choice(brokerage_marks.GIFT, gift_for=["p1", "p2"])
    )
    gifts = by_person(connection, "gift_cents")
    assert sorted(gifts.values()) == [250_000, 250_001]
    assert by_source(connection)["Gift"] == 500_001
    # A chart by the owner of the account still says whose account it reached.
    month = queries.get_income_by_month(connection, YEAR).pieces
    gift = month[month["source"] == "Gift"]
    assert gift["person"].tolist() == ["p2"]


def test_somebody_who_joins_later_got_no_old_gift(home) -> None:
    """Check: the people are stored as chosen, never as "everybody"."""
    connection, rows = home
    gift_for.set_gift(connection, rows.aunt, ["p1", "p2"])
    before = by_person(connection, "gift_cents")
    connection.execute(
        "INSERT INTO people (person_id, name, color_family, position)"
        " VALUES ('p3', 'Tarek', 'indigo', 3)"
    )
    household.add_set(connection, "p1", "p2", "p3")
    totals = queries.get_person_totals(connection, YEAR).set_index("person")
    assert by_person(connection, "gift_cents") == before
    assert totals.loc["p3", "gift_cents"] == 0


def test_only_income_can_be_a_gift(home) -> None:
    """Check: a cost, a transfer, a refund and a deleted row are refused."""
    connection, rows = home
    cost = outside.bank_row(connection, rows.accounts["K Card"], "2026-06-06", -5)
    refund = outside.bank_row(connection, rows.accounts["K Card"], "2026-06-06", 5)
    own = outside.bank_row(
        connection, rows.accounts["K Checking"], "2026-06-06", 6, "transfer"
    )
    for row in (cost, refund, own, 9_999):
        with pytest.raises(gift_for.GiftError, match="Only income"):
            gift_for.set_gift(connection, row, ["p1"])
    with pytest.raises(ValueError):
        gift_for.set_gift(connection, rows.aunt, ["nobody"])
    deleted.delete(connection, [rows.aunt], outside.NOW)
    with pytest.raises(gift_for.GiftError):
        gift_for.set_gift(connection, rows.aunt, ["p1"])


def test_a_gift_that_is_deleted_or_a_transfer_counts_nowhere(home) -> None:
    """Check: the choice stays stored, and works again when the row is income again."""
    connection, rows = home
    categories.add_category(connection, "salary", "Money")
    gift_for.set_gift(connection, rows.aunt, ["p1"])
    deleted.delete(connection, [rows.aunt], outside.NOW)
    assert by_person(connection, "gift_cents")["p1"] == 0
    deleted.restore(connection, [rows.aunt])
    assert by_person(connection, "gift_cents")["p1"] == 100_000
    records.save_correction(connection, rows.aunt, None, "category", "transfer")
    assert by_person(connection, "gift_cents")["p1"] == 0
    assert by_person(connection, "earned_cents")["p1"] == 0
    records.save_correction(connection, rows.aunt, None, "category", "salary")
    assert by_person(connection, "gift_cents")["p1"] == 100_000


def test_a_bank_gift_is_never_paired_by_itself(home) -> None:
    """Check: like a marked deposit, it waits for a decision."""
    connection, rows = home
    row = outside.bank_row(connection, rows.accounts["K Checking"], "2026-09-01", 4_000)
    gift_for.set_gift(connection, row, ["p1"])
    outside.bank_row(connection, rows.accounts["L Checking"], "2026-09-01", -4_000)
    result = transfers.detect_transfers(connection, outside.NOW)
    assert (result.pairs_added, result.choices_waiting) == (0, 1)
    gift_for.set_gift(connection, row, [])
    assert transfers.detect_transfers(connection, outside.NOW).pairs_added == 1


def test_the_pieces_of_a_broken_up_gift_follow_it(home) -> None:
    """Check: the whole amount stays one gift."""
    connection, rows = home
    gift_for.set_gift(connection, rows.aunt, ["p1", "p2"])
    pieces = [splits.SplitPiece(33_333, "salary"), splits.SplitPiece(66_667, "gifts")]
    splits.split_transaction(connection, rows.aunt, pieces)
    assert by_person(connection, "gift_cents") == {"p1": 50_000, "p2": 50_000}
    assert by_source(connection)["Gift"] == 100_000


def test_other_corrections_and_a_gift_do_not_erase_each_other(home) -> None:
    """Check: they share a row of `overrides`, which goes when nothing is left."""
    connection, rows = home
    row = outside.bank_row(connection, rows.accounts["K Checking"], "2026-09-02", 700)
    gift_for.set_gift(connection, row, ["p2"])
    records.save_correction(connection, row, None, "notes", "from an aunt")
    records.save_correction(connection, row, None, "notes", "")
    assert by_person(connection, "gift_cents")["p2"] == 700
    gift_for.set_gift(connection, row, [])
    assert not records.has_override(connection, row)
    assert effective_row(connection, row)["amount_cents"] == 700


def test_a_gift_without_a_category_needs_none(home) -> None:
    """Check: People does not ask to sort money that is known to be a gift."""
    connection, rows = home
    row = outside.bank_row(connection, rows.accounts["K Checking"], "2026-09-03", 900)
    assert not queries.get_uncategorized_income(connection, YEAR).empty
    gift_for.set_gift(connection, row, ["p1"])
    assert queries.get_uncategorized_income(connection, YEAR).empty


def test_an_own_category_called_gift_is_joined_with_it(home) -> None:
    """Check: one bar, not two with the same name."""
    connection, rows = home
    categories.add_category(connection, "salary", "Money")
    category_changes.rename_category(connection, "salary", "Gift")
    gift_for.set_gift(connection, rows.aunt, ["p1"])
    assert by_source(connection) == {"Gift": 300_000}


def test_whoever_has_a_gift_cannot_be_removed(home) -> None:
    """Check: the People card counts gifts and marks."""
    connection, rows = home
    before = people.read_belongings(connection, "p2")
    gift_for.set_gift(connection, rows.aunt, ["p2"])
    choice = Choice(brokerage_marks.SENT, sent_to="p2")
    brokerage_marks.mark(connection, rows.wire, choice)
    found = people.read_belongings(connection, "p2")
    assert found.corrections == before.corrections + 1
    assert (before.marks, found.marks) == (0, 1)


# --- On the screen -----------------------------------------------------------------


def test_the_opened_row_of_an_income_has_the_line(data_page: object) -> None:
    """Check: "Gift for" is saved from the list, and only income has it."""
    with open_connection() as connection:
        rows = outside.build(connection)
    page = sys.modules[dash.page_registry["pages.transactions"]["module"]]

    def line_of(row: int) -> dict:
        """Read one row of the list as it is now."""
        with open_connection() as connection:
            frame = queries.get_transactions(connection, YEAR)
            shown = frame.to_dict("records")
            gifts = gift_for.read_states(connection, shown)
            found = transactions_grid.transaction_rows(
                frame, people.read_household(connection), gifts=gifts
            )
        return next(one for one in found if one["transaction_id"] == row)

    aunt = line_of(rows.aunt)
    assert "gift" in aunt["opened_lines"].split(",")
    assert aunt["gift_people"] == ""
    cost = line_of(1)
    assert "gift" not in cost["opened_lines"].split(",")

    change = {"colId": "gift_people", "oldValue": "", "value": "p1,p2", "data": aunt}
    saved, problem = page._save_one_change(change, "USD", "all", "with_purchase")
    assert problem is None
    assert saved["gift_people"] == "p1,p2"
    change = {"colId": "gift_people", "oldValue": "", "value": "p1", "data": cost}
    kept, problem = page._save_one_change(change, "USD", "all", "with_purchase")
    assert kept["gift_people"] == ""
    assert problem.children == gift_for.NOT_INCOME_MESSAGE


def test_the_people_page_has_gifts_only_when_there_are_any(home) -> None:
    """Check: the column after Income."""
    connection, rows = home
    people_now = people.read_household(connection)

    def table() -> str:
        """Draw the table as text."""
        totals = queries.get_person_totals(connection, YEAR)
        return str(people_view.totals_table(totals, people_now))

    assert "Th('Gifts')" not in table()
    gift_for.set_gift(connection, rows.aunt, ["p1"])
    drawn = table()
    assert drawn.index("Income") < drawn.index("Th('Gifts')") < drawn.index("Spent")
    assert "1,000.00 USD" in drawn


def test_a_gift_of_one_person_names_nobody() -> None:
    """Check: "Yes" is enough for one person, and refused with two."""
    connection = db.connect(":memory:")
    db.create_schema(connection)
    compared_households.one_with_everything(connection)
    [row] = connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = 'WHO KNOWS'"
    ).fetchone()
    records.set_override(connection, row, category="income")
    gift_for.set_own_gift(connection, row)
    [stored] = connection.execute(
        "SELECT gift_for FROM overrides WHERE transaction_id = ?", (row,)
    ).fetchone()
    assert stored == compared_households.ONLY_ID
    people.add_person(connection, "Newcomer", "pink")
    with pytest.raises(gift_for.GiftError):
        gift_for.set_own_gift(connection, row)
