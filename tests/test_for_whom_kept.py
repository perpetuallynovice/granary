"""Tests that an old "shared or personal" mark survives everything.

The choice left every screen, but what was stored stays stored. The dangerous place is
the Break up window: saving it writes every piece again, so the window has to send each
mark back, although nobody sees it any more.
"""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import raw_refund_link
from stored_marks import store_mark

from app.components import break_up_view, opened_row, transactions_grid
from finance import (
    break_up,
    credentials,
    extra_categories,
    items,
    map_corrections,
    places,
    records,
    splits,
)

MARKS = ("shared", "personal", None)
# One value for each correction a screen can save on a row of money coming in.
CORRECTIONS = {
    "category": "gifts",
    "notes": "a new note",
    "money_in_kind": "income",
    "paid_by": "p2",
    "funded_by": "p2",
}


def mark_of(connection: sqlite3.Connection, row: tuple[int, int | None]) -> str | None:
    """Read the stored mark of a whole row or a piece (None when there is none)."""
    transaction_id, split_id = row
    if split_id is None:
        found = connection.execute(
            "SELECT for_whom FROM overrides WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        return None if found is None else found["for_whom"]
    found = connection.execute(
        "SELECT for_whom FROM transaction_splits WHERE split_id = ?", (split_id,)
    ).fetchone()
    return found["for_whom"]


def marks_of_pieces(
    connection: sqlite3.Connection, receipt: int
) -> list[tuple[int, str | None]]:
    """Read the amount and the mark of every piece, in order."""
    rows = connection.execute(
        "SELECT amount_cents, for_whom FROM transaction_splits"
        " WHERE parent_transaction_id = ? ORDER BY piece_number",
        (receipt,),
    ).fetchall()
    return [(row["amount_cents"], row["for_whom"]) for row in rows]


@pytest.fixture
def marked_receipt(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> tuple[int, list[int]]:
    """A receipt of 100.01 in three pieces, one for each mark; itself "personal"."""
    receipt = add_txn(-10001)
    store_mark(connection, receipt, None, "personal")
    amounts = (-5000, -3000, -2001)
    pieces = splits.split_transaction(
        connection, receipt, [splits.SplitPiece(cents, "misc") for cents in amounts]
    )
    for piece, mark in zip(pieces, MARKS, strict=True):
        store_mark(connection, receipt, piece, mark)
    return receipt, pieces


# --- Corrections -----------------------------------------------------------------


@pytest.mark.parametrize("mark", MARKS)
@pytest.mark.parametrize("on_a_piece", [False, True])
def test_every_correction_keeps_the_mark(
    connection: sqlite3.Connection,
    add_txn: Callable[..., int],
    mark: str | None,
    on_a_piece: bool,
) -> None:
    """Check: saving each field and clearing it again."""
    row: tuple[int, int | None] = (add_txn(9000), None)
    if on_a_piece:
        parts = [splits.SplitPiece(4000), splits.SplitPiece(5000)]
        row = (row[0], splits.split_transaction(connection, row[0], parts)[0])
    store_mark(connection, *row, mark)
    for field, value in CORRECTIONS.items():
        records.save_correction(connection, *row, field, value)
        assert mark_of(connection, row) == mark, field
        records.save_correction(connection, *row, field, None)
        assert mark_of(connection, row) == mark, f"{field} cleared"


@pytest.mark.parametrize("mark", MARKS)
def test_place_extra_categories_and_items_keep_the_mark(
    connection: sqlite3.Connection, add_txn: Callable[..., int], mark: str | None
) -> None:
    """Check: the corrections that have functions of their own."""
    row = add_txn(-9000)
    store_mark(connection, row, None, mark)
    place = places.add_place(connection, "Lisbon", 38.7, -9.1)
    map_corrections.set_place(connection, row, None, place)
    map_corrections.set_no_location(connection, row, None)
    extra_categories.save_categories(
        connection, row, None, "misc", ["gifts"], keep_primary=False
    )
    item = items.add_item(connection, "Van")
    items.link_transaction(connection, row, item, items.COST)
    assert mark_of(connection, (row, None)) == mark


def test_a_correction_that_holds_only_a_mark_is_kept(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: tidying up empty corrections must not take a mark with it."""
    row = add_txn(-9000)
    store_mark(connection, row, None, "personal")
    records.drop_empty_override(connection, row)
    assert mark_of(connection, (row, None)) == "personal"


@pytest.mark.parametrize("value", ["shared", "personal", None, ""])
def test_nobody_can_set_the_mark_any_more(
    connection: sqlite3.Connection,
    marked_receipt: tuple[int, list[int]],
    value: str | None,
) -> None:
    """Check: an old open window is refused and nothing is stored."""
    receipt, pieces = marked_receipt
    before = list(connection.iterdump())
    for piece in (None, *pieces):
        with pytest.raises(ValueError, match="field must be one of"):
            records.save_correction(connection, receipt, piece, "for_whom", value)
    assert list(connection.iterdump()) == before


# --- Break up, through the window ------------------------------------------------


def window_lines(connection: sqlite3.Connection, receipt: int) -> list[dict]:
    """Give the lines as the browser holds them, after a trip through JSON."""
    window = break_up.open_break_up(connection, receipt)
    return json.loads(json.dumps(break_up_view.rows_from_lines(list(window.lines))))


def save(connection: sqlite3.Connection, receipt: int, rows: list[dict]) -> None:
    """Save the window's lines; every line must be accepted."""
    version = break_up.open_break_up(connection, receipt).opened_version
    lines = break_up_view.lines_from_rows(rows)
    assert break_up.save_break_up(connection, receipt, lines, version) == []


def test_breaking_up_leaves_the_receipts_mark(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: a new line has no mark of its own, so it follows its receipt."""
    receipt = add_txn(-9000)
    store_mark(connection, receipt, None, "personal")
    rows = window_lines(connection, receipt)
    rows[0]["amount"], rows[1]["amount"] = "40.00", "50.00"
    save(connection, receipt, rows)
    assert mark_of(connection, (receipt, None)) == "personal"
    assert marks_of_pieces(connection, receipt) == [(-4000, None), (-5000, None)]


def test_changing_a_break_up_keeps_every_mark(
    connection: sqlite3.Connection, marked_receipt: tuple[int, list[int]]
) -> None:
    """Check: another amount, category and note, and one line more."""
    receipt, _ = marked_receipt
    rows = window_lines(connection, receipt)
    rows[0] |= {"amount": "49.00", "category": "gifts", "notes": "changed"}
    lines = break_up_view.lines_from_rows(rows)
    lines.append(break_up.SplitLine(amount_text="1.00"))
    save(connection, receipt, break_up_view.rows_from_lines(lines))
    assert marks_of_pieces(connection, receipt) == [
        (-4900, "shared"),
        (-3000, "personal"),
        (-2001, None),
        (-100, None),
    ]
    assert mark_of(connection, (receipt, None)) == "personal"


def test_removing_a_line_keeps_the_marks_of_the_others(
    connection: sqlite3.Connection, marked_receipt: tuple[int, list[int]]
) -> None:
    """Check: a mark stays with its own line and not with its place."""
    receipt, _ = marked_receipt
    rows = window_lines(connection, receipt)[1:]
    rows[1]["amount"] = "70.01"
    save(connection, receipt, rows)
    assert marks_of_pieces(connection, receipt) == [(-3000, "personal"), (-7001, None)]


def test_split_evenly_and_shared_cost_keep_every_mark(
    connection: sqlite3.Connection, marked_receipt: tuple[int, list[int]]
) -> None:
    """Check: the two helper buttons."""
    receipt, _ = marked_receipt
    lines = break_up_view.lines_from_rows(window_lines(connection, receipt))
    even = break_up.lines_split_evenly(-10001, lines, 3)
    save(connection, receipt, break_up_view.rows_from_lines(even))
    expected = [(-3334, "shared"), (-3334, "personal"), (-3333, None)]
    assert marks_of_pieces(connection, receipt) == expected

    lines = break_up_view.lines_from_rows(window_lines(connection, receipt))
    smaller = [
        break_up.SplitLine("30.00", line.category, None, line.for_whom, line.split_id)
        for line in lines
    ]
    spread = break_up.lines_with_shared_cost(smaller, "10.01")
    save(connection, receipt, break_up_view.rows_from_lines(spread))
    assert marks_of_pieces(connection, receipt) == expected


def test_undo_leaves_the_receipts_mark_and_the_history(
    connection: sqlite3.Connection, marked_receipt: tuple[int, list[int]]
) -> None:
    """Check: the history keeps the marks of the pieces that were saved."""
    receipt, _ = marked_receipt
    save(connection, receipt, window_lines(connection, receipt))
    version = break_up.open_break_up(connection, receipt).opened_version
    assert break_up.undo_break_up(connection, receipt, version) == []
    assert mark_of(connection, (receipt, None)) == "personal"
    newest = break_up.open_break_up(connection, receipt).history[0]
    assert tuple(piece.for_whom for piece in newest.pieces) == MARKS


@pytest.mark.parametrize("mark", MARKS)
def test_a_linked_refund_that_is_a_piece_can_still_be_saved(
    connection: sqlite3.Connection, add_txn: Callable[..., int], mark: str | None
) -> None:
    """Check: a refund may not change its mark, so losing it would block Save."""
    purchase, payment = add_txn(-9000), add_txn(5000)
    piece, _ = splits.split_transaction(
        connection, payment, [splits.SplitPiece(3000), splits.SplitPiece(2000)]
    )
    store_mark(connection, payment, piece, mark)
    raw_refund_link(connection, (payment, piece), (purchase, None))
    rows = window_lines(connection, payment)
    rows[0]["notes"] = "my own note"
    save(connection, payment, rows)
    assert marks_of_pieces(connection, payment) == [(3000, mark), (2000, None)]


def test_a_linked_piece_can_be_saved_after_everybody_changed(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: a stored "For" that means everybody by now is no change."""
    purchase, payment = add_txn(-9000), add_txn(5000)
    piece, _ = splits.split_transaction(
        connection, payment, [splits.SplitPiece(3000), splits.SplitPiece(2000)]
    )
    # Chosen while a third person was there by mistake. That person is gone again.
    connection.execute(
        "UPDATE transaction_splits SET for_people = 'p1+p2' WHERE split_id = ?",
        (piece,),
    )
    raw_refund_link(connection, (payment, piece), (purchase, None))
    rows = window_lines(connection, payment)
    rows[0]["notes"] = "my own note"
    save(connection, payment, rows)
    assert marks_of_pieces(connection, payment) == [(3000, None), (2000, None)]

    # Another choice is still refused.
    rows = window_lines(connection, payment)
    rows[0]["for_people"] = "p2"
    version = break_up.open_break_up(connection, payment).opened_version
    lines = break_up_view.lines_from_rows(rows)
    [problem] = break_up.save_break_up(connection, payment, lines, version)
    assert "follows its purchase" in problem


# --- No screen shows it ----------------------------------------------------------


def test_no_page_or_window_offers_the_choice(
    dash_app: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: every page, the Break up window and the opened row."""
    import dash

    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    drawn = [page["layout"]() for page in dash.page_registry.values()]
    text = json.dumps([one.to_plotly_json() for one in drawn], default=as_json)
    assert "Break up" in text and "Shared cost" in text
    for words in ("Shared or personal", "shared or personal", "Personal"):
        assert words not in text, words
    names = [c["headerName"] for c in transactions_grid.transaction_grid_columns([])]
    assert "Shared" not in names


def as_json(value: object) -> object:
    """Turn a component inside a page into plain data."""
    if hasattr(value, "to_plotly_json"):
        return value.to_plotly_json()
    return str(value)


def test_the_windows_lines_and_history_have_no_such_column() -> None:
    """Check: the hidden field stays, or saving would lose the mark."""
    shown = [c for c in break_up_view.line_columns(["misc"]) if not c.get("hide")]
    assert [column["headerName"] for column in shown] == ["Amount", "Category", "Note"]
    assert break_up_view.HISTORY_COLUMNS == ["Amount", "Category", "Note", "Item"]


def test_the_browser_scripts_do_not_know_the_mark() -> None:
    """Check: the opened row is drawn from these."""
    for script in Path("app/assets").glob("*.js"):
        assert "for_whom" not in script.read_text(encoding="utf-8"), script.name
    row = {
        "category": "misc",
        "amount_cents": -500,
        "currency": "NZD",
        "reporting_currency": "NZD",
        "category_label": "",
        "refund_line": "",
        "item_line": "",
        "break_up_label": "",
        "piece_label": "",
        "transfer_label": "",
    }
    assert "for_whom" not in opened_row.lines_for(row)
