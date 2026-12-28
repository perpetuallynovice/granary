"""Tests for marks on brokerage money.

The first part is about storage: what the database itself refuses. The second is about
marking on the page "Brokerage money". What marks do to figures is in
`test_marked_income.py`. All data is invented.
"""

import sqlite3

import compared_households
import household
import outside_money_household as outside
import pytest
from conftest import add_brokerage_row

from finance import brokerage_marks as marks
from finance import (
    brokerage_moves,
    categories,
    category_changes,
    db,
    people,
)
from finance.brokerage_marks import Choice

MOMENT = "2026-12-26T12:00:00"


@pytest.fixture
def home(connection: sqlite3.Connection) -> tuple[sqlite3.Connection, outside.Rows]:
    """The household with money outside the bank accounts, nothing marked."""
    return connection, outside.build(connection)


def store_mark(
    connection: sqlite3.Connection, activity_id: int, kind: str, **detail: str
) -> None:
    """Helper: write a mark past `finance/brokerage_marks.py`, by raw SQL."""
    connection.execute(
        "INSERT INTO brokerage_marks VALUES (?, ?, ?, ?, ?, ?)",
        (
            activity_id,
            kind,
            detail.get("category"),
            detail.get("gift_for"),
            detail.get("sent_to"),
            MOMENT,
        ),
    )


# --- What the database refuses -----------------------------------------------------


def test_nothing_is_different_while_nothing_is_marked(home) -> None:
    """Check: every figure is what the code answered before marks existed."""
    connection, _rows = home
    found = outside.as_before(outside.collect(connection))
    golden = outside.read_golden()
    assert [name for name in golden if found.get(name) != golden[name]] == []
    assert found.keys() == golden.keys()


@pytest.mark.parametrize(
    "kind, detail",
    [
        ("income", {}),
        ("income", {"category": "salary", "gift_for": "p1"}),
        ("income", {"category": "salary", "sent_to": "p2"}),
        ("gift", {}),
        ("gift", {"gift_for": "p1", "category": "salary"}),
        ("sent", {}),
        ("sent", {"sent_to": "p2", "gift_for": "p2"}),
        ("sent", {"sent_to": "p1+p2"}),
        ("gift", {"gift_for": "nobody"}),
        ("loan", {"category": "salary"}),
    ],
)
def test_a_detail_that_does_not_fit_is_refused(home, kind: str, detail: dict) -> None:
    """Check: each kind has its own detail, and only that one."""
    connection, rows = home
    connection.execute(
        "INSERT INTO categories (name, group_name) VALUES ('salary', 'Income')"
    )
    row = rows.wire if kind == "sent" else rows.wages
    with pytest.raises(sqlite3.IntegrityError):
        store_mark(connection, row, kind, **detail)


def test_an_unknown_category_is_refused(home) -> None:
    """Check: a mark names a category of the list."""
    connection, rows = home
    with pytest.raises(sqlite3.IntegrityError):
        store_mark(connection, rows.wages, "income", category="no such category")


def test_the_direction_must_fit(home) -> None:
    """Check: income and gifts are money in, sent money is money out."""
    connection, rows = home
    with pytest.raises(sqlite3.IntegrityError, match="money in"):
        store_mark(connection, rows.wire, "gift", gift_for="p1")
    with pytest.raises(sqlite3.IntegrityError, match="money in"):
        store_mark(connection, rows.wages, "sent", sent_to="p2")
    store_mark(connection, rows.wages, "gift", gift_for="p1")
    store_mark(connection, rows.wire, "sent", sent_to="p2")


def test_half_of_a_transfer_cannot_be_marked(home) -> None:
    """Check: also when its bank half is deleted, because Restore needs the pair."""
    connection, rows = home
    for row in (rows.paired_deposit, rows.deleted_deposit):
        with pytest.raises(sqlite3.IntegrityError, match="Half of a confirmed"):
            store_mark(connection, row, "gift", gift_for="p1")


def test_a_marked_row_cannot_become_half_of_a_transfer(home) -> None:
    """Check: confirmed is refused, rejected is not."""
    connection, rows = home
    bank = outside.bank_row(
        connection, rows.accounts["K Checking"], "2026-02-01", -200_000
    )
    store_mark(connection, rows.wages, "gift", gift_for="p1")
    pair = (
        "INSERT INTO transfer_pairs (out_transaction_id, in_activity_id, status,"
        " made_by, created_at) VALUES (?, ?, ?, 'user', ?)"
    )
    with pytest.raises(sqlite3.IntegrityError, match="marked brokerage row"):
        connection.execute(pair, (bank, rows.wages, "confirmed", MOMENT))
    connection.execute(pair, (bank, rows.wages, "rejected", MOMENT))


def test_only_the_category_of_a_mark_can_change(home) -> None:
    """Check: every other change is a new mark, which passes all checks again."""
    connection, rows = home
    connection.execute(
        "INSERT INTO categories (name, group_name) VALUES ('Pay', 'Income')"
    )
    store_mark(connection, rows.wages, "income", category="Pay")
    connection.execute("UPDATE categories SET name = 'Wages' WHERE name = 'Pay'")
    kept = connection.execute("SELECT category FROM brokerage_marks").fetchone()
    assert kept["category"] == "Wages"
    for change in (
        "kind = 'gift', category = NULL, gift_for = 'p1'",
        "marked_at = 'later'",
        f"activity_id = {rows.gift}",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="Only the category"):
            connection.execute(f"UPDATE brokerage_marks SET {change}")


@pytest.mark.parametrize(
    "wrong",
    [
        {"account_name": " "},
        {"first_day": "2026-06-01"},
        {"last_day": "2026-02-30"},
        {"amount_cents": 0},
        {"currency": "usd"},
        {"for_people": "nobody"},
        {"person_id": "p1+p2"},
    ],
)
def test_a_wrong_estimate_is_refused(home, wrong: dict) -> None:
    """Check: the last line of defence behind `finance/outside_estimates.py`."""
    connection, _rows = home
    good = {
        "person_id": "p2",
        "account_name": "Old bank",
        "first_day": "2026-01-01",
        "last_day": "2026-05-31",
        "amount_cents": 280_000,
        "currency": "USD",
        "for_people": "p1+p2",
        "typed_at": MOMENT,
        "last_transaction_id": 3,
    }
    sql = (
        "INSERT INTO outside_estimates (person_id, account_name, first_day, last_day,"
        " amount_cents, currency, for_people, typed_at, last_transaction_id) VALUES"
        " (:person_id, :account_name, :first_day, :last_day, :amount_cents, :currency,"
        " :for_people, :typed_at, :last_transaction_id)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(sql, good | wrong)
    connection.execute(sql, good)


def test_a_set_that_a_gift_or_estimate_names_never_changes(home) -> None:
    """Check: `person_sets_in_use` knows the three new places."""
    connection, rows = home
    connection.execute(
        "INSERT INTO people (person_id, name, color_family, position)"
        " VALUES ('p3', 'Tarek', 'indigo', 3)"
    )
    for number, statement in enumerate(
        (
            "INSERT INTO overrides (transaction_id, gift_for)"
            f" VALUES ({rows.aunt + 100}, ?)",
            "INSERT INTO brokerage_marks (activity_id, kind, gift_for, marked_at)"
            f" VALUES ({rows.wages}, 'gift', ?, 'now')",
            "INSERT INTO outside_estimates (person_id, account_name, first_day,"
            " last_day, amount_cents, currency, for_people, typed_at,"
            " last_transaction_id) VALUES ('p1', 'Old', '2026-01-01', '2026-01-02',"
            " 5, 'USD', ?, 'now', 0)",
        )
    ):
        members = (("p1", "p3"), ("p2", "p3"), ("p1", "p2", "p3"))[number]
        set_id = household.add_set(connection, *members)
        if number == 0:
            extra = outside.bank_row(
                connection, rows.accounts["K Checking"], "2026-12-01", 5
            )
            statement = statement.replace(str(rows.aunt + 100), str(extra))
        connection.execute(statement, (set_id,))
        with pytest.raises(sqlite3.IntegrityError, match="set in use"):
            connection.execute(
                "DELETE FROM person_set_members WHERE set_id = ?", (set_id,)
            )


# --- Marking -------------------------------------------------------------------------


def state_of(connection: sqlite3.Connection, activity_id: int) -> marks.MoneyRow:
    """Helper: find one row in the list of the page."""
    found = {row.activity_id: row for row in marks.list_money_rows(connection)}
    return found[activity_id]


def pay(connection: sqlite3.Connection) -> None:
    """Helper: put a category for wages in the list."""
    categories.add_category(connection, "Pay", "Money")


def test_the_list_holds_only_money_from_and_to_the_outside(home) -> None:
    """Check: the states without any mark; a dividend is not among them."""
    connection, rows = home
    listed = marks.list_money_rows(connection)
    assert [row.day for row in listed] == sorted((r.day for r in listed), reverse=True)
    states = {row.activity_id: row.state for row in listed}
    assert states == {
        rows.wages: marks.UNEXPLAINED,
        rows.gift: marks.UNEXPLAINED,
        rows.joint_gift: marks.UNEXPLAINED,
        rows.wire: marks.UNEXPLAINED,
        rows.joint_wire: marks.UNEXPLAINED,
        rows.journal_in: marks.MOVED,
        rows.journal_out: marks.MOVED,
        rows.paired_deposit: marks.TRANSFER,
        rows.deleted_deposit: marks.TRANSFER,
    }
    assert state_of(connection, rows.paired_deposit).other_account == "K Checking"
    assert state_of(connection, rows.deleted_deposit).other_account is None
    assert marks.count_unexplained(connection) == (3, 2)


def test_a_mark_is_stored_changed_and_removed(home) -> None:
    """Check: each kind, and that the count of the unexplained follows."""
    connection, rows = home
    pay(connection)
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    marks.mark(connection, rows.joint_gift, Choice(marks.GIFT, gift_for=["p2", "p1"]))
    marks.mark(connection, rows.wire, Choice(marks.SENT, sent_to="p2"))
    assert state_of(connection, rows.wages).category == "Pay"
    assert state_of(connection, rows.joint_gift).gift_for == "p1+p2"
    assert state_of(connection, rows.wire).sent_to == "p2"
    assert marks.count_unexplained(connection) == (1, 1)

    marks.mark(connection, rows.wages, Choice(marks.GIFT, gift_for=["p1"]))
    changed = state_of(connection, rows.wages)
    assert (changed.kind, changed.category, changed.gift_for) == ("gift", None, "p1")
    marks.remove_mark(connection, rows.wages)
    assert state_of(connection, rows.wages).state == marks.UNEXPLAINED
    assert marks.count_unexplained(connection) == (2, 1)


def test_what_cannot_be_marked_is_refused(home) -> None:
    """Check: every refusal has its own sentence, and nothing is stored."""
    connection, rows = home
    gift = Choice(marks.GIFT, gift_for=["p1"])
    for row, choice, message in (
        (rows.dividend, gift, marks.NOT_MONEY_MESSAGE),
        (10_000, gift, marks.NOT_MONEY_MESSAGE),
        (rows.paired_deposit, gift, marks.TRANSFER_MESSAGE),
        (rows.deleted_deposit, gift, marks.TRANSFER_MESSAGE),
        (rows.journal_in, gift, marks.MOVED_MESSAGE),
        (rows.wages, Choice(marks.SENT, sent_to="p2"), marks.MONEY_IN_MESSAGE),
        (rows.wire, gift, marks.MONEY_OUT_MESSAGE),
        (rows.wages, Choice(marks.INCOME), marks.NO_CATEGORY_MESSAGE),
        (rows.wages, Choice(marks.GIFT), marks.NOBODY_MESSAGE),
        (rows.wire, Choice(marks.SENT, sent_to="p1+p2"), marks.NO_PERSON_MESSAGE),
    ):
        with pytest.raises(marks.MarkError) as refusal:
            marks.mark(connection, row, choice)
        assert str(refusal.value) == message
    with pytest.raises(marks.MarkError, match="not in the list"):
        marks.mark(connection, rows.wages, Choice(marks.INCOME, category="transfer"))
    with pytest.raises(ValueError):
        marks.mark(
            connection, rows.wages, Choice(marks.GIFT, gift_for=["p1", "nobody"])
        )
    assert not brokerage_moves.has_marks(connection)


def test_the_other_half_of_a_journal_arrives_after_the_mark(home) -> None:
    """Check: the mark rests, because the money only moved. Equal rows stay apart."""
    connection, rows = home
    first = add_brokerage_row(
        connection, rows.accounts["L Broker"], "2026-06-05", "Journal", 9_000
    )
    second = add_brokerage_row(
        connection, rows.accounts["K Broker 2"], "2026-06-05", "Journal", 9_000
    )
    marks.mark(connection, first, Choice(marks.GIFT, gift_for=["p2"]))
    add_brokerage_row(
        connection, rows.accounts["K Broker"], "2026-06-05", "Journal", -9_000
    )
    # One of the two moved. The row without a mark is taken first.
    assert state_of(connection, first).state == marks.GIFT
    assert state_of(connection, second).state == marks.MOVED
    add_brokerage_row(
        connection, rows.accounts["Joint Broker"], "2026-06-05", "Journal", -9_000
    )
    assert state_of(connection, first).state == marks.MOVED
    assert marks.read_marks(connection).counting == ()


def test_journals_of_one_account_are_no_move(home) -> None:
    """Check: a move needs two accounts, and as many as possible are found."""
    connection, rows = home
    one, two = rows.accounts["K Broker"], rows.accounts["L Broker"]
    for account, cents in ((one, 700), (one, -700), (two, -700), (two, 700)):
        add_brokerage_row(connection, account, "2026-07-01", "Journal", cents)
    before = marks.count_unexplained(connection)
    add_brokerage_row(connection, one, "2026-07-02", "Journal", 800)
    add_brokerage_row(connection, one, "2026-07-02", "Journal", -800)
    assert before == (3, 2)
    assert marks.count_unexplained(connection) == (4, 3)


def test_a_category_follows_its_mark(home) -> None:
    """Check: renaming and joining reach marks; one in use cannot be deleted."""
    connection, rows = home
    pay(connection)
    categories.add_category(connection, "Work", "Money")
    marks.mark(connection, rows.wages, Choice(marks.INCOME, category="Pay"))
    with pytest.raises(categories.CategoryError, match="1 marked deposit"):
        categories.delete_category(connection, "Pay")
    category_changes.rename_category(connection, "Pay", "Wages")
    assert state_of(connection, rows.wages).category == "Wages"
    category_changes.merge_categories(connection, "Wages", "Work")
    assert state_of(connection, rows.wages).category == "Work"


def test_one_person_is_never_asked_for_whom() -> None:
    """Check: the only person is stored, and with two it is refused."""
    connection = db.connect(":memory:")
    db.create_schema(connection)
    compared_households.one_with_everything(connection)
    [open_wire] = [
        row
        for row in marks.list_money_rows(connection)
        if row.state == marks.UNEXPLAINED and row.cents < 0
    ]
    marks.mark(connection, open_wire.activity_id, Choice(marks.SENT))
    [gift] = [row for row in marks.list_money_rows(connection) if row.gift_for]
    marks.mark(connection, gift.activity_id, Choice(marks.GIFT))
    found = {row.activity_id: row for row in marks.list_money_rows(connection)}
    assert found[open_wire.activity_id].sent_to == compared_households.ONLY_ID
    assert found[gift.activity_id].gift_for == compared_households.ONLY_ID

    people.add_person(connection, "Newcomer", "pink")
    for row, kind in ((gift, marks.GIFT), (open_wire, marks.SENT)):
        with pytest.raises(marks.MarkError):
            marks.mark(connection, row.activity_id, Choice(kind))
