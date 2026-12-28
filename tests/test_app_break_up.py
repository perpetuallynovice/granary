"""Tests for the Break Up window's pure helpers (invented data only).

No browser: the window's logic lives in `app/components/break_up_view.py`, so
these tests call the functions directly.
"""

from app.components import break_up_view
from finance.break_up import SplitLine
from finance.split_history import HistoryPiece, SplitVersion


def test_lines_and_rows_round_trip() -> None:
    """Check: rows -> lines -> rows keeps every field, including split_id."""
    lines = [
        SplitLine("100.00", "groceries", "milk", "shared", split_id=7),
        SplitLine("", None, None, None, None),
    ]

    rows = break_up_view.rows_from_lines(lines)

    assert [row["row_key"] for row in rows] == ["0", "1"]
    assert break_up_view.lines_from_rows(rows) == lines


def test_blank_cells_become_nothing() -> None:
    """Check: empty grid cells read as None and an empty amount as ''."""
    rows = [{"amount": None, "category": "", "notes": "  ", "for_whom": ""}]

    (line,) = break_up_view.lines_from_rows(rows)

    assert line == SplitLine("", None, None, None, None)
    assert break_up_view.lines_from_rows(None) == []


def test_blank_line_row_has_every_field() -> None:
    """Check: a new line has the same keys as any other row."""
    blank = break_up_view.blank_line_row()
    other = break_up_view.rows_from_lines([SplitLine("1.00")])[0]

    assert set(blank) == set(other)
    assert blank["amount"] == ""


def test_remaining_text() -> None:
    """Check: the live counter text, including a line that cannot be read."""
    assert break_up_view.remaining_text(1, "NZD") == "Remaining: 0.01 NZD"
    assert break_up_view.remaining_text(0, "NZD") == "Remaining: 0.00 NZD"
    assert break_up_view.remaining_text(-150, "USD") == "Remaining: -1.50 USD"
    assert "check the amounts" in break_up_view.remaining_text(None, "NZD")


# --- History ------------------------------------------------------------------------


def piece(
    saved: tuple[str, str] | None = None, ended: tuple[str, str] | None = None
) -> HistoryPiece:
    """Helper: a history piece with optional saved and ended item links."""
    return HistoryPiece(
        piece_number=1,
        amount_cents=-7000,
        currency="NZD",
        category="groceries",
        notes="milk",
        for_whom="shared",
        saved_item_name=saved[0] if saved else None,
        saved_item_role=saved[1] if saved else None,
        ended_item_name=ended[0] if ended else None,
        ended_item_role=ended[1] if ended else None,
    )


def version(
    end_kind: str = "current",
    saved_at: str | None = "2026-11-01T14:05:00",
    ended_at: str | None = None,
    pieces: tuple[HistoryPiece, ...] = (),
) -> SplitVersion:
    """Helper: a split version."""
    return SplitVersion(2, saved_at, end_kind, ended_at, pieces)


def test_version_headings() -> None:
    """Check: saved time, not recorded, and the current/replaced/undone labels."""
    assert (
        break_up_view.version_heading(version())
        == "Version 2 · Saved 2026-11-01 14:05 · current"
    )
    assert break_up_view.version_heading(version(saved_at=None)).startswith(
        "Version 2 · Saved: not recorded"
    )
    replaced = version("replaced", ended_at="2026-11-01T14:20:00")
    assert break_up_view.version_heading(replaced).endswith(
        "replaced at 2026-11-01 14:20"
    )
    undone = version("undone", ended_at="2026-11-01T15:00:00")
    assert break_up_view.version_heading(undone).endswith("undone at 2026-11-01 15:00")


def test_item_text_shows_ended_only_when_it_differs() -> None:
    """Check: 'as ended' appears only for an ended version whose link changed."""
    current = version()
    ended = version("undone", ended_at="2026-11-01T15:00:00")
    van_cost = ("Van", "cost")

    assert break_up_view.item_text(current, piece(saved=van_cost)) == "Van · cost"
    assert (
        break_up_view.item_text(ended, piece(saved=van_cost, ended=van_cost))
        == "Van · cost"
    )
    assert (
        break_up_view.item_text(ended, piece(saved=van_cost, ended=("Van", "fee")))
        == "Van · cost (as ended: Van · fee)"
    )
    assert break_up_view.item_text(ended, piece()) == "no item"


def test_piece_cells_and_history_children() -> None:
    """Check: the table cells read as text; no history gives a plain sentence."""
    shown = version(pieces=(piece(saved=("Van", "cost")),))

    assert break_up_view.piece_cells(shown, shown.pieces[0]) == [
        "-70.00 NZD",
        "groceries",
        "milk",
        "Van · cost",
    ]
    assert len(break_up_view.history_children([shown, shown])) == 2
    (sentence,) = break_up_view.history_children([])
    assert "never been broken up" in sentence.children


def test_a_lines_category_is_chosen_from_the_list() -> None:
    """Check: the column is a drop-down with a blank first choice."""
    columns = break_up_view.line_columns(["dining", "misc"])
    category = columns[1]

    assert category["cellEditor"] == "agSelectCellEditor"
    assert category["cellEditorParams"]["values"] == ["", "dining", "misc"]
