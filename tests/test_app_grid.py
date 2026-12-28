"""Tests for the shared grid and the Transactions rows (invented data only).

No browser: the grid's logic lives in importable components, so these tests
call the functions directly and compare with what the queries return.
"""

import datetime
import json
import re
import sqlite3
import time
from pathlib import Path

import pandas as pd
import pytest
from household import TWO

from app import theme
from app.components import grid, people_names
from app.components.grid import (
    NO_RATE_TEXT,
    action_column,
    build_grid,
    checkbox_column,
    editable_text_column,
    edited_value,
    frame_to_row_data,
    grid_height_for_rows,
    money_column,
    select_column,
    text_column,
)
from app.components.opened_row import lines_for
from app.components.transactions_grid import (
    ALL_GROUPS_VALUE,
    IN_AS_CHOICES,
    IN_AS_FORMATTER,
    NO_MONEY_IN_MESSAGE,
    NO_MONEY_IN_SEARCH_MESSAGE,
    RELOAD_AFTER_EDIT,
    break_up_label,
    category_label,
    chosen_money_in_kind,
    clicked_row,
    income_note,
    integrity_message,
    left_out_message,
    money_in_line,
    piece_label,
    reload_after_edit,
    revert_row,
    row_from_key,
    show_from_address,
    transaction_grid_columns,
    transaction_rows,
    transfer_label,
)
from finance import db, queries, records
from finance.money import format_money
from finance.refund_suggestions import Suggestion

MAX_UPDATE_SECONDS = 2
SPEED_TEST_ROW_COUNT = 10_000


def _transaction_frame(rows: list[dict]) -> pd.DataFrame:
    """Build a frame shaped like `queries.get_transactions` from partial rows."""
    complete_rows = []
    for row in rows:
        complete = dict.fromkeys(queries.TRANSACTION_COLUMNS)
        complete.update(
            {
                "txn_date": "2026-03-01",
                "account_name": "Test Bank",
                "currency": "NZD",
                "description": "Test Cafe",
                "category": "eating out",
                "notes": "",
                "paid_by": "p1",
                "refund_count": 0,
            }
        )
        complete.update(row)
        complete_rows.append(complete)
    return pd.DataFrame(complete_rows, columns=queries.TRANSACTION_COLUMNS)


def test_only_the_editable_kind_is_editable() -> None:
    """Check: only the editable kind is editable."""
    assert not text_column("description", "Description").get("editable")
    assert not money_column("amount_cents", "Amount").get("editable")
    assert editable_text_column("category", "Category")["editable"] is True


def test_money_column_shows_text_and_does_no_arithmetic() -> None:
    """Check: money column shows text and does no arithmetic."""
    column = money_column("amount_cents", "Amount")

    expression = str(column["valueFormatter"])
    assert "amount_cents_display" in expression
    assert "/" not in expression
    assert "*" not in expression


def test_money_column_filters_on_whole_cents() -> None:
    """Check: the filter is a number filter on cents, not on the shown text.

    Filtering the shown text ("-84.50 NZD") with "Greater than 0" matched
    nothing, because text is not a number.
    """
    column = money_column("amount_cents", "Amount")

    assert "filterValueGetter" not in column
    assert column["filter"] == "agNumberColumnFilter"
    params = column["filterParams"]
    assert params["numberParser"] == {"function": "typedMoneyToCents(params)"}
    assert params["numberFormatter"] == {"function": "centsToTypedMoney(params)"}


def test_editable_money_column_sends_the_typed_text() -> None:
    """Check: the grid does not turn a typed amount into a number first.

    When it did, "-19.99" arrived as a float and crashed the save, and "19,99"
    arrived as nothing.
    """
    column = money_column("amount_cents", "Original", editable_expression="true")

    assert column["cellDataType"] is False


def test_money_columns_do_not_share_one_filter_settings_dict() -> None:
    """Check: changing one column's filter settings leaves the others alone."""
    first = money_column("amount_cents", "Amount")
    second = money_column("amount_cents", "Amount")

    first["filterParams"]["allowedCharPattern"] = "changed"

    assert second["filterParams"]["allowedCharPattern"] != "changed"


def test_frame_to_row_data_gives_plain_values() -> None:
    """Check: frame to row data gives plain values."""
    frame = pd.DataFrame(
        {
            "amount_cents": pd.Series([-8450, 500], dtype="int64"),
            "currency": ["NZD", "USD"],
            "split_id": pd.Series([3, pd.NA], dtype="Int64"),
        }
    )
    columns = [money_column("amount_cents", "Amount")]

    rows = frame_to_row_data(frame, columns, lambda row: f"key-{row['amount_cents']}")

    assert rows[0]["amount_cents"] == -8450
    assert type(rows[0]["amount_cents"]) is int
    assert type(rows[0]["split_id"]) is int
    assert rows[1]["split_id"] is None
    assert rows[0]["amount_cents_display"] == "-84.50 NZD"
    assert rows[1]["row_key"] == "key-500"
    json.dumps(rows, allow_nan=False)


def test_frame_to_row_data_of_an_empty_frame_is_empty() -> None:
    """Check: frame to row data of an empty frame is empty."""
    frame = pd.DataFrame({"amount_cents": [], "currency": []})

    assert frame_to_row_data(frame, [], lambda row: "x") == []


def test_transaction_rows_keys_pieces_and_money_text() -> None:
    """Check: transaction rows keys pieces and money text."""
    frame = _transaction_frame(
        [
            {
                "transaction_id": 7,
                "amount_cents": -8450,
                "original_amount_cents": -8450,
            },
            {
                "transaction_id": 9,
                "split_id": 3,
                "piece_number": 1,
                "piece_count": 2,
                "amount_cents": -5000,
                "original_amount_cents": -12000,
            },
        ]
    )
    frame = frame.astype(
        {
            "transaction_id": "int64",
            "split_id": "Int64",
            "piece_number": "Int64",
            "piece_count": "Int64",
            "amount_cents": "int64",
            "original_amount_cents": "int64",
        }
    )

    rows = transaction_rows(frame, TWO)

    assert [row["row_key"] for row in rows] == ["7", "9-3"]
    assert rows[0]["piece_label"] == ""
    assert rows[1]["piece_label"] == "piece 1 of 2 of -120.00 NZD"
    assert rows[0]["amount_cents_display"] == "-84.50 NZD"


@pytest.mark.parametrize("year", [2025, 2026])
@pytest.mark.parametrize("person", ["everyone", "p1", "p2"])
def test_grid_rows_agree_with_the_queries(
    sample_connection: sqlite3.Connection, year: int, person: str
) -> None:
    """Check: grid rows agree with the queries."""
    frame = queries.get_transactions(
        sample_connection, queries.Filters.for_year(year, person)
    )

    rows = transaction_rows(frame, TWO)

    assert len(rows) == len(frame)
    for row, (_, source) in zip(rows, frame.iterrows(), strict=True):
        split_id = None if pd.isna(source["split_id"]) else int(source["split_id"])
        assert row["transaction_id"] == source["transaction_id"]
        assert row["split_id"] == split_id
        assert row["amount_cents"] == source["amount_cents"]
        expected = format_money(int(source["amount_cents"]), source["currency"])
        assert row["amount_cents_display"] == expected


def test_split_receipt_shows_as_pieces_only(
    sample_connection: sqlite3.Connection,
) -> None:
    """Check: split receipt shows as pieces only."""
    split_parents = {
        row[0]
        for row in sample_connection.execute(
            "SELECT DISTINCT parent_transaction_id FROM transaction_splits"
        )
    }
    assert split_parents

    for year in (2025, 2026):
        frame = queries.get_transactions(
            sample_connection, queries.Filters.for_year(year)
        )
        for row in transaction_rows(frame, TWO):
            if row["transaction_id"] in split_parents:
                assert row["split_id"] is not None
                assert row["piece_label"].startswith("piece ")


@pytest.mark.stopwatch
def test_update_is_fast_with_ten_thousand_rows(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: update is fast with ten thousand rows."""
    with db.write_transaction(connection):
        for number in range(SPEED_TEST_ROW_COUNT):
            records.add_transaction(
                connection,
                account_id,
                datetime.date(2024 + number % 3, 1 + number % 12, 1 + number % 28),
                -(100 + number),
                "NZD",
                f"Test Shop {number % 50}",
            )
    filters = queries.Filters.for_year(2025)

    started = time.perf_counter()
    frame = queries.get_transactions(connection, filters)
    rows = transaction_rows(frame, TWO)
    spending = queries.get_spending_by_category(connection, filters)
    assert not spending.empty
    elapsed = time.perf_counter() - started

    assert len(rows) > 3000
    assert len(spending) >= 1
    assert elapsed < MAX_UPDATE_SECONDS


def _change(column: str, old_value: str | None, new_value: str) -> dict:
    """Build one `cellValueChanged` entry exactly as dash-ag-grid sends it.

    The new value is under `value`, as the browser really sends it, not under
    `newValue` as dash-ag-grid's documentation says.
    """
    return {
        "rowIndex": 0,
        "rowId": "7",
        "colId": column,
        "oldValue": old_value,
        "value": new_value,
        "timestamp": 1700000000000,
        "data": {
            "row_key": "7",
            "transaction_id": 7,
            "split_id": None,
            "category": "eating out" if column == "category" else "groceries",
            "notes": "new note" if column == "notes" else None,
        },
    }


@pytest.mark.parametrize(
    ("column", "old_value"), [("category", "groceries"), ("notes", None)]
)
def test_revert_row_puts_the_old_value_back(column: str, old_value: str | None) -> None:
    """Check: revert row puts the old value back."""
    change = _change(column, old_value, "something new")
    original = json.loads(json.dumps(change))

    reverted = revert_row(change)

    assert reverted[column] == old_value
    for field, value in change["data"].items():
        if field != column:
            assert reverted[field] == value
    assert change == original


def test_edited_value_reads_the_key_the_browser_sends() -> None:
    """Check: the new value is read from `value`, the key the grid really sends."""
    change = _change("notes", None, "something new")

    assert "newValue" not in change
    assert edited_value(change) == "something new"


def test_edited_value_falls_back_to_the_documented_key() -> None:
    """Check: an event holding only `newValue` (the documented key) still works."""
    change = _change("notes", None, "unused")
    del change["value"]
    change["newValue"] = "from the docs"

    assert edited_value(change) == "from the docs"


def test_edited_value_keeps_a_cleared_cell_as_none() -> None:
    """Check: a cell emptied to None gives None, not the fallback key's error."""
    change = _change("notes", "old note", "unused")
    change["value"] = None

    assert edited_value(change) is None


def test_grids_use_the_built_in_theme_not_the_missing_stylesheet() -> None:
    """Check: grids ask for AG Grid's built-in Quartz theme.

    `"legacy"` needs a stylesheet the app never loads, which left every grid
    with no styles and cell editors that could not be used.
    """
    grid = build_grid("test-grid", [text_column("notes", "Notes")], "No rows")

    assert grid.dashGridOptions["theme"] == "themeQuartz"
    assert theme.GRID_THEME_OPTION != "legacy"


def test_no_rows_message_is_sent_as_plain_locale_text() -> None:
    """Check: the no-rows message goes in `localeText`, not the HTML template.

    `overlayNoRowsTemplate` wants HTML. Given plain text, the grid logged an
    error and showed its own "No Rows To Show" instead of our message.
    """
    grid = build_grid("test-grid", [], "No transactions for these filters.")

    assert grid.dashGridOptions["localeText"] == {
        "noRowsToShow": "No transactions for these filters."
    }
    assert "overlayNoRowsTemplate" not in grid.dashGridOptions


# --- Select columns, row selection, and the new labels ------------------------


def test_select_column_uses_the_built_in_drop_down() -> None:
    """Check: select_column offers its choices in AG Grid's own editor."""
    column = select_column("money_in_kind", "In as", ["a", "b"])
    assert column["cellEditor"] == "agSelectCellEditor"
    assert column["cellEditorParams"]["values"] == ["a", "b"]
    assert column["editable"] is True


def test_select_column_can_be_editable_for_some_rows_only() -> None:
    """Check: an editable expression becomes an AG Grid function string."""
    column = select_column(
        "money_in_kind", "In as", ["a"], "params.data.amount_cents > 0"
    )
    assert column["editable"] == {"function": "params.data.amount_cents > 0"}


def test_row_selection_is_off_unless_asked_for() -> None:
    """Check: build_grid turns on single-row selection only when asked."""
    plain = build_grid("g1", [], "none")
    selectable = build_grid("g2", [], "none", row_selection=True)
    assert "rowSelection" not in plain.dashGridOptions
    assert selectable.dashGridOptions["rowSelection"]["mode"] == "singleRow"


def test_category_label_says_where_the_category_came_from() -> None:
    """Check: hand, rule, transfer (both ways), and none give their labels."""
    assert category_label({"category_source": "hand"}) == "hand"
    rule_row = {"category_source": "rule", "rule_pattern": "WOOLWORTHS"}
    assert category_label(rule_row) == "rule: WOOLWORTHS"
    detected = {"category_source": "transfer", "transfer_made_by": "detected"}
    assert category_label(detected) == "transfer: found automatically"
    chosen = {"category_source": "transfer", "transfer_made_by": "user"}
    assert category_label(chosen) == "transfer: chosen"
    assert category_label({"category_source": "none"}) == ""


def test_category_label_for_a_remembered_row() -> None:
    """Check: shop memory says `remembered`."""
    assert category_label({"category_source": "remembered"}) == "remembered"


def test_category_label_for_a_monthly_charge() -> None:
    """Check: a monthly charge says so, and names the rule when one decided."""
    plain = {"category_source": "monthly", "rule_pattern": None}
    assert category_label(plain) == "monthly charge"
    named = {"category_source": "monthly", "rule_pattern": "SAMPLE MOBILE"}
    assert category_label(named) == "monthly charge · rule: SAMPLE MOBILE"


def test_transfer_label_names_the_partner_row() -> None:
    """Check: the label has the partner's date, account, and who paired them."""
    row = {
        "transfer_made_by": "detected",
        "partner_txn_date": "2025-01-25",
        "partner_account_name": "K Card",
    }
    assert transfer_label(row) == "2025-01-25 \u00b7 K Card (found automatically)"
    assert transfer_label({**row, "transfer_made_by": "user"}).endswith("(chosen)")
    assert transfer_label({"transfer_made_by": None}) == ""
    # A hand 'transfer' mark inside a detected pair still shows the note.
    hand_row = {**row, "category_source": "hand"}
    assert transfer_label(hand_row).endswith("(found automatically)")


def test_transaction_rows_add_both_labels() -> None:
    """Check: transaction_rows fills category_label and transfer_label."""
    frame = _transaction_frame(
        [
            {
                "transaction_id": 1,
                "amount_cents": -100,
                "category_source": "rule",
                "rule_pattern": "CAFE",
            }
        ]
    )
    row = transaction_rows(frame, TWO)[0]
    assert row["category_label"] == "rule: CAFE"
    assert row["transfer_label"] == ""


# --- Reporting currency in the grid ---------------------------------------------


def test_money_column_remembers_its_currency_field() -> None:
    """Check: each money column formats with its own currency field."""
    default = money_column("amount_cents", "Original")
    assert default["_currency_field"] == "currency"
    converted = money_column(
        "reporting_amount_cents", "Amount", currency_field="reporting_currency"
    )
    assert converted["_currency_field"] == "reporting_currency"


def test_each_money_column_uses_its_own_currency_and_no_rate_shows() -> None:
    """Check: Amount shows the reporting currency; a missing amount is 'no rate'."""
    columns = [
        money_column("reporting_amount_cents", "Amount", "reporting_currency"),
        money_column("amount_cents", "Original"),
    ]
    frame = pd.DataFrame(
        {
            "reporting_amount_cents": pd.Series([-6000, pd.NA], dtype="Int64"),
            "amount_cents": pd.Series([-10000, -500], dtype="int64"),
            "currency": ["NZD", "NZD"],
            "reporting_currency": ["USD", "USD"],
        }
    )
    rows = frame_to_row_data(frame, columns, lambda row: "x")
    assert rows[0]["reporting_amount_cents_display"] == format_money(-6000, "USD")
    assert rows[0]["amount_cents_display"] == format_money(-10000, "NZD")
    assert rows[1]["reporting_amount_cents_display"] == NO_RATE_TEXT == "no rate"
    assert rows[1]["amount_cents_display"] == format_money(-500, "NZD")


def test_left_out_message_wording() -> None:
    """Check: the sentence is plain and uses the right singular or plural."""
    assert left_out_message(2, "USD") == (
        "2 rows could not be converted to USD (no exchange rate) "
        "and are left out of these totals."
    )
    assert left_out_message(1, "NZD") == (
        "1 row could not be converted to NZD (no exchange rate) "
        "and is left out of these totals."
    )
    assert left_out_message(0, "USD") == ""


def test_chosen_money_in_kind() -> None:
    """Check: 'account default' clears; anything else passes through."""
    assert chosen_money_in_kind("account default") is None
    assert chosen_money_in_kind("refund") == "refund"
    assert chosen_money_in_kind("nonsense") == "nonsense"


# --- Break up and the clickable cells -------------------------------------------


def test_action_column_is_a_read_only_link_look() -> None:
    """Check: an action column uses the theme's link class and cannot be edited."""
    column = action_column("break_up_label", "Break up")

    assert column["cellClass"] == theme.ACTION_CELL_CLASS
    assert column["editable"] is False


def whole_row(**values: object) -> dict:
    """Helper: a plain whole-row dict with the fields the labels read."""
    row = {
        "split_id": None,
        "piece_number": None,
        "piece_count": None,
        "amount_cents": -14237,
        "original_amount_cents": -14237,
        "currency": "NZD",
        "has_split_history": 0,
    }
    row.update(values)
    return row


def test_break_up_label_by_kind_of_row() -> None:
    """Check: Break up on a whole row, Edit split on a piece, blank on 0.00."""
    assert break_up_label(whole_row()) == "Break up"
    assert break_up_label(whole_row(split_id=4)) == "Edit split"
    assert break_up_label(whole_row(amount_cents=0)) == ""


def test_piece_label_keeps_the_piece_text_and_marks_old_splits() -> None:
    """Check: piece text on pieces, "was split before" on an undone row."""
    piece = whole_row(split_id=4, piece_number=1, piece_count=3)
    assert piece_label(piece) == "piece 1 of 3 of -142.37 NZD"
    assert piece_label(whole_row(has_split_history=1)) == "was split before"
    assert piece_label(whole_row()) == ""


def test_row_from_key_reverses_the_row_key() -> None:
    """Check: the grid's row ID gives back the transaction and piece."""
    assert row_from_key("7") == (7, None)
    assert row_from_key("9-3") == (9, 3)
    with pytest.raises(ValueError):
        row_from_key("not a key")


def test_clicked_row_only_answers_for_filled_action_cells() -> None:
    """Check: the right column with a label counts; anything else does not."""
    columns = ("break_up_label", "piece_label")
    click = {"colId": "break_up_label", "rowId": "9-3", "value": "Edit split"}
    assert clicked_row(click, columns) == (9, 3)
    assert clicked_row({**click, "value": ""}, columns) is None
    assert clicked_row({**click, "colId": "description"}, columns) is None
    assert clicked_row({**click, "colId": "description"}) == (9, 3)
    assert clicked_row(None, columns) is None


@pytest.mark.parametrize(
    ("count", "expected_words"),
    [
        (0, None),
        (1, "1 split receipt no longer adds"),
        (2, "2 split receipts no longer"),
    ],
)
def test_integrity_message(count: int, expected_words: str | None) -> None:
    """Check: no message when fine; the count and plural otherwise."""
    message = integrity_message(count)
    if expected_words is None:
        assert message == ""
    else:
        assert expected_words.split(" no ")[0] in message


def test_build_grid_passes_row_class_rules_through() -> None:
    """Check: rowClassRules reach the grid options."""
    rules = {theme.LINKED_RESULT_CLASS: "params.data.linked_item_name != null"}
    grid_component = build_grid(
        "g", [text_column("a", "A")], "none", row_class_rules=rules
    )
    assert grid_component.dashGridOptions["rowClassRules"] == rules
    assert "rowClassRules" not in build_grid("h", [], "none").dashGridOptions


def test_manual_only_editing_uses_a_row_expression() -> None:
    """Check: date, amount, and description are editable on manual rows only."""
    by_field = {column["field"]: column for column in transaction_grid_columns([])}
    # A marked brokerage row stands in the list too, and is never typed into.
    expression = {
        "function": "params.data.source != 'brokerage'"
        " && (params.data.source == 'manual')"
    }
    for field in ("txn_date", "amount_cents", "description"):
        assert by_field[field]["editable"] == expression
    # The money editor starts from the text shown, not the whole-cents number.
    assert by_field["amount_cents"]["cellEditor"] == "agTextCellEditor"
    assert by_field["amount_cents"]["cellEditorParams"] == {"useFormatter": True}


def test_column_helpers_take_an_editable_expression() -> None:
    """Check: editable_text_column and money_column accept the expression."""
    text = editable_text_column("a", "A", "params.data.x == 1")
    money = money_column("b", "B", editable_expression="params.data.x == 1")
    assert text["editable"] == {"function": "params.data.x == 1"}
    assert money["editable"] == {"function": "params.data.x == 1"}
    assert editable_text_column("a", "A")["editable"] is True
    assert "editable" not in money_column("b", "B")


def test_a_missing_funded_by_reaches_the_grid_as_blank() -> None:
    """Check: a row with no funded_by shows an empty cell, not 'None' or NaN."""
    frame = _transaction_frame(
        [{"transaction_id": 1, "amount_cents": -500, "funded_by": None}]
    )

    rows = transaction_rows(frame, TWO)

    assert rows[0]["funded_by"] in ("", None)


# --- The Map's columns ------------------------------------------------------------


def test_checkbox_column_is_editable_and_boolean() -> None:
    """Check: checkbox_column asks AG Grid for its tick box editor."""
    column = checkbox_column("flag", "Flag")
    assert column["editable"] is True
    assert column["cellDataType"] == "boolean"
    assert column["cellEditor"] == "agCheckboxCellEditor"


def _expected_height(shown_rows: int) -> str:
    """Write the Items height rule out longhand, from the theme constants."""
    pixels = (
        2 * theme.GRID_HEADER_HEIGHT_PX
        + shown_rows * theme.GRID_ROW_HEIGHT_PX
        + theme.GRID_BORDER_PX
    )
    return f"{pixels}px"


def test_grid_height_for_no_rows_keeps_room_for_the_message() -> None:
    """Check: an empty list is a short box with room for "No items yet"."""
    assert grid_height_for_rows(0, 6) == _expected_height(theme.GRID_EMPTY_ROW_SPACE)


def test_grid_height_grows_one_row_at_a_time_up_to_the_limit() -> None:
    """Check: 1 row, and exactly the limit, fit their rows."""
    assert grid_height_for_rows(1, 6) == _expected_height(1)
    assert grid_height_for_rows(6, 6) == _expected_height(6)


def test_grid_height_stops_growing_past_the_limit() -> None:
    """Check: one past the limit is the same height as the limit."""
    assert grid_height_for_rows(7, 6) == grid_height_for_rows(6, 6)
    assert grid_height_for_rows(500, 6) == grid_height_for_rows(6, 6)


def test_grid_height_refuses_impossible_numbers() -> None:
    """Check: a negative count or a limit under 1 is a programming mistake."""
    with pytest.raises(ValueError):
        grid_height_for_rows(-1, 6)
    with pytest.raises(ValueError):
        grid_height_for_rows(3, 0)


def test_fixed_row_sizes_set_the_three_sizes_and_default_does_not() -> None:
    """Check: only `fixed_row_sizes=True` adds row, header and filter heights."""
    fixed = build_grid("g", [], "none", fixed_row_sizes=True)
    options = fixed.dashGridOptions
    assert options["rowHeight"] == theme.GRID_ROW_HEIGHT_PX
    assert options["headerHeight"] == theme.GRID_HEADER_HEIGHT_PX
    assert options["floatingFiltersHeight"] == theme.GRID_HEADER_HEIGHT_PX

    default = build_grid("g", [], "none").dashGridOptions
    for name in ("rowHeight", "headerHeight", "floatingFiltersHeight"):
        assert name not in default


# --- The Show choice and its address ----------------------------------------


@pytest.mark.parametrize("known", ["all", "money-out", "money-in"])
def test_show_from_address_keeps_the_three_known_words(known: str) -> None:
    """Check: a known `?show=` word is used as it is."""
    assert show_from_address(known) == known


@pytest.mark.parametrize("unknown", [None, "", "income", "MONEY-IN"])
def test_show_from_address_turns_anything_else_into_all(unknown: str | None) -> None:
    """Check: a missing or mistyped `?show=` value falls back to All."""
    assert show_from_address(unknown) == "all"


# --- Money in: greying, the note, reloads, and the total line ------------------


@pytest.mark.parametrize("show", ["all", "money-out", "money-in"])
def test_reload_after_edit_always_reloads_for_the_old_fields(show: str) -> None:
    """Check: every old reload field still reloads, whatever Show is."""
    for field in RELOAD_AFTER_EDIT:
        assert reload_after_edit(field, show) is True


def test_reload_after_edit_for_category_and_in_as() -> None:
    """Check: a category edit reloads on Money in/out only; "In as" never does."""
    assert reload_after_edit("category", "all") is False
    assert reload_after_edit("category", "money-in") is True
    assert reload_after_edit("category", "money-out") is True
    for show in ("all", "money-out", "money-in"):
        assert reload_after_edit("money_in_kind", show) is False


def test_income_note_only_for_a_refund_on_money_in() -> None:
    """Check: only a refund row on Money in says it is not counted as income."""
    refund = {"amount_cents": 500, "money_in_kind": "refund"}
    income = {"amount_cents": 500, "money_in_kind": "income"}
    spending = {"amount_cents": -500, "money_in_kind": None}
    assert income_note(refund, "money-in") == "not counted as income"
    assert income_note(income, "money-in") == ""
    assert income_note(refund, "all") == ""
    assert income_note(refund, "money-out") == ""
    assert income_note(spending, "money-in") == ""


def _summary(**changes: object) -> queries.MoneyInSummary:
    """Helper: a MoneyInSummary with 61,920.00 USD unless changed."""
    values = {
        "currency": "USD",
        "income_cents": 6_192_000,
        "money_in_rows": 16,
        "rows_left_out": 0,
    }
    values.update(changes)
    return queries.MoneyInSummary(**values)


def test_money_in_line_with_rows() -> None:
    """Check: the exact total sentence, with and without the left-out note."""
    expected = (
        "Income: 61,920.00 USD. Income rows only; refunds and transfers are not "
        "counted. The grid's column filters do not change this total."
    )
    assert money_in_line(_summary(), has_search=False) == expected
    with_left_out = money_in_line(_summary(rows_left_out=2), has_search=False)
    assert with_left_out.startswith(expected + " ")
    assert "2 rows could not be converted to USD" in with_left_out


def test_money_in_line_with_no_rows() -> None:
    """Check: an empty list gives one of the two plain messages."""
    empty = _summary(money_in_rows=0, income_cents=0)
    assert money_in_line(empty, has_search=False) == NO_MONEY_IN_MESSAGE
    assert money_in_line(empty, has_search=True) == NO_MONEY_IN_SEARCH_MESSAGE


def test_transaction_rows_add_the_note_and_display_words() -> None:
    """Check: Money in rows get `income_note` and `money_in_kind_display`."""
    frame = _transaction_frame(
        [
            {"transaction_id": 1, "amount_cents": 500, "money_in_kind": "refund"},
            {"transaction_id": 2, "amount_cents": 900, "money_in_kind": "income"},
            {"transaction_id": 3, "amount_cents": -300, "money_in_kind": None},
        ]
    )
    refund, income, spending = transaction_rows(frame, show="money-in", household=TWO)
    assert refund["income_note"] == "not counted as income"
    assert refund["money_in_kind_display"] == "refund (not counted as income)"
    assert income["income_note"] == ""
    assert income["money_in_kind_display"] == "income"
    assert spending["money_in_kind_display"] == ""

    plain_refund = transaction_rows(frame, show="all", household=TWO)[0]
    assert plain_refund["money_in_kind_display"] == "refund"
    assert plain_refund["income_note"] == ""


def test_in_as_column_uses_the_row_safe_formatter() -> None:
    """Check: the formatter copes with no row, and the editor keeps its choices."""
    column = next(
        column
        for column in transaction_grid_columns([])
        if column["field"] == "money_in_kind"
    )
    assert column["valueFormatter"] == {"function": IN_AS_FORMATTER}
    assert IN_AS_FORMATTER == (
        "params.data ? params.data.money_in_kind_display : params.value"
    )
    assert column["cellEditorParams"]["values"] == IN_AS_CHOICES


def test_bank_fields_are_manual_only_and_account_is_read_only() -> None:
    """Check: Date/Original/Description edit on manual rows; Account never."""
    columns = {column["field"]: column for column in transaction_grid_columns([])}
    for field in ("txn_date", "description"):
        assert "manual" in str(columns[field]["editable"])
    assert not columns["account_name"].get("editable")


@pytest.mark.parametrize("show", ["all", "money-out", "money-in"])
def test_reload_after_edit_in_a_narrowed_view(show: str) -> None:
    """Check: a narrowed list reloads on a category or "In as" edit, any Show."""
    assert reload_after_edit("category", show, narrowed=True) is True
    assert reload_after_edit("money_in_kind", show, narrowed=True) is True
    for field in RELOAD_AFTER_EDIT:
        assert reload_after_edit(field, show, narrowed=True) is True


def test_reload_after_edit_unnarrowed_is_unchanged() -> None:
    """Check: with `narrowed=False` every old answer stays the same."""
    assert reload_after_edit("category", "all", narrowed=False) is False
    assert reload_after_edit("money_in_kind", "money-in", narrowed=False) is False
    assert reload_after_edit("notes", "all", narrowed=True) is False


# --- Group column, Category drop-down and Group filter ---------------------------


def test_group_options_start_with_all_groups() -> None:
    """Check: All groups first, then each group, then the built-in groups."""
    from app.components.transactions_grid import group_options

    options = group_options(["Food", "Housing"], ["Uncategorized"])
    assert [option["label"] for option in options] == [
        "All groups",
        "Food",
        "Housing",
        "Uncategorized",
    ]
    assert options[0]["value"] == ALL_GROUPS_VALUE


def test_group_from_choice() -> None:
    """Check: empty or missing means all groups (None); a name stays a name."""
    from app.components.transactions_grid import group_from_choice

    assert group_from_choice("") is None
    assert group_from_choice(ALL_GROUPS_VALUE) is None
    assert group_from_choice(None) is None
    assert group_from_choice("Food") == "Food"


def test_category_label_for_a_category_claude_settled() -> None:
    """Check: a row Claude settled says `Claude` in the category-from column."""
    assert category_label({"category_source": "claude"}) == "Claude"


# --- "+1" after a category with extras --------------------------------------------


def test_a_category_cell_keeps_the_plain_name_beside_its_extras() -> None:
    """Check: the number and its words are extra fields; the value is untouched."""
    with_two = {"category": "food", "extra_categories": '["gifts", "Books, old"]'}
    without = {"category": "food", "extra_categories": "[]"}
    for row in (with_two, without):
        grid.fill_extras(row)
        assert row["category"] == "food"

    assert (with_two["extras_count"], with_two["extras_note"]) == (
        2,
        "Also: gifts, Books, old",
    )
    assert (without["extras_count"], without["extras_note"]) == (0, "")


def test_only_a_grid_that_draws_extras_redraws_its_cells() -> None:
    """Check: the drawing functions exist in the assets; other grids are as before."""
    column = grid.with_extras(grid.category_column("category", "Category", ["food"]))
    assert column["cellRenderer"] == grid.EXTRAS_RENDERER
    assert grid.build_grid("a", [column], "None").eventListeners == {
        "rowDataUpdated": ["redrawCategoryCells(params)"]
    }
    plain = grid.build_grid("b", [grid.text_column("x", "X")], "None")
    assert not plain.eventListeners

    script = Path("app/assets/category_extras.js").read_text(encoding="utf-8")
    assert f"dashAgGridComponentFunctions.{grid.EXTRAS_RENDERER} =" in script
    assert "dashAgGridFunctions.redrawCategoryCells =" in script


# --- The new list and the opened row ---------------------------------------------

LIST_HEADERS = ["Description", "Amount", "Date", "Category", "Account"]
WIDE_HEADERS = ["Group", "Paid by", "Place", "Item", "Note"]


def _columns(places: list[str] | None = None) -> dict[str, dict]:
    """Helper: the Transactions columns by their column ID."""
    return {
        column.get("colId", column["field"]): column
        for column in transaction_grid_columns(
            places or [], ["food", "rent"], TWO.person_ids
        )
    }


def test_the_list_shows_five_columns_and_the_arrow() -> None:
    """Check: the columns that show from the start, in order."""
    shown = [
        column["headerName"]
        for column in transaction_grid_columns([])
        if not column.get("hide")
    ]
    assert shown == [*LIST_HEADERS, ""]


def test_the_wider_columns_are_hidden_and_in_joining_order() -> None:
    """Check: Group, Paid by, Place, Item, Note."""
    headers = [c["headerName"] for c in transaction_grid_columns([])]
    assert headers[5:10] == WIDE_HEADERS
    assert all(c["hide"] for c in transaction_grid_columns([])[5:12])


def test_every_editable_field_is_still_a_column() -> None:
    """Check: a choice in the opened row goes through the cell's own save path."""
    editable = {name for name, column in _columns().items() if column.get("editable")}
    assert editable == {
        "description",
        "amount_cents",
        "txn_date",
        "category",
        "notes",
        "paid_by",
        "funded_by",
        "for_people",
        "gift_people",
        "money_in_kind",
        "place_choice",
    }


def test_amount_is_the_rows_own_and_sorts_by_the_converted_value() -> None:
    """Check: the filter still reads the number shown."""
    amount = _columns()["amount_cents"]
    assert amount["headerName"] == "Amount"
    assert amount["comparator"] == {"function": "byConverted"}
    assert amount["filter"] == grid.MONEY_FILTER
    assert "reporting_amount_cents" not in _columns()


def test_category_stays_a_drop_down_and_group_is_read_only() -> None:
    """Check: Category offers the list; Group is never edited."""
    category = _columns()["category"]
    assert category["cellEditorParams"]["values"] == ["food", "rent", "+ add another"]
    assert not _columns()["category_group"].get("editable")


def test_people_columns_show_names_and_store_codes() -> None:
    """Check: the choices stay p1 and p2; the words are names."""
    expected = {"paid_by": ["p1", "p2"], "funded_by": ["", "p1", "p2"]}
    for field, choices in expected.items():
        column = _columns()[field]
        assert column["cellEditorParams"]["values"] == choices
        assert column["valueFormatter"] == {"function": "personName(params)"}
        assert "personName" in column["filterValueGetter"]["function"]


def test_place_choices_begin_with_no_location_and_from_your_stays() -> None:
    """Check: then every place."""
    place = _columns(["Auckland", "Lima"])["place_choice"]
    assert place["cellEditorParams"]["values"] == [
        "No location",
        "From your stays",
        "Auckland",
        "Lima",
    ]


def _one_row(**changes: object) -> dict:
    """Helper: the grid row of one invented purchase with some fields changed."""
    record = {
        "transaction_id": 1,
        "amount_cents": -500,
        "reporting_amount_cents": -500,
        "reporting_currency": "NZD",
        "omit_from_map": 0,
        "has_split_history": 0,
        "money_in_kind": None,
    }
    record.update(changes)
    return transaction_rows(_transaction_frame([record]), TWO)[0]


def _lines(row: dict) -> list[str]:
    """Helper: the line names on a row, without the ones the browser decides.

    "Delete" ends every row (see `test_app_deleted.py`), so it is left out here too.
    """
    skipped = {"full_text", "account", "date", "delete"}
    return [n for n in row["opened_lines"].split(",") if n not in skipped]


DETAILS = ["note", "group", "paid_by", "funded_by"]


def test_lines_of_a_purchase() -> None:
    """Check: an ordinary expense."""
    assert _lines(_one_row()) == [*DETAILS, "place", "item", "break_up"]


def test_lines_of_a_refund_and_of_income() -> None:
    """Check: money in has "Counts as"; a refund has no Item line."""
    refund = _one_row(amount_cents=500, money_in_kind="refund")
    income = _one_row(amount_cents=500, money_in_kind="income")
    assert _lines(refund) == [*DETAILS, "counts_as", "place", "refund", "break_up"]
    assert refund["refund_line"] == "Link to Purchase"
    assert _lines(income) == [*DETAILS, "counts_as", "place", "item", "break_up"]
    assert income["item_line"] == "Link to Purchase"


def test_lines_of_a_linked_refund_and_one_on_hold() -> None:
    """Check: it follows its purchase, and the refund line names it."""
    linked = {
        "amount_cents": 500,
        "money_in_kind": "refund",
        "refund_link_id": 3,
        "refund_link_on_hold": 0,
        "purchase_txn_date": "2026-03-12",
    }
    row = _one_row(**linked)
    held = _one_row(**{**linked, "refund_link_on_hold": 1})
    assert row["follows_purchase"] is True
    assert row["refund_line"] == "Refund of 2026-03-12"
    assert held["refund_line"] == "Refund of 2026-03-12 (on hold)"
    assert "item" not in _lines(row)
    in_item = _one_row(**linked, item_name="Van", item_role="purchase")
    assert "item" in _lines(in_item)


def test_lines_of_a_refunded_purchase_in_an_item() -> None:
    """Check: the item no longer hides the refund."""
    row = _one_row(
        refund_count=1,
        latest_refund_date="2026-04-02",
        item_name="Van",
        item_role="cost",
    )
    assert (row["refund_line"], row["item_line"]) == (
        "Refunded 2026-04-02",
        "Van · cost",
    )
    assert row["item_text"] == "Van · cost"
    assert _one_row(refund_count=2)["refund_line"] == "2 refunds"


def test_lines_of_a_transfer() -> None:
    """Check: no Place and nobody paid; the partner is under Connect."""
    row = _one_row(
        category="transfer",
        transfer_made_by="user",
        partner_txn_date="2026-03-02",
        partner_account_name="K Card",
    )
    lines = _lines(row)
    assert not {"paid_by", "funded_by", "place", "counts_as"} & set(lines)
    assert lines[-1] == "transfer"


def test_lines_of_a_piece_an_undone_break_up_and_zero() -> None:
    """Check: the Break up line of each kind of row."""
    piece = _one_row(
        split_id=4, piece_number=1, piece_count=2, original_amount_cents=-12000
    )
    assert piece["break_up_label"] == "Edit split"
    assert piece["piece_mark"] == "piece 1 of 2"
    assert piece["piece_label"] == "piece 1 of 2 of -120.00 NZD"
    undone = _one_row(has_split_history=1)
    assert undone["piece_label"] == "was split before"
    assert "break_up" not in _lines(_one_row(amount_cents=0))


def test_lines_of_another_currency_with_and_without_a_rate() -> None:
    """Check: the converted amount, or the words that say there is none."""
    converted = _one_row(reporting_currency="USD", reporting_amount_cents=-540)
    missing = _one_row(reporting_currency="USD", reporting_amount_cents=None)
    assert converted["converted_text"] == "-5.40 USD"
    assert converted["converted_cents"] == -540
    assert missing["converted_text"] == "no exchange rate"
    assert missing["converted_cents"] is None
    assert "converted" in _lines(missing)
    assert "converted" not in _lines(_one_row())


def test_no_location_and_the_words_beside_place() -> None:
    """Check: what Place shows, and what stands beside it."""
    off = _one_row(omit_from_map=1, place_name="Lima", place_source="stay")
    stay = _one_row(place_name="Lima", place_source="stay")
    corrected = _one_row(place_name="Lima", place_source="correction")
    nowhere = _one_row()
    assert (off["place_choice"], off["place_from"]) == ("No location", "")
    assert (stay["place_choice"], stay["place_from"]) == ("Lima", "from your stay")
    assert corrected["place_from"] == "corrected"
    assert (nowhere["place_choice"], nowhere["place_from"]) == (
        "",
        "no stay on this date",
    )
    json.dumps([off, stay, corrected, nowhere], allow_nan=False)


def test_likely_refund_marks_the_row() -> None:
    """Check: "Refund?" shows exactly with a likely purchase."""
    frame = _transaction_frame(
        [
            {
                "transaction_id": 1,
                "amount_cents": 500,
                "money_in_kind": "refund",
                "reporting_currency": "NZD",
                "omit_from_map": 0,
            }
        ]
    )
    likely = {(1, None): Suggestion((9, None), "2026-02-01", "same_amount")}
    marked = transaction_rows(frame, suggestions=likely, household=TWO)[0]
    assert marked["likely_refund"] is True
    assert marked["refund_line"] == "Refund of 2026-02-01?"
    assert transaction_rows(frame, TWO)[0]["likely_refund"] is False


def test_lines_for_needs_no_database() -> None:
    """Check: the rule works on a plain dict."""
    row = {
        "category": "food",
        "amount_cents": -1,
        "currency": "NZD",
        "reporting_currency": "NZD",
        "category_label": "hand",
        "refund_line": "",
        "item_line": "",
        "break_up_label": "",
        "piece_label": "",
        "transfer_label": "",
    }
    assert "category_from" in lines_for(row)


# Every column the table once had, and where its value is now.
# "list" is a column, anything else is a line of the opened row; None was removed.
TODAYS_COLUMNS = {
    "Date": "list",
    "Account": "list",
    "Amount": "converted",
    "Original": "list",
    "Description": "list",
    "Category": "list",
    "Group": "group",
    "Category from": "category_from",
    "In as": "counts_as",
    "Transfer with": "transfer",
    "Notes": "note",
    "Shared or personal": None,
    "Paid by": "paid_by",
    "Funded by": "funded_by",
    "Place": "place",
    "Place from": "place",
    "Omit from Heatmap": "place",
    "Omit link": None,
    "Break up": "break_up",
    "Piece": "break_up",
    "Item": "item",
}


def test_each_of_todays_columns_has_its_place() -> None:
    """Check: nothing was lost on the way."""
    script = Path("app/assets/transactions_list.js").read_text(encoding="utf-8")
    assert len(TODAYS_COLUMNS) == 21
    for header, place in TODAYS_COLUMNS.items():
        if place == "list":
            continue
        if place is not None:
            assert f"    {place}: [" in script, header
    removed = {h for h, place in TODAYS_COLUMNS.items() if place is None}
    assert removed == {"Omit link", "Shared or personal"}


def test_every_edit_of_the_opened_row_names_a_column() -> None:
    """Check: `setDataValue` only reaches a field that is a column."""
    script = Path("app/assets/transactions_list.js").read_text(encoding="utf-8")
    fields = set(re.findall(r'choiceOrText\(props, "[^"]+", "(\w+)"', script))
    fields |= set(re.findall(r'setDataValue\("(\w+)"', script))
    editable = {n for n, c in _columns().items() if c.get("editable")}
    assert fields == {
        "notes",
        "paid_by",
        "funded_by",
        "money_in_kind",
        "place_choice",
        "category",
    }
    assert fields <= editable


def test_the_browser_functions_named_by_python_exist() -> None:
    """Check: every name the columns and the page hand to the browser."""
    script = "".join(
        Path("app/assets", name).read_text(encoding="utf-8")
        for name in ("list_columns.js", "transactions_list.js")
    )
    for name in [
        "byConverted",
        "personName",
        "openRowHeight",
        "openedRowKeys",
        "fitColumns",
        "afterEditing",
        "afterFilter",
        "afterSort",
        "afterRows",
    ]:
        assert f"dashAgGridFunctions.{name} =" in script, name
    for name in ["TransactionDescription", "TransactionArrow"]:
        assert f"dashAgGridComponentFunctions.{name} =" in script, name


def test_build_grid_options_of_the_opening_list() -> None:
    """Check: tick boxes, row height, no resizing, heading filters only."""
    built = build_grid(
        "g",
        [text_column("a", "A")],
        "none",
        tick_all=True,
        row_height="openRowHeight(params)",
        fixed_columns=True,
        heading_filters=True,
        listeners={"sortChanged": ["afterSort(params)"]},
    )
    options = built.dashGridOptions
    assert options["rowSelection"]["selectAll"] == "filtered"
    assert options["rowSelection"]["enableClickSelection"] is False
    assert options["getRowHeight"] == {"function": "openRowHeight(params)"}
    assert options["suppressMenuHide"] is True
    assert built.defaultColDef["floatingFilter"] is False
    assert built.defaultColDef["resizable"] is False
    assert built.eventListeners == {"sortChanged": ["afterSort(params)"]}


def test_other_grids_are_as_before() -> None:
    """Check: without the new options nothing changes."""
    built = build_grid("h", [text_column("a", "A")], "none")
    assert built.defaultColDef == {
        "sortable": True,
        "filter": True,
        "floatingFilter": True,
        "resizable": True,
    }
    for option in ("rowSelection", "getRowHeight", "suppressMenuHide"):
        assert option not in built.dashGridOptions


# --- Quiet buttons ---------------------------------------------------------------

CLOSING_WORDS = ("Cancel", "Close", "No, keep it")


def test_every_cancel_and_close_is_made_quiet() -> None:
    """Check: no window makes its own loud Cancel or Close.

    `window_buttons.quiet_button` is the only maker, so the check is that no
    other file builds a `dbc.Button` with one of these words on it.
    """
    loud = []
    for path in Path("app").rglob("*.py"):
        if path.name == "window_buttons.py":
            continue
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"dbc\.Button\(\s*(\"[^\"]*\")", text):
            if match.group(1).strip('"') in CLOSING_WORDS:
                loud.append((path.name, match.group(1)))
    assert loud == []


def test_a_transfer_shows_no_payer_and_no_place() -> None:
    """Check: the wider columns agree with the opened row of a transfer."""
    row = _one_row(category="transfer", place_name="Lima", place_source="stay")

    assert (row["place_choice"], row["place_from"]) == ("", "")
    place = _columns()["place_choice"]
    assert place["editable"] == {
        "function": "params.data.source != 'brokerage'"
        " && (params.data.category != 'transfer')"
    }
    script = Path("app/assets/transactions_list.js").read_text(encoding="utf-8")
    assert 'params.data.category === "transfer"' in script


def test_a_refund_on_hold_goes_by_its_own_values() -> None:
    """Check: its lines can be edited and it has its item line."""
    held = _one_row(
        amount_cents=500,
        money_in_kind="refund",
        refund_link_id=3,
        refund_link_on_hold=1,
        purchase_txn_date="2026-03-12",
    )

    assert held["follows_purchase"] is False


def test_a_joint_payer_is_shown_in_the_opened_row() -> None:
    """Check: both together have their own words, never one person's name."""
    script = Path("app/assets/transactions_list.js").read_text(encoding="utf-8")

    assert people_names.grid_context(TWO)["names"]["p1+p2"] == "Kira and Lennox"
    assert "disabled: true" in script


def test_the_list_opens_newest_first() -> None:
    """Check: only the Date column sorts from the start, until you choose."""
    sorted_from_the_start = {
        name: column["initialSort"]
        for name, column in _columns().items()
        if "initialSort" in column
    }

    assert sorted_from_the_start == {"txn_date": "desc"}
    assert not any("sort" in column for column in _columns().values())
