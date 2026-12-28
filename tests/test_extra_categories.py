"""Tests for extra categories: several categories per expense.

They check which extras the view gives a row, line by line of a table of cases, and
everything that reads or changes them. All data is invented.
"""

import json
import sqlite3
from collections.abc import Callable

import pytest
from conftest import (
    TEST_DATE,
    effective_row,
    insert_remembered,
    raw_refund_link,
)

from finance import (
    categories,
    db,
    extra_categories,
    extra_lists,
    records,
    rules,
    splits,
)

AddTransaction = Callable[..., int]


# --- Installing the feature changes nothing -------------------------------------


# --- Which extras a row has (the view) --------------------------------------------


def put_extras(
    connection: sqlite3.Connection,
    transaction_id: int,
    names: list[str],
    split_id: int | None = None,
) -> None:
    """Helper: store a hand list with plain SQL, so the view is tested alone."""
    for position, name in enumerate(names, start=1):
        connection.execute(
            "INSERT INTO extra_categories (transaction_id, split_id, category,"
            " position) VALUES (?, ?, ?, ?)",
            (transaction_id, split_id, name, position),
        )
    if split_id is None:
        connection.execute(
            "INSERT INTO overrides (transaction_id, extras_by_hand) VALUES (?, 1)"
            " ON CONFLICT (transaction_id) DO UPDATE SET extras_by_hand = 1",
            (transaction_id,),
        )
    else:
        connection.execute(
            "UPDATE transaction_splits SET extras_by_hand = 1 WHERE split_id = ?",
            (split_id,),
        )


def put_rule(
    connection: sqlite3.Connection, pattern: str, category: str, names: list[str]
) -> int:
    """Helper: add a rule and give it extras with plain SQL."""
    rule_id = rules.add_rule(connection, pattern, category)
    for position, name in enumerate(names, start=1):
        connection.execute(
            "INSERT INTO rule_extra_categories VALUES (?, ?, ?)",
            (rule_id, name, position),
        )
    return rule_id


def shown(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None = None
) -> tuple[str, list[str], str | None]:
    """Helper: `(primary, extras, where the extras come from)` of one row."""
    row = connection.execute(
        "SELECT category, extra_categories, extras_source"
        " FROM v_effective_transactions WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    ).fetchone()
    return row["category"], json.loads(row["extra_categories"]), row["extras_source"]


def test_a_plain_row_has_no_extras(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: nothing set, nothing shown."""
    row = add_txn(-500)
    records.set_override(connection, row, category="misc")
    assert shown(connection, row) == ("misc", [], None)


def test_a_rule_gives_its_extras_also_under_a_hand_choice(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: the rule's extras stay when only the primary is changed."""
    row = add_txn(-500, description="NETFLIX 1")
    put_rule(connection, "NETFLIX", "misc", ["symbols", "gifts"])
    # In the order they were chosen, not by the alphabet.
    assert shown(connection, row) == ("misc", ["symbols", "gifts"], "rule")

    records.set_override(connection, row, category="treats")
    assert shown(connection, row) == ("treats", ["symbols", "gifts"], "rule")
    # The primary is never shown as an extra too.
    records.set_override(connection, row, category="gifts")
    assert shown(connection, row) == ("gifts", ["symbols"], "rule")


def test_a_rule_with_only_the_rows_primary_gives_nothing(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: when the one extra IS the primary, no source is named either."""
    row = add_txn(-500, description="NETFLIX 1")
    put_rule(connection, "NETFLIX", "misc", ["gifts"])
    records.set_override(connection, row, category="gifts")
    assert shown(connection, row) == ("gifts", [], None)


def test_remembered_and_rule_free_rows_have_no_extras(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: shop memory gives a primary only."""
    row = add_txn(-500)
    insert_remembered(connection, row, "groceries")
    assert shown(connection, row) == ("groceries", [], None)


def test_a_hand_list_beats_the_rule_also_when_empty(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: an emptied list still says it was set by hand."""
    first, second = add_txn(-500, description="NETFLIX"), add_txn(-500, "EUR")
    put_rule(connection, "NETFLIX", "misc", ["symbols"])
    put_extras(connection, first, [])
    assert shown(connection, first) == ("misc", [], "hand")

    records.set_override(connection, second, category="misc")
    put_extras(connection, second, ["gifts", "treats"])
    assert shown(connection, second) == ("misc", ["gifts", "treats"], "hand")
    # The row's primary becomes one of its own extras.
    records.set_override(connection, second, category="treats")
    assert shown(connection, second) == ("treats", ["gifts"], "hand")


@pytest.mark.parametrize("primary", ["transfer", "uncategorized"])
def test_transfer_and_uncategorized_show_none_and_get_them_back(
    connection: sqlite3.Connection, add_txn: AddTransaction, primary: str
) -> None:
    """Check: extras set earlier wait until there is a real category."""
    row = add_txn(-500)
    put_extras(connection, row, ["gifts"])
    records.set_override(connection, row, category=primary)
    assert shown(connection, row) == (primary, [], None)
    records.set_override(connection, row, category="misc")
    assert shown(connection, row) == ("misc", ["gifts"], "hand")


def test_which_extras_a_piece_has(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: for each kind of piece, with a rule on the receipt."""
    row = add_txn(-10001, description="SUPERMARKET")
    put_rule(connection, "SUPERMARKET", "groceries", ["household"])
    own, follows = splits.split_transaction(
        connection,
        row,
        [splits.SplitPiece(-5001, "gifts"), splits.SplitPiece(-5000, None)],
    )
    assert shown(connection, row, own) == ("gifts", [], None)
    assert shown(connection, row, follows) == ("groceries", ["household"], "rule")

    # A list set on the receipt reaches only the piece that follows it.
    put_extras(connection, row, ["snacks"])
    assert shown(connection, row, own) == ("gifts", [], None)
    assert shown(connection, row, follows) == ("groceries", ["snacks"], "hand")

    # A piece's own list beats everything, also an empty one.
    put_extras(connection, row, ["treats"], own)
    put_extras(connection, row, [], follows)
    assert shown(connection, row, own) == ("gifts", ["treats"], "hand")
    assert shown(connection, row, follows) == ("groceries", [], "hand")


def test_a_comma_or_quote_in_a_name_stays_one_name(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: the list is JSON, so punctuation in a name cannot break it."""
    awkward = 'Books, "used" & Café'
    categories.add_category(connection, awkward, "Test things")
    row = add_txn(-500)
    records.set_override(connection, row, category="misc")
    put_extras(connection, row, [awkward, "gifts"])
    assert shown(connection, row)[1] == [awkward, "gifts"]
    assert effective_row(connection, row)["amount_cents"] == -500


# --- Saving from the Categories window --------------------------------------------


def month_totals(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: spending per currency and category, straight from the view."""
    rows = connection.execute(
        "SELECT currency, category, SUM(amount_cents) FROM v_effective_transactions"
        " GROUP BY currency, category ORDER BY currency, category"
    )
    return [tuple(row) for row in rows]


def test_extras_never_move_a_total(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: odd cents, euros and a repeated amount; add, change, empty."""
    rows = [add_txn(-1001), add_txn(-333, "EUR"), add_txn(-1001), add_txn(777)]
    for row in rows:
        records.set_override(connection, row, category="misc")
    before = month_totals(connection)

    for extras in (["gifts"], ["treats", "gifts"], []):
        for row in rows:
            extra_categories.save_categories(
                connection, row, None, "misc", extras, True
            )
            assert shown(connection, row) == ("misc", extras, "hand")
        assert month_totals(connection) == before


def test_only_what_changed_is_stored_on_transactions(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: an unchanged primary stays the rule's; on Review it is stored."""
    row = add_txn(-500, description="NETFLIX")
    put_rule(connection, "NETFLIX", "misc", ["gifts"])

    # Nothing changed, so nothing is stored at all.
    extra_categories.save_categories(connection, row, None, "misc", ["gifts"], True)
    assert connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 0

    extra_categories.save_categories(connection, row, None, "misc", ["treats"], True)
    stored = effective_row(connection, row)
    assert (stored["category_source"], stored["extras_source"]) == ("rule", "hand")

    # Review: the primary becomes a hand choice; unchanged extras stay the rule's.
    other = add_txn(-600, description="NETFLIX")
    extra_categories.save_categories(connection, other, None, "misc", ["gifts"], False)
    stored = effective_row(connection, other)
    assert (stored["category_source"], stored["extras_source"]) == ("hand", "rule")


def test_choosing_an_extra_as_the_main_category_swaps(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: in the window and in the drop-down, for hand and rule extras."""
    row = add_txn(-500)
    records.set_override(connection, row, category="misc")
    extra_categories.save_categories(
        connection, row, None, "misc", ["gifts", "treats"], True
    )
    extra_categories.save_categories(
        connection, row, None, "gifts", ["gifts", "treats"], True
    )
    assert shown(connection, row) == ("gifts", ["misc", "treats"], "hand")

    ruled = add_txn(-500, description="NETFLIX")
    put_rule(connection, "NETFLIX", "misc", ["symbols"])
    records.save_correction(connection, ruled, None, "category", "symbols")
    assert shown(connection, ruled) == ("symbols", ["misc"], "hand")
    # A category that is not an extra changes the primary only.
    records.save_correction(connection, ruled, None, "category", "treats")
    assert shown(connection, ruled) == ("treats", ["misc"], "hand")


def test_swapped_never_doubles_or_keeps_a_name_that_cannot_be_an_extra(
    connection: sqlite3.Connection,
) -> None:
    """Check: the old primary takes the chosen one's place, once, if it is listed."""

    def swap(primary: str, *extras: str) -> tuple[str, ...]:
        """Choose "gifts" as the primary."""
        return extra_lists.swapped(connection, primary, extras, "gifts")

    assert swap("misc", "gifts", "treats") == ("misc", "treats")
    assert swap("misc", "gifts", "misc") == ("misc",)
    assert swap("uncategorized", "gifts", "treats") == ("treats",)
    assert swap("Coffe", "gifts", "treats") == ("treats",)


@pytest.mark.parametrize("way", ["drop-down", "window", "window, taken off"])
def test_swap_when_the_old_primary_is_not_listed(
    connection: sqlite3.Connection, add_txn: AddTransaction, way: str
) -> None:
    """Check: a mistyped cash category does not stop the choice of an extra."""
    row = add_txn(-500, description="CAFE")
    put_rule(connection, "CAFE", "misc", ["gifts", "treats"])
    records.set_override(connection, row, category="Coffe")
    if way == "drop-down":
        records.save_correction(connection, row, None, "category", "gifts")
    else:
        extras = ["gifts", "treats"] if way == "window" else ["treats"]
        extra_categories.save_categories(connection, row, None, "gifts", extras, True)
    assert shown(connection, row)[:2] == ("gifts", ["treats"])


def test_a_split_again_piece_with_an_unlisted_category_can_swap(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: the same mistyped name on a piece, in the Break up window."""
    row = add_txn(-1000, description="SHOP")
    pieces = [splits.SplitPiece(-600, "Grocries"), splits.SplitPiece(-400, "misc")]
    old = splits.split_transaction(connection, row, pieces)
    put_extras_stored(connection, row, old[0], ["gifts", "treats"])
    pieces = [
        splits.SplitPiece(-600, "gifts", replaces_split_id=old[0]),
        splits.SplitPiece(-400, "misc", replaces_split_id=old[1]),
    ]
    new = splits.split_transaction(connection, row, pieces)
    assert shown(connection, row, new[0]) == ("gifts", ["treats"], "hand")


def put_extras_stored(
    connection: sqlite3.Connection, row: int, split_id: int, names: list[str]
) -> None:
    """Helper: store a hand list as it is, without the window's checks."""
    with db.write_transaction(connection):
        extra_lists.store_hand_list(connection, row, split_id, names)


def test_a_piece_that_follows_the_receipt_again_follows_its_extras(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: clearing a piece's category in Break up fixes no list onto it."""
    row = add_txn(-1000, description="SUPERMARKET")
    put_rule(connection, "SUPERMARKET", "groceries", ["household"])
    pieces = [splits.SplitPiece(-600, "gifts"), splits.SplitPiece(-400)]
    old = splits.split_transaction(connection, row, pieces)
    pieces = [
        splits.SplitPiece(-600, None, replaces_split_id=old[0]),
        splits.SplitPiece(-400, None, replaces_split_id=old[1]),
    ]
    for split_id in splits.split_transaction(connection, row, pieces):
        assert shown(connection, row, split_id) == ("groceries", ["household"], "rule")


def test_back_to_the_rule(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: an emptied list stays empty until "Use the rule's again"."""
    row = add_txn(-500, description="NETFLIX")
    rule_id = put_rule(connection, "NETFLIX", "misc", ["gifts"])
    extra_categories.save_categories(connection, row, None, "misc", [], True)
    connection.execute(
        "INSERT INTO rule_extra_categories VALUES (?, 'treats', 2)", (rule_id,)
    )
    window = extra_categories.read_extras(connection, row, None)
    assert (window.extras, window.source) == ((), "hand")
    assert (window.rule_pattern, window.can_use_rule) == ("NETFLIX", True)

    extra_categories.use_rule_extras(connection, row, None)
    assert shown(connection, row) == ("misc", ["gifts", "treats"], "rule")
    assert not extra_categories.read_extras(connection, row, None).can_use_rule


@pytest.mark.parametrize(
    ("primary", "extras", "words"),
    [
        (None, ["gifts"], "Choose a main category"),
        ("uncategorized", ["gifts"], "Choose a main category"),
        ("transfer", [], "Choose a main category"),
        ("not listed", [], "not in the category list"),
        ("treats", ["not listed"], "not in the category list"),
        ("treats", [categories.ADD_ANOTHER_LABEL], "not in the category list"),
        ("treats", ["transfer"], "cannot be an extra"),
        ("treats", ["gifts", "gifts"], "twice"),
        ("misc", ["misc"], "already the main"),
    ],
)
def test_bad_choices_store_nothing(
    connection: sqlite3.Connection,
    add_txn: AddTransaction,
    primary: str | None,
    extras: list[str],
    words: str,
) -> None:
    """Check: one transaction, so a good primary beside a bad extra is not stored."""
    row = add_txn(-500)
    records.set_override(connection, row, category="misc")
    put_extras(connection, row, ["household"])
    with pytest.raises(extra_categories.ExtraCategoryError, match=words):
        extra_categories.save_categories(connection, row, None, primary, extras, False)
    assert shown(connection, row) == ("misc", ["household"], "hand")


def test_a_transfer_takes_no_extras(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: for a confirmed pair and for a row called transfer by hand."""
    out_row, by_hand = add_txn(-500), add_txn(-700)
    other_account = records.add_account(connection, "Savings", "Test Bank", "p1", "NZD")
    in_row = records.add_transaction(
        connection, other_account, TEST_DATE, 500, "NZD", "Test move"
    )
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id, status,"
        " made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_row, in_row),
    )
    records.set_override(connection, by_hand, category="transfer")
    for row in (out_row, in_row, by_hand):
        window = extra_categories.read_extras(connection, row, None)
        assert window.refusal == extra_categories.TRANSFER_REFUSAL
        with pytest.raises(extra_categories.ExtraCategoryError, match="transfer"):
            extra_categories.save_categories(
                connection, row, None, "misc", ["gifts"], True
            )
        assert shown(connection, row) == ("transfer", [], None)


def test_a_missing_row_is_refused(connection: sqlite3.Connection) -> None:
    """Check: a row deleted while the window was open."""
    with pytest.raises(extra_categories.ExtraCategoryError, match="changed"):
        extra_categories.read_extras(connection, 99, None)
    with pytest.raises(extra_categories.ExtraCategoryError, match="changed"):
        extra_categories.save_categories(connection, 99, None, "misc", [], True)


def test_a_piece_keeps_what_the_window_showed(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: a new main category alone does not drop extras the window still lists."""
    row = add_txn(-1001, description="SUPERMARKET")
    put_rule(connection, "SUPERMARKET", "groceries", ["household"])
    first, second = splits.split_transaction(
        connection, row, [splits.SplitPiece(-501), splits.SplitPiece(-500)]
    )
    extra_categories.save_categories(
        connection, row, first, "snacks", ["household"], True
    )
    assert shown(connection, row, first) == ("snacks", ["household"], "hand")
    assert shown(connection, row, second) == ("groceries", ["household"], "rule")
    # A piece with its own category cannot follow the rule, so it is not offered.
    assert not extra_categories.read_extras(connection, row, first).can_use_rule


# --- Splitting again, undoing, and removing the correction -------------------------


def test_a_kept_piece_keeps_its_extras(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: set by hand, from the rule, emptied, swapped; a new line has none."""
    row = add_txn(-1003, description="SUPERMARKET")
    put_rule(connection, "SUPERMARKET", "groceries", ["household"])
    put_extras(connection, row, ["snacks"])
    old = splits.split_transaction(
        connection,
        row,
        [splits.SplitPiece(-400, "gifts"), splits.SplitPiece(-300), *[
            splits.SplitPiece(cents) for cents in (-200, -103)
        ]],
    )  # fmt: skip
    put_extras(connection, row, ["treats", "misc"], old[0])
    put_extras(connection, row, [], old[2])

    new = splits.split_transaction(
        connection,
        row,
        [
            # Given one of its extras as its category: the two swap.
            splits.SplitPiece(-400, "treats", replaces_split_id=old[0]),
            # It followed the receipt; somebody now types a category of its own for it.
            splits.SplitPiece(-300, "groceries", replaces_split_id=old[1]),
            splits.SplitPiece(-200, None, replaces_split_id=old[2]),
            splits.SplitPiece(-100, "apples"),
            splits.SplitPiece(-3, "uncategorized", replaces_split_id=old[3]),
        ],
    )
    assert shown(connection, row, new[0]) == ("treats", ["gifts", "misc"], "hand")
    assert shown(connection, row, new[1]) == ("groceries", ["snacks"], "hand")
    assert shown(connection, row, new[2]) == ("groceries", [], "hand")
    assert shown(connection, row, new[3]) == ("apples", [], None)
    assert shown(connection, row, new[4]) == ("uncategorized", [], None)

    # Undo: the pieces' lists go, and the receipt's own list is back.
    splits.undo_split(connection, row)
    assert shown(connection, row) == ("groceries", ["snacks"], "hand")
    left = connection.execute("SELECT split_id, category FROM extra_categories")
    assert [tuple(found) for found in left] == [(None, "snacks")]


def test_remove_override_takes_the_list_along(
    connection: sqlite3.Connection, add_txn: AddTransaction
) -> None:
    """Check: the row is back to its rule, and no list is left lying around."""
    row = add_txn(-500, description="NETFLIX")
    put_rule(connection, "NETFLIX", "misc", ["gifts"])
    put_extras(connection, row, ["treats"])
    assert records.remove_override(connection, row)
    assert shown(connection, row) == ("misc", ["gifts"], "rule")
    assert not connection.execute("SELECT * FROM extra_categories").fetchall()
    assert not records.remove_override(connection, row)


def test_a_linked_refund_has_its_purchases_extras(connection, add_txn) -> None:
    """Check: the Categories window says why it cannot save."""
    purchase, refund = add_txn(-9000), add_txn(4000)
    raw_refund_link(connection, (refund, None), (purchase, None))
    extra_categories.save_categories(
        connection, purchase, None, "shopping", ["gifts"], keep_primary=True
    )
    window = extra_categories.read_extras(connection, refund, None)
    assert (window.primary, window.extras) == ("shopping", ("gifts",))
    assert "follows its purchase" in window.refusal
    with pytest.raises(
        extra_categories.ExtraCategoryError, match="follows its purchase"
    ):
        extra_categories.save_categories(
            connection, refund, None, "misc", [], keep_primary=True
        )
    with pytest.raises(
        extra_categories.ExtraCategoryError, match="follows its purchase"
    ):
        extra_categories.use_rule_extras(connection, refund, None)
