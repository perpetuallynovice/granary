"""Tests for `finance/map_corrections.py`: place, "No location", category modes.

All data is invented. A "row reference" is `(transaction_id, split_id)`, with
`split_id` None for a whole bank row.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
from conftest import raw_refund_link

from finance import (
    map_corrections,
    places,
    queries,
    records,
    rules,
)
from finance.map_corrections import MapCorrectionError
from finance.splits import SplitPiece, split_transaction

DAY = datetime.date(2026, 3, 10)


@pytest.fixture
def world(connection: sqlite3.Connection) -> dict[str, int]:
    """Two accounts and two places, shared by the tests."""
    ids = {
        "checking": records.add_account(
            connection, "Check", "Test Bank", "p1", "USD", account_type="checking"
        ),
        "other": records.add_account(
            connection, "Other", "Test Bank", "p2", "USD", account_type="checking"
        ),
    }
    ids["alpha"] = places.add_place(connection, "Alpha", 1.0, 1.0)
    ids["beta"] = places.add_place(connection, "Beta", 2.0, 2.0)
    return ids


def add_row(connection: sqlite3.Connection, world: dict[str, int], cents: int) -> int:
    """Add one invented row on the checking account."""
    return records.add_transaction(
        connection, world["checking"], DAY, cents, "USD", "Invented shop"
    )


def effective(connection: sqlite3.Connection, transaction_id: int) -> list[dict]:
    """Read a transaction's rows (or pieces) from the view as dicts."""
    rows = connection.execute(
        "SELECT * FROM v_effective_transactions WHERE transaction_id = ?"
        " ORDER BY piece_number",
        (transaction_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def make_pieces(connection: sqlite3.Connection, transaction_id: int) -> list[int]:
    """Split a -100.00 row into two -50.00 pieces and return their ids."""
    return split_transaction(
        connection, transaction_id, [SplitPiece(-5000), SplitPiece(-5000)]
    )


# --- set_place --------------------------------------------------------------


def test_set_place_on_a_whole_row_and_clear_it(connection, world) -> None:
    """A corrected place shows with source `correction`; None clears it."""
    transaction_id = add_row(connection, world, -1000)
    map_corrections.set_place(connection, transaction_id, None, world["alpha"])
    row = effective(connection, transaction_id)[0]
    assert (row["place_name"], row["place_source"]) == ("Alpha", "correction")

    map_corrections.set_place(connection, transaction_id, None, None)
    row = effective(connection, transaction_id)[0]
    assert row["place_id"] is None


def test_set_place_on_a_piece_falls_back_to_the_receipt_then_the_stay(
    connection, world
) -> None:
    """A cleared piece follows the receipt's correction, then the stay."""
    transaction_id = add_row(connection, world, -10000)
    first, second = make_pieces(connection, transaction_id)
    places.add_stay(connection, world["beta"], "p1", DAY, DAY)

    map_corrections.set_place(connection, transaction_id, first, world["alpha"])
    pieces = effective(connection, transaction_id)
    assert [p["place_name"] for p in pieces] == ["Alpha", "Beta"]

    # Clearing the piece returns it to the stay...
    map_corrections.set_place(connection, transaction_id, first, None)
    assert effective(connection, transaction_id)[0]["place_name"] == "Beta"

    # ...unless the receipt itself is corrected.
    map_corrections.set_place(connection, transaction_id, None, world["alpha"])
    pieces = effective(connection, transaction_id)
    assert [p["place_name"] for p in pieces] == ["Alpha", "Alpha"]
    assert second  # the second piece never had its own correction


def test_set_place_refuses_an_unknown_place_and_a_foreign_piece(
    connection, world
) -> None:
    """An unknown place and a piece of another row are refused."""
    transaction_id = add_row(connection, world, -10000)
    other_id = add_row(connection, world, -10000)
    first, _ = make_pieces(connection, other_id)

    with pytest.raises(MapCorrectionError):
        map_corrections.set_place(connection, transaction_id, None, 9999)
    with pytest.raises(MapCorrectionError):
        map_corrections.set_place(connection, transaction_id, first, world["alpha"])
    assert connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 0


# --- set_no_location ---------------------------------------------------------


def test_no_location_on_a_row_and_back(connection, world) -> None:
    """Check: "No location" sets the flag, "From your stays" takes it back."""
    transaction_id = add_row(connection, world, -10000)
    map_corrections.set_no_location(connection, transaction_id, None)
    assert effective(connection, transaction_id)[0]["omit_from_map"] == 1
    map_corrections.set_place(connection, transaction_id, None, None)
    assert effective(connection, transaction_id)[0]["omit_from_map"] == 0


def test_a_pieces_unticked_box_beats_a_ticked_receipt(connection, world) -> None:
    """Unticking a piece stores 0, so it can beat a ticked receipt."""
    transaction_id = add_row(connection, world, -10000)
    first, _ = make_pieces(connection, transaction_id)
    map_corrections.set_no_location(connection, transaction_id, None)
    assert [p["omit_from_map"] for p in effective(connection, transaction_id)] == [1, 1]

    map_corrections.set_place(connection, transaction_id, first, None)
    assert [p["omit_from_map"] for p in effective(connection, transaction_id)] == [0, 1]


def test_no_location_refuses_a_foreign_piece(connection, world) -> None:
    """A piece of another row is refused and nothing is stored."""
    transaction_id = add_row(connection, world, -1000)
    other_id = add_row(connection, world, -10000)
    first, _ = make_pieces(connection, other_id)
    with pytest.raises(MapCorrectionError):
        map_corrections.set_no_location(connection, transaction_id, first)
    assert connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 0


# --- set_category_map_mode ---------------------------------------------------


@pytest.mark.parametrize("mode", ["always", "net_only", "never"])
def test_set_category_map_mode_saves_each_mode(connection, mode: str) -> None:
    """Each mode is stored, and saving again replaces it."""
    map_corrections.set_category_map_mode(connection, "vehicle", "never")
    map_corrections.set_category_map_mode(connection, "vehicle", mode)
    stored = connection.execute(
        "SELECT map_mode FROM category_map_settings WHERE category = 'vehicle'"
    ).fetchall()
    assert [row[0] for row in stored] == [mode]


@pytest.mark.parametrize(
    "category, mode", [("vehicle", "sometimes"), ("", "never"), ("   ", "never")]
)
def test_set_category_map_mode_refuses_bad_input(
    connection, category: str, mode: str
) -> None:
    """An unknown mode or an empty category is refused."""
    with pytest.raises(MapCorrectionError):
        map_corrections.set_category_map_mode(connection, category, mode)
    count = connection.execute("SELECT COUNT(*) FROM category_map_settings")
    assert count.fetchone()[0] == 0


# --- Overrides and re-uploads ------------------------------------------------


def test_set_override_leaves_the_map_corrections_alone(connection, world) -> None:
    """The older category/notes writer must not erase Map corrections."""
    transaction_id = add_row(connection, world, -1000)
    map_corrections.set_place(connection, transaction_id, None, world["alpha"])
    map_corrections.set_no_location(connection, transaction_id, None)

    records.set_override(connection, transaction_id, category="food", notes="hi")
    row = effective(connection, transaction_id)[0]
    assert (row["place_name"], row["omit_from_map"]) == ("Alpha", 1)
    assert row["category"] == "food"


def test_re_uploading_the_same_csv_keeps_every_correction(
    connection, world, make_account
) -> None:
    """A repeat upload adds no rows and erases no correction."""
    from conftest import (
        FIXED_UPLOAD_TIME,
        capital_one_card_file,
    )

    from finance import uploads

    card_id = make_account("capital_one_card")
    file_bytes = capital_one_card_file(
        [
            ("2026-03-01", "INVENTED CAFE", "12.50", ""),
            ("2026-03-02", "INVENTED REFUND", "", "12.50"),
        ]
    )
    uploads.load_upload(
        connection, card_id, "card.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    stored = connection.execute(
        "SELECT transaction_id, amount_cents FROM transactions ORDER BY 1"
    ).fetchall()
    spend_id, refund_id = (row["transaction_id"] for row in stored)

    map_corrections.set_place(connection, spend_id, None, world["alpha"])
    map_corrections.set_no_location(connection, spend_id, None)

    uploads.load_upload(
        connection, card_id, "card.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    after = connection.execute(
        "SELECT transaction_id, amount_cents FROM transactions ORDER BY 1"
    ).fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in stored]
    row = effective(connection, spend_id)[0]
    assert (row["place_name"], row["omit_from_map"]) == ("Alpha", 1)


def test_a_linked_refund_has_its_purchases_place(connection, add_txn) -> None:
    """Check: place and box are refused on the refund only."""
    purchase, refund = add_txn(-9000), add_txn(4000)
    place = places.add_place(connection, "Alpha", 1.0, 1.0)
    raw_refund_link(connection, (refund, None), (purchase, None))
    with pytest.raises(MapCorrectionError, match="follows its purchase"):
        map_corrections.set_place(connection, refund, None, place)
    with pytest.raises(MapCorrectionError, match="follows its purchase"):
        map_corrections.set_no_location(connection, refund, None)

    map_corrections.set_place(connection, purchase, None, place)
    map_corrections.set_no_location(connection, purchase, None)
    row = queries.get_effective_row(connection, refund, None).iloc[0]
    assert (row["place_name"], row["omit_from_map"]) == ("Alpha", 1)


# --- No location -------------------------------------------------------------


def stored_flag(connection, transaction_id: int) -> object:
    """Helper: the "No location" setting stored on a whole row, or "no override"."""
    found = connection.execute(
        "SELECT omit_from_map FROM overrides WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    return "no override" if found is None else found[0]


def test_choosing_a_place_on_an_ordinary_row_stores_no_flag(connection, world) -> None:
    """Check: a row that was on the Map keeps its setting unwritten."""
    transaction_id = add_row(connection, world, -1000)

    map_corrections.set_place(connection, transaction_id, None, world["alpha"])

    assert stored_flag(connection, transaction_id) is None


def test_no_location_twice_writes_once(connection, world) -> None:
    """Check: nothing is written when nothing changes."""
    transaction_id = add_row(connection, world, -1000)
    map_corrections.set_no_location(connection, transaction_id, None)
    before = connection.total_changes

    map_corrections.set_no_location(connection, transaction_id, None)

    assert connection.total_changes == before


def test_a_place_takes_a_no_location_row_back(connection, world) -> None:
    """Check: choosing a place puts the row on the Map again, there."""
    transaction_id = add_row(connection, world, -1000)
    map_corrections.set_no_location(connection, transaction_id, None)

    map_corrections.set_place(connection, transaction_id, None, world["alpha"])

    row = effective(connection, transaction_id)[0]
    assert (row["place_name"], row["omit_from_map"]) == ("Alpha", 0)


def test_a_piece_of_a_receipt_off_the_map_returns_alone(connection, world) -> None:
    """Check: the piece gets its own 0; the other piece stays off."""
    transaction_id = add_row(connection, world, -10000)
    first, _ = make_pieces(connection, transaction_id)
    map_corrections.set_no_location(connection, transaction_id, None)

    map_corrections.set_place(connection, transaction_id, first, world["alpha"])

    flags = [p["omit_from_map"] for p in effective(connection, transaction_id)]
    assert flags == [0, 1]


@pytest.mark.parametrize("country_rule", [False, True])
def test_no_location_keeps_the_category_of_a_place_rule(
    connection, world, country_rule: bool
) -> None:
    """Check: a rule for the city or its country still decides."""
    country = places.add_place(connection, "Nation", 5.0, 5.0)
    city = places.add_place(connection, "City", 6.0, 6.0, parent_id=country)
    transaction_id = add_row(connection, world, -1000)
    map_corrections.set_place(connection, transaction_id, None, city)
    rules.add_rule(
        connection, "cafe", "groceries", place_id=country if country_rule else city
    )
    before = effective(connection, transaction_id)[0]

    map_corrections.set_no_location(connection, transaction_id, None)

    after = effective(connection, transaction_id)[0]
    for field in ("category", "category_source", "extra_categories"):
        assert after[field] == before[field], field
    assert after["omit_from_map"] == 1


# --- Map pairs are gone ------------------------------------------------------

PROJECT_FOLDER = Path(__file__).resolve().parent.parent


def test_nothing_in_the_app_names_a_map_pair() -> None:
    """Check: only the schema still knows the table."""
    naming = []
    for folder in ("app", "finance"):
        for path in (PROJECT_FOLDER / folder).rglob("*"):
            if path.suffix not in (".py", ".sql", ".js", ".css"):
                continue
            if path.name == "schema.sql":
                continue
            if "omit_link" in path.read_text(encoding="utf-8").lower():
                naming.append(path.name)
    assert naming == []


def test_the_empty_table_stays(connection) -> None:
    """Check: a later migration can drop it."""
    assert connection.execute("SELECT COUNT(*) FROM omit_links").fetchone()[0] == 0
