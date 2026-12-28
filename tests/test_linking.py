"""Tests for linking: every row of the decision table (invented data only)."""

import datetime

import pytest

from finance import items, queries, records, splits
from finance.linking import LinkError, LinkTarget, apply_link, plan_link, source_target
from finance.queries import Filters

SALE_DAY = datetime.date(2026, 6, 7)


@pytest.fixture
def account(connection) -> int:
    """An invented USD checking account."""
    return records.add_account(
        connection, "Test card", "Test Bank", "p1", "USD", account_type="checking"
    )


def add(connection, account_id, cents, description="TEST ROW", day=SALE_DAY) -> int:
    """Helper: one invented row."""
    return records.add_transaction(
        connection, account_id, day, cents, "USD", description
    )


def row(transaction_id: int) -> LinkTarget:
    """Helper: a whole-row target."""
    return source_target(transaction_id, None)


def link_state(connection) -> list[tuple]:
    """Helper: every link as (transaction_id, split_id, item_id, role)."""
    rows = connection.execute(
        "SELECT transaction_id, split_id, item_id, role FROM item_links"
        " ORDER BY transaction_id, split_id"
    ).fetchall()
    return [tuple(r) for r in rows]


def test_target_keys_round_trip() -> None:
    """Check: keys read back, and a malformed key raises ValueError."""
    for target in (
        LinkTarget("item", item_id=4),
        LinkTarget("row", transaction_id=17),
        LinkTarget("piece", transaction_id=17, split_id=52),
        LinkTarget("receipt", transaction_id=17),
    ):
        assert LinkTarget.from_key(target.key()) == target
    assert LinkTarget(kind="piece", transaction_id=17, split_id=52).key() == (
        "piece-17-52"
    )
    for bad in ("", "row", "row-x", "piece-1", "thing-3", "item-1-2"):
        with pytest.raises(ValueError):
            LinkTarget.from_key(bad)


# --- Refusals ----------------------------------------


def test_self_pick_and_same_direction_are_refused(connection, account) -> None:
    """Check: itself, and a row going the same way, are refused."""
    sale = add(connection, account, 5000)
    other_in = add(connection, account, 700)
    assert plan_link(connection, row(sale), row(sale)).kind == "refused"
    assert plan_link(connection, row(sale), row(other_in)).kind == "refused"
    with pytest.raises(LinkError):
        apply_link(connection, row(sale), row(sale), None)


def test_a_row_in_a_transfer_is_refused(connection, account) -> None:
    """Check: either side in a confirmed pair gives a refusal."""
    second = records.add_account(connection, "B", "Test Bank", "p1", "USD")
    out_id = add(connection, account, -500)
    in_id = add(connection, second, 500)
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_id, in_id),
    )
    sale = add(connection, account, 900)
    purchase = add(connection, account, -900)

    assert plan_link(connection, row(sale), row(out_id)).kind == "refused"
    assert plan_link(connection, row(out_id), row(sale)).kind == "refused"
    assert plan_link(connection, row(purchase), row(in_id)).kind == "refused"


# --- Picking an item ----------------------------------------


def test_unlinked_source_joins_a_picked_item(connection, account) -> None:
    """Check: none + item I is join I; a money-out source needs a role."""
    van = items.add_item(connection, "Van")
    sale = add(connection, account, 5000)
    purchase = add(connection, account, -5000)
    item = LinkTarget("item", item_id=van)

    sale_plan = plan_link(connection, row(sale), item)
    assert (sale_plan.kind, sale_plan.target_item_id) == ("join", van)
    assert sale_plan.role_needed is False
    cost_plan = plan_link(connection, row(purchase), item)
    assert cost_plan.role_needed and cost_plan.suggested_role == "purchase"

    apply_link(connection, row(sale), item, None)
    assert link_state(connection) == [(sale, None, van, "sale")]


def test_source_already_in_the_picked_item(connection, account) -> None:
    """Check: I + item I is already; apply changes nothing and says so."""
    van = items.add_item(connection, "Van")
    sale = add(connection, account, 5000)
    items.link_transaction(connection, sale, van, "sale")

    plan = plan_link(connection, row(sale), LinkTarget("item", item_id=van))
    result = apply_link(connection, row(sale), LinkTarget("item", item_id=van), None)

    assert plan.kind == "already"
    assert result.item_id == van
    assert "already" in result.message
    assert len(link_state(connection)) == 1


def test_link_merge(connection, account) -> None:
    """Check: items J and I are merged, once somebody picks which one to keep."""
    van = items.add_item(connection, "Van")
    old_van = items.add_item(connection, "Old van")
    sale = add(connection, account, 5000)
    items.link_transaction(connection, sale, old_van, "sale")
    picked = LinkTarget("item", item_id=van)

    plan = plan_link(connection, row(sale), picked)
    assert (plan.kind, plan.merge_item_ids) == ("merge", (old_van, van))

    with pytest.raises(LinkError):
        apply_link(connection, row(sale), picked, None)
    assert link_state(connection) == [(sale, None, old_van, "sale")]
    with pytest.raises(LinkError):
        apply_link(connection, row(sale), picked, None, keep_item_id=999)

    apply_link(connection, row(sale), picked, None, keep_item_id=van)
    assert link_state(connection) == [(sale, None, van, "sale")]
    assert connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


# --- Picking a row ----------------------------------------


def test_two_unlinked_rows_make_a_new_item(connection, account) -> None:
    """Check: none + unlinked row is new_item, named after the money-out party."""
    sale = add(connection, account, 690000, "TEST BUYER")
    purchase = add(connection, account, -840000, "TEST VAN SHOP")

    plan = plan_link(connection, row(sale), row(purchase))

    assert plan.kind == "new_item"
    assert plan.suggested_name == "TEST VAN SHOP"
    assert plan.role_needed and plan.suggested_role == "purchase"
    with pytest.raises(LinkError, match="changed"):
        apply_link(connection, row(sale), row(purchase), "purchase")
    assert link_state(connection) == []

    result = apply_link(
        connection, row(sale), row(purchase), "purchase", new_item_name=" Van "
    )
    assert sorted(link_state(connection)) == [
        (sale, None, result.item_id, "sale"),
        (purchase, None, result.item_id, "purchase"),
    ]
    assert connection.execute("SELECT name FROM items").fetchone()[0] == "Van"


def test_unlinked_source_joins_the_picked_rows_item(connection, account) -> None:
    """Check: none + row in I is join I (source joins)."""
    van = items.add_item(connection, "Van")
    purchase = add(connection, account, -840000)
    items.link_transaction(connection, purchase, van, "purchase")
    sale = add(connection, account, 690000)

    plan = plan_link(connection, row(sale), row(purchase))
    apply_link(connection, row(sale), row(purchase), None)

    assert (plan.kind, plan.target_item_id) == ("join", van)
    assert (sale, None, van, "sale") in link_state(connection)


def test_linked_source_pulls_in_an_unlinked_row(connection, account) -> None:
    """Check: I + unlinked row is join I (picked joins, with the chosen role)."""
    van = items.add_item(connection, "Van")
    sale = add(connection, account, 690000)
    items.link_transaction(connection, sale, van, "sale")
    fee = add(connection, account, -4500)

    plan = plan_link(connection, row(sale), row(fee))
    assert plan.kind == "join" and plan.role_needed
    assert plan.suggested_role == "purchase"
    apply_link(connection, row(sale), row(fee), "fee")

    assert (fee, None, van, "fee") in link_state(connection)
    # Applying it again finds the rows already linked and changes nothing.
    again = apply_link(connection, row(sale), row(fee), "fee")
    assert "already" in again.message


def test_rows_in_the_same_item_are_already_linked(connection, account) -> None:
    """Check: I + row in I is already."""
    van = items.add_item(connection, "Van")
    sale = add(connection, account, 690000)
    purchase = add(connection, account, -840000)
    items.link_transaction(connection, sale, van, "sale")
    items.link_transaction(connection, purchase, van, "purchase")

    assert plan_link(connection, row(sale), row(purchase)).kind == "already"


def test_rows_in_two_items_merge(connection, account) -> None:
    """Check: item J + row in I is a merge."""
    van, couch = items.add_item(connection, "Van"), items.add_item(connection, "Couch")
    sale = add(connection, account, 690000)
    purchase = add(connection, account, -840000)
    items.link_transaction(connection, sale, couch, "sale")
    items.link_transaction(connection, purchase, van, "purchase")

    plan = plan_link(connection, row(sale), row(purchase))
    apply_link(connection, row(sale), row(purchase), None, keep_item_id=couch)

    assert (plan.kind, plan.merge_item_ids) == ("merge", (couch, van))
    assert {item for _, _, item, _ in link_state(connection)} == {couch}


# --- Pieces and whole receipts ----------------------------------------


def make_receipt(connection, account) -> tuple[int, list[int]]:
    """Helper: a -100.00 receipt split in two."""
    receipt = add(connection, account, -10000, "TEST HARDWARE")
    split_ids = splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    return receipt, split_ids


def test_a_piece_links_on_its_own(connection, account) -> None:
    """Check: picking one piece links only that piece."""
    receipt, (first, second) = make_receipt(connection, account)
    sale = add(connection, account, 5000)
    picked = LinkTarget("piece", transaction_id=receipt, split_id=first)

    result = apply_link(connection, row(sale), picked, "cost", new_item_name="Part")

    assert sorted(link_state(connection)) == [
        (receipt, first, result.item_id, "cost"),
        (sale, None, result.item_id, "sale"),
    ]
    assert second not in {split for _, split, _, _ in link_state(connection)}


def test_a_whole_receipt_links_every_piece_with_one_role(connection, account) -> None:
    """Check: the receipt result links all pieces to one item and role."""
    receipt, (first, second) = make_receipt(connection, account)
    sale = add(connection, account, 90000)
    picked = LinkTarget("receipt", transaction_id=receipt)

    plan = plan_link(connection, row(sale), picked)
    result = apply_link(connection, row(sale), picked, "cost", new_item_name="Van")

    assert plan.kind == "new_item"
    assert sorted(link_state(connection)) == [
        (receipt, first, result.item_id, "cost"),
        (receipt, second, result.item_id, "cost"),
        (sale, None, result.item_id, "sale"),
    ]


def test_receipt_pieces_in_another_item_need_permission_to_move(
    connection, account
) -> None:
    """Check: move_pieces is refused without move_pieces=True, applied with it."""
    receipt, (first, second) = make_receipt(connection, account)
    van, couch = items.add_item(connection, "Van"), items.add_item(connection, "Couch")
    items.link_transaction(connection, receipt, couch, "cost", split_id=first)
    sale = add(connection, account, 90000)
    items.link_transaction(connection, sale, van, "sale")
    picked = LinkTarget("receipt", transaction_id=receipt)

    plan = plan_link(connection, row(sale), picked)
    assert (plan.kind, plan.pieces_to_move, plan.target_item_id) == (
        "move_pieces",
        1,
        van,
    )
    with pytest.raises(LinkError, match="changed"):
        apply_link(connection, row(sale), picked, "cost")
    assert (receipt, first, couch, "cost") in link_state(connection)

    apply_link(connection, row(sale), picked, "cost", move_pieces=True)
    assert (receipt, first, van, "cost") in link_state(connection)
    assert (receipt, second, van, "cost") in link_state(connection)


def test_a_receipt_whose_pieces_sit_in_two_items_is_refused(
    connection, account
) -> None:
    """Check: no guessing between different items."""
    receipt, (first, second) = make_receipt(connection, account)
    van, couch = items.add_item(connection, "Van"), items.add_item(connection, "Couch")
    items.link_transaction(connection, receipt, couch, "cost", split_id=first)
    items.link_transaction(connection, receipt, van, "cost", split_id=second)
    sale = add(connection, account, 90000)

    plan = plan_link(
        connection, row(sale), LinkTarget("receipt", transaction_id=receipt)
    )

    assert plan.kind == "refused"


# --- Staleness and the hand-worked van ----------------------------------------


def test_a_stale_plan_is_refused(connection, account) -> None:
    """Check: plan new_item, link the row elsewhere, then apply with a name."""
    sale = add(connection, account, 690000)
    purchase = add(connection, account, -840000)
    assert plan_link(connection, row(sale), row(purchase)).kind == "new_item"
    elsewhere = items.add_item(connection, "Elsewhere")
    items.link_transaction(connection, purchase, elsewhere, "purchase")
    before = link_state(connection)

    with pytest.raises(LinkError, match="This changed while the window was open"):
        apply_link(
            connection, row(sale), row(purchase), "purchase", new_item_name="Van"
        )

    assert link_state(connection) == before
    assert connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_the_van_links_up_and_nets_minus_1665(connection, account) -> None:
    """Check: hand-worked van; cost 8,565.00, proceeds 6,900.00, net -1,665.00."""
    purchase = add(connection, account, -840000, "TEST VAN", datetime.date(2025, 3, 14))
    repair = add(connection, account, -12000, "TEST GARAGE", datetime.date(2025, 5, 1))
    fee = add(
        connection, account, -4500, "TEST REGISTRATION", datetime.date(2025, 6, 1)
    )
    sale = add(connection, account, 690000, "TEST BUYER")
    snapshot = connection.execute(
        "SELECT transaction_id, txn_date, amount_cents, currency, description"
        " FROM transactions ORDER BY transaction_id"
    ).fetchall()

    first = apply_link(
        connection, row(sale), row(purchase), "purchase", new_item_name="Van"
    )
    apply_link(connection, row(sale), row(repair), "cost")
    apply_link(connection, row(sale), row(fee), "fee")

    assert first.item_id == 1
    totals = connection.execute(
        "SELECT item_role, SUM(amount_cents) FROM v_effective_transactions"
        " WHERE item_id = 1 GROUP BY item_role"
    ).fetchall()
    by_role = {r[0]: r[1] for r in totals}
    assert by_role == {
        "purchase": -840000,
        "cost": -12000,
        "fee": -4500,
        "sale": 690000,
    }
    assert sum(by_role.values()) == -166500
    income = queries.get_income_by_source(connection, Filters.for_year(2026))
    assert queries.RESALE_PROCEEDS_SOURCE in set(income["source"])
    after = connection.execute(
        "SELECT transaction_id, txn_date, amount_cents, currency, description"
        " FROM transactions ORDER BY transaction_id"
    ).fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in snapshot]


def test_deleted_source_is_a_stale_error(connection, account) -> None:
    """Check: a source row that vanished gives the plain 'search again' message."""
    with pytest.raises(LinkError, match="Search again"):
        plan_link(connection, row(999), LinkTarget("item", item_id=1))
