"""Tests for split_transaction and undo_split (invented data only)."""

import sqlite3

import pytest
from conftest import (
    raw_insert_piece,
    raw_refund_link,
)

from finance import (
    break_up,
    items,
    queries,
    records,
)
from finance.splits import (
    SplitError,
    SplitPiece,
    split_transaction,
    spread_shared_cost,
    undo_split,
)

RECEIPT = -8417


def exact_pieces() -> list[SplitPiece]:
    """Helper: exact pieces."""
    return [
        SplitPiece(-5000, "groceries"),
        SplitPiece(-3000, "household"),
        SplitPiece(-417, "gifts"),
    ]


def piece_count(connection: sqlite3.Connection) -> int:
    """Helper: piece count."""
    return connection.execute("SELECT COUNT(*) FROM transaction_splits").fetchone()[0]


def test_exact_split(connection, add_txn) -> None:
    """Check: exact split."""
    transaction_id = add_txn(RECEIPT)
    split_ids = split_transaction(connection, transaction_id, exact_pieces())
    assert len(split_ids) == 3
    rows = queries.get_effective_transactions(connection)
    assert [row["piece_number"] for row in rows] == [1, 2, 3]
    assert [row["split_id"] for row in rows] == split_ids
    assert sum(row["amount_cents"] for row in rows) == RECEIPT
    for row in rows:
        assert row["description"] == "Test shop"
        assert row["currency"] == "NZD"


def test_one_cent_off_saves_nothing(connection, add_txn) -> None:
    """Check: one cent off saves nothing."""
    transaction_id = add_txn(RECEIPT)
    pieces = [SplitPiece(-5000), SplitPiece(-3416)]
    with pytest.raises(SplitError, match=r"difference 0\.01"):
        split_transaction(connection, transaction_id, pieces)
    assert piece_count(connection) == 0


@pytest.mark.parametrize(
    "pieces",
    [
        [SplitPiece(-8417)],
        [],
        [SplitPiece(-8417), SplitPiece(0)],
        [SplitPiece(-9000), SplitPiece(500), SplitPiece(83)],
        [SplitPiece(-4000, currency="USD"), SplitPiece(-4417)],
        [SplitPiece(-4000.0), SplitPiece(-4417)],  # type: ignore[arg-type]
    ],
)
def test_invalid_pieces_refused(connection, add_txn, pieces) -> None:
    """Check: invalid pieces refused."""
    transaction_id = add_txn(RECEIPT)
    with pytest.raises(SplitError):
        split_transaction(connection, transaction_id, pieces)
    assert piece_count(connection) == 0


def test_zero_parent_and_unknown_parent(connection, add_txn) -> None:
    """Check: zero parent and unknown parent."""
    zero_id = add_txn(0)
    with pytest.raises(SplitError):
        split_transaction(connection, zero_id, [SplitPiece(1), SplitPiece(-1)])
    with pytest.raises(SplitError):
        split_transaction(connection, 999, exact_pieces())


def test_database_failure_rolls_back_all_pieces(connection, add_txn) -> None:
    """Check: database failure rolls back all pieces."""
    transaction_id = add_txn(RECEIPT)
    pieces = [
        SplitPiece(-5000),
        SplitPiece(-3000),
        SplitPiece(-417, for_whom="everyone"),
    ]
    with pytest.raises(sqlite3.IntegrityError):
        split_transaction(connection, transaction_id, pieces)
    assert piece_count(connection) == 0


def test_income_split(connection, add_txn) -> None:
    """Check: income split."""
    transaction_id = add_txn(250000)
    pieces = [SplitPiece(240000, "salary"), SplitPiece(10000, "reimbursement")]
    split_transaction(connection, transaction_id, pieces)
    rows = queries.get_effective_transactions(connection)
    assert [row["amount_cents"] for row in rows] == [240000, 10000]


def test_foreign_currency_split(connection, add_txn) -> None:
    """Check: foreign currency split."""
    transaction_id = add_txn(-1001, currency="USD")
    split_transaction(connection, transaction_id, [SplitPiece(-501), SplitPiece(-500)])
    rows = queries.get_effective_transactions(connection)
    assert {row["currency"] for row in rows} == {"USD"}


def test_resplit_replaces_pieces(connection, add_txn) -> None:
    """Check: resplit replaces pieces."""
    transaction_id = add_txn(RECEIPT)
    split_transaction(connection, transaction_id, exact_pieces())
    new_ids = split_transaction(
        connection, transaction_id, [SplitPiece(-8000), SplitPiece(-417)]
    )
    # SQLite may reuse the freed ids, so compare what the rows contain.
    rows = queries.get_effective_transactions(connection)
    assert [row["split_id"] for row in rows] == new_ids
    assert [row["amount_cents"] for row in rows] == [-8000, -417]
    assert piece_count(connection) == 2


def test_refused_resplit_keeps_old_pieces(connection, add_txn) -> None:
    """Check: refused resplit keeps old pieces."""
    transaction_id = add_txn(RECEIPT)
    split_transaction(connection, transaction_id, exact_pieces())
    before = queries.get_effective_transactions(connection)
    with pytest.raises(SplitError):
        split_transaction(connection, transaction_id, [SplitPiece(-1), SplitPiece(-2)])
    after = queries.get_effective_transactions(connection)
    assert after == before


def test_piece_category_beats_override(connection, add_txn) -> None:
    """Check: piece category beats override."""
    transaction_id = add_txn(RECEIPT)
    records.set_override(connection, transaction_id, category="override-cat")
    pieces = [SplitPiece(-5000, "own-cat"), SplitPiece(-3417)]
    split_transaction(connection, transaction_id, pieces)
    rows = queries.get_effective_transactions(connection)
    assert [row["category"] for row in rows] == ["own-cat", "override-cat"]


def test_view_totals_match_transactions(connection, add_txn) -> None:
    """Check: view totals match transactions."""
    first = add_txn(RECEIPT)
    add_txn(-1237)
    third = add_txn(-1001, currency="USD")
    split_transaction(connection, first, exact_pieces())
    split_transaction(connection, third, [SplitPiece(-1), SplitPiece(-1000)])
    view_totals = connection.execute(
        "SELECT currency, SUM(amount_cents) FROM v_effective_transactions"
        " GROUP BY currency ORDER BY currency"
    ).fetchall()
    raw_totals = connection.execute(
        "SELECT currency, SUM(amount_cents) FROM transactions"
        " GROUP BY currency ORDER BY currency"
    ).fetchall()
    assert [tuple(row) for row in view_totals] == [tuple(row) for row in raw_totals]


# --- database guarantees, bypassing split_transaction -----------------------


def test_trigger_refuses_wrong_sign_piece(connection, add_txn) -> None:
    """Check: trigger refuses wrong sign piece."""
    transaction_id = add_txn(RECEIPT)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert_piece(connection, transaction_id, 1, 500)


def test_trigger_refuses_piece_under_zero_parent(connection, add_txn) -> None:
    """Check: trigger refuses piece under zero parent."""
    transaction_id = add_txn(0)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert_piece(connection, transaction_id, 1, 500)


def test_piece_amount_and_parent_fixed_but_labels_editable(connection, add_txn) -> None:
    """Check: piece amount and parent fixed but labels editable."""
    first = add_txn(RECEIPT)
    second = add_txn(RECEIPT)
    split_ids = split_transaction(connection, first, exact_pieces())
    split_id = split_ids[0]
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE transaction_splits SET amount_cents = -1 WHERE split_id = ?",
            (split_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "UPDATE transaction_splits SET parent_transaction_id = ?"
            " WHERE split_id = ?",
            (second, split_id),
        )
    connection.execute(
        "UPDATE transaction_splits SET category = ?, notes = ?, for_whom = ?"
        " WHERE split_id = ?",
        ("new", "note", "personal", split_id),
    )


# --- undo -------------------------------------------------------------------


def test_undo_restores_exact_list(connection, add_txn) -> None:
    """Check: undo restores exact list."""
    transaction_id = add_txn(RECEIPT)
    before = queries.get_effective_transactions(connection)
    split_transaction(connection, transaction_id, exact_pieces())
    assert undo_split(connection, transaction_id) == 3
    after = queries.get_effective_transactions(connection)
    # The only difference is the new "was split before" mark (history is kept).
    assert after[0].pop("has_split_history") == 1
    assert before[0].pop("has_split_history") == 0
    assert after == before


def test_undo_keeps_override(connection, add_txn) -> None:
    """Check: undo keeps override."""
    transaction_id = add_txn(RECEIPT)
    records.set_override(connection, transaction_id, category="gifts")
    split_transaction(connection, transaction_id, exact_pieces())
    undo_split(connection, transaction_id)
    row = queries.get_effective_transactions(connection)[0]
    assert row["category"] == "gifts"


def test_undo_unsplit_or_unknown_refused(connection, add_txn) -> None:
    """Check: undo unsplit or unknown refused."""
    transaction_id = add_txn(RECEIPT)
    before = queries.get_effective_transactions(connection)
    with pytest.raises(SplitError, match="nothing to undo"):
        undo_split(connection, transaction_id)
    with pytest.raises(SplitError):
        undo_split(connection, 999)
    assert queries.get_effective_transactions(connection) == before


def test_split_undo_split_again(connection, add_txn) -> None:
    """Check: split undo split again."""
    transaction_id = add_txn(RECEIPT)
    split_transaction(connection, transaction_id, exact_pieces())
    undo_split(connection, transaction_id)
    split_transaction(connection, transaction_id, exact_pieces())
    rows = queries.get_effective_transactions(connection)
    assert sum(row["amount_cents"] for row in rows) == RECEIPT


# --- Item links follow the pieces ----------------------------------------------


def links_of(connection: sqlite3.Connection, transaction_id: int) -> list[tuple]:
    """Helper: (piece_number or None, item name, role) for each link, in order."""
    rows = connection.execute(
        "SELECT s.piece_number, i.name, l.role FROM item_links AS l"
        " JOIN items AS i ON i.item_id = l.item_id"
        " LEFT JOIN transaction_splits AS s ON s.split_id = l.split_id"
        " WHERE l.transaction_id = ? ORDER BY s.piece_number",
        (transaction_id,),
    ).fetchall()
    return [tuple(row) for row in rows]


def test_splitting_a_linked_row_moves_the_link_onto_every_piece(
    connection, add_txn
) -> None:
    """Check: the whole-row link goes away; each new piece has the same link."""
    transaction_id = add_txn(RECEIPT)
    item_id = items.add_item(connection, "Couch")
    items.link_transaction(connection, transaction_id, item_id, "cost")

    split_transaction(connection, transaction_id, exact_pieces())

    assert links_of(connection, transaction_id) == [
        (1, "Couch", "cost"),
        (2, "Couch", "cost"),
        (3, "Couch", "cost"),
    ]
    whole_row_links = connection.execute(
        "SELECT COUNT(*) FROM item_links WHERE split_id IS NULL"
    ).fetchone()[0]
    assert whole_row_links == 0


def linked_split(connection, add_txn) -> tuple[int, list[int]]:
    """Helper: a split receipt whose first piece is linked to "Couch" as a fee."""
    transaction_id = add_txn(RECEIPT)
    split_ids = split_transaction(connection, transaction_id, exact_pieces())
    item_id = items.add_item(connection, "Couch")
    items.link_transaction(
        connection, transaction_id, item_id, "fee", split_id=split_ids[0]
    )
    return transaction_id, split_ids


def test_editing_a_split_carries_links_by_replaced_piece(connection, add_txn) -> None:
    """Check: a line with replaces_split_id keeps its link; a new line has none."""
    transaction_id, split_ids = linked_split(connection, add_txn)
    # The linked piece moves to the second line; the first line is brand new.
    edited = [
        SplitPiece(-5000, "groceries"),
        SplitPiece(-3000, "household", replaces_split_id=split_ids[0]),
        SplitPiece(-417, "gifts"),
    ]

    split_transaction(connection, transaction_id, edited)

    assert links_of(connection, transaction_id) == [(2, "Couch", "fee")]


def test_replaces_split_id_must_be_a_current_piece_of_this_receipt(
    connection, add_txn
) -> None:
    """Check: a foreign or unknown piece id is refused and nothing changes."""
    transaction_id, split_ids = linked_split(connection, add_txn)
    other_id, other_pieces = linked_split(connection, add_txn)

    for bad_id in (other_pieces[0], 99999):
        edited = [
            SplitPiece(-5000, replaces_split_id=bad_id),
            SplitPiece(-3417),
        ]
        with pytest.raises(SplitError, match="piece"):
            split_transaction(connection, transaction_id, edited)
    # The same piece named twice would give two lines one link: refused too.
    twice = [
        SplitPiece(-5000, replaces_split_id=split_ids[0]),
        SplitPiece(-3417, replaces_split_id=split_ids[0]),
    ]
    with pytest.raises(SplitError, match="piece"):
        split_transaction(connection, transaction_id, twice)

    assert links_of(connection, transaction_id) == [(1, "Couch", "fee")]
    assert piece_count(connection) == 6
    assert other_id != transaction_id


def test_undo_split_removes_piece_links(connection, add_txn) -> None:
    """Check: undo removes the links with the pieces; the row comes back unlinked."""
    transaction_id, _ = linked_split(connection, add_txn)

    undo_split(connection, transaction_id)

    assert links_of(connection, transaction_id) == []
    assert piece_count(connection) == 0
    row = queries.get_effective_transactions(connection)[0]
    assert row["item_id"] is None


def test_refused_save_leaves_every_link_as_before(connection, add_txn) -> None:
    """Check: a save refused by the exact-sum check changes no link."""
    transaction_id, split_ids = linked_split(connection, add_txn)
    one_cent_off = [
        SplitPiece(-5000, replaces_split_id=split_ids[0]),
        SplitPiece(-3416),
    ]

    with pytest.raises(SplitError):
        split_transaction(connection, transaction_id, one_cent_off)

    assert links_of(connection, transaction_id) == [(1, "Couch", "fee")]
    assert piece_count(connection) == 3


# --- Map links follow the pieces -------------------------------------------------


def add_flight(connection: sqlite3.Connection) -> int:
    """Helper: an invented one-way flight, returning its id."""
    connection.execute(
        "INSERT OR IGNORE INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'Airport A', 1, 1), ('BBB', 'Airport B', 2, 2)"
    )
    cursor = connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " travelers)"
        " VALUES ('AAA', 'BBB', 'one_way', '2026-03-10', 'p1+p2')"
    )
    return int(cursor.lastrowid)


def add_place(connection: sqlite3.Connection, name: str) -> int:
    """Helper: an invented place, returning its id."""
    cursor = connection.execute(
        "INSERT INTO places (name, latitude, longitude) VALUES (?, 0, 0)", (name,)
    )
    return int(cursor.lastrowid)


def flight_links_of(connection: sqlite3.Connection, transaction_id: int) -> list:
    """Helper: (piece_number or None, flight_id) for each flight link."""
    rows = connection.execute(
        "SELECT s.piece_number, l.flight_id FROM flight_links AS l"
        " LEFT JOIN transaction_splits AS s ON s.split_id = l.split_id"
        " WHERE l.transaction_id = ? ORDER BY s.piece_number",
        (transaction_id,),
    ).fetchall()
    return [tuple(row) for row in rows]


def test_first_split_gives_every_piece_the_flight_link(connection, add_txn) -> None:
    """Each piece gets the row's flight link; place and omit stay NULL."""
    transaction_id = add_txn(RECEIPT)
    flight_id = add_flight(connection)
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id) VALUES (?, ?)",
        (flight_id, transaction_id),
    )

    split_transaction(connection, transaction_id, exact_pieces())

    assert flight_links_of(connection, transaction_id) == [
        (1, flight_id),
        (2, flight_id),
        (3, flight_id),
    ]
    stored = connection.execute(
        "SELECT place_id, omit_from_map FROM transaction_splits"
    ).fetchall()
    assert [tuple(row) for row in stored] == [(None, None)] * 3


def test_editing_a_split_keeps_each_replaced_lines_map_state(
    connection, add_txn
) -> None:
    """Flight link, place and "No location" follow the replaced piece."""
    transaction_id = add_txn(RECEIPT)
    split_ids = split_transaction(connection, transaction_id, exact_pieces())
    flight_id = add_flight(connection)
    place_id = add_place(connection, "Testville")
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
        " VALUES (?, ?, ?)",
        (flight_id, transaction_id, split_ids[0]),
    )
    connection.execute(
        "UPDATE transaction_splits SET place_id = ?, omit_from_map = 1"
        " WHERE split_id = ?",
        (place_id, split_ids[0]),
    )
    # The marked piece moves to the second line; the first line is new.
    edited = [
        SplitPiece(-5000, "groceries"),
        SplitPiece(-3000, "household", replaces_split_id=split_ids[0]),
        SplitPiece(-417, "gifts"),
    ]

    split_transaction(connection, transaction_id, edited)

    assert flight_links_of(connection, transaction_id) == [(2, flight_id)]
    stored = connection.execute(
        "SELECT piece_number, place_id, omit_from_map FROM transaction_splits"
        " ORDER BY piece_number"
    ).fetchall()
    assert [tuple(row) for row in stored] == [
        (1, None, None),
        (2, place_id, 1),
        (3, None, None),
    ]


def test_undo_removes_piece_flight_links(connection, add_txn) -> None:
    """Undo takes the links with the pieces."""
    transaction_id = add_txn(RECEIPT)
    split_ids = split_transaction(connection, transaction_id, exact_pieces())
    flight_id = add_flight(connection)
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
        " VALUES (?, ?, ?)",
        (flight_id, transaction_id, split_ids[1]),
    )

    undo_split(connection, transaction_id)

    assert piece_count(connection) == 0
    assert flight_links_of(connection, transaction_id) == []


def test_a_failed_sum_check_rolls_back_the_flight_link(connection, add_txn) -> None:
    """A save refused after the links moved leaves every link as before."""
    transaction_id = add_txn(RECEIPT)
    split_ids = split_transaction(connection, transaction_id, exact_pieces())
    flight_id = add_flight(connection)
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
        " VALUES (?, ?, ?)",
        (flight_id, transaction_id, split_ids[0]),
    )
    one_cent_off = [
        SplitPiece(-5000, replaces_split_id=split_ids[0]),
        SplitPiece(-3416),
    ]

    with pytest.raises(SplitError):
        split_transaction(connection, transaction_id, one_cent_off)

    assert flight_links_of(connection, transaction_id) == [(1, flight_id)]
    assert piece_count(connection) == 3


def test_split_history_records_no_map_columns(connection, add_txn) -> None:
    """Split history keeps recording only amounts, labels, and item links."""
    from finance import split_history

    transaction_id = add_txn(RECEIPT)
    split_transaction(connection, transaction_id, exact_pieces())
    split_transaction(connection, transaction_id, exact_pieces())
    history = split_history.get_split_history(connection, transaction_id)
    assert len(history) == 2
    fields = {name for entry in history for name in vars(entry)}
    assert not {"place_id", "flight_id", "omit_from_map", "omit_link_id"} & fields


# --- Spreading a shared cost ----------------------------------------------------


def test_spread_shared_cost_odd_cents() -> None:
    """Check: the shared cost is shared in proportion and adds up exactly."""
    # 8.25 over 40.00 and 60.00 is 3.30 and 4.95.
    assert spread_shared_cost([4000, 6000], 825) == [4330, 6495]
    # One cent over three equal lines goes to the first line.
    assert spread_shared_cost([100, 100, 100], 1) == [101, 100, 100]
    for lines, shared in [([333, 667, 1], 7), ([1, 1, 1], 100), ([0, 5], 3)]:
        assert sum(spread_shared_cost(lines, shared)) == sum(lines) + shared


@pytest.mark.parametrize(
    ("lines", "shared"),
    [([100, 200], 0), ([100, 200], -5), ([0, 0], 5), ([], 5)],
)
def test_spread_shared_cost_refusals(lines: list[int], shared: int) -> None:
    """Check: a zero or negative shared cost, or all-zero lines, is refused."""
    with pytest.raises(SplitError):
        spread_shared_cost(lines, shared)


# --- Refund links --------------------------------------------------------------------


def test_a_kept_piece_carries_its_refund_links(connection, add_txn) -> None:
    """Check: on both sides, with the links' ids and marks kept."""
    receipt, back = add_txn(RECEIPT), add_txn(3000)
    first, second, third = split_transaction(connection, receipt, exact_pieces())
    raw_refund_link(connection, (back, None), (receipt, second))
    again = add_txn(500)
    raw_refund_link(connection, (again, None), (receipt, second))
    before = [tuple(row) for row in connection.execute("SELECT * FROM refund_links")]

    pieces = [
        SplitPiece(-4900, "groceries", replaces_split_id=first),
        SplitPiece(-100, "misc"),
        SplitPiece(-3000, "gifts", replaces_split_id=second),
        SplitPiece(-417, "gifts", replaces_split_id=third),
    ]
    new_ids = split_transaction(connection, receipt, pieces)
    after = [tuple(row) for row in connection.execute("SELECT * FROM refund_links")]
    assert [row[4] for row in after] == [new_ids[2]] * 2
    # Everything but the piece's new id is as it was.
    assert [row[:4] + row[5:] for row in after] == [row[:4] + row[5:] for row in before]


def test_a_linked_piece_cannot_be_dropped_or_undone(connection, add_txn) -> None:
    """Check: each refusal says to unlink first, and nothing changes."""
    receipt, back = add_txn(RECEIPT), add_txn(3000)
    _first, second, third = split_transaction(connection, receipt, exact_pieces())
    raw_refund_link(connection, (back, None), (receipt, second))
    before = list(connection.iterdump())
    without = [SplitPiece(-8000), SplitPiece(-417, replaces_split_id=third)]
    with pytest.raises(SplitError, match="A piece you removed"):
        split_transaction(connection, receipt, without)
    with pytest.raises(SplitError, match="Unlink it before undoing"):
        undo_split(connection, receipt)
    # The database itself refuses as well, whoever tries.
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "DELETE FROM transaction_splits WHERE split_id = ?", (second,)
        )
    assert list(connection.iterdump()) == before


def test_the_break_up_window_says_why_it_stays_shut(connection, add_txn) -> None:
    """Check: a row linked as a whole does not open the window; a piece does."""
    receipt, back = add_txn(RECEIPT), add_txn(3000)
    raw_refund_link(connection, (back, None), (receipt, None))
    for row in (receipt, back):
        window = break_up.open_break_up(connection, row)
        assert "Unlink it before breaking it up" in window.refusal
