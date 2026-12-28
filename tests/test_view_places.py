"""Tests for the place, omit, flight, and place-scoped rule columns of the view.

`v_effective_transactions` works out where each row happened (`place_id`,
`place_name`, `place_source`), whether the Map leaves it out (`omit_from_map`),
and which flight holds it. It also lets a rule be limited to a
place. Everything here is invented data, added with parameterized INSERTs.

A "stay" says who was in which place between two dates. A row's place is its
own correction if it has one, otherwise the payer's stay covering its date.
"""

import datetime
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import copy_of
from household import THREE_IDS, add_set, start_people

from finance import records
from finance.splits import SplitPiece, split_transaction

DAY = datetime.date(2026, 10, 1)


def _add_place(
    connection: sqlite3.Connection, name: str, parent_id: int | None = None
) -> int:
    """Add an invented place (coordinates do not matter) and return its id."""
    cursor = connection.execute(
        "INSERT INTO places (name, latitude, longitude, parent_id) VALUES (?, 0, 0, ?)",
        (name, parent_id),
    )
    return int(cursor.lastrowid)


def _add_stay(
    connection: sqlite3.Connection,
    place_id: int,
    person: str,
    start_date: str,
    end_date: str | None = None,
) -> int:
    """Add a stay and return its id."""
    cursor = connection.execute(
        "INSERT INTO stays (place_id, person, start_date, end_date)"
        " VALUES (?, ?, ?, ?)",
        (place_id, person, start_date, end_date),
    )
    return int(cursor.lastrowid)


def _add_rule(
    connection: sqlite3.Connection,
    pattern: str,
    category: str,
    account_id: int | None = None,
    place_id: int | None = None,
) -> int:
    """Add a rule, optionally limited to an account and/or a place."""
    cursor = connection.execute(
        "INSERT INTO rules (pattern, category, account_id, place_id)"
        " VALUES (?, ?, ?, ?)",
        (pattern, category, account_id, place_id),
    )
    return int(cursor.lastrowid)


def _set_override(
    connection: sqlite3.Connection,
    transaction_id: int,
    category: str | None = None,
    paid_by: str | None = None,
    place_id: int | None = None,
    omit_from_map: int | None = None,
) -> None:
    """Create the override row, then set each column that was given.

    Every statement is fixed text with `?` parameters (never an f-string), so
    there is one small UPDATE per column the tests use.
    """
    connection.execute(
        "INSERT OR IGNORE INTO overrides (transaction_id) VALUES (?)",
        (transaction_id,),
    )
    if category is not None:
        connection.execute(
            "UPDATE overrides SET category = ? WHERE transaction_id = ?",
            (category, transaction_id),
        )
    if paid_by is not None:
        connection.execute(
            "UPDATE overrides SET paid_by = ? WHERE transaction_id = ?",
            (paid_by, transaction_id),
        )
    if place_id is not None:
        connection.execute(
            "UPDATE overrides SET place_id = ? WHERE transaction_id = ?",
            (place_id, transaction_id),
        )
    if omit_from_map is not None:
        connection.execute(
            "UPDATE overrides SET omit_from_map = ? WHERE transaction_id = ?",
            (omit_from_map, transaction_id),
        )


def _set_piece(
    connection: sqlite3.Connection,
    split_id: int,
    place_id: int | None = None,
    omit_from_map: int | None = None,
) -> None:
    """Set the place and/or omit box on one piece (fixed SQL, no f-strings)."""
    if place_id is not None:
        connection.execute(
            "UPDATE transaction_splits SET place_id = ? WHERE split_id = ?",
            (place_id, split_id),
        )
    if omit_from_map is not None:
        connection.execute(
            "UPDATE transaction_splits SET omit_from_map = ? WHERE split_id = ?",
            (omit_from_map, split_id),
        )


def _view_rows(connection: sqlite3.Connection, transaction_id: int) -> list[dict]:
    """Return every view row for a transaction, pieces in order."""
    rows = connection.execute(
        "SELECT * FROM v_effective_transactions WHERE transaction_id = ?"
        " ORDER BY piece_number",
        (transaction_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _one(connection: sqlite3.Connection, transaction_id: int) -> dict:
    """Return the single view row of an unsplit transaction."""
    rows = _view_rows(connection, transaction_id)
    assert len(rows) == 1
    return rows[0]


def _add(
    connection: sqlite3.Connection,
    account_id: int,
    amount_cents: int = -1000,
    description: str = "Test shop",
    when: datetime.date = DAY,
) -> int:
    """Add a manual transaction."""
    return records.add_transaction(
        connection, account_id, when, amount_cents, "NZD", description
    )


@pytest.fixture
def p2_account(connection: sqlite3.Connection) -> int:
    """An invented account owned by p2."""
    return records.add_account(connection, "L card", "Test Bank", "p2", "NZD")


@pytest.fixture
def joint_account(connection: sqlite3.Connection) -> int:
    """An invented account owned by p1+p2."""
    return records.add_account(connection, "Joint", "Test Bank", "p1+p2", "NZD")


@pytest.fixture
def nz_and_auckland(connection: sqlite3.Connection) -> tuple[int, int]:
    """A country and one of its cities: (country_id, city_id)."""
    country = _add_place(connection, "New Zealand")
    city = _add_place(connection, "Auckland", country)
    return country, city


# ---------------------------------------------------------------------------
# Place from a stay
# ---------------------------------------------------------------------------


def test_payers_stay_gives_the_place(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the payer's stay gives the place, with source 'stay'."""
    paris = _add_place(connection, "Paris")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    row = _one(connection, _add(connection, account_id))
    assert row["place_id"] == paris
    assert row["place_name"] == "Paris"
    assert row["place_source"] == "stay"


def test_paid_by_correction_moves_row_to_that_persons_stay(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: paid_by corrected to p2 uses p2's stay, not p1's."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, rome, "p2", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id)
    assert _one(connection, transaction_id)["place_id"] == paris

    _set_override(connection, transaction_id, paid_by="p2")
    assert _one(connection, transaction_id)["place_id"] == rome


def test_two_people_on_one_date_land_on_their_own_places(
    connection: sqlite3.Connection, account_id: int, p2_account: int
) -> None:
    """Check: p1's and p2's rows on the same date go to their own places."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, rome, "p2", "2026-09-01", "2026-10-15")
    p1_row = _one(connection, _add(connection, account_id))
    p2_row = _one(connection, _add(connection, p2_account))
    assert p1_row["place_id"] == paris
    assert p2_row["place_id"] == rome


def test_no_covering_stay_gives_null_place_and_source(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: no stay covers the date, so place and source are NULL."""
    paris = _add_place(connection, "Paris")
    _add_stay(connection, paris, "p1", "2026-01-01", "2026-01-31")
    _add_stay(connection, paris, "p2", "2026-09-01", "2026-10-15")  # other person
    row = _one(connection, _add(connection, account_id))
    assert row["place_id"] is None
    assert row["place_name"] is None
    assert row["place_source"] is None


def test_open_stay_covers_a_later_date(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a stay with no end date covers any later date."""
    paris = _add_place(connection, "Paris")
    _add_stay(connection, paris, "p1", "2026-09-01", None)
    far_future = _add(connection, account_id, when=datetime.date(2030, 1, 1))
    before_start = _add(connection, account_id, when=datetime.date(2026, 8, 31))
    assert _one(connection, far_future)["place_id"] == paris
    assert _one(connection, before_start)["place_id"] is None


def test_stay_end_date_is_inclusive(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the first and last days of a stay are both covered."""
    paris = _add_place(connection, "Paris")
    _add_stay(connection, paris, "p1", "2026-10-01", "2026-10-01")
    assert _one(connection, _add(connection, account_id))["place_id"] == paris


def test_two_stays_on_one_day_pick_latest_start(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the stay that started later wins."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, rome, "p1", "2026-09-20", "2026-10-15")
    assert _one(connection, _add(connection, account_id))["place_id"] == rome


def test_same_start_prefers_the_city_over_the_country(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: with equal starts, the city beats its country."""
    country, city = nz_and_auckland
    # The country stay is added first so a lowest-id rule alone would pick it.
    _add_stay(connection, country, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, city, "p1", "2026-09-01", "2026-10-15")
    assert _one(connection, _add(connection, account_id))["place_id"] == city


def test_same_start_and_level_picks_lowest_stay_id(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the final tie-break is the lowest stay id."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    _add_stay(connection, rome, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    assert _one(connection, _add(connection, account_id))["place_id"] == rome


def test_joint_payer_uses_any_stay_preferring_joint_stays(
    connection: sqlite3.Connection, joint_account: int
) -> None:
    """Check: a p1+p2 payer uses a p1+p2 stay first, even if a p1 stay starts later."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    _add_stay(connection, paris, "p1+p2", "2026-09-01", "2026-10-15")
    _add_stay(connection, rome, "p1", "2026-09-20", "2026-10-15")
    assert _one(connection, _add(connection, joint_account))["place_id"] == paris


def test_joint_payer_with_only_a_personal_stay_uses_it(
    connection: sqlite3.Connection, joint_account: int
) -> None:
    """Check: a p1+p2 payer with no p1+p2 stay falls back to a p1 or p2 stay."""
    rome = _add_place(connection, "Rome")
    _add_stay(connection, rome, "p2", "2026-09-01", "2026-10-15")
    assert _one(connection, _add(connection, joint_account))["place_id"] == rome


def test_personal_payer_also_uses_joint_stays(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a p1 payer is covered by a p1+p2 stay."""
    paris = _add_place(connection, "Paris")
    _add_stay(connection, paris, "p1+p2", "2026-09-01", "2026-10-15")
    assert _one(connection, _add(connection, account_id))["place_id"] == paris


# ---------------------------------------------------------------------------
# Place corrections on rows and pieces
# ---------------------------------------------------------------------------


def test_row_correction_beats_a_stay(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a row's place correction beats the stay, with source 'correction'."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id)
    _set_override(connection, transaction_id, place_id=rome)
    row = _one(connection, transaction_id)
    assert row["place_id"] == rome
    assert row["place_source"] == "correction"


def _split_in_two(
    connection: sqlite3.Connection, transaction_id: int
) -> tuple[int, int]:
    """Split a -8000 row into two pieces and return their split ids."""
    first, second = split_transaction(
        connection, transaction_id, [SplitPiece(-5000), SplitPiece(-3000)]
    )
    return first, second


def test_piece_uses_own_correction_then_receipts_then_the_stay(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: piece place order is its own, the receipt's, then the stay."""
    paris = _add_place(connection, "Paris")
    rome = _add_place(connection, "Rome")
    oslo = _add_place(connection, "Oslo")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id, -8000)
    first, second = _split_in_two(connection, transaction_id)

    # Only the stay: both pieces get it, source 'stay'.
    pieces = _view_rows(connection, transaction_id)
    assert [p["place_id"] for p in pieces] == [paris, paris]
    assert [p["place_source"] for p in pieces] == ["stay", "stay"]

    # The receipt's correction reaches both pieces and still says 'correction'.
    _set_override(connection, transaction_id, place_id=rome)
    pieces = _view_rows(connection, transaction_id)
    assert [p["place_id"] for p in pieces] == [rome, rome]
    assert [p["place_source"] for p in pieces] == ["correction", "correction"]

    # A piece's own correction beats the receipt's, for that piece only.
    _set_piece(connection, first, place_id=oslo)
    pieces = _view_rows(connection, transaction_id)
    assert [p["split_id"] for p in pieces] == [first, second]
    assert [p["place_id"] for p in pieces] == [oslo, rome]
    assert [p["place_source"] for p in pieces] == ["correction", "correction"]


# ---------------------------------------------------------------------------
# Omit from map
# ---------------------------------------------------------------------------


def test_omit_from_map_is_zero_when_unset_and_follows_the_override(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: omit_from_map is 0 unset, and 1 once the row's box is ticked."""
    transaction_id = _add(connection, account_id)
    assert _one(connection, transaction_id)["omit_from_map"] == 0
    _set_override(connection, transaction_id, omit_from_map=1)
    assert _one(connection, transaction_id)["omit_from_map"] == 1


def test_piece_omit_zero_beats_a_ticked_receipt(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a blank piece follows the receipt; a piece's 0 beats a ticked one."""
    transaction_id = _add(connection, account_id, -8000)
    first, second = _split_in_two(connection, transaction_id)
    assert [p["omit_from_map"] for p in _view_rows(connection, transaction_id)] == [
        0,
        0,
    ]

    _set_override(connection, transaction_id, omit_from_map=1)
    assert [p["omit_from_map"] for p in _view_rows(connection, transaction_id)] == [
        1,
        1,
    ]

    _set_piece(connection, first, omit_from_map=0)
    assert [p["omit_from_map"] for p in _view_rows(connection, transaction_id)] == [
        0,
        1,
    ]
    assert second  # the second piece kept following the receipt


# ---------------------------------------------------------------------------
# Flight and omit links
# ---------------------------------------------------------------------------


def _add_flight(connection: sqlite3.Connection) -> int:
    """Add two invented airports and one flight between them."""
    connection.execute(
        "INSERT INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'First', 0, 0), ('BBB', 'Second', 1, 1)"
    )
    cursor = connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " travelers)"
        " VALUES ('AAA', 'BBB', 'one_way', '2026-10-01', 'p1+p2')"
    )
    return int(cursor.lastrowid)


def test_flight_id_for_a_whole_row(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a whole row reads its own flight link; others read NULL."""
    flight_id = _add_flight(connection)
    linked = _add(connection, account_id)
    unlinked = _add(connection, account_id)
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id) VALUES (?, ?)",
        (flight_id, linked),
    )
    assert _one(connection, linked)["flight_id"] == flight_id
    assert _one(connection, unlinked)["flight_id"] is None


def test_flight_id_for_each_piece(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: each piece reads its own flight link, not the receipt's."""
    flight_id = _add_flight(connection)
    transaction_id = _add(connection, account_id, -8000)
    first, _second = _split_in_two(connection, transaction_id)
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
        " VALUES (?, ?, ?)",
        (flight_id, transaction_id, first),
    )
    pieces = _view_rows(connection, transaction_id)
    assert [p["flight_id"] for p in pieces] == [flight_id, None]


# ---------------------------------------------------------------------------
# Place-scoped rules
# ---------------------------------------------------------------------------


def test_rule_order_both_place_account_general_then_length_then_age(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: rule order is both, place, account, general; then text; then age."""
    _country, city = nz_and_auckland
    _add_stay(connection, city, "p1", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id, description="Woolworths Wellington")

    _add_rule(connection, "woolworths", "general")
    assert _one(connection, transaction_id)["category"] == "general"

    _add_rule(connection, "woolworths", "account", account_id=account_id)
    assert _one(connection, transaction_id)["category"] == "account"

    _add_rule(connection, "woolworths", "place", place_id=city)
    assert _one(connection, transaction_id)["category"] == "place"

    _add_rule(connection, "woolworths", "both", account_id=account_id, place_id=city)
    row = _one(connection, transaction_id)
    assert row["category"] == "both"
    assert row["category_source"] == "rule"


def test_longer_rule_text_wins_within_one_scope(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: among place rules, the longer matching text wins."""
    _country, city = nz_and_auckland
    _add_stay(connection, city, "p1", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id, description="Woolworths Wellington")
    _add_rule(connection, "wool", "short", place_id=city)
    _add_rule(connection, "woolworths", "long", place_id=city)
    assert _one(connection, transaction_id)["category"] == "long"


def test_equal_length_rules_pick_the_older(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: two equal-length matching place rules pick the lower rule id."""
    _country, city = nz_and_auckland
    _add_stay(connection, city, "p1", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id, description="Alpha Gamma shop")
    _add_rule(connection, "alpha", "first", place_id=city)
    _add_rule(connection, "gamma", "second", place_id=city)
    assert _one(connection, transaction_id)["category"] == "first"


def test_country_rule_matches_its_city_and_itself(
    connection: sqlite3.Connection,
    account_id: int,
    p2_account: int,
    nz_and_auckland: tuple[int, int],
) -> None:
    """Check: a rule on a country matches a row in its city and in the country."""
    country, city = nz_and_auckland
    _add_stay(connection, city, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, country, "p2", "2026-09-01", "2026-10-15")
    _add_rule(connection, "woolworths", "nz groceries", place_id=country)
    in_city = _add(connection, account_id, description="Woolworths")
    in_country = _add(connection, p2_account, description="Woolworths")
    assert _one(connection, in_city)["category"] == "nz groceries"
    assert _one(connection, in_country)["category"] == "nz groceries"


def test_city_rule_does_not_match_its_country(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: a rule on a city does not match a row placed in its country."""
    country, city = nz_and_auckland
    _add_stay(connection, country, "p1", "2026-09-01", "2026-10-15")
    _add_rule(connection, "woolworths", "auckland only", place_id=city)
    row = _one(connection, _add(connection, account_id, description="Woolworths"))
    assert row["category"] == "uncategorized"
    assert row["category_source"] == "none"


def test_row_without_a_place_never_matches_a_place_rule(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: a row with no place ignores place-scoped rules."""
    _country, city = nz_and_auckland
    _add_rule(connection, "woolworths", "auckland only", place_id=city)
    row = _one(connection, _add(connection, account_id, description="Woolworths"))
    assert row["place_id"] is None
    assert row["category"] == "uncategorized"


def test_piece_corrected_to_another_country_uses_that_countrys_rule(
    connection: sqlite3.Connection, account_id: int, nz_and_auckland: tuple[int, int]
) -> None:
    """Check: a piece placed in another country is categorized by that country."""
    nz_id, auckland = nz_and_auckland
    australia = _add_place(connection, "Australia")
    _add_stay(connection, auckland, "p1", "2026-09-01", "2026-10-15")
    _add_rule(connection, "woolworths", "nz groceries", place_id=nz_id)
    _add_rule(connection, "woolworths", "au groceries", place_id=australia)
    transaction_id = _add(connection, account_id, -8000, "Woolworths")
    first, _second = _split_in_two(connection, transaction_id)
    _set_piece(connection, first, place_id=australia)
    pieces = _view_rows(connection, transaction_id)
    assert [p["category"] for p in pieces] == ["au groceries", "nz groceries"]


def test_hand_category_and_confirmed_transfer_beat_place_rules(
    connection: sqlite3.Connection,
    account_id: int,
    p2_account: int,
    nz_and_auckland: tuple[int, int],
) -> None:
    """Check: a hand category and a confirmed transfer still win."""
    _country, city = nz_and_auckland
    _add_stay(connection, city, "p1", "2026-09-01", "2026-10-15")
    _add_stay(connection, city, "p2", "2026-09-01", "2026-10-15")
    _add_rule(connection, "woolworths", "groceries", place_id=city)

    by_hand = _add(connection, account_id, description="Woolworths")
    _set_override(connection, by_hand, category="treats")
    hand_row = _one(connection, by_hand)
    assert hand_row["category"] == "treats"
    assert hand_row["category_source"] == "hand"

    money_out = _add(connection, account_id, -7000, "Woolworths")
    money_in = _add(connection, p2_account, 7000, "Woolworths")
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (money_out, money_in),
    )
    assert _one(connection, money_out)["category"] == "transfer"
    assert _one(connection, money_in)["category"] == "transfer"


# ---------------------------------------------------------------------------
# Split receipts
# ---------------------------------------------------------------------------


def test_split_receipt_never_appears_alongside_its_pieces(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a split receipt shows only its pieces, never the whole row too."""
    paris = _add_place(connection, "Paris")
    _add_stay(connection, paris, "p1", "2026-09-01", "2026-10-15")
    transaction_id = _add(connection, account_id, -8000)
    _split_in_two(connection, transaction_id)
    rows = _view_rows(connection, transaction_id)
    assert [r["piece_number"] for r in rows] == [1, 2]
    assert all(r["split_id"] is not None for r in rows)
    assert sum(r["amount_cents"] for r in rows) == -8000


def test_all_view_columns_for_places_exist_on_both_halves(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: whole rows and pieces expose the same six map columns."""
    whole = _one(connection, _add(connection, account_id))
    receipt = _add(connection, account_id, -8000)
    _split_in_two(connection, receipt)
    piece = _view_rows(connection, receipt)[0]
    for column in (
        "place_id",
        "place_name",
        "place_source",
        "omit_from_map",
        "flight_id",
    ):
        assert column in whole
        assert column in piece


# --- Who paid and who stayed are sets of people ---------------------------------


@pytest.mark.parametrize(
    ("payer", "stay_for", "counts"),
    [
        ("p1", "p1", True),
        ("p1", "p2", False),
        ("p1", "p1+p2", True),
        ("p2", "p1", False),
        ("p2", "p2", True),
        ("p2", "p1+p2", True),
        ("p1+p2", "p1", True),
        ("p1+p2", "p2", True),
        ("p1+p2", "p1+p2", True),
    ],
)
def test_a_stay_counts_when_somebody_is_in_both(
    connection: sqlite3.Connection,
    account_id: int,
    payer: str,
    stay_for: str,
    counts: bool,
) -> None:
    """Check: all nine cases of the old rule, for rows and pieces."""
    place = _add_place(connection, "Somewhere")
    _add_stay(connection, place, stay_for, "2026-10-01")
    whole = _add(connection, account_id)
    receipt = _add(connection, account_id, -8000)
    _split_in_two(connection, receipt)
    for row in (whole, receipt):
        _set_override(connection, row, paid_by=payer)

    found = [*_view_rows(connection, whole), *_view_rows(connection, receipt)]
    assert len(found) == 3
    assert {row["place_id"] for row in found} == {place if counts else None}


@pytest.mark.parametrize("payer", ["p1", "p2", "p1+p2"])
def test_only_a_payer_of_several_people_prefers_their_common_stay(
    connection: sqlite3.Connection, account_id: int, payer: str
) -> None:
    """Check: for one person alone the later stay wins, as before."""
    together, alone = (_add_place(connection, name) for name in ("Together", "Alone"))
    _add_stay(connection, together, "p1+p2", "2026-09-01")
    _add_stay(connection, alone, "p1" if payer == "p1+p2" else payer, "2026-09-20")
    row = _add(connection, account_id)
    _set_override(connection, row, paid_by=payer)
    expected = together if payer == "p1+p2" else alone
    assert _one(connection, row)["place_id"] == expected


@pytest.fixture
def three(
    new_app_template: sqlite3.Connection, tmp_path: Path
) -> Iterator[sqlite3.Connection]:
    """A household of three, one place for each person, and the pair `p1+p2`."""
    opened = copy_of(new_app_template, tmp_path / "three.db")
    start_people(opened, THREE_IDS)
    add_set(opened, "p1", "p2")
    records.add_account(opened, "Account of p3", "Test Bank", "p3", "NZD")
    for person in THREE_IDS:
        _add_stay(opened, _add_place(opened, f"Of {person}"), person, "2026-09-01")
    yield opened
    opened.close()


def _place_paid_by(connection: sqlite3.Connection, payer: str) -> str | None:
    """Add a row paid by somebody, and give the name of its place."""
    row = _add(connection, 1)
    _set_override(connection, row, paid_by=payer)
    return _one(connection, row)["place_name"]


def test_three_people_each_have_their_own_place(three: sqlite3.Connection) -> None:
    """Check: nobody's stay counts for somebody else."""
    for person in THREE_IDS:
        assert _place_paid_by(three, person) == f"Of {person}"


def test_a_payer_of_two_among_three(three: sqlite3.Connection) -> None:
    """Check: stays of exactly those two first, then of anybody in both sets."""
    # The third person's own stay is the latest, and does not count for the pair.
    _add_stay(three, _add_place(three, "p3 later"), "p3", "2026-09-25")
    assert _place_paid_by(three, "p1+p2") == "Of p1"
    # A stay of all three shares people with the pair, and it started later.
    _add_stay(three, _add_place(three, "All three"), "p1+p2+p3", "2026-09-20")
    assert _place_paid_by(three, "p1+p2") == "All three"
    # One of exactly those two goes first, although it started earlier.
    _add_stay(three, _add_place(three, "The pair"), "p1+p2", "2026-08-01")
    assert _place_paid_by(three, "p1+p2") == "The pair"
    assert _place_paid_by(three, "p1+p2+p3") == "All three"
    # For each of them alone, the latest stay they are part of counts.
    assert _place_paid_by(three, "p1") == "All three"
    assert _place_paid_by(three, "p3") == "p3 later"
