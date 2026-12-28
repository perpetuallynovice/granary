"""Tests for the Break Up window's logic (invented data only)."""

import datetime

import pytest
from conftest import capital_one_card_file, effective_row, store_rates
from test_for_people import found_for

from finance import (
    break_up,
    categories,
    cost_for,
    queries,
    records,
    refund_guards,
    refund_links,
    splits,
    uploads,
)
from finance.break_up import BreakUpError, SplitLine
from finance.queries import Filters

RECEIPT = -14237
SAVE_TIME = datetime.datetime(2026, 11, 1, 14, 5, 0)


def lines_of(*amounts: str) -> list[SplitLine]:
    """Helper: lines with just amounts typed."""
    return [SplitLine(amount_text=amount) for amount in amounts]


# --- Opening the window --------------------------------------------------


def test_open_on_a_whole_row(connection, add_txn) -> None:
    """Check: header fields, two empty lines, no refusal, version 0."""
    transaction_id = add_txn(RECEIPT, description="TEST GROCER")

    window = break_up.open_break_up(connection, transaction_id)

    assert window.transaction_id == transaction_id
    assert window.amount_cents == RECEIPT
    assert window.currency == "NZD"
    assert window.description == "TEST GROCER"
    assert window.account_name == "Everyday"
    assert window.txn_date == "2026-10-01"
    assert window.is_split is False
    assert [line.amount_text for line in window.lines] == ["", ""]
    assert window.refusal is None
    assert window.history == ()
    assert window.opened_version == 0


def test_open_on_a_piece_opens_the_receipt(connection, add_txn) -> None:
    """Check: the lines carry split_id and show amounts without a sign."""
    transaction_id = add_txn(RECEIPT)
    split_ids = splits.split_transaction(
        connection,
        transaction_id,
        [splits.SplitPiece(-10000, "groceries"), splits.SplitPiece(-4237, "gifts")],
    )

    window = break_up.open_break_up(connection, transaction_id)

    assert window.is_split is True
    assert window.amount_cents == RECEIPT
    assert [line.split_id for line in window.lines] == split_ids
    assert [line.amount_text for line in window.lines] == ["100.00", "42.37"]
    assert [line.category for line in window.lines] == ["groceries", "gifts"]
    assert window.opened_version == 1
    assert len(window.history) == 1


def test_open_refuses_transfer_rows_and_zero_rows(connection) -> None:
    """Check: a confirmed pair and a 0.00 row give a refusal message."""
    first = records.add_account(connection, "A", "Test Bank", "p1", "USD")
    second = records.add_account(connection, "B", "Test Bank", "p1", "USD")
    day = datetime.date(2026, 10, 1)
    out_id = records.add_transaction(connection, first, day, -500, "USD", "OUT")
    in_id = records.add_transaction(connection, second, day, 500, "USD", "IN")
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_id, in_id),
    )
    zero_id = records.add_transaction(connection, first, day, 0, "USD", "ZERO")

    assert (
        break_up.open_break_up(connection, out_id).refusal
        == splits.TRANSFER_ROW_MESSAGE
    )
    assert break_up.open_break_up(connection, zero_id).refusal == (
        break_up.ZERO_ROW_MESSAGE
    )


def test_open_unknown_id_raises(connection) -> None:
    """Check: an unknown id is a ValueError."""
    with pytest.raises(ValueError):
        break_up.open_break_up(connection, 999)


# --- Checking the lines --------------------------------------------------


@pytest.mark.parametrize(
    ("amounts", "expected"),
    [
        (["abc", "10.00"], "Line 1"),
        (["12.345", "10.00"], "Line 1"),
        (["0.00", "10.00"], "Line 1"),
        (["-5.00", "10.00"], "opposite direction"),
        (["100.00"], "at least 2 lines"),
        (["100.00", "42.36"], "Remaining: 0.01"),
    ],
)
def test_find_line_problems_messages(amounts: list[str], expected: str) -> None:
    """Check: each kind of bad input gets a plain message that names it."""
    problems = break_up.find_line_problems(RECEIPT, lines_of(*amounts))
    assert any(expected in problem for problem in problems)
    # Messages never repeat what was typed.
    assert not any("abc" in problem or "12.345" in problem for problem in problems)


def test_ready_lines_have_no_problems() -> None:
    """Check: lines adding up exactly give an empty list."""
    assert break_up.find_line_problems(RECEIPT, lines_of("100.00", "42.37")) == []


def test_unknown_for_whom_is_a_problem() -> None:
    """Check: only shared or personal are allowed."""
    lines = [SplitLine("100.00", for_whom="nobody"), SplitLine("42.37")]
    problems = break_up.find_line_problems(RECEIPT, lines)
    assert any("shared or personal" in problem for problem in problems)


def test_remaining_cents() -> None:
    """Check: blank lines count as 0; unreadable lines give None."""
    assert break_up.remaining_cents(RECEIPT, lines_of("100.00", "")) == 4237
    assert break_up.remaining_cents(RECEIPT, lines_of("100.00", "42.37")) == 0
    assert break_up.remaining_cents(RECEIPT, lines_of("150.00")) == -763
    assert break_up.remaining_cents(RECEIPT, lines_of("abc", "5")) is None
    assert break_up.remaining_cents(-RECEIPT, lines_of("142.37")) == 0


# --- The helper buttons ---------------------------------------------------


def test_lines_split_evenly() -> None:
    """Check: 100.00 into 3 is 33.34/33.33/33.33 and keeps existing categories."""
    existing = [SplitLine("1.00", category="groceries", split_id=7)]
    result = break_up.lines_split_evenly(-10000, existing, 3)
    assert [line.amount_text for line in result] == ["33.34", "33.33", "33.33"]
    assert result[0].category == "groceries"
    assert result[0].split_id == 7
    assert result[1].category is None


def test_lines_split_evenly_refusals() -> None:
    """Check: fewer than 2 parts, or more parts than cents, is refused."""
    with pytest.raises(BreakUpError):
        break_up.lines_split_evenly(-2, lines_of("", ""), 3)
    with pytest.raises(BreakUpError):
        break_up.lines_split_evenly(-10000, lines_of("", ""), 1)
    assert [
        line.amount_text for line in break_up.lines_split_evenly(-2, lines_of(""), 2)
    ] == ["0.01", "0.01"]


def test_lines_with_shared_cost() -> None:
    """Check: 40.00 + 60.00 with 8.25 tax becomes 43.30 + 64.95."""
    result = break_up.lines_with_shared_cost(lines_of("40.00", "60.00"), "8.25")
    assert [line.amount_text for line in result] == ["43.30", "64.95"]


@pytest.mark.parametrize("shared", ["abc", "0", "-3.00", "1.005"])
def test_lines_with_shared_cost_refusals(shared: str) -> None:
    """Check: an unreadable, zero, negative or over-precise shared cost is refused."""
    with pytest.raises(BreakUpError):
        break_up.lines_with_shared_cost(lines_of("40.00", "60.00"), shared)


def test_shared_cost_refuses_all_zero_and_bad_lines() -> None:
    """Check: all-zero lines and an unreadable line are refused."""
    with pytest.raises(BreakUpError):
        break_up.lines_with_shared_cost(lines_of("", "0.00"), "5.00")
    with pytest.raises(BreakUpError, match="line 2"):
        break_up.lines_with_shared_cost(lines_of("5.00", "abc"), "5.00")


# --- Saving and undoing ---------------------------------------------------


def test_save_a_money_out_receipt(connection, add_txn) -> None:
    """Check: pieces are stored negative and the grid shows them."""
    transaction_id = add_txn(RECEIPT)

    problems = break_up.save_break_up(
        connection, transaction_id, lines_of("100.00", "42.37"), 0, SAVE_TIME
    )

    assert problems == []
    stored = [
        row[0]
        for row in connection.execute(
            "SELECT amount_cents FROM transaction_splits ORDER BY piece_number"
        )
    ]
    assert stored == [-10000, -4237]


def test_save_a_deposit(connection, add_txn) -> None:
    """Check: a +250.00 deposit gives positive pieces."""
    transaction_id = add_txn(25000)

    problems = break_up.save_break_up(
        connection, transaction_id, lines_of("200.00", "50.00"), 0
    )

    assert problems == []
    rows = queries.get_effective_transactions(connection)
    assert [row["amount_cents"] for row in rows] == [20000, 5000]


def test_refused_save_stores_nothing(connection, add_txn) -> None:
    """Check: a save one cent short returns messages and stores nothing."""
    transaction_id = add_txn(RECEIPT)

    problems = break_up.save_break_up(
        connection, transaction_id, lines_of("100.00", "42.36"), 0
    )

    assert any("Remaining: 0.01" in problem for problem in problems)
    assert (
        connection.execute("SELECT COUNT(*) FROM transaction_splits").fetchone()[0] == 0
    )
    assert connection.execute("SELECT COUNT(*) FROM split_versions").fetchone()[0] == 0


def test_save_keeps_category_note_and_who_for(connection, add_txn) -> None:
    """Check: blank boxes become nothing; typed ones are stored."""
    transaction_id = add_txn(RECEIPT)
    lines = [
        SplitLine("100.00", category=" groceries ", notes="", for_whom="shared"),
        SplitLine("42.37", category="", notes="for Sam", for_whom="personal"),
    ]

    assert break_up.save_break_up(connection, transaction_id, lines, 0) == []

    rows = connection.execute(
        "SELECT category, notes, for_whom FROM transaction_splits ORDER BY piece_number"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("groceries", None, "shared"),
        (None, "for Sam", "personal"),
    ]


def test_break_up_foreign(connection) -> None:
    """Check: 100.00 NZD is typed in NZD; converted pieces add up exactly."""
    account = records.add_account(connection, "NZ", "Test Bank", "p1", "NZD")
    when = datetime.date(2026, 10, 1)
    transaction_id = records.add_transaction(
        connection, account, when, -10000, "NZD", "TEST SHOP"
    )
    store_rates(
        connection, {("2026-10-01", "USD"): 1_080_000, ("2026-10-01", "NZD"): 1_800_000}
    )

    problems = break_up.save_break_up(
        connection, transaction_id, lines_of("33.34", "33.33", "33.33"), 0
    )

    assert problems == []
    frame = queries.get_transactions(connection, Filters.for_year(2026))
    assert list(frame["amount_cents"]) == [-3334, -3333, -3333]
    # 100.00 NZD at these rates is 60.00 USD; the pieces share it exactly.
    assert frame["reporting_amount_cents"].sum() == -6000


def test_break_up_undo(connection, add_txn) -> None:
    """Check: undo restores the row with its category, notes, and totals."""
    transaction_id = add_txn(RECEIPT)
    records.set_override(connection, transaction_id, category="food", notes="weekly")
    before = queries.get_spending_by_category(connection, Filters.for_year(2026))
    assert (
        break_up.save_break_up(
            connection, transaction_id, lines_of("100.00", "42.37"), 0
        )
        == []
    )

    assert break_up.undo_break_up(connection, transaction_id, 1) == []

    row = effective_row(connection, transaction_id)
    assert (row["category"], row["notes"]) == ("food", "weekly")
    assert row["amount_cents"] == RECEIPT
    assert queries.get_spending_by_category(connection, Filters.for_year(2026)).equals(
        before
    )


def test_undo_of_an_unsplit_row_is_a_message(connection, add_txn) -> None:
    """Check: nothing to undo gives one plain message."""
    assert break_up.undo_break_up(connection, add_txn(RECEIPT), 0)


def test_break_up_duplicate_reupload(connection) -> None:
    """Check: re-uploading the same bank file leaves the pieces alone."""
    account = records.add_account(
        connection,
        "Card",
        "Test Bank",
        "p1",
        "USD",
        export_format="capital_one_card",
    )
    content = capital_one_card_file([("2026-10-01", "TEST GROCER", "142.37", "")])
    uploads.load_upload(connection, account, "card.csv", content)
    receipt = connection.execute("SELECT transaction_id FROM transactions").fetchone()[
        0
    ]
    assert (
        break_up.save_break_up(connection, receipt, lines_of("100.00", "42.37"), 0)
        == []
    )

    uploads.load_upload(connection, account, "card.csv", content)

    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    stored = connection.execute(
        "SELECT amount_cents FROM transaction_splits ORDER BY piece_number"
    ).fetchall()
    assert [row[0] for row in stored] == [-10000, -4237]


def test_the_add_another_command_is_no_category(connection, add_txn) -> None:
    """Check: the drop-downs' last choice typed into a line."""
    lines = [SplitLine("6.00", category=" + Add another"), SplitLine("4.00")]
    problems = break_up.find_line_problems(-1000, lines)
    assert problems == [
        "Line 1: Category: '+ add another' is a choice in the drop-downs, not a name."
    ]


# --- Categories from the list ----------------------------------------------------


def category_lines(*names: str) -> list[SplitLine]:
    """Helper: two lines of -50.00 with these categories."""
    return [SplitLine(amount_text="50.00", category=name) for name in names]


def test_save_refuses_a_category_that_is_not_in_the_list(connection, add_txn) -> None:
    """Check: the message names the line and the word."""
    transaction_id = add_txn(-10000)

    problems = break_up.save_break_up(
        connection, transaction_id, category_lines("grocerys", ""), 0
    )

    assert problems == [f"Line 1: {categories.unlisted_message('grocerys')}"]
    assert splits.find_split_mismatches(connection) == []
    assert (
        connection.execute("SELECT COUNT(*) FROM transaction_splits").fetchone()[0] == 0
    )


def test_built_in_names_and_no_category_are_allowed(connection, add_txn) -> None:
    """Check: empty, `transfer` and `uncategorized` may be saved."""
    transaction_id = add_txn(-10000)

    problems = break_up.save_break_up(
        connection, transaction_id, category_lines("transfer", "uncategorized"), 0
    )

    assert problems == []


def test_a_name_a_piece_already_has_stays_on_its_line(connection, add_txn) -> None:
    """Check: saving again works; a new line cannot take the old word."""
    transaction_id = add_txn(-10000)
    first, second = splits.split_transaction(
        connection,
        transaction_id,
        [splits.SplitPiece(-5000, "old word"), splits.SplitPiece(-5000)],
    )
    version = break_up.open_break_up(connection, transaction_id).opened_version
    kept = SplitLine("50.00", "old word", split_id=first)

    refused = break_up.save_break_up(
        connection,
        transaction_id,
        [kept, SplitLine("50.00", "old word", split_id=second)],
        version,
    )
    saved = break_up.save_break_up(
        connection,
        transaction_id,
        [kept, SplitLine("50.00", "", split_id=second)],
        version,
    )

    assert refused == [f"Line 2: {categories.unlisted_message('old word')}"]
    assert saved == []


# --- For whom a piece is -----------------------------------------------------------


def pieces_for(connection, receipt: int) -> list[tuple[int, str | None]]:
    """Helper: each piece's amount and its own stored set of people, in order."""
    rows = connection.execute(
        "SELECT amount_cents, for_people FROM transaction_splits"
        " WHERE parent_transaction_id = ? ORDER BY piece_number",
        (receipt,),
    )
    return [(row["amount_cents"], row["for_people"]) for row in rows]


def test_a_piece_keeps_whom_it_is_for_through_every_save(connection, add_txn) -> None:
    """Check: saved, opened again, a line added before it, split evenly, saved again."""
    receipt = add_txn(-6175)
    lines = [
        SplitLine("41.75"),
        SplitLine("12.00", for_people=("p2",)),
        SplitLine("8.00", for_people=("p1", "p2")),
    ]
    assert break_up.save_break_up(connection, receipt, lines, 0) == []
    # The last one says what counts anyway, so nothing is stored for it.
    assert pieces_for(connection, receipt) == [
        (-4175, None),
        (-1200, "p2"),
        (-800, None),
    ]
    window = break_up.open_break_up(connection, receipt)
    assert [line.for_people for line in window.lines] == [(), ("p2",), ()]
    moved = [SplitLine("1.75"), *window.lines]
    moved[1] = SplitLine("40.00", split_id=moved[1].split_id)
    version = window.opened_version
    assert break_up.save_break_up(connection, receipt, moved, version) == []
    assert pieces_for(connection, receipt)[2] == (-1200, "p2")
    window = break_up.open_break_up(connection, receipt)
    even = break_up.lines_split_evenly(6175, list(window.lines), 3)
    assert (
        break_up.save_break_up(connection, receipt, even, window.opened_version) == []
    )
    assert [found for _cents, found in pieces_for(connection, receipt)] == [
        None,
        None,
        "p2",
    ]


def test_after_an_undo_the_receipt_says_whom_it_is_for(connection, add_txn) -> None:
    """Check: the pieces' own choices are gone, the receipt's stays."""
    receipt = add_txn(-3000)
    cost_for.set_for(connection, (receipt, None), ["p1"])
    lines = [SplitLine("10.00", for_people=("p2",)), SplitLine("20.00")]
    assert break_up.save_break_up(connection, receipt, lines, 0) == []
    version = break_up.open_break_up(connection, receipt).opened_version
    assert break_up.undo_break_up(connection, receipt, version) == []
    assert found_for(connection, receipt) == ["p1"]


def test_a_line_for_somebody_who_is_gone_is_a_message(connection, add_txn) -> None:
    """Check: the window stays open and nothing is stored."""
    receipt = add_txn(-3000)
    lines = [SplitLine("10.00", for_people=("X",)), SplitLine("20.00")]
    assert break_up.save_break_up(connection, receipt, lines, 0)
    assert pieces_for(connection, receipt) == []


def test_a_piece_that_is_a_linked_refund_cannot_change_whom_it_is_for(
    every_kind,
) -> None:
    """Check: in the window as well; saving it unchanged is fine."""
    connection, rows = every_kind
    # The refund is broken up first, then one of its pieces is linked.
    [link_id] = connection.execute(
        "SELECT refund_link_id FROM refund_links WHERE refund_transaction_id = ?",
        (rows.refund,),
    ).fetchone()
    refund_links.unlink(connection, link_id)
    lines = [SplitLine("30.00"), SplitLine("10.00")]
    assert break_up.save_break_up(connection, rows.refund, lines, 0) == []
    window = break_up.open_break_up(connection, rows.refund)
    refund = (rows.refund, window.lines[0].split_id)
    refund_links.link(connection, refund, (rows.purchase, None))
    window = break_up.open_break_up(connection, rows.refund)
    version = window.opened_version
    changed = [
        SplitLine("30.00", split_id=window.lines[0].split_id, for_people=("p2",)),
        window.lines[1],
    ]
    assert break_up.save_break_up(connection, rows.refund, changed, version) == [
        refund_guards.FOLLOWS_PURCHASE_MESSAGE
    ]
    same = list(window.lines)
    assert break_up.save_break_up(connection, rows.refund, same, version) == []
