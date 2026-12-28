"""Tests for the small clean-up: names, the quiet line and the Stays table."""

import datetime

import dash_ag_grid as dag
import pandas as pd
from drawn_visual import parts_of
from household import TWO

from app.components import filter_bar, grid, items_view, locations_view, people_view

# Room for a scrollbar in the Items table, which is 1086 px wide at 1440 px.
WIDEST_ITEM_COLUMNS_PX = 1086 - 17


def test_the_person_choices_are_names_with_stored_codes_as_values() -> None:
    """Check: the bar says Kira and Lennox, and still keeps p1 and p2."""
    settings = filter_bar.default_settings([2026], datetime.date(2026, 12, 26))
    bar = filter_bar.build_filter_bar([2026], settings, ["USD"], TWO)
    choice = next(
        part
        for part in parts_of(bar)
        if getattr(part, "id", "") == filter_bar.PERSON_ID
    )
    assert {one["value"]: one["label"] for one in choice.options} == {
        "everyone": "Everyone",
        "p1": "Kira",
        "p2": "Lennox",
    }


def test_the_stays_person_column_shows_names_and_keeps_codes() -> None:
    """Check: the drop-down offers the codes and a browser function names them."""
    columns = locations_view.stays_grid_columns([], TWO)
    person = next(column for column in columns if column["field"] == "person")

    assert person["cellEditorParams"] == {"values": ["p1", "p2", "p1+p2"]}
    assert person["valueFormatter"] == {"function": "personName(params)"}


def test_the_joint_rows_note_names_both_people() -> None:
    """Check: no `p1+p2` reaches the screen."""
    totals = pd.DataFrame({"person": ["p1+p2"], "rows_counted": [2]})
    note = people_view.joint_rows_note(totals, TWO)

    assert "p1+p2" not in note
    assert "Kira and Lennox" in note


def test_a_table_and_its_quiet_line_are_never_both_shown() -> None:
    """Check: nothing before the rows are read; then the table or the line."""
    assert grid.table_or_line(None) == (True, True)
    assert grid.table_or_line([]) == (True, False)
    assert grid.table_or_line([{"row_key": "1"}]) == (False, True)


def test_the_stays_table_gives_the_browser_the_names() -> None:
    """Check: the browser script holds no name of its own; the table hands them over."""
    section = locations_view.build_stays_section([], TWO)
    table = next(part for part in parts_of(section) if isinstance(part, dag.AgGrid))

    assert table.dashGridOptions["context"] == {
        "people": [["p1", "Kira"], ["p2", "Lennox"]],
        "names": {"p1": "Kira", "p2": "Lennox", "p1+p2": "Kira and Lennox"},
        "for_choices": [
            ["p1,p2", "Everybody (Kira and Lennox)"],
            ["p1", "Kira"],
            ["p2", "Lennox"],
        ],
        "ticks": False,
    }


def test_the_item_columns_leave_room_for_a_scrollbar() -> None:
    """Check: past six items the list scrolls, and the columns must still fit."""
    narrowest = sum(column["minWidth"] for column in items_view.ITEM_GRID_COLUMNS)

    assert narrowest <= WIDEST_ITEM_COLUMNS_PX
