"""Tests for the Items page's pure helpers (invented data only)."""

import datetime

from app.components import items_view
from finance import items, places, queries, records

TODAY = datetime.date(2026, 10, 30)


def test_columns_and_what_is_editable() -> None:
    """Check: name, notes, and the estimate are editable; status is a select."""
    editable = [
        column["field"]
        for column in items_view.ITEM_GRID_COLUMNS
        if column.get("editable")
    ]
    assert editable == ["name", "status", "estimate_text", "notes"]
    status = next(c for c in items_view.ITEM_GRID_COLUMNS if c["field"] == "status")
    assert status["cellEditorParams"]["values"] == ["held", "sold"]


def test_estimate_and_flag_text() -> None:
    """Check: estimate as typed; flags in plain words."""
    assert items_view.estimate_text(30000, "NZD") == "300.00 NZD"
    assert items_view.estimate_text(None, None) == ""
    assert items_view.flag_text(False, 0) == ""
    assert items_view.flag_text(True, 0) == "sale before purchase"
    assert items_view.flag_text(False, 1) == "1 row not converted"
    assert items_view.flag_text(True, 2) == (
        "sale before purchase; 2 rows not converted"
    )


def test_item_rows_and_totals_text(connection, make_typed_account) -> None:
    """Check: money text in the reporting currency, empty days, totals line."""
    account = make_typed_account("Checking", "p1", "checking")
    van = items.add_item(
        connection, "Van", estimated_resale_cents=30000, estimated_resale_currency="NZD"
    )
    items.add_item(connection, "Lonely")
    buy = records.add_transaction(
        connection, account, datetime.date(2025, 3, 1), -50000, "USD", "ROW"
    )
    items.link_transaction(connection, buy, van, "purchase")
    summary = queries.get_item_summary(connection, today=TODAY)

    rows = items_view.item_rows(summary)

    by_name = {row["name"]: row for row in rows}
    assert by_name["Van"]["cost_cents_display"] == "500.00 USD"
    assert by_name["Van"]["net_cents_display"] == "-500.00 USD"
    assert by_name["Van"]["estimate_text"] == "300.00 NZD"
    assert by_name["Van"]["days_held"] == 608
    assert by_name["Lonely"]["days_held"] is None
    assert by_name["Lonely"]["estimate_text"] == ""
    assert items_view.totals_text(queries.get_item_totals(summary)) == (
        "Total cost 500.00 USD · Total proceeds 0.00 USD · Net -500.00 USD"
    )


def test_linked_row_rows_have_an_unlink_cell(connection, make_typed_account) -> None:
    """Check: each linked row offers Unlink and has a unique key."""
    account = make_typed_account("Checking", "p1", "checking")
    van = items.add_item(connection, "Van")
    buy = records.add_transaction(
        connection, account, datetime.date(2025, 3, 1), -50000, "USD", "ROW"
    )
    items.link_transaction(connection, buy, van, "purchase")

    rows = items_view.item_row_rows(queries.get_item_rows(connection, van))

    assert [row["unlink_label"] for row in rows] == ["Unlink"]
    assert rows[0]["row_key"] == str(buy)
    assert rows[0]["amount_cents_display"] == "-500.00 USD"


def test_the_items_grid_has_bought_at_and_sold_at_columns() -> None:
    """Check: two read-only text columns sit after the sale date."""
    fields = [column["field"] for column in items_view.ITEM_GRID_COLUMNS]
    assert "bought_at" in fields
    assert "sold_at" in fields
    assert fields.index("bought_at") > fields.index("last_sale_date")
    for name in ("bought_at", "sold_at"):
        column = next(c for c in items_view.ITEM_GRID_COLUMNS if c["field"] == name)
        assert not column.get("editable")
    headers = {
        column["field"]: column["headerName"] for column in items_view.ITEM_GRID_COLUMNS
    }
    assert headers["bought_at"] == "Bought at"
    assert headers["sold_at"] == "Sold at"


def test_item_rows_carry_the_places(connection, make_typed_account) -> None:
    """Check: the grid rows hold the place names as plain text."""
    account = make_typed_account("Checking", "p1", "checking")
    paris = places.add_place(connection, "Paris", 48.9, 2.3)
    places.add_stay(connection, paris, "p1", datetime.date(2026, 1, 1), None)
    van = items.add_item(connection, "Van")
    buy = records.add_transaction(
        connection, account, datetime.date(2026, 3, 1), -5000, "USD", "TEST BUY"
    )
    items.link_transaction(connection, buy, van, "purchase")

    rows = items_view.item_rows(queries.get_item_summary(connection, today=TODAY))

    assert rows[0]["bought_at"] == "Paris"
    assert rows[0]["sold_at"] == ""
